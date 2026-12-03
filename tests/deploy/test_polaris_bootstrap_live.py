"""The compose `polaris-bootstrap` service against a real Postgres, Docker-gated.

test_compose_polaris_bootstrap.py checks the manifest; this checks that the
manifest works. It runs the admin tool with the environment and command read
from deploy/docker-compose.yml, against a throwaway Postgres on a throwaway
network, so it does not need the compose stack. Enable with:

    RUN_DOCKER_TESTS=1 make test-deploy

Covered for the pinned default (1.7.0) and for 1.8.0, the release that stopped
creating the schema (issue #596):

- a fresh database bootstraps, with the tables in `polaris_schema`;
- a re-run exits 0, so `compose up` stays idempotent;
- a wrong password exits non-zero, so `polaris` never starts on a failure.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]

with (ROOT / "deploy" / "docker-compose.yml").open() as f:
    SERVICES = yaml.safe_load(f)["services"]

BOOTSTRAP = SERVICES["polaris-bootstrap"]
VERSIONS = ["1.7.0", "1.8.0"]
PASSWORD = "bootstrap-test"

pytestmark = pytest.mark.skipif(
    not (os.getenv("RUN_DOCKER_TESTS") and shutil.which("docker")),
    reason="RUN_DOCKER_TESTS not set or no docker CLI; skipping Docker test",
)


def _defaults(value: str) -> str:
    """Resolve compose `${VAR:-default}` interpolation to the default."""
    return re.sub(r"\$\{[A-Z_]+:-([^}]*)\}", r"\1", value)


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


def _psql(pg: str, sql: str) -> str:
    return _docker(
        "exec", pg, "psql", "-U", "postgres", "-d", "polaris", "-tAc", sql
    ).stdout.strip()


@pytest.fixture
def postgres() -> Iterator[tuple[str, str]]:
    """A fresh Postgres with an empty `polaris` database, as postgres-init leaves it.

    Yields (network, container). Uses the stack's own Postgres image.
    """
    suffix = uuid.uuid4().hex[:8]
    network, pg = f"dh-boot-test-{suffix}", f"dh-boot-test-pg-{suffix}"
    _docker("network", "create", network)
    try:
        _docker(
            "run", "-d", "--name", pg, "--network", network,
            "-e", f"POSTGRES_PASSWORD={PASSWORD}", "-e", "POSTGRES_DB=polaris",
            SERVICES["postgres"]["image"],
        )  # fmt: skip
        # pg_isready answers during the init-time server too, so wait for the
        # final server: the one that accepts a query over TCP.
        for _ in range(60):
            probe = _docker(
                "exec", pg, "psql", "-h", "127.0.0.1", "-U", "postgres", "-c", "SELECT 1",
                check=False,
            )  # fmt: skip
            if probe.returncode == 0:
                break
            time.sleep(1)
        else:
            pytest.fail("Postgres did not become ready")
        yield network, pg
    finally:
        _docker("rm", "-f", pg, check=False)
        _docker("network", "rm", network, check=False)


def _bootstrap(network: str, pg: str, version: str, password: str = PASSWORD) -> int:
    """Run the compose service's command and environment against `pg`."""
    env = {k: _defaults(str(v)) for k, v in BOOTSTRAP["environment"].items()}
    env["QUARKUS_DATASOURCE_JDBC_URL"] = f"jdbc:postgresql://{pg}:5432/polaris"
    env["QUARKUS_DATASOURCE_USERNAME"] = "postgres"
    env["QUARKUS_DATASOURCE_PASSWORD"] = password
    image = BOOTSTRAP["image"].replace(re.search(r"\$\{[^}]+\}", BOOTSTRAP["image"])[0], version)
    env_args = [arg for k, v in env.items() for arg in ("-e", f"{k}={v}")]
    command = [_defaults(arg) for arg in BOOTSTRAP["command"]]
    result = _docker("run", "--rm", "--network", network, *env_args, image, *command, check=False)
    return result.returncode


@pytest.mark.parametrize("version", VERSIONS)
def test_fresh_database_bootstraps_and_reruns_cleanly(postgres, version):
    network, pg = postgres

    assert _bootstrap(network, pg, version) == 0
    assert _psql(pg, "SELECT to_regclass('polaris_schema.entities') IS NOT NULL") == "t"
    assert _psql(pg, "SELECT count(*) FROM polaris_schema.entities WHERE name = 'root'") != "0"

    # The next `compose up` re-runs the one-shot; it must not block `polaris`.
    assert _bootstrap(network, pg, version) == 0


@pytest.mark.parametrize("version", VERSIONS)
def test_a_failed_bootstrap_exits_non_zero(postgres, version):
    network, pg = postgres

    assert _bootstrap(network, pg, version, password="wrong") != 0
