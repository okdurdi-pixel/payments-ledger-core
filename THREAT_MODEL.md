# Threat model — Ledgercore

Scope: the ledger core library. Caller authentication, transport
security, and authorisation (who may post to which account) belong to
the surrounding service and are out of scope here; the threats below
are integrity threats the core itself defends against.

## Assets
- Journal log integrity (the source of truth for every balance).
- Balance correctness (no created or destroyed money).
- Idempotency registry (exactly-once posting).
- Audit trail (evidence of what happened, in order).

## Threats and mitigations

| Threat | Mitigation in core |
|---|---|
| Client retry after timeout double-posts a payment | Idempotency key + payload hash; retry returns original journal |
| Buggy/malicious client reuses a key for a different payment | Payload-hash mismatch raises `IdempotencyConflict`, nothing posts |
| Unbalanced or malformed journal creates money | Balance invariant validated atomically before any mutation |
| Float rounding creates/destroys minor units | Integer minor units only; floats rejected in `Line` |
| Spending held (pre-authorised) funds | Funds check runs on available = posted − holds |
| Overdraft beyond policy | Per-account policy, default fail-closed |
| Quietly editing history to hide a posting | Journals immutable; corrections are linked mirror journals; audit chain hash-linked and verifiable |
| Posting to a frozen (fraud-held) account | Frozen flag checked on every line |
| Currency confusion (posting USD into an INR account) | Per-account currency checked against journal currency |
| Statement manipulation hiding a missing entry | Reconciliation reports missing/mismatched/duplicate references explicitly |

## Residual risks / out of scope
- A caller with legitimate posting access can still post a *valid*
  journal to the wrong account; authorisation and dual-control
  approvals belong to the service layer.
- The audit chain is tamper-evident, not tamper-proof: an attacker
  with write access to the whole store can rewrite the chain.
  Production mitigation is external anchoring (periodic hash
  publication) and append-only storage permissions.
- In-memory state is lost on restart; production storage is the
  append-only journal table described in the README.
- Denial of service via huge journals is bounded only by caller
  discipline here; a service wrapper should cap lines per journal.
