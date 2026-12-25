#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["duckdb==2.0.1", "httpx>=0.28", "duckhaven-sql-connector==0.10.0"]
# ///
"""Run the same TPC-H and overhead workload against the latest release and a change.

Each arm is a complete DuckHaven stack of its own, started from that ref's own compose
files and images, with its own volumes. Only one arm runs at a time. See `--help`.

    perfgate.py prepare --candidate WORKTREE
    perfgate.py load --sf 1
    perfgate.py engine --sf 1 --run NAME
    perfgate.py gate --sf 10 --passes 2 --run NAME
    analyse.py NAME
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import httpx

SCRIPTS = Path(__file__).resolve().parent
ROOT = Path(
    subprocess.check_output(
        ["git", "-C", str(SCRIPTS), "rev-parse", "--show-toplevel"], text=True
    ).strip()
)
STATE = ROOT / "benchmarks" / "perf"  # gitignored, and durable unlike a scratchpad
ARMS = ("base", "cand")
REPO = "ghcr.io/tamasmrtn/duckhaven"
# Both arms run this DuckDB, so a difference is DuckHaven code and not the engine.
RUNTIME = "2.0"
# Creates each DuckLake catalog, so both arms get the format every build can open.
LAKE_RUNTIME = "1.5"
API = "http://localhost:8000/api"
# A throwaway stack on loopback, wiped by `clean`; not a secret worth protecting.
ADMIN = {"email": "perf@perf.local", "password": "perfgate-Local-1!", "name": "Perf"}
CATALOGS = {"ice": ("perf-ice", "iceberg_polaris"), "lake": ("perf-lake", "ducklake")}
TABLES = ("region", "nation", "supplier", "customer", "part", "partsupp", "orders", "lineitem")
BUILD_PATHS = [
    "api",
    "agent",
    "shared",
    "web",
    "docs",
    "deploy",
    "pyproject.toml",
    "uv.lock",
    ".dockerignore",
    "README.md",
]


def log(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)


def sh(*cmd: str, **kw) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode:
        raise SystemExit(f"$ {' '.join(cmd)}\n{r.stderr[-4000:] or r.stdout[-4000:]}")
    return r.stdout.strip()


def meta() -> dict:
    f = STATE / "arms.json"
    if not f.exists():
        raise SystemExit("run `perfgate.py prepare` first")
    return json.loads(f.read_text())


# ── refs and images ─────────────────────────────────────────────────────────
def latest_release() -> str:
    tags = [
        t for t in sh("git", "-C", str(ROOT), "tag").split() if re.fullmatch(r"v\d+\.\d+\.\d+", t)
    ]
    if not tags:
        raise SystemExit("no release tag found")
    return max(tags, key=lambda t: tuple(map(int, t[1:].split("."))))


def worktree_tree() -> str:
    """A git tree of the working copy, untracked files included, without touching the index."""
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index"
        shutil.copy(
            sh(
                "git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-path", "index"
            ),
            index,
        )
        env = {**os.environ, "GIT_INDEX_FILE": str(index)}
        paths = [p for p in BUILD_PATHS if (ROOT / p).exists()]
        sh("git", "-C", str(ROOT), "add", "-A", "--", *paths, env=env)
        return sh("git", "-C", str(ROOT), "write-tree", env=env)


def default_runtime(tree: str) -> str:
    text = sh("git", "-C", str(ROOT), "show", f"{tree}:shared/src/duckhaven_shared/runtimes.py")
    return re.search(r'^DEFAULT_RUNTIME_ID\s*=\s*"([^"]+)"', text, re.M).group(1)


def build(tree: str, dockerfile: str, image: str, *build_args: str) -> None:
    log(f"building {image}")
    archive = subprocess.Popen(["git", "-C", str(ROOT), "archive", tree], stdout=subprocess.PIPE)
    args = [a for kv in build_args for a in ("--build-arg", kv)]
    r = subprocess.run(
        ["docker", "build", "-q", "-f", dockerfile, *args, "-t", image, "-"], stdin=archive.stdout
    )
    archive.stdout.close()
    if archive.wait() or r.returncode:
        raise SystemExit(f"build of {image} failed")


def write_stack(arm: str, ref: str, tree: str, api_image: str, agent_tag: str) -> None:
    """The ref's own deploy/ directory plus the few settings a benchmark needs."""
    work = STATE / "work" / arm
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    tar = subprocess.run(
        ["git", "-C", str(ROOT), "archive", tree, "deploy"], capture_output=True, check=True
    ).stdout
    with tempfile.TemporaryFile() as f:
        f.write(tar)
        f.seek(0)
        tarfile.open(fileobj=f).extractall(work, filter="data")
    net = f"dhperf-{arm}-internal"
    (work / "deploy" / ".env").write_text(
        "SECRET_KEY=perfgate-throwaway-secret-key-0123456789abcdef\n"
        "SQL_SESSIONS_ENABLED=true\nCOOKIE_SECURE=false\n"
    )
    (work / "override.yml").write_text(f"""services:
  # The admin password is in this file, so nothing is published beyond loopback.
  objectstore:
    ports: !override ["127.0.0.1:9000:9000", "127.0.0.1:9001:9001"]
  grafana:
    ports: !override ["127.0.0.1:3000:3000"]
  api:
    ports: !override ["127.0.0.1:8000:8000"]
    image: {api_image}
    environment:
      AGENT_IMAGE: ""
      AGENT_IMAGE_TAG: {agent_tag}
      SQL_SESSIONS_ENABLED: "true"
      SQL_SESSION_IDLE_TIMEOUT_S: "1800"
      SQL_SESSION_MAX_LIFETIME_S: "21600"
      ASSISTANT_ENABLED: "false"
      ELASTIC_DOCKER_NETWORK: {net}
networks:
  duckhaven_internal:
    name: {net}
""")


def cmd_prepare(a: argparse.Namespace) -> None:
    sh("git", "-C", str(ROOT), "fetch", "--tags", "--quiet", "origin")
    tag = a.baseline or latest_release()
    cand = a.candidate
    cand_tree = (
        worktree_tree()
        if cand == "WORKTREE"
        else sh("git", "-C", str(ROOT), "rev-parse", f"{cand}^{{tree}}")
    )
    record = STATE / "arms.json"
    previous = json.loads(record.read_text()) if record.exists() else {}
    arms = {}
    for arm, ref, tree in (
        ("base", tag, sh("git", "-C", str(ROOT), "rev-parse", f"{tag}^{{tree}}")),
        ("cand", cand, cand_tree),
    ):
        rt = default_runtime(tree)
        if arm == "base" and not a.build_baseline:
            # The published images are the release users actually run.
            ver = tag.removeprefix("v")
            api_image, agent_tag = f"{REPO}-api:{ver}", ver
        else:
            agent_tag = f"perf-{tree[:10]}"
            api_image = f"{REPO}-api:{agent_tag}"
        arms[arm] = {
            "ref": ref,
            "tree": tree,
            "api_image": api_image,
            "agent_tag": agent_tag,
            "default_runtime": rt,
        }

    # Every arm gets the compared and catalog-creating runtimes, and each default for
    # a `--runtime own` run.
    runtimes = sorted({RUNTIME, LAKE_RUNTIME, *(v["default_runtime"] for v in arms.values())})
    for arm, v in arms.items():
        published = arm == "base" and not a.build_baseline
        for rt in runtimes:
            image = f"{REPO}-agent:{v['agent_tag']}-duckdb{rt}"
            if published:
                log(f"pulling {image}")
                if subprocess.run(["docker", "pull", "-q", image]).returncode:
                    if rt == v["default_runtime"]:
                        raise SystemExit(f"release image {image} not available")
                    continue
            else:
                build(v["tree"], "agent/Dockerfile", image, f"DUCKHAVEN_RUNTIME={rt}")
            v.setdefault("agent_images", {})[rt] = image
        if published:
            log(f"pulling {v['api_image']}")
            sh("docker", "pull", "-q", v["api_image"])
        else:
            build(v["tree"], "api/Dockerfile", v["api_image"])
        if previous.get(arm, {}).get("tree") not in (None, v["tree"]) and not a.keep_data:
            # Another build wrote these volumes: its schema and file layout are not this one's.
            log(f"removing the {arm} volumes of the previous build")
            remove_agents(arm)
            compose(arm, "down", "--volumes", "--remove-orphans")
            for stale in STATE.glob(f"load-{arm}-*.json"):
                stale.unlink()
        write_stack(arm, v["ref"], v["tree"], v["api_image"], v["agent_tag"])
    STATE.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps(arms, indent=2))
    print(json.dumps(arms, indent=2))


# ── stack lifecycle ─────────────────────────────────────────────────────────
def compose(arm: str, *args: str) -> str:
    work = STATE / "work" / arm
    files = [work / "deploy" / "docker-compose.yml"]
    elastic = work / "deploy" / "docker-compose.elastic.yml"  # releases before elastic-only
    if elastic.exists():
        files.append(elastic)
    files.append(work / "override.yml")
    cmd = ["docker", "compose", "-p", f"dhperf-{arm}", "--project-directory", str(work / "deploy")]
    for f in files:
        cmd += ["-f", str(f)]
    # Only the arm's own .env decides settings; a developer's shell must not leak in.
    env = {
        k: os.environ[k]
        for k in ("PATH", "HOME", "DOCKER_HOST", "XDG_RUNTIME_DIR")
        if k in os.environ
    }
    return sh(*cmd, *args, env=env)


def foreign_stacks() -> list[str]:
    """Running DuckHaven containers that are not ours.

    A second API on this Docker host reaps the other's agents (they are claimed by label
    alone), and competes for ports and for the CPU being measured. `docker ps` shows a
    bare id once a tag has moved, so the image reference is read from each container.
    """
    ids = sh("docker", "ps", "-q").split()
    if not ids:
        return []
    # Agents belong to no compose project; the network says whose they are.
    fmt = (
        '{{.Name}}|{{.Config.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|'
        "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}"
    )
    out = []
    for row in sh("docker", "inspect", "-f", fmt, *ids).splitlines():
        name, image, project, networks = row.split("|")
        ours = project.startswith("dhperf-") or networks.startswith("dhperf-")
        if re.search(r"duckhaven-(api|agent)", image) and not ours:
            out.append(f"{name.lstrip('/')} (project {project or 'none'})")
    return out


def remove_agents(arm: str) -> None:
    ids = sh(
        "docker",
        "ps",
        "-aq",
        "--filter",
        f"network=dhperf-{arm}-internal",
        "--filter",
        "label=duckhaven-managed=true",
    ).split()
    if ids:
        sh("docker", "rm", "-fv", *ids)


def down(arm: str) -> None:
    if (STATE / "work" / arm).exists():
        remove_agents(arm)
        compose(arm, "stop")


def up(arm: str) -> None:
    others = foreign_stacks()
    if others:
        raise SystemExit(
            "Another DuckHaven stack is running: " + ", ".join(others) + "\n"
            "It would reap the benchmark's agents and share its CPU. Ask the user, then stop it "
            "with `docker compose stop` in its directory (and start it again afterwards)."
        )
    down("cand" if arm == "base" else "base")
    log(f"starting {arm}")
    compose(arm, "up", "-d", "--wait", "--wait-timeout", "300")
    # A release can add a service or a port that the override above does not cover.
    published = sh(
        "docker",
        "ps",
        "--filter",
        f"label=com.docker.compose.project=dhperf-{arm}",
        "--format",
        "{{.Names}} {{.Ports}}",
    )
    exposed = [line for line in published.splitlines() if re.search(r"(0\.0\.0\.0|\[::\]):", line)]
    if exposed:
        compose(arm, "stop")
        raise SystemExit("Stopped: ports published beyond loopback: " + "; ".join(exposed))


class Api:
    """Admin client for one running arm: first-run setup, workspaces, agents, a PAT."""

    def __init__(self, arm: str) -> None:
        self.arm = arm
        self.http = httpx.Client(base_url=API, timeout=120)
        if self.call("GET", "/setup/status")["needs_admin"]:
            with tempfile.TemporaryDirectory() as tmp:  # the API image has no shell
                sh("docker", "cp", f"dhperf-{arm}-api-1:/var/duckhaven/setup_token", f"{tmp}/t")
                token = Path(f"{tmp}/t").read_text().strip()
            self.call("POST", "/setup/admin", json=ADMIN, headers={"X-Setup-Token": token})
        self.call("POST", "/auth/login", json={k: ADMIN[k] for k in ("email", "password")})
        self.pat = self.call(
            "POST", "/me/pats", json={"name": f"perf-{time.time_ns()}", "expires_in_days": 1}
        )["token"]

    def call(self, method: str, path: str, **kw):
        r = self.http.request(method, path, **kw)
        if r.is_error:
            raise SystemExit(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
        return r.json() if r.content else {}

    def ensure_workspaces(self) -> None:
        for name, (ws, kind) in CATALOGS.items():
            r = self.http.post("/workspaces", json={"slug": ws, "name": ws})
            if r.status_code != 409:
                r.raise_for_status()
                self.call("POST", f"/workspaces/{ws}/catalogs", json={"name": name, "kind": kind})
            # A cache hit measures the cache, not the change.
            self.call("PATCH", f"/workspaces/{ws}", json={"result_cache_enabled": False})

    def agent(self, cpu: float, memory_gb: float, runtime: str) -> str:
        """A fresh agent for this block, so no session or reservation is carried in."""
        remove_agents(self.arm)
        a = self.call(
            "POST",
            "/admin/agents/elastic",
            json={
                "name": f"perf-{time.time_ns()}",
                "cpu": cpu,
                "memory_gb": memory_gb,
                "runtime_id": runtime,
                "allow_beta": True,
                "idle_timeout_minutes": 1440,
                "max_timeout_s": 3600,
            },
        )
        # Connected is not ready: work is refused until the agent has reported what it is.
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            seen = self.call("GET", f"/admin/agents/{a['id']}")
            if seen.get("status") == "healthy" and seen.get("capabilities") is not None:
                return a["id"]
            time.sleep(1)
        raise SystemExit(f"agent not ready after 300 s: {seen}")


def session(api: Api, agent: str, catalog: str, schema: str | None):
    from duckhaven_sql_connector import connect

    return connect(
        host="http://localhost:8000",
        workspace=CATALOGS[catalog][0],
        token=api.pat,
        agent=agent,
        catalog=catalog,
        schema=schema,
        compute_wait=300,
        timeout=1800,
        use_cache=False,
        application="perfgate",
    )


def run_sql(conn, sql: str) -> tuple[float, str, list]:
    cur = conn.cursor()
    t0 = time.perf_counter()
    cur.execute(sql)
    rows = cur.fetchall()
    return (time.perf_counter() - t0) * 1000, cur.query_id, rows


# ── data ────────────────────────────────────────────────────────────────────
def corpus(sf: float) -> Path:
    out = STATE / "corpus" / f"sf{sf:g}"
    if all((out / f"{t}.parquet").exists() for t in TABLES):
        return out
    out.mkdir(parents=True, exist_ok=True)
    log(f"generating TPC-H sf{sf:g}")
    db = out / "gen.duckdb"
    db.unlink(missing_ok=True)
    with duckdb.connect(str(db), config={"memory_limit": "8GB"}) as c:
        c.execute("INSTALL tpch; LOAD tpch")
        c.execute(f"CALL dbgen(sf={sf})")
        for t in TABLES:
            c.execute(f"COPY {t} TO '{out / f'{t}.parquet'}' (FORMAT parquet)")
        queries = c.execute("SELECT query_nr, query FROM tpch_queries() ORDER BY 1").fetchall()
    db.unlink()
    (out / "queries.json").write_text(json.dumps({f"q{n:02d}": q for n, q in queries}))
    return out


def runtime_for(a: argparse.Namespace, arm: dict) -> str:
    return arm["default_runtime"] if a.runtime == "own" else a.runtime


def queries(sf: float) -> dict[str, str]:
    return json.loads((corpus(sf) / "queries.json").read_text())


def cmd_load(a: argparse.Namespace) -> None:
    data = corpus(a.sf)
    schema = f"sf{a.sf:g}".replace(".", "_")
    rt = meta()
    for arm in ARMS:
        up(arm)
        api = Api(arm)
        api.ensure_workspaces()
        # A DuckLake catalog takes its format from the first agent that attaches it, and
        # builds can default differently. An older agent first gives both arms the same one.
        first = api.agent(a.cpu, a.memory_gb, LAKE_RUNTIME)
        with session(api, first, "lake", None) as conn:
            conn.cursor().execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        agent = api.agent(a.cpu, a.memory_gb, runtime_for(a, rt[arm]))
        times: dict[str, dict[str, float]] = {}
        for cat in CATALOGS:
            with session(api, agent, cat, None) as conn:
                conn.cursor().execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
                have = {r[0] for r in run_sql(conn, f"SHOW TABLES FROM {cat}.{schema}")[2]}
            with session(api, agent, cat, schema) as conn:
                for t in TABLES:
                    if t in have:
                        continue
                    f = conn.stage_files([f"{t}.parquet"]).files[0]
                    with (data / f"{t}.parquet").open("rb") as body:
                        httpx.put(f.put_url, content=body, timeout=1800).raise_for_status()
                    ms = run_sql(
                        conn, f"CREATE TABLE {t} AS SELECT * FROM read_parquet('{f.get_url}')"
                    )[0]
                    times.setdefault(cat, {})[t] = round(ms)
                    log(f"{arm} {cat}.{schema}.{t} {ms / 1000:.1f}s")
        if times:
            (STATE / f"load-{arm}-{schema}.json").write_text(json.dumps(times, indent=2))
        down(arm)


# ── resource sampling ───────────────────────────────────────────────────────
def host_state() -> dict:
    temp = freq = None
    for zone in Path("/sys/class/thermal").glob("thermal_zone*"):
        try:
            if (zone / "type").read_text().strip() == "x86_pkg_temp":
                temp = int((zone / "temp").read_text()) / 1000
        except OSError:
            pass
    clocks = []
    for f in Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_cur_freq"):
        try:
            clocks.append(int(f.read_text()) / 1e6)
        except OSError:
            pass
    if clocks:
        freq = round(sum(clocks) / len(clocks), 2)
    return {"temp_c": temp, "mean_ghz": freq, "load1": os.getloadavg()[0]}


class Sampler(threading.Thread):
    """CPU seconds and peak memory of the API and agent, from cgroup v2 (not `docker stats`)."""

    def __init__(self, arm: str) -> None:
        super().__init__(daemon=True)
        self.arm, self.done = arm, threading.Event()
        self.paths: dict[str, Path] = {}
        self.peak: dict[str, int] = {}

    def _cgroups(self) -> dict[str, Path]:
        ids = {"api": sh("docker", "inspect", "-f", "{{.Id}}", f"dhperf-{self.arm}-api-1")}
        agents = sh(
            "docker",
            "ps",
            "-q",
            "--no-trunc",
            "--filter",
            f"network=dhperf-{self.arm}-internal",
            "--filter",
            "label=duckhaven-managed=true",
        ).split()
        if agents:
            ids["agent"] = agents[0]
        out = {}
        for role, cid in ids.items():
            for p in (
                f"/sys/fs/cgroup/system.slice/docker-{cid}.scope",
                f"/sys/fs/cgroup/docker/{cid}",
            ):
                if Path(p).exists():
                    out[role] = Path(p)
        return out

    def cpu_seconds(self) -> dict[str, float]:
        out = {}
        for role, p in self.paths.items():
            try:
                stat = dict(line.split() for line in (p / "cpu.stat").read_text().splitlines())
                out[role] = int(stat["usage_usec"]) / 1e6
            except OSError:
                pass
        return out

    def run(self) -> None:
        while not self.done.wait(0.5):
            for role, p in self.paths.items():
                try:
                    stat = dict(
                        line.split() for line in (p / "memory.stat").read_text().splitlines()
                    )
                    self.peak[role] = max(self.peak.get(role, 0), int(stat["anon"]))
                except OSError:
                    pass

    def __enter__(self) -> Sampler:
        self.paths = self._cgroups()
        self.start_cpu = self.cpu_seconds()
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.done.set()
        self.join()

    def result(self) -> dict:
        end = self.cpu_seconds()
        return {
            "cpu_s": {r: round(end[r] - self.start_cpu[r], 3) for r in end if r in self.start_cpu},
            "peak_anon_mb": {r: round(v / 2**20) for r, v in self.peak.items()},
        }


# ── scenarios ───────────────────────────────────────────────────────────────
class Recorder:
    def __init__(self, run: str) -> None:
        self.dir = STATE / "runs" / run
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    def add(self, **row) -> None:
        row["at"] = datetime.now(UTC).isoformat(timespec="milliseconds")
        with self.lock, (self.dir / "results.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")


def measure(api: Api, conn, sql: str) -> dict:
    """Client time, the server's own duration, and what DuckDB's profile says."""
    try:
        client_ms, qid, rows = run_sql(conn, sql)
    except Exception as exc:  # a failure is a result: a change must not add any
        return {"error": str(exc)[:500]}
    detail = api.call("GET", f"/queries/{qid}")
    r = api.http.get(f"/queries/{qid}/profile")
    # A write has no profile: the endpoint answers 200 with `null`.
    s = ((r.json() or {}).get("summary") or {}) if r.status_code == 200 else {}
    canon = sorted(
        "|".join(f"{v:.6g}" if isinstance(v, float) else str(v) for v in row) for row in rows
    )
    return {
        "client_ms": round(client_ms, 2),
        "server_ms": detail.get("duration_ms"),
        "rows": len(rows),
        "digest": hashlib.sha256("\n".join(canon).encode()).hexdigest()[:16],
        **{
            k: s.get(k)
            for k in (
                "latency_ms",
                "cpu_time_ms",
                "peak_memory_bytes",
                "spill_bytes",
                "bytes_read",
                "reserved_memory_bytes",
            )
        },
    }


SCENARIOS = ("idle", "warm", "cold", "concurrent", "overhead", "rest", "write")


def block(api: Api, arm: str, rec: Recorder, pno: int, cat: str, a, runtime: str) -> None:
    """Every scenario for one arm on one catalog, on one fresh agent."""
    schema = f"sf{a.sf:g}".replace(".", "_")
    qs = queries(a.sf)
    agent = api.agent(a.cpu, a.memory_gb, runtime)
    common = {"arm": arm, "pass": pno, "catalog": cat, "runtime": runtime, "sf": a.sf}
    with session(api, agent, cat, schema) as conn:  # also the one session that boots the agent
        run_sql(conn, "SELECT 1")
    time.sleep(20)  # past start-up work, so idle footprint and first timings are comparable

    def scenario(name: str):
        return Sampler(arm), name

    def finish(s: Sampler, name: str, wall: float, n: int) -> None:
        rec.add(
            **common,
            scenario=name,
            kind="resources",
            wall_s=round(wall, 3),
            n=n,
            **s.result(),
            host=host_state(),
        )

    def idle_scenario() -> None:
        s, name = scenario("idle")
        with s:
            time.sleep(15)
        finish(s, name, 15, 0)

    def warm_scenario() -> None:
        s, name = scenario("warm")
        with session(api, agent, cat, schema) as conn:
            for sql in qs.values():  # one untimed lap fills the file and metadata caches
                measure(api, conn, sql)
            t0 = time.perf_counter()
            with s:
                for rep in range(a.reps):
                    for q, sql in qs.items():
                        rec.add(
                            **common, scenario=name, query=q, rep=rep, **measure(api, conn, sql)
                        )
            finish(s, name, time.perf_counter() - t0, a.reps * len(qs))

    def cold_scenario() -> None:
        s, name = scenario("cold")
        t0 = time.perf_counter()
        with s:
            for q, sql in qs.items():  # a new session is a new DuckDB: no file or metadata cache
                opened = time.perf_counter()
                with session(api, agent, cat, schema) as conn:
                    open_ms = (time.perf_counter() - opened) * 1000
                    rec.add(
                        **common,
                        scenario=name,
                        query=q,
                        rep=0,
                        open_ms=round(open_ms, 2),
                        **measure(api, conn, sql),
                    )
        finish(s, name, time.perf_counter() - t0, len(qs))

    def concurrent_scenario() -> None:
        def one(item):
            q, sql = item
            try:
                with session(api, agent, cat, schema) as conn:
                    return q, measure(api, conn, sql)
            except Exception as exc:
                return q, {"error": str(exc)[:500]}

        s, name = scenario("concurrent")
        t0 = time.perf_counter()
        with s:
            for rep in range(a.reps):
                start = time.perf_counter()
                with ThreadPoolExecutor(a.streams) as pool:
                    for q, m in pool.map(one, qs.items()):
                        rec.add(**common, scenario=name, query=q, rep=rep, **m)
                rec.add(
                    **common,
                    scenario=name,
                    query="round",
                    rep=rep,
                    round_ms=round((time.perf_counter() - start) * 1000, 2),
                )
        finish(s, name, time.perf_counter() - t0, a.reps * len(qs))

    def overhead_scenario() -> None:
        # Per-statement overhead: DuckDB does almost nothing here, so the time is DuckHaven's.
        probes = {
            "select1": "SELECT 1",
            "tiny_scan": "SELECT count(*) FROM region",
            "page_200": "SELECT * FROM orders LIMIT 200",
            "page_5000": "SELECT * FROM orders LIMIT 5000",
        }
        s, name = scenario("overhead")
        t0 = time.perf_counter()
        with session(api, agent, cat, schema) as conn:
            with s:
                for q, sql in probes.items():
                    for rep in range(a.probe_reps):
                        rec.add(
                            **common,
                            scenario=name,
                            query=q,
                            rep=rep,
                            client_ms=round(run_sql(conn, sql)[0], 2),
                        )
        finish(s, name, time.perf_counter() - t0, a.probe_reps * len(probes))

    def rest_scenario() -> None:
        ws = CATALOGS[cat][0]
        reads = {
            "rest_history": f"/workspaces/{ws}/queries",
            "rest_catalogs": f"/workspaces/{ws}/catalogs",
            "rest_workspaces": "/workspaces",
            "rest_me": "/me",
        }
        s, name = scenario("rest")
        t0 = time.perf_counter()
        with s:
            for q, path in reads.items():
                if api.http.get(path).status_code != 200:
                    log(f"skipping {path}: not 200 on {arm}")
                    continue
                for rep in range(a.probe_reps):
                    start = time.perf_counter()
                    api.call("GET", path)
                    rec.add(
                        **common,
                        scenario=name,
                        query=q,
                        rep=rep,
                        client_ms=round((time.perf_counter() - start) * 1000, 2),
                    )
        finish(s, name, time.perf_counter() - t0, a.probe_reps * len(reads))

    def write_scenario() -> None:
        # Writes go to new names each time; dropping would start background purges mid-run.
        stamp = f"w{time.time_ns()}"

        def writes(t: str) -> tuple[tuple[str, str], ...]:
            return (
                ("ctas", f"CREATE TABLE {t} AS SELECT * FROM orders"),
                ("insert", f"INSERT INTO {t} SELECT * FROM orders WHERE o_orderkey % 100 = 0"),
                ("delete", f"DELETE FROM {t} WHERE o_orderkey % 100 = 1"),
            )

        s, name = scenario("write")
        with session(api, agent, cat, schema) as conn:
            for _, sql in writes(f"{stamp}_warmup"):  # untimed: reads the source, loads writers
                measure(api, conn, sql)
            t0 = time.perf_counter()
            with s:
                for rep in range(a.reps):
                    for q, sql in writes(f"{stamp}_{rep}"):
                        rec.add(
                            **common, scenario=name, query=q, rep=rep, **measure(api, conn, sql)
                        )
            finish(s, name, time.perf_counter() - t0, a.reps * 3)
            # Writes return no rows, so compare what they left behind (untimed: digest only).
            for rep in range(a.reps):
                left = measure(
                    api,
                    conn,
                    f"SELECT count(*), sum(o_orderkey), sum(o_totalprice) FROM {stamp}_{rep}",
                )
                kept = {k: left[k] for k in ("rows", "digest", "error") if k in left}
                rec.add(**common, scenario=name, query="left_behind", rep=rep, **kept)

    runs = (
        idle_scenario,
        warm_scenario,
        cold_scenario,
        concurrent_scenario,
        overhead_scenario,
        rest_scenario,
        write_scenario,
    )
    for name, run in zip(SCENARIOS, runs, strict=True):
        if name in a.only:
            run()


def cmd_gate(a: argparse.Namespace) -> None:
    arms = meta()
    rec = Recorder(a.run)
    (rec.dir / "meta.json").write_text(
        json.dumps(
            {
                "arms": arms,
                "args": {k: v for k, v in vars(a).items() if k != "fn"},
                "images": {arm: compose(arm, "config", "--images").split() for arm in ARMS},
            },
            indent=2,
        )
    )
    for pno in range(1, a.passes + 1):
        # base-cand, cand-base, ...: drift (mostly heat) cancels instead of favouring one arm.
        for arm in ARMS if pno % 2 else ARMS[::-1]:
            up(arm)
            api = Api(arm)
            api.ensure_workspaces()
            runtime = runtime_for(a, arms[arm])
            for cat in a.catalog if pno % 2 else a.catalog[::-1]:
                log(f"pass {pno} {arm} {cat} runtime {runtime}: {host_state()}")
                block(api, arm, rec, pno, cat, a, runtime)
            down(arm)
    log(f"done: analyse.py {a.run}")


# ── DuckDB alone ────────────────────────────────────────────────────────────
ENGINE_PROBE = r"""
import hashlib, json, sys, time, duckdb
cfg = json.loads(sys.argv[1])
con = duckdb.connect(config={"threads": cfg["threads"], "memory_limit": cfg["memory"],
                             "temp_directory": "/tmp/spill"})
for t in cfg["tables"]:
    con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet('/data/{t}.parquet')")
queries = json.load(open("/data/queries.json"))
for sql in queries.values():
    con.execute(sql).fetchall()
for rep in range(cfg["reps"]):
    for name, sql in queries.items():
        w, c = time.perf_counter(), time.process_time()
        rows = con.execute(sql).fetchall()
        wall, cpu = time.perf_counter() - w, time.process_time() - c
        canon = sorted("|".join(f"{v:.6g}" if isinstance(v, float) else str(v) for v in r)
                       for r in rows)
        print(json.dumps({"query": name, "rep": rep, "client_ms": wall * 1000,
                          "cpu_time_ms": cpu * 1000, "rows": len(rows),
                          "digest": hashlib.sha256("\n".join(canon).encode()).hexdigest()[:16],
                          "duckdb": duckdb.__version__}), flush=True)
"""


def cmd_engine(a: argparse.Namespace) -> None:
    """DuckDB from each arm's agent image over local Parquet: no DuckHaven, no object store."""
    data = corpus(a.sf)
    rec = Recorder(a.run)
    arms = meta()
    cfg = json.dumps(
        {
            "threads": int(a.cpu),
            "memory": f"{a.memory_gb * 0.75:g}GB",
            "tables": TABLES,
            "reps": a.reps,
        }
    )
    for pno in range(1, a.passes + 1):
        for arm in ARMS if pno % 2 else ARMS[::-1]:
            rt = runtime_for(a, arms[arm])
            image = arms[arm]["agent_images"][rt]
            log(f"engine pass {pno} {arm} {image}: {host_state()}")
            out = sh(
                "docker",
                "run",
                "--rm",
                "-i",
                "--network",
                "none",
                "--cpus",
                str(a.cpu),
                "--memory",
                f"{a.memory_gb}g",
                "--memory-swap",
                f"{a.memory_gb}g",
                "-v",
                f"{data}:/data:ro",
                image,
                "-",
                cfg,
                input=ENGINE_PROBE,
            )
            for line in out.splitlines():
                row = json.loads(line)
                rec.add(
                    arm=arm,
                    scenario="engine",
                    catalog="local",
                    runtime=rt,
                    sf=a.sf,
                    **{"pass": pno},
                    **row,
                )


def cmd_clean(a: argparse.Namespace) -> None:
    for arm in ARMS:
        if (STATE / "work" / arm).exists():
            remove_agents(arm)
            compose(arm, "down", "--volumes", "--remove-orphans")
    log("perf stacks and their volumes removed; corpus and results kept")


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(required=True)
    s = sub.add_parser("prepare", help="get images and compose files for both arms")
    s.add_argument("--baseline", help="release tag (default: the latest)")
    s.add_argument("--candidate", default="WORKTREE", help="git ref, or WORKTREE (default)")
    s.add_argument("--build-baseline", action="store_true", help="build the tag instead of pulling")
    s.add_argument(
        "--keep-data",
        action="store_true",
        help="keep loaded data: only if neither migrations nor writing changed",
    )
    s.set_defaults(fn=cmd_prepare)
    for name, fn, help_ in (
        ("load", cmd_load, "load TPC-H into both arms (once per scale)"),
        ("engine", cmd_engine, "TPC-H on DuckDB alone"),
        ("gate", cmd_gate, "TPC-H and overhead through DuckHaven, ABBA"),
    ):
        s = sub.add_parser(name, help=help_)
        s.set_defaults(fn=fn)
        s.add_argument("--sf", type=float, default=1)
        s.add_argument("--cpu", type=float, default=4)
        s.add_argument("--memory-gb", type=float, default=8)
        s.add_argument(
            "--runtime",
            default=RUNTIME,
            help="DuckDB runtime of both arms, or 'own' for each build's (default: %(default)s)",
        )
        if name != "load":
            s.add_argument("--run", required=True, help="results directory name")
            s.add_argument("--passes", type=int, default=2)
            s.add_argument("--reps", type=int, default=3)
        if name == "gate":
            s.add_argument("--streams", type=int, default=8, help="concurrent sessions")
            s.add_argument("--probe-reps", type=int, default=30)
            s.add_argument(
                "--only",
                nargs="+",
                default=SCENARIOS,
                choices=SCENARIOS,
                help="scenarios to run, to reproduce one cell (not a gate)",
            )
            s.add_argument("--catalog", nargs="+", default=list(CATALOGS), choices=list(CATALOGS))
    for arm_cmd, fn in (("up", up), ("down", down)):
        s = sub.add_parser(arm_cmd, help=f"{arm_cmd} one arm, for profiling")
        s.add_argument("arm", choices=ARMS)
        s.set_defaults(fn=lambda a, fn=fn: fn(a.arm))
    sub.add_parser("clean", help="remove perf stacks and volumes").set_defaults(fn=cmd_clean)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
