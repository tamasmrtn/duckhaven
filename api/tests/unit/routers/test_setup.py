from pathlib import Path

import pytest
from httpx import AsyncClient

from api.config import settings
from api.models.user import User
from api.services.assistant.identity import ASSISTANT_EMAIL
from api.services.auth import hash_password


@pytest.fixture
def setup_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Point the setup-token path at a tempfile holding a known token."""
    token = "test-setup-token-abc123"
    path = tmp_path / "setup_token"
    path.write_text(token)
    monkeypatch.setattr(settings, "setup_token_path", path)
    return token


async def test_status_true_on_empty_db(client: AsyncClient):
    resp = await client.get("/setup/status")
    assert resp.status_code == 200
    assert resp.json() == {"needs_admin": True}


async def test_service_account_does_not_count_as_setup_being_done(
    client: AsyncClient, db_session, setup_token: str
):
    """A fresh stack with the assistant on still needs its first admin.

    The assistant's service account is created at startup, so on a brand new
    deployment it is the only `users` row. It can never log in — counting it as
    "someone has an account" locks the operator out of first-run setup entirely.
    """
    db_session.add(
        User(
            email=ASSISTANT_EMAIL,
            name="Assistant",
            password_hash=None,
            role="user",
            auth_provider="service_account",
        )
    )
    await db_session.commit()

    resp = await client.get("/setup/status")
    assert resp.status_code == 200
    assert resp.json() == {"needs_admin": True}

    resp = await client.post(
        "/setup/admin",
        json={"email": "admin@test.local", "password": "hunter2hunter2", "name": "Admin"},
        headers={"X-Setup-Token": setup_token},
    )
    assert resp.status_code == 201, resp.text


async def test_status_false_after_admin_exists(client: AsyncClient, db_session):
    db_session.add(
        User(
            email="existing@test.local",
            password_hash=hash_password("xxxxxxxx"),
            name="Pre-existing",
            role="admin",
        )
    )
    await db_session.commit()

    resp = await client.get("/setup/status")
    assert resp.status_code == 200
    assert resp.json() == {"needs_admin": False}


async def test_create_first_admin_success(client: AsyncClient, setup_token: str):
    resp = await client.post(
        "/setup/admin",
        headers={"X-Setup-Token": setup_token},
        json={"email": "admin@test.local", "password": "longenough"},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["email"] == "admin@test.local"
    assert data["role"] == "admin"
    assert "session" in resp.cookies
    # Token file must be consumed.
    assert not settings.setup_token_path.exists()


async def test_the_first_admin_gets_their_permissions(client: AsyncClient, setup_token: str):
    """The web app takes this answer as the current user, so it has to say what
    signing in would: without `workspaces:create` it offers no first workspace."""
    created = await client.post(
        "/setup/admin",
        headers={"X-Setup-Token": setup_token},
        json={"email": "admin@test.local", "password": "longenough"},
    )
    assert "workspaces:create" in created.json()["permissions"]
    assert created.json() == (await client.get("/me")).json()


async def test_create_first_admin_rejects_missing_token(client: AsyncClient, setup_token: str):
    resp = await client.post(
        "/setup/admin",
        json={"email": "admin@test.local", "password": "longenough"},
    )
    assert resp.status_code == 403
    assert settings.setup_token_path.exists()


async def test_create_first_admin_rejects_wrong_token(client: AsyncClient, setup_token: str):
    resp = await client.post(
        "/setup/admin",
        headers={"X-Setup-Token": "wrong"},
        json={"email": "admin@test.local", "password": "longenough"},
    )
    assert resp.status_code == 403
    assert settings.setup_token_path.exists()


async def test_create_first_admin_is_limited_per_source(client: AsyncClient, setup_token: str):
    from api.services.login_limiter import PER_SOURCE

    codes = []
    for _ in range(PER_SOURCE + 1):
        resp = await client.post(
            "/setup/admin",
            headers={"X-Setup-Token": "wrong"},
            json={"email": "admin@test.local", "password": "longenough"},
        )
        codes.append(resp.status_code)
    assert codes == [403] * PER_SOURCE + [429]
    assert "Retry-After" in resp.headers
    assert settings.setup_token_path.exists()


async def test_create_first_admin_rejects_when_users_exist(
    client: AsyncClient, setup_token: str, db_session
):
    db_session.add(
        User(
            email="existing@test.local",
            password_hash=hash_password("xxxxxxxx"),
            name="Pre-existing",
            role="admin",
        )
    )
    await db_session.commit()

    resp = await client.post(
        "/setup/admin",
        headers={"X-Setup-Token": setup_token},
        json={"email": "admin@test.local", "password": "longenough"},
    )
    assert resp.status_code == 409
    # Token file is NOT consumed when the gate fails on user count.
    assert settings.setup_token_path.exists()


async def test_create_first_admin_rejects_when_token_file_missing(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(settings, "setup_token_path", tmp_path / "does-not-exist")
    resp = await client.post(
        "/setup/admin",
        headers={"X-Setup-Token": "any"},
        json={"email": "admin@test.local", "password": "longenough"},
    )
    assert resp.status_code == 403


async def test_configured_token_is_used_without_a_file(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Where the container filesystem is ephemeral, a self-generated token is lost
    whenever a replica is replaced. A configured one is injected instead, and there
    is then no file at all."""
    monkeypatch.setattr(settings, "setup_token_path", tmp_path / "does-not-exist")
    monkeypatch.setattr(settings, "setup_token", "from-key-vault")

    resp = await client.post(
        "/setup/admin",
        headers={"X-Setup-Token": "from-key-vault"},
        json={"email": "admin@test.local", "password": "longenough"},
    )
    assert resp.status_code == 201


async def test_configured_token_wins_over_the_file(
    client: AsyncClient, setup_token: str, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(settings, "setup_token", "from-key-vault")

    stale = await client.post(
        "/setup/admin",
        headers={"X-Setup-Token": setup_token},
        json={"email": "admin@test.local", "password": "longenough"},
    )
    assert stale.status_code == 403


async def test_configured_token_still_refuses_a_second_admin(
    client: AsyncClient, db_session, monkeypatch: pytest.MonkeyPatch
):
    """The configured token cannot be consumed by deleting a file, so the
    user-count gate is what bounds replay -- assert it directly."""
    monkeypatch.setattr(settings, "setup_token", "from-key-vault")
    db_session.add(
        User(
            email="existing@test.local",
            password_hash=hash_password("xxxxxxxx"),
            name="Pre-existing",
            role="admin",
        )
    )
    await db_session.commit()

    resp = await client.post(
        "/setup/admin",
        headers={"X-Setup-Token": "from-key-vault"},
        json={"email": "second@test.local", "password": "longenough"},
    )
    assert resp.status_code == 409
