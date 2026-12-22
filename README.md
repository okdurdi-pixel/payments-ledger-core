# Ledgercore

A double-entry payments ledger core: balanced journals, idempotent
postings, holds and captures, reversals, reconciliation, and a
hash-chained audit trail.

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB)
![Tests](https://img.shields.io/badge/tests-22%20unittest-2ea44f)
![Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-lightgrey)
![License](https://img.shields.io/badge/license-MIT-blue)

## Why this exists

Every payments product eventually discovers the same thing: a `balance`
column you increment and decrement is not a ledger. It cannot answer
"why is this balance what it is", it double-posts when a client retries
after a timeout, it has no answer for pre-authorisations, and when the
bank statement disagrees there is nothing to reconcile against.

Double-entry bookkeeping is the 500-year-old fix, and it is the core of
how real payment systems (UPI switches, card processors, wallet
platforms) keep money correct. Ledgercore implements that core in
dependency-free Python: every movement of money is a journal whose
debits equal its credits, balances are derived from journals, and the
invariants are enforced before any state changes, so a rejected journal
leaves the ledger untouched.

The storage here is in-memory and the API is a Python class, not a
service. That is deliberate: the invariants, idempotency semantics, and
hold lifecycle are the hard part, and they are identical whether the
journal log lives in a dict or in Postgres. The production mapping
section below is explicit about what changes at scale.

## Features

| Capability | What it does | Where |
|---|---|---|
| Balanced journals | Debits must equal credits; enforced atomically before posting | `ledger.py: post` |
| Integer money | Minor units only; floats are rejected at the line level | `ledger.py: Line` |
| Account types | Asset, liability, equity, revenue, expense with normal-balance signs | `ledger.py: AccountType` |
| Idempotent postings | Same key + payload returns the original; same key + new payload conflicts | `ledger.py: post` |
| Holds / captures / releases | Pre-auth reduces available, partial capture settles, remainder releases or expires | `ledger.py: place_hold` |
| Reversals | Mirror journals linked to the original; originals never edited or deleted | `ledger.py: reverse` |
| Overdraft policy | Per-account; available balance (posted minus holds) cannot go negative | `ledger.py: _validate` |
| Balance proof | Recompute all balances from the journal log; report drift vs cache | `ledger.py: prove_balances` |
| Reconciliation | Match an external statement by reference; surface missing and mismatched lines | `ledger.py: reconcile` |
| Audit trail | Append-only, SHA-256 hash-chained event log with verification | `ledger.py: verify_audit_chain` |

## Architecture

```mermaid
flowchart LR
    API[Caller / payment service] --> POST[post journal]
    POST --> IDEM{Idempotency<br/>key seen?}
    IDEM -- same payload --> ORIG[Return original journal]
    IDEM -- new payload --> CONFLICT[IdempotencyConflict]
    IDEM -- new key --> VAL[Validate: balanced,<br/>currency, frozen,<br/>available funds]
    VAL --> LOG[(Journal log<br/>append-only)]
    LOG --> CACHE[Cached signed balances]
    HOLDS[Holds] --> AVAIL[Available = posted - held]
    CACHE --> AVAIL
    LOG --> PROOF[Balance proof:<br/>recompute + trial balance]
    LOG --> RECON[Reconciliation<br/>vs bank statement]
    POST --> AUDIT[Hash-chained audit trail]
```

### Posting flow

```mermaid
sequenceDiagram
    participant C as Client
    participant L as Ledger
    participant J as Journal log
    C->>L: post(lines, idempotency_key="pay-42")
    L->>L: hash payload, check key registry
    L->>L: validate balance, currency, funds
    L->>J: append journal, update cached balances
    L-->>C: journal jrn_…
    C->>L: retry after timeout, same key + payload
    L-->>C: same journal (posted exactly once)
    C->>L: same key, different amount
    L-->>C: IdempotencyConflict
```

## Quickstart

No installs, no API keys. Python 3.11+ standard library only.

```bash
python3 demo.py                                  # end-to-end demo
python3 -m unittest discover -s tests -v         # full test suite (22 tests)
python3 benchmarks/bench.py                      # local benchmarks
```

Open `web/index.html` in a browser for the interactive transfer
simulator (self-contained, no build step): post transfers, place holds,
watch journal entries, and run the balance proof in the page.

## Demo output

Captured from an actual run of `python3 demo.py` in this repository
(journal ids are random per run):

```text
Ledgercore demo - double-entry ledger (integer minor units, local)
------------------------------------------------------------------------
seeded        cash:bank debited, equity credited   Rs 10,000.00
top-up        wallet:asha credited via UPI          Rs    500.00
hold placed   posted Rs 500.00 held Rs 200.00 available Rs 300.00
captured      Rs 125.00 to wallet:ravi, remainder released; asha available Rs 375.00
fee split     journal jrn_e4f35c2f6f45445f; retry returned same journal: True (posted once)
reversal      jrn_c40e4b6ab22745e6 mirrored; original kept, never edited
------------------------------------------------------------------------
  cash:bank        posted Rs 10,500.00  held   Rs 0.00  available Rs 10,500.00
  wallet:asha      posted    Rs 275.00  held   Rs 0.00  available    Rs 275.00
  wallet:ravi      posted    Rs 224.00  held   Rs 0.00  available    Rs 224.00
  revenue:fees     posted      Rs 1.00  held   Rs 0.00  available      Rs 1.00
reconcile     matched=['upi-8841', 'txn-42', 'txn-43'] missing_in_ledger=['upi-9999'] mismatches=[]
balance proof journals=6 trial_balance_sum=0 drift={} ok=True
audit chain   records=15 verified=True
```

## How it works

### Journals, signs, and the trial balance

A journal is two or more lines; each line is exactly one of debit or
credit, in integer minor units. An account's signed balance is
debits minus credits. Debit-normal accounts (asset, expense) present
that directly; credit-normal accounts (liability, equity, revenue)
present its negation, so a customer wallet (a liability of the
platform) reads as a positive balance the customer owns. Because every
journal balances, the sum of all signed balances — the trial balance —
is always exactly zero. That single equation is the ledger's checksum,
and the property tests assert it after every one of 600 randomised
postings, not just at the end.

### Idempotency is a payload check, not just a key check

Storing the key alone is not enough: a buggy client that reuses a key
for a different payment would silently receive the first payment's
result. Ledgercore stores a SHA-256 hash of the canonical payload next
to the key. Same key and same payload returns the original journal
(safe retry after a timeout); same key and different payload raises
`IdempotencyConflict`, which is a client bug that should page someone,
not a second posting.

### Holds separate posted from available

A hold (hotel pre-auth, card authorisation) does not move money; it
reserves it. `posted` is unchanged, `held` rises, `available` falls,
and the funds check runs against available, so held money cannot be
spent twice. Capture settles part or all of the hold into a
destination account as a normal balanced journal; the remainder stays
held until released or expired by TTL. Capturing is careful about its
own funds check: the amount being captured is excluded from the held
total, because those funds are precisely the ones being spent.

### Reversals, never edits

A posted journal is immutable. Correcting one means posting its mirror
image, linked with `reversal_of`, so both entries remain visible to
auditors and reconciliation. A journal can be reversed at most once,
and a reversal cannot itself be reversed — if the reversal was wrong,
post a fresh journal with its own memo and reference, so the history
reads as a sequence of decisions rather than a tangle.

### Reconciliation and the balance proof

`reconcile` matches an external statement (bank, PSP, UPI switch)
against journals touching one account, by reference, and reports three
buckets: matched, missing on either side, and amount mismatches.
Duplicate references in the statement are surfaced as unmatched rather
than silently paired off. `prove_balances` recomputes every balance
from the journal log alone and diffs it against the cached values —
the check you run after an incident, or on a schedule, to prove the
cache never drifted from the log.

## Benchmarks

Local numbers from `python3 benchmarks/bench.py` on the development
machine (single process, in-memory). They measure Python object
operations, not a database-backed ledger; a production system's
throughput is set by its transactional store, not by this code.

```text
balanced transfer postings           20000 ops     988.9 ms      20,225 ops/s
balance reads                        20000 ops     127.9 ms     156,334 ops/s
prove_balances (full recompute)         20 ops     892.5 ms          22 ops/s
audit chain verify                      20 ops    1299.3 ms          15 ops/s
journals=19636 audit_records=19688 proof_ok=True
```

The interesting number is not postings per second; it is that
`prove_balances` over ~20k journals is a full recompute you can afford
to run continuously, and the audit chain verification is linear in
records with a small constant.

## Tradeoffs

- **In-memory, single lock.** One `threading.RLock` serialises
  postings. That makes the invariants easy to reason about and the
  tests deterministic, at the cost of write throughput. In production
  the same checks become database constraints and a serialisable
  transaction per journal (see below).
- **Cached balances plus proof, not balance-on-read.** Reads are O(1)
  from the cache; correctness is guarded by recomputing from the log.
  The alternative — summing journals on every read — is correct but
  makes balance reads linear in history.
- **One currency per journal.** Cross-currency movement is two journals
  linked by a reference, with the FX rate recorded in the memo, rather
  than a journal that mixes currencies and cannot balance in either.
- **Non-negative available by default.** Revenue and equity accounts
  that legitimately go negative during refunds or adjustments opt out
  per account with `allow_overdraft=True`; the default fails closed.

## Production mapping

What changes, and what does not, when this core runs for real:

| Concern | Here | In production |
|---|---|---|
| Journal storage | In-memory dict | Append-only table; `INSERT` only, no `UPDATE`/`DELETE` grants |
| Atomicity | One lock | One DB transaction per journal; balance check inside it |
| Idempotency | Dict of key to payload hash | Unique index on key + stored request hash |
| Balance reads | Cached dict | Materialised balance table updated in the same transaction |
| Holds | In-memory with TTL sweep | Hold rows with expiry job; capture in one transaction |
| Audit | Hash chain in memory | Same chain, persisted; periodic external anchoring |
| Concurrency | Serialised postings | Row locks per account, or serialisable isolation with retries |
| Reconciliation | Function over statement lines | Scheduled import of bank/PSP files, break workflow for ops |

The journal model, sign conventions, idempotency semantics, hold
lifecycle, and reversal rules carry over unchanged.

## Security

See `THREAT_MODEL.md`. In short: the ledger assumes callers are
authenticated by the surrounding service; its own defences are
integrity defences — balanced-journal enforcement, idempotency
conflicts, frozen accounts, immutable history, and a tamper-evident
audit chain. Amounts are integers, so float rounding cannot create or
destroy money.

## Repository layout

```text
src/ledgercore/ledger.py   the whole core: journals, holds, proof, audit
tests/test_ledger.py       22 tests incl. randomised invariant properties
demo.py                    end-to-end scenario (output above)
benchmarks/bench.py        local micro-benchmarks
web/index.html             interactive transfer simulator
docs/ARCHITECTURE.md       design and data model in depth
docs/DECISIONS.md          recorded tradeoffs
THREAT_MODEL.md            integrity threats and mitigations
```

## Roadmap

- Snapshot + journal replay for restart recovery.
- Account statements with running balance over a time range.
- Two-phase (pending/posted) journals for cross-service transfers.
- A Postgres-backed store implementing the same interface, with the
  test suite running against both.

## Interview Q&A

**Why double-entry instead of a balance column?**
A balance column records a conclusion; a journal records the reason.
With journals, every balance is derivable and auditable, retries are
idempotent by key, holds and reversals are first-class, and the trial
balance gives a global correctness checksum. The cost is more writes
and a sign convention the team must learn.

**How do you stop a retry from double-posting?**
The client supplies an idempotency key per payment intent. The ledger
stores the key with a hash of the payload. A retry with the same key
and payload returns the original journal; the same key with a
different payload is a conflict error, because silently returning the
first result for a different payment hides a client bug.

**What is the difference between posted, held, and available?**
Posted is settled money. Held is authorised but not captured
(pre-auth). Available is posted minus held, and it is the only number
the funds check uses — that is what prevents spending reserved money.

**How do reversals work without rewriting history?**
Post the mirror journal and link it to the original. Both stay in the
log, balances net out, and reconciliation sees both legs. Editing or
deleting the original would break the audit chain and any statement
already matched against it.

**How would you scale this to millions of accounts?**
Keep the journal model; move storage to Postgres with an append-only
journal table, a unique index on idempotency keys, and a materialised
balance table updated in the same transaction as the journal insert.
Shard by account if needed — journals that span shards become
two-phase transfers. The invariants do not change; only where they are
enforced.

## License

MIT. Copyright (c) 2026 Om Durdi.
