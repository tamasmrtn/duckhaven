"""The Docker socket boundary in the compose stacks.

Agents are containers the control plane creates on the host, which means giving it a
path to the Docker daemon, the most dangerous privilege in the stack: creating a
container is close to root on the box. `docker-socket-proxy` narrows that path in
both the single-node and the HA file, and these tests pin the narrowing.

The list of *denied* sections matters more than the allowed one. The proxy denies by
default, so a section is granted only by being named — which makes an accidental
`EXEC: 1` or `SECRETS: 1` a one-line change with no obvious blast radius at review
time. Asserting the denials means that change cannot land quietly.

Scope note, the same one as test_compose_sandbox.py: this asserts the *manifest*.
That the proxy actually refuses `/exec` at runtime is verified by the documented
commands in docs/compute/elastic-docker.md. What CI guarantees is that the
wiring never silently regresses.
"""

from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"

with (DEPLOY / "docker-compose.yml").open() as f:
    DEV = yaml.safe_load(f)
with (DEPLOY / "docker-compose.ha.yml").open() as f:
    HA = yaml.safe_load(f)

COMPOSE_FILES = [pytest.param(DEV, id="dev"), pytest.param(HA, id="ha")]


def _proxy(compose: dict) -> dict:
    return compose["services"]["docker-socket-proxy"]


def _api_env(compose: dict) -> dict:
    """The environment every API replica gets: the service in the single-node file,
    the shared anchor in the HA one."""
    if "api" in compose["services"]:
        return compose["services"]["api"]["environment"]
    return compose["x-api-base"]["environment"]


def _api_services(compose: dict) -> list[dict]:
    services = compose["services"]
    return [services[name] for name in ("api", "api-1", "api-2") if name in services]


# Exactly what the backend needs: create/inspect/remove/list agent containers, pull
# the agent image once, and resolve the network to attach them to.
EXPECTED_GRANTS = {
    "POST",
    "CONTAINERS",
    "ALLOW_START",
    "ALLOW_STOP",
    "ALLOW_RESTARTS",
    "IMAGES",
    "NETWORKS",
    # Read-only host CPU/memory, so the create-agent dialog can bound its sliders
    # to what this machine will actually run.
    "INFO",
}

# Sections that must never be granted. EXEC would let the control plane run commands
# in any container on the host; AUTH, SECRETS and CONFIGS expose credentials; SWARM,
# NODES, TASKS and SERVICES reach cluster state; VOLUMES and SYSTEM enumerate storage
# the deployment does not own. None is needed to start an agent.
#
# INFO is deliberately *not* here: reading the host's CPU and memory is what lets the
# create-agent dialog offer sizes this machine can run. It is a read, and a narrower
# one than CONTAINERS, which already lists every container on the box.
FORBIDDEN_GRANTS = {
    "EXEC",
    "AUTH",
    "SECRETS",
    "CONFIGS",
    "SWARM",
    "NODES",
    "TASKS",
    "SERVICES",
    "PLUGINS",
    "VOLUMES",
    "SYSTEM",
    "BUILD",
    "COMMIT",
    "DISTRIBUTION",
    "SESSION",
}


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_proxy_grants_exactly_what_the_backend_needs(compose):
    assert set(_proxy(compose)["environment"]) == EXPECTED_GRANTS


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_proxy_grants_no_forbidden_section(compose):
    """Belt and braces with the test above: if someone widens EXPECTED_GRANTS to
    make that one pass, this still fails for the sections that matter."""
    granted = _proxy(compose)["environment"]
    for section in FORBIDDEN_GRANTS:
        assert str(granted.get(section, "0")) == "0", section


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_proxy_is_reachable_only_from_the_api(compose):
    """No published ports, and a network only the API replicas share with it: not
    `default`, where anything with plain outbound access sits, and not
    `duckhaven_internal`, where agents run user SQL that can make HTTP reads."""
    proxy = _proxy(compose)
    assert proxy["networks"] == ["compute_control"]
    assert "ports" not in proxy
    assert compose["networks"]["compute_control"]["internal"] is True
    on_it = {
        name
        for name, service in compose["services"].items()
        if "compute_control" in (service.get("networks") or [])
    }
    assert on_it == {"docker-socket-proxy", "api", "api-1", "api-2"} & set(compose["services"])


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_agents_are_not_attached_to_the_proxy_network(compose):
    """The backend attaches agents to ELASTIC_DOCKER_NETWORK alone."""
    assert _api_env(compose)["ELASTIC_DOCKER_NETWORK"] == "duckhaven_internal"


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_proxy_container_is_hardened(compose):
    proxy = _proxy(compose)
    assert proxy["read_only"] is True
    assert "no-new-privileges:true" in proxy["security_opt"]
    assert proxy["cap_drop"] == ["ALL"]
    # haproxy binds its listener before dropping privileges; nothing else is added.
    assert proxy.get("cap_add", []) == ["NET_BIND_SERVICE"]


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_proxy_has_the_tmpfs_its_entrypoint_needs(compose):
    """The entrypoint renders haproxy.cfg into /tmp on every start, so a read-only
    root without this crash-loops on "can't create /tmp/haproxy.cfg". Pinned
    because the failure only shows up at runtime — the manifest looks fine."""
    assert "/tmp" in _proxy(compose)["tmpfs"]
    assert "/run" in _proxy(compose)["tmpfs"]


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_agent_network_name_is_pinned(compose):
    """Compose prefixes network names with the project — `deploy_duckhaven_internal`
    — but an agent is created through the Docker API, which knows nothing about
    compose projects. Without an explicit name the attach fails with "network
    duckhaven_internal not found", and only a real stack reveals it."""
    assert compose["networks"]["duckhaven_internal"]["name"] == "duckhaven_internal"
    assert _api_env(compose)["ELASTIC_DOCKER_NETWORK"] == "duckhaven_internal"


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_proxy_mounts_the_socket_read_only(compose):
    assert "/var/run/docker.sock:/var/run/docker.sock:ro" in _proxy(compose)["volumes"]


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_api_points_at_the_proxy_and_not_the_socket(compose):
    """The API reaches the daemon over TCP through the proxy, and never has the
    socket on its own filesystem."""
    env = _api_env(compose)
    assert env["ELASTIC_DOCKER_HOST"] == "tcp://docker-socket-proxy:2375"
    assert env["ELASTIC_PROVIDER"] == "docker"
    for api in _api_services(compose):
        assert not any("docker.sock" in v for v in api.get("volumes", []))


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_no_pricing_is_configured_for_this_provider(compose):
    """Nobody prices a container on a machine you already own.

    The docker backend reports no currency, so the UI renders no cost at all.
    Carrying zeroed Azure rates here would be dead config that reads as though it
    still drove something.
    """
    assert not [k for k in _api_env(compose) if "PRICE" in k or "CURRENCY" in k]


@pytest.mark.parametrize("compose", COMPOSE_FILES)
def test_no_agent_runs_as_a_compose_service(compose):
    """Every agent is provisioned by the control plane. A compose-run agent would
    enroll with a token nothing mints any more, and sit restarting forever."""
    assert "agent" not in compose["services"]
    for env in [_api_env(compose)] + [a.get("environment", {}) for a in _api_services(compose)]:
        assert "AGENT_BOOTSTRAP_TOKEN" not in env


def test_ha_agents_dial_the_load_balancer():
    """An agent that dialed one replica directly would stay pinned to it and could
    not move when that replica drains."""
    assert _api_env(HA)["ELASTIC_CONTROL_PLANE_URL"] == "ws://caddy:80/agents/connect"
