import pytest
from pydantic import ValidationError

from app.schemas.group import CreateGroup


@pytest.mark.parametrize(
    "data",
    [
        {"name": "Test"},
        {"name": "Test", "interest_id": 1, "new_interest": {"name": "New", "parent_id": 1}},
        {"name": " \x00 ", "interest_id": 1},
        {"name": " ", "interest_id": 1},
        {"name": "Test", "interest_ids": []},
        {"name": "Test", "interest_ids": [1, 1]},
        {"name": "Test", "interest_id": 1, "interest_ids": [1, 2]},
    ],
)
def test_group_request_rejects_invalid_input(data):
    with pytest.raises(ValidationError):
        CreateGroup.model_validate(data)


def test_group_request_trims_names():
    assert CreateGroup(name=" Test ", interest_id=1).name == "Test"
