"""Check the local reconstruction boundary without any operator records."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import predictions
from examples import replay
from lossdesk import desk, model
from tests.test_transport import DAY, panel, reviewed


class SourceOnly(unittest.TestCase):
    def test_booking_question_needs_a_forecast_basis(self):
        examples = Path(__file__).resolve().parents[1] / "proof" / "plans.json"
        counterexample = json.loads(examples.read_bytes())[2]
        self.assertEqual(counterexample["plan"]["route"], "forecast")
        with patch.object(desk, "read", return_value=[{}]), patch.object(desk, "forecast") as forecast:
            answer = desk.answer(counterexample["question"], host=counterexample["plan"],
                                 booked=228, as_of="09:45")
            forecast.assert_not_called()
        self.assertEqual(answer["plan"]["route"], "clarify")
        self.assertEqual(answer["tabpfn_calls"], 0)
        self.assertIn("published plan or the updated estimate", answer["answer"])

    def test_batch_pin_catches_changed_key_and_feature(self):
        source = panel()
        pins = json.loads(reviewed(source))
        rows = model.split(source, DAY)[1]
        model.check_queries(pins, rows, DAY)
        for field in ("day", model.FEATURES[0]):
            changed = [dict(row) for row in rows]
            changed[0][field] = "2030-01-01" if field == "day" else -123
            with self.assertRaises(ValueError):
                model.check_queries(pins, changed, DAY)
        with self.assertRaises(ValueError):
            model.check_queries(pins, rows, "2026")

    def test_default_preflight_never_predicts_or_writes(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "forecast.json"
            request = [(path, DAY, panel(), "correction")]
            with patch.object(predictions, "sources", return_value=([], {})), \
                    patch.object(predictions, "requests", return_value=request), \
                    patch.object(model, "run") as call, redirect_stdout(StringIO()):
                predictions.run("demo")
                self.assertFalse(path.exists())
                path.write_text("{}", encoding="utf-8")
                with self.assertRaises((KeyError, ValueError)):
                    predictions.run("demo", live=True)
                call.assert_not_called()
                self.assertEqual(path.read_bytes(), b"{}")

    def test_reject_inconsistent_or_late_morning(self):
        rows = [dict(day=d, hour=h, latest="08:50", last_start="08:30",
                     last="1", tail="2", base="3", observed_delta="0")
                for d in (*replay.HISTORY, replay.QUERY) for h in replay.HOURS]
        self.assertEqual(len(replay.prepare(rows, rows)), len(rows))
        rows[0]["latest"] = "08:51"
        with self.assertRaises(ValueError):
            replay.prepare(rows, rows)
        for r in rows:
            r["latest"] = "09:45"
        with self.assertRaises(ValueError):
            replay.prepare(rows, rows)
