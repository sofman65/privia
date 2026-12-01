from datetime import timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from fastapi.security import OAuth2PasswordRequestForm
from jose import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import utcnow
from app.core.deps import get_db
from app.core.security import (
    ALGORITHM,
    clear_auth_cookie,
    create_access_token,
    decode_jwt,
    extract_token,
    hash_password,
    set_auth_cookie,
    verify_password,
)
from app.models.organization import Organization
from app.models.user import User
from app.schemas.auth import LoginResponse, SignupRequest, UserProfile

router = APIRouter(tags=["auth"])

OAUTH_STATE_COOKIE = "oauth-state"


def _user_payload(user: User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "organization_id": user.organization_id,
    }


async def _user_by_email(db: AsyncSession, email: str) -> User | None:
    result = await db.execute(select(User).where(User.email == email))
    return result.scalar_one_or_none()


def _new_user_with_org(db: AsyncSession, *, email: str, full_name: str | None, **fields) -> User:
    """Every user gets a personal organization (tenant) on creation."""
    org = Organization(name=f"{full_name or email}'s workspace")
    db.add(org)
    user = User(email=email, full_name=full_name, organization=org, **fields)
    db.add(user)
    return user


def _login_response(user: User, response: Response) -> LoginResponse:
    token = create_access_token(user.id, user.email)
    set_auth_cookie(response, token)
    return LoginResponse(
        access_token=token,
        token_type="bearer",
        user=_user_payload(user),
    )


def _oauth_config(provider: str) -> tuple[str, str]:
    if provider == "github" and settings.github_client_id and settings.github_client_secret:
        return settings.github_client_id, settings.github_client_secret
    if provider == "google" and settings.google_client_id and settings.google_client_secret:
        return settings.google_client_id, settings.google_client_secret
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"{provider} OAuth is not configured",
    )


def _redirect_uri(request: Request, provider: str) -> str:
    return f"{str(request.base_url).rstrip('/')}/api/auth/oauth/{provider}/callback"


def _create_oauth_state(provider: str) -> str:
    payload = {
        "purpose": "oauth",
        "provider": provider,
        "exp": utcnow() + timedelta(minutes=10),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM)


def _validate_oauth_state(provider: str, state: str | None, cookie_state: str | None) -> None:
    if not state or not cookie_state or state != cookie_state:
        raise HTTPException(status_code=400, detail="Invalid OAuth state")

    payload = decode_jwt(state)
    if payload.get("purpose") != "oauth" or payload.get("provider") != provider:
        raise HTTPException(status_code=400, detail="Invalid OAuth state")


async def _get_or_create_oauth_user(
    db: AsyncSession,
    *,
    provider: str,
    provider_account_id: str,
    email: str,
    full_name: str | None = None,
    avatar_url: str | None = None,
) -> User:
    user = await _user_by_email(db, email)
    if user:
        if not user.provider:
            user.provider = provider
            user.provider_account_id = provider_account_id
        if avatar_url:
            user.avatar_url = avatar_url
        if full_name and not user.full_name:
            user.full_name = full_name
        await db.commit()
        return user

    user = _new_user_with_org(
        db,
        email=email,
        full_name=full_name,
        password_hash="",
        provider=provider,
        provider_account_id=provider_account_id,
        avatar_url=avatar_url,
    )
    await db.commit()
    return user


@router.post(
    "/login",
    response_model=LoginResponse,
    summary="Login",
)
async def login(
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
):
    user = await _user_by_email(db, form_data.username)
    if not user or not user.password_hash or not verify_password(form_data.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid email or password",
        )

    return _login_response(user, response)


@router.post(
    "/signup",
    status_code=status.HTTP_201_CREATED,
    summary="Signup",
)
async def signup(
    payload: SignupRequest,
    db: AsyncSession = Depends(get_db),
):
    existing = await _user_by_email(db, payload.email)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered",
        )

    user = _new_user_with_org(
        db,
        email=payload.email,
        full_name=payload.full_name,
        password_hash=hash_password(payload.password),
    )
    await db.commit()

    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
    }


@router.get(
    "/me",
    response_model=UserProfile,
    summary="Current user",
)
async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    token = extract_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    payload = decode_jwt(token)

    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid token payload")

    # A valid signature is not enough: the user must still exist.
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="User no longer exists")

    return UserProfile(**_user_payload(user))


@router.post(
    "/oauth",
    status_code=status.HTTP_410_GONE,
    summary="Deprecated OAuth token exchange",
)
async def oauth_exchange_deprecated():
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="OAuth is handled by FastAPI redirect/callback routes.",
    )


@router.get("/oauth/{provider}/login", summary="Start OAuth login")
async def oauth_login(provider: str, request: Request):
    client_id, _ = _oauth_config(provider)
    state = _create_oauth_state(provider)
    redirect_uri = _redirect_uri(request, provider)

    if provider == "github":
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "read:user user:email",
            "state": state,
        }
        url = f"https://github.com/login/oauth/authorize?{urlencode(params)}"
    elif provider == "google":
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "prompt": "select_account",
        }
        url = f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"
    else:
        raise HTTPException(status_code=404, detail="OAuth provider not supported")

    response = RedirectResponse(url)
    response.set_cookie(
        OAUTH_STATE_COOKIE,
        state,
        max_age=600,
        httponly=True,
        secure=settings.env == "production",
        samesite="lax",
        path="/api/auth/oauth",
    )
    return response


@router.get("/oauth/{provider}/callback", summary="Complete OAuth login")
async def oauth_callback(
    provider: str,
    request: Request,
    code: str | None = None,
    state: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    client_id, client_secret = _oauth_config(provider)
    _validate_oauth_state(provider, state, request.cookies.get(OAUTH_STATE_COOKIE))
    redirect_uri = _redirect_uri(request, provider)

    if not code:
        raise HTTPException(status_code=400, detail="Missing OAuth code")

    async with httpx.AsyncClient(timeout=10) as client:
        if provider == "github":
            token_res = await client.post(
                "https://github.com/login/oauth/access_token",
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                },
                headers={"Accept": "application/json"},
            )
            token_res.raise_for_status()
            access_token = token_res.json().get("access_token")
            if not access_token:
                raise HTTPException(status_code=400, detail="OAuth token exchange failed")

            headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
            profile = await client.get("https://api.github.com/user", headers=headers)
            profile.raise_for_status()
            profile_data = profile.json()

            email = profile_data.get("email")
            if not email:
                emails = await client.get("https://api.github.com/user/emails", headers=headers)
                emails.raise_for_status()
                primary = next(
                    (
                        item
                        for item in emails.json()
                        if item.get("primary") and item.get("verified") and item.get("email")
                    ),
                    None,
                )
                email = primary.get("email") if primary else None

            if not email:
                raise HTTPException(status_code=400, detail="GitHub account has no verified email")

            user = await _get_or_create_oauth_user(
                db,
                provider="github",
                provider_account_id=str(profile_data["id"]),
                email=email,
                full_name=profile_data.get("name") or profile_data.get("login"),
                avatar_url=profile_data.get("avatar_url"),
            )
        elif provider == "google":
            token_res = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            token_res.raise_for_status()
            access_token = token_res.json().get("access_token")
            if not access_token:
                raise HTTPException(status_code=400, detail="OAuth token exchange failed")

            profile = await client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            profile.raise_for_status()
            profile_data = profile.json()
            if not profile_data.get("email") or profile_data.get("email_verified") is False:
                raise HTTPException(status_code=400, detail="Google account email is not verified")

            user = await _get_or_create_oauth_user(
                db,
                provider="google",
                provider_account_id=str(profile_data["sub"]),
                email=profile_data["email"],
                full_name=profile_data.get("name"),
                avatar_url=profile_data.get("picture"),
            )
        else:
            raise HTTPException(status_code=404, detail="OAuth provider not supported")

    token = create_access_token(user.id, user.email)
    redirect = RedirectResponse(f"{settings.frontend_url.rstrip('/')}/app")
    set_auth_cookie(redirect, token)
    redirect.delete_cookie(OAUTH_STATE_COOKIE, path="/api/auth/oauth")
    return redirect


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Logout")
async def logout(response: Response):
    clear_auth_cookie(response)
