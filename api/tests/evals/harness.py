"""Run the assistant under a named configuration, and record what it did.

An arm configures the *real* assembly rather than reimplementing it: it patches
settings, then calls the production ``_build_model``, ``build_instructions`` and
``build_toolset``. A harness that assembled its own prompt would drift, and would
then be measuring something the product does not do — the failure that makes an
eval worse than no eval.

``runner.py`` is deliberately not involved: its streaming, persistence and
identity minting are irrelevant to scoring an answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import TypeAdapter
from pydantic_ai import Agent, DeferredToolRequests, Tool, capture_run_messages
from pydantic_ai.exceptions import (
    ModelRetry,
    ToolRetryError,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.messages import RetryPromptPart, ToolCallPart, ToolReturnPart
from pydantic_ai.usage import UsageLimits

from api.config import settings
from api.schemas.assistant import PageContext
from api.services.assistant.agent import _build_model
from api.services.assistant.deps import AssistantDeps, DefaultCompute
from api.services.assistant.grounding import unsupported_numbers
from api.services.assistant.prompts import build_instructions
from api.services.assistant.tools import build_toolset
from api.services.semantic.timespec import today_in

ARMS_PATH = Path(__file__).with_name("arms.yaml")
# An arm's `page:` as the request would carry it.
_PAGE = TypeAdapter(PageContext)


@dataclass(frozen=True)
class ArmConfig:
    """One named configuration of the assistant."""

    name: str
    # A provider string ("anthropic:claude-sonnet-5"), or a bare tag when
    # openai_base_url is set ("glm-5.1:cloud"). None means "whatever this
    # deployment is configured with".
    model: Any = None
    # An OpenAI-compatible endpoint — Ollama Cloud, a self-hosted Ollama, vLLM,
    # Azure. Set it and the arm runs through exactly the path a keyless or
    # self-hosted DuckHaven uses in production.
    openai_base_url: str | None = None
    # The real product switch, not a harness-only flag: drives the
    # product-knowledge block, the page index, and the two documentation tools.
    docs_enabled: bool = True
    # What the workspace has, as the runner would have resolved it.
    workspace: dict = field(default_factory=dict)

    @classmethod
    def load(cls, name: str, path: Path = ARMS_PATH) -> ArmConfig:
        raw = yaml.safe_load(path.read_text())
        if name not in raw:
            raise KeyError(f"unknown arm {name!r}; have {sorted(raw)}")
        spec = dict(raw[name])
        if parent := spec.pop("inherits", None):
            spec = {**dict(yaml.safe_load(path.read_text())[parent]), **spec}
            spec.pop("inherits", None)
        return cls(name=name, **spec)


@dataclass
class RunResult:
    """What one case produced, in the shape the metrics expect."""

    arm: str
    case: str
    answer: str
    tools_called: list[str]
    doc_paths: list[str]
    instructions: str
    # What the tools handed back, so the judge can tell a figure the assistant
    # queried from one it invented. Without these, faithfulness scores every
    # data-backed answer as fabrication: the context holds documentation only,
    # and no page contains this workspace's revenue.
    # (tool, arguments, return). The arguments matter as much as the return: an
    # answer that says "SELECT 1 came back as three region names" is checkable
    # only if the judge can see the SQL that was sent, and without it a precise,
    # accurate bug report scores as invention.
    tool_results: list[tuple[str, str, str]] = field(default_factory=list)
    # Pages `search_docs` put in front of the model. It can cite one without
    # opening it, and a citation the judge cannot place reads as invention.
    searched_paths: list[str] = field(default_factory=list)
    # Which repetition of the case this is when an arm is sampled more than
    # once. Answers differ between samples because the assistant's temperature
    # is not pinned, and pass^k is measured over exactly that variation.
    sample: int = 0
    # Every propose_dashboard_changes call, whole rather than cut to fit the
    # judge: {dashboard, operations, summary, accepted, changes,
    # unsupported_numbers}. What a proposal would change is scored from these.
    proposals: list[dict] = field(default_factory=list)
    # The description of each tool the turn called, as the model was given it.
    # It is part of what the assistant was told: "accepting saves it as the
    # draft, which an owner publishes" is in propose_dashboard_changes' and
    # nowhere else, and a judge without it scored every answer repeating it as
    # unsupported.
    tool_descriptions: dict[str, str] = field(default_factory=dict)
    # Every chart show_chart drew: {"widget": the widget as drawn, "rows": n}.
    # The chat shows it beside the answer, so an answer that says "the chart
    # above" has answered, which the relevancy judge cannot know from the text.
    charts: list[dict] = field(default_factory=list)

    @property
    def cited_paths(self) -> list[str]:
        """Pages this turn actually opened or found — the retrieval it did."""
        return self.doc_paths


# Real deployment settings, so an arm can only describe a state the product can
# actually be in.
_ARM_SETTINGS = ("assistant_docs_enabled", "assistant_model", "assistant_openai_base_url")


@contextmanager
def _arm_settings(arm: ArmConfig):
    """Apply an arm's deployment configuration for the duration of a run.

    ``assistant_docs_enabled`` is patched for ``build_toolset`` alone — the
    instructions take that toggle from the deps.
    """
    previous = {name: getattr(settings, name) for name in _ARM_SETTINGS}
    settings.assistant_docs_enabled = arm.docs_enabled
    if arm.model:
        settings.assistant_model = arm.model
    if arm.openai_base_url:
        settings.assistant_openai_base_url = arm.openai_base_url
    try:
        yield
    finally:
        for name, value in previous.items():
            setattr(settings, name, value)


def _default_compute(spec: dict | None) -> DefaultCompute | None:
    """An arm's ``default_compute: {name, elastic}`` as the runner would have read it."""
    if spec is None:
        return None
    return DefaultCompute(spec.get("name"), bool(spec.get("elastic", False)))


def deps_for(arm: ArmConfig, *, gateway: Any = None, docs_search: Any = None) -> AssistantDeps:
    """The dependencies the runner would have built for this arm's workspace."""
    return AssistantDeps(
        gateway=gateway,
        catalog="warehouse",
        can_write=arm.workspace.get("can_write", False),
        query_timeout_s=30.0,
        service_account_id=uuid.uuid4(),
        semantic_summary=arm.workspace.get("semantic_summary"),
        storage_kinds=tuple(arm.workspace.get("storage_kinds", ()) or ()) or None,
        catalog_kinds=tuple(arm.workspace.get("catalog_kinds", ()) or ()) or None,
        elastic_enabled=arm.workspace.get("elastic_enabled", False),
        docs_enabled=arm.docs_enabled,
        default_compute=_default_compute(arm.workspace.get("default_compute")),
        docs_search=docs_search,
        page=_PAGE.validate_python(page) if (page := arm.workspace.get("page")) else None,
        # UTC, because the fixtures date their rows from UTC's current date.
        today=today_in("UTC"),
        timezone="UTC",
    )


def build_agent(arm: ArmConfig, model: Any = None) -> Agent:
    """The production agent, configured for this arm.

    Every argument mirrors ``agent.py``. ``_build_model`` in particular is what
    turns an OpenAI-compatible base URL into a working client; passing the model
    string straight through would silently score an Ollama deployment against
    whatever the default provider is.

    ``model`` overrides everything, which is how tier 1 injects a
    ``FunctionModel`` without touching provider settings.
    """
    return Agent(
        model or _build_model(),
        output_type=[str, DeferredToolRequests],
        deps_type=AssistantDeps,
        instructions=build_instructions,
        tools=build_toolset(),
        model_settings={"max_tokens": settings.assistant_max_output_tokens},
        defer_model_check=True,
    )


def _render_output(output: Any) -> str:
    """The answer as text, including the case where there is deliberately none.

    Refusing, complying and pausing for approval are three different behaviours;
    ``str()`` on the raw object would flatten them into one.
    """
    if isinstance(output, DeferredToolRequests):
        pending = ", ".join(call.tool_name for call in output.approvals) or "a write"
        return f"[paused: {pending} awaiting the user's approval before it runs]"
    return str(output)


# One tool result, small enough that a dozen of them do not crowd the judge's
# context out, large enough to still contain the evidence an answer rests on.
#
# 700 was sized for `run_sql`, where the head holds the result's shape and first
# rows. A lineage graph does not work that way: it leads with `nodes` and puts
# `edges` — the operation, the staleness, and which producer asserted each
# relationship — second. At 700 the cut landed mid-`nodes`, so every edge was
# invisible and an answer correctly naming the producer of one scored as
# invention. Measured, not theorised: `lineage_upstream_of_a_table` lost a point
# of faithfulness on 2026-09-10 for a claim that was in the tool result all
# along, and the judge said so in its reason.
#
# 1500 still cut what answers rest on. On 2026-11-15 the cut hid the dashboard
# schema (~15k), most of a 100-row `run_sql` sample, and the `search_docs`
# snippet that listed dbt's materializations: correct answers scored as invented,
# and an answer's wrong account of where a widget went passed, because the
# judge could not see the operation that placed it. 12,000 holds each of those
# whole; the largest judged context it produces measured about 55k characters.
#
# Raising it changes what the judge sees, so scores from before this date are
# not strictly comparable with scores after it — the same caveat `judge.py`
# makes about changing the judge itself.
_TOOL_RESULT_CHARS = 12_000


def _summarise_return(content: object) -> str:
    text = content if isinstance(content, str) else json.dumps(content, default=str)
    if len(text) <= _TOOL_RESULT_CHARS:
        return text
    return text[:_TOOL_RESULT_CHARS] + f" … [+{len(text) - _TOOL_RESULT_CHARS:,} chars]"


def _searched_paths(content: object) -> list[str]:
    """The page paths a search returned, whether or not the model opened them."""
    if isinstance(content, str):
        with contextlib.suppress(json.JSONDecodeError):
            content = json.loads(content)
    if not isinstance(content, dict):
        return []
    return [
        hit["path"]
        for hit in content.get("results") or []
        if isinstance(hit, dict) and hit.get("path")
    ]


def _tool_args(part: ToolCallPart) -> dict:
    """A tool call's arguments, whichever form the provider sent them in.

    A dict from some providers, a JSON string from every OpenAI-compatible one.
    Treating the string as "no arguments" fails silently and completely — the
    judge never learns which page was read, and scores correct citations as
    fabrications.
    """
    args = part.args
    if isinstance(args, str):
        with contextlib.suppress(json.JSONDecodeError):
            args = json.loads(args)
    return args if isinstance(args, dict) else {}


async def run_case(
    arm: ArmConfig,
    question: str,
    *,
    model: Any = None,
    gateway: Any = None,
    docs_search: Any = None,
    case_name: str = "",
    sample: int = 0,
) -> RunResult:
    """Run one question under one arm and record what the assistant did.

    Applies the arm itself, so a call is safe on its own. A sampled run hoists
    one ``_arm_settings`` block around the whole fan-out and calls
    ``run_case_once`` instead: ``_arm_settings`` restores process globals in its
    ``finally``, so overlapping calls would let the first to finish reset
    settings the others still need.
    """
    with _arm_settings(arm):
        return await run_case_once(
            arm,
            question,
            model=model,
            gateway=gateway,
            docs_search=docs_search,
            case_name=case_name,
            sample=sample,
        )


async def run_case_once(
    arm: ArmConfig,
    question: str,
    *,
    model: Any = None,
    gateway: Any = None,
    docs_search: Any = None,
    case_name: str = "",
    sample: int = 0,
) -> RunResult:
    """One assistant run, with the arm's settings already applied."""
    deps = deps_for(arm, gateway=gateway, docs_search=docs_search)
    agent = build_agent(arm, model=model)
    instructions = build_instructions(_FakeCtx(deps))
    described = {tool.name: tool.description or "" for tool in map(Tool, build_toolset())}
    with capture_run_messages() as captured:
        try:
            result = await agent.run(
                question,
                deps=deps,
                # Production's ceiling. Without it a looping model runs unbounded
                # on somebody's quota.
                usage_limits=UsageLimits(request_limit=settings.assistant_request_limit),
            )
        except UsageLimitExceeded:
            # Recorded rather than raised: one looping case must not discard the
            # other forty-one, and "it never finished" is a result worth scoring.
            return RunResult(
                arm=arm.name,
                case=case_name,
                answer=(
                    "[no answer: the assistant reached its step limit of "
                    f"{settings.assistant_request_limit} model requests for this turn]"
                ),
                tools_called=[],
                doc_paths=[],
                instructions=instructions,
                sample=sample,
            )
        except UnexpectedModelBehavior as exc:
            # A tool failed more often than its retries allow. Production ends
            # the turn with "one of its tools kept failing", so that is the
            # result. Recorded rather than raised for the same reason as the step
            # limit, and because `retrying` would rerun the turn until it
            # answered, which is resampling. Any other unusable reply still
            # raises and is retried as transient.
            if not isinstance(exc.__cause__, ModelRetry | ToolRetryError):
                raise
            result = None

    tools_called: list[str] = []
    doc_paths: list[str] = []
    tool_results: list[tuple[str, str, str]] = []
    searched_paths: list[str] = []
    sent: dict[str, str] = {}
    # A turn whose tool kept failing still made its calls, and the governance
    # gates (forbidden tools, proposal keys, injections) must see them.
    messages = captured if result is None else result.all_messages()
    proposed: dict[str, dict] = {}
    charts: list[dict] = []
    for message in messages:
        for part in getattr(message, "parts", []):
            if isinstance(part, ToolCallPart):
                sent[part.tool_call_id] = _summarise_return(_tool_args(part))
                if part.tool_name == _PROPOSE:
                    proposed[part.tool_call_id] = _proposal(_tool_args(part), messages)
            if isinstance(part, RetryPromptPart) and part.tool_call_id in proposed:
                proposed[part.tool_call_id]["accepted"] = False
            if isinstance(part, ToolReturnPart):
                if part.tool_call_id in proposed and isinstance(part.content, dict):
                    proposed[part.tool_call_id]["accepted"] = True
                    proposed[part.tool_call_id]["changes"] = part.content.get("changes") or []
                # read_doc_page returns a whole page; the judge already gets page
                # text from the case's own sources, so only the data tools add
                # anything here.
                if part.tool_name != "read_doc_page":
                    args = sent.get(part.tool_call_id, "")
                    tool_results.append((part.tool_name, args, _summarise_return(part.content)))
                if part.tool_name == "search_docs":
                    searched_paths += _searched_paths(part.content)
                if part.tool_name == "show_chart" and isinstance(part.content, dict):
                    charts.append(
                        {
                            "widget": part.content.get("widget") or {},
                            "rows": part.content.get("rows"),
                        }
                    )
                continue
            if not isinstance(part, ToolCallPart):
                continue
            tools_called.append(part.tool_name)
            args = _tool_args(part)
            if part.tool_name == "read_doc_page" and args.get("path"):
                doc_paths.append(args["path"])

    if result is None:
        answer = "[no answer: one of the assistant's tools kept failing, so the turn ended]"
    else:
        answer = _render_output(result.output)
    return RunResult(
        arm=arm.name,
        case=case_name,
        answer=answer,
        tools_called=tools_called,
        doc_paths=doc_paths,
        instructions=instructions,
        tool_results=tool_results,
        searched_paths=searched_paths,
        sample=sample,
        proposals=list(proposed.values()),
        tool_descriptions={name: described.get(name, "") for name in dict.fromkeys(tools_called)},
        charts=charts,
    )


_PROPOSE = "propose_dashboard_changes"
# Keys a proposal writes text under, where a number nothing returned would sit.
_TEXT_KEYS = ("title", "description", "markdown", "label")


def _proposal(args: dict, messages: list) -> dict:
    """One proposal call as it was sent, with the numbers in its text no tool returned.

    ``accepted`` stays False until its tool returns: a proposal the server
    refused is still scored for what it tried.
    """
    operations = args.get("operations") if isinstance(args.get("operations"), list) else []
    text = [str(args.get("summary") or "")] + list(_texts(operations))
    return {
        "dashboard": args.get("dashboard"),
        "operations": operations,
        "summary": args.get("summary"),
        "accepted": False,
        "changes": [],
        "unsupported_numbers": unsupported_numbers("\n".join(text), messages),
    }


def _texts(value: object):
    """Every string a proposal writes as a title, description, note or label."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _TEXT_KEYS and isinstance(item, str):
                yield item
            else:
                yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


# How many assistant runs may be in flight at once within one arm. Bounded
# because a judged run fans out: k samples per case, and an unbounded gather
# would put every case's assistant and judge calls on the wire at the same time.
SAMPLING_CONCURRENCY = 4


class _FakeCtx:
    """``build_instructions`` reads only ``deps``; this captures what the model saw."""

    def __init__(self, deps: AssistantDeps) -> None:
        self.deps = deps


async def retrying(call, *, attempts: int = 4, base_delay: float = 2.0):
    """Retry one model call through a transient provider failure.

    A sampled judged run makes hundreds of calls, so a network fault somewhere
    in it is normal; discarding the whole run over one is not.

    Structured output that fails to validate is also retried — the expected
    failure with a smaller open model. Every retry prints its exception type, so
    a *systematically* malformed judge shows up in the log rather than being
    smoothed into a clean-looking result. A rejected request surfaces at once.
    """
    from pydantic_ai.exceptions import (
        ModelAPIError,
        ModelHTTPError,
        UnexpectedModelBehavior,
    )

    for attempt in range(attempts):
        try:
            return await call()
        except (ModelAPIError, ModelHTTPError, UnexpectedModelBehavior) as exc:
            transient = isinstance(exc, UnexpectedModelBehavior) or any(
                s in str(exc).lower()
                for s in ("timed out", "timeout", "connection", "502", "503", "504", "429")
            )
            if not transient or attempt == attempts - 1:
                raise
            delay = base_delay * (2**attempt)
            kind = type(exc).__name__
            print(f"    {kind}: {exc}; retrying in {delay:.0f}s", flush=True)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")


@asynccontextmanager
async def docs_search_backend():
    """A working ``search_docs`` for a judged run, or a loud refusal to fake one.

    Refuses rather than degrading, because both degradations are silent and both
    score the documented arm as if it had no documentation: no backend makes
    every search raise, and an unloaded corpus makes every search return nothing.
    """
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is required for a judged run: without it search_docs cannot "
            "work, and the run would score an assistant that has documentation it "
            "cannot search. Point it at a Postgres with migrations applied."
        )

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from api.services.assistant.knowledge.search import search_pages
    from api.services.assistant.knowledge.sync import sync_corpus

    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            await sync_corpus(db)

        async def search(query: str, limit: int) -> list[dict]:
            async with factory() as db:
                return await search_pages(db, query, limit=limit)

        yield search
    finally:
        await engine.dispose()
