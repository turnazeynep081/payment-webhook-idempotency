#!/usr/bin/env python3
"""Three dedupe strategies over a recorded payment webhook stream.

The input is an ndjson file with one delivery per line, in arrival order::

    {"event_id": "...", "delivered_at": "...", "sign": "...", "payload": {...}}

Three strategies answer the same question -- how many times does one payment
get fulfilled -- using different keys:

    none      every final paid delivery fulfils
    event_id  a repeated event_id is a resend and is skipped, a fresh event_id
              about the same payment fulfils again
    order     one row per order_id in SQLite; the first claim wins, so the
              order is fulfilled once whatever the event_id says

Standard library only. Nothing here calls the network, and nothing is written
to disk unless a caller passes a database path.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

FINAL_PAID_STATUS = "paid"

#: Strategy name -> what it keys fulfilment on, for tables and JSON output.
STRATEGY_KEYS: dict[str, str] = {
    "none": "every arrival fulfils",
    "event_id": "event_id",
    "order": "order_id, first claim wins",
}

STRATEGIES: tuple[str, ...] = tuple(STRATEGY_KEYS)


class FixtureError(ValueError):
    """A delivery line is missing a field or carries an unusable value."""


def as_bool(value: object) -> bool:
    """Accept a real boolean or the two string literals, refuse the rest.

    ``bool("false")`` is True, which is how a stringified payload silently
    turns a non-final event into a final one.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise FixtureError(f"is_final is not boolean-like: {value!r}")


@dataclass(frozen=True)
class Delivery:
    """One arrival, in the order the endpoint received it."""

    event_id: str
    delivered_at: str
    order_id: str
    invoice_id: str
    status: str
    is_final: bool
    txid: str | None
    amount: str
    merchant_amount: str
    currency: str
    network: str
    updated_at: str

    @property
    def is_final_paid(self) -> bool:
        return self.is_final and self.status == FINAL_PAID_STATUS

    @classmethod
    def from_record(cls, record: dict) -> "Delivery":
        if not isinstance(record, dict):
            raise FixtureError("line is not a JSON object")
        payload = record.get("payload")
        if not isinstance(payload, dict):
            raise FixtureError("delivery has no payload object")

        def field(name: str, source: dict = payload) -> str:
            value = source.get(name)
            if value in (None, ""):
                raise FixtureError(f"missing field {name!r}")
            return str(value)

        return cls(
            event_id=field("event_id", record),
            delivered_at=field("delivered_at", record),
            order_id=field("order_id"),
            invoice_id=field("invoice_id"),
            status=field("payment_status"),
            is_final=as_bool(payload.get("is_final")),
            txid=payload.get("txid"),
            amount=field("amount"),
            merchant_amount=str(payload.get("merchant_amount", "")),
            currency=field("currency"),
            network=field("network"),
            updated_at=field("updated_at"),
        )


def load_deliveries(path: str | Path) -> list[Delivery]:
    """Read an ndjson delivery stream; arrival order is preserved as written."""
    deliveries: list[Delivery] = []
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise FixtureError(f"{path}:{lineno}: not valid JSON: {exc}") from exc
        try:
            deliveries.append(Delivery.from_record(record))
        except FixtureError as exc:
            raise FixtureError(f"{path}:{lineno}: {exc}") from exc
    if not deliveries:
        raise FixtureError(f"{path}: no deliveries")
    return deliveries


@dataclass(frozen=True)
class Record:
    """What one strategy decided about one arrival."""

    delivery: Delivery
    decision: str  # "fulfilled" | "skipped" | "recorded"
    reason: str

    def as_dict(self) -> dict:
        return {
            "event_id": self.delivery.event_id,
            "order_id": self.delivery.order_id,
            "delivered_at": self.delivery.delivered_at,
            "updated_at": self.delivery.updated_at,
            "status": self.delivery.status,
            "is_final": self.delivery.is_final,
            "decision": self.decision,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Outcome:
    """The result of running one strategy over one arrival stream."""

    strategy: str
    fulfilments: int
    records: tuple[Record, ...]

    @property
    def orders(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r.delivery.order_id for r in self.records))

    def fulfilled_orders(self) -> dict[str, str]:
        """order_id -> event_id that fulfilled it."""
        return {r.delivery.order_id: r.delivery.event_id
                for r in self.records if r.decision == "fulfilled"}

    def counts(self) -> dict[str, int]:
        result = {"fulfilled": 0, "skipped": 0, "recorded": 0}
        for record in self.records:
            result[record.decision] += 1
        return result


class OrderClaimStore:
    """One row per order; the first claim wins and every later claim loses.

    The row is written before the goods are handed over and moved to ``done``
    after, so a redelivery that arrives mid-flight finds the row in ``claimed``
    and still loses the claim.
    """

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS fulfilment (
        order_id     TEXT PRIMARY KEY,
        status       TEXT NOT NULL CHECK (status IN ('claimed', 'done')),
        event_id     TEXT NOT NULL,
        txid         TEXT,
        claimed_at   TEXT NOT NULL,
        completed_at TEXT
    );
    """

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(self.SCHEMA)
        self.conn.commit()

    def claim(self, order_id: str, event_id: str, claimed_at: str,
              txid: str | None = None) -> bool:
        """Return True for the caller that inserted the row, False for losers."""
        cursor = self.conn.execute(
            "INSERT INTO fulfilment (order_id, status, event_id, txid, claimed_at) "
            "VALUES (?, 'claimed', ?, ?, ?) ON CONFLICT (order_id) DO NOTHING",
            (order_id, event_id, txid, claimed_at),
        )
        self.conn.commit()
        return cursor.rowcount == 1

    def complete(self, order_id: str, completed_at: str) -> None:
        self.conn.execute(
            "UPDATE fulfilment SET status = 'done', completed_at = ? "
            "WHERE order_id = ? AND status = 'claimed'",
            (completed_at, order_id),
        )
        self.conn.commit()

    def state(self, order_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT status FROM fulfilment WHERE order_id = ?", (order_id,)).fetchone()
        return row["status"] if row else None

    def claimed_by(self, order_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT event_id FROM fulfilment WHERE order_id = ?", (order_id,)).fetchone()
        return row["event_id"] if row else None

    def rows(self) -> list[dict]:
        return [dict(row) for row in
                self.conn.execute("SELECT * FROM fulfilment ORDER BY order_id")]

    def close(self) -> None:
        self.conn.close()


def no_dedupe(deliveries: Iterable[Delivery]) -> Outcome:
    """Fulfil on every final paid arrival."""
    records = []
    fulfilments = 0
    for delivery in deliveries:
        if delivery.is_final_paid:
            fulfilments += 1
            records.append(Record(delivery, "fulfilled", "no dedupe: every final paid arrival fulfils"))
        else:
            records.append(Record(delivery, "recorded", "not a final paid event"))
    return Outcome("none", fulfilments, tuple(records))


def event_id_dedupe(deliveries: Iterable[Delivery]) -> Outcome:
    """Skip a repeated event_id, fulfil on the first delivery of each new one."""
    records = []
    fulfilments = 0
    seen: set[str] = set()
    for delivery in deliveries:
        if delivery.event_id in seen:
            records.append(Record(delivery, "skipped", "duplicate event_id, treated as a resend"))
        elif delivery.is_final_paid:
            fulfilments += 1
            records.append(Record(delivery, "fulfilled", "first delivery carrying this event_id"))
        else:
            records.append(Record(delivery, "recorded", "not a final paid event"))
        seen.add(delivery.event_id)
    return Outcome("event_id", fulfilments, tuple(records))


def order_claim(deliveries: Iterable[Delivery],
                store: OrderClaimStore | None = None) -> Outcome:
    """Claim the order before the goods, mark it done after; first claim wins.

    Passing an existing ``store`` runs the stream against state that is already
    there, which is how the idempotency test replays the same file twice.
    """
    store = store if store is not None else OrderClaimStore()
    records = []
    fulfilments = 0
    for delivery in deliveries:
        if not delivery.is_final_paid:
            records.append(Record(delivery, "recorded", "not a final paid event"))
            continue
        if store.claim(delivery.order_id, delivery.event_id,
                       delivery.delivered_at, delivery.txid):
            store.complete(delivery.order_id, delivery.delivered_at)
            fulfilments += 1
            records.append(Record(delivery, "fulfilled", "won the first claim on this order_id"))
        else:
            records.append(Record(
                delivery, "skipped",
                f"order already claimed by {store.claimed_by(delivery.order_id)} "
                f"(status={store.state(delivery.order_id)})"))
    return Outcome("order", fulfilments, tuple(records))


_STRATEGIES = {
    "none": no_dedupe,
    "event_id": event_id_dedupe,
    "order": order_claim,
}


def run(deliveries: Iterable[Delivery], strategy: str,
        store: OrderClaimStore | None = None) -> Outcome:
    """Run one named strategy and return its outcome."""
    try:
        function = _STRATEGIES[strategy]
    except KeyError:
        raise ValueError(f"unknown strategy {strategy!r}, expected one of {STRATEGIES}") from None
    if strategy == "order":
        return function(deliveries, store)
    return function(deliveries)


def count_fulfilments(deliveries: Iterable[Delivery], strategy: str,
                      store: OrderClaimStore | None = None) -> int:
    """The number of times the stream would be fulfilled under ``strategy``."""
    return run(deliveries, strategy, store).fulfilments


def compare(deliveries: Sequence[Delivery]) -> dict[str, int]:
    """Fulfilment count per strategy over the same arrivals, in a fixed order."""
    return {name: count_fulfilments(deliveries, name) for name in STRATEGIES}
