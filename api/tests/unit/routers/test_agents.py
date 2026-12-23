import json
import uuid
from datetime import UTC

import pytest
from httpx import AsyncClient

from api.models.agent import Agent
from api.models.user import User
from api.services.auth import hash_password


@pytest.fixture
async def admin(db_session):
    u = User(
        email="admin@agents.local", password_hash=hash_password("pw"), name="Admin", role="admin"
    )
    db_session.add(u)
    await db_session.commit()
    await db_session.refresh(u)
    return u


@pytest.fixture
async def admin_client(client: AsyncClient, admin: User):
    await client.post("/auth/login", json={"email": "admin@agents.local", "password": "pw"})
    return client


async def test_ws_bad_token_does_not_create_agent(ws_client, db_engine):
    """A bad bootstrap token must not result in an Agent row being created."""
    import asyncio

    from httpx import AsyncClient
    from httpx_ws import aconnect_ws
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(json.dumps({"type": "auth", "payload": {"token": "bad-token"}}))
            await asyncio.sleep(0.1)

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        result = await db.execute(select(func.count()).select_from(Agent))
        assert result.scalar_one() == 0


async def test_list_agents_for_picker_marks_disconnected(admin_client: AsyncClient, db_session):
    agent = Agent(provider="null", lifecycle="running", name="offline-agent", status="healthy")
    db_session.add(agent)
    await db_session.commit()
    await db_session.refresh(agent)

    resp = await admin_client.get("/agents")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["name"] == "offline-agent"
    assert data[0]["status"] == "unavailable"


async def test_list_agents_with_capabilities(admin_client: AsyncClient, db_session):
    agent = Agent(
        provider="null",
        lifecycle="running",
        name="capable-agent",
        status="healthy",
        capabilities={
            "duckdb_version": "1.5.2",
            "extensions": ["iceberg", "httpfs"],
            "memory_limit_gb": 6.0,
            "cores": 4,
            "host": "testbox",
        },
    )
    db_session.add(agent)
    await db_session.commit()
    await db_session.refresh(agent)

    class _FakeWS:
        async def send_text(self, text: str) -> None:
            pass

    from api.services.agent_registry import registry

    registry.register(agent.id, _FakeWS())  # type: ignore[arg-type]
    try:
        resp = await admin_client.get("/agents")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["status"] == "healthy"
        assert data[0]["capabilities"]["duckdb_version"] == "1.5.2"
    finally:
        registry.unregister(agent.id)


async def test_list_agents_exposes_cpu_capability_fields(admin_client: AsyncClient, db_session):
    """The new CPU capability fields round-trip through AgentCapabilitiesOut."""
    agent = Agent(
        provider="null",
        lifecycle="running",
        name="cpu-agent",
        status="unavailable",
        capabilities={
            "duckdb_version": "1.5.2",
            "extensions": [],
            "memory_limit_gb": 6.0,
            "cores": 8,
            "cpu_model": "AMD EPYC 7763",
            "cpu_cores_physical": 4,
        },
    )
    db_session.add(agent)
    await db_session.commit()

    resp = await admin_client.get("/agents")
    assert resp.status_code == 200
    caps = resp.json()[0]["capabilities"]
    assert caps["cores"] == 8
    assert caps["cpu_model"] == "AMD EPYC 7763"
    assert caps["cpu_cores_physical"] == 4


async def test_ws_metrics_sample_buffered_not_persisted(ws_client, db_engine):
    """A METRICS_SAMPLE frame lands in the in-memory ring buffer and never the DB."""
    import asyncio

    from httpx import AsyncClient
    from httpx_ws import aconnect_ws
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.agent_registry import registry

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_metrics789"
    await _add_bootstrap(factory, token)

    sample = {"cpu_percent": 77.0, "memory_percent": 12.0, "sampled_at": "2026-06-05T00:00:00Z"}
    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(
                json.dumps(
                    {"type": "auth", "payload": {"token": token, "name": "m", "result_port": 8001}}
                )
            )
            raw = await asyncio.wait_for(ws.receive_text(), timeout=5.0)
            agent_id = uuid.UUID(json.loads(raw)["payload"]["agent_id"])

            await ws.send_text(json.dumps({"type": "metrics_sample", "payload": sample}))
            await asyncio.sleep(0.1)
            # Buffered while connected (lost on disconnect, so assert in-context).
            assert registry.recent_metrics().get(str(agent_id)) == [sample]

    async with factory() as db:
        agent = await db.get(Agent, agent_id)
        assert agent is not None
        assert agent.capabilities is None  # metrics never touch the capabilities column


async def test_ws_metrics_sample_refreshes_presence(ws_client, db_engine, monkeypatch):
    """A METRICS_SAMPLE advances last_ping_at so peer replicas keep seeing the
    agent connected. Regression: the agent never sends proactive HEARTBEATs (it
    only echoes server ones), so without refreshing presence on the metrics frame
    last_ping_at went stale after the TTL and cross-replica dispatch broke."""
    import asyncio

    from httpx import AsyncClient
    from httpx_ws import aconnect_ws
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.routers import agents_ws

    # Refresh on every metrics frame instead of throttling, so the test is fast.
    monkeypatch.setattr(agents_ws, "_PRESENCE_REFRESH_S", 0.0)

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_presence321"
    await _add_bootstrap(factory, token)

    sample = {"cpu_percent": 1.0, "memory_percent": 2.0, "sampled_at": "2026-06-05T00:00:00Z"}
    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(
                json.dumps(
                    {"type": "auth", "payload": {"token": token, "name": "p", "result_port": 8001}}
                )
            )
            raw = await asyncio.wait_for(ws.receive_text(), timeout=5.0)
            agent_id = uuid.UUID(json.loads(raw)["payload"]["agent_id"])

            async with factory() as db:
                before = (await db.get(Agent, agent_id)).last_ping_at
            await asyncio.sleep(0.01)
            await ws.send_text(json.dumps({"type": "metrics_sample", "payload": sample}))
            await asyncio.sleep(0.1)
            async with factory() as db:
                after = (await db.get(Agent, agent_id)).last_ping_at

    assert before is not None and after is not None
    assert after > before


async def test_ws_valid_bootstrap_exchange(ws_client, db_engine):
    import asyncio

    from httpx import AsyncClient
    from httpx_ws import aconnect_ws
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_wstest456"

    await _add_bootstrap(factory, token)

    received: dict = {}
    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(
                json.dumps(
                    {
                        "type": "auth",
                        "payload": {
                            "token": token,
                            "name": "ws-test-agent",
                            "result_port": 8001,
                        },
                    }
                )
            )
            raw = await asyncio.wait_for(ws.receive_text(), timeout=5.0)
            received.update(json.loads(raw))

    assert received.get("type") == "auth_ok"
    assert "agent_id" in received.get("payload", {})
    assert "session_token" in received.get("payload", {})

    # The advertised result port is persisted so the control plane can later fetch
    # result Parquet from the agent; the host is the backend's (tested below).
    agent_id = uuid.UUID(received["payload"]["agent_id"])
    async with factory() as db:
        agent = await db.get(Agent, agent_id)
        assert agent is not None
        assert agent.lifecycle == "running"
        assert agent.result_port == 8001


async def _connect_once(ws_client, payload: dict) -> dict:
    """Open the agent WS, send one auth frame, return the first server frame."""
    import asyncio

    from httpx import AsyncClient
    from httpx_ws import aconnect_ws

    received: dict = {}
    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(json.dumps({"type": "auth", "payload": payload}))
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=5.0)
                received.update(json.loads(raw))
            except TimeoutError, Exception:  # noqa: BLE001 - closed socket => no auth_ok
                pass
    return received


async def test_ws_session_reauth_rebinds_existing_agent(ws_client, db_engine):
    """Reconnecting with a session token rebinds the same row, not a new one."""
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.user import Credential

    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    # Pre-existing agent + its long-lived session credential (as if previously
    # registered), with stale result-server coordinates.
    session_token = "dh_sess_reauth123"
    async with factory() as db:
        agent = Agent(
            provider="null",
            lifecycle="running",
            name="reauth-agent",
            status="unavailable",
            result_host="1.1.1.1",
        )
        db.add(agent)
        await db.flush()
        agent_id = agent.id
        db.add(Credential(agent_id=agent_id, kind="agent_session", token=session_token))
        await db.commit()

    received = await _connect_once(
        ws_client, {"token": session_token, "name": "reauth-agent", "result_port": 9009}
    )

    assert received.get("type") == "auth_ok"
    assert received["payload"]["agent_id"] == str(agent_id)
    # Re-auth returns the same long-lived token, not a freshly minted one.
    assert received["payload"]["session_token"] == session_token

    async with factory() as db:
        # No orphan: still exactly one agent row, and the session cred survives.
        assert (await db.execute(select(func.count()).select_from(Agent))).scalar_one() == 1
        creds = (
            (await db.execute(select(Credential).where(Credential.kind == "agent_session")))
            .scalars()
            .all()
        )
        assert len(creds) == 1
        rebound = await db.get(Agent, agent_id)
        assert rebound is not None
        assert rebound.status == "unavailable"  # reset on disconnect in the finally block
        # Result-server coordinates refreshed from this connection.
        assert rebound.result_port == 9009
        assert rebound.result_host


@pytest.mark.parametrize("lifecycle", ["terminating", "terminated", "failed"])
async def test_ws_a_stopped_agent_cannot_reconnect(ws_client, db_engine, lifecycle):
    """Its instance can outlive the stop, and reconnecting would offer it to queries
    again."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.user import Credential

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        agent = Agent(provider="null", lifecycle=lifecycle, name="stopped", status="unavailable")
        db.add(agent)
        await db.flush()
        agent_id = agent.id
        db.add(Credential(agent_id=agent_id, kind="agent_session", token="dh_sess_stopped"))
        await db.commit()

    received = await _connect_once(ws_client, {"token": "dh_sess_stopped", "result_port": 8001})

    assert received.get("type") != "auth_ok"
    async with factory() as db:
        agent = await db.get(Agent, agent_id)
        assert (agent.lifecycle, agent.status) == (lifecycle, "unavailable")
        assert agent.result_port is None


async def test_ws_consumed_bootstrap_token_is_rejected(ws_client, db_engine):
    """A bootstrap token works once; a second use is rejected with no new row."""

    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_singleuse"
    await _add_bootstrap(factory, token)

    first = await _connect_once(ws_client, {"token": token, "result_port": 8001})
    assert first.get("type") == "auth_ok"

    # The bootstrap credential is consumed; reusing it must not register again.
    second = await _connect_once(ws_client, {"token": token, "result_port": 8001})
    assert second.get("type") != "auth_ok"

    async with factory() as db:
        assert (await db.execute(select(func.count()).select_from(Agent))).scalar_one() == 1


async def test_ws_expired_bootstrap_token_is_rejected(ws_client, db_engine):
    """An expired bootstrap token closes like an unknown one and registers nothing."""
    import asyncio
    from datetime import datetime, timedelta

    from httpx import AsyncClient
    from httpx_ws import WebSocketDisconnect, aconnect_ws
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.user import Credential

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_expired"
    async with factory() as db:
        db.add(
            Credential(
                kind="agent_bootstrap",
                token=token,
                expires_at=datetime.now(tz=UTC) - timedelta(minutes=1),
            )
        )
        await db.commit()

    close_code = None
    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(
                json.dumps({"type": "auth", "payload": {"token": token, "result_port": 8001}})
            )
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=5.0)
            except WebSocketDisconnect as exc:
                close_code = exc.code

    assert close_code == 1008
    async with factory() as db:
        assert (await db.execute(select(func.count()).select_from(Agent))).scalar_one() == 0
        kinds = (await db.execute(select(Credential.kind))).scalars().all()
        assert "agent_session" not in kinds


async def test_ws_bootstrap_token_bound_to_no_agent_is_rejected(ws_client, db_engine):
    """Every agent is provisioned, with a token minted for its own row. A token bound
    to no row is what an operator-run agent used to enroll with; it enrolls nothing."""
    import asyncio
    from datetime import datetime, timedelta

    from httpx_ws import WebSocketDisconnect, aconnect_ws
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.user import Credential

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_unbound"
    async with factory() as db:
        db.add(
            Credential(
                kind="agent_bootstrap",
                token=token,
                expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
            )
        )
        await db.commit()

    close_code = None
    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(
                json.dumps(
                    {"type": "auth", "payload": {"token": token, "name": "mine", "result_port": 1}}
                )
            )
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=5.0)
            except WebSocketDisconnect as exc:
                close_code = exc.code

    assert close_code == 1008
    async with factory() as db:
        assert (await db.execute(select(func.count()).select_from(Agent))).scalar_one() == 0
        kinds = (await db.execute(select(Credential.kind))).scalars().all()
        assert kinds == ["agent_bootstrap"]


async def test_ws_multiple_reconnects_keep_one_row(ws_client, db_engine):
    """Bootstrap once, then reconnect repeatedly with the session token."""

    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    boot = "dh_boot_multi"
    await _add_bootstrap(factory, boot)

    first = await _connect_once(ws_client, {"token": boot, "result_port": 8001})
    session_token = first["payload"]["session_token"]

    for _ in range(3):
        again = await _connect_once(ws_client, {"token": session_token, "result_port": 8001})
        assert again.get("type") == "auth_ok"

    async with factory() as db:
        assert (await db.execute(select(func.count()).select_from(Agent))).scalar_one() == 1


async def _add_bootstrap(factory, token: str) -> uuid.UUID:
    """A provisioned row and the bootstrap token minted for it."""
    return await _add_elastic_agent(factory, token, instance_id=f"dh-agent-{token[-12:]}")


async def _registered_address(
    ws_client, db_engine, *, payload: dict, headers: dict | None = None
) -> tuple[str | None, int | None]:
    """Register an agent with ``payload`` and return the result address stored for it."""
    import asyncio

    from httpx_ws import aconnect_ws
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = f"dh_boot_{uuid.uuid4().hex}"
    await _add_bootstrap(factory, token)
    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c, headers=headers or {}) as ws:
            await ws.send_text(json.dumps({"type": "auth", "payload": {"token": token, **payload}}))
            ok = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=5.0))
    assert ok["type"] == "auth_ok"
    async with factory() as db:
        agent = await db.get(Agent, uuid.UUID(ok["payload"]["agent_id"]))
        return agent.result_host, agent.result_port


async def test_ws_stores_an_allowed_advertised_host(ws_client, db_engine, monkeypatch):
    from api.config import settings

    monkeypatch.setattr(settings, "agent_result_host_allowlist", ["agent-7.internal"])
    host, port = await _registered_address(
        ws_client, db_engine, payload={"result_host": "Agent-7.internal", "result_port": 8001}
    )
    assert (host, port) == ("Agent-7.internal", 8001)


@pytest.mark.parametrize(
    "advertised",
    [
        "agent.example/path",
        "agent.example?x=1",
        "agent.example#x",
        "user@agent.example",
        "agent.example:9000",
        "http://agent.example",
        "agent example",
        "agent.example",
    ],
)
async def test_ws_ignores_an_advertised_host_that_is_not_allowed(
    ws_client, db_engine, advertised, monkeypatch
):
    """The API sends requests to the address it stores, so a host the operator has not
    listed is ignored, and the backend's address is stored instead."""
    from api.services.compute.backends import get_backend

    async def _address(instance_id):
        return "10.42.3.9"

    monkeypatch.setattr(get_backend("null"), "address", _address)
    host, _ = await _registered_address(
        ws_client, db_engine, payload={"result_host": advertised, "result_port": 8001}
    )
    assert host == "10.42.3.9"


@pytest.mark.parametrize("port", [0, 65536, "not-a-port", True])
async def test_ws_ignores_an_advertised_port_that_is_not_a_port(ws_client, db_engine, port):
    _, stored = await _registered_address(ws_client, db_engine, payload={"result_port": port})
    assert stored is None


async def test_ws_never_stores_the_socket_peer_or_a_proxy_hop(ws_client, db_engine, monkeypatch):
    """The socket may arrive through a NAT gateway or a load balancer, so neither the
    peer nor a trusted ``X-Forwarded-For`` hop is where the result server is. With no
    backend address the host stays unset, and is resolved when first needed."""
    from api.config import settings

    monkeypatch.setattr(settings, "trusted_proxy_ingress", True)
    host, _ = await _registered_address(
        ws_client,
        db_engine,
        payload={"result_port": 8001},
        headers={"X-Forwarded-For": "10.1.1.1, 10.9.9.9"},
    )
    assert host is None


async def test_ws_frame_error_does_not_break_next_frame(ws_client, db_engine):
    """A frame whose handling raises is logged and skipped; the per-frame session
    is fresh, so the next frame on the same socket is still processed."""
    import asyncio

    from httpx import AsyncClient
    from httpx_ws import aconnect_ws
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_frameerr"
    await _add_bootstrap(factory, token)

    caps = {"duckdb_version": "1.5.2", "memory_limit_gb": 6.0}
    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(
                json.dumps({"type": "auth", "payload": {"token": token, "result_port": 8001}})
            )
            raw = await asyncio.wait_for(ws.receive_text(), timeout=5.0)
            agent_id = uuid.UUID(json.loads(raw)["payload"]["agent_id"])

            # A QUERY_DONE frame with no query_id raises KeyError inside the
            # handler; under the old shared-session design this disconnected the
            # agent and the next frame was never processed.
            await ws.send_text(json.dumps({"type": "query_done", "payload": {"status": "done"}}))
            # A valid AGENT_STATUS frame must still land after the bad frame.
            await ws.send_text(json.dumps({"type": "agent_status", "payload": caps}))
            await asyncio.sleep(0.2)

    async with factory() as db:
        agent = await db.get(Agent, agent_id)
        assert agent is not None
        # The capabilities write proves the loop survived the failed frame.
        assert agent.capabilities == caps


async def _dispatch_to(factory, query_id, auth_ok: str) -> None:
    """Bind the row to the agent that just authenticated, as dispatch does."""
    import uuid

    import sqlalchemy as sa

    from api.models.query import Query

    agent_id = uuid.UUID(json.loads(auth_ok)["payload"]["agent_id"])
    async with factory() as db:
        await db.execute(sa.update(Query).where(Query.id == query_id).values(agent_id=agent_id))
        await db.commit()


async def test_ws_query_done_visible_to_separate_session(ws_client, db_engine):
    """QUERY_DONE applied in the handler's per-frame session is committed and so
    visible to a separate session (the run_sync_query poll contract)."""
    import asyncio

    from httpx import AsyncClient
    from httpx_ws import aconnect_ws
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.query import Query
    from api.models.user import User
    from api.models.workspace import Workspace
    from api.services.auth import hash_password

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_qdone"
    await _add_bootstrap(factory, token)

    async with factory() as db:
        user = User(
            email="qd@test.local", password_hash=hash_password("pw"), name="QD", role="user"
        )
        db.add(user)
        await db.flush()
        ws_row = Workspace(slug="qd-ws", name="QD WS")
        db.add(ws_row)
        await db.flush()
        query = Query(workspace_id=ws_row.id, sql="SELECT 1", status="running")
        db.add(query)
        await db.commit()
        query_id = query.id

    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(
                json.dumps({"type": "auth", "payload": {"token": token, "result_port": 8001}})
            )
            await _dispatch_to(factory, query_id, await asyncio.wait_for(ws.receive_text(), 5.0))

            await ws.send_text(
                json.dumps(
                    {
                        "type": "query_done",
                        "payload": {
                            "query_id": str(query_id),
                            "status": "done",
                            "row_count": 7,
                            "duration_ms": 123,
                        },
                    }
                )
            )
            await asyncio.sleep(0.2)
            # Read in a fresh session while the socket is still open: the terminal
            # status must already be committed and visible cross-session.
            async with factory() as db:
                done = await db.get(Query, query_id)
                assert done is not None
                assert done.status == "done"
                assert done.row_count == 7
                assert done.duration_ms == 123


async def test_ws_ack_and_progress_are_visible_to_separate_session(ws_client, db_engine):
    """STATEMENT_ACK and QUERY_PROGRESS run outside a transaction: each takes effect
    for every other session as it is applied, with nothing left to commit."""
    import asyncio

    from httpx import AsyncClient
    from httpx_ws import aconnect_ws
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.query import Query
    from api.models.workspace import Workspace

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_ackprog"
    await _add_bootstrap(factory, token)

    async with factory() as db:
        ws_row = Workspace(slug="ap-ws", name="AP WS")
        db.add(ws_row)
        await db.flush()
        query = Query(workspace_id=ws_row.id, sql="SELECT 1", status="queued", origin="session")
        db.add(query)
        await db.commit()
        query_id = query.id

    async def read() -> Query:
        async with factory() as db:
            return await db.get(Query, query_id)

    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(
                json.dumps({"type": "auth", "payload": {"token": token, "result_port": 8001}})
            )
            await _dispatch_to(factory, query_id, await asyncio.wait_for(ws.receive_text(), 5.0))

            payload = {"query_id": str(query_id)}
            await ws.send_text(json.dumps({"type": "statement_ack", "payload": payload}))
            await asyncio.sleep(0.2)
            acked = await read()
            assert (acked.status, acked.running_at) == ("running", None)

            await ws.send_text(json.dumps({"type": "query_progress", "payload": payload}))
            await asyncio.sleep(0.2)
            assert (await read()).running_at is not None


async def test_ws_bootstrap_rebinds_precreated_elastic_agent(ws_client, db_engine):
    """An elastic bootstrap token (bound to a pre-created row) rebinds that row on
    dial-home — provisioning -> running — instead of minting a second agent."""
    from datetime import datetime, timedelta

    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.user import Credential

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_elastic789"

    async with factory() as db:
        agent = Agent(
            name="elastic-precreated",
            status="unavailable",
            provider="null",
            lifecycle="provisioning",
            pool_key="object_store",
            instance_id="dh-agent-precreated",
            provisioned_at=datetime.now(tz=UTC),
        )
        db.add(agent)
        await db.flush()
        agent_id = agent.id
        db.add(
            Credential(
                user_id=None,
                agent_id=agent_id,
                kind="agent_bootstrap",
                token=token,
                expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
            )
        )
        await db.commit()

    received = await _connect_once(
        ws_client, {"token": token, "name": "elastic", "result_port": 8020}
    )

    assert received.get("type") == "auth_ok"
    # Rebinds the pre-created row, not a new one.
    assert received["payload"]["agent_id"] == str(agent_id)
    async with factory() as db:
        assert (await db.execute(select(func.count()).select_from(Agent))).scalar_one() == 1
        rebound = await db.get(Agent, agent_id)
        # lifecycle flips provisioning -> running on dial-home (and survives the
        # subsequent disconnect, which only clears socket presence, not lifecycle).
        assert rebound.lifecycle == "running"
        assert rebound.result_port == 8020
        # The idle clock starts at registration so a fresh agent gets a full idle
        # window even if it never runs work (not reaped against provisioned_at).
        assert rebound.last_active_at is not None


async def _add_elastic_agent(factory, token: str, *, instance_id: str):
    """A pre-created elastic row plus the bootstrap credential bound to it, as
    compute.service leaves things after provisioning."""
    from datetime import datetime, timedelta

    from api.models.user import Credential

    async with factory() as db:
        agent = Agent(
            name="elastic-vnet",
            status="unavailable",
            provider="null",
            lifecycle="provisioning",
            instance_id=instance_id,
            provisioned_at=datetime.now(tz=UTC),
        )
        db.add(agent)
        await db.flush()
        agent_id = agent.id
        db.add(
            Credential(
                user_id=None,
                agent_id=agent_id,
                kind="agent_bootstrap",
                token=token,
                expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
            )
        )
        await db.commit()
    return agent_id


async def test_ws_elastic_result_host_comes_from_the_backend(ws_client, db_engine, monkeypatch):
    """A subnet-injected agent cannot report its own address, and its socket reaches the
    control plane through a NAT gateway, so the peer address is the gateway's. The
    backend-reported address must win -- storing the peer would send result fetches to
    the gateway and fail confusingly."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.compute.backends import get_backend

    async def _address(instance_id):
        return "10.42.3.9"

    monkeypatch.setattr(get_backend("null"), "address", _address)

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    agent_id = await _add_elastic_agent(factory, "dh_boot_vnet1", instance_id="dh-agent-vnet1")

    received = await _connect_once(ws_client, {"token": "dh_boot_vnet1", "result_port": 8001})
    assert received.get("type") == "auth_ok"

    async with factory() as db:
        agent = await db.get(Agent, agent_id)
        assert agent.result_host == "10.42.3.9"
        assert agent.result_port == 8001


async def test_ws_elastic_result_host_left_unset_when_backend_cannot_answer(
    ws_client, db_engine, monkeypatch
):
    """The address is assigned after the instance is created, so ARM may not report it
    by the time the agent dials home -- seen against a real deployment. Falling back to
    the socket peer would store the NAT gateway's address, and every result fetch would
    hang until it timed out. Unset fails fast and is resolved on first use instead."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.compute.backends import get_backend

    async def _no_address(instance_id):
        return None

    monkeypatch.setattr(get_backend("null"), "address", _no_address)

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    agent_id = await _add_elastic_agent(factory, "dh_boot_vnet3", instance_id="dh-agent-vnet3")

    received = await _connect_once(ws_client, {"token": "dh_boot_vnet3", "result_port": 8001})
    assert received.get("type") == "auth_ok"

    async with factory() as db:
        agent = await db.get(Agent, agent_id)
        assert agent.result_host is None
        assert agent.result_port == 8001


async def test_ws_advertised_result_host_wins_over_the_backend(ws_client, db_engine, monkeypatch):
    """An address the operator allowed is preferred: the setting exists for deployments
    where the operator knows better than the cloud metadata."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.config import settings
    from api.services.compute.backends import get_backend

    monkeypatch.setattr(settings, "agent_result_host_allowlist", ["agent.example.internal"])

    async def _address(instance_id):
        return "10.42.3.9"

    monkeypatch.setattr(get_backend("null"), "address", _address)

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    agent_id = await _add_elastic_agent(factory, "dh_boot_vnet2", instance_id="dh-agent-vnet2")

    received = await _connect_once(
        ws_client,
        {"token": "dh_boot_vnet2", "result_port": 8001, "result_host": "agent.example.internal"},
    )
    assert received.get("type") == "auth_ok"

    async with factory() as db:
        agent = await db.get(Agent, agent_id)
        assert agent.result_host == "agent.example.internal"


async def test_ws_restart_replaces_the_session_credential(ws_client, db_engine, monkeypatch):
    """Restarting an elastic agent reuses its row and enrols again with a fresh bootstrap
    token. Each enrolment mints a session credential, so without replacing the previous
    one the row ends up with two -- and services/query.agent_session_token expects at
    most one, so the next result fetch fails with MultipleResultsFound. Seen after
    restarting a real agent."""
    from datetime import datetime, timedelta

    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.user import Credential
    from api.services.compute.backends import get_backend

    async def _address(instance_id):
        return "10.42.3.9"

    monkeypatch.setattr(get_backend("null"), "address", _address)

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    agent_id = await _add_elastic_agent(factory, "dh_boot_restart1", instance_id="dh-agent-restart")

    first = await _connect_once(ws_client, {"token": "dh_boot_restart1", "result_port": 8001})
    assert first.get("type") == "auth_ok"

    # A restart: same row, a second bootstrap token.
    async with factory() as db:
        db.add(
            Credential(
                user_id=None,
                agent_id=agent_id,
                kind="agent_bootstrap",
                token="dh_boot_restart2",
                expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
            )
        )
        await db.commit()

    second = await _connect_once(ws_client, {"token": "dh_boot_restart2", "result_port": 8001})
    assert second.get("type") == "auth_ok"
    assert second["payload"]["session_token"] != first["payload"]["session_token"]

    async with factory() as db:
        count = (
            await db.execute(
                select(func.count())
                .select_from(Credential)
                .where(Credential.agent_id == agent_id, Credential.kind == "agent_session")
            )
        ).scalar_one()
        assert count == 1


async def test_ws_reconnect_keeps_a_known_result_host(ws_client, db_engine, monkeypatch):
    """resolve_result_host returns None on any transient cloud error, so a reconnect that
    wrote it unconditionally would blank an address that was already correct and break
    result fetches until something resolved it again."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.user import Credential
    from api.services.compute.backends import get_backend

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        agent = Agent(
            name="elastic-reconnect",
            status="healthy",
            provider="null",
            lifecycle="running",
            instance_id="dh-agent-reconn",
            result_host="10.42.3.50",
            result_port=8001,
        )
        db.add(agent)
        await db.flush()
        agent_id = agent.id
        db.add(
            Credential(
                user_id=None,
                agent_id=agent_id,
                kind="agent_session",
                token="dh_sess_reconn",
                expires_at=None,
            )
        )
        await db.commit()

    async def _unavailable(instance_id):
        return None

    monkeypatch.setattr(get_backend("null"), "address", _unavailable)

    received = await _connect_once(ws_client, {"token": "dh_sess_reconn", "result_port": 8001})
    assert received.get("type") == "auth_ok"

    async with factory() as db:
        assert (await db.get(Agent, agent_id)).result_host == "10.42.3.50"


async def test_late_dial_home_does_not_revive_a_failed_agent(ws_client, db_engine):
    """A row the reaper already gave up on must stay dead.

    The reaper fails a row that misses its provisioning deadline and terminates
    the instance behind it. A slow container that dials home afterwards still
    holds a valid bootstrap token, and registration updates the row
    unconditionally — flipping it back to running/healthy while nothing is
    running. The agent picker then offers an agent that does not exist, and a
    query dispatched to it hangs until the leak sweep fails the row again.
    """
    from datetime import datetime, timedelta

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.user import Credential

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_late_arrival"
    async with factory() as db:
        agent = Agent(
            name="reaped",
            status="unavailable",
            provider="null",
            lifecycle="failed",
            pool_key="object_store",
            instance_id="dh-already-gone",
            provisioned_at=datetime.now(tz=UTC) - timedelta(hours=1),
            terminated_at=datetime.now(tz=UTC),
        )
        db.add(agent)
        await db.flush()
        db.add(
            Credential(
                agent_id=agent.id,
                kind="agent_bootstrap",
                token=token,
                expires_at=datetime.now(tz=UTC) + timedelta(hours=24),
            )
        )
        await db.commit()
        aid = agent.id

    await _connect_once(ws_client, {"token": token, "result_port": 8001})

    async with factory() as db:
        row = await db.get(Agent, aid)
        assert row.lifecycle == "failed", "a failed row was revived by a late dial-home"
        assert row.status == "unavailable"
        # The token is single-use either way; it must not survive the attempt.
        left = (
            (await db.execute(select(Credential).where(Credential.agent_id == aid))).scalars().all()
        )
        assert left == []


# ── Registration and the agent's first report ────────────────────────────────


async def _connect_and_report(ws_client, token: str, status: dict | None, *, on_auth=None):
    """Authenticate, optionally run ``on_auth`` before reporting, then send one
    AGENT_STATUS and give the server a moment to act on it."""
    import asyncio

    from httpx_ws import aconnect_ws

    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(json.dumps({"type": "auth", "payload": {"token": token}}))
            await asyncio.wait_for(ws.receive_text(), timeout=5.0)
            await asyncio.sleep(0.1)
            if on_auth is not None:
                await on_auth()
            if status is not None:
                await ws.send_text(json.dumps({"type": "agent_status", "payload": status}))
                await asyncio.sleep(0.3)


async def _precreated_elastic(db_engine, token: str, **fields) -> uuid.UUID:
    from datetime import datetime, timedelta

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.user import Credential

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        agent = Agent(
            name="elastic",
            status="unavailable",
            provider="null",
            lifecycle="provisioning",
            instance_id=f"dh-agent-{token}",
            provisioned_at=datetime.now(tz=UTC),
            requested_runtime_id="1.5",
            **fields,
        )
        db.add(agent)
        await db.flush()
        db.add(
            Credential(
                agent_id=agent.id,
                kind="agent_bootstrap",
                token=token,
                expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
            )
        )
        await db.commit()
        return agent.id


_STATUS_1_5 = {
    "duckdb_version": "1.5.5 (with duckdb 1.5.5)",
    "engine_version": "v1.5.5",
    "runtime_id": "1.5",
    "extensions": ["httpfs", "iceberg"],
    "memory_limit_gb": 4.0,
    "cores": 2,
}


async def test_parked_work_binds_only_once_the_agent_has_reported(
    ws_client, db_engine, monkeypatch
):
    """Binding at auth_ok judged an agent by capabilities it had not reported yet —
    NULL, or the previous instance's after a restart — so every check passed or
    failed on nothing. The binders now wait for the agent's first AGENT_STATUS."""
    from api.services.compute import service as compute_service

    seen: list = []

    async def spy(db, agent):
        seen.append(agent.capabilities)
        return 0

    for name in ("bind_pending_sessions", "bind_queued_work", "bind_targeted_work"):
        monkeypatch.setattr(compute_service, name, spy)
    monkeypatch.setattr(compute_service, "bind_scheduled_work", spy)
    await _precreated_elastic(db_engine, "dh_boot_order1", pool_key="object_store")

    async def nothing_bound_yet():
        assert seen == []

    await _connect_and_report(ws_client, "dh_boot_order1", _STATUS_1_5, on_auth=nothing_bound_yet)

    assert len(seen) == 4
    assert all(caps["runtime_id"] == "1.5" for caps in seen)


async def test_a_pool_agent_on_the_wrong_runtime_is_terminated(ws_client, db_engine, monkeypatch):
    """It would hold the pool's only slot while being refused every piece of work."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.compute import service as compute_service

    bound: list = []

    async def spy(db, agent):
        bound.append(agent.id)
        return 0

    monkeypatch.setattr(compute_service, "bind_queued_work", spy)
    agent_id = await _precreated_elastic(db_engine, "dh_boot_wrong1", pool_key="object_store")
    wrong = {**_STATUS_1_5, "runtime_id": "9.9", "engine_version": "v9.9.0"}

    await _connect_and_report(ws_client, "dh_boot_wrong1", wrong)

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        agent = await db.get(Agent, agent_id)
        assert agent.lifecycle == "terminated"
    assert bound == []


async def test_a_reconnect_forgets_the_previous_report(ws_client, db_engine):
    """An agent can come back on a new image; until it reports again nothing is
    routed on what it said last time."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.user import Credential

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        agent = Agent(
            provider="null",
            lifecycle="running",
            name="reimaged",
            status="unavailable",
            capabilities=_STATUS_1_5,
        )
        db.add(agent)
        await db.flush()
        agent_id = agent.id
        db.add(Credential(agent_id=agent_id, kind="agent_session", token="dh_sess_forget"))
        await db.commit()

    async def cleared():
        async with factory() as db:
            assert (await db.get(Agent, agent_id)).capabilities is None

    await _connect_and_report(ws_client, "dh_sess_forget", None, on_auth=cleared)


async def _seed_session_agent(factory, token: str, **agent_kwargs) -> uuid.UUID:
    from api.models.user import Credential

    agent_kwargs.setdefault("provider", "null")
    agent_kwargs.setdefault("lifecycle", "running")
    async with factory() as db:
        agent = Agent(name="trail-agent", status="unavailable", **agent_kwargs)
        db.add(agent)
        await db.flush()
        db.add(Credential(agent_id=agent.id, kind="agent_session", token=token))
        await db.commit()
        return agent.id


async def _trail(factory, agent_id) -> list[tuple[str, str | None]]:
    from sqlalchemy import select

    from api.models.agent import AgentLifecycleEvent

    async with factory() as db:
        rows = (
            (
                await db.execute(
                    select(AgentLifecycleEvent)
                    .where(AgentLifecycleEvent.agent_id == agent_id)
                    .order_by(AgentLifecycleEvent.at)
                )
            )
            .scalars()
            .all()
        )
    return [(r.event, r.reason) for r in rows]


async def test_ws_reconnect_closes_a_run_its_crashed_replica_left_open(ws_client, db_engine):
    """A replica that died with the socket never wrote 'disconnected'. The next
    connect closes that run at its old watermark instead of bridging the outage."""
    from datetime import datetime, timedelta

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.agent_telemetry import record_lifecycle_event

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    long_ago = datetime.now(tz=UTC) - timedelta(hours=3)
    agent_id = await _seed_session_agent(factory, "dh_sess_trail", last_ping_at=long_ago)
    async with factory() as db:
        record_lifecycle_event(db, agent_id, "connected", at=long_ago - timedelta(hours=1))
        await db.commit()

    received = await _connect_once(ws_client, {"token": "dh_sess_trail", "result_port": 8001})
    assert received.get("type") == "auth_ok"

    assert await _trail(factory, agent_id) == [
        ("connected", None),
        ("disconnected", "presence_lost"),
        ("connected", None),
        ("disconnected", None),
    ]


async def test_ws_superseded_socket_teardown_leaves_the_newer_socket_alone(ws_client, db_engine):
    """A fast reconnect registers the new socket before the old one's handler
    finishes; the old teardown must not unregister, release or record anything."""
    import asyncio

    from httpx import AsyncClient
    from httpx_ws import aconnect_ws
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.agent_registry import registry

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    agent_id = await _seed_session_agent(factory, "dh_sess_superseded")
    newer = object()
    try:
        async with AsyncClient(transport=ws_client, base_url="http://test") as c:
            async with aconnect_ws("http://test/agents/connect", c) as ws:
                await ws.send_text(
                    json.dumps(
                        {
                            "type": "auth",
                            "payload": {"token": "dh_sess_superseded", "result_port": 8001},
                        }
                    )
                )
                await asyncio.wait_for(ws.receive_text(), timeout=5.0)
                registry.register(agent_id, newer)  # type: ignore[arg-type]

        assert registry.get(agent_id) is newer
        assert await _trail(factory, agent_id) == [("connected", None)]
        async with factory() as db:
            assert (await db.get(Agent, agent_id)).status == "healthy"
    finally:
        registry.unregister(agent_id)


async def test_ws_catalog_request_is_answered_on_the_same_socket(ws_client, db_engine):
    """An agent asking for a catalog its running statement needs gets the attach
    descriptor back on its own socket (on-demand attach)."""
    import asyncio

    from conftest import seed_workspace
    from httpx_ws import aconnect_ws
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.query import Query

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_catreq"
    await _add_bootstrap(factory, token)
    async with factory() as db:
        user = User(
            email="cr@test.local", password_hash=hash_password("pw"), name="CR", role="user"
        )
        db.add(user)
        await db.commit()
        ws_row, catalog = await seed_workspace(db, user_id=user.id, slug="cr-ws")

    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(
                json.dumps({"type": "auth", "payload": {"token": token, "result_port": 8001}})
            )
            auth_ok = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=5.0))
            agent_id = uuid.UUID(auth_ok["payload"]["agent_id"])
            # Let the handler finish its post-auth writes: SQLite takes one writer.
            await asyncio.sleep(0.2)
            async with factory() as db:
                query = Query(
                    workspace_id=ws_row.id, agent_id=agent_id, sql="SELECT 1", status="running"
                )
                db.add(query)
                await db.commit()

            await ws.send_text(
                json.dumps(
                    {
                        "type": "catalog_request",
                        "payload": {
                            "request_id": "r1",
                            "query_id": str(query.id),
                            "catalog": catalog.slug,
                        },
                    }
                )
            )
            answer = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=5.0))

    assert answer["type"] == "catalog_response"
    assert answer["payload"]["request_id"] == "r1"
    assert answer["payload"]["catalog"]["slug"] == catalog.slug


async def test_ws_query_done_for_another_agents_query_changes_nothing(ws_client, db_engine):
    """The socket's own agent is what a frame is checked against, not the payload."""
    import asyncio

    from httpx import AsyncClient
    from httpx_ws import aconnect_ws
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.models.agent import Agent
    from api.models.query import Query
    from api.models.workspace import Workspace

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    token = "dh_boot_foreign"
    await _add_bootstrap(factory, token)
    async with factory() as db:
        ws_row = Workspace(slug="fq-ws", name="FQ WS")
        other = Agent(provider="null", lifecycle="running", name="other", status="healthy")
        db.add_all([ws_row, other])
        await db.flush()
        query = Query(workspace_id=ws_row.id, agent_id=other.id, sql="SELECT 1", status="running")
        db.add(query)
        await db.commit()
        query_id = query.id

    async with AsyncClient(transport=ws_client, base_url="http://test") as c:
        async with aconnect_ws("http://test/agents/connect", c) as ws:
            await ws.send_text(
                json.dumps({"type": "auth", "payload": {"token": token, "result_port": 8001}})
            )
            await asyncio.wait_for(ws.receive_text(), timeout=5.0)
            await ws.send_text(
                json.dumps(
                    {
                        "type": "query_done",
                        "payload": {"query_id": str(query_id), "status": "done", "row_count": 7},
                    }
                )
            )
            await asyncio.sleep(0.2)
            async with factory() as db:
                row = await db.get(Query, query_id)
                assert (row.status, row.row_count) == ("running", None)
