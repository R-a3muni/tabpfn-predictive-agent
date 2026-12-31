"""Exercise the reviewed CSV and HTTPS contracts without a socket or credentials."""

import json
import unittest
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch, sentinel

from lossdesk import model, transport


DAY = "2026-03-04"
API = "api.priorlabs.ai"
STORE = "p2or-datasets-prod.storage.googleapis.com"
TOKEN = "fixture-only"
LIMITS = {
    "train_set_max_rows": 108, "test_set_max_rows": 12, "max_cols": 20,
    "train_set_max_cells": 2160, "train_set_max_upload_cells": 2160,
    "test_set_max_cells": 240, "predict_row_pairs_budget": 1296,
}
SETTINGS = {"model_limits": {"v4": LIMITS}, "dataset_max_size_bytes": 1_000_000}


def panel():
    rows = []
    for day in [f"2024-01-{i:02}" for i in range(1, 10)] + [DAY]:
        for hour in range(12, 24):
            row = dict.fromkeys(model.FEATURES, 1)
            row.update(day=day, hour=hour, known=35, latest="08:59", last_start="08:30",
                       delta=len(rows) / 10, actual=[9100] * 4)
            rows.append(row)
    return rows


def reviewed(rows):
    """Freeze the fixture before mutation, independently of the production encoder."""
    def fingerprint(items, columns):
        lines = [",".join(columns)]
        lines.extend(",".join(str(r[c]) for c in columns) for r in items)
        return sha256(("\n".join(lines) + "\n").encode("ascii")).hexdigest()

    return json.dumps({
        "xFalse": fingerprint(rows[:108], model.FEATURES),
        "xTrue": fingerprint(rows[:108], model.BASIC),
        "y": fingerprint(rows[:108], ["delta"]),
        "windows": {DAY: {"query": fingerprint(rows[108:], model.FEATURES),
                          "keys": fingerprint(rows[108:], ["day", "hour"])}},
    })


def upload(name):
    return {"signed_urls": [f"https://{STORE}/{name}?signature=dummy"],
            "required_headers": {"Content-Type": "text/csv", "Host": STORE}}


class OfflineTransportTests(unittest.TestCase):
    def setUp(self):
        for function in ("socket.socket", "socket.create_connection", "socket.getaddrinfo"):
            self.enterContext(patch(function, side_effect=AssertionError("Network disabled")))
        self.env = {"TABPFN_TOKEN": TOKEN}
        self.enterContext(patch.object(transport, "os", SimpleNamespace(environ=self.env)))
        self.enterContext(patch("ssl.create_default_context", return_value=sentinel.tls))
        self.enterContext(patch.object(transport, "time", Mock(monotonic=Mock(return_value=0))))
        self.https = self.enterContext(patch("http.client.HTTPSConnection"))
        self.https.side_effect = AssertionError("Unexpected HTTPS request")
        self.rows = panel()
        proof = self.enterContext(patch.object(model, "PROOF", MagicMock()))
        (proof / "inputs.json").read_text.return_value = reviewed(self.rows)

    def replies(self, *answers):
        connections = []
        for answer in answers:
            conn = Mock()
            response = conn.getresponse.return_value
            response.status = answer if isinstance(answer, int) else 200
            response.read.return_value = json.dumps(answer).encode()
            connections.append(conn)
        self.https.side_effect = iter(connections)
        return connections

    def transaction(self, version="v4", values=None):
        return self.replies(
            SETTINGS, {"estimated_cost": 50000},
            {"train_set_upload_id": "train", "x_train_info": upload("x"), "y_train_info": upload("y")},
            204, 204, {"status": "pending", "fitted_train_set_id": "fit"},
            {"status": "completed", "fitted_train_set_id": "fit"},
            {"test_set_upload_id": "test", "x_test_info": upload("q")}, 204,
            {"status": "pending", "fitted_test_set_id": "job"},
            {"metadata": {"billing_model_version": version, "private_field": "ignored"},
             "prediction": [-1.5] * 12 if values is None else values},
        )

    def test_single_prediction_with_polling_and_scoped_credentials(self):
        connections = self.transaction()
        receipt = model.run(self.rows, DAY, live=True)
        self.assertEqual(receipt["correction"], [-1.5] * 12)
        self.assertEqual(receipt["quoted_tokens"], 50000)
        self.assertEqual(receipt["metadata"], {"billing_model_version": "v4"})
        expected = [
            (API, "GET", "/tabpfn/get_settings"), (API, "POST", "/tabpfn/estimate_cost"),
            (API, "POST", "/tabpfn/prepare_train_set_upload"),
            (STORE, "PUT", "/x?signature=dummy"), (STORE, "PUT", "/y?signature=dummy"),
            (API, "POST", "/tabpfn/fit"), (API, "POST", "/tabpfn/get_fit_status"),
            (API, "POST", "/tabpfn/prepare_test_set_upload"), (STORE, "PUT", "/q?signature=dummy"),
            (API, "POST", "/tabpfn/predict"), (API, "POST", "/tabpfn/get_predict_result"),
        ]
        bodies = []
        for request, conn, (host, method, path) in zip(
                self.https.call_args_list, connections, expected, strict=True):
            self.assertEqual(request.args, (host,))
            self.assertEqual(request.kwargs["port"], 443)
            self.assertIs(request.kwargs["context"], sentinel.tls)
            conn.request.assert_called_once()
            conn.close.assert_called_once()
            args = conn.request.call_args
            self.assertEqual(args.args, (method, path))
            headers, body = args.kwargs["headers"], args.kwargs["body"]
            if host == API:
                self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
                bodies.append(json.loads(body) if body else None)
            else:
                self.assertEqual(headers, {"Content-Type": "text/csv", "Host": STORE})
                self.assertNotIn(TOKEN.encode(), body)
                bodies.append(body.decode().splitlines())
        self.assertEqual(bodies[1], dict(operation="predict", model_version="v4", train_rows=108,
                                         raw_columns=20, n_estimators=4, test_rows=12))
        self.assertEqual([len(bodies[i]) for i in (3, 4, 8)], [109, 109, 13])
        self.assertEqual(bodies[4], ["delta"] + [str(i / 10) for i in range(108)])
        self.assertEqual(bodies[3][0], bodies[8][0])
        self.assertFalse({"delta", "actual", "day"} & set(bodies[8][0].split(",")))
        self.assertEqual(bodies[5]["task_config"], {
            "task": "regression", "tabpfn_config": {"model_path": "v4_default", "n_estimators": 4}})
        self.assertEqual(bodies[6], {"fitted_train_set_id": "fit"})
        self.assertEqual(bodies[9], {
            "fitted_train_set_id": "fit", "test_set_upload_id": "test",
            "task_config": {"task": "regression", "predict_params": {"output_type": "mean"}}})
        self.assertEqual(bodies[10], {"fitted_test_set_id": "job"})

    def test_no_redirect_retry_or_fallback(self):
        statuses = (301, 307, 401, 404, 409, 422, 429, 503)
        for status in statuses:
            with self.subTest(status=status):
                conn, = self.replies(status)
                conn.getresponse.return_value.getheader.return_value = "https://other.invalid/"
                with self.assertRaisesRegex(RuntimeError, f"HTTP {status}"):
                    transport.api("get_settings")
                conn.close.assert_called_once()
                conn.getresponse.return_value.read.assert_not_called()
        self.assertEqual(self.https.call_count, len(statuses))

    def test_quota_delay_is_reported_without_repeating_the_request(self):
        conn, = self.replies(429)
        conn.getresponse.return_value.getheader.return_value = "42"
        with self.assertRaisesRegex(RuntimeError, r"HTTP 429.*Retry seconds 42"):
            transport.api("get_settings")
        self.https.assert_called_once()
        conn.getresponse.return_value.read.assert_not_called()
        conn.close.assert_called_once()

    def test_connection_error_does_not_expose_details(self):
        conn, = self.replies(200)
        conn.request.side_effect = OSError("private diagnostic")
        with self.assertRaisesRegex(RuntimeError, "connection failed") as error:
            transport.api("get_settings")
        self.assertNotIn("private diagnostic", str(error.exception))
        self.https.assert_called_once()
        conn.close.assert_called_once()

    def test_api_failure_in_http_success_stops_before_upload(self):
        for error in ({"error_code": "quota"}, {"status": "failed"}):
            self.replies(SETTINGS, dict(error, estimated_cost=0))
            with self.subTest(error=error), self.assertRaisesRegex(RuntimeError, "estimate_cost failed"):
                model.run(self.rows, DAY, live=True)
        self.assertEqual(self.https.call_count, 4)

    def test_failed_query_upload_never_starts_prediction(self):
        connections = self.transaction()
        connections[8].getresponse.return_value.status = 307
        with self.assertRaisesRegex(RuntimeError, "HTTP 307"):
            model.run(self.rows, DAY, live=True)
        self.assertEqual(self.https.call_count, 9)
        connections[8].close.assert_called_once()
        connections[9].request.assert_not_called()

    def test_pending_job_deadline_without_real_sleep_or_resubmission(self):
        transport.time.monotonic.side_effect = [0, 0, 60, 301]
        pending = {"status": "pending", "retry_in_secs": 60, "fitted_test_set_id": "job"}
        conn, = self.replies(pending)
        with self.assertRaises(TimeoutError):
            transport.poll(pending, "get_predict_result", "fitted_test_set_id")
        transport.time.sleep.assert_called_once_with(60)
        self.https.assert_called_once()
        self.assertEqual(conn.request.call_args.args, ("POST", "/tabpfn/get_predict_result"))

    def test_pending_delay_longer_than_remaining_budget_never_polls(self):
        pending = {"status": "pending", "retry_in_secs": 301, "fitted_train_set_id": "fit"}
        with self.assertRaises(TimeoutError):
            transport.poll(pending, "get_fit_status", "fitted_train_set_id")
        transport.time.sleep.assert_not_called()
        self.https.assert_not_called()

    def test_pending_job_does_not_follow_a_changed_id(self):
        pending = {"status": "pending", "retry_in_secs": 2, "fitted_test_set_id": "a"}
        self.replies(dict(pending, fitted_test_set_id="b"))
        with self.assertRaisesRegex(RuntimeError, "job"):
            transport.poll(pending, "get_predict_result", "fitted_test_set_id")
        self.https.assert_called_once()

    def test_oversize_response_is_bounded_and_connection_closed(self):
        conn, = self.replies(200)
        reader = conn.getresponse.return_value.read
        reader.return_value = b"x" * 8_000_001
        with self.assertRaisesRegex(RuntimeError, "too large"):
            transport.api("get_settings")
        reader.assert_called_once_with(8_000_001)
        conn.close.assert_called_once()

    def test_route_allowlist_before_connection(self):
        for host, method, path in (
            ("other.invalid", "POST", "/tabpfn/predict"), (API, "GET", "/tabpfn/predict"),
            (API, "POST", "/tabpfn/telemetry"), (STORE, "PUT", "/unsigned"),
            (STORE, "GET", "/x?q"), (transport.GOOGLE, "POST", "/other"),
        ):
            with self.subTest(host=host, method=method, path=path), self.assertRaises(ValueError):
                transport.send(host, method, path, b"", {})
        self.https.assert_not_called()

    def test_unsigned_or_misdirected_upload(self):
        for url in (f"http://{STORE}/x?q", f"https://{STORE}/x", f"https://{STORE}/x?q#fragment",
                    f"https://{STORE}.invalid/x?q", f"https://{STORE}@other.invalid/x?q"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                transport.put(dict(upload("x"), signed_urls=[url]), b"test")
        for header in ({"HoSt": "other.invalid"}, {"Authorization": "dummy"}, {"Cookie": "dummy"}):
            with self.subTest(header=header), self.assertRaises(ValueError):
                transport.put(dict(upload("x"), required_headers=header), b"test")
        self.https.assert_not_called()

    def test_missing_or_malformed_key(self):
        self.env.clear()
        for key in (None, " ", "two words", "dummy\nextra"):
            if key is not None:
                self.env["TABPFN_TOKEN"] = key
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "TABPFN_TOKEN"):
                transport.api("get_settings")
        self.https.assert_not_called()

    def test_service_limits_checked_before_quote(self):
        for field in LIMITS:
            limits = LIMITS.copy()
            limits[field] -= 1
            self.replies(dict(SETTINGS, model_limits={"v4": limits}))
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "limits"):
                model.run(self.rows, DAY, live=True)
        self.assertEqual(self.https.call_count, len(LIMITS))

    def test_cost_outside_budget_before_upload(self):
        values = (-1, 50001, True, None, "1")
        for value in values:
            self.replies(SETTINGS, {"estimated_cost": value})
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "ceiling"):
                model.run(self.rows, DAY, live=True)
        self.assertEqual(self.https.call_count, 2 * len(values))

    def test_csv_dimensions_and_order_must_match_the_quote(self):
        x, y, test = b"a,b\n1,2\n3,4\n", b"y\n4\n8\n", b"a,b\n3,6\n"
        for args in ((x, y, test, 1, 2, 1), (x, y, test, 2, 1, 1), (x, y, test, 2, 2, False),
                     (x, b"y\n1\n", test, 2, 2, 1), (x, y, b"b,a\n6,3\n", 2, 2, 1),
                     (x, y, b"a,b\n6\n", 2, 2, 1), (x, y, b"a,b\n6,NaN\n", 2, 2, 1)):
            with self.subTest(dims=args[3:]), self.assertRaises(ValueError):
                transport.regress(*args)
        self.https.assert_not_called()

    def test_uploaded_bytes_checked_before_quote_including_target(self):
        x, y, test = b"a\n1\n2\n", b"y\n3\n5\n", b"a\n6\n"
        for limit in (None, True, len(x) + len(y) - 1):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "size"):
                self.replies(dict(SETTINGS, dataset_max_size_bytes=limit))
                transport.regress(x, y, test, 2, 1, 1)
        self.assertEqual(self.https.call_count, 3)

    def test_unexpected_settings_or_reply_format_cannot_start_an_upload(self):
        for bad in ([], None, {}, {"model_limits": {"v4": {"max_cols": 3}}}):
            with self.subTest(bad=bad), self.assertRaises((ValueError, RuntimeError)):
                self.replies(bad)
                model.run(self.rows, DAY, live=True)
        self.assertEqual(self.https.call_count, 4)

    def test_reject_invalid_target_destination_before_first_training_upload(self):
        self.replies({"train_set_upload_id": "train", "x_train_info": upload("x"),
                      "y_train_info": dict(upload("y"), signed_urls=[])})
        with self.assertRaisesRegex(ValueError, "upload"):
            transport.train_regression(b"x\n1\n", b"y\n2\n")
        self.https.assert_called_once()

    def test_missing_upload_identifiers_stop_before_sending_data(self):
        self.replies({"x_train_info": upload("x"), "y_train_info": upload("y")})
        with self.assertRaisesRegex(RuntimeError, "job ID"):
            transport.train_regression(b"x\n1\n", b"y\n2\n")
        self.replies({"test_set_upload_id": None, "x_test_info": upload("q")})
        with self.assertRaisesRegex(RuntimeError, "job ID"):
            transport.predict_regression("fit", b"x\n3\n")
        self.assertEqual(self.https.call_count, 2)

    def test_small_anonymous_csv_fits_and_predicts_without_polling(self):
        from lossdesk import portable

        rows = [dict(time_id=i, test_load=i, private_label=label)
                for i, label in enumerate([1, 4, 9, 16, None], 1)]
        digest = portable.review(rows, "private_label")["digest"]
        self.https.assert_not_called()
        x = b"f0\n1.0\n2.0\n3.0\n4.0\n"
        y = b"y\n1.0\n4.0\n9.0\n16.0\n"
        test = b"f0\n5.0\n"
        meta = {"billing_model_version": "v4", "n_estimators": 4, "execution_mode": "standard"}
        connections = self.replies(
            dict(SETTINGS, dataset_max_size_bytes=len(x) + len(y)), {"estimated_cost": 12000},
            {"train_set_upload_id": "train", "x_train_info": upload("x"), "y_train_info": upload("y")},
            204, 204, {"status": "completed", "fitted_train_set_id": "fit"},
            {"test_set_upload_id": "test", "x_test_info": upload("q")}, 204,
            {"metadata": {**meta, "private_field": "ignored"}, "prediction": [21.0]},
        )
        result = portable.predict(rows, "private_label", live=True, approve=digest)
        self.assertEqual(result["predictions"], [21.0])
        self.assertEqual(result["estimated_tokens"], 12000)
        uploaded = [connections[i].request.call_args.kwargs["body"] for i in (3, 4, 7)]
        self.assertEqual(uploaded, [x, y, test])
        transport.time.sleep.assert_not_called()

    def test_incompatible_prediction_settings_are_not_published(self):
        for extra in ({"n_estimators": 8}, {"execution_mode": "thinking"}):
            self.replies({"test_set_upload_id": "t", "x_test_info": upload("q")}, 204,
                         {"prediction": [12.0], "metadata": {"billing_model_version": "v4", **extra}})
            with self.subTest(extra=extra), self.assertRaisesRegex(RuntimeError, "quoted"):
                transport.predict_regression("fit", b"x\n3\n")

    def test_changed_training_or_query_never_leaves_process(self):
        for index, field, omit in ((0, "tail", False), (1, "delta", False),
                                   (-1, "level", False), (-1, "tail", True)):
            rows = self.rows.copy()
            rows[index] = dict(rows[index], **{field: 888})
            with self.subTest(index=index, field=field, omit=omit), self.assertRaisesRegex(
                    ValueError, "differs from reviewed"):
                model.run(rows, DAY, omit=omit, live=True)
        self.https.assert_not_called()

    def test_invalid_or_late_data_fail_before_transport(self):
        for index, field, value in (
            (0, "delta", float("inf")), (-1, "tail", float("nan")), (-1, "last", True),
            (-1, "last", "2.0"), (-1, "latest", "09:45"), (-1, "last_start", "09:30"),
            (-1, "known", 31), (-1, "hour", 22), (12, "day", "2024-01-01"),
        ):
            rows = self.rows.copy()
            rows[index] = dict(rows[index], **{field: value})
            with self.subTest(index=index, field=field, value=value), self.assertRaisesRegex(
                    ValueError, "finite|observation|chronological"):
                model.run(rows, DAY, live=True)
        self.https.assert_not_called()

    def test_incomplete_days_or_constant_training_target_fail_before_transport(self):
        for rows, reason in ((self.rows[:-1], "row count"), (self.rows[1:], "Incomplete day"),
                             ([dict(r, delta=0) for r in self.rows], "continuous")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                model.run(rows, DAY, live=True)
        self.https.assert_not_called()

    def test_exposed_outcome_or_unreviewed_feature_list_rejected(self):
        training, query = model.split(self.rows, DAY)
        self.assertTrue(all({"actual", "delta"}.isdisjoint(r) for r in query))
        for field in ("actual", "delta"):
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, "exposed outcome"):
                    model.check(training, [dict(q, **{field: 2}) for q in query], model.FEATURES)
                with self.assertRaisesRegex(ValueError, "Unreviewed columns"):
                    model.check(training, query, model.FEATURES + (field,))
        self.https.assert_not_called()

    def test_unconfirmed_version_and_invalid_predictions_are_not_reported(self):
        self.transaction(version="other")
        with self.assertRaisesRegex(RuntimeError, "Unconfirmed"):
            model.run(self.rows, DAY, live=True)
        for values in ([1] * 11, [float("inf")] * 12, [True] * 12, ["0"] * 12, [[1]] * 12):
            self.transaction(values=values)
            with self.assertRaisesRegex(ValueError, "regression reply"):
                model.run(self.rows, DAY, live=True)


if __name__ == "__main__":
    unittest.main()
