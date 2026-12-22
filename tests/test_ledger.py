import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ledgercore import (  # noqa: E402
    IdempotencyConflict,
    InsufficientFunds,
    Ledger,
    LedgerError,
    Line,
    StatementLine,
    UnbalancedJournal,
)


def funded():
    led = Ledger()
    led.open_account("cash", "asset")
    led.open_account("equity", "equity")
    led.open_account("wallet:asha", "liability")
    led.open_account("wallet:ravi", "liability")
    led.open_account("fees", "revenue")
    led.post([Line("cash", debit=1_000_000), Line("equity", credit=1_000_000)],
             idempotency_key="seed", memo="opening capital")
    led.post([Line("cash", debit=50_000), Line("wallet:asha", credit=50_000)],
             idempotency_key="topup-asha", memo="UPI top-up", reference="upi-1")
    return led


class PostingTests(unittest.TestCase):
    def test_balanced_posting_updates_balances(self):
        led = funded()
        self.assertEqual(led.balance("wallet:asha").posted, 50_000)
        self.assertEqual(led.balance("cash").posted, 1_050_000)
        self.assertEqual(sum(led.trial_balance().values()), 0)

    def test_unbalanced_journal_rejected_atomically(self):
        led = funded()
        before = led.trial_balance()
        with self.assertRaises(UnbalancedJournal):
            led.post([Line("cash", debit=100), Line("fees", credit=99)],
                     idempotency_key="bad")
        self.assertEqual(led.trial_balance(), before)

    def test_single_line_and_zero_journal_rejected(self):
        led = funded()
        with self.assertRaises(UnbalancedJournal):
            led.post([Line("cash", debit=100)], idempotency_key="one")

    def test_line_must_be_one_sided_positive_int(self):
        with self.assertRaises(LedgerError):
            Line("cash", debit=5, credit=5)
        with self.assertRaises(LedgerError):
            Line("cash", debit=-5)
        with self.assertRaises(LedgerError):
            Line("cash", debit=1.5)  # floats never touch money

    def test_idempotent_retry_returns_same_journal_once(self):
        led = funded()
        a = led.transfer("wallet:asha", "wallet:ravi", 1_000,
                         idempotency_key="pay-1")
        b = led.transfer("wallet:asha", "wallet:ravi", 1_000,
                         idempotency_key="pay-1")
        self.assertEqual(a.id, b.id)
        self.assertEqual(led.balance("wallet:ravi").posted, 1_000)

    def test_idempotency_key_reuse_with_new_payload_conflicts(self):
        led = funded()
        led.transfer("wallet:asha", "wallet:ravi", 1_000,
                     idempotency_key="pay-1")
        with self.assertRaises(IdempotencyConflict):
            led.transfer("wallet:asha", "wallet:ravi", 2_000,
                         idempotency_key="pay-1")

    def test_overdraft_rejected_unless_allowed(self):
        led = funded()
        with self.assertRaises(InsufficientFunds):
            led.transfer("wallet:asha", "wallet:ravi", 60_000,
                         idempotency_key="too-big")
        led.open_account("suspense", "liability", allow_overdraft=True)
        led.transfer("suspense", "wallet:ravi", 60_000,
                     idempotency_key="od-ok")
        self.assertEqual(led.balance("wallet:ravi").posted, 60_000)

    def test_currency_mismatch_and_frozen_account_rejected(self):
        led = funded()
        led.open_account("usd-cash", "asset", currency="USD")
        with self.assertRaises(LedgerError):
            led.post([Line("usd-cash", debit=1), Line("equity", credit=1)],
                     idempotency_key="fx")
        led.freeze_account("wallet:asha")
        with self.assertRaises(LedgerError):
            led.transfer("wallet:asha", "wallet:ravi", 1,
                         idempotency_key="frozen")

    def test_multi_line_fee_split(self):
        led = funded()
        led.post([Line("wallet:asha", debit=10_000),
                  Line("wallet:ravi", credit=9_900),
                  Line("fees", credit=100)],
                 idempotency_key="split", memo="pay with 1% fee")
        self.assertEqual(led.balance("fees").posted, 100)
        self.assertEqual(led.balance("wallet:asha").posted, 40_000)


class HoldTests(unittest.TestCase):
    def test_hold_reduces_available_not_posted(self):
        led = funded()
        led.place_hold("wallet:asha", 20_000)
        bal = led.balance("wallet:asha")
        self.assertEqual((bal.posted, bal.held, bal.available),
                         (50_000, 20_000, 30_000))

    def test_hold_beyond_available_rejected(self):
        led = funded()
        led.place_hold("wallet:asha", 40_000)
        with self.assertRaises(InsufficientFunds):
            led.place_hold("wallet:asha", 20_000)

    def test_partial_capture_then_release(self):
        led = funded()
        hold = led.place_hold("wallet:asha", 20_000)
        led.capture_hold(hold.id, "wallet:ravi", 12_000,
                         idempotency_key="cap-1")
        bal = led.balance("wallet:asha")
        self.assertEqual((bal.posted, bal.held, bal.available),
                         (38_000, 8_000, 30_000))
        self.assertEqual(led.balance("wallet:ravi").posted, 12_000)
        led.release_hold(hold.id)
        self.assertEqual(led.balance("wallet:asha").available, 38_000)

    def test_capture_full_and_double_capture_rejected(self):
        led = funded()
        hold = led.place_hold("wallet:asha", 5_000)
        led.capture_hold(hold.id, "wallet:ravi", idempotency_key="cap-full")
        with self.assertRaises(LedgerError):
            led.capture_hold(hold.id, "wallet:ravi", 1,
                             idempotency_key="cap-again")

    def test_capture_beyond_remainder_rejected(self):
        led = funded()
        hold = led.place_hold("wallet:asha", 5_000)
        with self.assertRaises(LedgerError):
            led.capture_hold(hold.id, "wallet:ravi", 5_001,
                             idempotency_key="cap-over")

    def test_hold_expiry_with_injected_clock(self):
        now = [1000.0]
        led = Ledger(clock=lambda: now[0])
        led.open_account("cash", "asset")
        led.open_account("w", "liability")
        led.post([Line("cash", debit=100), Line("w", credit=100)],
                 idempotency_key="s")
        hold = led.place_hold("w", 60, ttl_seconds=30)
        now[0] += 31
        self.assertEqual(led.expire_holds(), [hold.id])
        self.assertEqual(led.balance("w").available, 100)

    def test_spending_held_funds_rejected(self):
        led = funded()
        led.place_hold("wallet:asha", 45_000)
        with self.assertRaises(InsufficientFunds):
            led.transfer("wallet:asha", "wallet:ravi", 10_000,
                         idempotency_key="spend-held")


class ReversalAndProofTests(unittest.TestCase):
    def test_reversal_mirrors_and_links(self):
        led = funded()
        j = led.transfer("wallet:asha", "wallet:ravi", 7_500,
                         idempotency_key="pay-x")
        r = led.reverse(j.id, idempotency_key="rev-x")
        self.assertEqual(r.reversal_of, j.id)
        self.assertEqual(led.balance("wallet:asha").posted, 50_000)
        self.assertEqual(led.balance("wallet:ravi").posted, 0)

    def test_double_reversal_and_reversing_reversal_rejected(self):
        led = funded()
        j = led.transfer("wallet:asha", "wallet:ravi", 100,
                         idempotency_key="p")
        r = led.reverse(j.id, idempotency_key="r")
        with self.assertRaises(LedgerError):
            led.reverse(j.id, idempotency_key="r2")
        with self.assertRaises(LedgerError):
            led.reverse(r.id, idempotency_key="r3")

    def test_balance_proof_and_audit_chain(self):
        led = funded()
        led.transfer("wallet:asha", "wallet:ravi", 123,
                     idempotency_key="t")
        proof = led.prove_balances()
        self.assertTrue(proof["ok"])
        self.assertEqual(proof["trial_balance_sum"], 0)
        self.assertTrue(led.verify_audit_chain())
        self.assertGreater(len(led.audit_trail()), 3)


class ReconciliationTests(unittest.TestCase):
    def test_reconcile_clean_and_dirty(self):
        led = funded()
        led.transfer("wallet:asha", "wallet:ravi", 2_000,
                     idempotency_key="t1", reference="txn-9")
        clean = led.reconcile(
            [StatementLine("upi-1", "wallet:asha", 50_000),
             StatementLine("txn-9", "wallet:asha", -2_000)], "wallet:asha")
        self.assertTrue(clean.clean)
        dirty = led.reconcile(
            [StatementLine("upi-1", "wallet:asha", 49_999),
             StatementLine("ghost", "wallet:asha", 5)], "wallet:asha")
        self.assertFalse(dirty.clean)
        self.assertEqual(dirty.amount_mismatches,
                         [("upi-1", 50_000, 49_999)])
        self.assertEqual(dirty.missing_in_statement, ["txn-9"])
        self.assertEqual(len(dirty.missing_in_ledger), 1)


class PropertyTests(unittest.TestCase):
    def test_random_journals_keep_invariants(self):
        rng = random.Random(20261222)
        led = Ledger()
        led.open_account("cash", "asset")
        led.open_account("equity", "equity", allow_overdraft=True)
        wallets = [f"wallet:{i}" for i in range(8)]
        for wname in wallets:
            led.open_account(wname, "liability")
        led.post([Line("cash", debit=10_000_000),
                  Line("equity", credit=10_000_000)], idempotency_key="seed")
        for i, wname in enumerate(wallets):
            led.post([Line("cash", debit=100_000),
                      Line(wname, credit=100_000)],
                     idempotency_key=f"fund-{i}")
        posted = rejected = 0
        for step in range(600):
            src, dst = rng.sample(wallets, 2)
            amount = rng.randint(1, 30_000)
            fee = amount // 100
            try:
                if fee:
                    led.post([Line(src, debit=amount),
                              Line(dst, credit=amount - fee),
                              Line("equity", credit=fee)],
                             idempotency_key=f"step-{step}")
                else:
                    led.transfer(src, dst, amount,
                                 idempotency_key=f"step-{step}")
                posted += 1
            except InsufficientFunds:
                rejected += 1
            # Invariants after every single step, not just at the end.
            self.assertEqual(sum(led.trial_balance().values()), 0)
            for wname in wallets:
                self.assertGreaterEqual(led.balance(wname).available, 0)
        self.assertGreater(posted, 300)
        proof = led.prove_balances()
        self.assertTrue(proof["ok"], proof)
        self.assertTrue(led.verify_audit_chain())

    def test_random_holds_never_overcommit(self):
        rng = random.Random(7)
        led = funded()
        holds = []
        for i in range(200):
            action = rng.choice(["place", "capture", "release"])
            try:
                if action == "place" or not holds:
                    holds.append(led.place_hold(
                        "wallet:asha", rng.randint(1, 20_000)).id)
                elif action == "capture":
                    led.capture_hold(rng.choice(holds), "wallet:ravi",
                                     rng.randint(1, 5_000),
                                     idempotency_key=f"cap-{i}")
                else:
                    led.release_hold(rng.choice(holds))
            except LedgerError:
                pass
            bal = led.balance("wallet:asha")
            self.assertGreaterEqual(bal.available, 0)
            self.assertEqual(bal.posted - bal.held, bal.available)
        self.assertTrue(led.prove_balances()["ok"])


if __name__ == "__main__":
    unittest.main()
