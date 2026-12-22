from uuid import uuid4

from fastapi.security import HTTPAuthorizationCredentials
from passlib.context import CryptContext

from App.rider.router import router
from middleware.auth import get_current_user
from module.rider import Rider


def test_rider_login_rejects_bad_password_and_issues_rider_token(fake_session, client_factory):
    rider = Rider(
        id=9,
        name="Test Rider",
        email="rider@example.com",
        phone="12345678",
        password_hash=CryptContext(schemes=["bcrypt"]).hash("safe-password"),
        vehicle_type="Bike",
        public_id=uuid4(),
    )
    fake_session.scalar_result = rider

    with client_factory(router, fake_session) as client:
        bad_login = client.post(
            "/rider/login",
            json={"email": rider.email, "password": "incorrect"},
        )
        assert bad_login.status_code == 401

        login = client.post(
            "/rider/login",
            json={"email": rider.email, "password": "safe-password"},
        )
        assert login.status_code == 200
        assert login.json()["public_id"] == str(rider.public_id)

    token = login.json()["access_token"]
    user = get_current_user(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))
    assert user["sub"] == "9"
    assert user["role"] == "rider"
