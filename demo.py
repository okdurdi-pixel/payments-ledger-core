"""End-to-end demo: top-up, hold, partial capture, fee split, idempotent
retry, reversal, reconciliation, balance proof. Local, stdlib only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))
from ledgercore import Ledger, Line, StatementLine  # noqa: E402


def fmt(minor):
    return f"Rs {minor / 100:,.2f}"


def main():
    led = Ledger()
    led.open_account("cash:bank", "asset")
    led.open_account("equity:capital", "equity")
    led.open_account("wallet:asha", "liability")
    led.open_account("wallet:ravi", "liability")
    led.open_account("revenue:fees", "revenue")
    print("Ledgercore demo - double-entry ledger (integer minor units, local)")
    print("-" * 72)
    led.post([Line("cash:bank", debit=1_000_000),
              Line("equity:capital", credit=1_000_000)],
             idempotency_key="seed", memo="opening capital")
    print("seeded        cash:bank debited, equity credited   Rs 10,000.00")
    led.post([Line("cash:bank", debit=50_000),
              Line("wallet:asha", credit=50_000)],
             idempotency_key="topup-1", memo="UPI top-up", reference="upi-8841")
    print("top-up        wallet:asha credited via UPI          Rs    500.00")

    hold = led.place_hold("wallet:asha", 20_000, memo="hotel pre-auth")
    bal = led.balance("wallet:asha")
    print(f"hold placed   posted {fmt(bal.posted)} held {fmt(bal.held)} "
          f"available {fmt(bal.available)}")
    led.capture_hold(hold.id, "wallet:ravi", 12_500,
                     idempotency_key="cap-1", memo="hotel checkout")
    led.release_hold(hold.id)
    bal = led.balance("wallet:asha")
    print(f"captured      Rs 125.00 to wallet:ravi, remainder released; "
          f"asha available {fmt(bal.available)}")

    journal = led.post(
        [Line("wallet:asha", debit=10_000),
         Line("wallet:ravi", credit=9_900),
         Line("revenue:fees", credit=100)],
        idempotency_key="pay-42", memo="pay ravi, 1% fee",
        reference="txn-42")
    retry = led.post(
        [Line("wallet:asha", debit=10_000),
         Line("wallet:ravi", credit=9_900),
         Line("revenue:fees", credit=100)],
        idempotency_key="pay-42", memo="pay ravi, 1% fee",
        reference="txn-42")
    print(f"fee split     journal {journal.id}; retry returned same journal: "
          f"{retry.id == journal.id} (posted once)")

    bad = led.transfer("wallet:asha", "wallet:ravi", 3_000,
                       idempotency_key="pay-43", memo="wrong amount",
                       reference="txn-43")
    led.reverse(bad.id, idempotency_key="rev-43", memo="customer dispute")
    print(f"reversal      {bad.id} mirrored; original kept, never edited")

    print("-" * 72)
    for acct in ("cash:bank", "wallet:asha", "wallet:ravi", "revenue:fees"):
        b = led.balance(acct)
        print(f"  {acct:<16} posted {fmt(b.posted):>12}  "
              f"held {fmt(b.held):>9}  available {fmt(b.available):>12}")

    report = led.reconcile(
        [StatementLine("upi-8841", "wallet:asha", 50_000),
         StatementLine("txn-42", "wallet:asha", -10_000),
         StatementLine("txn-43", "wallet:asha", -3_000),
         StatementLine("upi-9999", "wallet:asha", 7_500)],
        "wallet:asha")
    print(f"reconcile     matched={report.matched} "
          f"missing_in_ledger={[s.reference for s in report.missing_in_ledger]} "
          f"mismatches={report.amount_mismatches}")
    proof = led.prove_balances()
    print(f"balance proof journals={proof['journals']} "
          f"trial_balance_sum={proof['trial_balance_sum']} "
          f"drift={proof['drift']} ok={proof['ok']}")
    print(f"audit chain   records={len(led.audit_trail())} "
          f"verified={led.verify_audit_chain()}")


if __name__ == "__main__":
    main()
