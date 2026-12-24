"""Reference pages that restate code must agree with it.

A reference table is the one place a reader looks a fact up, so a permission or
tier that exists in the code but not on the page (or the reverse) is worse than
no page. These tests compare each table's first column with the definition it
documents.
"""

import ast
import re

import pytest

from api.openapi import _DERIVED_ERROR_CODES
from api.services.agent_access import AGENT_TIER_ORDER
from api.services.assistant.knowledge import generate
from api.services.audit.registry import render_reference
from api.services.grants import TIER_SCALE
from api.services.permissions import Permission
from api.services.sql_guard import SQLNotAllowed, assert_allowed
from api.services.statement_policy import StatementNotAllowed, assert_statement_allowed
from api.services.workspace import ROLE_ORDER

DOCS_DIR = generate._repo_root() / "docs"
API_SRC = generate._repo_root() / "api" / "src" / "api"

# The two ways a handler names its code: an ``{"error": ...}`` detail, or the
# first argument of the dispatch check's exception.
_RAISED_CODE = re.compile(r'(?:"error": *|AgentNotDispatchable\(\s*)"([a-z]+(?:_[a-z]+)*)"')


def _first_column(page: str, heading: str) -> set[str]:
    """The backticked names in the first column of the table under ``heading``."""
    text = (DOCS_DIR / page).read_text(encoding="utf-8")
    section = text.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| `([^`]+)` \|", section, flags=re.MULTILINE))


def test_every_global_permission_is_documented():
    assert _first_column("reference/permissions.md", "Global permissions") == {
        p.value for p in Permission
    }


def test_every_workspace_role_is_documented():
    assert _first_column("reference/permissions.md", "Workspace roles") == set(ROLE_ORDER)


def test_every_data_grant_tier_is_documented():
    assert _first_column("reference/permissions.md", "Data-grant tiers") == set(TIER_SCALE)


def test_every_agent_tier_is_documented():
    assert _first_column("reference/permissions.md", "Agent tiers") == set(AGENT_TIER_ORDER)


def test_every_audit_action_is_documented():
    """The actions table is the registry's own rendering, so it cannot drift from it."""
    page = (DOCS_DIR / "reference/audit-events.md").read_text(encoding="utf-8")
    assert render_reference() in page.split("## Actions\n", 1)[1]


def _documented_error_codes() -> set[str]:
    """Every code in the first column of the code tables on the errors page."""
    text = (DOCS_DIR / "reference/errors.md").read_text(encoding="utf-8")
    tables = text.split("## General codes\n", 1)[1]
    codes: set[str] = set()
    for cell in re.findall(r"^\| ((?:`[a-z_]+`(?:, )?)+) \|", tables, flags=re.MULTILINE):
        codes |= set(re.findall(r"`([a-z_]+)`", cell))
    return codes


def _api_source() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in API_SRC.rglob("*.py"))


def test_every_error_code_the_api_raises_is_documented():
    raised = set(_RAISED_CODE.findall(_api_source())) | set(_DERIVED_ERROR_CODES.values())
    raised.add("internal_error")

    assert raised - _documented_error_codes() == set()


def test_every_documented_error_code_exists_in_the_api():
    source = _api_source()

    assert {c for c in _documented_error_codes() if f'"{c}"' not in source} == set()


# What a quoted message leaves out: a `⟨placeholder⟩` with any quotes or parentheses
# around it, an elided tail, or a number the API fills in from a setting.
_MESSAGE_GAP = re.compile(r"\s?\(?'?⟨[^⟩]*⟩'?\)?|…|\d+")


def test_every_quoted_error_message_is_in_the_api_source():
    """The Message column quotes what the API sends, so readers can search for it."""
    text = (DOCS_DIR / "reference/errors.md").read_text(encoding="utf-8")
    tables = text.split("## General codes\n", 1)[1]
    # Join implicitly concatenated literals, so a message split across lines matches.
    source = re.sub(r'"\s+f?"', "", _api_source())
    missing = []
    for row in re.findall(r"^\| `[a-z_]+`.*$", tables, flags=re.MULTILINE):
        message = row.split(" | ")[2]
        for quoted in re.findall(r"`([^`]+)`", message):
            for part in _MESSAGE_GAP.split(quoted):
                if len(part.strip()) >= 12 and part not in source:
                    missing.append(part)

    assert missing == []


_STAGING = "s3://bucket/staging/session-1"


def _statement_rows() -> list[tuple[str, bool, bool]]:
    """(example SQL, allowed on queries, allowed in sessions) from the SQL support tables."""
    text = (DOCS_DIR / "reference/sql-support.md").read_text(encoding="utf-8")
    rows = []
    for heading in ("Allowed statements", "Rejected statements"):
        section = text.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
        for sql, queries, sessions in re.findall(
            r"^\|[^|]*\| `([^`]+)` \| (Yes|No) \| (Yes|No) \|$", section, flags=re.MULTILINE
        ):
            sql = sql.replace("⟨staging prefix⟩", _STAGING)
            rows.append((sql, queries == "Yes", sessions == "Yes"))
    return rows


def test_every_statement_row_is_read():
    """A row the parser skips would be a row nothing checks."""
    text = (DOCS_DIR / "reference/sql-support.md").read_text(encoding="utf-8")
    verdict_rows = re.findall(r"\| (?:Yes|No) \| (?:Yes|No) \|$", text, flags=re.MULTILINE)

    assert len(_statement_rows()) == len(verdict_rows)


@pytest.mark.parametrize(("sql", "queries", "sessions"), _statement_rows())
def test_each_documented_statement_meets_both_gates(sql, queries, sessions):
    try:
        assert_allowed(sql)
        allowed_on_queries = True
    except SQLNotAllowed:
        allowed_on_queries = False
    try:
        assert_statement_allowed(sql, staging_prefixes=[_STAGING + "/"], managed_catalogs={"sales"})
        allowed_in_sessions = True
    except StatementNotAllowed:
        allowed_in_sessions = False

    assert (allowed_on_queries, allowed_in_sessions) == (queries, sessions)


def _agent_settings() -> set[str]:
    """The agent's settings, as environment variable names, read without importing it
    (the API's test environment does not install the agent package)."""
    tree = ast.parse((generate._repo_root() / "agent/src/agent/config.py").read_text())
    settings = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Settings")
    return {
        node.target.id.upper()
        for node in settings.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id != "model_config"
    }


def test_every_agent_setting_is_documented():
    text = (DOCS_DIR / "reference/agent-configuration.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"^\| `([A-Z][A-Z0-9_]+)` \|", text, flags=re.MULTILINE))

    assert documented == _agent_settings()


SETTINGS_PAGES = sorted((DOCS_DIR / "reference/configuration").glob("*.md"))
SETTING_HEADER = "| Variable | Default | Allowed values | Description |"
# Set by the image at build time, never by an operator.
IMAGE_SETTINGS = {"APP_VERSION", "STATIC_DIR", "SETUP_TOKEN_PATH"}
# Read by Docker Compose or by Polaris, not by the API's settings.
COMPOSE_SETTINGS = {
    "DUCKHAVEN_IMAGE_TAG",
    "POSTGRES_PASSWORD",
    "POSTGRES_USER",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
    "POLARIS_IMAGE_TAG",
    "OBJECT_STORE_IMAGE",
    "OBJECT_STORE_IMAGE_TAG",
    "OBJECT_STORE_CLI_IMAGE_TAG",
    "OBJECT_STORE_ACCESS_KEY",
    "OBJECT_STORE_SECRET_KEY",
    "OBJECT_STORE_BIND",
    "OBJECT_STORE_CONSOLE",
    "AZURE_TENANT_ID",
    "AZURE_CLIENT_ID",
    "AZURE_CLIENT_SECRET",
    "AWS_ENDPOINT_URL_STS",
}


def _setting_rows() -> list[tuple[str, list[str]]]:
    """(page name, cells) for every row of every settings table."""
    rows = []
    for page in SETTINGS_PAGES:
        in_table = False
        for line in page.read_text(encoding="utf-8").splitlines():
            if line.startswith("| Variable |"):
                assert line == SETTING_HEADER, f"{page.name}: {line}"
                in_table = True
            elif in_table and line.startswith("| `"):
                rows.append((page.name, re.split(r"(?<!\\)\|", line)[1:-1]))
            elif not line.startswith("|"):
                in_table = False
    return rows


def test_every_setting_row_gives_variable_default_allowed_values_and_description():
    rows = _setting_rows()

    assert rows
    assert [
        (page, cells[0])
        for page, cells in rows
        if len(cells) != 4 or not all(c.strip() for c in cells)
    ] == []


def test_each_settings_page_says_where_its_settings_are_read():
    assert [p.name for p in SETTINGS_PAGES if "Compose stack's `.env`" not in p.read_text()] == []


def test_every_api_setting_is_documented():
    from api.config import Settings

    documented = {
        name
        for _, cells in _setting_rows()
        for name in re.findall(r"`([A-Z][A-Z0-9_]+)`", cells[0])
    }
    code = {name.upper() for name in Settings.model_fields} - IMAGE_SETTINGS

    assert code - documented == set()
    assert documented - code == COMPOSE_SETTINGS
