"""Which filaments a caller may print with — one rule for every caller (N52, upstream Bambuddy #3522).

Spec: vault ``60-specs/n52-group-filament-scope-spec.md``. Permissions answer WHAT a caller may
do, a printer scope (``core/printer_scope``) ON WHICH PRINTERS, a filament scope WITH WHICH
FILAMENTS. The twin of the printer scope, and read the same way:

* **A person** (:func:`user_filament_scope`): an administrator may use every filament. Anyone
  else — each of their groups with ``restrict_filaments`` is a policy, and a filament any of
  those policies allows is allowed. A person in no such group may use every filament, so an
  install that never configures this is unchanged. Activity is not read (owner decision Р5): a
  deactivated person reaches no door, and their queued jobs are held to their groups' rules as
  before — deactivation stops nothing new.
* **An API key** (:func:`key_filament_scope`): its owner's scope.
* **A door** (:func:`writer_filament_scope`): the scope of whoever writes, read from the writer's
  captured authority — the same object that sets ``created_by_id`` — never from ``current_user``.
* **A Telegram chat at a door** (:func:`chat_filament_scope`): the policy of its group, when that
  group is restricted, ∩ the scope of its linked person (П3).
* **Background work on a person's behalf** (:func:`author_filament_scope`): the author's scope,
  read again at every decision; no author (a Virtual Printer's job, a chat without a user, an
  old row) is no person — every filament; an author whose row is gone — none (a deletion holds
  the person's rows first, ``core/printer_scope.hold_departing_author``).

A policy is an allow list or a block list (``filament_rule_mode``). A rule names a material
(``PETG``; matched as the router matches a spool to a channel, ``filament_types_compatible``, so
PA-CF, PA12-CF and PAHT-CF are one and PETG-CF is not PETG) or a slicer filament id (``GFG03``,
the ``tray_info_idx`` a tray reports and a 3MF records; case ignored). A filament with neither a
material nor an id cannot be judged and is allowed: only a positive finding refuses. A fact with a
material and no id (a channel whose id an override erased, an off printer's spool) is judged by
the material rules only (:meth:`FilamentScope.may_allow_material`): an id rule cannot rule it out.

⚠️ The group's three columns are read HERE and nowhere else (guard
``test_filament_scope_is_one_rule.py::test_only_the_scope_reads_a_groups_filament_rules``). The router asks this rule for every channel and
every tray (``filament_routing``); the doors ask :func:`ensure_job_allowed`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.group import Group, user_groups
from backend.app.utils.filament_types import filament_types_compatible

RuleMatch = Literal["material", "filament_id"]
RuleMode = Literal["allow", "block"]
RULE_MATCHES: tuple[str, ...] = ("material", "filament_id")
RULE_MODES: tuple[str, ...] = ("allow", "block")
#: The longest rule value a group may store (the schema refuses a longer one with 422).
RULE_VALUE_MAX = 64


def _norm(value: object) -> str:
    return str(value or "").strip().upper()


# -- the arithmetic -----------------------------------------------------------------


@dataclass(frozen=True)
class FilamentRule:
    match: RuleMatch
    value: str

    def matches(self, material: str | None, filament_id: str | None) -> bool:
        wanted = _norm(self.value)
        if not wanted:
            return False
        if self.match == "material":
            have = _norm(material)
            return bool(have) and filament_types_compatible(have, wanted)
        return _norm(filament_id) == wanted


@dataclass(frozen=True)
class GroupFilamentPolicy:
    group_name: str
    mode: RuleMode
    rules: tuple[FilamentRule, ...]

    def allows(self, material: str | None, filament_id: str | None) -> bool:
        hit = any(rule.matches(material, filament_id) for rule in self.rules)
        return hit if self.mode == "allow" else not hit

    def may_allow_material(self, material: str | None) -> bool:
        """Could a filament of ``material`` with an unknown id be allowed? A block list refuses
        only on a material rule; an allow list may allow on a material rule or on any id rule."""
        material_hit = any(r.match == "material" and r.matches(material, None) for r in self.rules)
        if self.mode == "block":
            return not material_hit
        return material_hit or any(r.match == "filament_id" for r in self.rules)


@dataclass(frozen=True)
class FilamentScope:
    """The filaments a caller may use.

    ``layers`` — every layer must allow a filament, and a layer allows it when any of its
    policies does. No layer is every filament; a layer with no policy allows none. A person's
    scope is one layer (their restricted groups); a chat's is two (its group, its person).
    """

    layers: tuple[tuple[GroupFilamentPolicy, ...], ...] = ()

    @property
    def unrestricted(self) -> bool:
        return not self.layers

    @property
    def key(self) -> tuple:
        """A stable, hashable identity — what a cache of verdicts keys on (the rebalancer)."""
        return tuple(
            tuple(sorted((p.mode, tuple(sorted((r.match, _norm(r.value)) for r in p.rules))) for p in layer))
            for layer in self.layers
        )

    @property
    def has_id_rules(self) -> bool:
        """Does any rule name a filament id? Then a slot's id matters to it (``feed_signature``)."""
        return any(r.match == "filament_id" for layer in self.layers for p in layer for r in p.rules)

    def allows(self, material: str | None, filament_id: str | None) -> bool:
        if not self.layers:
            return True
        if not _norm(material) and not _norm(filament_id):
            return True
        return all(any(policy.allows(material, filament_id) for policy in layer) for layer in self.layers)

    def may_allow_material(self, material: str | None) -> bool:
        """Judged by the material alone — the id is unknown, so an id rule cannot refuse (spec §4)."""
        if not self.layers or not _norm(material):
            return True
        return all(any(policy.may_allow_material(material) for policy in layer) for layer in self.layers)


ALL_FILAMENTS = FilamentScope()
NO_FILAMENTS = FilamentScope(((),))


def intersect(first: FilamentScope, second: FilamentScope) -> FilamentScope:
    """A filament both scopes allow."""
    return FilamentScope(first.layers + second.layers)


# -- what a group stores ------------------------------------------------------------


def clean_rules(raw: Iterable[Mapping | object] | None) -> list[dict]:
    """Rules as stored: known kinds only, values trimmed, a material upper-cased, no repeats."""
    cleaned: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for entry in raw or ():
        if isinstance(entry, Mapping):
            match, value = entry.get("match"), entry.get("value")
        else:
            match, value = getattr(entry, "match", None), getattr(entry, "value", None)
        if match not in RULE_MATCHES or not isinstance(value, str) or not value.strip():
            continue
        value = value.strip().upper() if match == "material" else value.strip()
        key = (match, _norm(value))
        if key in seen:
            continue
        seen.add(key)
        cleaned.append({"match": match, "value": value})
    return cleaned


def group_filament_access(group: Group) -> dict:
    """A group's filament access as the groups API shows it."""
    mode = group.filament_rule_mode if group.filament_rule_mode in RULE_MODES else "block"
    return {
        "restrict_filaments": bool(group.restrict_filaments),
        "filament_rule_mode": mode,
        "filament_rules": clean_rules(group.filament_rules),
    }


def set_group_filament_access(
    group: Group,
    *,
    restrict: bool | None,
    mode: str | None,
    rules: Iterable[Mapping | object] | None,
) -> None:
    """Write a group's filament access: ``None`` leaves a part as it is. The mode and the rules
    are kept while the flag is off, as a group's printers are (N62)."""
    if restrict is not None:
        group.restrict_filaments = restrict
    if mode is not None:
        group.filament_rule_mode = mode
    if rules is not None:
        group.filament_rules = clean_rules(rules)


def policy_for_group(group: Group) -> GroupFilamentPolicy:
    access = group_filament_access(group)
    rules = tuple(FilamentRule(r["match"], r["value"]) for r in access["filament_rules"])
    return GroupFilamentPolicy(group.name, access["filament_rule_mode"], rules)


# -- the callers --------------------------------------------------------------------


async def _restricted_groups(db: AsyncSession, user: Any) -> list[Group]:
    """The person's groups with ``restrict_filaments`` — from the loaded groups (``User.groups``
    is ``selectin``), or asked of the database when the person came without them."""
    state = inspect(user, raiseerr=False)
    if state is not None and "groups" not in state.unloaded:
        return [g for g in user.groups if g.restrict_filaments]
    rows = await db.execute(
        select(Group)
        .join(user_groups, user_groups.c.group_id == Group.id)
        .where(user_groups.c.user_id == user.id, Group.restrict_filaments.is_(True))
        .order_by(Group.id)
    )
    return list(rows.scalars())


async def user_filament_scope(db: AsyncSession, user: Any) -> FilamentScope:
    """A person's scope (spec §4). Activity is not read (Р5)."""
    if user is None:
        return ALL_FILAMENTS
    if user.is_admin:
        return ALL_FILAMENTS
    restricted = await _restricted_groups(db, user)
    if not restricted:
        return ALL_FILAMENTS
    return FilamentScope((tuple(policy_for_group(g) for g in sorted(restricted, key=lambda g: g.id)),))


def user_filament_restricted(user: Any) -> bool:
    """Is this person limited to some filaments? From the loaded groups, no database."""
    if user is None or user.is_admin:
        return False
    return any(g.restrict_filaments for g in user.groups)


async def key_filament_scope(db: AsyncSession, owner: Any) -> FilamentScope:
    """An API key's scope: its owner's."""
    return await user_filament_scope(db, owner)


async def chat_filament_scope(db: AsyncSession, chat: Any) -> FilamentScope:
    """A Telegram chat's scope at a door: its group's policy when restricted ∩ its linked person's (П3)."""
    if chat is None:
        return ALL_FILAMENTS
    scope = ALL_FILAMENTS
    group = chat.group
    if group is not None and group.restrict_filaments:
        scope = FilamentScope(((policy_for_group(group),),))
    if chat.user_id is not None:
        from backend.app.models.user import User  # noqa: PLC0415

        person = chat.user if chat.user is not None else await db.get(User, chat.user_id)
        scope = intersect(scope, await user_filament_scope(db, person) if person is not None else NO_FILAMENTS)
    return scope


async def writer_filament_scope(db: AsyncSession, authority: Any, fallback_user: Any = None) -> FilamentScope:
    """The scope a door judges a new or changed job by (spec §4): whoever writes, read from the
    writer's captured authority — a session's person, a key's owner, a connector receipt's actor,
    a Telegram chat (its group ∩ its linked person). ``authority`` None is a trusted server writer
    or a direct Python call: ``fallback_user``'s scope, every filament without one."""
    from backend.app.services.domain_authority import ChatWriter  # noqa: PLC0415
    from backend.app.services.publication_authority import current_creator  # noqa: PLC0415

    if isinstance(authority, ChatWriter) or getattr(authority, "kind", None) == "telegram_chat":
        from backend.app.models.telegram_chat import TelegramChat  # noqa: PLC0415

        chat = await db.get(TelegramChat, authority.chat_row_id)
        return await chat_filament_scope(db, chat) if chat is not None else NO_FILAMENTS
    if authority is None:
        return await user_filament_scope(db, fallback_user)
    person = await current_creator(db, authority, fallback_user)
    return await user_filament_scope(db, person)


async def author_filament_scope(db: AsyncSession, user_id: int | None) -> FilamentScope:
    """The scope background work holds a person's job to (spec §6.4): ``user_id`` None — no
    person, every filament; an author whose row is gone — none."""
    from backend.app.models.user import User  # noqa: PLC0415

    if user_id is None:
        return ALL_FILAMENTS
    user = await db.get(User, user_id)
    if user is None:
        return NO_FILAMENTS
    return await user_filament_scope(db, user)


class AuthorScopes:
    """Authors' scopes for one pass of the router or the rebalancer: each read once per pass,
    and again on the next — a changed rule acts from the next decision (spec §4)."""

    def __init__(self, db: AsyncSession):
        self._db = db
        self._seen: dict[int | None, FilamentScope] = {}

    async def of(self, user_id: int | None) -> FilamentScope:
        if user_id not in self._seen:
            self._seen[user_id] = await author_filament_scope(self._db, user_id)
        return self._seen[user_id]


# -- what is judged (spec §5) --------------------------------------------------------

#: Set by ``filament_routing.effective_slots`` on a channel whose filament id an override erased
#: (its type replaced by an incompatible one, no id given): judged by its material alone.
ID_ERASED = "filament_id_erased"


def channel_filament(slot: Mapping) -> tuple[str | None, str | None]:
    """What a channel asks for, as the rule reads it: its type and id after the overrides."""
    return slot.get("type"), None if slot.get(ID_ERASED) else slot.get("tray_info_idx")


def channel_allowed(scope: FilamentScope, slot: Mapping) -> bool:
    """May the job's author print this channel (``effective_slots`` entry)? A channel whose id an
    override erased is judged by its material alone — an id rule cannot refuse the swap onto one
    of the group's own spools (upstream ``judged_requirements``)."""
    material, filament_id = channel_filament(slot)
    if slot.get(ID_ERASED):
        return scope.may_allow_material(material)
    return scope.allows(material, filament_id)


def source_allowed(scope: FilamentScope, source: Any) -> bool:
    """May the author print from this tray (``FeedSource``)? The ACTUAL spool — ``material`` and
    ``variant`` — never the profile BamDude advertised for it (``rule_variant``,
    ``declared_*``): an advertised profile is not the spool."""
    return scope.allows(source.material, source.variant)


# -- the words ------------------------------------------------------------------------


def describe_filament(material: str | None, filament_id: str | None) -> str:
    """A filament for a sentence: "PETG (GFG03)", "PETG" or "GFG03"."""
    kind = str(material or "").strip()
    ident = str(filament_id or "").strip()
    if kind and ident:
        return f"{kind} ({ident})"
    return kind or ident


def describe_filaments(pairs: Iterable[tuple[str | None, str | None]]) -> str:
    """Each filament named once, sorted: "PETG (GFG03), PLA"."""
    return ", ".join(sorted({describe_filament(m, i) for m, i in pairs} - {""}))
