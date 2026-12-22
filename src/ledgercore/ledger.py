"""Double-entry ledger core.

Money is integer minor units (paise/cents). Floats never touch a balance.
Every journal must balance: sum(debits) == sum(credits), enforced before
any state changes, so a rejected journal leaves the ledger untouched.

Sign convention: an account's signed balance is debits - credits.
Debit-normal accounts (asset, expense) present that directly; credit-normal
accounts (liability, equity, revenue) present its negation. The trial
balance over signed balances is therefore always exactly zero, which is
what ``prove_balances`` checks by recomputing from the journal log.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum


class LedgerError(Exception):
    """Base class for ledger rejections."""


class UnbalancedJournal(LedgerError):
    pass


class IdempotencyConflict(LedgerError):
    """Same idempotency key reused with a different payload."""


class InsufficientFunds(LedgerError):
    pass


class AccountType(Enum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    REVENUE = "revenue"
    EXPENSE = "expense"

    @property
    def debit_normal(self) -> bool:
        return self in (AccountType.ASSET, AccountType.EXPENSE)


@dataclass
class Account:
    id: str
    type: AccountType
    currency: str = "INR"
    allow_overdraft: bool = False
    frozen: bool = False


@dataclass(frozen=True)
class Line:
    account_id: str
    debit: int = 0
    credit: int = 0

    def __post_init__(self):
        if not isinstance(self.debit, int) or not isinstance(self.credit, int):
            raise LedgerError("amounts must be integer minor units")
        if self.debit < 0 or self.credit < 0:
            raise LedgerError("amounts must be non-negative")
        if (self.debit == 0) == (self.credit == 0):
            raise LedgerError("a line is exactly one of debit or credit")


@dataclass
class Journal:
    id: str
    lines: tuple[Line, ...]
    memo: str
    currency: str
    idempotency_key: str
    created_at: float
    reversal_of: str | None = None
    reversed_by: str | None = None
    reference: str | None = None

    @property
    def total_debits(self) -> int:
        return sum(line.debit for line in self.lines)

    @property
    def total_credits(self) -> int:
        return sum(line.credit for line in self.lines)


class HoldStatus(Enum):
    ACTIVE = "active"
    CAPTURED = "captured"      # fully captured
    RELEASED = "released"
    EXPIRED = "expired"


@dataclass
class Hold:
    id: str
    account_id: str
    amount: int            # original authorised amount
    remaining: int         # not yet captured or released
    status: HoldStatus = HoldStatus.ACTIVE
    expires_at: float | None = None
    memo: str = ""


@dataclass(frozen=True)
class Balance:
    account_id: str
    posted: int            # normal-balance presentation
    held: int              # sum of active hold remainders
    available: int         # posted - held


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    event: str
    detail: str
    prev_hash: str
    hash: str
    at: float


@dataclass(frozen=True)
class StatementLine:
    reference: str
    account_id: str
    amount: int            # signed, normal-balance presentation
    memo: str = ""


@dataclass
class ReconciliationReport:
    matched: list[str] = field(default_factory=list)
    missing_in_ledger: list[StatementLine] = field(default_factory=list)
    missing_in_statement: list[str] = field(default_factory=list)
    amount_mismatches: list[tuple[str, int, int]] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not (self.missing_in_ledger or self.missing_in_statement
                    or self.amount_mismatches)


def _payload_hash(lines, memo, currency, reference) -> str:
    raw = json.dumps(
        {"lines": [(line.account_id, line.debit, line.credit) for line in lines],
         "memo": memo, "currency": currency, "reference": reference},
        sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


class Ledger:
    """In-memory ledger. One lock serialises postings; the invariants, not
    the storage, are the point. See docs/ARCHITECTURE.md for the mapping
    to a transactional store."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.RLock()
        self.accounts: dict[str, Account] = {}
        self.journals: dict[str, Journal] = {}
        self.holds: dict[str, Hold] = {}
        self._signed: dict[str, int] = {}          # debits - credits, cached
        self._idempotency: dict[str, tuple[str, str]] = {}  # key -> (hash, journal_id)
        self._audit: list[AuditRecord] = []

    # -- accounts ---------------------------------------------------------
    def open_account(self, account_id, type, currency="INR",
                     allow_overdraft=False) -> Account:
        with self._lock:
            if account_id in self.accounts:
                raise LedgerError(f"account exists: {account_id}")
            acct = Account(account_id, AccountType(type), currency,
                           allow_overdraft)
            self.accounts[account_id] = acct
            self._signed[account_id] = 0
            self._log("account_opened", account_id)
            return acct

    def freeze_account(self, account_id, frozen=True):
        with self._lock:
            self._account(account_id).frozen = frozen
            self._log("account_frozen" if frozen else "account_unfrozen",
                      account_id)

    def _account(self, account_id) -> Account:
        try:
            return self.accounts[account_id]
        except KeyError:
            raise LedgerError(f"unknown account: {account_id}") from None

    # -- posting ----------------------------------------------------------
    def post(self, lines, *, idempotency_key, memo="", currency="INR",
             reference=None, reversal_of=None, _hold_credit=None) -> Journal:
        """Post a balanced journal exactly once per idempotency key.

        Retrying with the same key and payload returns the original
        journal; the same key with a different payload is a conflict,
        never a silent second posting. ``_hold_credit`` is internal: when
        capturing a hold, that hold's remainder is excluded from the
        available-funds check for its account.
        """
        lines = tuple(lines)
        with self._lock:
            digest = _payload_hash(lines, memo, currency, reference)
            prior = self._idempotency.get(idempotency_key)
            if prior is not None:
                if prior[0] != digest:
                    raise IdempotencyConflict(
                        f"key {idempotency_key!r} reused with new payload")
                return self.journals[prior[1]]
            self._validate(lines, currency, _hold_credit)
            journal = Journal(
                id="jrn_" + uuid.uuid4().hex[:16], lines=lines, memo=memo,
                currency=currency, idempotency_key=idempotency_key,
                created_at=self._clock(), reversal_of=reversal_of,
                reference=reference)
            for line in lines:
                self._signed[line.account_id] += line.debit - line.credit
            self.journals[journal.id] = journal
            self._idempotency[idempotency_key] = (digest, journal.id)
            self._log("journal_posted",
                      f"{journal.id} {memo} {journal.total_debits}")
            return journal

    def _validate(self, lines, currency, hold_credit):
        if len(lines) < 2:
            raise UnbalancedJournal("a journal needs at least two lines")
        debits = sum(line.debit for line in lines)
        credits = sum(line.credit for line in lines)
        if debits != credits or debits == 0:
            raise UnbalancedJournal(
                f"debits {debits} != credits {credits}")
        deltas: dict[str, int] = {}
        for line in lines:
            acct = self._account(line.account_id)
            if acct.currency != currency:
                raise LedgerError(
                    f"currency mismatch on {line.account_id}: "
                    f"{acct.currency} != {currency}")
            if acct.frozen:
                raise LedgerError(f"account frozen: {line.account_id}")
            deltas[line.account_id] = (deltas.get(line.account_id, 0)
                                       + line.debit - line.credit)
        for account_id, delta in deltas.items():
            acct = self.accounts[account_id]
            if acct.allow_overdraft:
                continue
            new_signed = self._signed[account_id] + delta
            posted = new_signed if acct.type.debit_normal else -new_signed
            held = self._held(account_id)
            if hold_credit and hold_credit[0] == account_id:
                held -= hold_credit[1]
            if posted - held < 0:
                raise InsufficientFunds(
                    f"{account_id}: available would go negative "
                    f"(posted {posted}, held {held})")

    def transfer(self, source, destination, amount, *, idempotency_key,
                 memo="", reference=None) -> Journal:
        """Move funds between two same-type accounts (e.g. wallet to
        wallet, both liabilities): debit source, credit destination."""
        if amount <= 0:
            raise LedgerError("amount must be positive")
        src = self._account(source)
        return self.post(
            [Line(source, debit=amount), Line(destination, credit=amount)],
            idempotency_key=idempotency_key, memo=memo or "transfer",
            currency=src.currency, reference=reference)

    def reverse(self, journal_id, *, idempotency_key, memo="") -> Journal:
        """Post the mirror journal. Originals are never edited or deleted;
        a journal can be reversed at most once, and a reversal cannot
        itself be reversed (post a fresh journal instead)."""
        with self._lock:
            original = self.journals.get(journal_id)
            if original is None:
                raise LedgerError(f"unknown journal: {journal_id}")
            if original.reversed_by is not None:
                raise LedgerError(f"already reversed: {journal_id}")
            if original.reversal_of is not None:
                raise LedgerError("cannot reverse a reversal")
            mirror = [Line(line.account_id, debit=line.credit, credit=line.debit)
                      for line in original.lines]
            journal = self.post(
                mirror, idempotency_key=idempotency_key,
                memo=memo or f"reversal of {journal_id}",
                currency=original.currency, reversal_of=journal_id)
            original.reversed_by = journal.id
            self._log("journal_reversed", f"{journal_id} -> {journal.id}")
            return journal

    # -- holds ------------------------------------------------------------
    def place_hold(self, account_id, amount, *, ttl_seconds=None,
                   memo="") -> Hold:
        with self._lock:
            self._account(account_id)
            if amount <= 0:
                raise LedgerError("hold amount must be positive")
            bal = self.balance(account_id)
            acct = self.accounts[account_id]
            if not acct.allow_overdraft and amount > bal.available:
                raise InsufficientFunds(
                    f"hold {amount} > available {bal.available}")
            hold = Hold(
                id="hold_" + uuid.uuid4().hex[:12], account_id=account_id,
                amount=amount, remaining=amount, memo=memo,
                expires_at=(self._clock() + ttl_seconds
                            if ttl_seconds is not None else None))
            self.holds[hold.id] = hold
            self._log("hold_placed", f"{hold.id} {account_id} {amount}")
            return hold

    def capture_hold(self, hold_id, destination, amount=None, *,
                     idempotency_key, memo="") -> Journal:
        """Settle part or all of a hold into a destination account.
        Partial captures leave the remainder held until released/expired."""
        with self._lock:
            hold = self._active_hold(hold_id)
            amount = hold.remaining if amount is None else amount
            if amount <= 0 or amount > hold.remaining:
                raise LedgerError(
                    f"capture {amount} outside hold remainder "
                    f"{hold.remaining}")
            src = self.accounts[hold.account_id]
            journal = self.post(
                [Line(hold.account_id, debit=amount),
                 Line(destination, credit=amount)],
                idempotency_key=idempotency_key,
                memo=memo or f"capture {hold_id}", currency=src.currency,
                _hold_credit=(hold.account_id, amount))
            hold.remaining -= amount
            if hold.remaining == 0:
                hold.status = HoldStatus.CAPTURED
            self._log("hold_captured", f"{hold_id} {amount}")
            return journal

    def release_hold(self, hold_id) -> Hold:
        with self._lock:
            hold = self._active_hold(hold_id)
            hold.remaining = 0
            hold.status = HoldStatus.RELEASED
            self._log("hold_released", hold_id)
            return hold

    def expire_holds(self) -> list[str]:
        """Expire holds past their TTL; returns expired hold ids."""
        with self._lock:
            now = self._clock()
            expired = []
            for hold in self.holds.values():
                if (hold.status is HoldStatus.ACTIVE
                        and hold.expires_at is not None
                        and hold.expires_at <= now):
                    hold.remaining = 0
                    hold.status = HoldStatus.EXPIRED
                    expired.append(hold.id)
                    self._log("hold_expired", hold.id)
            return expired

    def _active_hold(self, hold_id) -> Hold:
        hold = self.holds.get(hold_id)
        if hold is None:
            raise LedgerError(f"unknown hold: {hold_id}")
        if hold.status is not HoldStatus.ACTIVE:
            raise LedgerError(f"hold not active: {hold_id} ({hold.status.value})")
        return hold

    def _held(self, account_id) -> int:
        return sum(h.remaining for h in self.holds.values()
                   if h.account_id == account_id
                   and h.status is HoldStatus.ACTIVE)

    # -- balances and proof ----------------------------------------------
    def balance(self, account_id) -> Balance:
        with self._lock:
            acct = self._account(account_id)
            signed = self._signed[account_id]
            posted = signed if acct.type.debit_normal else -signed
            held = self._held(account_id)
            return Balance(account_id, posted, held, posted - held)

    def trial_balance(self) -> dict[str, int]:
        """Signed balances; their sum is zero in a correct ledger."""
        with self._lock:
            return dict(self._signed)

    def prove_balances(self) -> dict:
        """Recompute every balance from the journal log alone and compare
        with the cached values. This is the balance proof: if the cache
        ever drifted from the journals, it shows up here."""
        with self._lock:
            recomputed = {a: 0 for a in self.accounts}
            for journal in self.journals.values():
                assert journal.total_debits == journal.total_credits
                for line in journal.lines:
                    recomputed[line.account_id] += line.debit - line.credit
            drift = {a: recomputed[a] - self._signed[a]
                     for a in self.accounts if recomputed[a] != self._signed[a]}
            return {
                "journals": len(self.journals),
                "accounts": len(self.accounts),
                "trial_balance_sum": sum(recomputed.values()),
                "drift": drift,
                "ok": not drift and sum(recomputed.values()) == 0,
            }

    # -- reconciliation ---------------------------------------------------
    def reconcile(self, statement: list[StatementLine],
                  account_id: str) -> ReconciliationReport:
        """Match an external statement against journals touching one
        account, by reference. Amounts are compared in normal-balance
        presentation. Duplicate references on either side surface as
        mismatches/unmatched rather than silently pairing off."""
        with self._lock:
            acct = self._account(account_id)
            sign = 1 if acct.type.debit_normal else -1
            ledger_side: dict[str, int] = {}
            for journal in self.journals.values():
                if journal.reference is None:
                    continue
                for line in journal.lines:
                    if line.account_id == account_id:
                        amt = sign * (line.debit - line.credit)
                        ledger_side[journal.reference] = (
                            ledger_side.get(journal.reference, 0) + amt)
            report = ReconciliationReport()
            seen = set()
            for entry in statement:
                if entry.account_id != account_id:
                    continue
                if entry.reference in seen:
                    report.missing_in_ledger.append(entry)
                    continue
                seen.add(entry.reference)
                if entry.reference not in ledger_side:
                    report.missing_in_ledger.append(entry)
                elif ledger_side[entry.reference] != entry.amount:
                    report.amount_mismatches.append(
                        (entry.reference, ledger_side[entry.reference],
                         entry.amount))
                else:
                    report.matched.append(entry.reference)
            report.missing_in_statement = sorted(
                set(ledger_side) - seen)
            return report

    # -- audit ------------------------------------------------------------
    def _log(self, event, detail):
        prev = self._audit[-1].hash if self._audit else "0" * 64
        at = self._clock()
        digest = hashlib.sha256(
            f"{prev}|{event}|{detail}|{at}".encode()).hexdigest()
        self._audit.append(AuditRecord(
            seq=len(self._audit), event=event, detail=detail,
            prev_hash=prev, hash=digest, at=at))

    def audit_trail(self) -> list[AuditRecord]:
        with self._lock:
            return list(self._audit)

    def verify_audit_chain(self) -> bool:
        with self._lock:
            prev = "0" * 64
            for rec in self._audit:
                if rec.prev_hash != prev:
                    return False
                expect = hashlib.sha256(
                    f"{rec.prev_hash}|{rec.event}|{rec.detail}|{rec.at}"
                    .encode()).hexdigest()
                if expect != rec.hash:
                    return False
                prev = rec.hash
            return True
