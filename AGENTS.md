# DataTools

Optimize throughput without compromising data integrity or recovery guarantees.

## Design discussions

Update the relevant notes under `docs/` with each design discussion. Pair each proposal with Codex's assessment, distinguish confirmed decisions from open questions, and keep the chat recap brief. Link new topics from `docs/README.md`.

## Project commands

- Set up with `uv sync --locked --python 3.12`. Run from the repository root. No separate build is needed.
- Lint with `.venv/bin/ruff check` and `.venv/bin/ruff format --check`.
- Test with `.venv/bin/python -m pytest -q` and `.venv/bin/python -m scripts.verify_faults`. See `docs/verification/README.md` for the optional PostgreSQL and Chromium checks.
- Benchmark separately with `.venv/bin/python -m scripts.benchmark --rows 100000 --batches 128 512 --repeats 3`.

## Test-driven development (TDD)

Start each behavior change or fix with a repeatable test. Prefer deterministic, isolated offline tests with small synthetic inputs and disposable output paths. Keep secrets and private data out of fixtures, logs, and Git.

1. **Design.** Derive invariants and expected results from requirements independently of the implementation. Pair each likely mistake with a minimal input that exposes it.
2. **Red.** Run the test before implementation. Confirm it fails for the expected reason. A missing new interface qualifies as initial red. Unrelated setup failures do not.
3. **Green.** Make the smallest change that passes the same test without weakening assertions. Run the affected suite.
4. **Verified.** For each critical rule, show that the intended assertion catches a replayed defect, isolated mutation, or independently constructed wrong result. Strengthen tests until they catch every demonstrated critical violation. Prioritize other checks by risk.
5. **Accept.** Rerun affected tests after refactoring. At integration, derive fresh cross-stage counterexamples from requirements. Report results, detection evidence, and residual risks. Mark unrun checks as pending.

## Data checks by change

| Change | Verification |
| --- | --- |
| Input handling | Validate external data. Test how empty, malformed, duplicate, and skewed inputs are handled. |
| Batching or parallelism | Vary batch size, partitioning, and concurrency. Where results must agree, compare record identities and values with an independent reference. Counts alone can hide loss and duplication. |
| Writes or recovery | Interrupt writes and checkpoints. Retry and resume. Check partial output, lost records, and duplicate effects against delivery guarantees. |
| Streaming | Slow the consumer as input grows. Check backpressure and bounds on buffers or in-flight work. |
| Performance | Benchmark separately from routine tests. Compare baseline and changed code under matching conditions on representative data. Verify output. Report workload, environment, sustained throughput, peak memory, run-to-run variation, and budget violations. |

## Git conventions

- Name branches `codex/YYYYMMDD-category-short-name` using the local date and lowercase kebab-case.
- Write commits in English. Use an Angular-style type in `<type>-<short imperative summary>` without a final period, then a blank line and concise bullets explaining changes and purpose.
