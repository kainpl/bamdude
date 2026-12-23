"""Schemas for a person's DrukArmy connection."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class DrukArmyPairing(BaseModel):
    """What the person needs to approve the connection. The device code stays on the server.

    ``expires_in``: seconds left at this answer, not a moment -- the browser's clock may be wrong.
    """

    user_code: str
    verification_uri: str
    expires_in: int


class DrukArmyStatus(BaseModel):
    """What BamDude has stored; never a token.

    ``ended``: there was a connection and DrukArmy no longer accepts it; ``name`` says whose.
    ``pairing_expired``: the last code ran out unseen; the next poll says so and removes it.
    ``name``: the nickname, or the account's code without one; None until it was read.
    """

    connected: bool
    ended: bool
    name: str | None = None
    code: str | None = None
    connected_at: datetime | None = None
    valid_until: datetime | None = None
    pairing: DrukArmyPairing | None = None
    pairing_expired: bool = False


class DrukArmyPollResponse(BaseModel):
    status: Literal["authorization_pending", "access_denied", "expired_token", "invalid_scope", "complete"]


class DrukArmyDisconnectResponse(BaseModel):
    """``revoked``: DrukArmy confirmed it. When it did not, BamDude has still forgotten the
    connection, and the person removes it in their DrukArmy account."""

    success: bool = True
    revoked: bool
