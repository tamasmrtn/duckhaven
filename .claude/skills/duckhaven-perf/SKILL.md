---
name: duckhaven-perf
description: >-
  Find and land performance and efficiency gains in DuckHaven's API and agent, proven against
  the latest release tag with TPC-H. Use this whenever the user wants DuckHaven faster, lighter
  or cheaper; mentions latency, throughput, overhead, CPU, memory, image size, cold start,
  concurrency, DuckDB tuning, profiling, TPC-H or benchmarks; asks whether main or a branch
  regressed against the release; wants a release performance check; or asks for a change on a
  hot path (statement dispatch, admission, runner, result fetch, database access), even if they
  never say "performance".
---

# DuckHaven performance

Hunt for waste in the API and agent, fix it, and prove the fix. The **latest release tag is
the benchmark**: nothing you hand over may be slower or heavier than what users run today.
`main` is only where you start. It can already have regressed, and finding that out comes
before any optimisation.

Release and change are compared **on the same DuckDB, 2.0** (the runner's default for `load`,
`engine` and `gate`), so a difference is DuckHaven's code rather than the engine's. The load
is included: each engine lays files out differently, and reads and writes of a table
depend on its layout.

Three builds, always named explicitly in results:

| Name | What |
|---|---|
| release | highest `vX.Y.Z` tag, its published images and its own compose files |
| main | `origin/main` |
| change | your branch or working copy |

## Ground rules

- Another running DuckHaven stack makes results wrong and gets its agents destroyed. The
  script refuses to start beside one. Ask before stopping it, use `docker compose stop`
  (never `down -v`), and `start` it again when you finish.
  Then check its `/api/readyz`: `start` can leave services down when a one-off bootstrap
  container is gone, and `docker start <container>` on those brings them back unchanged.
- Speed bought with isolation or correctness is not a gain. The configuration lock, the
  sandbox, grant checks, audit rows and result equality stay. Where a real trade exists,
  show the numbers and let the user decide.
- No claim without a measurement, and no comparison across separate runs.
- Follow the repository's `CLAUDE.md`: branch first, tests with every change, docs when
  behaviour a user can see changes, no push or PR unless asked.

## The loop

### 1. Baseline: has main already regressed?

```sh
P=.claude/skills/duckhaven-perf/scripts
uv run --script $P/perfgate.py prepare --candidate origin/main   # pulls the release, builds main
uv run --script $P/perfgate.py load --sf 1
uv run --script $P/perfgate.py engine --sf 1 --run engine-main     # DuckDB alone
uv run --script $P/analyse.py engine-main
uv run --script $P/perfgate.py gate --sf 1 --run gate-main         # through DuckHaven
uv run --script $P/analyse.py gate-main
```

Run `gate` in the background under `systemd-inhibit`, and run nothing else meanwhile.
To reproduce one cell, narrow the run: `gate --only write --catalog ice --passes 4`.
A narrowed run is for diagnosis; the gate is the whole set.

A `FAIL` here is your first target: bisect `git log <release>..origin/main` on the failing
scenario (`prepare --candidate <sha>`).

### 2. Find candidates

Read `benchmarks/perf/LEDGER.md` (create it if missing) so dead ideas stay dead, then
[references/hot-paths.md](references/hot-paths.md). Profile with
[references/profiling.md](references/profiling.md). Use
[references/tuning-api.md](references/tuning-api.md) and
[references/tuning-duckdb.md](references/tuning-duckdb.md) for levers, and look up the
current documentation for anything version-specific.

Sweep every layer, not only the first that yields: per-statement API work, database round
trips, dispatch and result transfer, admission and memory sizing, session open and cold
start, DuckDB settings, concurrency, idle footprint, image size.

Rank by measured cost × confidence ÷ effort. A candidate without a measured cost is a
question; answer it before writing code.

### 3. One candidate at a time

1. Measure the cost with a narrow probe and write down the gain you predict.
2. Make the smallest change that removes it. Add the tests.
3. Probe again. A gain far from the prediction means the explanation is wrong: find out
   why before keeping it.
4. Screen at SF1: `prepare` (working copy is the default candidate), `load`, `gate`.
   Add `prepare --keep-data` only if the change touches neither migrations nor writing.
5. Keep it (one commit per change) or revert it. Either way add a ledger line: date, idea,
   predicted, measured, verdict, why.

Then take the next one. Keep going while a candidate's measured cost stands above the
noise, or until the user's budget ends. When you stop, say which: exhausted or out of time.

### 4. Gate before calling it done

Small gains add up and so do small losses, so gate the **whole** change set, at SF10:

```sh
uv run --script $P/perfgate.py prepare --candidate WORKTREE
uv run --script $P/perfgate.py load --sf 10
uv run --script $P/perfgate.py engine --sf 10 --run engine-final
uv run --script $P/perfgate.py gate --sf 10 --run gate-final --passes 2
uv run --script $P/analyse.py engine-final && uv run --script $P/analyse.py gate-final
```

TPC-H runs for the release and for the change, at least twice each, alternating order.
`--passes` below 2 cannot produce a verdict.

`--runtime own` runs each build on its default runtime, which is what an upgrade feels like.
Use it when asked, or to explain a complaint about an upgrade, and report it apart from the
gate. It needs its own `clean` and `load`.

To see what your change did apart from the rest of main:
`prepare --baseline origin/main --build-baseline --candidate WORKTREE`, then `gate`.
That is attribution; the release comparison is the gate.

## Reading the verdict

`analyse.py` compares per-query medians, takes the geometric mean, and bootstraps a 95%
interval. Margin 3%.

- **FAIL** (the whole interval is above zero): slower, however slightly. Fix or drop.
- **INCONCLUSIVE** (too noisy to rule out more than 3%): it blocks too. Run more
  (`--passes 4`, same settings, new run name). Do not drop passes, widen the margin, or
  rerun until it turns green. A documented infrastructure fault is the only reason to
  discard a pass.
- **PASS** still needs you to read the rest: queries over +10% must each be explained or
  confirmed as noise; differing result digests must be traced to rows; new failures block;
  CPU, peak and idle memory must not rise unexplained. A faster but heavier build is a
  trade for the user, not a pass you grant.

Check [references/traps.md](references/traps.md) before believing any surprise, good or bad.

## Scale

SF0.1 to check the harness, SF1 to screen, SF10 to gate. SF1 queries take milliseconds, so
its per-query numbers are noisy and mostly measure overhead, which is useful for API work
and useless for DuckDB work. Keep `--cpu` and `--memory-gb` identical across arms (default
4 and 8) and state them.

`gate` covers TPC-H warm, cold (new session per query) and concurrent; per-statement
overhead; REST reads; CTAS, insert and delete; CPU and memory per block; both Iceberg and
DuckLake. It does not cover dashboards, the semantic layer, the assistant, MCP, the web UI,
HA, or remote storage latency. If your change lives there, add a scenario to `perfgate.py`
or write a probe, and say what was not measured. `perfgate.py clean` removes the stacks and
their volumes.

## Report

```
# Performance: <change> vs <release tag>
Verdict: PASS / NOT PASSED — one sentence.
Builds: release <tag>, main <sha>, change <sha>. SF, CPU, memory, passes, runtime (2.0 on both unless said otherwise).
| scenario | catalog | release | change | delta | interval |   (medians in ms, then %)
DuckDB side: engine-only and server/profile numbers, release vs change.
Resources: CPU s, peak MiB, idle MiB.
Slower queries: each, with its explanation.
What changed, and the gain attributed to each change.
Tried and rejected (from the ledger).
Not measured.
```

Put absolute times beside percentages; 20% of 4 ms is not 20% of 4 s.
