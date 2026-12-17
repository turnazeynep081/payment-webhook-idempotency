"""Tests for the three dedupe strategies, the claim store and the fixtures.

Standard library only, run from the repository root:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import dedupe  # noqa: E402

FIXTURE = REPO_ROOT / "fixtures" / "deliveries.ndjson"
HERO_ORDER = "ORD-7734-2041"
SIGNING_KEY = "replay-demo"


class FixtureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.deliveries = dedupe.load_deliveries(FIXTURE)

    def test_stream_shape(self) -> None:
        self.assertEqual(len(self.deliveries), 10)
        self.assertEqual(len({d.order_id for d in self.deliveries}), 3)
        self.assertEqual(sum(1 for d in self.deliveries if d.is_final_paid), 3)

    def test_arrival_order_is_preserved_as_written(self) -> None:
        stamps = [d.delivered_at for d in self.deliveries]
        self.assertEqual(stamps, sorted(stamps))

    def test_the_three_final_paid_arrivals_are_on_one_order(self) -> None:
        paid = [d for d in self.deliveries if d.is_final_paid]
        self.assertEqual({d.order_id for d in paid}, {HERO_ORDER})
        event_ids = [d.event_id for d in paid]
        self.assertEqual(len(event_ids), 3)
        self.assertEqual(len(set(event_ids)), 2, "one resend and one fresh event_id")

    def test_recorded_signatures_match_the_published_key(self) -> None:
        for line in FIXTURE.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            body = json.dumps(record["payload"], separators=(",", ":"), ensure_ascii=False)
            encoded = base64.b64encode(body.encode("utf-8")).decode("ascii")
            expected = hashlib.md5((encoded + SIGNING_KEY).encode("utf-8")).hexdigest()
            self.assertEqual(record["sign"], expected, record["event_id"])

    def test_missing_field_is_refused(self) -> None:
        with self.assertRaises(dedupe.FixtureError):
            dedupe.Delivery.from_record({"event_id": "e", "delivered_at": "t", "payload": {}})

    def test_stringified_is_final_is_refused(self) -> None:
        self.assertTrue(dedupe.as_bool("true"))
        self.assertFalse(dedupe.as_bool(False))
        with self.assertRaises(dedupe.FixtureError):
            dedupe.as_bool("yes")


class StrategyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.deliveries = dedupe.load_deliveries(FIXTURE)

    def test_the_three_strategies_give_three_two_one(self) -> None:
        counts = dedupe.compare(self.deliveries)
        self.assertEqual(dedupe.count_fulfilments(self.deliveries, "none"), 3)
        self.assertEqual(dedupe.count_fulfilments(self.deliveries, "event_id"), 2)
        self.assertEqual(dedupe.count_fulfilments(self.deliveries, "order"), 1)
        self.assertEqual(counts, {"none": 3, "event_id": 2, "order": 1})

    def test_unknown_strategy_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            dedupe.count_fulfilments(self.deliveries, "uuid")

    def test_no_dedupe_fulfils_every_final_paid_arrival(self) -> None:
        outcome = dedupe.no_dedupe(self.deliveries)
        self.assertEqual(outcome.fulfilments, 3)
        self.assertEqual(outcome.counts()["skipped"], 0)

    def test_event_id_dedupe_catches_the_resend_and_not_the_fresh_id(self) -> None:
        outcome = dedupe.event_id_dedupe(self.deliveries)
        skipped = {r.delivery.event_id for r in outcome.records if r.decision == "skipped"}
        self.assertEqual(outcome.fulfilments, 2)
        # the paid resend, the stale paid-side process retry, the stale fail-side one
        self.assertEqual(skipped, {"evt-2041-c3", "evt-2041-a1", "evt-2088-a1"})
        fulfilled = {r.delivery.event_id for r in outcome.records if r.decision == "fulfilled"}
        self.assertEqual(fulfilled, {"evt-2041-c3", "evt-2041-d4"})

    def test_order_claim_fulfils_the_order_once(self) -> None:
        store = dedupe.OrderClaimStore()
        outcome = dedupe.order_claim(self.deliveries, store)
        self.assertEqual(outcome.fulfilments, 1)
        self.assertEqual(outcome.fulfilled_orders(), {HERO_ORDER: "evt-2041-c3"})
        self.assertEqual(store.state(HERO_ORDER), "done")
        self.assertEqual(store.claimed_by(HERO_ORDER), "evt-2041-c3")
        store.close()

    def test_order_claim_skips_the_fresh_event_id_too(self) -> None:
        store = dedupe.OrderClaimStore()
        outcome = dedupe.order_claim(self.deliveries, store)
        skipped = {r.delivery.event_id for r in outcome.records if r.decision == "skipped"}
        self.assertIn("evt-2041-d4", skipped)
        self.assertIn("evt-2041-c3", skipped)
        store.close()


class ClaimStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = dedupe.OrderClaimStore()

    def tearDown(self) -> None:
        self.store.close()

    def test_only_the_first_claim_wins(self) -> None:
        self.assertTrue(self.store.claim("ORD-X", "evt-1", "t1"))
        self.assertFalse(self.store.claim("ORD-X", "evt-2", "t2"))
        self.assertEqual(self.store.claimed_by("ORD-X"), "evt-1")
        self.assertEqual(self.store.state("ORD-X"), "claimed")

    def test_a_claim_in_flight_still_beats_a_redelivery(self) -> None:
        self.assertTrue(self.store.claim("ORD-X", "evt-1", "t1"))
        # the goods have not been handed over yet (status stays 'claimed')
        self.assertFalse(self.store.claim("ORD-X", "evt-1", "t2"))
        self.store.complete("ORD-X", "t3")
        self.assertEqual(self.store.state("ORD-X"), "done")

    def test_replaying_the_same_stream_against_the_same_store_fulfils_nothing(self) -> None:
        deliveries = dedupe.load_deliveries(FIXTURE)
        first = dedupe.order_claim(deliveries, self.store)
        second = dedupe.order_claim(deliveries, self.store)
        self.assertEqual(first.fulfilments, 1)
        self.assertEqual(second.fulfilments, 0)
        self.assertEqual(len(self.store.rows()), 1)


class OutOfOrderTests(unittest.TestCase):
    """The two stale retries: arrival order contradicts the event timestamp."""

    def setUp(self) -> None:
        self.deliveries = dedupe.load_deliveries(FIXTURE)

    def _stale_retries(self) -> list:
        """A stale retry carries a payload timestamp older than its arrival."""
        return [d for d in self.deliveries if d.updated_at < d.delivered_at]

    def test_the_stream_contains_two_stale_retries(self) -> None:
        stale = self._stale_retries()
        self.assertEqual(len(stale), 2)
        self.assertEqual({d.event_id for d in stale}, {"evt-2088-a1", "evt-2041-a1"})
        self.assertEqual({d.order_id for d in stale},
                         {"ORD-7734-2088", "ORD-7734-2041"})

    def test_a_retry_after_a_terminal_fail_is_recorded_not_fulfilled(self) -> None:
        for name, expected in (("none", (3, 0)), ("event_id", (2, 1)), ("order", (3, 0))):
            with self.subTest(strategy=name):
                outcome = dedupe.run(self.deliveries, name)
                processed = [r for r in outcome.records
                             if r.delivery.order_id == "ORD-7734-2088"]
                self.assertTrue(all(r.decision != "fulfilled" for r in processed))
                got = (sum(1 for r in processed if r.decision == "recorded"),
                       sum(1 for r in processed if r.decision == "skipped"))
                self.assertEqual(got, expected)

    def test_the_order_claim_ignores_timestamps(self) -> None:
        store = dedupe.OrderClaimStore()
        forward = dedupe.order_claim(self.deliveries, store)
        store.close()

        store = dedupe.OrderClaimStore()
        reordered = sorted(self.deliveries, key=lambda d: d.delivered_at, reverse=True)
        backward = dedupe.order_claim(reordered, store)
        store.close()

        self.assertEqual(forward.fulfilments, 1)
        self.assertEqual(backward.fulfilments, 1)

    def test_out_of_order_does_not_change_the_counts(self) -> None:
        ordered = sorted(self.deliveries, key=lambda d: d.updated_at)
        self.assertEqual(dedupe.compare(self.deliveries),
                         dedupe.compare(ordered))


if __name__ == "__main__":
    unittest.main()
