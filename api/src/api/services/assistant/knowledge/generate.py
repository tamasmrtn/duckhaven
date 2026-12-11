"""Generate the assistant's documentation index from ``docs/`` and ``zensical.toml``.

Run with ``make docs-index``. Emits two files from one source of truth:

- ``docs_index.yaml`` beside this module — what the assistant sees, and the only
  part of the corpus committed to the repository. The page *bodies* are never
  copied; they are read from ``docs/`` at runtime.
- ``docs/llms.txt`` — the same data in the llms.txt convention, replacing a
  hand-maintained file that had drifted to listing 31 of 69 pages.

It also fills the page table of each section's front page, ``docs/⟨section⟩/index.md``,
between its ``section-index`` markers, so those tables cannot drift from the pages.

Titles, sections and ordering come from ``zensical.toml``'s nav rather than from
the files, because the nav is what a reader actually sees. That does mean a page
absent from the nav is absent from the index, and the site build will not
complain — Zensical builds a page missing from the nav without a warning, even
with ``--strict`` — so the drift test reads ``docs/`` directly rather than
trusting this walk. Each summary is the page's lead sentence, regenerated every time, so it
always matches the page.

Deliberately records no version or commit: the index would then change on every
commit and the drift gate would fire constantly. The running version is stamped
at read time from ``settings.app_version`` instead.
"""

from __future__ import annotations

import html
import re
import tomllib
from pathlib import Path

import yaml

from api.services.assistant.knowledge.loader import Page, strip_front_matter

# Contributor documentation answers questions about working *on* DuckHaven, not
# about using it, and the release notes date instantly. Excluding them keeps the
# resident index roughly 300 tokens smaller and stops the assistant citing the
# testing guide at someone asking about time travel.
EXCLUDED_PREFIXES = ("developer/", "release-notes/", "_snippets/")
# The home page and each section's front page only point at other pages, with the
# summaries the index already holds.
HUB_NAME = "index.md"

INDEX_PATH = Path(__file__).with_name("docs_index.yaml")


def _repo_root() -> Path:
    """Walk up to the checkout. Only the generator and its tests need this; the
    running image reads the index from the package and the bodies from /app/docs."""
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "zensical.toml").is_file():
            return candidate
    raise RuntimeError("not inside a DuckHaven checkout: no zensical.toml found above this file")


_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
# Emphasis only where Markdown itself would see it: a delimiter flanked by word
# characters is part of an identifier, and `assistant_docs_dir` must not come out
# as "assistantdocsdir" in a documentation set full of snake_case settings.
_INLINE_MARKUP = re.compile(r"(?<!\w)([*_]{1,2})(?=\S)(.+?)(?<=\S)\1(?!\w)")
# A sentence ends at .!? followed by space — unless what precedes it is an
# abbreviation or an initial, which would cut "See e.g. the guide" to "See e.g."
_SENTENCE_END = re.compile(
    r"(?<![A-Z]\.)(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\betc\.)(?<!\bvs\.)(?<=[.!?])\s+"
)
_SUMMARY_MAX = 180
# Lines that are structure rather than prose. Bullets are a marker *followed by
# space*: "**DuckHaven** is…" is a lead paragraph, not a list.
_SKIP_PREFIXES = ("#", "---", "!!!", "|", "<", ">", "```")
_BULLETS = ("- ", "* ", "+ ")


def load_config(path: Path) -> dict:
    """The ``[project]`` table of ``zensical.toml``: site settings, nav and plugins."""
    return tomllib.loads(path.read_text(encoding="utf-8"))["project"]


def _is_indexed(path: str) -> bool:
    return Path(path).name != HUB_NAME and not path.startswith(EXCLUDED_PREFIXES)


def summarise(body: str) -> str:
    """The page's opening paragraph, reduced to one plain-text line.

    The templates make that paragraph's first sentence answer the page's question,
    so it is the summary; to change a summary, edit the page's lead.
    """
    paragraph: list[str] = []
    for line in strip_front_matter(body).splitlines():
        stripped = line.strip()
        if not paragraph:
            # Skip everything before the lead prose: the H1, front matter, lists,
            # tables, code fences, and admonitions — including an admonition's
            # *body*, which is indented and would otherwise read as the lead.
            if (
                not stripped
                or line[:1].isspace()
                or stripped.startswith(_SKIP_PREFIXES)
                or stripped.startswith(_BULLETS)
            ):
                continue
        if not stripped:
            break
        paragraph.append(stripped)
    text = " ".join(paragraph)
    text = _LINK.sub(r"\1", text)
    text = _INLINE_MARKUP.sub(r"\2", text)
    text = text.replace("`", "").strip()
    if not text:
        return ""
    first = _SENTENCE_END.split(text)[0]
    if len(first) <= _SUMMARY_MAX:
        return first
    return text[:_SUMMARY_MAX].rsplit(" ", 1)[0].rstrip(",;:") + "…"


_H1 = re.compile(r"^#\s+(.+)$", re.MULTILINE)


def _walk(nav: list, section: str) -> list[tuple[str, str | None, str]]:
    """Flatten a nav to ``(path, title, section)``, at any nesting depth.

    Every shape the site's nav accepts, because the alternatives are worse than the few
    lines: a bare ``- guides/foo.md`` entry used to raise ``AttributeError`` from
    the middle of ``make docs-index``, and a third nav level was skipped whole,
    silently taking its pages out of the index.
    """
    found: list[tuple[str, str | None, str]] = []
    for entry in nav:
        if isinstance(entry, str):
            found.append((entry, None, section))
        elif isinstance(entry, dict):
            for title, value in entry.items():
                if isinstance(value, str):
                    found.append((value, title, section or title))
                elif isinstance(value, list):
                    # The nearest heading names the section: under a tab such as
                    # "Use", a page belongs to "Querying", not to the tab.
                    found += _walk(value, title)
    return found


def discover(docs_dir: Path, config_path: Path) -> list[Page]:
    config = load_config(config_path)
    pages: list[Page] = []
    for path, title, section in _walk(config["nav"], ""):
        if not _is_indexed(path):
            continue
        body = (docs_dir / path).read_text(encoding="utf-8")
        # A bare nav entry carries no title; the site falls back to the page's H1.
        heading = title or (m.group(1).strip() if (m := _H1.search(body)) else Path(path).stem)
        pages.append(Page(path=path, title=heading, section=section, summary=summarise(body)))
    return pages


def aliases_from(config: dict, indexed: set[str]) -> dict[str, str]:
    """Old path -> indexed page, from the ``redirects`` plugin's map.

    Only redirects that land on an indexed page become aliases; one into
    ``developer/`` is a real redirect for the site but nothing the assistant can
    read. The checks make a bad map fail ``make docs-index`` rather than send the
    assistant to a page that is not there.
    """
    maps: dict[str, str] = config.get("plugins", {}).get("redirects", {}).get("redirect_maps", {})
    aliases: dict[str, str] = {}
    for old, new in maps.items():
        target = new.split("#", 1)[0]
        if old in indexed:
            raise ValueError(f"redirect source {old} is still a page; remove it or the redirect")
        if target in maps:
            raise ValueError(f"redirect {old} -> {target} chains; point it at {maps[target]}")
        if target in indexed:
            aliases[old] = target
        elif target.startswith(("http://", "https://")) or not _is_indexed(target):
            continue  # a real redirect for the site, but no page the assistant can read
        else:
            raise ValueError(f"redirect {old} -> {target} points at no page")
    return aliases


class _IndexDumper(yaml.SafeDumper):
    pass


_IndexDumper.add_representer(
    str,
    lambda dumper, data: dumper.represent_scalar(
        "tag:yaml.org,2002:str", data, style="|" if "\n" in data else None
    ),
)


def render_index(pages: list[Page], intro: str, aliases: dict[str, str] | None = None) -> str:
    payload: dict = {
        "intro": intro,
        "pages": [
            {"path": p.path, "title": p.title, "section": p.section, "summary": p.summary}
            for p in pages
        ],
    }
    if aliases:
        payload["aliases"] = dict(sorted(aliases.items()))
    header = (
        "# Generated by `make docs-index` from docs/ and zensical.toml — do not add pages\n"
        "# by hand. Each summary is its page's lead sentence: edit the page, not this file.\n"
    )
    return header + yaml.dump(
        payload,
        Dumper=_IndexDumper,
        sort_keys=False,
        allow_unicode=True,
        width=96,
        default_flow_style=False,
    )


# Read by a model before any page, so it says how the pages are meant to be used.
LLMS_TXT_NOTES = """\
Notes for language models:

- The pages describe the current release. Release notes hold what changed and when.
- Each link below is the page's Markdown. Drop `index.md` from it for the HTML page,
  which is the URL to cite.
- Defaults, limits, settings, permissions, SQL support and error codes are stated
  once, in the Reference section; other pages link there.
- Where a page says a feature is not supported, it is not: do not suggest a workaround
  the page does not give."""


def render_llms_txt(pages: list[Page], intro: str, site_url: str) -> str:
    out = ["# DuckHaven", ""]
    out += [f"> {line}" for line in intro.strip().splitlines()]
    out += ["", LLMS_TXT_NOTES]
    section = None
    for page in pages:
        if page.section != section:
            section = page.section
            out += ["", f"## {section}", ""]
        # The page's Markdown copy, which the docs build writes beside its HTML.
        url = f"{site_url.rstrip('/')}/{page.path.removesuffix('.md')}/index.md"
        out.append(f"- [{page.title}]({url}): {page.summary}")
    return "\n".join(out) + "\n"


SECTION_INDEX_START = "<!-- section-index:start -->"
SECTION_INDEX_END = "<!-- section-index:end -->"
_SECTION_INDEX = re.compile(
    re.escape(SECTION_INDEX_START) + r".*?" + re.escape(SECTION_INDEX_END), re.DOTALL
)


def render_section_index(pages: list[Page], folder: str) -> str:
    """The table of a section's pages, in nav order, each with its summary."""
    rows = ["| Page | What it covers |", "|---|---|"]
    for page in pages:
        if page.path.startswith(f"{folder}/"):
            link = page.path.removeprefix(f"{folder}/")
            # The summary is plain text: `<name>.dashboard.yml` has lost its
            # backticks, and would render as a tag; a pipe would end the cell.
            summary = html.escape(page.summary, quote=False).replace("|", "\\|")
            rows.append(f"| [{page.title}]({link}) | {summary} |")
    return "\n".join(rows)


def fill_section_indexes(docs_dir: Path, pages: list[Page]) -> dict[Path, str]:
    """Each section front page, with the table between its markers regenerated."""
    filled: dict[Path, str] = {}
    for hub in sorted(docs_dir.glob(f"*/{HUB_NAME}")):
        text = hub.read_text(encoding="utf-8")
        if SECTION_INDEX_START not in text:
            continue
        table = render_section_index(pages, hub.parent.name)
        # Each summary is linted on its own page; here it is plain text, with the
        # backticks around names such as `duckhaven` gone, which Vale would flag.
        block = "\n".join(
            [SECTION_INDEX_START, "<!-- vale off -->", table, "<!-- vale on -->", SECTION_INDEX_END]
        )
        filled[hub] = _SECTION_INDEX.sub(lambda _: block, text, count=1)
    return filled


def build(docs_dir: Path, config_path: Path) -> tuple[list[Page], dict[str, str]]:
    """The index's pages and aliases: what ``make docs-index`` writes, and what the
    drift tests compare the committed file against.

    Every summary is the page's lead sentence. The templates require that sentence
    to answer the page's question, so nothing hand-written can go stale beside it."""
    config = load_config(config_path)
    pages = discover(docs_dir, config_path)
    return pages, aliases_from(config, {p.path for p in pages})


def main() -> None:
    root = _repo_root()
    docs_dir = root / "docs"
    config_path = root / "zensical.toml"
    existing = yaml.safe_load(INDEX_PATH.read_text()) or {} if INDEX_PATH.exists() else {}
    intro = existing.get("intro") or ""
    pages, aliases = build(docs_dir, config_path)

    INDEX_PATH.write_text(render_index(pages, intro, aliases))
    site_url = load_config(config_path)["site_url"]
    (docs_dir / "llms.txt").write_text(render_llms_txt(pages, intro, site_url))
    for hub, text in fill_section_indexes(docs_dir, pages).items():
        hub.write_text(text, encoding="utf-8")
    print(f"{INDEX_PATH.relative_to(root)}: {len(pages)} pages")


if __name__ == "__main__":
    main()
