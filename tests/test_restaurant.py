from uuid import UUID, uuid4

from passlib.context import CryptContext

from App.restaurant.router import router
from middleware.auth import create_access_token
from module.restaurant import MenuItem, Order, Restaurant


def test_restaurant_login_and_order_ownership(fake_session, client_factory):
    db = fake_session
    order = Order(
        id=42,
        customer_id=7,
        restaurant_id=12,
        status="pending",
        total_amount=25,
        delivery_address="123 Main Street",
        public_id=uuid4(),
    )
    db.entities[(Order, 42)] = order
    restaurant = Restaurant(
        id=12,
        name="Test Restaurant",
        email="restaurant@example.com",
        phone="12345678",
        password_hash=CryptContext(schemes=["bcrypt"]).hash("safe-password"),
        address="123 Main Street",
        public_id=uuid4(),
    )
    db.scalar_result = restaurant

    restaurant_token = create_access_token({"sub": "12", "role": "restaurant"})
    with client_factory(router, db) as client:
        bad_login = client.post(
            "/restaurant/login",
            json={"email": restaurant.email, "password": "incorrect"},
        )
        assert bad_login.status_code == 401
        good_login = client.post(
            "/restaurant/login",
            json={"email": restaurant.email, "password": "safe-password"},
        )
        assert good_login.status_code == 200
        assert good_login.json()["public_id"] == str(restaurant.public_id)

        own_order = client.patch(
            "/restaurant/orders/42/status",
            json={"status": "preparing"},
            headers={"Authorization": f"Bearer {restaurant_token}"},
        )
        assert own_order.status_code == 200
        assert own_order.json()["status"] == "preparing"
        assert isinstance(UUID(own_order.json()["order_public_id"]), UUID)

        other_restaurant_token = create_access_token({"sub": "99", "role": "restaurant"})
        other_order = client.patch(
            "/restaurant/orders/42/status",
            json={"status": "cancelled"},
            headers={"Authorization": f"Bearer {other_restaurant_token}"},
        )
        assert other_order.status_code == 404
        assert order.status == "preparing"

        customer_token = create_access_token({"sub": "7", "role": "customer"})
        wrong_role = client.patch(
            "/restaurant/orders/42/status",
            json={"status": "cancelled"},
            headers={"Authorization": f"Bearer {customer_token}"},
        )
        assert wrong_role.status_code == 403


def test_restaurant_menu_item_creation_returns_uuid(fake_session, client_factory):
    token = create_access_token({"sub": "12", "role": "restaurant"})
    with client_factory(router, fake_session) as client:
        response = client.post(
            "/restaurant/menu",
            json={"name": "Soup", "price": "4.50"},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 201
    assert isinstance(UUID(response.json()["public_id"]), UUID)
    assert isinstance(fake_session.added[0], MenuItem)
