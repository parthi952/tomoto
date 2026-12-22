from decimal import Decimal
from uuid import UUID

from App.customer.router import router
from middleware.auth import create_access_token
from module.customer import Customer
from module.restaurant import MenuItem


def test_customer_registration_and_login_safely(fake_session, client_factory):
    db = fake_session
    with client_factory(router, db) as client:
        payload = {
            "name": "Test Customer",
            "email": "customer@example.com",
            "phone": "1234567890",
            "password": "safe-password",
            "profile_image_url": "https://example.com/profile.png",
        }
        response = client.post("/customer/register", json=payload)

        assert response.status_code == 201
        assert "password" not in response.json()
        assert isinstance(UUID(response.json()["public_id"]), UUID)
        customer = db.added[0]
        assert isinstance(customer, Customer)
        assert customer.password_hash != payload["password"]
        assert response.json()["profile_image_url"] == payload["profile_image_url"]

        db.scalar_result = customer
        wrong_password = client.post(
            "/customer/login",
            json={"email": payload["email"], "password": "incorrect"},
        )
        assert wrong_password.status_code == 401

        login = client.post(
            "/customer/login",
            json={"email": payload["email"], "password": payload["password"]},
        )
        assert login.status_code == 200
        assert login.json()["token_type"] == "bearer"
        assert login.json()["public_id"] == str(customer.public_id)

        token = login.json()["access_token"]
        protected = client.get(
            "/customer/orders",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert protected.status_code == 200

        menu_item = MenuItem(
            id=5,
            restaurant_id=3,
            name="Soup",
            price=Decimal("4.50"),
            public_id=UUID("c6d9fc45-ff8a-4f4a-a243-502f4ed75f16"),
        )
        db.execution_result = [menu_item]
        order = client.post(
            "/customer/orders",
            json={
                "restaurant_id": 3,
                "delivery_address": "123 Main Street",
                "items": [{"menu_item_id": 5, "quantity": 2}],
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert order.status_code == 201
        assert isinstance(UUID(order.json()["order_public_id"]), UUID)

        admin_token = create_access_token({"sub": "1", "role": "admin"})
        forbidden = client.get(
            "/customer/orders",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert forbidden.status_code == 403

        customer.is_active = False
        disabled_login = client.post(
            "/customer/login",
            json={"email": payload["email"], "password": payload["password"]},
        )
        assert disabled_login.status_code == 403
