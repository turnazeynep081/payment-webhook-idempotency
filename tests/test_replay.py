"""Tests for replay.py: the default table, the flags and determinism.

Runs the CLI as a subprocess with the same interpreter, from the repository
root, so the exit code and the printed output are what a caller sees.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "replay.py", *args],
                          cwd=REPO_ROOT, capture_output=True, text=True)


class DefaultRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.result = run()

    def test_exit_code_is_zero(self) -> None:
        self.assertEqual(self.result.returncode, 0, self.result.stderr)

    def test_the_table_prints_three_two_one(self) -> None:
        lines = [line.split() for line in self.result.stdout.splitlines()]
        counts = {row[0]: row[-1] for row in lines
                  if row and row[0] in ("none", "event_id", "order")}
        self.assertEqual(counts, {"none": "3", "event_id": "2", "order": "1"})

    def test_the_hero_order_trace_is_present(self) -> None:
        self.assertIn("ORD-7734-2041 received 3 final paid arrivals", self.result.stdout)
        self.assertIn("evt-2041-d4", self.result.stdout)

    def test_two_runs_print_the_same_bytes(self) -> None:
        self.assertEqual(self.result.stdout, run().stdout)


class FlagTests(unittest.TestCase):
    def test_json_lists_every_strategy_with_matching_counts(self) -> None:
        result = run("--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["deliveries"], 10)
        self.assertEqual({name: block["fulfilments"]
                          for name, block in payload["strategies"].items()},
                         {"none": 3, "event_id": 2, "order": 1})
        self.assertEqual(len(payload["strategies"]["order"]["records"]), 10)

    def test_strategy_flag_prints_one_decision_per_arrival(self) -> None:
        for name, fulfilments in (("none", 3), ("event_id", 2), ("order", 1)):
            with self.subTest(strategy=name):
                result = run("--strategy", name)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"strategy: {name}", result.stdout)
                self.assertIn(f"{fulfilments} fulfilment(s)", result.stdout)

    def test_order_strategy_writes_to_the_given_database(self) -> None:
        db = REPO_ROOT / "tests" / "_tmp_claim.sqlite"
        if db.exists():
            db.unlink()
        try:
            result = run("--strategy", "order", "--db", str(db))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(db.exists())
        finally:
            if db.exists():
                db.unlink()

    def test_an_unknown_strategy_is_rejected(self) -> None:
        self.assertEqual(run("--strategy", "uuid").returncode, 2)

    def test_a_missing_fixture_exits_with_two(self) -> None:
        result = run("--fixtures", "fixtures/nope.ndjson")
        self.assertEqual(result.returncode, 2)
        self.assertIn("error:", result.stderr)


if __name__ == "__main__":
    unittest.main()
