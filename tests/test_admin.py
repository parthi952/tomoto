from App.admin.router import router
from middleware.auth import create_access_token
from module.admin import Admin


def test_admin_creation_requires_admin_and_hashes_password(fake_session, client_factory):
    db = fake_session
    with client_factory(router, db) as client:
        payload = {
            "name": "New Admin",
            "email": "new-admin@example.com",
            "password": "safe-password",
            "role": "superuser",
        }

        assert client.post("/admin/register", json=payload).status_code == 401

        customer_token = create_access_token({"sub": "10", "role": "customer"})
        response = client.post(
            "/admin/register",
            json=payload,
            headers={"Authorization": f"Bearer {customer_token}"},
        )
        assert response.status_code == 403

        admin_token = create_access_token({"sub": "1", "role": "admin"})
        response = client.post(
            "/admin/register",
            json=payload,
            headers={"Authorization": f"Bearer {admin_token}"},
        )

    assert response.status_code == 201
    assert "password" not in response.json()
    assert response.json()["role"] == "admin"
    created_admin = db.added[0]
    assert isinstance(created_admin, Admin)
    assert created_admin.password_hash != payload["password"]

    db.scalar_result = created_admin
    with client_factory(router, db) as client:
        invalid_login = client.post(
            "/admin/login",
            json={"email": payload["email"], "password": "incorrect"},
        )
        assert invalid_login.status_code == 401

        valid_login = client.post(
            "/admin/login",
            json={"email": payload["email"], "password": payload["password"]},
        )
        assert valid_login.status_code == 200
        assert valid_login.json()["access_token"]

        created_admin.is_active = False
        disabled_login = client.post(
            "/admin/login",
            json={"email": payload["email"], "password": payload["password"]},
        )
        assert disabled_login.status_code == 403
