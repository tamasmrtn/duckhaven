import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from conftest import seed_workspace
from httpx import AsyncClient

from api.config import settings
from api.models.agent import Agent
from api.models.agent_grant import AgentGrant
from api.models.query import Query
from api.models.sql_session import SqlSession
from api.models.user import User
from api.models.workspace import WorkspaceMember
from api.services.agent_registry import registry
from api.services.auth import hash_password
from api.services.sql_sessions import service as session_service
from api.services.sql_sessions.client_info import parse_user_agent
from duckhaven_shared.protocol import Frame, FrameType
from duckhaven_shared.runtimes import DEFAULT_RUNTIME_ID


class MockWebSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(text)


@pytest_asyncio.fixture
async def user(db_session):
    u = User(email="s@sessions.local", password_hash=hash_password("pw"), name="Sess", role="user")
    db_session.add(u)
    await db_session.commit()
    await db_session.refresh(u)
    return u


@pytest_asyncio.fixture
async def authed_client(client: AsyncClient, user: User):
    await client.post("/auth/login", json={"email": "s@sessions.local", "password": "pw"})
    return client


@pytest_asyncio.fixture
async def workspace(db_session, user: User):
    ws, _catalog = await seed_workspace(db_session, user_id=user.id)
    return ws


@pytest_asyncio.fixture
async def agent(db_session):
    a = Agent(
        provider="null",
        lifecycle="running",
        name="sess-agent",
        status="healthy",
        capabilities={"duckdb_version": "1.5.5", "extensions": ["httpfs"]},
    )
    db_session.add(a)
    await db_session.commit()
    await db_session.refresh(a)
    return a


@pytest_asyncio.fixture
async def connected_agent(agent: Agent):
    registry.register(agent.id, MockWebSocket())  # type: ignore[arg-type]
    yield agent
    registry.unregister(agent.id)


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "sql_sessions_enabled", True)
    # No completion wait by default. These tests dispatch through a `fake_exec` that
    # never moves the row off `queued`, so the real default would make every one of
    # them sit out the full budget. The wait's own behaviour is covered explicitly by
    # the tests that set it, and end to end by test_service.py's await_query_done set.
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 0.0)


async def _open_session_row(db, workspace, agent, user, *, status="open") -> SqlSession:
    s = SqlSession(
        workspace_id=workspace.id,
        agent_id=agent.id,
        user_id=user.id,
        status=status,
        active_catalog="test_ws",
        staging_uri="/tmp/test/_staging/x/",
    )
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return s


async def test_disabled_by_default_returns_404(authed_client, workspace):
    resp = await authed_client.post(f"/workspaces/{workspace.slug}/sql/sessions", json={})
    assert resp.status_code == 404


async def test_open_session_success(
    authed_client, workspace, connected_agent, enabled, monkeypatch
):
    async def fake_dispatch(db, session, catalogs):
        session.status = "open"
        await db.commit()
        return True

    monkeypatch.setattr(session_service, "dispatch_open_session", fake_dispatch)

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"agent_id": str(connected_agent.id)}
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "open"
    assert body["staging_uri"].endswith("/")
    assert body["agent_id"] == str(connected_agent.id)


async def test_open_session_timeout_marks_failed_and_dispatches_close(
    authed_client, db_session, workspace, connected_agent, enabled, monkeypatch
):
    # Dispatch succeeds but the agent never acks: the open must time out (504), CAS
    # the row to failed/open_timeout, and dispatch a close to reclaim any held slot.
    async def fake_open(db, session, catalogs):
        return True

    closed: list = []

    async def fake_close(db, agent_id, session_id):
        closed.append((agent_id, session_id))
        return True

    monkeypatch.setattr(session_service, "dispatch_open_session", fake_open)
    monkeypatch.setattr(session_service, "dispatch_close_session", fake_close)
    monkeypatch.setattr(settings, "sql_session_open_timeout_s", 0.05)

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"agent_id": str(connected_agent.id)}
    )
    assert resp.status_code == 504, resp.text
    assert len(closed) == 1
    sess = await db_session.get(SqlSession, closed[0][1])
    assert sess.status == "failed"
    assert sess.error == "open_timeout"


async def test_open_session_timeout_does_not_clobber_late_open(
    authed_client, db_session, workspace, connected_agent, enabled, monkeypatch
):
    # The agent wins the race: the row flips to open between our last poll and the
    # timeout CAS. The compare-and-set must not overwrite it — return the open row.
    import sqlalchemy as sa

    from api.services.sql_sessions import service as svc

    async def fake_await(db, session, timeout_s, poll_interval_s=0.1):
        # Flip the DB row open without touching the in-memory ORM object (still
        # "opening"), so the endpoint reaches the opening-timeout CAS branch.
        await db.execute(
            sa.update(SqlSession)
            .where(SqlSession.id == session.id)
            .values(status="open")
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        return session

    closed: list = []

    async def fake_open(db, session, catalogs):
        return True

    async def fake_close(db, agent_id, session_id):
        closed.append((agent_id, session_id))
        return True

    monkeypatch.setattr(session_service, "dispatch_open_session", fake_open)
    monkeypatch.setattr(session_service, "dispatch_close_session", fake_close)
    monkeypatch.setattr(svc, "await_session_open", fake_await)

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"agent_id": str(connected_agent.id)}
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "open"
    # No spurious close was dispatched for a session the agent legitimately opened.
    assert closed == []


async def test_open_session_agent_not_connected(authed_client, workspace, agent, enabled):
    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"agent_id": str(agent.id)}
    )
    assert resp.status_code == 503


async def test_statement_policy_rejection(
    authed_client, db_session, workspace, agent, user, enabled
):
    session = await _open_session_row(db_session, workspace, agent, user)
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "INSTALL httpfs"}
    )
    assert resp.status_code == 422
    assert resp.json()["error"] == "statement_not_allowed"


async def test_truncate_statement_is_accepted(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """dbt's seed reset emits `TRUNCATE TABLE`; the policy used to reject it as an
    unknown statement type even though the one-shot path already allowed it."""
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "TRUNCATE TABLE analytics.seed_countries"},
    )
    assert resp.status_code == 202, resp.text


@pytest.mark.parametrize(
    "sql",
    [
        "DESCRIBE analytics.events",
        # The subquery form dlt and dbt emit for column metadata.
        "SELECT column_name, column_type FROM (DESCRIBE analytics.events)",
        "SHOW TABLES",
        "SHOW ALL TABLES",
        "SUMMARIZE analytics.events",
        "PRAGMA table_info('analytics.events')",
        "PRAGMA database_list",
        "PRAGMA version",
    ],
)
async def test_introspection_statements_are_accepted(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch, sql
):
    """Relation introspection is how every client discovers schemas and columns.

    These already passed the one-shot `/queries` allowlist and the agent already
    materializes them, but the session policy rejected them as unknown statement
    types — so dbt and dlt, which live on the session path, could not introspect
    at all. `information_schema.columns` cannot substitute: it does not work for
    attached Iceberg relations (see docs/reference/sql-support.md).
    """
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)

    resp = await authed_client.post(f"/sql/sessions/{session.id}/statements", json={"sql": sql})
    assert resp.status_code == 202, resp.text


@pytest.mark.parametrize(
    "sql",
    [
        # PRAGMA is also DuckDB's spelling of SET; the sandbox-widening ones must
        # stay rejected even though the row-returning ones are now admitted.
        "PRAGMA memory_limit = '8GB'",
        "PRAGMA enable_external_access = true",
        "PRAGMA disable_verification",
        # Only the argument-less SHOW forms are admitted.
        "SHOW DATABASES",
    ],
)
async def test_sandbox_widening_pragmas_stay_rejected(
    authed_client, db_session, workspace, agent, user, enabled, sql
):
    session = await _open_session_row(db_session, workspace, agent, user)
    resp = await authed_client.post(f"/sql/sessions/{session.id}/statements", json={"sql": sql})
    assert resp.status_code == 422
    assert resp.json()["error"] == "statement_not_allowed"


async def test_truncate_database_is_rejected(
    authed_client, db_session, workspace, agent, user, enabled
):
    session = await _open_session_row(db_session, workspace, agent, user)
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "TRUNCATE DATABASE d"}
    )
    assert resp.status_code == 422
    assert resp.json()["error"] == "statement_not_allowed"


async def test_statement_on_non_open_session_conflicts(
    authed_client, db_session, workspace, agent, user, enabled
):
    session = await _open_session_row(db_session, workspace, agent, user, status="opening")
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"}
    )
    assert resp.status_code == 409


async def test_statement_success_creates_session_query(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"}
    )
    assert resp.status_code == 202, resp.text
    query = await db_session.get(Query, uuid.UUID(resp.json()["id"]))
    assert query.origin == "session"
    assert query.session_id == session.id


async def test_statement_takes_the_id_its_caller_chose(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    session = await _open_session_row(db_session, workspace, agent, user)
    dispatched = []

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        dispatched.append(query.id)
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    chosen = uuid.uuid4()
    url = f"/sql/sessions/{session.id}/statements"

    resp = await authed_client.post(url, json={"sql": "SELECT 1", "id": str(chosen)})
    assert resp.status_code == 202, resp.text
    assert resp.json()["id"] == str(chosen)
    assert dispatched == [chosen]

    again = await authed_client.post(url, json={"sql": "SELECT 2", "id": str(chosen)})
    assert again.status_code == 409
    assert again.json()["error"] == "query_id_conflict"
    assert dispatched == [chosen]


async def test_statement_can_be_cancelled_by_its_chosen_id_while_it_waits(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """The held call answers with the cancelled row. It is parked at the start of
    its wait until the cancel commits: the test sessions share one in-memory SQLite
    connection, so a poll's rollback landing mid-cancel would undo it."""
    import asyncio

    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    parked, cancelled = asyncio.Event(), asyncio.Event()
    real_wait = session_service.await_query_done

    async def wait_after_cancel(db, query, timeout_s, **kwargs):
        parked.set()
        await asyncio.wait_for(cancelled.wait(), timeout=5)
        return await real_wait(db, query, timeout_s, **kwargs)

    monkeypatch.setattr(session_service, "await_query_done", wait_after_cancel)
    chosen = str(uuid.uuid4())

    async def cancel_while_held():
        await parked.wait()
        assert (await authed_client.delete(f"/queries/{chosen}")).status_code == 204
        cancelled.set()

    canceller = asyncio.create_task(cancel_while_held())
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1", "id": chosen, "wait_timeout_s": 5},
    )
    await canceller
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == chosen
    assert resp.json()["status"] == "cancelled"


async def test_statement_racing_another_submit_for_its_id_is_a_409(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """The session lock orders statements on one session only; a one-shot run or
    another session taking the id first fails this insert, which answers 409."""
    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)
    dispatched = []

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        dispatched.append(query.id)
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    chosen = uuid.uuid4()
    db_session.add(Query(id=chosen, workspace_id=workspace.id, user_id=user.id, sql="SELECT 0"))
    await db_session.commit()
    real_check = query_service.refuse_taken_query_id
    checks = []

    async def check_before_the_other_commit(db, query_id):
        checks.append(query_id)
        if len(checks) > 1:
            await real_check(db, query_id)

    monkeypatch.setattr(query_service, "refuse_taken_query_id", check_before_the_other_commit)
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1", "id": str(chosen)}
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "query_id_conflict"
    assert dispatched == []


async def test_statement_persists_its_timeout_budget(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """The budget used to travel only on the wire, so nothing server-side could
    bound a statement whose dispatch frame was lost (#156). The reaper reads it
    off the row."""
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1", "timeout_s": 42.0}
    )
    assert resp.status_code == 202, resp.text
    query = await db_session.get(Query, uuid.UUID(resp.json()["id"]))
    assert query.timeout_s == 42.0


async def test_statement_persists_the_default_timeout_budget(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"}
    )
    query = await db_session.get(Query, uuid.UUID(resp.json()["id"]))
    assert query.timeout_s == 600.0


async def test_statement_dispatch_failure_marks_the_row_failed(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """Previously a dispatch failure left the just-committed `queued` row to be
    silently abandoned rather than resolved (#156's defect 1). It must come back
    503 *and* leave the row in a terminal state, not a dangling queued one."""
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return False

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"}
    )
    assert resp.status_code == 503

    result = await db_session.execute(
        Query.__table__.select().where(Query.session_id == session.id)
    )
    row = result.mappings().one()
    assert row["status"] == "failed"
    assert row["error"] == "agent not connected"


async def test_close_session(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_close(db, agent_id, session_id):
        return True

    monkeypatch.setattr(session_service, "dispatch_close_session", fake_close)

    resp = await authed_client.delete(f"/sql/sessions/{session.id}")
    assert resp.status_code == 204
    await db_session.refresh(session)
    assert session.status == "closing"


# ── A session belongs to the member who opened it ─────────────────────────────


@pytest_asyncio.fixture
async def colleague(db_session, workspace):
    """Another member of the same workspace, holding a session of their own."""
    u = User(email="c@sessions.local", password_hash=hash_password("pw"), name="Coll", role="user")
    db_session.add(u)
    await db_session.flush()
    db_session.add(WorkspaceMember(workspace_id=workspace.id, user_id=u.id, role="owner"))
    await db_session.commit()
    await db_session.refresh(u)
    return u


async def test_a_member_cannot_run_statements_in_a_colleagues_session(
    authed_client, db_session, workspace, agent, colleague, enabled, monkeypatch
):
    session = await _open_session_row(db_session, workspace, agent, colleague)
    dispatched: list = []

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        dispatched.append(query)
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"}
    )

    assert resp.status_code == 403, resp.text
    assert dispatched == []


async def test_a_member_cannot_stage_files_in_a_colleagues_session(
    authed_client, db_session, workspace, agent, colleague, enabled, monkeypatch
):
    _patch_presign(monkeypatch)
    session = await _open_session_row(db_session, workspace, agent, colleague)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/staging-files", json={"files": ["o.parquet"]}
    )

    assert resp.status_code == 403, resp.text


async def test_a_member_cannot_close_a_colleagues_session(
    authed_client, db_session, workspace, agent, colleague, enabled, monkeypatch
):
    session = await _open_session_row(db_session, workspace, agent, colleague)
    monkeypatch.setattr(session_service, "dispatch_close_session", _fail_if_called)

    resp = await authed_client.delete(f"/sql/sessions/{session.id}")

    assert resp.status_code == 403, resp.text
    await db_session.refresh(session)
    assert session.status == "open"


async def test_a_queries_admin_may_force_close_a_colleagues_session(
    authed_client, db_session, workspace, agent, user, colleague, enabled, monkeypatch
):
    user.role = "admin"
    await db_session.commit()
    session = await _open_session_row(db_session, workspace, agent, colleague)

    async def fake_close(db, agent_id, session_id):
        return True

    monkeypatch.setattr(session_service, "dispatch_close_session", fake_close)

    resp = await authed_client.delete(f"/sql/sessions/{session.id}")

    assert resp.status_code == 204
    await db_session.refresh(session)
    assert session.status == "closing"


async def test_a_queries_admin_still_cannot_run_statements_in_it(
    authed_client, db_session, workspace, agent, user, colleague, enabled
):
    user.role = "admin"
    await db_session.commit()
    session = await _open_session_row(db_session, workspace, agent, colleague)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"}
    )

    assert resp.status_code == 403


async def test_members_can_still_read_a_colleagues_session(
    authed_client, db_session, workspace, agent, colleague, enabled
):
    """Sessions are visible to the whole workspace, like query history."""
    session = await _open_session_row(db_session, workspace, agent, colleague)

    assert (await authed_client.get(f"/sql/sessions/{session.id}")).status_code == 200
    assert (await authed_client.get(f"/sql/sessions/{session.id}/statements")).status_code == 200


async def _fail_if_called(*args, **kwargs):
    raise AssertionError("a refused close must not reach the agent")


# ── Staging files (presigned URLs, issue #160) ────────────────────────────────


def _patch_presign(monkeypatch):
    """Patch the presign service so the router test needs no real store/boto3."""
    from datetime import UTC, datetime

    from api.routers import sql_sessions
    from api.services.staging_presign import StagedFile

    expires = datetime(2026, 7, 18, tzinfo=UTC)

    def fake_presign(catalog, session_id, names, *, ttl_s):
        files = [
            StagedFile(
                name=n,
                key=f"s3://warehouse/_staging/{session_id}/{n}",
                put_url=f"http://localhost:9000/warehouse/_staging/{session_id}/{n}?put",
                get_url=f"http://objectstore:9000/warehouse/_staging/{session_id}/{n}?get",
            )
            for n in names
        ]
        return files, expires

    monkeypatch.setattr(sql_sessions.staging_presign, "presign_staging_files", fake_presign)
    return expires


async def test_staging_files_disabled_returns_404(
    authed_client, db_session, workspace, agent, user
):
    session = await _open_session_row(db_session, workspace, agent, user)
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/staging-files", json={"files": ["o.parquet"]}
    )
    assert resp.status_code == 404


async def test_staging_files_success(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    _patch_presign(monkeypatch)
    session = await _open_session_row(db_session, workspace, agent, user)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/staging-files",
        json={"files": ["orders.parquet", "items.parquet"]},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert [f["name"] for f in body["files"]] == ["orders.parquet", "items.parquet"]
    first = body["files"][0]
    assert first["put_url"].startswith("http://localhost:9000/")
    assert first["get_url"].startswith("http://objectstore:9000/")
    assert str(session.id) in first["key"]
    assert body["expires_at"].startswith("2026-07-18")


async def test_staging_files_non_open_conflicts(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    _patch_presign(monkeypatch)
    session = await _open_session_row(db_session, workspace, agent, user, status="closed")
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/staging-files", json={"files": ["o.parquet"]}
    )
    assert resp.status_code == 409
    assert resp.json()["error"] == "session_not_open"


async def test_staging_files_rejects_path_traversal(
    authed_client, db_session, workspace, agent, user, enabled
):
    session = await _open_session_row(db_session, workspace, agent, user)
    for bad in (["a/b.parquet"], ["../escape"], [""], []):
        resp = await authed_client.post(
            f"/sql/sessions/{session.id}/staging-files", json={"files": bad}
        )
        assert resp.status_code == 422, bad


async def test_staging_files_unavailable_backend_422(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    from api.routers import sql_sessions
    from api.services.staging_presign import StagingUnavailable

    def boom(catalog, session_id, names, *, ttl_s):
        raise StagingUnavailable("no staging location")

    monkeypatch.setattr(sql_sessions.staging_presign, "presign_staging_files", boom)
    session = await _open_session_row(db_session, workspace, agent, user)
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/staging-files", json={"files": ["o.parquet"]}
    )
    assert resp.status_code == 422
    assert resp.json()["error"] == "staging_unavailable"


async def test_read_parquet_of_own_staging_get_url_is_admitted(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    from api.config import settings as cfg

    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)

    # A get_url under this session's own staging prefix (object_store catalog with
    # root_uri="/tmp/test" -> internal-endpoint https prefix) must be admitted.
    url = (
        f"{cfg.s3_endpoint_internal}/{cfg.s3_bucket}/tmp/test/_staging/"
        f"{session.id}/o.parquet?X-Amz-Signature=abc"
    )
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": f"SELECT * FROM read_parquet('{url}')"},
    )
    assert resp.status_code == 202, resp.text


async def test_read_parquet_of_foreign_url_is_rejected(
    authed_client, db_session, workspace, agent, user, enabled
):
    session = await _open_session_row(db_session, workspace, agent, user)
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT * FROM read_parquet('https://evil.example.com/secret.parquet')"},
    )
    assert resp.status_code == 422
    assert resp.json()["error"] == "statement_not_allowed"


async def test_a_scoped_workspace_still_reads_its_own_staging(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """The grant check refuses file reads once a catalog is scoped, except under
    the session's own staging prefix, which the router must hand it."""
    from sqlalchemy import update

    from api.config import settings as cfg
    from api.models.catalog import WorkspaceCatalog

    await db_session.execute(
        update(WorkspaceCatalog)
        .where(WorkspaceCatalog.workspace_id == workspace.id)
        .values(access_mode="scoped")
    )
    await db_session.commit()
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    url = (
        f"{cfg.s3_endpoint_internal}/{cfg.s3_bucket}/tmp/test/_staging/"
        f"{session.id}/o.parquet?X-Amz-Signature=abc"
    )
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": f"SELECT * FROM read_parquet('{url}')"},
    )
    assert resp.status_code == 202, resp.text


# ── Grants follow the session's current catalog and schema ───────────────────


@pytest_asyncio.fixture
async def scoped_session(db_session, workspace, agent, user, enabled, monkeypatch):
    """A scoped workspace where the user may read the `analytics` schema only."""
    from sqlalchemy import select, update

    from api.models.catalog import Catalog, WorkspaceCatalog
    from api.models.catalog_grant import CatalogGrant

    await db_session.execute(
        update(WorkspaceCatalog)
        .where(WorkspaceCatalog.workspace_id == workspace.id)
        .values(access_mode="scoped")
    )
    cat = (await db_session.execute(select(Catalog).where(Catalog.slug == "test_ws"))).scalar_one()
    db_session.add(
        CatalogGrant(user_id=user.id, catalog_id=cat.id, schema_name="analytics", tier="reader")
    )
    await db_session.commit()

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    return await _open_session_row(db_session, workspace, agent, user)


async def _run_in(client, session, sql):
    return await client.post(f"/sql/sessions/{session.id}/statements", json={"sql": sql})


def _state(**overrides):
    return {
        "catalog": "test_ws",
        "schema": "analytics",
        "timezone": "UTC",
        "in_txn": False,
        "tainted": False,
        "tainted_reason": None,
        "search_path": False,
        **overrides,
    }


async def test_a_fresh_session_checks_its_open_catalog(authed_client, scoped_session):
    resp = await _run_in(authed_client, scoped_session, "SELECT * FROM t")
    assert resp.status_code == 202, resp.text


async def test_a_reported_use_moves_where_names_are_checked(
    authed_client, db_session, scoped_session
):
    """After the agent reports `USE test_ws.secret`, an unqualified `t` is
    `secret.t`, which the analytics-only grant does not cover."""
    scoped_session.cache_state = _state(schema="secret")
    await db_session.commit()
    resp = await _run_in(authed_client, scoped_session, "SELECT * FROM t")
    assert resp.status_code == 403
    assert "secret.t" in resp.json()["message"]
    resp = await _run_in(authed_client, scoped_session, "SELECT * FROM test_ws.analytics.t")
    assert resp.status_code == 202, resp.text


async def test_a_use_still_in_flight_makes_the_context_unknown(
    authed_client, db_session, scoped_session
):
    """The next statement runs after the queued USE on the same connection."""
    db_session.add(_statement(scoped_session, "USE test_ws.secret", status="running"))
    await db_session.commit()
    resp = await _run_in(authed_client, scoped_session, "SELECT * FROM t")
    assert resp.status_code == 403
    assert "not known" in resp.json()["message"]
    resp = await _run_in(authed_client, scoped_session, "SELECT * FROM test_ws.analytics.t")
    assert resp.status_code == 202, resp.text


@pytest.mark.parametrize(
    "state", [{"search_path": True}, {"catalog": None, "schema": None}], ids=["path", "unknown"]
)
async def test_an_unknown_context_refuses_unqualified_names(
    authed_client, db_session, scoped_session, state
):
    scoped_session.cache_state = _state(**state)
    await db_session.commit()
    resp = await _run_in(authed_client, scoped_session, "SELECT * FROM t")
    assert resp.status_code == 403
    assert "not known" in resp.json()["message"]


async def test_only_the_author_reads_a_staged_file_result(
    authed_client, db_session, scoped_session, user, monkeypatch
):
    """Staged files are the session author's; their results stay readable by the
    author and nobody else in a scoped workspace."""
    from api.config import settings as cfg
    from api.schemas.query import RowsPageOut
    from api.services import query as query_service

    async def fake_page(db, query, *, limit, offset=0):
        return RowsPageOut(rows=[], columns=[], cursor=None, total=0)

    monkeypatch.setattr(query_service, "fetch_result_page", fake_page)
    other = User(email="o@sessions.local", password_hash=hash_password("pw"), name="O")
    db_session.add(other)
    await db_session.commit()
    url = (
        f"{cfg.s3_endpoint_internal}/{cfg.s3_bucket}/tmp/test/_staging/"
        f"{scoped_session.id}/o.parquet?X-Amz-Signature=abc"
    )
    rows = []
    for author in (user, other):
        q = _statement(scoped_session, f"SELECT * FROM read_parquet('{url}')")
        q.user_id = author.id
        q.result_path = "/var/duckhaven-agent/results/x.parquet"
        q.active_catalog, q.active_schema = "test_ws", "analytics"
        db_session.add(q)
        rows.append(q)
    await db_session.commit()
    mine, theirs = rows
    assert (await authed_client.get(f"/queries/{mine.id}/rows")).status_code == 200
    assert (await authed_client.get(f"/queries/{theirs.id}/rows")).status_code == 403


async def test_a_statement_records_where_its_names_resolved(
    authed_client, db_session, scoped_session
):
    scoped_session.cache_state = _state(schema="analytics")
    await db_session.commit()
    resp = await _run_in(authed_client, scoped_session, "SELECT * FROM t")
    assert resp.status_code == 202, resp.text
    row = await db_session.get(Query, uuid.UUID(resp.json()["id"]))
    await db_session.refresh(row)
    assert (row.active_catalog, row.active_schema) == ("test_ws", "analytics")


# ── Audit surface: close reason, client identity, list, statement timeline ────


_SORT_STATEMENTS = [
    ("ALTER TABLE analytics.leads SET SORTED BY (id DESC)", "alter"),
    ("ALTER TABLE analytics.leads RESET SORTED BY", "alter"),
    ("CREATE TABLE analytics.sorted SORTED BY (id) AS SELECT 1 AS id", "create"),
    ("CREATE TABLE analytics.sorted (id INTEGER) SORTED BY (id)", "create"),
]


@pytest.mark.parametrize(("sql", "statement_type"), _SORT_STATEMENTS)
async def test_a_session_sets_a_sort_order(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch, sql, statement_type
):
    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    session = await _open_session_row(db_session, workspace, agent, user)

    resp = await _run_in(authed_client, session, sql)

    assert resp.status_code == 202, resp.text
    query = await db_session.get(Query, uuid.UUID(resp.json()["id"]))
    assert (query.sql, query.statement_type) == (sql, statement_type)


@pytest.mark.parametrize(("sql", "statement_type"), _SORT_STATEMENTS)
async def test_a_scoped_session_sets_a_sort_order_with_writer(
    authed_client, db_session, scoped_session, user, sql, statement_type
):
    from sqlalchemy import select

    from api.models.catalog import Catalog
    from api.models.catalog_grant import CatalogGrant

    resp = await _run_in(authed_client, scoped_session, sql)
    assert resp.status_code == 403
    assert "Not authorized (writer)" in resp.json()["message"]

    cat = (await db_session.execute(select(Catalog).where(Catalog.slug == "test_ws"))).scalar_one()
    for table in ("leads", "sorted"):
        db_session.add(
            CatalogGrant(
                user_id=user.id,
                catalog_id=cat.id,
                schema_name="analytics",
                table_name=table,
                tier="writer",
            )
        )
    await db_session.commit()
    resp = await _run_in(authed_client, scoped_session, sql)
    assert resp.status_code == 202, resp.text


def _statement(session: SqlSession, sql: str, *, status: str = "done") -> Query:
    return Query(
        workspace_id=session.workspace_id,
        agent_id=session.agent_id,
        user_id=session.user_id,
        sql=sql,
        status=status,
        origin="session",
        session_id=session.id,
    )


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("dbt-duckhaven/1.2.0", ("dbt-duckhaven", "1.2.0")),
        ("dlt-duckhaven/0.4.1 (linux; cpython 3.12)", ("dlt-duckhaven", "0.4.1")),
        # Client leads with the calling application (connector >= 0.3.0): the
        # workload is recorded, the trailing connector token is dropped.
        (
            "dbt-duckhaven/0.1.0 duckhaven-sql-connector/0.3.0",
            ("dbt-duckhaven", "0.1.0"),
        ),
        # Legacy/misordered order (connector < 0.3.0): the connector's own leading
        # token wins and the workload is lost — the shape of issue #179.
        (
            "duckhaven-sql-connector/0.2.0 dbt-duckhaven/0.1.0",
            ("duckhaven-sql-connector", "0.2.0"),
        ),
        ("curl", ("curl", None)),
        ("", (None, None)),
        (None, (None, None)),
        ("   ", (None, None)),
        ("/1.0", (None, None)),
        # Every browser: the web app, not a client to name.
        ("Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0", (None, None)),
    ],
)
def test_parse_user_agent(header, expected):
    assert parse_user_agent(header) == expected


def test_parse_user_agent_truncates_absurd_values():
    name, version = parse_user_agent("x" * 500 + "/" + "9" * 500)
    assert len(name) == 64
    assert len(version) == 32


async def test_open_session_records_the_client(
    authed_client, db_session, workspace, connected_agent, enabled, monkeypatch
):
    async def fake_dispatch(db, session, catalogs):
        session.status = "open"
        await db.commit()
        return True

    monkeypatch.setattr(session_service, "dispatch_open_session", fake_dispatch)

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions",
        json={"agent_id": str(connected_agent.id)},
        headers={"User-Agent": "dbt-duckhaven/1.2.0"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["client_name"] == "dbt-duckhaven"
    assert body["client_version"] == "1.2.0"
    assert body["close_reason"] is None


async def test_explicit_close_records_the_client_reason(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_close(db, agent_id, session_id):
        return True

    monkeypatch.setattr(session_service, "dispatch_close_session", fake_close)
    session_id, agent_id = session.id, agent.id
    await authed_client.delete(f"/sql/sessions/{session_id}")
    # The request ran on its own DB session; drop this one's cached copy so the
    # frame handler below sees the committed `closing` status.
    db_session.expire_all()

    # The reason lands when the agent acks the close, not when it is requested.
    await session_service.handle_session_frame(
        db_session,
        Frame(type=FrameType.SESSION_CLOSED, payload={"session_id": str(session_id)}),
        agent_id=agent_id,
    )
    reloaded = await db_session.get(SqlSession, session_id)
    assert reloaded.status == "closed"
    assert reloaded.close_reason == "client"


async def test_agent_disconnect_records_its_reason(db_session, workspace, agent, user):
    session = await _open_session_row(db_session, workspace, agent, user)
    await session_service.fail_sessions_for_agent(db_session, agent.id)
    await db_session.refresh(session)
    assert session.status == "failed"
    assert session.close_reason == "agent_disconnect"


# The idle / max_lifetime / open_timeout reasons are covered where the reaper
# lives: tests/unit/services/sql_sessions/test_reaper.py.


# ── Session list ──────────────────────────────────────────────────────────────


async def test_list_sessions_is_newest_first_with_counts_and_names(
    authed_client, db_session, workspace, agent, user, enabled
):
    older = await _open_session_row(db_session, workspace, agent, user, status="closed")
    newer = await _open_session_row(db_session, workspace, agent, user)
    older.created_at = datetime.now(tz=UTC) - timedelta(hours=1)
    db_session.add_all([_statement(newer, "SELECT 1"), _statement(newer, "SELECT 2")])
    await db_session.commit()

    resp = await authed_client.get(f"/workspaces/{workspace.slug}/sql/sessions")
    assert resp.status_code == 200, resp.text
    rows = resp.json()["items"]
    assert [r["id"] for r in rows] == [str(newer.id), str(older.id)]
    assert rows[0]["statement_count"] == 2
    assert rows[1]["statement_count"] == 0
    assert rows[0]["user_name"] == "Sess"
    assert rows[0]["agent_name"] == "sess-agent"


async def test_list_sessions_filters_by_status(
    authed_client, db_session, workspace, agent, user, enabled
):
    await _open_session_row(db_session, workspace, agent, user)
    closed = await _open_session_row(db_session, workspace, agent, user, status="closed")

    resp = await authed_client.get(
        f"/workspaces/{workspace.slug}/sql/sessions", params={"status": "closed"}
    )
    assert [r["id"] for r in resp.json()["items"]] == [str(closed.id)]


async def test_list_sessions_disabled_returns_404(authed_client, workspace):
    resp = await authed_client.get(f"/workspaces/{workspace.slug}/sql/sessions")
    assert resp.status_code == 404


async def test_list_sessions_rejects_admin_filters_for_non_admin(
    authed_client, workspace, user, enabled
):
    resp = await authed_client.get(
        f"/workspaces/{workspace.slug}/sql/sessions", params={"user_id": str(user.id)}
    )
    assert resp.status_code == 403


async def test_non_member_cannot_list_sessions(client, db_session, workspace, enabled):
    outsider = User(
        email="out@sessions.local",
        password_hash=hash_password("pw"),
        name="Outsider",
        role="user",
    )
    db_session.add(outsider)
    await db_session.commit()
    await client.post("/auth/login", json={"email": "out@sessions.local", "password": "pw"})

    resp = await client.get(f"/workspaces/{workspace.slug}/sql/sessions")
    assert resp.status_code == 403


# ── Statement timeline ────────────────────────────────────────────────────────


async def test_statement_timeline_is_ordered_and_scoped(
    authed_client, db_session, workspace, agent, user, enabled
):
    session = await _open_session_row(db_session, workspace, agent, user)
    other = await _open_session_row(db_session, workspace, agent, user)
    first = _statement(session, "CREATE TABLE t (a INT)")
    second = _statement(session, "INSERT INTO t VALUES (1)")
    first.started_at = datetime.now(tz=UTC) - timedelta(minutes=5)
    db_session.add_all([second, first, _statement(other, "SELECT 99")])
    await db_session.commit()

    resp = await authed_client.get(f"/sql/sessions/{session.id}/statements")
    assert resp.status_code == 200, resp.text
    rows = resp.json()["items"]
    assert [r["sql"] for r in rows] == ["CREATE TABLE t (a INT)", "INSERT INTO t VALUES (1)"]
    assert all(r["session_id"] == str(session.id) for r in rows)


async def test_statement_timeline_disabled_returns_404(
    authed_client, db_session, workspace, agent, user
):
    session = await _open_session_row(db_session, workspace, agent, user)
    resp = await authed_client.get(f"/sql/sessions/{session.id}/statements")
    assert resp.status_code == 404


async def test_non_member_cannot_read_the_statement_timeline(
    client, db_session, workspace, agent, user, enabled
):
    session = await _open_session_row(db_session, workspace, agent, user)
    outsider = User(
        email="out2@sessions.local",
        password_hash=hash_password("pw"),
        name="Outsider",
        role="user",
    )
    db_session.add(outsider)
    await db_session.commit()
    await client.post("/auth/login", json={"email": "out2@sessions.local", "password": "pw"})

    resp = await client.get(f"/sql/sessions/{session.id}/statements")
    assert resp.status_code == 403


# --- per-agent access on session open ----------------------------------------


async def test_open_session_on_a_restricted_agent_is_hidden(
    authed_client: AsyncClient, workspace, agent: Agent, db_session, enabled
):
    """Checked ahead of the connectivity probe, so an ungranted caller cannot even
    tell whether the agent is up."""
    agent.access_mode = "restricted"
    db_session.add(agent)
    await db_session.commit()

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"agent_id": str(agent.id)}
    )
    assert resp.status_code == 404


async def test_open_session_auto_pick_skips_unusable_agents(
    authed_client: AsyncClient, workspace, connected_agent: Agent, db_session, enabled
):
    """No `agent_id` must not become a way around a denial on the only agent: the
    pool starts compute of its own instead."""
    from sqlalchemy import select

    connected_agent.access_mode = "restricted"
    db_session.add(connected_agent)
    await db_session.commit()

    resp = await authed_client.post(f"/workspaces/{workspace.slug}/sql/sessions", json={})
    assert resp.status_code == 503
    assert resp.json()["message"] == "Compute is starting; retry shortly."
    bound = await db_session.execute(
        select(SqlSession).where(SqlSession.agent_id == connected_agent.id)
    )
    assert bound.scalars().all() == []


async def test_open_session_auto_pick_finds_a_granted_agent(
    authed_client: AsyncClient, workspace, connected_agent: Agent, db_session, user: User, enabled
):
    connected_agent.access_mode = "restricted"
    db_session.add(connected_agent)
    db_session.add(AgentGrant(agent_id=connected_agent.id, user_id=user.id, tier="use"))
    await db_session.commit()

    resp = await authed_client.post(f"/workspaces/{workspace.slug}/sql/sessions", json={})
    # Reaches dispatch (the agent's ack never arrives in this test, so it times out
    # rather than 503-ing on selection).
    assert resp.status_code != 503


# ── Cold start: starting compute for a session ────────────────────────────────


@pytest_asyncio.fixture
def elastic_enabled(monkeypatch):
    from api.services.compute.backends import get_backend

    monkeypatch.setattr(settings, "elastic_provider", "null")
    monkeypatch.setattr(settings, "elastic_max_agents_per_pool", 1)
    backend = get_backend("null")
    backend._instances.clear()
    yield
    backend._instances.clear()


@pytest_asyncio.fixture
async def terminated_agent(db_session):
    a = Agent(
        name="cold-agent",
        status="unavailable",
        capabilities={"duckdb_version": "1.5.5", "extensions": ["httpfs"]},
        provider="null",
        lifecycle="terminated",
        pool_key="object_store",
        instance_id="dh-agent-cold",
        provisioned_at=datetime.now(tz=UTC) - timedelta(seconds=3600),
        terminated_at=datetime.now(tz=UTC) - timedelta(seconds=60),
    )
    db_session.add(a)
    await db_session.commit()
    await db_session.refresh(a)
    return a


async def _agent_rows(db):
    import sqlalchemy as sa

    return (await db.execute(sa.select(Agent))).scalars().all()


async def test_open_with_no_agent_parks_pending_and_provisions(
    authed_client, db_session, workspace, enabled, elastic_enabled
):
    """G1: a cold pool starts compute instead of answering 503."""
    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions",
        json={"wait_timeout_s": 0, "on_wait_timeout": "continue"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "pending"
    assert body["agent_id"] is None
    # Catalog and staging prefix are workspace properties, so a pending session is
    # fully described before any agent exists.
    assert body["active_catalog"] == "test_ws"
    assert body["staging_uri"]

    rows = [a for a in await _agent_rows(db_session) if a.provider is not None]
    assert len(rows) == 1
    assert rows[0].lifecycle == "provisioning"
    assert rows[0].pool_key == "object_store"


async def test_open_with_a_terminated_agent_restarts_it_and_parks(
    authed_client, db_session, workspace, terminated_agent, enabled, elastic_enabled
):
    """G2: naming an idle-terminated elastic agent starts it rather than 503ing.

    The reaper took this agent down *because* nothing was using it, so refusing
    here would make it permanently unusable for interactive work.
    """
    import sqlalchemy as sa

    old_instance = terminated_agent.instance_id
    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions",
        json={
            "agent_id": str(terminated_agent.id),
            "wait_timeout_s": 0,
            "on_wait_timeout": "continue",
        },
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "pending"

    session = (await db_session.execute(sa.select(SqlSession))).scalars().one()
    assert session.agent_id is None
    assert session.requested_agent_id == terminated_agent.id

    await db_session.refresh(terminated_agent)
    assert terminated_agent.lifecycle == "provisioning"
    assert terminated_agent.instance_id != old_instance


async def test_open_with_a_stopped_workspace_default_restarts_it_and_parks(
    authed_client, db_session, workspace, terminated_agent, enabled, elastic_enabled
):
    """No agent named: the workspace default is started, never a new pool agent."""
    import sqlalchemy as sa

    workspace.default_agent_id = terminated_agent.id
    await db_session.commit()
    old_instance = terminated_agent.instance_id

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions",
        json={"wait_timeout_s": 0, "on_wait_timeout": "continue"},
    )
    assert resp.status_code == 202, resp.text

    session = (await db_session.execute(sa.select(SqlSession))).scalars().one()
    assert (session.status, session.agent_id) == ("pending", None)
    assert session.requested_agent_id == terminated_agent.id
    await db_session.refresh(terminated_agent)
    assert terminated_agent.lifecycle == "provisioning"
    assert terminated_agent.instance_id != old_instance
    assert len([a for a in await _agent_rows(db_session) if a.provider is not None]) == 1


async def test_open_joins_a_workspace_default_that_is_already_starting(
    authed_client, db_session, workspace, terminated_agent, enabled, elastic_enabled
):
    import sqlalchemy as sa

    terminated_agent.lifecycle = "provisioning"
    terminated_agent.terminated_at = None
    workspace.default_agent_id = terminated_agent.id
    await db_session.commit()
    instance = terminated_agent.instance_id

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions",
        json={"wait_timeout_s": 0, "on_wait_timeout": "continue"},
    )
    assert resp.status_code == 202, resp.text
    session = (await db_session.execute(sa.select(SqlSession))).scalars().one()
    assert session.requested_agent_id == terminated_agent.id
    await db_session.refresh(terminated_agent)
    assert terminated_agent.instance_id == instance  # started once, not twice


async def test_open_with_a_terminated_agent_needs_only_use_tier(
    authed_client, db_session, workspace, terminated_agent, enabled, elastic_enabled
):
    """Implicitly starting an agent by sending it work is dispatch, not a lifecycle
    operation — the tier the scheduler already restarts at. A restricted agent the
    caller has no grant on still 404s, exactly as a connected one would."""
    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions",
        json={
            "agent_id": str(terminated_agent.id),
            "wait_timeout_s": 0,
            "on_wait_timeout": "continue",
        },
    )
    assert resp.status_code == 202

    terminated_agent.access_mode = "restricted"
    terminated_agent.lifecycle = "terminated"
    await db_session.commit()

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions",
        json={
            "agent_id": str(terminated_agent.id),
            "wait_timeout_s": 0,
            "on_wait_timeout": "continue",
        },
    )
    assert resp.status_code == 404


async def test_open_with_a_disconnected_running_elastic_agent_still_503s(
    authed_client, db_session, workspace, terminated_agent, enabled, elastic_enabled
):
    """`running` but socketless is a connectivity problem, not a cold pool — the
    same rule the scheduler applies."""
    terminated_agent.lifecycle = "running"
    await db_session.commit()

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"agent_id": str(terminated_agent.id)}
    )
    assert resp.status_code == 503
    assert resp.json()["message"] == "Agent not connected"


async def test_open_gives_up_with_503_and_retry_after_by_default(
    authed_client, db_session, workspace, enabled, elastic_enabled, monkeypatch
):
    """The default answer for a client that cannot poll. Crucially it abandons the
    session row, never the compute — an immediate retry should land on the agent
    that is still coming up rather than pay for a second cold start."""
    import sqlalchemy as sa

    monkeypatch.setattr(settings, "sql_session_wait_timeout_s", 0.3)

    resp = await authed_client.post(f"/workspaces/{workspace.slug}/sql/sessions", json={})
    assert resp.status_code == 503
    assert resp.json()["error"] == "compute_starting"
    assert resp.headers["retry-after"] == "5"

    session = (await db_session.execute(sa.select(SqlSession))).scalars().one()
    assert session.status == "failed"
    assert session.close_reason == "compute_timeout"

    provisioned = [a for a in await _agent_rows(db_session) if a.provider is not None]
    assert [a.lifecycle for a in provisioned] == ["provisioning"]


async def test_continue_returns_202_then_the_session_opens(
    authed_client, db_session, workspace, enabled, elastic_enabled, monkeypatch
):
    """The park-and-poll contract end to end: 202 with a pending session, the
    binder opens it when compute registers, and GET follows it to `open`."""
    from api.services.compute import service as compute_service

    monkeypatch.setattr(settings, "sql_session_wait_timeout_s", 0.2)

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"on_wait_timeout": "continue"}
    )
    assert resp.status_code == 202
    session_id = resp.json()["id"]

    # The provisioned agent dials home: registration binds and opens the session.
    async def fake_dispatch(db, session, catalogs):
        session.status = "open"
        await db.commit()
        return True

    monkeypatch.setattr(session_service, "dispatch_open_session", fake_dispatch)
    agent_row = [a for a in await _agent_rows(db_session) if a.provider is not None][0]
    agent_row.lifecycle = "running"
    agent_row.capabilities = {
        "duckdb_version": f"{DEFAULT_RUNTIME_ID}.1",
        "extensions": ["httpfs"],
    }
    await db_session.commit()
    assert await compute_service.bind_pending_sessions(db_session, agent_row) == 1

    resp = await authed_client.get(f"/sql/sessions/{session_id}")
    assert resp.status_code == 200
    assert resp.json()["status"] == "open"


async def test_wait_timeout_zero_with_cancel_is_rejected(
    authed_client, workspace, enabled, elastic_enabled
):
    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions",
        json={"wait_timeout_s": 0, "on_wait_timeout": "cancel"},
    )
    assert resp.status_code == 422


async def test_wait_timeout_above_the_cap_is_rejected(
    authed_client, workspace, enabled, elastic_enabled, monkeypatch
):
    monkeypatch.setattr(settings, "sql_session_max_wait_timeout_s", 120.0)
    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"wait_timeout_s": 121}
    )
    assert resp.status_code == 422


async def test_warm_open_is_unchanged(
    authed_client, workspace, connected_agent, enabled, elastic_enabled, monkeypatch
):
    """The backwards-compatibility pin: a client that sends none of the new fields
    against warm compute sees exactly the old 201, on the old budget."""
    seen: dict = {}

    async def fake_dispatch(db, session, catalogs):
        session.status = "open"
        await db.commit()
        return True

    async def fake_await(db, session, timeout_s, *args, **kwargs):
        seen["timeout_s"] = timeout_s
        return session

    monkeypatch.setattr(session_service, "dispatch_open_session", fake_dispatch)
    monkeypatch.setattr(session_service, "await_session_open", fake_await)

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"agent_id": str(connected_agent.id)}
    )
    assert resp.status_code == 201
    assert resp.json()["status"] == "open"
    assert seen["timeout_s"] == settings.sql_session_open_timeout_s


async def test_statement_on_a_pending_session_is_409(
    authed_client, db_session, workspace, user, enabled, elastic_enabled
):
    session = SqlSession(
        workspace_id=workspace.id,
        agent_id=None,
        user_id=user.id,
        status="pending",
        active_catalog="test_ws",
    )
    db_session.add(session)
    await db_session.commit()

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"}
    )
    assert resp.status_code == 409
    assert "pending" in resp.json()["message"]


async def test_statement_wait_returns_200_when_it_finishes_in_time(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """A statement that lands inside the budget comes back 200 with the terminal
    row, so the client never polls at all. 202 would promise a result that has
    already happened."""
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        # Stand in for the agent's QUERY_DONE, which in production is applied by
        # the websocket receive loop in its own DB session.
        query.status = "done"
        query.duration_ms = 7
        query.row_count = 1
        await db.commit()
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done"
    assert body["duration_ms"] == 7


async def test_statement_wait_expiry_returns_202_still_running(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """Outliving the budget is not a failure: the statement is left running and
    handed back for the client to poll, exactly as before the wait existed."""
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1", "wait_timeout_s": 0.2},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["status"] == "queued"
    query = await db_session.get(Query, uuid.UUID(resp.json()["id"]))
    assert query.status == "queued"


@pytest.mark.parametrize(("local", "interval"), [(True, 0.5), (False, 0.05)])
async def test_statement_wait_polls_fast_only_when_it_cannot_hear_completion(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch, local, interval
):
    """With the agent's socket here, its QUERY_DONE wakes the wait, so the poll is
    only a backstop; with the socket on another replica the poll is the signal."""
    session = await _open_session_row(db_session, workspace, agent, user)
    if local:
        registry.register(agent.id, MockWebSocket())  # type: ignore[arg-type]
    seen = {}

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    async def fake_wait(db, query, timeout_s, **kwargs):
        seen.update(kwargs)
        return query

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(session_service, "await_query_done", fake_wait)

    try:
        resp = await authed_client.post(
            f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1", "wait_timeout_s": 5}
        )
    finally:
        registry.unregister(agent.id)
    assert resp.status_code == 202, resp.text
    assert seen["poll_interval_s"] == interval
    assert seen["done"] is not None


async def test_statement_wait_zero_answers_immediately(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """`0` opts out of the hold entirely -- the pre-wait behaviour, and the control
    arm for measuring the change."""
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 30.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1", "wait_timeout_s": 0},
    )
    assert resp.status_code == 202, resp.text


async def test_statement_wait_above_the_cap_is_rejected(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """The cap bounds how long a client can make the API hold a request open."""
    session = await _open_session_row(db_session, workspace, agent, user)
    monkeypatch.setattr(settings, "sql_statement_max_wait_timeout_s", 30.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1", "wait_timeout_s": 31.0},
    )
    assert resp.status_code == 422, resp.text


async def test_statement_wait_returns_200_for_a_failed_statement(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """A statement that failed inside the budget is still a *completed* one. The
    error travels on the row, where the client would have read it after polling --
    answering 202 would send it back to poll a statement that is already over."""
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "failed"
        query.error = "Binder Error: boom"
        await db.commit()
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT nope"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "failed"
    assert resp.json()["error"] == "Binder Error: boom"


async def test_statement_inlines_the_first_page_when_asked(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """The whole point: a client that gets its rows on the submit response does not
    have to call GET /queries/{id}/rows, which is otherwise mandatory even for a
    SELECT 1 just to learn the column names."""
    from api.schemas.query import RowsPageOut
    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "done"
        query.row_count = 1
        query.result_path = "/results/x.parquet"
        await db.commit()
        return True

    async def fake_page(db, query, *, limit, offset=0):
        assert limit == 25
        return RowsPageOut(rows=[{"n": 1}], columns=["n"], cursor=None, total=1, column_schema=None)

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(query_service, "fetch_result_page", fake_page)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1 AS n", "first_page_limit": 25},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done"
    assert body["first_page"]["rows"] == [{"n": 1}]
    assert body["first_page"]["columns"] == ["n"]


async def test_statement_inlines_the_first_page_by_default(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """On without being asked. The round trip this removes is paid by every client,
    including ones that will never send the field -- the CLI, and anything written
    against the API directly."""
    from api.schemas.query import RowsPageOut
    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)
    asked: list[int] = []

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "done"
        query.row_count = 1
        query.result_path = "/results/x.parquet"
        await db.commit()
        return True

    async def fake_page(db, query, *, limit, offset=0):
        asked.append(limit)
        return RowsPageOut(rows=[{"n": 1}], columns=["n"], cursor=None, total=1)

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(query_service, "fetch_result_page", fake_page)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)
    monkeypatch.setattr(settings, "sql_statement_first_page_limit", 50)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1 AS n"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["first_page"]["rows"] == [{"n": 1}]
    assert asked == [50], "did not use the server's configured page size"


async def test_first_page_limit_zero_opts_out(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """0 is the escape hatch for a caller that will not read the rows, and the
    pre-inline behaviour. It is also the control arm for measuring the change."""
    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "done"
        query.result_path = "/results/x.parquet"
        await db.commit()
        return True

    async def boom(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("fetched a page the caller opted out of")

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(query_service, "fetch_result_page", boom)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1 AS n", "first_page_limit": 0},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["first_page"] is None


async def test_statement_still_succeeds_when_the_first_page_cannot_be_fetched(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """The statement ran. If its rows are momentarily unreachable -- agent reaped,
    result swept -- that is a fetch problem, not a statement problem, and turning it
    into one would fail a statement whose work is done and still collectable."""
    from fastapi import HTTPException

    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "done"
        query.result_path = "/results/x.parquet"
        await db.commit()
        return True

    async def unavailable(*a, **k):
        raise HTTPException(status_code=503, detail="Agent result endpoint unavailable")

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(query_service, "fetch_result_page", unavailable)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1 AS n", "first_page_limit": 25},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "done"
    assert resp.json()["first_page"] is None


async def test_statement_does_not_inline_a_page_for_ddl(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """DDL/DML finishes without a result file, so there is nothing to inline and no
    agent call to make for it."""
    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "done"
        query.result_path = None
        await db.commit()
        return True

    async def boom(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("asked the agent for rows a DDL statement never wrote")

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(query_service, "fetch_result_page", boom)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "CREATE TABLE t AS SELECT 1"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["first_page"] is None


def _done_with_result(result_bytes):
    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "done"
        query.row_count = 1
        query.result_path = "/results/x.parquet"
        query.result_bytes = result_bytes
        await db.commit()
        return True

    return fake_exec


async def test_statement_inlines_a_small_result_as_arrow_when_asked(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """One call for a small result, with the values Arrow keeps exact, and no JSON
    first page fetched alongside it."""
    from api.services import query as query_service
    from api.services import result_stream

    session = await _open_session_row(db_session, workspace, agent, user)

    async def source(db, query):
        return query_service.ResultSource(query=query, inline=b"parquet")

    async def inline(src, max_bytes):
        assert src.inline == b"parquet"
        return "QVJST1c="

    async def no_page(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("fetched a JSON page for an Arrow request")

    monkeypatch.setattr(session_service, "dispatch_exec_statement", _done_with_result(500))
    monkeypatch.setattr(query_service, "resolve_result_source", source)
    monkeypatch.setattr(result_stream, "read_arrow_inline", inline)
    monkeypatch.setattr(query_service, "fetch_result_page", no_page)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1 AS n", "inline_format": "arrow"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["inline_arrow"] == "QVJST1c="
    assert resp.json()["has_result"] is True
    assert resp.json()["first_page"] is None


def _parquet(sql: str) -> bytes:
    import os
    import tempfile

    import duckdb

    fd, path = tempfile.mkstemp(suffix=".parquet")
    os.close(fd)
    try:
        duckdb.connect().execute(f"COPY ({sql}) TO '{path}' (FORMAT PARQUET)")
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.unlink(path)


def _done_sending_the_result(data: bytes, row_count: int):
    """Stand in for an agent whose QUERY_DONE carried the result file: the receive
    loop commits the terminal row and hands the bytes to this request's waiter."""
    from api.services import query as query_service

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "done"
        query.row_count = row_count
        query.result_path = "/results/x.parquet"
        query.result_bytes = len(data)
        await db.commit()
        query_service.signal_completion(query.id, None, data)
        return True

    return fake_exec


async def _never(*a, **k):  # pragma: no cover - must not be reached
    raise AssertionError("asked the agent for a result it already sent")


async def test_a_result_sent_with_done_is_paged_without_asking_the_agent(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)
    data = _parquet("SELECT range AS n FROM range(3)")
    fake_exec = _done_sending_the_result(data, 3)
    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(query_service, "fetch_result_page", _never)
    monkeypatch.setattr(query_service, "resolve_result_source", _never)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT range AS n FROM range(3)", "first_page_limit": 2},
    )
    assert resp.status_code == 200, resp.text
    page = resp.json()["first_page"]
    assert page["columns"] == ["n"]
    assert page["rows"] == [{"n": "0"}, {"n": "1"}]
    assert page["total"] == 3
    assert page["cursor"] == "2"


async def test_a_result_sent_with_done_is_inlined_as_arrow_without_asking_the_agent(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    import base64

    import pyarrow as pa

    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)
    data = _parquet("SELECT 42 AS n")
    fake_exec = _done_sending_the_result(data, 1)
    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(query_service, "resolve_result_source", _never)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 42 AS n", "inline_format": "arrow"},
    )
    assert resp.status_code == 200, resp.text
    table = pa.ipc.open_stream(base64.b64decode(resp.json()["inline_arrow"])).read_all()
    assert table.to_pydict() == {"n": [42]}


@pytest.mark.parametrize("result_bytes", [None, 2_000_000])
async def test_a_large_or_unsized_result_is_not_inlined_as_arrow(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch, result_bytes
):
    """Decided from the row before any read: the client then reads /result."""
    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)

    async def no_read(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("read a result that was not to be inlined")

    monkeypatch.setattr(session_service, "dispatch_exec_statement", _done_with_result(result_bytes))
    monkeypatch.setattr(query_service, "resolve_result_source", no_read)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)
    monkeypatch.setattr(settings, "sql_statement_inline_arrow_max_bytes", 1_048_576)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1 AS n", "inline_format": "arrow"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["inline_arrow"] is None
    assert resp.json()["first_page"] is None


async def test_an_arrow_request_says_when_there_is_no_result_to_read(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """DDL/DML: the client needs no second call to learn there are no rows."""
    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "done"
        query.result_path = None
        await db.commit()
        return True

    async def no_read(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("read a result a DDL statement never wrote")

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(query_service, "resolve_result_source", no_read)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "CREATE TABLE t AS SELECT 1", "inline_format": "arrow"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["has_result"] is False
    assert resp.json()["inline_arrow"] is None


async def test_a_json_statement_says_when_there_is_no_result_to_read(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """Not only for Arrow: a JSON client also learns from has_result that a DDL
    statement has no rows, instead of asking for an empty page."""
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "done"
        query.result_path = None
        await db.commit()
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "CREATE TABLE t AS SELECT 1"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["has_result"] is False
    assert resp.json()["first_page"] is None


async def test_a_statement_still_running_has_no_has_result(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """Unknown until it finishes: a client must poll, not conclude there are no rows."""
    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1", "wait_timeout_s": 0, "inline_format": "arrow"},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["has_result"] is None
    assert resp.json()["inline_arrow"] is None


async def test_inline_outcomes_are_counted(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """The cap is a tuning knob; this is what it is tuned against."""
    from prometheus_client import REGISTRY

    from api.services import query as query_service
    from api.services import result_stream

    def count(outcome):
        return (
            REGISTRY.get_sample_value(
                "duckhaven_statement_inline_results_total",
                {"replica_id": settings.replica_id, "outcome": outcome},
            )
            or 0
        )

    session = await _open_session_row(db_session, workspace, agent, user)

    async def source(db, query):
        return query_service.ResultSource(query=query, inline=b"parquet")

    async def inline(src, max_bytes):
        return "QVJST1c="

    monkeypatch.setattr(query_service, "resolve_result_source", source)
    monkeypatch.setattr(result_stream, "read_arrow_inline", inline)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)
    monkeypatch.setattr(settings, "sql_statement_inline_arrow_max_bytes", 1000)
    before = {o: count(o) for o in ("inlined", "too_large")}

    for result_bytes in (500, 5000):
        monkeypatch.setattr(
            session_service, "dispatch_exec_statement", _done_with_result(result_bytes)
        )
        resp = await authed_client.post(
            f"/sql/sessions/{session.id}/statements",
            json={"sql": "SELECT 1 AS n", "inline_format": "arrow"},
        )
        assert resp.status_code == 200, resp.text

    assert count("inlined") - before["inlined"] == 1
    assert count("too_large") - before["too_large"] == 1


async def test_a_result_certain_to_be_too_big_as_arrow_is_not_read(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    """A small file can still be a large stream: 10,000 BIGINTs are 80 KB as Arrow
    however well they compress, so the floor rules them out before any read."""
    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        query.status = "done"
        query.row_count = 10_000
        query.result_path = "/results/x.parquet"
        query.result_bytes = 2_000
        query.result_schema = [{"name": "n", "type": "BIGINT"}]
        await db.commit()
        return True

    async def no_read(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("read a result the floor already ruled out")

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    monkeypatch.setattr(query_service, "resolve_result_source", no_read)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)
    monkeypatch.setattr(settings, "sql_statement_inline_arrow_max_bytes", 50_000)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT n FROM t", "inline_format": "arrow"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["inline_arrow"] is None
    assert resp.json()["has_result"] is True


async def test_statement_still_succeeds_when_the_arrow_result_cannot_be_read(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    from fastapi import HTTPException

    from api.services import query as query_service

    session = await _open_session_row(db_session, workspace, agent, user)

    async def unavailable(*a, **k):
        raise HTTPException(status_code=503, detail="Agent result endpoint unavailable")

    monkeypatch.setattr(session_service, "dispatch_exec_statement", _done_with_result(500))
    monkeypatch.setattr(query_service, "resolve_result_source", unavailable)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 5.0)

    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1 AS n", "inline_format": "arrow"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "done"
    assert resp.json()["inline_arrow"] is None


async def test_first_page_limit_above_the_cap_is_rejected(
    authed_client, db_session, workspace, agent, user, enabled
):
    """A statement response is not a bulk transport; the cap is what keeps it from
    becoming one."""
    session = await _open_session_row(db_session, workspace, agent, user)
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1", "first_page_limit": 5000},
    )
    assert resp.status_code == 422, resp.text


# --- runtimes ---


async def test_an_agent_whose_lock_failed_cannot_hold_a_session(
    authed_client, db_session, workspace, connected_agent, enabled
):
    """A session runs under a relaxed statement policy on the strength of the
    agent's configuration lock; an agent reporting that its lock failed is refused."""
    connected_agent.capabilities = {
        **connected_agent.capabilities,
        "runtime_id": "1.5",
        "engine_version": "v1.5.5",
        "sandbox": "failed",
    }
    await db_session.commit()

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"agent_id": str(connected_agent.id)}
    )
    assert resp.status_code == 422
    assert resp.json()["error"] == "agent_sandbox_unverified"


async def test_a_session_and_its_statements_record_the_runtime(
    authed_client, db_session, workspace, connected_agent, enabled
):
    """The real dispatch stamps the session; each statement copies it."""
    import sqlalchemy as sa

    from api.models.query import Query

    resp = await authed_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions",
        json={
            "agent_id": str(connected_agent.id),
            "wait_timeout_s": 0,
            "on_wait_timeout": "continue",
        },
    )
    session = await db_session.get(SqlSession, uuid.UUID(resp.json()["id"]))
    await db_session.refresh(session)
    assert session.runtime_id == "1.5"

    session.status = "open"
    await db_session.commit()
    await authed_client.post(f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"})
    statement = (await db_session.execute(sa.select(Query))).scalars().one()
    assert statement.runtime_id == "1.5"


async def test_a_bound_file_path_meets_the_same_policy_as_a_literal(
    authed_client, db_session, workspace, agent, user, enabled
):
    """A value for `read_parquet(?)` is rendered before the statement policy runs,
    so a path outside the staging prefix is refused rather than bound past it."""
    session = await _open_session_row(db_session, workspace, agent, user)
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT * FROM read_parquet(?)", "parameters": ["/etc/passwd"]},
    )
    assert resp.status_code == 422
    assert resp.json()["error"] == "statement_not_allowed"


async def test_a_statement_takes_its_sessions_client_and_its_own_tags(
    authed_client, db_session, workspace, agent, user, enabled, monkeypatch
):
    session = await _open_session_row(db_session, workspace, agent, user)
    session.client_name, session.client_version = "dbt-duckhaven", "1.2.0"
    await db_session.commit()

    async def fake_exec(db, sess, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)
    resp = await authed_client.post(
        f"/sql/sessions/{session.id}/statements",
        json={"sql": "SELECT 1", "tags": {"dbt.model": "orders"}},
    )
    body = resp.json()
    assert (body["client_name"], body["client_version"]) == ("dbt-duckhaven", "1.2.0")
    assert body["tags"] == {"dbt.model": "orders"}
