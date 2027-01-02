"""DrukArmy's answers, read into facts. Pure: no database, no network, nothing asked for.

Every field is read leniently (a missing one, or one of another kind, is None or empty); an answer
that is no take at all is a :class:`~backend.app.services.drukarmy.DrukArmyError`.

- A take carries the recipient's address and phone. Only :func:`recipient` reads them, for the window that
  asks; they are in no facts, and no answer is logged.
- A file has no number of its own. It is known by the moment it was made, and by its name when two
  share that moment: a name can be changed there.
- Print parameters are kept as they were said (``source.raw``) next to what was understood of them;
  what is not a plain number is not guessed. The links in an answer are signed for an hour, so they
  are left out, and any other link loses its query.
- Moments are naive UTC in whole seconds, as the database gives them back.
- What a recipient wrote about a parcel stays there: a report is known by a digest.
"""

from __future__ import annotations

import html
import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from typing import Any

from backend.app.schemas.drukarmy import DrukArmyOption, DrukArmyRecipient, DrukArmyText
from backend.app.services import drukarmy
from backend.app.utils.filename import is_sliced_file

logger = logging.getLogger(__name__)

_MODELS = (".stl", ".obj", ".step", ".stp", ".3mf")
_VARIANT_NAME_LENGTH = 128
_FILE_NAME_LENGTH = 255
_MAX_PICTURES = 10
_RECIPIENT_LENGTH = 255  # a field of a dispatch note
#: What an address is until the test print is accepted.
_HIDDEN = "<hidden>"
_RECIPIENT = (
    "recipient_last_name",
    "recipient_first_name",
    "phone_number",
    "locality",
    "settlement",
    "region",
    "postal_code",
    "np_branch",
    "pickup_point",
    "comment",
)
#: Their daily check: a take is asked about after so many days without a change, by the weight of its rest.
_GRAMS_A_DAY = 333
_DAYS_WITHOUT_WEIGHT = 6
#: A report as it was read: how many were accepted (None – not rated yet), and a digest of its words.
type Report = tuple[int | None, str]


@dataclass(frozen=True)
class Parcel:
    """A report of a take, as the take's list has it. What people wrote about it is not read."""

    number: int
    code: str | None
    waybill: str | None
    method: str
    quantity: int  # what was accepted of it, once it is rated
    quality: str | None  # None – not rated yet
    status: str | None  # where the parcel is, in DrukArmy's words
    created_at: datetime | None


@dataclass(frozen=True)
class CheckFile:
    """A file of a test print that is there, known by the name it came with."""

    number: int
    name: str
    video: bool


@dataclass(frozen=True)
class Reason:
    """Why a test print was returned, and where DrukArmy writes how to put it right."""

    text: DrukArmyText
    article: DrukArmyText


@dataclass(frozen=True)
class Check:
    """What a take says of its test print. The reasons and the words stay there when a new one is sent."""

    files: tuple[CheckFile, ...]
    passed: bool  # this person has passed the check of this product
    reasons: tuple[Reason, ...]
    words: str | None  # the curator's
    comment: str | None  # the maker's
    minutes: int | None
    has_video: bool  # the curator's own, of what is looked at


@dataclass(frozen=True)
class TakeFacts:
    take_id: int
    state: str
    archived: bool
    request_id: int
    request_key: str | None
    reserved: int
    printed: int
    shipped: int
    minimum: int | None
    deadline: date | None
    priority: str | None
    code: str
    name: DrukArmyText
    description: DrukArmyText  # without markup
    options: tuple[DrukArmyOption, ...]  # none for DrukArmy's service variant too
    variant_sku: str | None
    materials: Mapping[int, str]
    infill_type_id: int | None
    updated_at: datetime | None
    days: int  # without a change, until DrukArmy warns that it will take it back
    photos: bool  # of a test print, for the curator
    check: Check | None  # None – these are the stored numbers, as with ``parcels``
    request_state: str | None
    reports: Mapping[int, Report]
    parcels: tuple[Parcel, ...] | None  # None – these are the stored numbers, and nothing is said of its reports


@dataclass(frozen=True)
class SpecFile:
    created_at: datetime
    updated_at: datetime  # when the file itself changed
    da_name: str
    title: DrukArmyText
    size: int | None
    url: str | None = field(repr=False)  # None – DrukArmy does not give the file any more
    qty: int
    printable: bool
    params: dict[str, Any] = field(repr=False)


# --- A take ---------------------------------------------------------------------


def take_facts(raw: dict[str, Any]) -> TakeFacts:
    request = _dict(raw.get("request"))
    # The same address answers for what is soldered.
    if _str(request.get("type")) not in (None, "PrintRequest", "print"):
        raise drukarmy.RequestsRefused("take", drukarmy.RefusedFor.GONE)
    product, variant = _dict(request.get("product")), _dict(request.get("product_variant"))
    take_id, request_id, reserved = _int(raw.get("id")), _int(request.get("id")), _int(raw.get("reserved"))
    code = _str(product.get("code"))
    if take_id is None or request_id is None or reserved is None or code is None:
        raise drukarmy.DrukArmyError("take: answered without its number, request, quantity or product")
    state = _str(raw.get("state")) or ""
    # Whose earlier take of the product passed the check prints at once: their site says "accepted" too.
    if state == "application" and raw.get("has_accepted_before") is True:
        state = "accepted"
    check = _check(raw)
    return TakeFacts(
        take_id=take_id,
        state=state,
        archived=raw.get("archived") is True,
        request_id=request_id,
        request_key=_str(request.get("request_key")),
        reserved=reserved,
        printed=_int(raw.get("printed")) or 0,
        shipped=_int(raw.get("shipped")) or 0,
        minimum=_int(request.get("minimal_fulfillment_quantity")),
        deadline=_day(request.get("deadline_date")),
        priority=_str(request.get("priority")),
        code=code,
        name=_text(product, "name"),
        description=_prose(product, "description"),
        options=_options(variant),
        variant_sku=_str(variant.get("sku")),
        materials={
            number: name
            for entry in map(_dict, _list(product.get("filament_types")))
            if (number := _int(entry.get("id"))) is not None and (name := _str(entry.get("name")))
        },
        infill_type_id=_int(product.get("product_infill_type_id")),
        updated_at=_second(raw.get("updated_at")),
        days=_days(_dict(raw.get("print_details")).get("print_weight")),
        photos=bool(check.files),
        check=check,
        request_state=_str(request.get("state")),
        reports={
            number: read_report(entry)
            for entry in map(_dict, _list(raw.get("fulfillment_reports")))
            if (number := _int(entry.get("id"))) is not None
        },
        parcels=tuple(
            _parcel(number, entry)
            for entry in map(_dict, _list(raw.get("fulfillment_reports")))
            if (number := _int(entry.get("id"))) is not None
        ),
    )


def _parcel(number: int, raw: dict[str, Any]) -> Parcel:
    def said(name: str, limit: int) -> str | None:
        return (_str(raw.get(name)) or "")[:limit] or None

    quality = said("quality", 32)
    return Parcel(
        number=number,
        code=said("code", 64),
        waybill=said("ttn", 255),
        method=said("shipping_method", 32) or "np",
        quantity=_int(raw.get("quantity_sent")) or 0,
        quality=quality if quality != "unknown" else None,
        status=said("ttn_status", 255),
        created_at=_second(raw.get("created_at")),
    )


def read_report(raw: dict[str, Any]) -> Report:
    """The same from a take's list of them and from the report itself."""
    quality, quantity = _str(raw.get("quality")), _int(raw.get("quantity_sent"))
    said = repr((quality, quantity, _str(raw.get("quality_notes"))))
    return quantity if quality not in (None, "unknown") else None, sha256(said.encode()).hexdigest()[:16]


def report_sent(raw: dict[str, Any]) -> int:
    """How many its maker sent, once a rating has changed the number; else 0."""
    return _int(raw.get("pressman_quantity_sent")) or 0


def recipient(raw: dict[str, Any], *, for_take: tuple[int, int] | None = None) -> DrukArmyRecipient | None:
    """Who the parcel of a take goes to; None – DrukArmy does not say. ``delivery_method`` is their word for it.
    An address may be one line of text: then it is the details. Never kept, never logged."""
    request = _dict(raw.get("request"))
    if for_take and (_int(raw.get("id")), _int(request.get("id"))) != for_take:
        return None
    said = _dict(request.get("customer_address"))
    line = _one_line(request.get("address")) or _one_line(said.get("address"))
    words = {name: _one_line(said.get(name)) for name in _RECIPIENT}
    place = words["locality"] or words["settlement"]
    point = words["np_branch"] or words["pickup_point"]
    name = " ".join(filter(None, (words["recipient_last_name"], words["recipient_first_name"])))
    details = ", ".join(filter(None, (place, words["region"], words["postal_code"], point)))
    if not (name or details or words["phone_number"]):
        details = line if line != _HIDDEN else None
    fields = {"name": name, "phone": words["phone_number"], "delivery_details": details}
    if not any(fields.values()):
        return None
    beside = [value for value in fields.values() if value and len(value) > _RECIPIENT_LENGTH]
    rest = "\n".join([*beside, *filter(None, (words["comment"],))])
    way = said.get("delivery_method")
    return DrukArmyRecipient(
        **{key: value for key, value in fields.items() if value and value not in beside},
        delivery_method=way if way in ("np", "up") else None,
        request_id=for_take[1] if for_take else None,
        product_code=_str(_dict(request.get("product")).get("code")) if for_take else None,
        locality=place if for_take else None,
        region=words["region"] if for_take else None,
        np_branch=words["np_branch"] if for_take and way in (None, "", "np") else None,
        rest=rest or None,
    )


def _days(weight: object) -> int:
    grams = _number(weight)
    return math.ceil(grams / _GRAMS_A_DAY) if grams is not None and grams > 0 else _DAYS_WITHOUT_WEIGHT


#: What DrukArmy writes by itself where the curator wrote nothing.
_SERVICE_WORDS = re.compile(r"(?:approved by|auto-accepted because) .+", re.IGNORECASE)


def curators_words(text: str | None) -> str | None:
    """What the curator wrote, without markup."""
    words = _words(_str(text))
    return words if words and not _SERVICE_WORDS.fullmatch(words) else None


def _check(raw: dict[str, Any]) -> Check:
    minutes = _int(raw.get("time_to_print"))
    return Check(
        files=tuple(
            CheckFile(
                number, _str(row.get("filename")) or "", (_str(row.get("content_type")) or "").startswith(_MOVING)
            )
            for row in map(_dict, _list(raw.get("quality_checks")))
            if (number := _int(row.get("id"))) is not None
        ),
        passed=raw.get("quality_check_passed") is True,
        reasons=tuple(filter(None, map(_reason, map(_dict, _list(raw.get("reject_reasons")))))),
        words=curators_words(_str(raw.get("curator_comment"))),
        comment=_str(raw.get("quality_check_comment")),
        minutes=minutes if minutes is not None and minutes > 0 else None,
        has_video=raw.get("product_has_check_video") is True,
    )


def kept_check(check: Check) -> dict[str, Any]:
    """As ``DrukArmyTake.quality`` keeps it."""
    return {
        "files": [[file.number, file.name, file.video] for file in check.files],
        "passed": check.passed,
        "reasons": kept_reasons(check.reasons),
        "words": check.words,
        "comment": check.comment,
        "minutes": check.minutes,
        "has_video": check.has_video,
    }


def kept_reasons(reasons: Sequence[Reason]) -> list[dict[str, Any]]:
    return [{"text": reason.text.model_dump(), "article": reason.article.model_dump()} for reason in reasons]


def read_reasons(kept: list[dict[str, Any]] | None) -> tuple[Reason, ...]:
    return tuple(Reason(DrukArmyText(**entry["text"]), DrukArmyText(**entry["article"])) for entry in kept or ())


def read_check(kept: dict[str, Any] | None) -> Check | None:
    """What was last read of it; None – nothing was, yet."""
    if kept is None:
        return None
    return Check(
        files=tuple(CheckFile(*entry) for entry in kept["files"]),
        reasons=read_reasons(kept["reasons"]),
        **{name: kept[name] for name in ("passed", "words", "comment", "minutes", "has_video")},
    )


#: A recording of a voice alone is no photo either.
_MOVING = ("video/", "audio/")


def _reason(raw: dict[str, Any]) -> Reason | None:
    uk, en, value = (_str(raw.get(name)) for name in ("reason_uk", "reason_en", "value"))
    if not (uk or en or value):
        return None
    article = DrukArmyText(uk=_article(raw.get("article_uk_url")), en=_article(raw.get("article_en_url")))
    return Reason(DrukArmyText(uk=uk or value or en, en=en or value or uk), article)


def _article(value: object) -> str | None:
    """A page of their school: they say its path on the site."""
    link = _str(value)
    if link and link.startswith("/") and not link.startswith("//"):
        link = drukarmy.SITE + link
    return link if drukarmy.is_page_link(link) else None


def verdict(check: Check, words: str | None) -> DrukArmyText:
    """Why the curator returned it, in one line: the reasons they chose, and what they wrote of it (``words``)."""

    def said(lang: str) -> str | None:
        listed = "; ".join(word for reason in check.reasons if (word := in_language(reason.text, lang)))
        return f"{listed.rstrip('.')}. {words}" if listed and words else listed or words

    return DrukArmyText(uk=said("uk"), en=said("en"))


def _options(variant: dict[str, Any]) -> tuple[DrukArmyOption, ...]:
    read = []
    for option in map(_dict, _list(variant.get("options"))):
        name, value = _text(option, "variant"), _text(option, "value")
        plain = _str(option.get("value"))
        if option.get("value_type") == "boolean":  # "true" / "false" whatever the language
            value = DrukArmyText(uk=plain, en=plain)
        elif not (value.uk or value.en):
            value = DrukArmyText(uk=plain)
        read.append(DrukArmyOption(name=name, value=value))
    # A product with no variants there has a single one of this kind.
    if len(read) == 1 and [_known_by(side) for side in (read[0].name, read[0].value)] == ["default", "true"]:
        return ()
    return tuple(read)


def _known_by(text: DrukArmyText) -> str:
    """What a name or a value is recognised by: the Ukrainian one, which is always there."""
    return (text.uk or text.en or "").casefold()


def set_key(options: Sequence[DrukArmyOption]) -> str:
    """A variant by its set of values, in any order; empty for a product without variants."""
    pairs = sorted((_known_by(option.name), _known_by(option.value)) for option in options)
    return sha256(repr(pairs).encode()).hexdigest() if pairs else ""


_YES_NO = {"uk": {"true": "так", "false": "ні"}, "en": {"true": "yes", "false": "no"}}


def variant_name(options: Sequence[DrukArmyOption], lang: str) -> str:
    """ "600, black"; a yes or no says what it is about: "600, Magnet: yes"."""
    parts = []
    for option in options:
        value = in_language(option.value, lang) or ""
        answer = _YES_NO.get(lang, _YES_NO["en"]).get(value.casefold())
        parts.append(f"{in_language(option.name, lang) or ''}: {answer}".removeprefix(": ") if answer else value)
    return ", ".join(part for part in parts if part)[:_VARIANT_NAME_LENGTH].strip()


def value_words(option: DrukArmyOption) -> set[str]:
    """Everything a person may have called the option's value, in either language."""
    said = {word.strip().casefold() for word in (option.value.uk, option.value.en) if word}
    return said | {words[word] for words in _YES_NO.values() for word in said if word in words}


def in_language(text: DrukArmyText, lang: str) -> str | None:
    """The reader's language, or the other."""
    return (text.uk or text.en) if lang == "uk" else (text.en or text.uk)


# --- Its files ---------------------------------------------------------------------


def spec_files(
    rows: list[dict[str, Any]], facts: TakeFacts | None = None, infill_name: str | None = None
) -> list[SpecFile]:
    """The files a take is printed from, in DrukArmy's order. ``infill_name`` is the word for the
    product's own infill type; a file only gives a number. Without ``facts`` their print parameters are
    left out. A file the curator discarded stays in the list, and is none of them."""
    rows = [row for row in rows if not _discarded(row)]
    found = []
    for row in rows:
        created, name = _second(row.get("created_at")), _file_name(row.get("stl_filename"))
        if created is None or name is None:
            continue
        url = row.get("stl_file_url")
        quantity = _int(row.get("quantity"))
        found.append(
            (
                _int(row.get("order_index")) or 0,
                SpecFile(
                    created_at=created,
                    updated_at=_second(row.get("stl_file_updated_at")) or _second(row.get("updated_at")) or created,
                    da_name=name,
                    title=_text(row, "name"),
                    size=_int(row.get("stl_file_byte_size")),
                    url=url if drukarmy.is_storage_link(url) else None,
                    qty=quantity if quantity and quantity > 0 else 1,
                    printable=name.lower().endswith(_MODELS) and not is_sliced_file(name),
                    params=_params(row, facts, infill_name) if facts is not None else {},
                ),
            )
        )
    if len(found) < len(rows):
        logger.info(
            "DrukArmy: %d of %d files of request %s say no name or no moment",
            len(rows) - len(found),
            len(rows),
            facts.request_id if facts is not None else "–",
        )
    return [file for _, file in sorted(found, key=lambda entry: (entry[0], entry[1].created_at, entry[1].da_name))]


def _discarded(row: dict[str, Any]) -> bool:
    return row.get("discarded_at") is not None


def discarded(rows: list[dict[str, Any]]) -> frozenset[tuple[datetime, str]]:
    """The files their curator took off, by what a file is known by."""
    known = ((_second(row.get("created_at")), _file_name(row.get("stl_filename"))) for row in rows if _discarded(row))
    return frozenset((made, name) for made, name in known if made is not None and name is not None)


def _params(row: dict[str, Any], facts: TakeFacts, infill_name: str | None) -> dict[str, Any]:
    infill_type = _int(row.get("product_infill_type_id"))
    supports = row.get("supports")
    materials = [
        facts.materials[number]
        for entry in _list(row.get("filament_type_ids"))
        if (number := _int(entry)) is not None and number in facts.materials
    ]
    numbers = {
        "layer_height": (row.get("layer_height"), _numeric),
        "wall_loops": (row.get("wall_lines_count"), _count),
        "top_layers": (row.get("top_layers"), _count),
        "bottom_layers": (row.get("bottom_layers"), _count),
        "infill_percent": (row.get("infill"), _numeric),
        "print_minutes": (row.get("print_time"), _numeric),
        "weight_g": (row.get("print_weight"), _numeric),
        "supports_g": (row.get("supports_weight"), _numeric),
    }
    counted = {name: number(said) for name, (said, number) in numbers.items()}
    unread = {name: text for name, (said, _) in numbers.items() if counted[name] is None and (text := _label(said))}
    read = {
        **counted,
        "infill_type": infill_name if infill_type is not None and infill_type == facts.infill_type_id else None,
        "supports": supports if isinstance(supports, bool) else None,
        "materials": materials or None,
        "nozzles": _strings(row.get("nozzle_diameters")) or None,
        "color": _str(row.get("color")),
        "notes": in_language(_prose(row, "description"), "uk"),
        "unread": unread or None,  # what was said and is no number, by our names: shown as it came
    }
    source = {
        "from": "drukarmy",
        "updated_at": _str(row.get("updated_at")),
        "raw": _unsigned({name: value for name, value in row.items() if name not in ("stl_file_url", "images")}),
    }
    return {**{name: value for name, value in read.items() if value is not None}, "source": source}


def shared_material(files: Sequence[SpecFile], chosen: str | None) -> str | None:
    """The chosen material, when every model that names its materials may be printed in it."""
    asked = [file.params["materials"] for file in files if file.printable and file.params.get("materials")]
    return chosen if chosen and all(chosen in names for names in asked) else None


# --- Its request's card ----------------------------------------------------------------


def card_pictures(card: dict[str, Any]) -> tuple[str, ...]:
    """Storage links of the product's pictures, the main one first."""
    product = _dict(card.get("product"))
    found: dict[str, str] = {}
    for source in map(_dict, (product.get("pressman_main_image"), *_list(product.get("pressman_images")))):
        kind = source.get("content_type")
        if isinstance(kind, str) and not kind.startswith("image/"):
            continue
        for name in ("url", "medium_url"):
            url = source.get(name)
            if isinstance(url, str) and drukarmy.is_storage_link(url):
                found.setdefault(url.partition("?")[0], url)
                break
    return tuple(found.values())[:_MAX_PICTURES]


def card_infill(card: dict[str, Any]) -> str | None:
    """The word for the product's infill type, the slicers' own where DrukArmy knows it: "gyroid"."""
    name = _pair(_dict(_dict(card.get("product")).get("product_infill_type")).get("name"))
    word = in_language(name, "en")
    return word.casefold() if word else None


# --- Reading a value ---------------------------------------------------------------------


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _str(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _file_name(value: object) -> str | None:
    """A longer one loses its middle: it is known by what is kept of it, and its ending says what it is."""
    name = _str(value)
    return name if name is None or len(name) <= _FILE_NAME_LENGTH else name[: _FILE_NAME_LENGTH - 16] + name[-16:]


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


def _one_line(value: object) -> str | None:
    return " ".join((_str(value) or "").split()) or None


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


_NUMBER = re.compile(r"\d{1,9}(?:[.,]\d{1,6})?")


def _numeric(value: object) -> float | int | None:
    """A number DrukArmy keeps as text or as itself; a whole one stays whole. "3-4" is no number."""
    text = value.strip() if isinstance(value, str) else ""
    number = float(text.replace(",", ".")) if _NUMBER.fullmatch(text) else _number(value)
    if number is None or number < 0:
        return None
    return int(number) if number.is_integer() else number


def _count(value: object) -> int | None:
    number = _numeric(value)
    return number if isinstance(number, int) else None


def _second(value: object) -> datetime | None:
    moment = _moment(value)
    try:
        return moment.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0) if moment else None
    except OverflowError:
        return None


_LINE_ENDS = re.compile(r"<br\s*/?>|</(?:p|div|li|h[1-6]|tr|blockquote|pre)\s*>", re.IGNORECASE)


def _prose(source: dict[str, Any], name: str) -> DrukArmyText:
    """A text without its markup, line by line."""

    def lines(markup: str | None) -> str | None:
        return "\n".join(line for part in _LINE_ENDS.split(markup or "") if (line := _words(part))) or None

    text = _text(source, name)
    return DrukArmyText(uk=lines(text.uk), en=lines(text.en))


_LINK_QUERY = re.compile(r"(https?://[^\s\"'<>?]+)\?[^\s\"'<>]*")


def _unsigned(value: Any) -> Any:
    """The same value with no query in any link: that is where a signature is."""
    if isinstance(value, dict):
        return {name: _unsigned(entry) for name, entry in value.items()}
    if isinstance(value, list):
        return [_unsigned(entry) for entry in value]
    return _LINK_QUERY.sub(r"\1", value) if isinstance(value, str) else value
