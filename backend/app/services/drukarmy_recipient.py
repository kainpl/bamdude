"""Who the parcel of an order goes to (spec drukarmy-shipping, §1): read at DrukArmy when the window opens.

The address is another person's. It goes from DrukArmy's answer to the window and nowhere else: no table, no log,
no journal. What the person leaves in the window's fields is then the dispatch note's, as with any recipient.
"""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.i18n import current_language
from backend.app.models.customer import DeliveryMethod
from backend.app.schemas.drukarmy import DrukArmyRecipient
from backend.app.services import drukarmy, drukarmy_connection, drukarmy_sync, drukarmy_takes
from backend.app.services.drukarmy_connection import _refusal, code_of
from backend.app.services.drukarmy_reading import recipient

# Their two carriers as a farm calls them, the interface's own language first; compared without case.
_WAYS = {
    "np": {"uk": "Нова пошта", "en": "Nova Post", "old": "Nova Poshta"},
    "up": {"uk": "Укрпошта", "en": "Ukrposhta", "old": "Ukrainian Post"},
}


async def of_order(db: AsyncSession, project_id: int, *, pressed: bool = False) -> DrukArmyRecipient | None:
    """With the connection of who took the request, whoever issues the goods; None – DrukArmy does not say.
    Held after a restore it is read only when somebody has ``pressed`` for it."""
    row = await drukarmy_takes.made_of(db, project_id)
    take_id, request_id = row.da_id, row.request_id
    if not pressed and await drukarmy_sync.held(db):
        raise _refusal(
            409, "drukarmy_sync_held", "After a restore BamDude asks PrintArmy nothing by itself. Press to fill it in."
        )
    user = await drukarmy_sync.taker(db, row)
    if user is None:
        raise drukarmy_sync.disconnected()
    try:
        _, raw = await drukarmy_connection.ask(db, user, lambda token: drukarmy.take_by_id(token, take_id))
    except HTTPException as e:
        if code_of(e) in drukarmy_sync.UNCONNECTED:
            raise drukarmy_sync.disconnected() from e
        raise
    found = recipient(raw, for_take=(take_id, request_id))
    if found is None or found.delivery_method is None:
        return found
    return found.model_copy(update={"delivery_method": await _called_here(db, found.delivery_method)})


async def _called_here(db: AsyncSession, way: str) -> str:
    """The name of the farm's own delivery method for a carrier, or the carrier's name."""
    names = _WAYS[way]
    keys = [name.casefold() for name in names.values()]
    known = await db.scalars(
        select(DeliveryMethod.name)
        .where(DeliveryMethod.name_key.in_(keys))
        .order_by(DeliveryMethod.position, DeliveryMethod.id)
    )
    return known.first() or names.get(current_language(), names["en"])
