"""Run: python -m unittest -v   (no API key or network needed: the client is a fake)."""
import datetime as dt
import importlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


class FakeMessages:
    def create(self, **k):
        usage = SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=5000,
                                cache_creation_input_tokens=0)
        return SimpleNamespace(model=k["model"], usage=usage, content=[])

    def stream(self, **k):
        raise NotImplementedError


class FakeClient:
    def __init__(self):
        self.messages = FakeMessages()


class CostLoggerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["COST_LOG"] = str(Path(self.tmp.name) / "usage.jsonl")
        import cost_logger
        self.cl = importlib.reload(cost_logger)

    def tearDown(self):
        self.tmp.cleanup()

    def test_cost_includes_cache_reads(self):
        # Sonnet: 1000 in at $3, 200 out at $15, 5000 cache reads at $0.30 per million
        self.assertAlmostEqual(self.cl.cost("claude-sonnet-4-5", 1000, 200, 5000), 0.0075)

    def test_unknown_model_is_never_undercounted(self):
        self.assertEqual(self.cl.price("some-future-model"), max(self.cl.PRICES.values()))

    def test_instrument_logs_every_call_once(self):
        client = self.cl.instrument(self.cl.instrument(FakeClient()))   # wrapping twice is harmless
        client.messages.create(model="claude-sonnet-4-5", max_tokens=10, messages=[])
        lines = self.cl.LOG.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        row = json.loads(lines[0])
        self.assertEqual(row["in"], 1000)
        self.assertEqual(row["cache_read"], 5000)

    def test_daily_line(self):
        self.cl.record("claude-haiku-4-5", {"input_tokens": 2_000_000, "output_tokens": 0}, caller="recap.summarise")
        self.cl.record("claude-sonnet-4-5", {"input_tokens": 1_000_000, "output_tokens": 0}, caller="clip_ranker.rank")
        line = self.cl.daily_line(dt.date.today())
        self.assertIn("Claude API today: $5.00 (2 calls)", line)
        self.assertIn("top: clip_ranker $3.00, recap $2.00", line)
        self.assertIn("by job: clips $3.00, recaps $2.00", line)

    def test_a_broken_log_never_raises(self):
        self.cl.LOG = Path(self.tmp.name)            # a folder, not a file: writing fails
        self.assertIsNone(self.cl.record("claude-sonnet-4-5", {"input_tokens": 1}))


if __name__ == "__main__":
    unittest.main()
