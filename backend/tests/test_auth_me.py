import uuid

from jose import jwt

SECRET = "dev-secret-change-later"
ALG = "HS256"


def make_token():
    return jwt.encode(
        {"sub": "user_123", "email": "user@privia.app"},
        SECRET,
        algorithm=ALG,
    )


def test_me_unauthenticated(client):
    res = client.get("/api/auth/me")
    assert res.status_code == 401


def test_me_authenticated(client):
    token = make_token()
    res = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert res.status_code == 200
    data = res.json()

    assert data["id"] == "user_123"
    assert data["email"] == "user@privia.app"


def test_login_sets_auth_cookie_and_me_accepts_cookie(client):
    email = f"cookie-{uuid.uuid4()}@privia.app"
    password = "test1234"

    signup_res = client.post(
        "/api/auth/signup",
        json={"email": email, "password": password, "full_name": "Cookie User"},
    )
    assert signup_res.status_code == 201

    login_res = client.post(
        "/api/auth/login",
        data={"username": email, "password": password},
    )
    assert login_res.status_code == 200
    assert "auth-token" in login_res.cookies

    me_res = client.get("/api/auth/me")
    assert me_res.status_code == 200
    assert me_res.json()["email"] == email

    logout_res = client.post("/api/auth/logout")
    assert logout_res.status_code == 204
