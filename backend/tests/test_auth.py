from __future__ import annotations

import re

from app.core import totp
from app.integrations.email import outbox
from tests.conftest import PASSWORD, register

API = "/api/v1"


def _login(client, email="owner@demo.in", password=PASSWORD, **extra):
    return client.post(f"{API}/auth/login", json={"email": email, "password": password, **extra})


def test_register_creates_org_branch_and_owner(client):
    headers = register(client)
    me = client.get(f"{API}/auth/me", headers=headers).json()
    assert me["organization_name"] == "Demo Pharmacy"
    assert "subscription:manage" in me["permissions"]
    assert me["roles"][0]["role_code"] == "org_owner"
    branches = client.get(f"{API}/branches", headers=headers).json()
    assert [b["code"] for b in branches] == ["BLR01"]


def test_register_rejects_weak_password_and_bad_gstin(client):
    r = client.post(
        f"{API}/auth/register",
        json={"organization_name": "X", "full_name": "Ab", "email": "a@b.in", "password": "short"},
    )
    assert r.status_code == 422
    r = client.post(
        f"{API}/auth/register",
        json={
            "organization_name": "Xy",
            "full_name": "Ab",
            "email": "a@b.in",
            "password": PASSWORD,
            "gstin": "29ABCDE1234F1Z0",
        },
    )
    assert r.status_code == 422


def test_duplicate_email_conflict(client):
    register(client)
    r = client.post(
        f"{API}/auth/register",
        json={"organization_name": "Other", "full_name": "Ab", "email": "OWNER@demo.in", "password": PASSWORD},
    )
    assert r.status_code == 409


def test_login_refresh_rotation_and_reuse_detection(client):
    register(client)
    tokens = _login(client).json()
    r1 = client.post(f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r1.status_code == 200
    # Reusing the old refresh token revokes the session.
    r2 = client.post(f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r2.status_code == 401
    r3 = client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {r1.json()['access_token']}"})
    assert r3.status_code == 401 and r3.json()["code"] == "session_revoked"


def test_wrong_password_lockout(client):
    register(client)
    for _ in range(5):
        assert _login(client, password="Wrong!Passw0rd").status_code == 401
    r = _login(client)
    assert r.status_code == 401 and r.json()["code"] == "account_locked"


def test_logout_revokes_access_token(client):
    headers = register(client)
    assert client.post(f"{API}/auth/logout", headers=headers).status_code == 200
    assert client.get(f"{API}/auth/me", headers=headers).status_code == 401


def test_password_reset_flow_revokes_sessions(client):
    headers = register(client)
    outbox.clear()
    assert client.post(f"{API}/auth/forgot-password", json={"email": "owner@demo.in"}).status_code == 200
    token = re.search(r"token=([\w\-]+)", outbox[-1].body).group(1)
    r = client.post(f"{API}/auth/reset-password", json={"token": token, "new_password": "N3w!Password99"})
    assert r.status_code == 200
    assert client.get(f"{API}/auth/me", headers=headers).status_code == 401
    assert _login(client, password="N3w!Password99").status_code == 200
    # token is single-use
    assert (
        client.post(f"{API}/auth/reset-password", json={"token": token, "new_password": "An0ther!Pass99"}).status_code
        == 422
    )


def test_forgot_password_does_not_enumerate(client):
    r = client.post(f"{API}/auth/forgot-password", json={"email": "nobody@x.in"})
    assert r.status_code == 200


def test_mfa_enrolment_and_login(client):
    headers = register(client)
    setup = client.post(f"{API}/auth/mfa/setup", headers=headers).json()
    code = totp.now_code(setup["secret"])
    assert (
        client.post(
            f"{API}/auth/mfa/enable", headers=headers, json={"secret": setup["secret"], "code": code}
        ).status_code
        == 200
    )
    assert _login(client).json()["code"] == "mfa_required"
    assert _login(client, otp=totp.now_code(setup["secret"])).status_code == 200


def test_invite_accept_and_permission_enforcement(client):
    headers = register(client)
    r = client.post(
        f"{API}/users",
        headers=headers,
        json={"email": "staff@demo.in", "full_name": "Counter Staff", "roles": [{"role_code": "pharmacy_staff"}]},
    )
    assert r.status_code == 201, r.text
    token = re.search(r"token=([\w\-]+)", outbox[-1].body).group(1)
    assert client.post(f"{API}/auth/accept-invite", json={"token": token, "password": PASSWORD}).status_code == 200
    staff = {"Authorization": f"Bearer {_login(client, 'staff@demo.in').json()['access_token']}"}
    # Staff cannot manage users or read audit logs.
    assert client.get(f"{API}/audit-logs", headers=staff).status_code == 403
    assert (
        client.post(
            f"{API}/users",
            headers=staff,
            json={"email": "x@demo.in", "full_name": "X Y", "roles": [{"role_code": "pharmacist"}]},
        ).status_code
        == 403
    )


def test_suspension_revokes_access(client):
    headers = register(client)
    uid = client.post(
        f"{API}/users",
        headers=headers,
        json={"email": "p@demo.in", "full_name": "Pharma Cist", "roles": [{"role_code": "pharmacist"}]},
    ).json()["id"]
    token = re.search(r"token=([\w\-]+)", outbox[-1].body).group(1)
    client.post(f"{API}/auth/accept-invite", json={"token": token, "password": PASSWORD})
    ph = {"Authorization": f"Bearer {_login(client, 'p@demo.in').json()['access_token']}"}
    assert client.get(f"{API}/auth/me", headers=ph).status_code == 200
    assert client.post(f"{API}/users/{uid}/status", headers=headers, json={"status": "suspended"}).status_code == 200
    assert client.get(f"{API}/auth/me", headers=ph).status_code == 401


def test_cannot_grant_owner_without_owner_rights(client):
    headers = register(client)
    client.post(
        f"{API}/users",
        headers=headers,
        json={"email": "adm@demo.in", "full_name": "Admin Person", "roles": [{"role_code": "pharmacy_admin"}]},
    )
    token = re.search(r"token=([\w\-]+)", outbox[-1].body).group(1)
    client.post(f"{API}/auth/accept-invite", json={"token": token, "password": PASSWORD})
    adm = {"Authorization": f"Bearer {_login(client, 'adm@demo.in').json()['access_token']}"}
    r = client.post(
        f"{API}/users",
        headers=adm,
        json={"email": "evil@demo.in", "full_name": "Evil Twin", "roles": [{"role_code": "org_owner"}]},
    )
    assert r.status_code == 403
