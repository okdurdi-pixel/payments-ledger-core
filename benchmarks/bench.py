"""Local micro-benchmarks. Numbers are from this machine only; they say
nothing about a production database-backed ledger."""
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ledgercore import Ledger, Line  # noqa: E402


def bench(name, fn, n):
    start = time.perf_counter()
    fn()
    elapsed = time.perf_counter() - start
    print(f"{name:<34} {n:>7} ops  {elapsed * 1000:8.1f} ms  "
          f"{n / elapsed:>10,.0f} ops/s")


def main():
    led = Ledger()
    led.open_account("cash", "asset")
    led.open_account("equity", "equity", allow_overdraft=True)
    wallets = [f"wallet:{i}" for i in range(50)]
    for wname in wallets:
        led.open_account(wname, "liability")
    led.post([Line("cash", debit=10**12), Line("equity", credit=10**12)],
             idempotency_key="seed")
    for i, wname in enumerate(wallets):
        led.post([Line("cash", debit=10**9), Line(wname, credit=10**9)],
                 idempotency_key=f"fund-{i}")
    rng = random.Random(1)
    pairs = [(rng.choice(wallets), rng.choice(wallets)) for _ in range(20_000)]

    def postings():
        for i, (src, dst) in enumerate(pairs):
            if src != dst:
                led.transfer(src, dst, 100, idempotency_key=f"b-{i}")
    bench("balanced transfer postings", postings, 20_000)
    bench("balance reads", lambda: [led.balance(w) for w in wallets * 400],
          20_000)
    bench("prove_balances (full recompute)",
          lambda: [led.prove_balances() for _ in range(20)], 20)
    bench("audit chain verify",
          lambda: [led.verify_audit_chain() for _ in range(20)], 20)
    print(f"journals={len(led.journals)} audit_records={len(led.audit_trail())} "
          f"proof_ok={led.prove_balances()['ok']}")


if __name__ == "__main__":
    main()
