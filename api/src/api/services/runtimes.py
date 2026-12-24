"""Agent runtimes from the control plane's side.

A runtime (duckhaven_shared.runtimes) is a curated agent image: a DuckDB line plus a
fixed set of extensions. Runtimes are a property of compute. An agent is
provisioned as the runtime it was created with (``Agent.requested_runtime_id``), and
reports its runtime in ``capabilities`` once it connects; that report is what work
is routed on.

This module answers four questions:

- **Which image** starts a runtime (``image_for``).
- **What an agent really is** (``resolve``): an agent reporting a runtime this
  release doesn't know, a DuckDB line its runtime doesn't have, or a runtime other
  than the one it was provisioned as is not trusted with work. Curated runtimes
  only: an unrecognised image is shown, but nothing is sent to it.
- **Whether work may go to it** (``assert_dispatchable``), which also carries the
  existing extension check, so every dispatch path applies the same rules.
- **How to rank it** when nobody named an agent (``auto_pick_rank``): the default
  runtime first, other generally available ones next, deprecated last. A beta
  runtime is never picked automatically — only work that names its agent goes to it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from api.config import settings
from api.services.agent_capabilities import (
    agent_supports_catalog,
    agent_supports_feature,
    missing_extension,
)
from duckhaven_shared import runtimes
from duckhaven_shared.runtimes import Runtime

if TYPE_CHECKING:
    from api.models.agent import Agent

# pending: nothing reported yet. ok: a curated runtime, on its DuckDB line.
# inferred: an image from before runtimes, matched to one by its DuckDB line.
# mismatch: an elastic agent running something other than what it was started as.
# unrecognized: not a curated runtime, or not on that runtime's DuckDB line.
# retired: a curated runtime that is no longer served.
RuntimeState = Literal["pending", "ok", "inferred", "mismatch", "unrecognized", "retired"]
DISPATCHABLE_STATES = frozenset({"ok", "inferred"})

# The agent protocol feature that says it `USE`s a descriptor's `use_schema`.
USE_SCHEMA = "use_schema"
# The agent protocol feature that says it runs a DISPATCH_BATCH on one connection.
BATCH_DISPATCH = "batch_dispatch"
# The agent protocol feature that says it creates a DuckLake catalog in a
# descriptor's `create_format`.
DUCKLAKE_CREATE_FORMAT_FEATURE = "ducklake_create_format"


class AgentNotDispatchable(ValueError):
    """Work may not be sent to this agent. ``code`` is the API error code, and
    ``status`` the HTTP status that goes with it.

    A ``ValueError`` like the other dispatch refusals, so the scheduler's and the
    maintenance scanner's existing handling fails the one run and moves on.
    """

    def __init__(self, code: str, detail: str, *, status: int = 422) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status


class RuntimeRetired(ValueError):
    """An elastic agent's runtime is retired, so it cannot be started again."""

    def __init__(self, runtime_id: str) -> None:
        super().__init__(
            f"Runtime {runtime_id} is retired and can no longer be started; "
            "create compute on a current runtime instead."
        )
        self.runtime_id = runtime_id


@dataclass(frozen=True)
class AgentRuntime:
    runtime: Runtime | None
    state: RuntimeState


def image_for(runtime_id: str) -> str:
    """The agent image for a runtime, as this release publishes it."""
    if runtime_id == settings.default_runtime and settings.agent_image:
        return settings.agent_image
    tag = settings.agent_image_tag or (
        "latest" if settings.app_version in ("", "0.0.0-dev") else settings.app_version
    )
    return f"{settings.agent_image_repository}:{tag}-duckdb{runtime_id}"


def assert_restartable(agent: Agent) -> Runtime:
    """The runtime an elastic agent restarts as; ``RuntimeRetired`` if it can't.

    Checked before anything is parked on the restart, so a caller hears "retired"
    rather than a generic failure after the fact.
    """
    runtime_id = agent.requested_runtime_id or settings.default_runtime
    runtime = runtimes.get(runtime_id)
    if runtime is None or runtime.status == "retired":
        raise RuntimeRetired(runtime_id)
    return runtime


def resolve(agent: Agent) -> AgentRuntime:
    """What runtime an agent is, judged from what it reported."""
    caps = agent.capabilities or {}
    requested = runtimes.get(agent.requested_runtime_id)
    if not caps:
        return AgentRuntime(requested, "pending")

    engine_line = runtimes.engine_line(caps.get("engine_version") or caps.get("duckdb_version"))
    reported_id = caps.get("runtime_id")
    if reported_id is None:
        runtime = runtimes.infer(caps.get("engine_version") or caps.get("duckdb_version"))
        state: RuntimeState = "inferred"
    else:
        runtime = runtimes.get(reported_id)
        state = "ok"
    if runtime is None or runtime.duckdb_line != engine_line:
        return AgentRuntime(runtime, "unrecognized")
    if agent.requested_runtime_id is not None and agent.requested_runtime_id != runtime.id:
        return AgentRuntime(runtime, "mismatch")
    if runtime.status == "retired":
        return AgentRuntime(runtime, "retired")
    return AgentRuntime(runtime, state)


def runtime_id_of(agent: Agent) -> str | None:
    """The runtime to stamp on work sent to this agent."""
    runtime = resolve(agent).runtime
    return runtime.id if runtime is not None else None


def assert_dispatchable(
    agent: Agent,
    catalogs: list,
    *,
    for_session: bool = False,
    use_schema: bool = False,
    ducklake_formats: Mapping[str, str | None] | None = None,
) -> None:
    """Raise ``AgentNotDispatchable`` unless this agent may run work for these catalogs.

    ``catalogs`` are the workspace's bound catalogs, every one of which is attached
    on each query, so the agent must serve every catalog's kind on its backend.
    A session additionally needs a configuration lock that really applies: it runs
    under a relaxed statement policy on the strength of it. An agent that doesn't
    report its sandbox (older images) is taken as before.

    ``ducklake_formats`` (by slug, from ``catalog_backends.ducklake``) gates the
    DuckLake catalogs; see ``_assert_ducklake_formats``. Omitted, they aren't checked.
    """
    resolved = resolve(agent)
    if resolved.state == "retired":
        raise AgentNotDispatchable(
            "runtime_retired",
            f"Agent '{agent.name}' runs {resolved.runtime.display_name}, which is retired.",
        )
    if resolved.state not in DISPATCHABLE_STATES and resolved.state != "pending":
        raise AgentNotDispatchable(
            "runtime_unsupported",
            f"Agent '{agent.name}' is not running a supported runtime "
            f"({_describe(agent, resolved)}).",
        )
    for catalog in catalogs:
        kind = catalog.storage_backend.kind
        if not agent_supports_catalog(agent.capabilities, catalog.kind, kind):
            missing = missing_extension(agent.capabilities, catalog.kind, kind)
            raise AgentNotDispatchable(
                "agent_incompatible",
                f"Agent '{agent.name}' is missing the '{missing}' extension required "
                f"by catalog '{catalog.slug}' ({catalog.kind} on {kind}).",
            )
    if ducklake_formats is not None and resolved.runtime is not None:
        _assert_ducklake_formats(agent, resolved.runtime, catalogs, ducklake_formats)
    if for_session and (agent.capabilities or {}).get("sandbox") == "failed":
        raise AgentNotDispatchable(
            "agent_sandbox_unverified",
            f"Agent '{agent.name}' could not lock its DuckDB configuration, "
            "so it cannot hold a SQL session.",
        )
    if use_schema and not agent_supports_feature(agent.capabilities, USE_SCHEMA):
        # An older agent would ignore the schema and resolve names in its default,
        # somewhere other than where the grants were checked.
        raise AgentNotDispatchable(
            "agent_incompatible",
            f"Agent '{agent.name}' is too old to resolve table names in a chosen schema. "
            "Update the agent, or qualify the table names and leave out `schema`.",
        )


def _assert_ducklake_formats(
    agent: Agent,
    runtime: Runtime,
    catalogs: list,
    formats: Mapping[str, str | None],
) -> None:
    """A DuckLake catalog's format only ever moves forward, and a newer extension can
    create a format an older one cannot open.

    So an agent may attach a catalog only in a format its runtime opens as-is. A
    catalog with no format yet is created by whichever agent attaches it first, and
    must be created in the one format every runtime opens: the agent's own does so,
    or the agent is told to (``session_credentials.build_catalog_attach``) and is
    new enough to listen.
    """
    for catalog in catalogs:
        if catalog.slug not in formats:
            continue
        found = formats[catalog.slug]
        if found is None:
            ok = (
                runtime.ducklake_format == runtimes.DUCKLAKE_CREATE_FORMAT
                or agent_supports_feature(agent.capabilities, DUCKLAKE_CREATE_FORMAT_FEATURE)
            )
            why = (
                f"is too old to create DuckLake catalog '{catalog.slug}' in format "
                f"{runtimes.DUCKLAKE_CREATE_FORMAT}. Update the agent"
            )
        else:
            ok = found in runtime.ducklake_formats
            why = f"cannot open DuckLake catalog '{catalog.slug}', which is in format {found}"
        if not ok:
            raise AgentNotDispatchable(
                "ducklake_format_unsupported",
                f"Agent '{agent.name}' runs {runtime.display_name} and {why}.",
            )


async def check_ducklake_formats(agent: Agent, catalogs: list) -> None:
    """Raise ``AgentNotDispatchable`` if this agent may not attach one of ``catalogs``.

    For an agent already working: a session or a running statement can come to need
    a catalog that did not exist when ``check_dispatchable`` passed it.
    """
    from api.services.catalog_backends.ducklake import catalog_formats

    if (runtime := resolve(agent).runtime) is not None:
        _assert_ducklake_formats(agent, runtime, catalogs, await catalog_formats(catalogs))


async def check_dispatchable(
    agent: Agent, catalogs: list, *, for_session: bool = False, use_schema: bool = False
) -> None:
    """``assert_dispatchable`` with the DuckLake catalogs' formats looked up."""
    from api.services.catalog_backends.ducklake import catalog_formats

    assert_dispatchable(
        agent,
        catalogs,
        for_session=for_session,
        use_schema=use_schema,
        ducklake_formats=await catalog_formats(catalogs),
    )


def auto_pick_rank(agent: Agent) -> int | None:
    """Sort key for choosing an agent nobody named, lowest first; None = never."""
    resolved = resolve(agent)
    if resolved.state not in DISPATCHABLE_STATES or resolved.runtime is None:
        return None
    if resolved.runtime.id == settings.default_runtime:
        return 0
    return {"ga": 1, "deprecated": 2}.get(resolved.runtime.status)


def _describe(agent: Agent, resolved: AgentRuntime) -> str:
    caps = agent.capabilities or {}
    reported = caps.get("runtime_id") or "none"
    engine = caps.get("engine_version") or caps.get("duckdb_version") or "unknown"
    if resolved.state == "mismatch":
        return f"started as {agent.requested_runtime_id}, reports {reported} on DuckDB {engine}"
    return f"reports runtime {reported} on DuckDB {engine}"
