"""The compose `grafana` service against a real Tempo, Docker-gated.

test_compose_observability.py checks the manifest; this checks that the
manifest does what it says (issue #630). It runs Grafana with the environment,
image and provisioning read from deploy/docker-compose.yml, next to a Tempo
started from the same compose service, on a throwaway network, so it does not
need the compose stack. Enable with:

    RUN_DOCKER_TESTS=1 make test-deploy

An anonymous visitor must be able to:

- search traces: the provisioned Tempo datasource answers through Grafana;
- open Explore, where traces are searched.

and must not be able to:

- add or change a datasource, which would let them point Grafana at any service
  on the compose network;
- change Grafana's settings.

The last two are the reason the role is Viewer and not Admin. The first two are
the reason `GF_USERS_VIEWERS_CAN_EDIT` is set: a plain Viewer cannot open
Explore. Bumping `GRAFANA_IMAGE_TAG` is the change this test guards.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"

with (DEPLOY / "docker-compose.yml").open() as f:
    SERVICES = yaml.safe_load(f)["services"]

GRAFANA = SERVICES["grafana"]
TEMPO = SERVICES["tempo"]

pytestmark = pytest.mark.skipif(
    not (os.getenv("RUN_DOCKER_TESTS") and shutil.which("docker")),
    reason="RUN_DOCKER_TESTS not set or no docker CLI; skipping Docker test",
)


def _defaults(value: str) -> str:
    """Resolve compose `${VAR:-default}` interpolation to the default."""
    return re.sub(r"\$\{[A-Z_]+:-([^}]*)\}", r"\1", value)


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


def _request(base: str, method: str, path: str, body: dict | None = None) -> tuple[int, str]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, method=method, data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode()
    except OSError:
        return 0, ""


def _wait(base: str, method: str, path: str, want: int, seconds: int = 90) -> str:
    """Poll until the request returns `want`; fail with the last answer otherwise."""
    last: tuple[int, str] = (0, "")
    for _ in range(seconds):
        last = _request(base, method, path)
        if last[0] == want:
            return last[1]
        time.sleep(1)
    pytest.fail(f"{method} {path} never returned {want}; last answer {last}")


@pytest.fixture(scope="module")
def grafana() -> Iterator[str]:
    """The compose Grafana beside the compose Tempo. Yields Grafana's base URL.

    Grafana is published on a random loopback port instead of the compose file's
    3000, so the test cannot collide with a running stack.
    """
    suffix = uuid.uuid4().hex[:8]
    network = f"dh-grafana-test-{suffix}"
    tempo, graf = f"{network}-tempo", f"{network}-grafana"
    _docker("network", "create", network)
    try:
        _docker(
            "run", "-d", "--name", tempo, "--network", network, "--network-alias", "tempo",
            "-v", f"{DEPLOY / 'tempo' / 'tempo.yaml'}:/etc/tempo.yaml:ro",
            "-v", "/var/tempo",
            _defaults(TEMPO["image"]), *TEMPO["command"],
        )  # fmt: skip
        env_args = [arg for k, v in GRAFANA["environment"].items() for arg in ("-e", f"{k}={v}")]
        _docker(
            "run", "-d", "--name", graf, "--network", network, "-p", "127.0.0.1::3000",
            *env_args,
            "-v", f"{DEPLOY / 'grafana' / 'provisioning' / 'datasources'}"
            ":/etc/grafana/provisioning/datasources:ro",
            _defaults(GRAFANA["image"]),
        )  # fmt: skip
        host_port = _docker("port", graf, "3000/tcp").stdout.split(":")[-1].strip()
        base = f"http://127.0.0.1:{host_port}"
        _wait(base, "GET", "/api/health", 200)
        yield base
    finally:
        _docker("rm", "-fv", graf, tempo, check=False)
        _docker("network", "rm", network, check=False)


def _datasource_uid(base: str) -> str:
    status, body = _request(base, "GET", "/api/datasources")
    assert status == 200, body
    datasources = json.loads(body)
    assert [d["type"] for d in datasources] == ["tempo"]
    return datasources[0]["uid"]


def test_anonymous_visitor_can_search_traces_through_the_provisioned_datasource(grafana):
    uid = _datasource_uid(grafana)

    # Tempo answers /api/echo once it is ready, so this proves the whole path:
    # anonymous request, Grafana datasource proxy, Tempo on the compose network.
    echo = _wait(grafana, "GET", f"/api/datasources/proxy/uid/{uid}/api/echo", 200)
    assert echo.strip() == "echo"


def test_anonymous_visitor_can_open_explore(grafana):
    status, body = _request(grafana, "GET", "/api/access-control/user/permissions")
    assert status == 200, body
    permissions = json.loads(body)

    assert "datasources:query" in permissions
    # Without GF_USERS_VIEWERS_CAN_EDIT a Viewer lacks this and /explore redirects away.
    assert "datasources:explore" in permissions


def test_anonymous_visitor_cannot_add_a_datasource(grafana):
    # A datasource is an outbound HTTP client: an admin could aim it at any
    # service on the compose network and read the answer.
    status, body = _request(
        grafana,
        "POST",
        "/api/datasources",
        {"name": "probe", "type": "prometheus", "url": "http://api:8000/api", "access": "proxy"},
    )

    assert status == 403, body
    assert [d["type"] for d in json.loads(_request(grafana, "GET", "/api/datasources")[1])] == [
        "tempo"
    ]


def test_anonymous_visitor_cannot_change_settings_or_the_provisioned_datasource(grafana):
    uid = _datasource_uid(grafana)

    assert _request(grafana, "GET", "/api/admin/settings")[0] in (401, 403)
    assert _request(grafana, "DELETE", f"/api/datasources/uid/{uid}")[0] == 403
    assert _request(grafana, "PUT", "/api/org", {"name": "changed"})[0] == 403
