"""Request and response bodies for the Cloud Link settings surface.

One response shape carries the whole page. Every mutating route returns
:class:`CloudLinkStatus` rather than an acknowledgement, because each of them
changes something the page is already displaying — pairing sets three fields at
once, the toggle can be refused by a farm that is not paired — and a page that
has to re-fetch after every save shows a stale link for one round trip and gets
it wrong entirely if the re-fetch fails.

Nothing here is a secret. ``instance_secret_encrypted`` has no field on any of
these models and must never get one: it is the credential that lets something
speak for this farm, it is readable only through ``store.get_secret``, and a
settings page has no use for it.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.services.cloud_link.schemas import Places


class RemoteGroup(BaseModel):
    """What may be done from afar in one group of actions, and what may be done when the portal says nothing."""

    key: str
    state: Literal["full", "view", "hidden"]
    default: Literal["full", "view", "hidden"]


class RemoteAccessStatus(BaseModel):
    """The farm opened from afar: what a person chose, what became of it, who is in."""

    enabled: bool
    #: The portal on the line can open farms; until one says so there is nothing to turn on.
    offered: bool
    #: See ``services/remote_access/service.RemoteState``.
    state: Literal["off", "needs_key", "starting", "open", "unreachable"]
    reason: str | None
    address: str | None
    groups: list[RemoteGroup]
    #: The groups no list opens.
    never: list[str]
    #: The end of the package: the date for the eye, the seconds for the clock.
    until: datetime | None
    seconds_left: float | None
    #: Signed in from afar and not signed out.
    sessions: int
    #: The administrators whom a password alone lets in.
    password_only: list[str]
    #: What a sign-in provider has to be told for a sign-in from afar; ``None`` without an address.
    oidc_return: str | None


class CloudLinkStatus(BaseModel):
    """Everything the settings page shows about the link.

    ``paired`` and ``enabled`` are separate answers, and so are ``enabled`` and
    ``connected``: holding a credential, choosing to use it, and currently
    having a socket are three different states with three different repairs.
    ``revoked`` is a fourth — the portal threw the credential away, which no
    amount of enabling will fix.
    """

    enabled: bool
    paired: bool
    connected: bool
    portal_url: str
    instance_id: str | None = None
    last_connected_at: datetime | None = None
    last_error: str | None = None
    revoked: bool
    #: The allowlist **as saved**, not as published — an archived printer keeps
    #: its row, and this list drives the checkboxes the user ticked.
    published_printer_ids: list[int] = []
    #: A person agreed that the portal is told the serials of the printers they
    #: open. Asked once, when pairing; a farm paired before that is asked on the
    #: page, and sends none until then.
    serials_agreed: bool = False
    #: How many places of the package are taken, as the portal last said.
    #: ``None`` – it has not, and everything opened is shown.
    places: Places | None = None
    #: With ``places``: the word beside each opened printer, see
    #: ``claims.slot_words``.
    printer_slots: dict[int, str] = {}
    remote: RemoteAccessStatus


class CloudLinkPairRequest(BaseModel):
    """A code the user read off the portal, and optionally where to redeem it.

    ``portal_url`` is optional because re-pairing with the same portal is the
    common case; absent means "keep the one already saved" and never "reset to
    the default".
    """

    pairing_code: str
    portal_url: str | None = None


class CloudLinkPublishSetRequest(BaseModel):
    """The complete list of printers the portal may be told about.

    Complete, not a delta: the set the user saved IS the set, so an empty list
    is a valid answer meaning "publish nothing" and must not be read as "no
    change asked for".
    """

    printer_ids: list[int]


class CloudLinkEnabledRequest(BaseModel):
    """The switch. Decides whether the link runs, not whether it is paired."""

    enabled: bool


class CloudLinkAuditEntry(BaseModel):
    """One notable message that crossed the link.

    Read by a human in a table and kept for a month. There is deliberately no
    id: the row is a record, nothing addresses it, and an id in the response
    would invite an endpoint that lets somebody delete one.
    """

    model_config = ConfigDict(from_attributes=True)

    ts: datetime
    #: ``"up"`` (we told the portal) or ``"down"`` (the portal asked us).
    direction: str
    kind: str
    summary: str
    ok: bool


class CloudLinkAuditPage(BaseModel):
    """One page of the audit, newest first, with the count of the whole.

    ``total`` is the unpaged count so the UI can size its pager. It is read
    separately from the page and the table is swept daily, so the two can
    disagree by a row — accepted: the alternative is holding a transaction open
    across both queries for a list nobody acts on.
    """

    items: list[CloudLinkAuditEntry]
    total: int = Field(..., description="Rows in the whole audit, not on this page")
    page: int
    page_size: int
