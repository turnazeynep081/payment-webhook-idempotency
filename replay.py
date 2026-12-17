#!/usr/bin/env python3
"""Replay a recorded payment webhook stream and count the fulfilments.

Default:

    python3 replay.py

prints the same ten deliveries scored under three dedupe strategies
(``none``, ``event_id``, ``order``) followed by the arrival trace for the
order that carries three final paid deliveries. Output is deterministic:
two runs produce the same bytes.

Options:

    --strategy none|event_id|order   one strategy, delivery by delivery
    --json                           machine-readable, all strategies
    --fixtures PATH                  another ndjson stream, arrival order kept
    --db PATH                        SQLite file for the order claim (default
                                     in-memory, nothing is written)

Standard library only, no network.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import dedupe
from dedupe import STRATEGIES, STRATEGY_KEYS, OrderClaimStore

REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_FIXTURES = REPO_ROOT / "fixtures" / "deliveries.ndjson"


def _table(rows: list[list[str]], gap: int = 2) -> str:
    """Left-align every column to its widest cell; deterministic widths."""
    if not rows:
        return ""
    widths = [max(len(row[col]) for row in rows) for col in range(len(rows[0]))]
    lines = []
    for row in rows:
        cells = [cell.ljust(widths[col]) for col, cell in enumerate(row)]
        lines.append((" " * gap).join(cells).rstrip())
    return "\n".join(lines)


def strategy_table(deliveries: list) -> str:
    rows = [["strategy", "key", "fulfilments"]]
    for name in STRATEGIES:
        rows.append([name, STRATEGY_KEYS[name],
                     str(dedupe.count_fulfilments(deliveries, name))])
    return _table(rows)


def hero_order(deliveries: list) -> str | None:
    """The order with the most final paid arrivals, or None when there is none."""
    paid: list[str] = []
    for delivery in deliveries:
        if delivery.is_final_paid and delivery.order_id not in paid:
            paid.append(delivery.order_id)
    if not paid:
        return None
    return max(paid, key=lambda order: sum(
        1 for d in deliveries if d.order_id == order and d.is_final_paid))


def arrival_trace(deliveries: list, order_id: str) -> str:
    rows = [["delivered_at", "event_id", "status", "final"] + list(STRATEGIES)]
    outcomes = {name: dedupe.run(deliveries, name) for name in ("event_id", "order", "none")}
    for index, delivery in enumerate(deliveries):
        if delivery.order_id != order_id:
            continue
        decisions = [outcomes[name].records[index].decision for name in STRATEGIES]
        rows.append([
            delivery.delivered_at, delivery.event_id, delivery.status,
            "yes" if delivery.is_final else "no",
        ] + decisions)
    return _table(rows)


def render_default(deliveries: list, fixture: Path) -> str:
    orders = len({d.order_id for d in deliveries})
    final_paid = sum(1 for d in deliveries if d.is_final_paid)
    out = [
        "payment-webhook-idempotency - offline replay of a recorded delivery stream",
        f"input: {fixture.name} - {len(deliveries)} deliveries, {orders} orders, "
        f"{final_paid} final paid arrivals",
        "",
        "fulfilments for the same arrivals, by strategy",
        strategy_table(deliveries),
    ]
    order_id = hero_order(deliveries)
    if order_id is not None:
        count = sum(1 for d in deliveries if d.order_id == order_id and d.is_final_paid)
        out += [
            "",
            f"{order_id} received {count} final paid arrivals for one payment:",
            arrival_trace(deliveries, order_id),
        ]
    counts = [dedupe.count_fulfilments(deliveries, name) for name in STRATEGIES]
    out += [
        "",
        f"the same payment is handed over {counts[0]} times with no key, "
        f"{counts[1]} times keyed on event_id, {counts[2]} time(s) keyed on the order.",
    ]
    return "\n".join(out)


def render_strategy(deliveries: list, strategy: str, store: OrderClaimStore | None) -> str:
    outcome = dedupe.run(deliveries, strategy, store)
    rows = [["delivered_at", "event_id", "order_id", "status", "final", "decision", "reason"]]
    for record in outcome.records:
        rows.append([
            record.delivery.delivered_at, record.delivery.event_id,
            record.delivery.order_id, record.delivery.status,
            "yes" if record.delivery.is_final else "no",
            record.decision, record.reason,
        ])
    counts = outcome.counts()
    return "\n".join([
        f"strategy: {strategy} (key: {STRATEGY_KEYS[strategy]})",
        _table(rows),
        "",
        f"{len(outcome.records)} arrivals, {counts['fulfilled']} fulfilment(s), "
        f"{counts['skipped']} skipped, {counts['recorded']} recorded",
    ])


def render_json(deliveries: list, fixture: Path,
                store: OrderClaimStore | None) -> str:
    payload = {
        "fixture": fixture.name,
        "deliveries": len(deliveries),
        "orders": sorted({d.order_id for d in deliveries}),
        "strategies": {},
    }
    for name in STRATEGIES:
        outcome = dedupe.run(deliveries, name, store if name == "order" else None)
        payload["strategies"][name] = {
            "key": STRATEGY_KEYS[name],
            "fulfilments": outcome.fulfilments,
            "counts": outcome.counts(),
            "records": [record.as_dict() for record in outcome.records],
        }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Replay a recorded payment webhook stream and count fulfilments.")
    parser.add_argument("--strategy", choices=STRATEGIES,
                        help="print one strategy, arrival by arrival")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable output for every strategy")
    parser.add_argument("--fixtures", default=str(DEFAULT_FIXTURES),
                        help="ndjson delivery stream (arrival order as written)")
    parser.add_argument("--db", default=None,
                        help="SQLite path for the order claim (default in-memory)")
    args = parser.parse_args(argv)

    fixture = Path(args.fixtures)
    try:
        deliveries = dedupe.load_deliveries(fixture)
    except (OSError, dedupe.FixtureError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    store = OrderClaimStore(args.db) if args.db else None
    try:
        if args.json:
            print(render_json(deliveries, fixture, store))
        elif args.strategy:
            print(render_strategy(deliveries, args.strategy, store))
        else:
            print(render_default(deliveries, fixture))
    finally:
        if store is not None:
            store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
