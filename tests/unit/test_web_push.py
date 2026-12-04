import pytest
from pydantic import ValidationError

from app.schemas.web_push import PushSubscriptionIn
from app.services.web_push import validate_endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://push.example.com/x",
        "https://push.example.com.evil/x",
        "https://u@push.example.com/x",
        "https://push.example.com:444/x",
        "https://push.example.com/x#secret",
        "https://127.0.0.1/x",
    ],
)
def test_reject_unsafe_endpoint(endpoint):
    with pytest.raises(ValueError):
        validate_endpoint(endpoint, frozenset({"push.example.com"}))


def test_accept_endpoint():
    validate_endpoint("https://push.example.com/x", frozenset({"push.example.com"}))


def test_invalid_subscription_keys():
    with pytest.raises(ValidationError):
        PushSubscriptionIn(
            endpoint="https://push.example.com/x", keys={"p256dh": "bad", "auth": "bad"}
        )
