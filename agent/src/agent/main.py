import asyncio
import logging
import os
from pathlib import Path

import uvicorn

from agent.auth import TokenHolder, load_session_token, token_path_in
from agent.config import settings
from agent.control.channel import run_control_channel
from agent.results.retention import sweep_loop
from agent.results.server import make_results_app
from agent.telemetry import instrument_asgi_app, setup_telemetry
from duckhaven_shared.telemetry import LOG_FORMAT, install_log_correlation

logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
# basicConfig has no filter= param; attach trace_id/span_id correlation now.
install_log_correlation()
logger = logging.getLogger(__name__)


def _use_writable_workdir(results_dir: Path) -> None:
    """Run from an empty working directory the runtime user can write to.

    DuckDB creates some files relative to the process working directory — most
    notably the transient ``data`` staging directory an Iceberg write uses (e.g.
    ``CREATE TABLE … AS SELECT``). The container's default cwd (``/app``) is
    root-owned while the agent runs as a non-root user, so such writes fail with
    ``IO Error: Failed to create directory "data": Permission denied``.
    results_dir is owned by the runtime user, so work in a directory under it; not
    in results_dir itself, whose files a relative name would reach.
    Queries run concurrently in a thread pool, so cwd is set once here at
    startup rather than per query (cwd is process-global).
    """
    workdir = results_dir / "work"
    workdir.mkdir(exist_ok=True)
    os.chdir(workdir)


async def _run_result_server(results_dir: Path, token_holder: TokenHolder) -> None:
    app = instrument_asgi_app(make_results_app(results_dir, token_holder))
    config = uvicorn.Config(
        app,
        host=settings.results_http_host,
        port=settings.results_http_port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    await server.serve()


async def main() -> None:
    setup_telemetry()
    results_dir = Path(settings.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    _use_writable_workdir(results_dir)
    session_token_path = token_path_in(results_dir)
    # Seed the holder from any persisted token so the result server can authorize
    # range reads immediately on restart, before the control channel reconnects.
    token_holder = TokenHolder(load_session_token(session_token_path))
    await asyncio.gather(
        run_control_channel(
            results_dir=results_dir,
            token_holder=token_holder,
            session_token_path=session_token_path,
        ),
        _run_result_server(results_dir, token_holder),
        sweep_loop(
            results_dir,
            settings.result_retention_hours,
            settings.retention_sweep_interval_s,
            settings.result_cache_max_bytes,
        ),
    )


if __name__ == "__main__":
    asyncio.run(main())
