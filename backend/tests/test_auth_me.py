from jose import jwt

from app.core.config import settings
from app.core.security import ALGORITHM
from tests.conftest import signup_and_login


def test_me_unauthenticated(client):
    assert client.get("/api/auth/me").status_code == 401


def test_me_authenticated(client):
    session = signup_and_login(client, "me")
    res = client.get("/api/auth/me", headers=session["headers"])
    assert res.status_code == 200
    body = res.json()
    assert body["email"] == session["email"]


def test_signup_creates_personal_organization(client):
    a = signup_and_login(client, "org-a")
    b = signup_and_login(client, "org-b")
    org_a = client.get("/api/auth/me", headers=a["headers"]).json()["organization_id"]
    org_b = client.get("/api/auth/me", headers=b["headers"]).json()["organization_id"]
    assert org_a and org_b and org_a != org_b


def test_validly_signed_token_for_unknown_user_is_rejected(client):
    token = jwt.encode({"sub": "ghost", "email": "ghost@privia.app"}, settings.secret_key, algorithm=ALGORITHM)
    res = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 401


def test_login_sets_auth_cookie_and_me_accepts_cookie(client):
    session = signup_and_login(client, "cookie")
    login_res = client.post("/api/auth/login", data={"username": session["email"], "password": "test1234"})
    assert login_res.status_code == 200
    assert "auth-token" in login_res.cookies

    me_res = client.get("/api/auth/me")
    assert me_res.status_code == 200
    assert me_res.json()["email"] == session["email"]

    assert client.post("/api/auth/logout").status_code == 204
    client.cookies.clear()
