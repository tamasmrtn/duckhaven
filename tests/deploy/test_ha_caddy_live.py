"""deploy/ha/Caddyfile in front of two replicas, one of which stops. Docker-gated.

Issue #664: Caddy kept routing to a stopped replica until the next health check, so
clients saw 502s for a few seconds, then 503 `no upstreams available` under
concurrency (round_robin's shared counter can pick the dead host twice). This runs
the shipped Caddyfile unchanged: the backends are `caddy respond` containers with
the network aliases api-1 and api-2, so it needs neither the API image nor Postgres.
Enable with:

    RUN_DOCKER_TESTS=1 make test-deploy

The stopped-replica DNS stall (a request taking ~3s while Docker's resolver forgets
the name) depends on the host's resolver, so these tests assert no failures, not
latency.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CADDYFILE = ROOT / "deploy" / "ha" / "Caddyfile"
IMAGE = yaml.safe_load((ROOT / "deploy" / "docker-compose.ha.yml").read_text())["services"][
    "caddy"
]["image"]
# The Caddyfile's health_interval is 5s; wait past one check plus its timeout so the
# stopped replica is out of rotation before the concurrent burst.
HEALTH_SETTLE_S = 8

pytestmark = pytest.mark.skipif(
    not (os.getenv("RUN_DOCKER_TESTS") and shutil.which("docker")),
    reason="RUN_DOCKER_TESTS not set or no docker CLI; skipping Docker test",
)


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


def _get(url: str) -> int:
    """The status Caddy answered, or 0 when it did not answer at all."""
    try:
        with urllib.request.urlopen(url, timeout=15) as response:  # noqa: S310
            return response.status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError:
        return 0


@pytest.fixture
def stack() -> Iterator[tuple[str, str]]:
    """Caddy plus two replicas; yields the proxy's base URL and the api-1 container."""
    suffix = uuid.uuid4().hex[:8]
    net = f"dh-ha-caddy-{suffix}"
    replicas = {name: f"dh-ha-caddy-{name}-{suffix}" for name in ("api-1", "api-2")}
    proxy = f"dh-ha-caddy-proxy-{suffix}"
    _docker("network", "create", net)
    try:
        for alias, container in replicas.items():
            _docker(
                "run", "-d", "--name", container, "--network", net, "--network-alias", alias,
                IMAGE, "caddy", "respond", "--listen", ":8000", "ok",
            )  # fmt: skip
        _docker(
            "run", "-d", "--name", proxy, "--network", net, "-p", "127.0.0.1::80",
            "-v", f"{CADDYFILE}:/etc/caddy/Caddyfile:ro", IMAGE,
        )  # fmt: skip
        port = _docker("port", proxy, "80/tcp").stdout.split(":")[-1].strip()
        base = f"http://127.0.0.1:{port}"
        for _ in range(30):
            if _get(f"{base}/api/me") == 200:
                break
            time.sleep(1)
        else:
            pytest.fail("Caddy did not start serving")
        yield base, replicas["api-1"]
    finally:
        _docker("rm", "-f", proxy, *replicas.values(), check=False)
        _docker("network", "rm", net, check=False)


def test_a_stopped_replica_is_invisible_to_a_sequential_client(stack):
    """The first requests after the stop, before any health check has noticed."""
    base, api_1 = stack
    _docker("kill", api_1)
    statuses = []
    for _ in range(60):
        statuses.append(_get(f"{base}/api/me"))
        time.sleep(0.05)
    assert set(statuses) == {200}, [s for s in statuses if s != 200]


def test_a_stopped_replica_is_invisible_to_concurrent_clients(stack):
    """After the health check removed it: round_robin must not 503 with a replica left."""
    base, api_1 = stack
    _docker("kill", api_1)
    time.sleep(HEALTH_SETTLE_S)
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(lambda _: _get(f"{base}/api/me"), range(400)))
    assert set(statuses) == {200}, sorted({s for s in statuses if s != 200})
