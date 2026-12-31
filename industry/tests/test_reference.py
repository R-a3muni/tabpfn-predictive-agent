"""Run with python -I -S -B tests/test_reference.py to import reference.py alone."""

import sys
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lossdesk"))
    from reference import Revision, Snapshot, Window, resolve, select_revision
    sys.path.pop(0)
else:
    from lossdesk.reference import Revision, Snapshot, Window, resolve, select_revision


AT = datetime.fromisoformat("2024-02-20T09:45:00+01:00")
DELIVERY = Window("loss", AT.replace(hour=16, minute=0), 15, 4)
DAY_AHEAD = Snapshot(DELIVERY, AT - timedelta(days=1), (100,) * 4, "plan")
BOOK = Snapshot(DELIVERY, AT - timedelta(minutes=2), (120,) * 4, "book")
NEW = Snapshot(DELIVERY, AT, (135.5,) * 4, "revision")


class ReferenceTest(unittest.TestCase):
    def test_future_versions_cannot_displace_known_values(self):
        early = Revision(replace(NEW, stamp=AT.replace(minute=42), values=(205,)*4),
                         AT.replace(minute=43), "verified")
        late = Revision(replace(NEW, stamp=AT.replace(minute=44), values=(305,)*4),
                        AT.replace(minute=46), "verified")
        for versions in ((early,late),(late,early)):
            self.assertEqual(select_revision(DELIVERY,AT,versions),early)
            self.assertEqual(select_revision(DELIVERY,late.received,versions),late)
        self.assertIsNone(select_revision(DELIVERY,AT,(late,)))
        for bad in (replace(early, evidence="denied"),replace(early, evidence="unknown"),
                    replace(early, evidence="conflict"),
                    replace(early,snapshot=replace(early.snapshot,values=(1,)*4))):
            with self.assertRaises(ValueError):
                select_revision(DELIVERY,AT,(early,bad))
        future = replace(NEW,stamp=AT+timedelta(minutes=1))
        plain = resolve(DELIVERY,AT,DAY_AHEAD,BOOK,basis="original")
        self.assertEqual(resolve(DELIVERY,AT,DAY_AHEAD,BOOK,basis="original",updated=future),plain)

    def test_same_book_opposite_answers_and_one_lazy_estimate(self):
        estimate = Mock(return_value=NEW)
        args = DELIVERY, AT, DAY_AHEAD, BOOK
        old = resolve(*args, basis="original", estimate=estimate)
        self.assertEqual((old["gap_MW"], old["calls"]), ([-20] * 4, 0))
        with self.assertRaises(ValueError):
            resolve(*args, estimate=estimate)
        supplied = resolve(*args, basis="updated", updated=NEW, estimate=estimate)
        self.assertEqual((supplied["gap_MW"], supplied["calls"]), ([15.5] * 4, 0))
        estimate.assert_not_called()
        inferred = resolve(*args, basis="updated", estimate=estimate)
        estimate.assert_called_once_with()
        self.assertEqual(inferred, {**supplied, "calls": 1})
        self.assertEqual(inferred["book_at"], BOOK.stamp.isoformat())
        self.assertEqual(inferred["reference_at"], AT.isoformat())
        self.assertEqual(inferred["net_MWh"], 15.5)
        self.assertEqual(inferred["reference_source"], "revision")

    def test_reversed_sign_and_hidden_quarter_hour_exposure(self):
        book = replace(BOOK, values=(125.5, 145.5, 125.5, 145.5))
        result = resolve(DELIVERY, AT, DAY_AHEAD, book, basis="updated", updated=NEW, reverse=True)
        self.assertEqual(result["gap_MW"], [-10, 10, -10, 10])
        self.assertEqual((result["net_MWh"], result["gross_MWh"]), (0, 10))
        self.assertEqual(result["direction"], "book_minus_reference")

    def test_decimal_inputs_are_neither_binary_subtractions_nor_rounded_orders(self):
        plan = replace(DAY_AHEAD, values=(0.3, 101.05, 0.1, 0.001))
        book = replace(BOOK, values=(0.2, 101.1, 0.2, 0.0))
        result = resolve(DELIVERY, AT, plan, book, basis="original")
        self.assertEqual(result["gap_MW"], [0.1, -0.05, -0.1, 0.001])
        self.assertEqual((result["net_MWh"], result["gross_MWh"]), (-0.01225, 0.06275))

    def test_no_calls_for_bad_evidence_or_invalid_request(self):
        estimate = Mock(return_value=NEW)
        cases = [
            {"original": None}, {"book": None}, {"basis": None}, {"basis": "latest"},
            {"at": AT.replace(tzinfo=None)}, {"at": DELIVERY.start}, {"reverse": "no"},
            {"book": replace(BOOK, stamp=AT + timedelta(seconds=1))},
            {"original": replace(DAY_AHEAD, stamp=AT)},
            {"book": replace(BOOK, stamp=AT.replace(tzinfo=None))},
            {"updated": replace(NEW, stamp=DAY_AHEAD.stamp)},
            {"updated": replace(NEW, stamp=AT + timedelta(seconds=1))},
            {"max_age": timedelta(seconds=119)}, {"max_age": -1},
            {"book": replace(BOOK, unit="MWh")}, {"original": replace(DAY_AHEAD, source=" ")},
            {"book": replace(BOOK, values=())}, {"book": replace(BOOK, values=[120] * 4)},
        ]
        for value in (True, "0", None, float("nan"), float("-inf")):
            cases.append({"book": replace(BOOK, values=(0, 0, value, 0))})
        for changes in ({"asset": "wind"}, {"count": 3}, {"minutes": 60}, {"minutes": False},
                        {"start": DELIVERY.start + timedelta(minutes=15)}):
            cases.append({"book": replace(BOOK, window=replace(DELIVERY, **changes))})
        default = dict(window=DELIVERY, at=AT, original=DAY_AHEAD, book=BOOK,
                       basis="updated", estimate=estimate)
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                resolve(**(default | case))
        estimate.assert_not_called()

    def test_no_fallback_to_original_after_bad_estimate(self):
        for estimate in (None, lambda required: NEW, lambda: None, lambda: DAY_AHEAD,
                         lambda: replace(NEW, stamp=AT + timedelta(seconds=1))):
            with self.subTest(estimate=estimate), self.assertRaises(ValueError):
                resolve(DELIVERY, AT, DAY_AHEAD, BOOK, basis="updated", estimate=estimate)

    def test_offsets_compare_instants_and_exact_age_limit_is_valid(self):
        utc = timezone.utc
        other = replace(DELIVERY, start=DELIVERY.start.astimezone(utc))
        book = replace(BOOK, window=other, stamp=BOOK.stamp.astimezone(utc))
        result = resolve(DELIVERY, AT, DAY_AHEAD, book, basis="original", max_age=timedelta(minutes=2))
        self.assertEqual(result["net_MWh"], -20)
        later = replace(BOOK, stamp=AT.replace(tzinfo=utc))
        with self.assertRaises(ValueError):
            resolve(DELIVERY, AT, DAY_AHEAD, later, basis="original")

    def test_two_half_hours_with_a_later_revision_excluded(self):
        # Synthetic quantities isolate unit conversion and the receipt cutoff.
        at = datetime.fromisoformat("2026-02-02T09:45Z")
        window = Window("grid", at.replace(hour=20, minute=0), 30, 2)
        plan = Snapshot(window, datetime.fromisoformat("2026-02-01T11:30Z"), (100, 120), "original")
        book = Snapshot(window, at.replace(minute=16), (110, 125), "simulated purchase")
        new = Snapshot(window, book.stamp, (130, 119), "revision")
        old = resolve(window, at, plan, book, basis="original")
        self.assertEqual(old["gap_MW"], [-10, -5])
        result = resolve(window, at, plan, book, basis="updated", updated=new)
        self.assertEqual(result["gap_MW"], [20, -6])
        self.assertEqual((result["net_MWh"], result["gross_MWh"]), (7, 13))
        future = replace(book, stamp=at.replace(minute=46), values=(115, 124))
        with self.assertRaises(ValueError):
            resolve(window, at, plan, future, basis="updated", updated=new)


if __name__ == "__main__":
    unittest.main()
