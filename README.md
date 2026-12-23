# payment-webhook-idempotency

> **Live now:** the gateway answers and its Telegram bot **[@getkickdrop_bot](https://t.me/getkickdrop_bot)** is active — one free USDT spin a day for Kick viewers (USDT TRC-20 / ERC-20, no KYC). Third-party legacy build, not Heleket's official API.

A payment provider retries. Your endpoint receives the same `paid` event twice
with one `event_id`, then a third time with a fresh `event_id` because a second
worker picked the same invoice up. Nothing in the HTTP request distinguishes
those, so the order is fulfilled three times, twice or once depending only on
what the fulfilment is keyed on. This repository ships ten recorded deliveries
that contain that case, plus an out-of-order pair, and three dependency-free
strategies that count the damage.

## One command

```
python3 replay.py
```

```
payment-webhook-idempotency - offline replay of a recorded delivery stream
input: deliveries.ndjson - 10 deliveries, 3 orders, 3 final paid arrivals

fulfilments for the same arrivals, by strategy
strategy  key                         fulfilments
none      every arrival fulfils       3
event_id  event_id                    2
order     order_id, first claim wins  1
```

Python 3.10+, standard library only. No network, no keys, no tunnel, no
signature verification, nothing written to disk unless you pass `--db`.

## The same six arrivals, scored three ways

```
python3 replay.py --strategy order     # or none / event_id
```

```
delivered_at          event_id     status   final  none       event_id   order
2025-02-11T10:02:11Z  evt-2041-a1  process  no     recorded   recorded   recorded
2025-02-11T10:04:38Z  evt-2041-b2  check    no     recorded   recorded   recorded
2025-02-11T10:06:47Z  evt-2041-c3  paid     yes    fulfilled  fulfilled  fulfilled
2025-02-11T10:07:03Z  evt-2041-c3  paid     yes    fulfilled  skipped    skipped
2025-02-11T10:07:41Z  evt-2041-d4  paid     yes    fulfilled  fulfilled  skipped
2025-02-11T10:09:50Z  evt-2041-a1  process  no     recorded   skipped    recorded
```

Row 4 reuses `evt-2041-c3`: a resend, which only `event_id` catches. Row 5
carries the same `txid` under a fresh `evt-2041-d4`, which only the order claim
catches. Row 6 is a stale retry of row 1, delivered after the payment settled.

## Which key maps to which integration

| Strategy | Key | Where it is the right answer | What it still misses |
| --- | --- | --- | --- |
| `none` | nothing | the downstream path is already idempotent on its own (an upsert on the invoice row) | everything else; the count below is what leaks through |
| `event_id` | the provider's delivery id: an event object id or a per-delivery header | catching retries that reuse the id, which is what a retrying sender does | a second event object about the same payment: a different event type, or the same type with a fresh id, fulfils twice |
| `order` | your own `order_id` | the goods ship once per order: a licence key, a top-up, a parcel | nothing about the delivery; the order row is the claim, so the goods must still be idempotent on their own side |

An event id keys a delivery. The order keys a payment. Providers that retry
reuse the event id, and many emit more than one event object about one payment,
so a handler that dedupes on the id alone is correct only while the sender
sends exactly one event per payment.

The `order` strategy is a single `insert ... on conflict do nothing` on
`order_id` with a row state of `claimed` before the goods and `done` after, so
a redelivery that lands mid-flight finds the row and loses the claim. Replaying
the same file against the same store adds no second fulfilment;
`tests/test_dedupe.py` asserts that.

## Questions this file answers

- **payment webhook duplicate events** — what a resend and a concurrent
  duplicate look like on the wire, and why they are two different problems:
  `fixtures/deliveries.ndjson`.
- **webhook idempotency python**, standard library only — three strategies in
  `dedupe.py`, each returning the number of fulfilments for a stream.
- **webhook replay tool** — `python3 replay.py`, and a ndjson stream of your own
  through `--fixtures`; arrival order is taken as written, so an out-of-order
  retry is reproduced rather than sorted away.
- **local webhook testing without tunnel** — the input is a file, so nothing has
  to reach a public URL to be replayed.
- **does a duplicate paid webhook fulfil the order twice** — 3, 2 and 1, on the
  same ten deliveries.

## Where the deliveries come from

The deliveries are recorded from a legacy Heleket-compatible build, still online
at [heleket-invoice-archive.net/?mode=admin](https://heleket-invoice-archive.net/?mode=admin)
(open it in a browser). Every id, amount, txid and `sign` in the fixtures is
synthetic and was produced by `tools/build_fixtures.py`. The `sign` field is
carried so the records look like the arrivals they came from; this tool does not
verify it, and the tests only pin it against the published `replay-demo` key.
Signature edge cases live in
[heleket-webhook-signature](https://github.com/turnazeynep081/heleket-webhook-signature).

## Files

```text
README.md                  this file
SCOPE.md                   status and usage boundaries
LICENSE                    MIT
dedupe.py                  three strategies: none, event_id, order claim (SQLite)
replay.py                  CLI: the default table, --strategy, --json
fixtures/deliveries.ndjson ten deliveries, arrival order as recorded
tests/test_dedupe.py       counts 3/2/1, claim idempotency, out-of-order handling
tests/test_replay.py       the CLI: exit codes, flags, byte-identical reruns
tools/build_fixtures.py    regenerates the stream (nothing else writes it)
```

```text
python3 -m unittest discover -s tests
```

## Related

- [heleket-duplicate-webhooks](https://github.com/turnazeynep081/heleket-duplicate-webhooks)
  — the same duplicate class with the crash-after-claim walkthrough.
- [webhook-replay-harness](https://github.com/turnazeynep081/webhook-replay-harness)
  — a minimal replay over a generic stream.
- [heleket-invoice-archive](https://github.com/turnazeynep081/heleket-invoice-archive)
  — the dataset, contract docs and payout reconciliation.

## Live Telegram bot

The same gateway also has a Telegram bot: **@getkickdrop_bot** — one free USDT spin a day
for Kick viewers ($20–$500, USDT TRC-20 / ERC-20, no KYC). It is live, not an archive: the
bot issues the same invoice links this repo describes.
