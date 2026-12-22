from uuid import UUID

import pytest
from sqlalchemy import Uuid

from module.customer import Customer
from module.restaurant import MenuItem, Order, Restaurant
from module.rider import Rider


@pytest.mark.parametrize(
    "model",
    [Customer, Restaurant, Rider, MenuItem, Order],
    ids=["customer", "restaurant", "rider", "menu-item", "order"],
)
def test_model_has_unique_generated_uuid(model):
    column = model.__table__.c.public_id
    unique_index = next(
        index
        for index in model.__table__.indexes
        if index.unique and list(index.columns.keys()) == ["public_id"]
    )

    assert isinstance(column.type, Uuid)
    assert column.nullable is False
    assert callable(column.default.arg)
    first_id = column.default.arg(None)
    second_id = column.default.arg(None)
    assert isinstance(first_id, UUID)
    assert first_id != second_id
    assert unique_index.unique
