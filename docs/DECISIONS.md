# Decisions

## Integer minor units, never floats
Money is `int` paise/cents end to end. `Line` rejects floats at
construction. Floats cannot represent 0.1 exactly, and a ledger that
creates or destroys a paisa per thousand postings fails reconciliation
in ways that are miserable to debug.

## Idempotency stores a payload hash, not just the key
Key-only idempotency returns the first result for any retry, including
a retry that is actually a different payment reusing the key by bug.
Hashing the canonical payload turns that silent corruption into an
explicit `IdempotencyConflict`.

## Reversals are mirror journals; reversals cannot be reversed
History is append-only. Allowing reversal-of-reversal creates chains
that auditors and reconciliation must special-case; a fresh journal
with its own memo expresses the same correction legibly.

## One currency per journal
A journal must balance in one currency. FX is two journals (sell INR,
buy USD) linked by reference with the rate in the memo, which is also
how the corresponding bank statements will present it.

## Available balance is the funds-check number
Checking posted balance would let held funds be spent. Checking
available (posted − holds) is stricter and matches card-scheme
behaviour. Accounts that must go negative opt out explicitly.

## Cached balances guarded by recompute, not balance-on-read
O(1) reads with a proof function beats O(history) reads. The proof is
cheap enough at this scale to run continuously; at production scale
it becomes a scheduled job over the journal table.

## Hash-chained audit log over a plain event list
A plain list can be edited silently. Chaining each record's hash to
its predecessor makes tampering evident on verification. It does not
prevent tampering by someone with full write access — external
anchoring would be the production step — but it raises the bar from
"edit a row" to "rewrite the whole chain".
