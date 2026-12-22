# Contributing

Thanks for looking at this project. It is a deliberately small,
dependency-free core: the value is in the invariants and the tests that
pin them down, not in feature count.

## Ground rules

- Python 3.11+ standard library only. No new runtime dependencies.
- Every behaviour change needs a test. Invariant changes need a property
  or edge-case test, not just a happy path.
- Simulations must stay labelled as simulations. Do not add claims the
  code does not back up, in code, docs, or the README.
- Money, tokens, and counters are integers. No floats near them.

## Workflow

```bash
python3 -m unittest discover -s tests -v   # full suite
python3 demo.py                            # end-to-end demo
python3 benchmarks/bench.py                # local benchmarks
make lint                                  # ruff if available
```

Open `web/index.html` in a browser to check the interactive demo still
matches the core logic after a change.

## Pull requests

Keep them focused: one invariant, one policy, or one fix per PR, with
the test that proves it. Explain the tradeoff in the PR description;
`docs/DECISIONS.md` is where accepted tradeoffs get recorded.
