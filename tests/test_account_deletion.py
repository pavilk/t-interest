import pytest
from pydantic import ValidationError


def test_delete_confirmation_is_secret_and_validates_unicode() -> None:
    from app.schemas.account import DeleteAccountRequest

    request = DeleteAccountRequest(current_password="current-secret")
    assert "current-secret" not in repr(request)
    for value in ("", "x" * 129, "\ud800"):
        with pytest.raises(ValidationError):
            DeleteAccountRequest(current_password=value)
