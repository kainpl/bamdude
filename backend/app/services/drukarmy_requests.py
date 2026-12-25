"""DrukArmy's print requests as BamDude shows them: search, one request, its pictures. Read only.

DrukArmy itself narrows the list to what the person may take: their role and rating there, and the
printers written in their DrukArmy profile (not BamDude's). Nothing is stored; a request is asked
for when a person looks at it.

- An answer is rebuilt field by field into our schemas. One request's details carry the recipient's
  ``address``: it is left behind here, and no answer is logged.
- The browser never names an address. A picture gets a key, the hash of its link without the
  signature (new in every answer), and the server remembers the link behind the key. After a
  restart a key is unknown until the list is read again.
"""

from __future__ import annotations

import asyncio
import html
import logging
import math
import re
from collections import OrderedDict
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.user import User
from backend.app.schemas.drukarmy import (
    DrukArmyFile,
    DrukArmyMaterial,
    DrukArmyOption,
    DrukArmyPicture,
    DrukArmyRequest,
    DrukArmyRequestDetail,
    DrukArmyRequestFilters,
    DrukArmyRequestPage,
    DrukArmySearch,
    DrukArmySection,
    DrukArmyText,
)
from backend.app.services import drukarmy
from backend.app.services.calib_pa_line import bed_bbox_for_model
from backend.app.services.drukarmy_connection import ask
from backend.app.utils.image_type import image_type
from backend.app.utils.printer_models import canonical_printer_model

logger = logging.getLogger(__name__)

PER_PAGE = 24
# The requests meant for this person come in one page, the largest DrukArmy gives.
FOR_ME_PER_PAGE = 50
_NOTE_LENGTH = 300
# BamDude prints with filament: the requests for resin printers are never asked for.
_PRINTER_TYPE = {"printer_type": "FDM"}


# What DrukArmy's own site sends for each of its sections.
_SECTIONS: dict[DrukArmySection, dict[str, str]] = {
    DrukArmySection.ENGINEERING: {"scope": "engineering", "skip_dummy": "true", "quality_control": "false"},
    DrukArmySection.MEDICAL: {"scope": "medical", "quality_control": "false"},
    DrukArmySection.MOCKUPS: {"scope": "dummy", "skip_dummy": "false", "quality_control": "false"},
    DrukArmySection.INTERNATIONAL: {"scope": "international", "quality_control": "false"},
    DrukArmySection.QUALITY: {"scope": "engineering", "quality_control": "true"},
}
# Under which name DrukArmy counts a section. It does not count the quality control ones.
_COUNTED = {
    DrukArmySection.ENGINEERING: "engineering",
    DrukArmySection.MEDICAL: "medical",
    DrukArmySection.MOCKUPS: "dummy",
    DrukArmySection.INTERNATIONAL: "international",
}


def _params(wanted: DrukArmySearch) -> dict[str, str]:
    params = {
        "type": "print",
        "special": "false",
        **_PRINTER_TYPE,
        **_SECTIONS[wanted.section],
        "page": str(wanted.page),
        "per_page": str(FOR_ME_PER_PAGE if wanted.for_me else PER_PAGE),
        "sort": f"{wanted.sort} {'desc' if wanted.descending else 'asc'}",
        "query": wanted.q.strip(),
        "filament_type": _joined(wanted.material),
        "difficulty": _joined(wanted.difficulty),
        "nozzle_diameter": _joined(wanted.nozzle),
        "color": _joined(wanted.color),
        "region": _joined(wanted.region),
        "special_for_user": "true" if wanted.for_me else "",
        "quality_check_passed": "true" if wanted.quality_passed else "",
        "post_processing_enabled": "false" if wanted.no_post_processing else "",
        "min_product_size": "" if wanted.size_min is None else str(wanted.size_min),
        "max_product_size": "" if (largest := _largest(wanted)) is None else str(largest),
        # A request whose weight DrukArmy does not know is left out then.
        "max_minimal_fulfillment_weight": "" if wanted.batch_weight_max is None else str(wanted.batch_weight_max),
    }
    return {name: value for name, value in params.items() if value}


def _largest(wanted: DrukArmySearch) -> int | None:
    """The size no side of a model may exceed. DrukArmy compares every side with one number, so a printer counts
    by the smaller side of its bed, as on DrukArmy's own site; of several printers the largest counts."""
    beds = [bed for model in wanted.printer_model if (bed := bed_bbox_for_model(canonical_printer_model(model)))]
    fits = max((int(min(width, depth)) for _x, _y, width, depth in beds), default=None)
    return min((size for size in (wanted.size_max, fits) if size is not None), default=None)


def _joined(values: Iterable[object]) -> str:
    """DrukArmy separates values by commas, so one that holds a comma cannot be asked for."""
    return ",".join(text for value in values if "," not in (text := str(value).strip()) and text)


async def search(db: AsyncSession, user: User, wanted: DrukArmySearch) -> DrukArmyRequestPage:
    async def call(token: str) -> DrukArmyRequestPage:
        return _page(await drukarmy.requests_page(token, _params(wanted)), wanted.page)

    return (await ask(db, user, call))[1]


async def filters(db: AsyncSession, user: User, section: DrukArmySection) -> DrukArmyRequestFilters:
    """What the section can be narrowed by, and how many requests each section holds."""
    params = {name: value for name, value in _SECTIONS[section].items() if name != "scope"} | {
        "special": "false",
        "international": "true" if section is DrukArmySection.INTERNATIONAL else "false",
    }

    async def call(token: str) -> DrukArmyRequestFilters:
        available, counts = await asyncio.gather(
            drukarmy.requests_filters(token, params), drukarmy.requests_counts(token, _PRINTER_TYPE)
        )
        return _filters(available, counts, section)

    return (await ask(db, user, call))[1]


async def one(db: AsyncSession, user: User, request_id: int) -> DrukArmyRequestDetail:
    async def call(token: str) -> DrukArmyRequestDetail:
        detail = _detail(await drukarmy.print_request(token, request_id))
        if detail is None:
            raise drukarmy.DrukArmyError("request: answered without a request")
        return detail

    return (await ask(db, user, call))[1]


# --- Pictures ----------------------------------------------------------------

_MAX_PICTURES = 5000
_pictures: OrderedDict[str, str] = OrderedDict()


def _picture_key(url: object) -> str | None:
    if not isinstance(url, str) or not drukarmy.is_storage_link(url):
        return None
    key = sha256(url.partition("?")[0].encode()).hexdigest()
    _pictures[key] = url
    _pictures.move_to_end(key)
    while len(_pictures) > _MAX_PICTURES:
        _pictures.popitem(last=False)
    return key


async def picture(key: str) -> tuple[bytes, str]:
    """A picture an answer mentioned, and its type by its own first bytes."""
    url = _pictures.get(key)
    if url is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "drukarmy_picture_unknown", "message": "Reload the page to see this picture."},
        )
    try:
        data = await drukarmy.download_picture(url)
        mime = image_type(data[:12])
        if mime is None:
            raise drukarmy.DrukArmyError("picture: not an image")
    except drukarmy.DrukArmyError as e:
        logger.info("DrukArmy: %s", e)
        raise HTTPException(
            status_code=502,
            detail={"error": "drukarmy_unreachable", "message": "PrintArmy did not answer. Try again later."},
        ) from None
    return data, mime


# --- Reading an answer ---------------------------------------------------------


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _str(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _label(value: object) -> str | None:
    """A setting DrukArmy keeps as text or as a number."""
    return str(value) if isinstance(value, int | float) and not isinstance(value, bool) else _str(value)


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value: object) -> float | None:
    return (
        float(value)
        if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
        else None
    )


def _strings(value: object) -> list[str]:
    return [text for entry in _list(value) if (text := _str(entry))]


def _moment(value: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return moment.replace(tzinfo=timezone.utc) if moment and moment.tzinfo is None else moment


def _day(value: object) -> date | None:
    """A day DrukArmy keeps as its midnight in Kyiv: 22:00 UTC of the day before, in summer 21:00.
    Three hours on it is that day all year round, with no time zone data to ask for."""
    moment = _moment(value)
    try:
        return moment.astimezone(timezone(timedelta(hours=3))).date() if moment else None
    except OverflowError:
        return None


def _text(source: dict[str, Any], name: str) -> DrukArmyText:
    return DrukArmyText(uk=_spaced(source.get(f"{name}_uk")), en=_spaced(source.get(f"{name}_en")))


def _spaced(value: object) -> str | None:
    """Their editor can leave a text with nothing but hard spaces: it would break inside the words."""
    text = _str(value)
    return _str(text.replace("&nbsp;", " ").replace("\u00a0", " ")) if text else None


def _pair(value: object) -> DrukArmyText:
    """A name their dictionary keeps in both languages at once: "Гіроїд - Gyroid"."""
    uk, *en = re.split(r"\s[-–—]\s", _str(value) or "", maxsplit=1)
    return DrukArmyText(uk=_str(uk), en=_str(en[0]) if en else None)


def _words(markup: str | None) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", markup or "")).split())


def _markup(source: dict[str, Any], name: str) -> DrukArmyText:
    """A text with its markup. A translation nobody wrote comes as an empty wrapper: that is no text."""
    text = _text(source, name)
    return DrukArmyText(uk=text.uk if _words(text.uk) else None, en=text.en if _words(text.en) else None)


def _plain(text: DrukArmyText) -> DrukArmyText:
    return DrukArmyText(uk=_words(text.uk)[:_NOTE_LENGTH] or None, en=_words(text.en)[:_NOTE_LENGTH] or None)


def _main_picture(product: dict[str, Any], variant: dict[str, Any]) -> DrukArmyPicture | None:
    for source in (product.get("pressman_main_image"), *_list(variant.get("pressman_images"))):
        if found := _picture(source):
            return found
    return None


def _picture(source: object) -> DrukArmyPicture | None:
    source = _dict(source)
    kind = source.get("content_type")
    if isinstance(kind, str) and not kind.startswith("image/"):
        return None
    small, medium, full = (_picture_key(source.get(name)) for name in ("thumb_url", "medium_url", "url"))
    large = medium or full or small
    return DrukArmyPicture(small=small or large, large=large) if large else None


def _fields(raw: dict[str, Any]) -> dict[str, Any] | None:
    """What a request in the list and its details have in common; None for what is no request."""
    request_id = _int(raw.get("id"))
    if request_id is None:
        return None
    product, variant = _dict(raw.get("product")), _dict(raw.get("product_variant"))
    prints, location = _dict(raw.get("print_details")), _dict(raw.get("location"))
    # The product's materials, or those of them this request's parts may be printed in.
    asked = {number for entry in _list(prints.get("filament_type_ids")) if (number := _int(entry)) is not None}
    materials = [
        name
        for entry in map(_dict, _list(product.get("filament_types")))
        if (name := _str(entry.get("name"))) and (not asked or entry.get("id") in asked)
    ]
    main = _main_picture(product, variant)
    supports = prints.get("supports")
    return {
        "id": request_id,
        "code": _str(product.get("code")),
        "name": _text(product, "name"),
        "category": _str(product.get("product_category")),
        "picture": main.large if main else None,
        "options": [
            DrukArmyOption(name=_text(option, "variant"), value=_text(option, "value"))
            for option in map(_dict, _list(variant.get("options")))
        ],
        "priority": _str(raw.get("priority")),
        "highlight": _str(raw.get("highlighted")),
        "difficulty": _str(product.get("difficulty")),
        "for_experienced": product.get("for_experienced") is True,
        "optimized": product.get("optimized") is True,
        "has_check_video": product.get("has_check_video") is True,
        "post_processing": product.get("post_processing_enabled") is True,
        "plastic_return": raw.get("plastic_return") is True,
        "quantity": _int(raw.get("quantity")),
        "minimum": _int(raw.get("minimal_fulfillment_quantity")),
        "reserved": _int(raw.get("reserved")) or 0,
        "printed": _int(raw.get("printed")) or 0,
        "shipped": _int(raw.get("shipped")) or 0,
        "deadline": _day(raw.get("deadline_date")),
        "created_at": _moment(raw.get("created_at")),
        "region": _str(location.get("region")),
        "locality": _str(location.get("locality")),
        "country": _str(raw.get("country")),
        "weight": _number(prints.get("product_print_weight")),
        "width": _int(product.get("model_width")),
        "length": _int(product.get("model_length")),
        "height": _int(product.get("model_height")),
        "colors": _strings(prints.get("colors")),
        "nozzles": _strings(prints.get("nozzle_diameters")) or _strings(product.get("nozzle_diameters")),
        "materials": materials,
        "supports": supports if isinstance(supports, bool) else None,
        "note": _plain(_text(raw, "description")),
    }


def _page(raw: dict[str, Any], page: int) -> DrukArmyRequestPage:
    if not isinstance(raw.get("results"), list):
        raise drukarmy.DrukArmyError("requests: answered without a list")
    items = [DrukArmyRequest(**fields) for entry in raw["results"] if (fields := _fields(_dict(entry)))]
    return DrukArmyRequestPage(
        items=items,
        total=max(_int(raw.get("total_count")) or 0, len(items)),
        page=page,
        pages=max(_int(raw.get("total_pages")) or 0, 1),
    )


def _detail(raw: dict[str, Any]) -> DrukArmyRequestDetail | None:
    # The same address answers for the requests to solder.
    if _str(raw.get("type")) not in (None, "PrintRequest", "print"):
        raise drukarmy.RequestsRefused("request", drukarmy.RefusedFor.GONE)
    fields = _fields(raw)
    if fields is None:
        return None
    product, variant = _dict(raw.get("product")), _dict(raw.get("product_variant"))
    sources = (
        product.get("pressman_main_image"),
        *_list(variant.get("pressman_images")),
        *_list(product.get("pressman_images")),
    )
    # The main picture is often one of the product's too.
    pictures = {found.large: found for source in sources if (found := _picture(source))}
    return DrukArmyRequestDetail(
        **fields,
        pictures=list(pictures.values()),
        files=[
            DrukArmyFile(name=name, size=_int(entry.get("byte_size")), url=entry["url"])
            for entry in map(_dict, _list(product.get("pressman_instruction_files")))
            if (name := _str(entry.get("filename"))) and drukarmy.is_file_link(entry.get("url"))
        ],
        description_html=_markup(raw, "description"),
        product_html=_markup(product, "description"),
        contribution_html=_markup(product, "victory_contribution"),
        post_processing_html=_markup(product, "post_processing"),
        variant_html=_markup(variant, "pressman_description"),
        supports_weight=_number(_dict(raw.get("print_details")).get("product_supports_weight")),
        infill=_label(product.get("infill")),
        infill_type=_pair(_dict(product.get("product_infill_type")).get("name")),
        layer_height=_label(product.get("layer_height")),
        walls=_label(product.get("wall_lines_count")),
        top_layers=_label(product.get("top_layers")),
        bottom_layers=_label(product.get("bottom_layers")),
    )


def _filters(available: dict[str, Any], counted: dict[str, Any], section: DrukArmySection) -> DrukArmyRequestFilters:
    # DrukArmy does not narrow these numbers to the medical section: there they would be another's.
    known = section is not DrukArmySection.MEDICAL
    scopes = _dict(counted.get("scope_counts"))
    materials = []
    for entry in map(_dict, _list(available.get("filament_type"))):
        item = _dict(entry.get("item"))
        number, name = _int(item.get("id")), _str(item.get("name"))
        if number is not None and name:
            count = _int(entry.get("items_count")) if known else None
            materials.append(DrukArmyMaterial(id=number, name=name, count=count))
    return DrukArmyRequestFilters(
        materials=materials,
        # One with a comma cannot be asked for (``_joined``).
        regions=[name for name in _strings(available.get("regions")) if "," not in name],
        counts={section: count for section, name in _COUNTED.items() if (count := _int(scopes.get(name))) is not None},
    )
