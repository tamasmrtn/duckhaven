"""The docs follow the page-type templates in docs/developer/writing-docs.md.

A page declares its type in front matter (``type: how-to``). Each type has a
shape a reader can rely on — a how-to always says what you need before you
start and what to do when a step fails — and these tests hold typed pages to
it. Every user page must declare a type; only the home page, the generated CLI
reference and the contributor docs are exempt.

Two more invariants protect page moves: every redirect points from a path that
is gone to a page that exists, and nothing outside ``docs/`` still names a moved
page — the code comments, compose files and README links that ``zensical build``
never sees.
"""

import re
from pathlib import Path

import pytest
import yaml

from api.services.assistant.knowledge import generate

REPO_ROOT = generate._repo_root()
DOCS_DIR = REPO_ROOT / "docs"

DOC_TYPES = frozenset({"tutorial", "how-to", "concept", "reference", "troubleshooting", "overview"})
REQUIRED_H2 = {
    "tutorial": ("Before you begin", "Next steps"),
    "how-to": ("Before you begin", "If it goes wrong", "Related"),
    "concept": ("Related",),
    "reference": ("Related",),
    "troubleshooting": ("Related",),
    "overview": ("In this section",),
}
# A Related block is a short list of where to go next, not a second table of contents.
RELATED_LINKS = (2, 5)
# The interfaces content tabs offer, in the order every page lists them.
TAB_ORDER = ("Web app", "SQL", "dh CLI", "REST API")
# Pages that orient a reader in the whole product: no single feature to scope.
AVAILABILITY_EXEMPT = frozenset(
    {"getting-started/what-is-duckhaven.md", "getting-started/how-duckhaven-works.md"}
)
# Generated in duckhaven-clients from the CLI's command tree; edits are overwritten.
GENERATED = frozenset({"reference/cli.md"})
# Pages outside the templates: the home page is a landing page the theme renders,
# and contributor docs and release notes follow their own conventions.
UNTYPED = frozenset({"index.md"}) | GENERATED
CONTRIBUTOR_DIRS = frozenset({"developer", "release-notes"})

# Where a moved page's old path could still be named, outside the docs tree.
REFERENCE_ROOTS = (
    "api/src",
    "web/src",
    "web/tests",
    "deploy",
    "tests",
    "agent",
    "README.md",
    "Makefile",
    "CLAUDE.md",
)
# The generated index records old paths as aliases on purpose.
REFERENCE_EXEMPT = frozenset({"api/src/api/services/assistant/knowledge/docs_index.yaml"})
SKIP_DIRS = frozenset(
    {"node_modules", "dist", "__pycache__", ".venv", "htmlcov", "test-results", "playwright-report"}
)

_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_FENCE = re.compile(r"^(```|~~~)")
_NOT_PROSE = ("!!!", "???", "|", "- ", "* ", "+ ", "```", "<", ">", "#")
_TAB = re.compile(r'^=== "([^"]+)"')
_LIST_ITEM = re.compile(r"^\s*[-*+] ")


def front_matter(text: str) -> dict:
    match = _FRONT_MATTER.match(text)
    return (yaml.safe_load(match.group(1)) or {}) if match else {}


def _body(text: str) -> str:
    return _FRONT_MATTER.sub("", text, count=1)


def _outside_fences(text: str) -> list[str]:
    lines, fenced = [], False
    for line in text.splitlines():
        if _FENCE.match(line.strip()):
            fenced = not fenced
            continue
        if not fenced:
            lines.append(line)
    return lines


def _sections(lines: list[str]) -> list[tuple[str, str]]:
    """``(heading, body)`` for every H2."""
    sections: list[tuple[str, list[str]]] = []
    for line in lines:
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
    return [(heading, "\n".join(body)) for heading, body in sections]


def _tab_runs(lines: list[str]) -> list[list[str]]:
    """The labels of each set of content tabs, in page order."""
    runs: list[list[str]] = []
    previous_was_tab_body = False
    for line in lines:
        match = _TAB.match(line)
        if match:
            if not previous_was_tab_body:
                runs.append([])
            runs[-1].append(match.group(1))
            previous_was_tab_body = True
        elif line.strip() and not line.startswith((" ", "\t")):
            previous_was_tab_body = False
    return runs


def problems(text: str, path: str = "") -> list[str]:
    """What a typed page gets wrong about its template; empty when it conforms."""
    doc_type = front_matter(text).get("type")
    if doc_type is None:
        return []
    if doc_type not in DOC_TYPES:
        return [f"type {doc_type!r} is not one of {sorted(DOC_TYPES)}"]

    found: list[str] = []
    lines = _outside_fences(_body(text))
    h1s = [i for i, line in enumerate(lines) if line.startswith("# ")]
    if len(h1s) != 1:
        found.append(f"has {len(h1s)} H1 headings; a page has exactly one")
    else:
        lead = next((line.strip() for line in lines[h1s[0] + 1 :] if line.strip()), "")
        if not lead or lead.startswith(_NOT_PROSE):
            found.append(
                "the first block after the H1 must be a prose paragraph"
                " that answers the page's question"
            )
        else:
            summary = generate.summarise(_body(text))
            if summary.endswith("…"):
                found.append(
                    f"the lead sentence is over {generate._SUMMARY_MAX} characters,"
                    " so its summary is cut off"
                )

    sections = _sections(lines)
    headings = {heading.lower() for heading, _ in sections}
    for required in REQUIRED_H2.get(doc_type, ()):
        if required.lower() not in headings:
            article = "an" if doc_type == "overview" else "a"
            found.append(f"{article} {doc_type} needs a '## {required}' section")
    if doc_type == "troubleshooting":
        for heading, body in sections:
            if heading.lower() == "related":
                continue
            for part in ("What it means", "What to do"):
                if part not in body:
                    found.append(f"symptom '{heading}' is missing '{part}'")

    for heading, body in sections:
        if heading.lower() == "related":
            links = sum(1 for line in body.splitlines() if _LIST_ITEM.match(line))
            low, high = RELATED_LINKS
            if not low <= links <= high:
                found.append(f"'## Related' lists {links} links; keep it to {low}–{high}")
        if heading.lower() == "before you begin" and doc_type == "how-to":
            if "**You need" not in body:
                found.append("'## Before you begin' must say what you need, as '**You need:**'")

    if doc_type == "concept" and path not in AVAILABILITY_EXEMPT:
        first_h2 = next((i for i, line in enumerate(lines) if line.startswith("## ")), None)
        before_first_h2 = "\n".join(lines[:first_h2])
        if '!!! info "Availability"' not in before_first_h2:
            found.append("a concept needs an '!!! info \"Availability\"' admonition after its lead")

    if doc_type == "overview" and generate.SECTION_INDEX_START not in text:
        found.append("an overview's page table goes between the section-index markers")

    for run in _tab_runs(lines):
        known = [label for label in run if label in TAB_ORDER]
        if known != sorted(known, key=TAB_ORDER.index):
            found.append(f"content tabs {run} must keep the order {list(TAB_ORDER)}")
    return found


def _pages() -> list[str]:
    # Underscored files and folders (docs/_snippets/) are fragments, not pages.
    paths = (p.relative_to(DOCS_DIR) for p in DOCS_DIR.rglob("*.md"))
    return sorted(str(p) for p in paths if not any(part.startswith("_") for part in p.parts))


def _redirect_maps(root: Path = REPO_ROOT) -> dict[str, str]:
    config = generate.load_config(root / "zensical.toml")
    return config.get("plugins", {}).get("redirects", {}).get("redirect_maps", {})


def _reference_files():
    for root in REFERENCE_ROOTS:
        base = REPO_ROOT / root
        candidates = [base] if base.is_file() else base.rglob("*")
        for path in candidates:
            if not path.is_file() or SKIP_DIRS.intersection(path.parts):
                continue
            rel = str(path.relative_to(REPO_ROOT))
            if rel in REFERENCE_EXEMPT:
                continue
            try:
                yield rel, path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue


# ── The real docs tree ────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", [p for p in _pages() if p not in GENERATED])
def test_typed_pages_follow_their_template(path):
    assert problems((DOCS_DIR / path).read_text(encoding="utf-8"), path) == []


def test_every_user_page_declares_a_type():
    untyped = [
        path
        for path in _pages()
        if path not in UNTYPED
        and path.split("/", 1)[0] not in CONTRIBUTOR_DIRS
        and "type" not in front_matter((DOCS_DIR / path).read_text(encoding="utf-8"))
    ]
    assert untyped == []


def test_every_redirect_leaves_a_removed_page_for_an_existing_one():
    maps = _redirect_maps()
    pages = set(_pages())
    assert [src for src in maps if src in pages] == [], (
        "a redirect source still exists, so it shadows a real page"
    )
    missing = [
        dst
        for dst in maps.values()
        if not dst.startswith("http") and dst.split("#")[0] not in pages
    ]
    assert missing == [], "a redirect points at a page that does not exist"
    assert [dst for dst in maps.values() if dst.split("#")[0] in maps] == [], (
        "redirects must not chain"
    )


def test_nothing_outside_docs_names_a_moved_page():
    needles = {old: (old, old.removesuffix(".md") + "/") for old in _redirect_maps()}
    stale = [
        f"{rel} names {old}"
        for rel, text in _reference_files()
        for old, forms in needles.items()
        if any(form in text for form in forms)
    ]
    assert stale == []


# ── The checker itself ────────────────────────────────────────────────────────

GOOD_HOW_TO = """---
type: how-to
---

# Rotate a token

Rotate a service-account token without downtime by issuing a new one before you revoke the old.

## Before you begin

- **You need:** `service_accounts:manage`.

## If it goes wrong

`401 Unauthorized` means the client still sends the old token.

## Related

- [Service accounts](service-accounts.md)
- [Errors](errors.md)
"""


def test_an_untyped_page_is_not_checked():
    assert problems("No heading, no structure.") == []


def test_a_conforming_how_to_passes():
    assert problems(GOOD_HOW_TO) == []


def test_an_unknown_type_is_named():
    assert "is not one of" in problems(GOOD_HOW_TO.replace("how-to", "guide"))[0]


def test_a_missing_recovery_section_is_flagged():
    page = GOOD_HOW_TO.replace("## If it goes wrong", "## Troubleshooting")
    assert problems(page) == ["a how-to needs a '## If it goes wrong' section"]


def test_a_lead_that_is_not_prose_is_flagged():
    page = GOOD_HOW_TO.replace(
        "Rotate a service-account token", '!!! note "Hi"\n    Rotate a service-account token'
    )
    assert any("first block after the H1" in p for p in problems(page))


def test_a_lead_too_long_to_summarise_is_flagged():
    page = GOOD_HOW_TO.replace("without downtime", "without downtime " + "and keep going " * 15)
    assert any("over 180 characters" in p for p in problems(page))


def test_headings_inside_code_fences_do_not_count():
    page = GOOD_HOW_TO.replace("## Before you begin", "```sh\n# Rotate\n```\n\n## Before you begin")
    assert problems(page) == []


def test_a_troubleshooting_entry_needs_meaning_and_action():
    page = """---
type: troubleshooting
---

# Troubleshoot queries

Find the message you see, then follow what to do.

## Agent not connected

**What it means.** The agent dropped its connection.

## Related

- [Agents](agents.md)
- [Errors](errors.md)
"""
    assert problems(page) == ["symptom 'Agent not connected' is missing 'What to do'"]


def test_redirect_maps_are_read_from_the_plugin_block(tmp_path):
    (tmp_path / "zensical.toml").write_text(
        '[project.plugins.redirects.redirect_maps]\n"old.md" = "new.md"\n',
        encoding="utf-8",
    )
    assert _redirect_maps(tmp_path) == {"old.md": "new.md"}


def test_front_matter_tolerates_its_absence():
    assert front_matter("# Title\n\nText.") == {}
    assert front_matter("---\ntype: concept\n---\n# T\n") == {"type": "concept"}


GOOD_CONCEPT = """---
type: concept
---

# Result cache

The result cache answers a repeated query from an earlier result when nothing it reads has changed.

!!! info "Availability"
    Every deployment.

## How it works

Text.

## Related

- [Query execution](query-execution.md)
- [Configuration](configuration.md)
"""


def test_a_conforming_concept_passes():
    assert problems(GOOD_CONCEPT) == []


def test_a_concept_without_availability_is_flagged():
    page = GOOD_CONCEPT.replace('!!! info "Availability"\n    Every deployment.\n', "")
    assert any("Availability" in p for p in problems(page))


def test_availability_after_the_first_section_does_not_count():
    page = GOOD_CONCEPT.replace('!!! info "Availability"\n    Every deployment.\n', "").replace(
        "Text.", '!!! info "Availability"\n    Every deployment.'
    )
    assert any("Availability" in p for p in problems(page))


def test_an_orientation_page_needs_no_availability():
    page = GOOD_CONCEPT.replace('!!! info "Availability"\n    Every deployment.\n', "")
    assert problems(page, "getting-started/what-is-duckhaven.md") == []


def test_a_page_without_related_is_flagged():
    page = GOOD_CONCEPT.split("## Related")[0]
    assert problems(page) == ["a concept needs a '## Related' section"]


@pytest.mark.parametrize("links", [1, 6])
def test_a_related_list_outside_two_to_five_is_flagged(links):
    items = "".join(f"- [Page {n}](p{n}.md)\n" for n in range(links))
    page = GOOD_CONCEPT.split("## Related")[0] + "## Related\n\n" + items
    assert problems(page) == [f"'## Related' lists {links} links; keep it to 2–5"]


def test_a_how_to_must_say_what_you_need():
    page = GOOD_HOW_TO.replace("- **You need:** `service_accounts:manage`.", "Have a token.")
    assert problems(page) == ["'## Before you begin' must say what you need, as '**You need:**'"]


def test_content_tabs_keep_the_interface_order():
    tabs = '=== "SQL"\n\n    SELECT 1;\n\n=== "Web app"\n\n    Click **Run**.\n\n'
    page = GOOD_CONCEPT.replace("Text.", tabs)
    (problem,) = problems(page)
    assert problem.startswith("content tabs ['SQL', 'Web app'] must keep the order")


def test_tabs_in_the_right_order_pass_and_separate_sets_are_checked_apart():
    tabs = (
        '=== "Web app"\n\n    Click **Run**.\n\n=== "REST API"\n\n    curl.\n\n'
        "Between the sets.\n\n"
        '=== "SQL"\n\n    SELECT 1;\n\n=== "dh CLI"\n\n    dh query.\n'
    )
    assert problems(GOOD_CONCEPT.replace("Text.", tabs)) == []


GOOD_OVERVIEW = """---
type: overview
---

# Querying

Write and run SQL in worksheets, and see what each run did.

**Start here:** [Run queries](run-queries.md)

## In this section

<!-- section-index:start -->
<!-- section-index:end -->
"""


def test_an_overview_needs_no_related_section():
    assert problems(GOOD_OVERVIEW) == []


def test_an_overview_needs_its_page_table():
    page = GOOD_OVERVIEW.replace("## In this section", "## Pages")
    assert problems(page) == ["an overview needs a '## In this section' section"]


def test_an_overview_keeps_the_markers_the_table_is_written_between():
    page = GOOD_OVERVIEW.replace("<!-- section-index:start -->\n", "")
    assert problems(page) == ["an overview's page table goes between the section-index markers"]


# The REST endpoint template in docs/developer/writing-docs.md.
REST_PAGES = ("reference/rest-api.md", "reference/sql-sessions-api.md", "reference/rest-api/")
_ENDPOINT_HEADING = re.compile(r"^#{2,4} `(GET|POST|PUT|PATCH|DELETE) /api[^`]*`")
_ENDPOINT_TABLE = re.compile(r"^\| (Method and path|Endpoint) \|")


def rest_problems(text: str) -> list[str]:
    """What a REST reference page lacks of the endpoint template."""
    found = []
    lines = _outside_fences(text)
    blocks: list[tuple[str, list[str]]] = [("", [])]
    for line in lines:
        if re.match(r"^#{2,4} ", line):
            blocks.append((line, []))
        else:
            blocks[-1][1].append(line)
    for i, (heading, body) in enumerate(blocks):
        if _ENDPOINT_HEADING.match(heading):
            name = heading.lstrip("# ")
            level = len(heading) - len(heading.lstrip("#"))
            # An endpoint's section runs to the next heading at its level or above.
            section = list(body)
            for sub, sub_body in blocks[i + 1 :]:
                if len(sub) - len(sub.lstrip("#")) <= level:
                    break
                section += sub_body
            if not re.search(r"\{#[a-z0-9-]+\}$", heading):
                found.append(f"{name}: pin its anchor with {{#…}}")
            for field in ("**Requires:**", "**Errors:**"):
                if not any(line.startswith(field) for line in section):
                    found.append(f"{name}: needs a {field} line")
        for line in body:
            if _ENDPOINT_TABLE.match(line) and "Requires" not in line:
                if not any(b.startswith("**Requires:**") for b in body):
                    found.append(f"the table under {heading or 'the lead'!r} needs who may call it")
    fences = re.findall(r"^```(\w*)\n(.*?)^```", text, flags=re.MULTILINE | re.DOTALL)
    if not any(
        lang == "bash" and "curl" in code and nxt[0] in ("json", "text")
        for (lang, code), nxt in zip(fences, fences[1:])
    ):
        found.append("show the page's main call as a curl and what it returns")
    return found


@pytest.mark.parametrize("path", [p for p in _pages() if p.startswith(REST_PAGES)])
def test_rest_pages_follow_the_endpoint_template(path):
    assert rest_problems((DOCS_DIR / path).read_text(encoding="utf-8")) == []


GOOD_REST = """# Things

## `POST /api/workspaces/{workspace}/things` {#making-a-thing}

Makes a thing.

**Requires:** `writer` in the workspace.

```bash
curl -s -X POST "$DH/api/workspaces/analytics/things"
```

```json
{"id": "1"}
```

**Errors:** only the general codes.

## Listing

| Method and path | Requires | Does |
|---|---|---|
| `GET /api/things` | Any member | Lists them |
"""


def test_a_conforming_rest_page_passes():
    assert rest_problems(GOOD_REST) == []


def test_an_endpoint_needs_requires_errors_and_a_pinned_anchor():
    page = GOOD_REST.replace(" {#making-a-thing}", "").replace(
        "**Errors:** only the general codes.\n", ""
    )
    assert rest_problems(page) == [
        "`POST /api/workspaces/{workspace}/things`: pin its anchor with {#…}",
        "`POST /api/workspaces/{workspace}/things`: needs a **Errors:** line",
    ]


def test_an_endpoint_table_needs_who_may_call_it():
    page = GOOD_REST.replace("| Method and path | Requires | Does |", "| Method and path | Does |")
    assert rest_problems(page) == ["the table under '## Listing' needs who may call it"]


def test_a_rest_page_needs_a_curl_with_its_response():
    page = GOOD_REST.replace('```json\n{"id": "1"}\n```\n', "")
    assert rest_problems(page) == ["show the page's main call as a curl and what it returns"]
