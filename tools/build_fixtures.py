"""Regenerate fixtures/deliveries.ndjson.

    python3 tools/build_fixtures.py

The stream is committed, so a rebuild is only needed when the dataset itself
changes. Signatures use the published demo key ``replay-demo``;
``tests/test_dedupe.py`` pins them, so a hand edit cannot pass silently.
"""

import base64
import hashlib
import json
from pathlib import Path

KEY = "replay-demo"
OUT = Path(__file__).resolve().parents[1] / "fixtures" / "deliveries.ndjson"

INV = "3f9c1a70-5d2b-4a8e-9c17-0b6d4e2f8a31"


def rec(event_id, delivered_at, order_id, invoice_id, amount, merchant_amount,
        status, is_final, txid, updated_at, currency="USDT", network="TRON"):
    payload = {
        "type": "payment",
        "event_id": event_id,
        "invoice_id": invoice_id,
        "order_id": order_id,
        "amount": amount,
        "merchant_amount": merchant_amount,
        "currency": currency,
        "network": network,
        "payment_status": status,
        "is_final": is_final,
        "txid": txid,
        "updated_at": updated_at,
    }
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    enc = base64.b64encode(body.encode()).decode("ascii")
    sign = hashlib.md5((enc + KEY).encode()).hexdigest()
    return {"event_id": event_id, "delivered_at": delivered_at, "sign": sign, "payload": payload}


TX = "7d21f4c9a03b5e816f2c4d70b9e3a5128c6d0f4b7a29e615c83d1f40a7b9e263"

rows = [
    # ORD-7734-2088 -- a failed payment. The stale process retry arrives after
    # the terminal fail, i.e. out of order.
    rec("evt-2088-a1", "2025-02-11T09:31:20Z", "ORD-7734-2088", "8a1d6c40-2f75-4b93-8e0c-71d5b9a3f264",
        "24.00", "0.00", "process", False, None, "2025-02-11T09:31:20Z"),
    # ORD-7735-1140 -- never finalised.
    rec("evt-1140-a1", "2025-02-11T09:39:14Z", "ORD-7735-1140", "c4e08b12-6a3f-47d5-91be-2f8a70c6d593",
        "310.00", "0.00", "process", False, None, "2025-02-11T09:39:14Z"),
    rec("evt-2088-f9", "2025-02-11T09:44:57Z", "ORD-7734-2088", "8a1d6c40-2f75-4b93-8e0c-71d5b9a3f264",
        "24.00", "0.00", "fail", True, None, "2025-02-11T09:44:57Z"),
    # out-of-order #1: a retry of the 09:31:20 process, delivered after the fail
    rec("evt-2088-a1", "2025-02-11T09:47:02Z", "ORD-7734-2088", "8a1d6c40-2f75-4b93-8e0c-71d5b9a3f264",
        "24.00", "0.00", "process", False, None, "2025-02-11T09:31:20Z"),
    # ORD-7734-2041 -- the order with three final paid deliveries.
    rec("evt-2041-a1", "2025-02-11T10:02:11Z", "ORD-7734-2041", INV,
        "96.00", "0.00", "process", False, None, "2025-02-11T10:02:11Z"),
    rec("evt-2041-b2", "2025-02-11T10:04:38Z", "ORD-7734-2041", INV,
        "96.00", "93.12", "check", False, TX, "2025-02-11T10:04:38Z"),
    rec("evt-2041-c3", "2025-02-11T10:06:47Z", "ORD-7734-2041", INV,
        "96.00", "93.12", "paid", True, TX, "2025-02-11T10:06:47Z"),
    # same event_id, one minute later: the provider's resend, re-serialised
    # with a refreshed updated_at and otherwise identical body
    rec("evt-2041-c3", "2025-02-11T10:07:03Z", "ORD-7734-2041", INV,
        "96.00", "93.12", "paid", True, TX, "2025-02-11T10:07:03Z"),
    # fresh event_id, same txid: a second worker picking up the same payment
    rec("evt-2041-d4", "2025-02-11T10:07:41Z", "ORD-7734-2041", INV,
        "96.00", "93.12", "paid", True, TX, "2025-02-11T10:07:41Z"),
    # out-of-order #2: a retry of the 10:02:11 process, delivered after the paid
    rec("evt-2041-a1", "2025-02-11T10:09:50Z", "ORD-7734-2041", INV,
        "96.00", "0.00", "process", False, None, "2025-02-11T10:02:11Z"),
]

OUT.parent.mkdir(parents=True, exist_ok=True)
with OUT.open("w", encoding="utf-8", newline="\n") as fh:
    for row in rows:
        fh.write(json.dumps(row, separators=(",", ":"), ensure_ascii=False) + "\n")
print(f"wrote {len(rows)} deliveries to {OUT}")
