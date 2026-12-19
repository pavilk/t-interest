from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol


@dataclass(frozen=True)
class DeliveryResult:
    status: int
    retry_after: str | None = None


class PushTransport(Protocol):
    async def send(
        self, endpoint: str, p256dh: str, auth: str, ttl: int, payload: bytes
    ) -> DeliveryResult: ...


def retry_delay(header: str | None) -> float:
    if header:
        try:
            return min(300, max(10, float(int(header))))
        except ValueError, OverflowError:
            try:
                return min(
                    300,
                    max(10, (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds()),
                )
            except ValueError, TypeError, OverflowError:
                pass
    return 10
