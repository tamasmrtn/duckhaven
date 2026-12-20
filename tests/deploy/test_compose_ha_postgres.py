"""The HA Postgres cluster's first-boot setup, from issue #663.

Spilo strips the container environment before it starts Patroni, so the
`post_init` script cannot read DUCKHAVEN_DB_PASSWORD: the role was always created
with the default password and Polaris and the API were refused. Compose mounts the
password as a file instead. This asserts the manifest and the script text;
test_ha_post_init_live.py runs the script against a real Postgres.
"""

import re
from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
SCRIPT = (DEPLOY / "ha" / "patroni-post-init.sh").read_text()

with (DEPLOY / "docker-compose.ha.yml").open() as f:
    HA = yaml.safe_load(f)

NODES = pytest.mark.parametrize("node", ["patroni-1", "patroni-2"])
CONFIG = "duckhaven_db_password"


def _script_default_path() -> str:
    match = re.search(r"DUCKHAVEN_DB_PASSWORD_FILE:-([^}]+)\}", SCRIPT)
    assert match, "the script must default to a mounted password file"
    return match[1]


def test_password_config_defaults_to_the_documented_password():
    """Unset DUCKHAVEN_DB_PASSWORD still boots: the API and Polaris default the same way."""
    assert HA["configs"][CONFIG]["content"] == "${DUCKHAVEN_DB_PASSWORD:-duckhaven}"


@NODES
def test_every_node_mounts_the_password_where_the_script_reads_it(node):
    """Either node can win bootstrap, so both need the file."""
    mounts = {c["source"]: c["target"] for c in HA["services"][node]["configs"]}
    assert mounts[CONFIG] == _script_default_path()


@NODES
def test_post_init_script_is_mounted(node):
    volumes = HA["services"][node]["volumes"]
    assert "./ha/patroni-post-init.sh:/post-init.sh:ro" in volumes


def test_script_does_not_read_the_password_from_the_environment():
    """The regression: the variable is empty inside post_init, so the default always won."""
    assert not re.search(r"\$\{?DUCKHAVEN_DB_PASSWORD(?!_FILE)\b", SCRIPT)


def test_script_keeps_the_password_out_of_a_bare_create_role():
    """A top-level CREATE ROLE is logged with the password under log_statement=ddl."""
    sql = SCRIPT.split("<<-'SQL'", 1)[1]
    assert re.search(r"^\s*CREATE ROLE", sql, re.M) is None


def test_patroni_nodes_keep_the_variable_for_docker_exec():
    """backup-restore.md and ha-failover.md run `PGPASSWORD=$DUCKHAVEN_DB_PASSWORD psql`."""
    for node in ("patroni-1", "patroni-2"):
        assert "DUCKHAVEN_DB_PASSWORD" in HA["services"][node]["environment"]
