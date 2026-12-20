"""The HA load balancer's failover settings, from issue #664.

Caddy routed to a stopped replica until the next health check: clients saw 502s,
and under concurrency 503 `no upstreams available`. test_ha_caddy_live.py proves
the behaviour against real containers; this pins the directives that provide it.
"""

import re
from pathlib import Path

import yaml

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
CADDYFILE = (DEPLOY / "ha" / "Caddyfile").read_text()

with (DEPLOY / "docker-compose.ha.yml").open() as f:
    HA = yaml.safe_load(f)


def _directive(name: str) -> str:
    match = re.search(rf"^\s+{name}\s+(\S+)\s*$", CADDYFILE, re.M)
    assert match, f"the reverse_proxy block must set {name}"
    return match[1]


def _seconds(value: str) -> float:
    match = re.fullmatch(r"(\d+)(ms|s)", value)
    assert match, f"{value!r} is not a plain duration"
    return int(match[1]) / (1000 if match[2] == "ms" else 1)


def test_requests_that_cannot_reach_a_replica_are_retried():
    """Without lb_try_duration Caddy answers 502 the moment its pick is unreachable."""
    assert _seconds(_directive("lb_try_duration")) > 0
    assert _seconds(_directive("lb_try_interval")) > 0


def test_retry_budget_outlasts_one_slow_failed_attempt():
    """A dead replica's dial can stall for Caddy's 3s dial_timeout; leave time to retry."""
    assert _seconds(_directive("lb_try_duration")) > 3


def test_failed_replica_leaves_rotation_before_the_next_health_check():
    """Passive health: otherwise every second request pays Docker's DNS stall for ~5s."""
    assert _seconds(_directive("fail_duration")) > 0


def test_no_status_marks_a_replica_unhealthy():
    """unhealthy_status would let one application 500 evict a healthy replica."""
    assert "unhealthy_status" not in CADDYFILE
    assert "lb_retry_match" not in CADDYFILE, "a matcher would retry requests a replica received"


def test_internal_dispatch_api_stays_refused():
    assert re.search(r"@internal path /internal/\*\s+respond @internal 404", CADDYFILE)


def test_compose_mounts_this_caddyfile():
    assert "./ha/Caddyfile:/etc/caddy/Caddyfile:ro" in HA["services"]["caddy"]["volumes"]
