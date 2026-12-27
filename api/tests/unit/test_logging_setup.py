"""The API's root logger after startup: LOG_FORMAT, LOG_LEVEL and trace ids.

The MCP SDK installs a message-only root handler when the server is built at
import time, which made the lifespan's ``logging.basicConfig`` a no-op. These
tests run the real sequence: import ``api.main`` (building the server), then the
lifespan's logging setup.
"""

import io
import logging

import pytest
from opentelemetry import context as otel_context
from opentelemetry.trace import (
    NonRecordingSpan,
    SpanContext,
    TraceFlags,
    set_span_in_context,
)

from api.config import settings
from api.main import _configure_logging
from duckhaven_shared.telemetry import LOG_FORMAT, TraceContextLogFilter


@pytest.fixture
def root_logger():
    """The root logger, with its handlers and level put back afterwards.

    ``force=True`` removes every root handler, pytest's capture handlers
    included, so they have to be reinstated for the rest of the session.
    """
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield root
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)


def test_the_mcp_sdk_handler_is_in_place_before_the_lifespan_runs(root_logger):
    """Pins the precondition that makes `force=True` necessary: if the SDK stops
    installing a handler, this fails and the comment on `_configure_logging` is
    due a second look."""
    formats = [h.formatter._fmt for h in root_logger.handlers if h.formatter]
    # The SDK's format is "%(message)s" up to 2.3 and "%(message).4096s" from 2.4.
    assert any(f.startswith("%(message)") for f in formats)


def test_the_lifespan_replaces_it_with_log_format(root_logger):
    _configure_logging()

    assert len(root_logger.handlers) == 1
    (handler,) = root_logger.handlers
    assert handler.formatter._fmt == LOG_FORMAT
    assert any(isinstance(f, TraceContextLogFilter) for f in handler.filters)


def test_log_level_is_honoured(root_logger, monkeypatch):
    monkeypatch.setattr(settings, "log_level", "WARNING")

    _configure_logging()

    assert root_logger.level == logging.WARNING


def test_a_line_inside_a_span_carries_its_trace_id(root_logger):
    _configure_logging()
    stream = io.StringIO()
    (handler,) = root_logger.handlers
    handler.setStream(stream)
    span_context = SpanContext(
        trace_id=0xAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA,
        span_id=0xBBBBBBBBBBBBBBBB,
        is_remote=False,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
    )
    token = otel_context.attach(set_span_in_context(NonRecordingSpan(span_context)))
    try:
        logging.getLogger("duckhaven.audit").info("hello")
    finally:
        otel_context.detach(token)

    line = stream.getvalue()
    assert "INFO duckhaven.audit" in line
    assert "trace_id=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa span_id=bbbbbbbbbbbbbbbb" in line
    assert line.rstrip().endswith("hello")
