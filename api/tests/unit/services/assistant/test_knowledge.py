"""The documentation index: does it ship, does it match docs/, does it read back.

The index is generated, so the interesting failures are not logic errors but
correspondence ones — a page added to ``docs/`` and never indexed, an indexed path
that no longer resolves, a summary silently clobbered by regeneration. Those are
what these tests are for. The drift hook catches them at commit time; these catch
them for anyone who bypasses it, and they run with no Postgres and no provider.
"""

import shutil

import pytest
import yaml
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from api.config import settings
from api.models.docs import DocsCorpusMeta, DocsPage
from api.services.assistant.knowledge import generate, sync
from api.services.assistant.knowledge.loader import (
    INDEX_PATH,
    DocsIndex,
    DocsUnavailableError,
    Page,
    PageNotIndexed,
    docs_available,
    expand_snippets,
    load_index,
    page_body,
    page_url,
    read_page,
)
from api.services.assistant.persistence import _sources

REPO_ROOT = generate._repo_root()
DOCS_DIR = REPO_ROOT / "docs"


@pytest.fixture(autouse=True)
def _docs_from_the_checkout(monkeypatch):
    """Point the loader at the repo's docs/, which is what the image copies."""
    monkeypatch.setattr(settings, "assistant_docs_dir", DOCS_DIR)
    load_index.cache_clear()
    yield
    load_index.cache_clear()


# ── Integrity: the index and the docs tree agree ──────────────────────────────


def test_the_index_ships_with_the_package():
    """It lives inside api/src, so it travels in the wheel and into the image."""
    assert INDEX_PATH.is_file()
    assert load_index().pages


def test_every_indexed_path_resolves_to_a_real_page():
    missing = [p.path for p in load_index().pages if not (DOCS_DIR / p.path).is_file()]

    assert missing == []


def test_every_page_in_the_docs_tree_is_indexed():
    """The other direction, and it must read ``docs/`` rather than the nav.

    The index is derived from ``zensical.toml``'s nav, so comparing it against
    another nav walk compares the generator with itself and passes no matter what
    is on disk. A page written but never added to nav is the drift this whole
    feature exists to prevent, and the site build will not catch it either:
    Zensical builds a page missing from the nav without a warning, even with
    ``--strict``.
    """
    on_disk = {
        str(p.relative_to(DOCS_DIR))
        for p in DOCS_DIR.rglob("*.md")
        if generate._is_indexed(str(p.relative_to(DOCS_DIR)))
    }

    assert on_disk == set(load_index().paths)


def test_contributor_docs_are_left_out():
    """They answer questions about working on DuckHaven, not about using it."""
    paths = load_index().paths

    assert not [p for p in paths if p.startswith(("developer/", "release-notes/"))]
    assert "reference/sql-support.md" in paths


# Pages `read_doc_page` will truncate. Reference tables whose length is the
# surface they document: cutting them means deleting documentation of real
# settings or endpoints, so they are recorded rather than fixed. A *new* entry
# here is the thing to argue about — see the truncation marker in loader.py for
# what the assistant is told when it opens one. None does: the configuration and
# REST API references, the last two, were split into pages that each fit.
TRUNCATES: set[str] = set()


def test_no_new_page_grows_past_what_the_reader_can_return():
    """A page over the cap comes back cut off, and the assistant can only tell
    the user it continues elsewhere. Silent growth past it is the failure mode:
    nothing else in the repo would notice, and the page that goes over is
    usually the long one somebody most needs read in full."""
    cap = settings.assistant_docs_max_page_chars
    over = {
        p.path
        for p in load_index().pages
        if len((DOCS_DIR / p.path).read_text(encoding="utf-8")) > cap
    }

    assert over == TRUNCATES


def test_every_page_has_a_title_and_a_summary():
    thin = [p.path for p in load_index().pages if not p.title or len(p.summary) < 20]

    assert thin == []


def test_the_committed_index_matches_what_the_generator_produces():
    """The drift gate, as a test — the hook is bypassable, this is not."""
    committed = yaml.safe_load(INDEX_PATH.read_text())
    pages, aliases = generate.build(DOCS_DIR, REPO_ROOT / "zensical.toml")
    regenerated = generate.render_index(pages, committed.get("intro", ""), aliases)

    assert regenerated == INDEX_PATH.read_text()


# ── The generator ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("# T\n\nA plain lead sentence. And a second one.", "A plain lead sentence."),
        ("# T\n\nSee [the guide](x.md) for more.", "See the guide for more."),
        ("# T\n\nUse `DESCRIBE` instead.", "Use DESCRIBE instead."),
        ("# T\n\n!!! note\n    Skipped.\n\nThe real lead.", "The real lead."),
        ("# T\n\n## Straight to a heading", ""),
        # A bold or italic lead is prose, not a list item.
        ("# T\n\n**DuckHaven** is a platform. More.", "DuckHaven is a platform."),
        ("# T\n\n*Note* this describes storage.", "Note this describes storage."),
        ("# T\n\n- a list item\n\nThe real lead.", "The real lead."),
        # snake_case is an identifier, not emphasis — this docs set is full of them.
        ("# T\n\nSet `assistant_docs_dir` first.", "Set assistant_docs_dir first."),
        ("# T\n\nThe ASSISTANT_DOCS_ENABLED flag. Next.", "The ASSISTANT_DOCS_ENABLED flag."),
        # An abbreviation is not the end of a sentence.
        ("# T\n\nSee e.g. the guide. Next.", "See e.g. the guide."),
        (
            "# T\n\nSnapshots, tables, etc. are covered. Next.",
            "Snapshots, tables, etc. are covered.",
        ),
    ],
)
def test_summaries_are_reduced_to_one_plain_line(body, expected):
    assert generate.summarise(body) == expected


def test_llms_txt_matches_what_the_generator_produces():
    """The published index for other people's models. It has no unit of its own
    otherwise, and the pre-commit hook that regenerates it does not run in CI."""
    committed = yaml.safe_load(INDEX_PATH.read_text())
    pages, _ = generate.build(DOCS_DIR, REPO_ROOT / "zensical.toml")
    site_url = generate.load_config(REPO_ROOT / "zensical.toml")["site_url"]

    rendered = generate.render_llms_txt(pages, committed.get("intro", ""), site_url)

    assert rendered == (DOCS_DIR / "llms.txt").read_text()


def test_llms_txt_links_each_pages_markdown_after_its_notes():
    """A model reading llms.txt fetches the Markdown copy the build writes at
    <page>/index.md, and reads the notes before the first section."""
    pages = [generate.Page("data/catalogs.md", "Catalogs", "Data", "A catalog holds tables.")]

    text = generate.render_llms_txt(pages, "DuckHaven.", "https://example.org/docs/")

    assert (
        "- [Catalogs](https://example.org/docs/data/catalogs/index.md): A catalog holds tables."
        in text
    )
    assert text.index("Notes for language models") < text.index("## Data")


def test_section_front_pages_list_their_pages_as_the_generator_writes_them():
    """The table on each section's front page comes from the pages' leads. The
    pre-commit hook regenerates it, but does not run in CI; this does."""
    pages, _ = generate.build(DOCS_DIR, REPO_ROOT / "zensical.toml")

    filled = generate.fill_section_indexes(DOCS_DIR, pages)

    assert filled, "no section front page carries the section-index markers"
    for hub, text in filled.items():
        assert text == hub.read_text(encoding="utf-8"), f"{hub} is stale; run make docs-index"


def test_a_section_table_lists_that_sections_pages_in_order(tmp_path):
    pages = [
        generate.Page("data/catalogs.md", "Catalogs", "Data", "A catalog | holds tables."),
        generate.Page("compute/agents.md", "Agents", "Compute", "An agent runs DuckDB."),
        generate.Page("data/tables.md", "Tables", "Data", "Write <name>.yml & go."),
    ]
    hub = tmp_path / "data" / "index.md"
    hub.parent.mkdir()
    hub.write_text(
        "# Data\n\n<!-- section-index:start -->\nold\n<!-- section-index:end -->\n\nAfter.\n"
    )

    (text,) = generate.fill_section_indexes(tmp_path, pages).values()

    assert text == (
        "# Data\n\n<!-- section-index:start -->\n<!-- vale off -->\n"
        "| Page | What it covers |\n|---|---|\n"
        "| [Catalogs](catalogs.md) | A catalog \\| holds tables. |\n"
        "| [Tables](tables.md) | Write &lt;name&gt;.yml &amp; go. |\n"
        "<!-- vale on -->\n<!-- section-index:end -->\n\nAfter.\n"
    )


def test_section_front_pages_are_not_indexed_for_the_assistant():
    """They only repeat the summaries the index already carries."""
    assert not generate._is_indexed("querying/index.md")
    assert not generate._is_indexed("index.md")
    assert generate._is_indexed("querying/run-queries.md")


def test_a_nav_entry_with_no_title_takes_the_pages_h1(tmp_path):
    """The nav accepts a bare `"guides/foo.md"`; this used to raise AttributeError
    from the middle of `make docs-index`."""
    docs = tmp_path / "docs"
    (docs / "guides").mkdir(parents=True)
    (docs / "guides" / "foo.md").write_text("# Foo the page\n\nA lead sentence.\n")
    config = tmp_path / "zensical.toml"
    config.write_text('[project]\nnav = [{ "Guides" = ["guides/foo.md"] }]\n')

    (page,) = generate.discover(docs, config)

    assert (page.title, page.section) == ("Foo the page", "Guides")


def test_a_third_nav_level_is_not_dropped(tmp_path):
    """A nested subtree used to be skipped whole, silently taking its pages out."""
    docs = tmp_path / "docs"
    (docs / "guides").mkdir(parents=True)
    (docs / "guides" / "deep.md").write_text("# Deep\n\nA lead sentence.\n")
    config = tmp_path / "zensical.toml"
    config.write_text(
        '[project]\nnav = [{ "Guides" = [{ "Sub" = [{ "Deep" = "guides/deep.md" }] }] }]\n'
    )

    assert [p.path for p in generate.discover(docs, config)] == ["guides/deep.md"]


# ── Reading a page ────────────────────────────────────────────────────────────


def test_reading_a_page_returns_its_markdown_and_the_running_version():
    result = read_page("reference/sql-support.md")

    assert result["title"] == "SQL support"
    assert "AT (VERSION =>" in result["text"]
    assert result["version"] == settings.app_version
    assert result["truncated"] is False


def test_an_oversized_page_is_truncated_with_a_pointer(monkeypatch):
    monkeypatch.setattr(settings, "assistant_docs_max_page_chars", 500)

    result = read_page("getting-started/how-duckhaven-works.md")

    assert result["truncated"] is True
    assert "characters are not shown" in result["text"]
    assert page_url("getting-started/how-duckhaven-works.md") in result["text"]


def test_an_unindexed_path_is_refused():
    """The index is the allowlist, which is what makes traversal unreachable."""
    for path in ("developer/testing.md", "../../etc/passwd", "/etc/passwd", "nope.md"):
        with pytest.raises(PageNotIndexed):
            read_page(path)


def test_a_near_miss_suggests_real_paths():
    nearest = load_index().nearest("reference/sql-supported.md")

    assert "reference/sql-support.md" in nearest


def test_a_missing_docs_tree_is_reported_not_crashed(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "assistant_docs_dir", tmp_path / "absent")

    with pytest.raises(DocsUnavailableError):
        read_page("reference/sql-support.md")


def test_a_page_indexed_but_absent_from_the_build_is_reported(monkeypatch, tmp_path):
    """A half-copied image should say so rather than raise a bare FileNotFound."""
    partial = tmp_path / "docs"
    (partial / "reference").mkdir(parents=True)
    shutil.copy(DOCS_DIR / "reference" / "cli.md", partial / "reference" / "cli.md")
    monkeypatch.setattr(settings, "assistant_docs_dir", partial)

    with pytest.raises(DocsUnavailableError):
        read_page("reference/sql-support.md")


def test_pages_are_cited_at_the_published_url():
    assert page_url("reference/sql-support.md") == (
        "https://tamasmrtn.github.io/duckhaven/reference/sql-support/"
    )


def test_an_index_that_parses_but_lists_nothing_is_an_error(monkeypatch, tmp_path):
    """A truncated write or a bad merge parses fine and yields zero pages. Read
    as success it produces an instructions block telling the model to call
    read_doc_page "with one of these exact paths:" and then listing none."""
    empty = tmp_path / "docs_index.yaml"
    empty.write_text("intro: hello\npages: []\n")
    monkeypatch.setattr("api.services.assistant.knowledge.loader.INDEX_PATH", empty)
    load_index.cache_clear()

    with pytest.raises(DocsUnavailableError):
        load_index()


def test_an_empty_index_takes_the_docs_feature_out_rather_than_half_on(monkeypatch, tmp_path):
    empty = tmp_path / "docs_index.yaml"
    empty.write_text("pages: []\n")
    monkeypatch.setattr("api.services.assistant.knowledge.loader.INDEX_PATH", empty)
    load_index.cache_clear()

    assert docs_available() is False


# ── Loading the corpus into the search tables ─────────────────────────────────
#
# Ranking needs Postgres and is scored in api/tests/integration/. What is
# checked here is the loading contract, which is dialect-independent: load once,
# skip when unchanged, and replace wholesale so a deleted page really goes.


def _fake_corpus(pages, monkeypatch, hash_="h1"):
    monkeypatch.setattr(sync, "_corpus", lambda: (hash_, pages))


def _page(path, body="body text"):
    return {"path": path, "title": path, "section": "Concepts", "summary": "s", "body": body}


async def test_the_corpus_loads_once_and_then_skips(db_session, monkeypatch):
    _fake_corpus([_page("a.md"), _page("b.md")], monkeypatch)

    assert await sync.sync_corpus(db_session) is True
    assert await sync.sync_corpus(db_session) is False

    rows = (await db_session.execute(select(DocsPage))).scalars().all()
    assert {r.path for r in rows} == {"a.md", "b.md"}
    meta = (await db_session.execute(select(DocsCorpusMeta))).scalar_one()
    assert meta.page_count == 2
    assert meta.app_version == settings.app_version


async def test_a_new_release_replaces_the_corpus_wholesale(db_session, monkeypatch):
    """A page removed from docs/ must leave search too. Diffing would leave the
    assistant citing a page its own build no longer ships."""
    _fake_corpus([_page("a.md"), _page("gone.md")], monkeypatch, hash_="old")
    await sync.sync_corpus(db_session)

    _fake_corpus([_page("a.md"), _page("new.md")], monkeypatch, hash_="new")
    assert await sync.sync_corpus(db_session) is True

    rows = (await db_session.execute(select(DocsPage))).scalars().all()
    assert {r.path for r in rows} == {"a.md", "new.md"}


async def test_a_deployment_without_docs_starts_anyway(db_session, monkeypatch):
    """A missing corpus must never stop a replica booting."""

    def absent():
        raise DocsUnavailableError("no docs here")

    monkeypatch.setattr(sync, "_corpus", absent)

    assert await sync.sync_corpus(db_session) is False
    assert (await db_session.execute(select(DocsPage))).scalars().all() == []


async def test_a_database_that_refuses_the_write_still_lets_the_replica_boot(
    db_session, monkeypatch
):
    """The other half of best-effort, and the half that takes the API down with
    it: this runs inside the lifespan, so an unapplied migration here means the
    replica does not start at all rather than starting without search."""
    _fake_corpus([_page("a.md")], monkeypatch)

    async def refuse(*args, **kwargs):
        raise OperationalError("no such table: docs_corpus_meta", None, Exception())

    monkeypatch.setattr(type(db_session), "execute", refuse)

    assert await sync.sync_corpus(db_session) is False


# ── Moved pages, front matter and snippets ────────────────────────────────────


def _config(redirect_maps: dict) -> dict:
    return {"plugins": {"redirects": {"redirect_maps": redirect_maps}}}


def test_a_redirect_to_an_indexed_page_becomes_an_alias():
    aliases = generate.aliases_from(
        _config({"guides/old.md": "querying/new.md#section"}), {"querying/new.md"}
    )

    assert aliases == {"guides/old.md": "querying/new.md"}


def test_redirects_are_read_from_the_zensical_toml_plugin_table(tmp_path):
    """The map is a TOML table under ``[project.plugins.redirects]``; an anchor in
    the target still lands the alias on the page."""
    docs = tmp_path / "docs"
    (docs / "querying").mkdir(parents=True)
    (docs / "querying" / "new.md").write_text("# New\n\nA lead sentence.\n")
    config = tmp_path / "zensical.toml"
    config.write_text(
        '[project]\nnav = [{ "Querying" = [{ "New" = "querying/new.md" }] }]\n\n'
        "[project.plugins.redirects.redirect_maps]\n"
        '"guides/old.md" = "querying/new.md#section"\n'
    )

    _, aliases = generate.build(docs, config)

    assert aliases == {"guides/old.md": "querying/new.md"}


def test_a_config_without_redirects_has_no_aliases():
    assert generate.aliases_from({}, {"querying/new.md"}) == {}


def test_a_redirect_into_excluded_docs_is_not_an_alias():
    """The site follows it; the assistant has no page to send anyone to."""
    assert generate.aliases_from(_config({"guides/old.md": "developer/new.md"}), set()) == {}


@pytest.mark.parametrize(
    ("maps", "indexed", "message"),
    [
        ({"a.md": "b.md"}, {"a.md", "b.md"}, "still a page"),
        ({"a.md": "b.md", "b.md": "c.md"}, {"c.md"}, "chains"),
        ({"a.md": "missing.md"}, {"b.md"}, "points at no page"),
    ],
)
def test_a_bad_redirect_map_fails_generation(maps, indexed, message):
    with pytest.raises(ValueError, match=message):
        generate.aliases_from(_config(maps), indexed)


def test_the_summary_ignores_front_matter():
    body = "---\ntype: how-to\n---\n\n# Rotate a token\n\nIssue a new token, then revoke the old.\n"

    assert generate.summarise(body) == "Issue a new token, then revoke the old."


def test_a_third_nav_level_is_labelled_with_its_nearest_section(tmp_path):
    docs = tmp_path / "docs"
    (docs / "querying").mkdir(parents=True)
    (docs / "querying" / "run.md").write_text("# Run\n\nA lead sentence.\n")
    config = tmp_path / "zensical.toml"
    config.write_text(
        '[project]\nnav = [{ "Use" = [{ "Querying" = [{ "Run" = "querying/run.md" }] }] }]\n'
    )

    (page,) = generate.discover(docs, config)

    assert page.section == "Querying"


def test_aliases_are_written_only_when_there_are_some():
    page = Page("a.md", "A", "S", "Summary.")

    assert "aliases" not in generate.render_index([page], "intro")
    assert "old.md: a.md" in generate.render_index([page], "intro", {"old.md": "a.md"})


def test_front_matter_is_stripped_and_snippets_are_expanded(tmp_path):
    (tmp_path / "_snippets").mkdir()
    (tmp_path / "_snippets" / "allowed.md").write_text("- `SELECT`\n- `INSERT`\n")
    text = (
        "---\ntype: reference\n---\n# SQL\n\n"
        '--8<-- "allowed.md"\n\n!!! note\n    --8<-- "allowed.md"\n'
    )

    body = page_body(text, tmp_path)

    assert body.startswith("# SQL")
    assert "- `SELECT`\n- `INSERT`" in body
    assert "    - `SELECT`\n    - `INSERT`" in body


@pytest.mark.parametrize("name", ["missing.md", "../outside.md"])
def test_a_snippet_that_does_not_resolve_inside_the_snippets_dir_is_left_alone(tmp_path, name):
    (tmp_path / "_snippets").mkdir()
    (tmp_path / "outside.md").write_text("secret\n")
    line = f'--8<-- "{name}"'

    assert expand_snippets(f"# T\n\n{line}\n", tmp_path) == f"# T\n\n{line}\n"


def test_an_old_path_reads_the_page_it_moved_to(monkeypatch):
    index = load_index()
    moved = DocsIndex(pages=index.pages, aliases={"guides/sql.md": "reference/sql-support.md"})
    monkeypatch.setattr("api.services.assistant.knowledge.loader.load_index", lambda: moved)

    result = read_page("guides/sql.md")

    assert (result["path"], result["title"]) == ("reference/sql-support.md", "SQL support")


def test_a_read_page_is_returned_as_rendered(monkeypatch, tmp_path):
    docs = tmp_path / "docs"
    (docs / "_snippets").mkdir(parents=True)
    (docs / "_snippets" / "fact.md").write_text("The shared fact.\n")
    (docs / "reference").mkdir()
    (docs / "reference" / "sql-support.md").write_text(
        '---\ntype: reference\n---\n# SQL support\n\n--8<-- "fact.md"\n'
    )
    monkeypatch.setattr(settings, "assistant_docs_dir", docs)

    text = read_page("reference/sql-support.md")["text"]

    assert text == "# SQL support\n\nThe shared fact.\n"


def test_a_citation_recorded_before_a_move_points_at_the_new_page(monkeypatch):
    index = load_index()
    moved = DocsIndex(pages=index.pages, aliases={"guides/sql.md": "reference/sql-support.md"})
    monkeypatch.setattr("api.services.assistant.knowledge.loader.load_index", lambda: moved)

    (source,) = _sources(["guides/sql.md"])

    assert source == {
        "path": "reference/sql-support.md",
        "title": "SQL support",
        "url": page_url("reference/sql-support.md"),
    }


def test_a_guess_in_the_old_layout_is_pointed_at_the_moved_page():
    index = DocsIndex(
        pages=(
            Page("ai/mcp-server.md", "MCP server", "AI", "s"),
            Page("reference/cli.md", "CLI", "R", "s"),
        ),
        aliases={"concepts/mcp-server.md": "ai/mcp-server.md"},
    )

    assert index.nearest("concepts/mcp.md")[0] == "ai/mcp-server.md"
