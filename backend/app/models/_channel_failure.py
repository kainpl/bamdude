"""The failure state a notification channel and a Telegram chat both carry (m337)."""

from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column


class ChannelFailureColumns:
    """From the first message that did not get through to the first proof that they do again.

    ``services/channel_failures.py`` is the only writer. Times are naive UTC.
    """

    # NULL: nothing is wrong.
    failure_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # The last message that did not get through; NULL while the failure is the bot's, or its integration's, alone.
    failure_last_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Set when it is over and the review has not cleared it yet; NULL beside ``failure_since`` means it goes on.
    failure_ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # ``delivery`` | ``bot_refused`` | ``bot_silent`` | ``integration_off``; a chat's is always ``delivery``.
    failure_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Why that last message did not get through, already without credentials.
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # When administrators were last told; outlives the failure, the six hours are counted from it.
    failure_notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
