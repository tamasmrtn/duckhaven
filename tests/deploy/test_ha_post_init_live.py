"""deploy/ha/patroni-post-init.sh against a real Postgres, Docker-gated.

test_compose_ha_postgres.py checks the manifest; this checks that the script does
what it says with a hostile password. It runs the script from the host with a
`psql` shim that forwards to a throwaway Postgres container, so it needs neither
Spilo (1.5 GB) nor a compose stack. Enable with:

    RUN_DOCKER_TESTS=1 make test-deploy

Booting the real Spilo cluster is a manual check: set DUCKHAVEN_DB_PASSWORD, bring
up etcd, patroni-1, patroni-2 and pg-haproxy, then log in as `duckhaven` through
pg-haproxy.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "ha" / "patroni-post-init.sh"
IMAGE = yaml.safe_load((ROOT / "deploy" / "docker-compose.yml").read_text())["services"][
    "postgres"
]["image"]
CONNINFO = "user=postgres dbname=postgres"  # the local socket, which is trusted
# A quote, a double quote, a dollar, a backslash, a semicolon and a comment marker.
HOSTILE = 'it\'s "a" $pw \\ ; --x'

pytestmark = pytest.mark.skipif(
    not (os.getenv("RUN_DOCKER_TESTS") and shutil.which("docker")),
    reason="RUN_DOCKER_TESTS not set or no docker CLI; skipping Docker test",
)


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


def _sql(pg: str, sql: str) -> str:
    return _docker("exec", pg, "psql", "-U", "postgres", "-tAc", sql).stdout.strip()


@pytest.fixture
def postgres() -> Iterator[str]:
    """A fresh Postgres that trusts local connections and checks SCRAM over TCP."""
    pg = f"dh-ha-init-test-{uuid.uuid4().hex[:8]}"
    _docker(
        "run", "-d", "--name", pg, "-e", "POSTGRES_PASSWORD=unused",
        "-e", "POSTGRES_HOST_AUTH_METHOD=trust", IMAGE,
    )  # fmt: skip
    try:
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
        # Everything but the loopback trust line uses SCRAM, as Spilo's pg_hba does.
        _docker(
            "exec", pg, "sh", "-c",
            "sed -i 's/^host.*all.*all.*127.0.0.1.*/host all all 127.0.0.1\\/32 scram-sha-256/' "
            "$PGDATA/pg_hba.conf && psql -U postgres -c 'SELECT pg_reload_conf()'",
        )  # fmt: skip
        yield pg
    finally:
        _docker("rm", "-f", pg, check=False)


def _run_script(tmp_path: Path, pg: str, password: str) -> subprocess.CompletedProcess[str]:
    shim = tmp_path / "bin"
    shim.mkdir(exist_ok=True)
    psql = shim / "psql"
    psql.write_text(f'#!/bin/sh\nexec docker exec -i {pg} psql "$@"\n')
    psql.chmod(psql.stat().st_mode | stat.S_IEXEC)
    password_file = tmp_path / "password"
    password_file.write_text(password)
    env = {
        **os.environ,
        "PATH": f"{shim}:{os.environ['PATH']}",
        "DUCKHAVEN_DB_PASSWORD_FILE": str(password_file),
        # The variable Spilo strips: set to a decoy to prove the script ignores it.
        "DUCKHAVEN_DB_PASSWORD": "decoy",
    }
    return subprocess.run(
        ["bash", str(SCRIPT), CONNINFO], env=env, capture_output=True, text=True, check=False
    )


def _login(pg: str, password: str, database: str = "polaris") -> bool:
    result = _docker(
        "exec", "-e", f"PGPASSWORD={password}", pg, "psql", "-h", "127.0.0.1",
        "-U", "duckhaven", "-d", database, "-tAc", "SELECT current_user",
        check=False,
    )  # fmt: skip
    return result.returncode == 0 and result.stdout.strip() == "duckhaven"


@pytest.mark.parametrize("password", ["plain-pw", HOSTILE], ids=["plain", "hostile"])
def test_role_gets_the_password_from_the_file(postgres, tmp_path, password):
    result = _run_script(tmp_path, postgres, password)

    assert result.returncode == 0, result.stderr
    assert _login(postgres, password)
    assert not _login(postgres, "decoy")
    assert not _login(postgres, "duckhaven")
    owners = _sql(
        postgres,
        "SELECT string_agg(datname || ':' || pg_get_userbyid(datdba), ',' ORDER BY datname) "
        "FROM pg_database WHERE datname IN ('duckhaven', 'polaris')",
    )
    assert owners == "duckhaven:duckhaven,polaris:duckhaven"


def test_rerun_is_a_no_op(postgres, tmp_path):
    assert _run_script(tmp_path, postgres, "first-pw").returncode == 0
    # A re-bootstrap must not touch an existing role, even given another password.
    assert _run_script(tmp_path, postgres, "second-pw").returncode == 0

    assert _login(postgres, "first-pw")
    assert not _login(postgres, "second-pw")


def test_password_does_not_reach_the_server_log(postgres, tmp_path):
    _docker(
        "exec", postgres, "psql", "-U", "postgres", "-c", "ALTER SYSTEM SET log_statement='ddl'"
    )
    _docker("exec", postgres, "psql", "-U", "postgres", "-c", "SELECT pg_reload_conf()")

    assert _run_script(tmp_path, postgres, "log-me-not-123").returncode == 0

    assert "log-me-not-123" not in _docker("logs", postgres).stderr
