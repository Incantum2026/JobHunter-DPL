"""Canonical email delivery status for a sent application.

This is the single source of truth for delivery states. JobHunter's
orchestration service imports it instead of repeating the strings.
"""

from enum import Enum
from typing import Literal


class DeliveryStatus(str, Enum):
    """Where an application email is in the delivery path.

    Members compare equal to their string values, and ``str()`` and f-strings
    give the plain value (``"sent"``, not ``"DeliveryStatus.SENT"``), so they
    can be written to and read from a text column directly.

    Attributes:
        SENDING: Reserved by JobHunter, not yet accepted by the mail provider.
        QUEUED: Accepted by the mail provider, not yet sent.
        SENT: The mail provider reports the email as sent.
        FAILED: The mail provider reports a permanent failure.
        UNCONFIRMED: The provider cannot tell whether the email was sent.
        MANUAL: The user applied on the company site; no email was sent.
    """

    SENDING = "sending"
    QUEUED = "queued"
    SENT = "sent"
    FAILED = "failed"
    UNCONFIRMED = "unconfirmed"
    MANUAL = "manual"

    # A str mixin Enum formats as "DeliveryStatus.SENT" by default. StrEnum
    # fixes that but needs Python 3.11, and this package supports 3.10.
    __str__ = str.__str__
    __format__ = str.__format__


DeliveryStatusType = Literal["sending", "queued", "sent", "failed", "unconfirmed", "manual"]

DELIVERY_STATUSES: frozenset = frozenset(status.value for status in DeliveryStatus)
