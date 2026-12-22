# Ledgercore architecture

## Data model

- **Account** — id, type (asset/liability/equity/revenue/expense),
  currency, overdraft policy, frozen flag. Accounts hold no balance;
  balances are derived from journals and cached.
- **Journal** — immutable, append-only. Two or more lines, memo,
  currency, idempotency key, optional external reference, optional
  reversal link. Debits equal credits, always.
- **Line** — one account, exactly one of debit/credit, integer minor
  units. Floats and negative amounts are rejected in the constructor.
- **Hold** — account, authorised amount, remaining amount, status
  (active/captured/released/expired), optional TTL.
- **AuditRecord** — sequence, event, detail, previous hash, hash.
  Hash covers previous hash + event + detail + timestamp, so editing
  or deleting any record breaks verification of every later record.

## Sign convention

Signed balance = debits − credits. Debit-normal accounts (asset,
expense) present the signed value; credit-normal accounts (liability,
equity, revenue) present its negation. Customer wallets are
liabilities of the platform, so a top-up credits the wallet and the
customer sees a positive balance. The sum of signed balances (trial
balance) is identically zero in a correct ledger.

## Posting path

1. Hash the canonical payload; consult the idempotency registry.
   Same key + same hash → return original. Same key + different hash
   → `IdempotencyConflict`.
2. Validate: at least two lines, debits = credits > 0, every account
   exists, single currency, no frozen accounts, and no account's
   available balance (posted − active holds) goes negative unless it
   allows overdraft.
3. Append the journal, update cached signed balances, register the
   idempotency key, append the audit record. All under one lock, so
   validation and mutation cannot interleave.

Validation computes per-account deltas first and checks the
*resulting* balances, which is what makes multi-line journals (fee
splits) safe: intermediate states never exist.

## Holds

Holds never touch posted balances. Available = posted − sum(active
hold remainders). Capture posts a normal journal from the held account
to the destination, with the captured amount excluded from the held
total during its own funds check. Partial captures decrement
`remaining`; reaching zero flips status to captured. Release and TTL
expiry zero the remainder. Terminal holds reject further operations.

## Reconciliation

Statement lines carry a reference and a signed amount in
normal-balance presentation. The ledger side aggregates journal lines
for the account by reference. Matching is exact on reference and
amount; duplicates in the statement are reported as missing-in-ledger
rather than paired arbitrarily. Amount mismatches report both values.

## Balance proof

`prove_balances` ignores the cache, recomputes signed balances from
the journal log, asserts every journal balances, and diffs against
the cache. `ok` requires zero drift and a zero trial-balance sum.

## Concurrency

One re-entrant lock serialises all mutations and reads that must be
consistent. This is a correctness-first choice for a core library;
the production mapping in the README describes the transactional
equivalent.
