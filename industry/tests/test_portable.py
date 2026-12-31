"""Verify the external-table path without credentials or network access."""
import copy
import csv
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lossdesk import portable


def example():
    return [dict(time_id=i, load_mw=i*2, reserve_mw=10-i, error_mw=v)
            for i, v in enumerate([3, -2, 1, 0, None, None], 1)]


class TableTests(unittest.TestCase):
    def setUp(self):
        self.net = self.enterContext(patch("lossdesk.transport.send", side_effect=AssertionError))
        self.model = self.enterContext(patch("lossdesk.transport.regress"))
        self.model.return_value = ([1.5, -2.0], {"billing_model_version": "v4"}, 12000)
        self.rows = example()
        self.digest = portable.review(self.rows, "error_mw")["digest"]

    def test_numeric_csv_and_json_have_identical_payloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Sample Table.csv"
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                w = csv.DictWriter(stream, fieldnames=self.rows[0])
                w.writeheader()
                w.writerows(self.rows)
            summary = portable.review(portable.read_csv(path), "error_mw")
        self.assertEqual(summary["digest"], self.digest)
        self.assertEqual(summary["columns"], ["load_mw", "reserve_mw"])
        self.assertEqual((summary["training"], summary["queries"]), (4, 2))
        self.assertEqual(summary["tabpfn_calls"], 0)
        self.model.assert_not_called()
        self.net.assert_not_called()

    def test_prediction_uploads_only_features_and_historical_labels(self):
        result = portable.predict(self.rows, "error_mw", live=True, approve=self.digest)
        x, y, test, n, width, m = self.model.call_args.args
        self.assertEqual((n, width, m), (4, 2, 2))
        self.assertEqual(y, b"y\n3.0\n-2.0\n1.0\n0.0\n")
        self.assertEqual(list(csv.reader(io.StringIO(test.decode()))),
                         [["f0", "f1"], ["10.0", "5.0"], ["12.0", "4.0"]])
        self.assertEqual(x.splitlines()[0], test.splitlines()[0])
        self.assertEqual(len(x.splitlines()), 5)
        self.assertNotIn(b"mw", x + y + test)
        self.assertEqual(result["predictions"], [1.5, -2.0])
        self.assertEqual(result["confirmed_model"], "v4")
        self.model.assert_called_once()

    def test_review_is_bound_to_labels_features_order_and_target(self):
        for field in ("load_mw", "reserve_mw", "error_mw", "time_id"):
            changed = copy.deepcopy(self.rows)
            changed[0][field] -= 1
            with self.subTest(field=field), self.assertRaises(ValueError):
                portable.predict(changed, "error_mw", live=True, approve=self.digest)
        for options in ({}, {"approve": self.digest}, {"live": True},
                        {"live": True, "approve": "x"*64}):
            with self.assertRaises(ValueError):
                portable.predict(self.rows, "error_mw", **options)
        self.model.assert_not_called()

    def test_stop_if_features_or_target_are_unsafe(self):
        for field, value in (("time_id", 1), ("load_mw", True), ("reserve_mw", float("inf")),
                             ("reserve_mw", 10**400), ("error_mw", "3"), ("load_mw", None),
                             ("error_mw", None), ("error_mw", float("nan"))):
            changed = copy.deepcopy(self.rows)
            changed[1][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                portable.review(changed, "error_mw")
        for invalid in (self.rows[:4], self.rows[1:], self.rows[::-1],
                        [dict(r, leak=r["error_mw"] or 0) for r in self.rows],
                        [dict(r, extra=1) for r in self.rows[:1]] + self.rows[1:]):
            with self.assertRaises(ValueError):
                portable.review(invalid, "error_mw")
        self.model.assert_not_called()

    def test_broken_csv_cannot_silently_change_a_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.csv"
            for data in (b"Load,load,target\n1,2,3", b"v,y\n1,2,3", b"v,y\n1",
                         b"v,y\n=1,0", b"v,y\n1,NaN", b'v,y\n"1,2', b"v,y\n1,\xff"):
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    portable.read_csv(path)

    def test_other_schema_and_no_time_column(self):
        rows = [dict(x=r["load_mw"], y=r["error_mw"]) for r in self.rows]
        summary = portable.review(rows, "y")
        self.assertFalse(summary["ordered"])
        self.assertEqual(summary["columns"], ["x"])
        self.assertNotEqual(summary["digest"], self.digest)
        self.model.assert_not_called()

    def test_invalid_provider_replies_never_become_forecasts(self):
        good = {"billing_model_version": "v4"}
        for reply in (([3], good, 10), ([3, False], good, 10), ([2, float("nan")], good, 10),
                      ([3, 0], {}, 10), ([3, 0], good, -1), ([3, 0], good, 50001)):
            self.model.return_value = reply
            with self.assertRaises(ValueError):
                portable.predict(self.rows, "error_mw", live=True, approve=self.digest)
