"""Verify the SAP profile boundary independently of the model and any SAP tenant."""

import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from lossdesk import sap


DAY = "2026-07-01"
BOOK = "000000000000000101"


def booked_response():
    """Independent BAPIISUPROVAL2 example. The last interval crosses midnight."""
    rows = []
    for i in range(48):
        rows.append({
            "PROFILE": BOOK,
            "DATEFROM": "20260701", "TIMEFROM": f"{12 + i // 4:02}{i % 4 * 15:02}00",
            "FROMOFFSET": "+02",
            "DATETO": "20260702" if i == 47 else "20260701",
            "TIMETO": f"{(12 + (i + 1) // 4) % 24:02}{(i + 1) % 4 * 15:02}00",
            "TOOFFSET": "+02", "VALUE": "208.00", "STATUS": "01", "UNIT": "MW",
        })
    return {"PROFILEVALUES": rows, "RETURN": [{"TYPE": "S"}]}


class PositionTest(unittest.TestCase):
    def test_hourly_revision_preserves_quarterly_shape_and_mw(self):
        base = [200.0, 201.0, 199.0, 202.0] * 12
        target = sap.revise(base, [12.0, -5.0] + [0.0] * 10)
        self.assertEqual(target[:8], [212, 213, 211, 214, 195, 196, 194, 197])
        self.assertEqual(target[8:], base[8:])
        gap = sap.propose(DAY, target, [208.0] * 4 + base[4:])
        self.assertEqual(gap[:8], [4, 5, 3, 6, -5, -5, -5, -5])
        self.assertEqual(sum(gap[:4]) / 4, 4.5)

    def test_signed_half_ticks_round_only_after_subtraction(self):
        forecast = [201.05, 200.95, 201.049, 200.951, 201.14, 201.15] * 8
        booked = [201, 201, 201, 201, 201.06, 201.09] * 8
        self.assertEqual(sap.propose(DAY, forecast, booked), [0.1, -0.1, 0, 0, 0.1, 0.1] * 8)
        target = sap.revise([0.3] * 48, [0.15] * 12)
        self.assertEqual(sap.propose(DAY, target, [0.4] * 48), [0.1] * 48)

    def test_bad_days_shapes_and_values_stop_the_whole_draft(self):
        for day in ("2026-02-29", "20260701", "2026-7-01", "2026-07-01T10:00", None):
            with self.subTest(day=day), self.assertRaises(ValueError):
                sap.propose(day, [200] * 48, [200] * 48)
        for curve in ([0] * 47, [0] * 49, [float("inf")] * 48, [float("nan")] * 48,
                      [True] * 48, ["1"] * 48, [None] * 48, None):
            with self.assertRaises(ValueError):
                sap.propose(DAY, [200] * 48, curve)
        with self.assertRaises(ValueError):
            sap.revise([200] * 48, [0] * 48)


class ProfileExchangeTest(unittest.TestCase):
    def test_read_request_and_projection(self):
        self.assertEqual(sap.get_request(DAY, BOOK), {
            "PROFILE": BOOK, "DATEFROM": "20260701", "TIMEFROM": "120000",
            "DATETO": "20260702", "TIMETO": "000000", "TIMEZONE": "CET", "STATUSUPDATE": " ",
        })
        self.assertEqual(sap.read_profile(DAY, BOOK, booked_response()), [208.0] * 48)
        for bad in ("101", "1" * 19, 101, "X" * 18):
            with self.assertRaises(ValueError):
                sap.get_request(DAY, bad)

    def test_rebase_after_partial_and_full_fills(self):
        current = booked_response()
        forecast = [212] * 48
        first = sap.review(DAY, forecast, current, at="09:45")
        self.assertEqual(first["proposal"], [4] * 48)
        current["PROFILEVALUES"][0]["VALUE"] = "211.00"
        current["PROFILEVALUES"][1]["VALUE"] = "212.00"
        current["PROFILEVALUES"][2]["VALUE"] = "214.00"
        update = sap.review(DAY, forecast, current, at="09:55")
        self.assertEqual(update["proposal"], [1, 0, -2] + [4] * 45)
        drafts = update["BAPI_ISUPROFILE_IMPORT"]
        self.assertEqual(drafts["position"]["PROFILEVALUES"][2], {
            "PROFILE": "000000000000000103", "DATEFROM": "20260701",
            "TIMEFROM": "123000", "FROMOFFSET": "+02", "DATETO": "20260701",
            "TIMETO": "124500", "TOOFFSET": "+02", "VALUE": "-2.0",
            "STATUS": "02", "UNIT": "MW",
        })
        self.assertEqual(drafts["demand"]["PROFILEVALUES"][0]["PROFILE"], "000000000000000102")
        self.assertEqual(drafts["demand"]["PROFILEVALUES"][0]["VALUE"], "212")
        self.assertEqual(first["proposal"][0], 4)

    def test_cutoff_and_malformed_clock(self):
        for at in ("10:00", "10:01", "20:30", "09:60", "09:59Z", "9:45"):
            with self.subTest(at=at), self.assertRaises(ValueError):
                sap.review(DAY, [212.0] * 48, booked_response(), at=at)
        self.assertEqual(sap.review(DAY, [208] * 48, booked_response(), at="09:59")["proposal"],
                         [0] * 48)

    def test_misaligned_profiles_and_invalid_values(self):
        changes = dict(PROFILE=sap.POSITION, DATEFROM="20260702", TIMEFROM="120001",
                       FROMOFFSET="+01", DATETO="20260702", TIMETO="121501",
                       TOOFFSET="+01", UNIT="MWH", STATUS="02")
        for key, value in [*changes.items(), *(("VALUE", v) for v in
                           ("NaN", "1e2", "2,05", "", 0, "9" * 32, "1.00000000000000001"))]:
            response = booked_response()
            response["PROFILEVALUES"][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                sap.review(DAY, [200] * 48, response, at="09:45")
        rows = booked_response()["PROFILEVALUES"]
        for bad in (rows[:-1], rows + rows[:1], rows[::-1], rows[:1] + rows[:-1]):
            with self.assertRaises(ValueError):
                sap.read_profile(DAY, BOOK, {"RETURN": [], "PROFILEVALUES": bad})

    def test_missing_status_and_bapi_errors_fail_closed(self):
        response = booked_response()
        del response["RETURN"]
        with self.assertRaises(ValueError):
            sap.read_profile(DAY, BOOK, response)
        for message in ("A", "E", "W", "X", "", None):
            response["RETURN"] = [{"TYPE": "I"}, {"TYPE": message}]
            with self.assertRaises(ValueError):
                sap.read_profile(DAY, BOOK, response)

    def test_local_offsets_and_midnight_rollover(self):
        for day, offset, tomorrow in (
            ("2026-03-28", "+01", "20260329"), ("2026-03-29", "+02", "20260330"),
            ("2026-10-24", "+02", "20261025"), ("2026-10-25", "+01", "20261026"),
            ("2026-12-31", "+01", "20270101"), ("2024-02-29", "+01", "20240301"),
        ):
            with self.subTest(day=day):
                rows = sap.import_request(day, sap.DEMAND, [100.0] * 48)["PROFILEVALUES"]
                self.assertEqual(len(rows), 48)
                self.assertEqual({(r["FROMOFFSET"], r["TOOFFSET"]) for r in rows}, {(offset, offset)})
                self.assertEqual(rows[-1]["DATETO"], tomorrow)
                self.assertEqual(rows[-1]["TIMETO"], "000000")

    def test_cli_round_trip_no_network(self):
        output = io.StringIO()
        with (patch("sys.argv", ["sap", "--day", DAY, "--json"]), redirect_stdout(output),
              patch("socket.socket", side_effect=AssertionError("network access"))):
            sap.main()
        packet = json.loads(output.getvalue())
        self.assertEqual(packet["mode"], "simulation")
        self.assertEqual(packet["proposal"], [4.0] * 4 + [0.0] * 44)
        for draft in packet["BAPI_ISUPROFILE_IMPORT"].values():
            self.assertEqual(draft["XNOCOMMIT"], "X")
            self.assertEqual(len(draft["PROFILEVALUES"]), 48)
