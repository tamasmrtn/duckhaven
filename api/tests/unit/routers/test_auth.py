import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from api.models.user import SERVICE_ACCOUNT_PROVIDER, Credential, User
from api.services import pats
from api.services.auth import PAT_PREFIX, hash_password, hash_token


@pytest.fixture
async def admin_user(db_session):
    user = User(
        email="admin@test.local",
        password_hash=hash_password("secret"),
        name="Admin",
        role="admin",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


async def test_login_ok(client: AsyncClient, admin_user: User):
    resp = await client.post(
        "/auth/login", json={"email": "admin@test.local", "password": "secret"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["email"] == "admin@test.local"
    assert "session" in resp.cookies


async def test_login_wrong_password(client: AsyncClient, admin_user: User):
    resp = await client.post("/auth/login", json={"email": "admin@test.local", "password": "wrong"})
    assert resp.status_code == 401


async def test_login_unknown_email(client: AsyncClient):
    resp = await client.post("/auth/login", json={"email": "nobody@test.local", "password": "x"})
    assert resp.status_code == 401


async def _attempts(client: AsyncClient, emails, headers=None) -> list[int]:
    codes = []
    for email in emails:
        resp = await client.post(
            "/auth/login", json={"email": email, "password": "x"}, headers=headers or {}
        )
        codes.append(resp.status_code)
    return codes


async def test_login_is_limited_per_account(client: AsyncClient):
    from api.services.login_limiter import PER_ACCOUNT

    codes = await _attempts(client, ["nobody@test.local"] * PER_ACCOUNT)
    assert codes == [401] * PER_ACCOUNT

    resp = await client.post("/auth/login", json={"email": "Nobody@Test.local ", "password": "x"})
    assert resp.status_code == 429
    assert resp.json()["error"] == "too_many_sign_in_attempts"
    assert 1 <= int(resp.headers["Retry-After"]) <= 60

    # Another account from the same source still gets an answer.
    assert await _attempts(client, ["somebody@test.local"]) == [401]


async def test_successful_sign_ins_are_not_counted(
    client: AsyncClient, admin_user: User, monkeypatch
):
    from api.services import login_limiter

    monkeypatch.setattr(login_limiter, "PER_ACCOUNT", 2)
    monkeypatch.setattr(login_limiter, "PER_SOURCE", 2)
    for _ in range(3):
        resp = await client.post(
            "/auth/login", json={"email": "admin@test.local", "password": "secret"}
        )
        assert resp.status_code == 200
    assert await _attempts(client, ["admin@test.local"] * 3) == [401, 401, 429]


async def test_login_is_limited_per_source(client: AsyncClient):
    from api.services.login_limiter import PER_SOURCE

    emails = [f"user{i}@test.local" for i in range(PER_SOURCE + 1)]
    codes = await _attempts(client, emails)
    assert codes == [401] * PER_SOURCE + [429]


async def test_login_limits_each_forwarded_source_behind_a_trusted_proxy(
    client: AsyncClient, monkeypatch
):
    from api.config import settings
    from api.services.login_limiter import PER_SOURCE

    monkeypatch.setattr(settings, "trusted_proxy_ingress", True)
    emails = [f"user{i}@test.local" for i in range(PER_SOURCE + 1)]
    first = await _attempts(client, emails, headers={"X-Forwarded-For": "10.0.0.1"})
    assert first[-1] == 429
    second = await _attempts(client, emails[:1], headers={"X-Forwarded-For": "10.0.0.2"})
    assert second == [401]


async def test_login_verifies_the_password_off_the_event_loop(
    client: AsyncClient, admin_user: User, monkeypatch
):
    from api.services import auth as auth_service

    offloaded = []
    real = auth_service.run_in_threadpool

    async def spy(func, *args):
        offloaded.append(func)
        return await real(func, *args)

    monkeypatch.setattr(auth_service, "run_in_threadpool", spy)
    resp = await client.post(
        "/auth/login", json={"email": "admin@test.local", "password": "secret"}
    )
    assert resp.status_code == 200
    assert offloaded == [auth_service.verify_password]


async def test_oidc_sign_in_is_not_limited(client: AsyncClient):
    from api.services.login_limiter import PER_SOURCE

    emails = [f"user{i}@test.local" for i in range(PER_SOURCE + 1)]
    assert (await _attempts(client, emails))[-1] == 429

    resp = await client.get("/auth/oidc/unknown/login")
    assert resp.status_code != 429


async def test_me_with_session(client: AsyncClient, admin_user: User):
    login = await client.post(
        "/auth/login", json={"email": "admin@test.local", "password": "secret"}
    )
    assert login.status_code == 200
    resp = await client.get("/me")
    assert resp.status_code == 200
    assert resp.json()["email"] == "admin@test.local"


async def test_me_no_cookie(client: AsyncClient):
    resp = await client.get("/me")
    assert resp.status_code == 401


@pytest.fixture
async def member(db_session):
    user = User(
        email="member@test.local",
        password_hash=hash_password("secret"),
        name="Member",
        role="user",
    )
    db_session.add(user)
    await db_session.commit()
    return user


async def _login_member(client: AsyncClient) -> None:
    resp = await client.post(
        "/auth/login", json={"email": "member@test.local", "password": "secret"}
    )
    assert resp.status_code == 200


async def test_me_has_no_navigation_choice_until_one_is_made(client: AsyncClient, member: User):
    await _login_member(client)

    assert (await client.get("/me")).json()["sidebar"] is None


async def test_patch_me_saves_the_navigation_mode(client: AsyncClient, member: User):
    await _login_member(client)

    resp = await client.patch("/me", json={"sidebar": "collapsed"})

    assert resp.status_code == 200
    assert resp.json()["sidebar"] == "collapsed"
    assert (await client.get("/me")).json()["sidebar"] == "collapsed"


async def test_patch_me_null_returns_to_the_default(client: AsyncClient, member: User):
    await _login_member(client)
    await client.patch("/me", json={"sidebar": "hover"})

    resp = await client.patch("/me", json={"sidebar": None})

    assert resp.status_code == 200
    assert resp.json()["sidebar"] is None


async def test_patch_me_leaves_unsent_fields_alone(client: AsyncClient, member: User):
    await _login_member(client)
    await client.patch("/me", json={"sidebar": "hover"})

    resp = await client.patch("/me", json={})

    assert resp.status_code == 200
    assert resp.json()["sidebar"] == "hover"


async def test_patch_me_rejects_an_unknown_mode(client: AsyncClient, member: User):
    await _login_member(client)

    resp = await client.patch("/me", json={"sidebar": "floating"})

    assert resp.status_code == 422


async def test_patch_me_saves_the_theme(client: AsyncClient, member: User):
    await _login_member(client)
    assert (await client.get("/me")).json()["theme"] == "system"

    resp = await client.patch("/me", json={"theme": "dark"})

    assert resp.status_code == 200
    assert resp.json()["theme"] == "dark"
    assert (await client.get("/me")).json()["theme"] == "dark"


async def test_patch_me_null_puts_the_theme_back_to_system(client: AsyncClient, member: User):
    await _login_member(client)
    await client.patch("/me", json={"theme": "light", "sidebar": "hover"})

    resp = await client.patch("/me", json={"theme": None})

    assert resp.status_code == 200
    assert resp.json()["theme"] == "system"
    assert resp.json()["sidebar"] == "hover"


async def test_patch_me_rejects_an_unknown_theme(client: AsyncClient, member: User):
    await _login_member(client)

    resp = await client.patch("/me", json={"theme": "neon"})

    assert resp.status_code == 422
    assert (await client.get("/me")).json()["theme"] == "system"


async def test_patch_me_cannot_change_role(client: AsyncClient, member: User, db_session):
    await _login_member(client)

    resp = await client.patch("/me", json={"role": "admin", "is_active": True})

    assert resp.status_code == 422
    await db_session.refresh(member)
    assert member.role == "user"


async def test_patch_me_needs_a_credential(client: AsyncClient):
    resp = await client.patch("/me", json={"sidebar": "collapsed"})

    assert resp.status_code == 401


async def test_logout_clears_session(client: AsyncClient, admin_user: User):
    await client.post("/auth/login", json={"email": "admin@test.local", "password": "secret"})
    resp = await client.post("/auth/logout")
    assert resp.status_code == 204
    me = await client.get("/me")
    assert me.status_code == 401


async def test_login_returns_permissions(client: AsyncClient, admin_user: User):
    resp = await client.post(
        "/auth/login", json={"email": "admin@test.local", "password": "secret"}
    )
    assert resp.status_code == 200
    assert "users:manage" in resp.json()["permissions"]


async def test_methods_local_only_by_default(client: AsyncClient):
    resp = await client.get("/auth/methods")
    assert resp.status_code == 200
    data = resp.json()
    assert data["local"] is True
    assert data["ldap"] is False
    assert data["oidc_providers"] == []


async def test_inactive_user_cannot_login(client: AsyncClient, db_session, admin_user: User):
    admin_user.is_active = False
    db_session.add(admin_user)
    await db_session.commit()
    resp = await client.post(
        "/auth/login", json={"email": "admin@test.local", "password": "secret"}
    )
    assert resp.status_code == 401


async def test_deactivating_user_blocks_live_session(
    client: AsyncClient, db_session, admin_user: User
):
    await client.post("/auth/login", json={"email": "admin@test.local", "password": "secret"})
    assert (await client.get("/me")).status_code == 200
    admin_user.is_active = False
    db_session.add(admin_user)
    await db_session.commit()
    assert (await client.get("/me")).status_code == 401


# --- Self-service PAT issuance (POST /me/pats) ------------------------------


async def _login(client: AsyncClient) -> None:
    resp = await client.post(
        "/auth/login", json={"email": "admin@test.local", "password": "secret"}
    )
    assert resp.status_code == 200


async def test_issue_own_pat_returns_a_usable_token(client: AsyncClient, admin_user: User):
    await _login(client)
    resp = await client.post("/me/pats", json={})
    assert resp.status_code == 201
    body = resp.json()
    assert body["token"].startswith(PAT_PREFIX)
    assert body["expires_at"] is not None

    # The whole point: the token authenticates as the issuing user on its own.
    client.cookies.clear()
    me = await client.get("/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200
    assert me.json()["email"] == "admin@test.local"


async def test_issue_own_pat_stores_only_a_hash(client: AsyncClient, db_session, admin_user: User):
    await _login(client)
    token = (await client.post("/me/pats", json={})).json()["token"]

    cred = (
        await db_session.execute(
            select(Credential).where(Credential.user_id == admin_user.id, Credential.kind == "pat")
        )
    ).scalar_one()
    assert cred.token is None
    assert cred.token_hash == hash_token(token)


async def test_issue_own_pat_honours_expires_in_days(client: AsyncClient, admin_user: User):
    await _login(client)
    resp = await client.post("/me/pats", json={"expires_in_days": 7})
    assert resp.status_code == 201
    expires_at = datetime.fromisoformat(resp.json()["expires_at"])
    assert timedelta(days=6) < expires_at - datetime.now(tz=UTC) <= timedelta(days=7)


@pytest.mark.parametrize("days", [0, -1, 366])
async def test_issue_own_pat_rejects_an_unbounded_expiry(
    client: AsyncClient, admin_user: User, days: int
):
    """Self-service tokens are always bounded, unlike the admin-issued form."""
    await _login(client)
    resp = await client.post("/me/pats", json={"expires_in_days": days})
    assert resp.status_code == 422


async def test_a_pat_cannot_mint_another_pat(client: AsyncClient, admin_user: User):
    """The reason this route is cookie-only: a token that mints tokens would
    outlive its own revocation."""
    await _login(client)
    token = (await client.post("/me/pats", json={})).json()["token"]

    client.cookies.clear()
    resp = await client.post("/me/pats", json={}, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403
    assert resp.json()["error"] == "session_required"


async def test_issue_own_pat_requires_authentication(client: AsyncClient):
    resp = await client.post("/me/pats", json={})
    assert resp.status_code == 401


async def test_issue_own_pat_declares_cookie_auth_only(client: AsyncClient):
    """A generated client must not offer a credential the route rejects."""
    spec = (await client.get("/openapi.json")).json()
    operation = spec["paths"]["/me/pats"]["post"]
    assert operation["security"] == [{"cookieAuth": []}]
    assert operation["operationId"] == "issue_own_pat"


# --- Listing and revoking your own tokens ----------------------------------


async def _issue(client: AsyncClient) -> str:
    resp = await client.post("/me/pats", json={})
    assert resp.status_code == 201
    return resp.json()["token"]


async def test_own_pats_lists_metadata_only(client: AsyncClient, admin_user: User):
    """A token is shown once, at creation. Only its hash is stored, so a listing
    could not return it even if it wanted to -- the same contract GitHub and
    GitLab publish."""
    await _login(client)
    token = await _issue(client)

    resp = await client.get("/me/pats")
    assert resp.status_code == 200
    rows = resp.json()
    assert len(rows) == 1
    assert set(rows[0]) == {"id", "created_at", "expires_at", "current"}
    assert token not in resp.text


async def test_the_token_making_the_request_is_marked_current(
    client: AsyncClient, admin_user: User
):
    """Three hashes look alike; without this a caller cannot tell whose expiry
    is about to break them.

    Asserted by id rather than by position: two tokens minted in the same clock
    tick tie on ``created_at``, so which sorts first is decided by the id
    tie-break and is not the creation order.
    """
    await _login(client)
    first = (await client.post("/me/pats", json={})).json()
    await client.post("/me/pats", json={})
    client.cookies.clear()

    rows = (
        await client.get("/me/pats", headers={"Authorization": f"Bearer {first['token']}"})
    ).json()
    assert len(rows) == 2
    current = [row for row in rows if row["current"]]
    assert [row["id"] for row in current] == [first["id"]]


async def test_a_cookie_caller_marks_no_token_current(client: AsyncClient, admin_user: User):
    await _login(client)
    await _issue(client)
    rows = (await client.get("/me/pats")).json()
    assert [row["current"] for row in rows] == [False]


async def test_own_pats_never_shows_another_users_tokens(
    client: AsyncClient, db_session, admin_user: User
):
    other = User(email="other@test.local", password_hash=hash_password("x"), name="Other")
    db_session.add(other)
    await db_session.commit()
    db_session.add(Credential(user_id=other.id, kind="pat", token_hash=hash_token("dh_pat_theirs")))
    await db_session.commit()

    await _login(client)
    assert (await client.get("/me/pats")).json() == []


async def test_a_bearer_token_may_list_its_own(client: AsyncClient, admin_user: User):
    """Unlike issuing: `dh auth status` runs on the stored token and must be able
    to warn about that token's expiry."""
    await _login(client)
    token = await _issue(client)
    client.cookies.clear()
    resp = await client.get("/me/pats", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200


async def test_a_token_can_revoke_itself(client: AsyncClient, admin_user: User):
    """Revoking only ever removes access, so a bearer caller cannot escalate with
    it -- and a token able to retire itself is worth more than the nuisance of
    one retiring its siblings."""
    await _login(client)
    token = await _issue(client)
    pat_id = (await client.get("/me/pats")).json()[0]["id"]
    client.cookies.clear()

    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.delete(f"/me/pats/{pat_id}", headers=headers)).status_code == 204
    # It stops authenticating immediately.
    assert (await client.get("/me", headers=headers)).status_code == 401


async def test_revoking_leaves_the_other_tokens_alone(client: AsyncClient, admin_user: User):
    """Revoke by the id the issuing call returned, not by list position: the
    listing ties on `created_at` and is ordered by the id tie-break."""
    await _login(client)
    doomed = (await client.post("/me/pats", json={})).json()
    keep = (await client.post("/me/pats", json={})).json()

    assert (await client.delete(f"/me/pats/{doomed['id']}")).status_code == 204
    client.cookies.clear()
    headers = {"Authorization": f"Bearer {keep['token']}"}
    assert (await client.get("/me", headers=headers)).status_code == 200
    assert (
        await client.get("/me", headers={"Authorization": f"Bearer {doomed['token']}"})
    ).status_code == 401


async def test_revoking_someone_elses_token_is_a_404_not_a_403(
    client: AsyncClient, db_session, admin_user: User
):
    """A 403 would confirm the token exists."""
    other = User(email="other2@test.local", password_hash=hash_password("x"), name="Other")
    db_session.add(other)
    await db_session.commit()
    theirs = Credential(user_id=other.id, kind="pat", token_hash=hash_token("dh_pat_theirs2"))
    db_session.add(theirs)
    await db_session.commit()
    await db_session.refresh(theirs)

    await _login(client)
    assert (await client.delete(f"/me/pats/{theirs.id}")).status_code == 404
    # And it still works, so the refusal was real.
    assert await db_session.get(Credential, theirs.id) is not None


async def test_revoking_an_unknown_token_is_a_404(client: AsyncClient, admin_user: User):
    await _login(client)
    resp = await client.delete("/me/pats/11111111-1111-1111-1111-111111111111")
    assert resp.status_code == 404


async def test_listing_own_pats_requires_authentication(client: AsyncClient):
    assert (await client.get("/me/pats")).status_code == 401


# --- Gaps the review found ------------------------------------------------


@pytest.fixture
async def plain_user(db_session):
    """A user with no global permissions -- the feature's actual audience."""
    user = User(
        email="analyst@test.local",
        password_hash=hash_password("secret"),
        name="Analyst",
        role="user",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


async def test_a_user_with_no_permissions_can_issue_their_own(
    client: AsyncClient, plain_user: User
):
    """Every other test signs in as an admin, so a route accidentally wrapped in
    `require_permission` would not have been noticed."""
    login = await client.post(
        "/auth/login", json={"email": "analyst@test.local", "password": "secret"}
    )
    assert login.status_code == 200
    assert (await client.post("/me/pats", json={})).status_code == 201
    assert len((await client.get("/me/pats")).json()) == 1


async def test_revoking_a_session_credential_by_id_is_refused(
    client: AsyncClient, db_session, admin_user: User
):
    """The scoping filters on `kind` as well as owner: session and agent
    credentials share this table, and an id-only lookup would reach them."""
    await _login(client)
    session_cred = (
        await db_session.execute(
            select(Credential).where(
                Credential.user_id == admin_user.id, Credential.kind == "session"
            )
        )
    ).scalar_one()

    assert (await client.delete(f"/me/pats/{session_cred.id}")).status_code == 404
    assert await db_session.get(Credential, session_cred.id) is not None
    # And the session still works, so nothing was quietly broken.
    assert (await client.get("/me")).status_code == 200


async def test_self_issuance_is_capped(client: AsyncClient, admin_user: User):
    """Self-issuance needs no permission, so without a ceiling any signed-in
    caller can mint credentials without bound -- and they outlive the session."""
    await _login(client)
    for _ in range(pats.MAX_LIVE_PATS):
        assert (await client.post("/me/pats", json={})).status_code == 201

    refused = await client.post("/me/pats", json={})
    assert refused.status_code == 409
    assert refused.json()["error"] == "too_many_tokens"
    # Revoking one makes room again.
    first = (await client.get("/me/pats")).json()[0]["id"]
    assert (await client.delete(f"/me/pats/{first}")).status_code == 204
    assert (await client.post("/me/pats", json={})).status_code == 201


async def test_a_service_account_token_cannot_reach_me_pats(
    client: AsyncClient, db_session, admin_user: User
):
    """Its tokens are issued by an admin at different trust levels; a low-trust
    one must not be able to revoke a high-trust sibling."""
    account = User(
        email="ci@service-account.local",
        name="ci",
        role="user",
        auth_provider=SERVICE_ACCOUNT_PROVIDER,
    )
    db_session.add(account)
    await db_session.commit()
    _, token = await pats.issue(db_session, account.id, expires_in_days=90)

    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.get("/me/pats", headers=headers)).status_code == 403
    revoke = await client.delete(f"/me/pats/{uuid.uuid4()}", headers=headers)
    assert revoke.status_code == 403
    assert revoke.json()["error"] == "service_account_tokens_are_managed"


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
async def test_the_bearer_scheme_is_matched_case_insensitively(
    client: AsyncClient, admin_user: User, scheme: str
):
    """RFC 9110 makes it case-insensitive. A lowercase `bearer` used to fall
    through to the cookie branch, so a caller sending both got the request the
    guard exists to refuse."""
    await _login(client)
    token = await _issue(client)

    # The cookie is still present: the guard must refuse on the header alone.
    refused = await client.post("/me/pats", json={}, headers={"Authorization": f"{scheme} {token}"})
    assert refused.status_code == 403
    assert refused.json()["error"] == "session_required"

    # And it authenticates the same way whatever the case.
    client.cookies.clear()
    me = await client.get("/me", headers={"Authorization": f"{scheme} {token}"})
    assert me.status_code == 200


# --- what a sign-in may send ----------------------------------------------------


@pytest.mark.parametrize("field", [{"email": "a" * 321}, {"password": "p" * 1025}])
async def test_an_overlong_sign_in_field_is_refused(client: AsyncClient, field):
    body = {"email": "admin@test.local", "password": "secret"} | field
    resp = await client.post("/auth/login", json=body)
    assert resp.status_code == 422


@pytest.mark.parametrize("path", ["/auth/login", "/setup/admin"])
async def test_an_oversized_sign_in_body_is_refused(client: AsyncClient, path):
    async def chunks():
        for _ in range(5):
            yield b" " * 4096

    for content in (b" " * (16 * 1024 + 1), chunks()):
        resp = await client.post(path, content=content)
        assert resp.status_code == 413, resp.text


async def test_a_long_password_is_wrong_rather_than_an_error(client: AsyncClient, admin_user: User):
    resp = await client.post(
        "/auth/login", json={"email": "admin@test.local", "password": "é" * 37}
    )
    assert resp.status_code == 401


async def test_a_local_password_has_to_fit_its_hash(client: AsyncClient, admin_user: User):
    await client.post("/auth/login", json={"email": "admin@test.local", "password": "secret"})
    new = {"email": "long@test.local", "name": "Long"}
    refused = await client.post("/admin/users", json=new | {"password": "é" * 37})
    assert refused.status_code == 422
    assert "at most 72 bytes" in refused.text

    created = await client.post("/admin/users", json=new | {"password": "é" * 36})
    assert created.status_code == 201, created.text
    resp = await client.post("/auth/login", json={"email": "long@test.local", "password": "é" * 36})
    assert resp.status_code == 200
