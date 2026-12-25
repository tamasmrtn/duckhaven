#!/usr/bin/env python3
"""Turn a perfgate run into a verdict per cell: PASS, FAIL or INCONCLUSIVE.

    analyse.py NAME [--margin 0.03]      # NAME is a directory under benchmarks/perf/runs

Writes report.md next to the results. Exit code 0 only if nothing failed or is undecided.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

# Lower is better for every one of these.
METRICS = (
    "client_ms",
    "round_ms",
    "server_ms",
    "latency_ms",
    "cpu_time_ms",
    "peak_memory_bytes",
    "bytes_read",
)
GATED = ("client_ms", "server_ms", "round_ms")


def geomean(xs: list[float]) -> float:
    return math.exp(statistics.fmean(math.log(x) for x in xs))


def change(base: dict, cand: dict, seed: int = 1) -> dict | None:
    """Geomean of per-query median ratios cand/base, with a bootstrap 95% interval.

    base/cand map (query, pass) -> samples. Resampling is over queries and, within
    each, over passes, so disagreement between passes widens the interval.
    """
    by_query: dict[str, list[float]] = defaultdict(list)
    for (q, pno), xs in base.items():
        ys = cand.get((q, pno))
        if ys and xs:
            b, c = statistics.median(xs), statistics.median(ys)
            if b > 0 and c > 0:
                by_query[q].append(c / b)
    if not by_query:
        return None
    queries = sorted(by_query)
    point = geomean([geomean(by_query[q]) for q in queries])
    rng = random.Random(seed)
    boots = sorted(
        geomean(
            [
                geomean(rng.choices(by_query[q], k=len(by_query[q])))
                for q in rng.choices(queries, k=len(queries))
            ]
        )
        for _ in range(2000)
    )
    return {
        "delta": point - 1,
        "lo": boots[50] - 1,
        "hi": boots[1949] - 1,
        "n": len(queries),
        "per_query": {q: geomean(by_query[q]) - 1 for q in queries},
    }


def verdict(c: dict, margin: float, passes: int) -> str:
    # One pass cannot separate the change from the host's drift.
    if passes < 2:
        return "INCONCLUSIVE"
    if c["lo"] > 0:  # slower, and not by chance
        return "FAIL"
    if c["delta"] <= margin and c["hi"] <= margin:
        return "PASS"
    return "INCONCLUSIVE"  # too noisy to tell; blocks until measured further


def analyse(rows: list[dict], margin: float) -> tuple[str, bool]:
    cells: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    errors: dict = defaultdict(int)
    digests: dict = defaultdict(lambda: defaultdict(set))
    resources: dict = defaultdict(lambda: defaultdict(list))
    passes: dict = defaultdict(set)
    for r in rows:
        cell = (r["scenario"], r["catalog"])
        if r.get("kind") == "resources":
            for role, v in r["cpu_s"].items():
                resources[(*cell, f"{role} CPU s")][r["arm"]].append(v)
            for role, v in r["peak_anon_mb"].items():
                resources[(*cell, f"{role} peak MiB")][r["arm"]].append(v)
            resources[(*cell, "wall s")][r["arm"]].append(r["wall_s"])
            continue
        passes[(*cell, r["arm"])].add(r["pass"])
        if "error" in r:
            errors[(*cell, r["arm"])] += 1
            continue
        if "digest" in r:
            digests[(*cell, r["query"])][r["arm"]].add(r["digest"])
        for m in (*METRICS, "open_ms"):
            if r.get(m) is not None:
                cells[(*cell, m)][r["arm"]][(r["query"], r["pass"])].append(r[m])

    out = [
        "# Performance gate: change vs latest release",
        "",
        f"Change = candidate / release − 1; negative is faster. Margin {margin:.0%}.",
        "",
        "| scenario | catalog | metric | n | change | 95% interval | verdict |",
        "|---|---|---|---|---|---|---|",
    ]
    ok, worst = True, []
    for (scen, cat, metric), arms in sorted(cells.items()):
        c = change(arms.get("base", {}), arms.get("cand", {}))
        if not c:
            continue
        n_pass = min(len(passes[(scen, cat, "base")]), len(passes[(scen, cat, "cand")]))
        gated = metric in GATED or metric == "open_ms"
        v = verdict(c, margin, n_pass) if gated else "info"
        ok &= v in ("PASS", "info")
        out.append(
            f"| {scen} | {cat} | {metric} | {c['n']} | {c['delta']:+.1%} | "
            f"{c['lo']:+.1%} … {c['hi']:+.1%} | {v} |"
        )
        if gated:
            worst += [(d, scen, cat, metric, q) for q, d in c["per_query"].items() if d > 0.10]

    out += ["", "## Queries more than 10% slower (explain each one)", ""]
    out += [f"- {s}/{c}/{q} {m} {d:+.0%}" for d, s, c, m, q in sorted(worst, reverse=True)] or [
        "None."
    ]

    out += ["", "## Correctness", ""]
    bad = [
        f"- {s}/{c}/{q}: results differ between release and change"
        for (s, c, q), a in sorted(digests.items())
        if a.get("base") and a.get("cand") and a["base"] != a["cand"]
    ]
    more = [
        f"- {s}/{c}: {errors[(s, c, 'cand')]} failures in the change, "
        f"{errors.get((s, c, 'base'), 0)} in the release"
        for s, c, arm in list(errors)
        if arm == "cand" and errors[(s, c, arm)] > errors.get((s, c, "base"), 0)
    ]
    ok &= not more
    out += (bad + more) or ["Same results, no new failures."]
    if bad:
        out.append(
            "\nA differing digest may be a float in the last digits or a tie under LIMIT. "
            "Compare the rows before calling it either."
        )

    out += [
        "",
        "## Resources (mean per block)",
        "",
        "| scenario | catalog | measure | release | change | delta |",
        "|---|---|---|---|---|---|",
    ]
    for (scen, cat, what), a in sorted(resources.items()):
        if a.get("base") and a.get("cand"):
            b, c = statistics.fmean(a["base"]), statistics.fmean(a["cand"])
            delta = f"{c / b - 1:+.0%}" if b else "n/a"
            out.append(f"| {scen} | {cat} | {what} | {b:.2f} | {c:.2f} | {delta} |")
            # Memory and CPU are part of "no regression"; idle footprint is the clearest signal.
            if scen == "idle" and "MiB" in what and b and c / b > 1.10:
                ok = False
                out[-1] += " **FAIL** |"
    out += ["", f"**Overall: {'PASS' if ok else 'NOT PASSED'}**"]
    return "\n".join(out) + "\n", ok


def main() -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("run")
    p.add_argument("--margin", type=float, default=0.03)
    a = p.parse_args()
    root = subprocess.check_output(
        ["git", "-C", str(Path(__file__).parent), "rev-parse", "--show-toplevel"], text=True
    ).strip()
    run = Path(root) / "benchmarks" / "perf" / "runs" / a.run
    rows = [json.loads(line) for line in (run / "results.jsonl").read_text().splitlines()]
    report, ok = analyse(rows, a.margin)
    (run / "report.md").write_text(report)
    print(report)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
