"""The Polaris bootstrap one-shot, in both compose files and the Terraform job.

Two properties, both from issue #596:

- The admin tool's exit code reaches the container. Since Polaris 1.7.0 an
  already-bootstrapped realm exits 0, so exit 3 means only a real failure, and
  `polaris` must not start on top of one. A wrapper that maps 3 to success hid
  a wrong database password, and the missing schema on 1.8.0.
- The bootstrap step creates `polaris_schema`. Polaris 1.8.0 stopped creating
  it and expects it to exist.

This asserts the manifests; test_polaris_bootstrap_live.py runs the admin tool
against a real Postgres.
"""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
TF_MODULE = DEPLOY / "terraform" / "modules" / "duckhaven-azure"

with (DEPLOY / "docker-compose.yml").open() as f:
    DEV = yaml.safe_load(f)
with (DEPLOY / "docker-compose.ha.yml").open() as f:
    HA = yaml.safe_load(f)

POLARIS_TF = (TF_MODULE / "polaris.tf").read_text()
VARIABLES_TF = (TF_MODULE / "variables.tf").read_text()

SCHEMA_SQL = "CREATE SCHEMA IF NOT EXISTS polaris_schema"
STACKS = pytest.mark.parametrize("stack", [DEV, HA], ids=["single-node", "ha"])


def _version(tag: str) -> tuple[int, ...]:
    return tuple(int(part) for part in tag.split("."))


def _default_tag(image: str) -> str:
    """`apache/x:${POLARIS_IMAGE_TAG:-1.7.0}` -> `1.7.0`."""
    match = re.search(r"\$\{POLARIS_IMAGE_TAG:-([^}]+)\}", image)
    assert match, image
    return match.group(1)


@STACKS
def test_bootstrap_runs_the_image_entrypoint(stack):
    """No wrapper between the admin tool and the container's exit code."""
    service = stack["services"]["polaris-bootstrap"]
    assert "entrypoint" not in service
    assert "volumes" not in service
    assert service["command"][0] == "bootstrap"


@STACKS
def test_bootstrap_creates_the_schema(stack):
    env = stack["services"]["polaris-bootstrap"]["environment"]
    assert env["QUARKUS_DATASOURCE_JDBC_NEW_CONNECTION_SQL"] == SCHEMA_SQL


@STACKS
def test_only_the_bootstrap_creates_the_schema(stack):
    """The server only reads the schema; DDL stays with the privileged one-shot."""
    env = stack["services"]["polaris"]["environment"]
    assert "QUARKUS_DATASOURCE_JDBC_NEW_CONNECTION_SQL" not in env


@STACKS
def test_polaris_waits_for_a_successful_bootstrap(stack):
    depends = stack["services"]["polaris"]["depends_on"]["polaris-bootstrap"]
    assert depends["condition"] == "service_completed_successfully"


@STACKS
def test_default_polaris_is_idempotent_on_rerun(stack):
    """Before 1.7.0 a re-run exits 3, which would now fail every `compose up`."""
    for name in ("polaris-bootstrap", "polaris"):
        tag = _default_tag(stack["services"][name]["image"])
        assert _version(tag) >= (1, 7, 0), f"{name} defaults to {tag}"


def test_terraform_job_passes_the_exit_code_through():
    assert "exec /opt/jboss/container/java/run/run-java.sh bootstrap" in POLARIS_TF
    assert "-eq 3" not in POLARIS_TF


def test_terraform_job_creates_the_schema():
    assert re.search(
        r'name\s*=\s*"QUARKUS_DATASOURCE_JDBC_NEW_CONNECTION_SQL"\s*\n'
        rf'\s*value\s*=\s*"{SCHEMA_SQL}"',
        POLARIS_TF,
    )


def test_terraform_default_polaris_is_idempotent_on_rerun():
    block = VARIABLES_TF[VARIABLES_TF.index('variable "polaris_image_tag"') :]
    tag = re.search(r'default\s*=\s*"([^"]+)"', block).group(1)
    assert _version(tag) >= (1, 7, 0)
