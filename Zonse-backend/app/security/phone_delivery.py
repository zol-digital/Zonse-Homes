"""Provider-independent phone delivery contract and safe default implementation."""

import logging
from dataclasses import dataclass
from typing import Protocol

from app.config import settings

logger = logging.getLogger(__name__)


class PhoneDeliveryError(RuntimeError):
    """Raised when a phone verification message cannot be delivered."""


@dataclass(frozen=True)
class PhoneMessage:
    recipient: str
    body: str


class PhoneDelivery(Protocol):
    @property
    def is_configured(self) -> bool: ...

    def send(self, message: PhoneMessage) -> None: ...


class UnconfiguredPhoneDelivery:
    @property
    def is_configured(self) -> bool:
        return False

    def send(self, message: PhoneMessage) -> None:
        del message
        raise PhoneDeliveryError("Phone delivery has not been configured")


class MemoryPhoneDelivery:
    """In-memory adapter for tests; never register this adapter in production."""

    def __init__(self) -> None:
        if settings.ENVIRONMENT == "production":
            raise RuntimeError("Memory phone delivery is unavailable in production")
        self.messages: list[PhoneMessage] = []

    @property
    def is_configured(self) -> bool:
        return True

    def send(self, message: PhoneMessage) -> None:
        self.messages.append(message)


_unconfigured_delivery = UnconfiguredPhoneDelivery()


def get_phone_delivery() -> PhoneDelivery:
    """Return the safe default until a deployment supplies a provider adapter."""
    return _unconfigured_delivery


def deliver_phone_message(delivery: PhoneDelivery, message: PhoneMessage) -> None:
    try:
        delivery.send(message)
    except PhoneDeliveryError:
        logger.error("Account phone verification message delivery failed")
