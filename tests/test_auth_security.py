from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError

from middleware.auth import AuthSettings, auth_settings, create_access_token, get_current_user, require_admin


def test_jwt_secret_is_required_and_minimum_length(monkeypatch):
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValidationError):
        AuthSettings(_env_file=None)

    with pytest.raises(ValidationError):
        AuthSettings(_env_file=None, JWT_SECRET="too-short")


def test_valid_token_contains_authenticated_identity_and_role():
    token = create_access_token({"sub": "25", "role": "customer"})
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    user = get_current_user(credentials)

    assert user["sub"] == "25"
    assert user["role"] == "customer"


@pytest.mark.parametrize(
    ("credentials", "expected_detail"),
    [
        (None, "Missing or invalid Authorization header"),
        (
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="invalid-token"),
            "Invalid token",
        ),
    ],
)
def test_missing_or_invalid_token_is_rejected(credentials, expected_detail):
    with pytest.raises(HTTPException) as error:
        get_current_user(credentials)

    assert error.value.status_code == 401
    assert error.value.detail == expected_detail


def test_expired_token_is_rejected():
    token = jwt.encode(
        {
            "sub": "25",
            "role": "admin",
            "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
        },
        auth_settings.JWT_SECRET,
        algorithm=auth_settings.JWT_ALGORITHM,
    )
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    with pytest.raises(HTTPException) as error:
        get_current_user(credentials)

    assert error.value.status_code == 401
    assert error.value.detail == "Token has expired"


def test_customer_role_cannot_use_admin_dependency():
    with pytest.raises(HTTPException) as error:
        require_admin({"sub": "25", "role": "customer"})

    assert error.value.status_code == 403
