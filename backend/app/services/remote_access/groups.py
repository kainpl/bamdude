"""What may be done from afar, by groups of actions.

The groups, their states and what each right belongs to are named by the release; the portal only chooses a
state for a group named here. The groups of NEVER have no state to choose: whatever the portal sends, people
and sign-in, backups, the addresses and secrets of integrations and the pairing are changed at home alone.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from backend.app.core.permissions import Permission

FULL, VIEW, HIDDEN = "full", "view", "hidden"
RANK = MappingProxyType({HIDDEN: 0, VIEW: 1, FULL: 2})


@dataclass(frozen=True)
class Action:
    """A group: the states the portal may choose from, widest first, and the one it has when nothing is said."""

    states: tuple[str, ...]
    default: str


_OPEN = Action((FULL, VIEW), FULL)
_HIDEABLE = Action((FULL, VIEW, HIDDEN), FULL)
_SHOWN = Action((FULL, HIDDEN), FULL)
_LOOK_ONLY = Action((FULL, VIEW), VIEW)

ACTIONS: Mapping[str, Action] = MappingProxyType(
    {
        "print": _OPEN,
        "printer_control": _OPEN,
        "camera": _SHOWN,
        "files": _OPEN,
        "delete": _OPEN,
        "archive": _SHOWN,
        "statistics": _SHOWN,
        "workshop": _HIDEABLE,
        "spools": _HIDEABLE,
        "maintenance": _HIDEABLE,
        "plugs": _OPEN,
        "printers": _LOOK_ONLY,
        "settings": _LOOK_ONLY,
        "update": _LOOK_ONLY,
        "firmware": _LOOK_ONLY,
    }
)

NEVER = ("people", "backups", "integration_secrets", "pairing")


@dataclass(frozen=True)
class Need:
    """One thing a request needs from afar: to look at a group or to do something of it. No group: always there."""

    group: str | None
    do: bool


ALWAYS = Need(None, False)


def see(group: str) -> Need:
    return Need(group, False)


def do(group: str) -> Need:
    return Need(group, True)


_P = Permission
_ROWS: tuple[tuple[tuple[Need, ...], tuple[Permission, ...]], ...] = (
    (
        (ALWAYS,),
        (
            _P.PRINTERS_READ,
            _P.QUEUE_READ,
            _P.QUEUE_READ_OWN,
            _P.QUEUE_READ_ALL,
            _P.LIBRARY_READ,
            _P.LIBRARY_READ_OWN,
            _P.LIBRARY_READ_ALL,
            _P.MAKERWORLD_VIEW,
            _P.MANYFOLD_VIEW,
            _P.SMART_PLUGS_READ,
            _P.SMART_SENSORS_READ,
            _P.LABEL_TEMPLATES_READ,
            _P.LABEL_DEVICES_READ,
            _P.PIPELINES_READ,
            _P.KPROFILES_READ,
            _P.NOTIFICATIONS_READ,
            _P.NOTIFICATIONS_INBOX,
            _P.NOTIFICATION_TEMPLATES_READ,
            _P.EXTERNAL_LINKS_READ,
            _P.FIRMWARE_READ,
            _P.SYSTEM_READ,
            _P.SETTINGS_READ,
            _P.API_KEYS_READ,
            _P.USERS_READ,
            _P.USERS_READ_SLIM,
            _P.GROUPS_READ,
            _P.WEBSOCKET_CONNECT,
            # One right both signs in to the service and works with it: the routes say which (routes.TABLE).
            _P.CLOUD_AUTH,
            _P.ORCA_CLOUD_AUTH,
            _P.THREEDFP_AUTH,
            _P.DRUKARMY_AUTH,
        ),
    ),
    (
        (do("print"),),
        (
            _P.QUEUE_CREATE,
            _P.QUEUE_UPDATE_OWN,
            _P.QUEUE_UPDATE_ALL,
            _P.QUEUE_DELETE_OWN,
            _P.QUEUE_DELETE_ALL,
            _P.QUEUE_REORDER,
            _P.PIPELINES_WRITE,
            _P.FARM_RESUME,
        ),
    ),
    (
        (do("printer_control"),),
        (
            _P.PRINTERS_CONTROL,
            _P.PRINTERS_AMS_RFID,
            _P.PRINTERS_CLEAR_PLATE,
            _P.PRINTERS_OPTIONS,
            _P.KPROFILES_CREATE,
            _P.KPROFILES_UPDATE,
            _P.KPROFILES_DELETE,
        ),
    ),
    ((see("camera"),), (_P.CAMERA_VIEW,)),
    # A print nobody may see cannot be repeated, changed or deleted either.
    ((see("archive"),), (_P.ARCHIVES_READ, _P.ARCHIVES_READ_OWN, _P.ARCHIVES_READ_ALL)),
    ((see("archive"), do("print")), (_P.ARCHIVES_REPRINT_OWN, _P.ARCHIVES_REPRINT_ALL)),
    ((see("archive"), do("files")), (_P.ARCHIVES_CREATE, _P.ARCHIVES_UPDATE_OWN, _P.ARCHIVES_UPDATE_ALL)),
    ((see("archive"), do("delete")), (_P.ARCHIVES_DELETE_OWN, _P.ARCHIVES_DELETE_ALL, _P.ARCHIVES_PURGE)),
    (
        (do("files"),),
        (
            _P.PRINTERS_FILES,
            _P.LIBRARY_UPLOAD,
            _P.LIBRARY_UPDATE_OWN,
            _P.LIBRARY_UPDATE_ALL,
            _P.LIBRARY_NOTES_WRITE,
            _P.MAKERWORLD_IMPORT,
            _P.MANYFOLD_IMPORT,
        ),
    ),
    ((do("delete"),), (_P.LIBRARY_DELETE_OWN, _P.LIBRARY_DELETE_ALL, _P.LIBRARY_PURGE)),
    (
        (see("statistics"),),
        (_P.STATS_READ, _P.STATS_FILTER_BY_USER, _P.AMS_HISTORY_READ, _P.PRINTER_SENSOR_HISTORY_READ),
    ),
    ((see("workshop"),), (_P.ORDERS_READ, _P.PRODUCTS_READ, _P.CUSTOMERS_READ, _P.STOCK_READ)),
    (
        (do("workshop"),),
        (
            _P.ORDERS_CREATE,
            _P.ORDERS_UPDATE,
            _P.ORDERS_DELETE,
            _P.ORDERS_FILE_PRINTS,
            _P.PRODUCTS_CREATE,
            _P.PRODUCTS_UPDATE,
            _P.PRODUCTS_DELETE,
            _P.CUSTOMERS_CREATE,
            _P.CUSTOMERS_UPDATE,
            _P.CUSTOMERS_DELETE,
            _P.STOCK_MOVE,
            _P.STOCK_ADJUST,
        ),
    ),
    ((see("spools"),), (_P.INVENTORY_READ, _P.INVENTORY_VIEW_ASSIGNMENTS, _P.INVENTORY_FORECAST_READ)),
    (
        (do("spools"),),
        (
            _P.INVENTORY_CREATE,
            _P.INVENTORY_UPDATE,
            _P.INVENTORY_DELETE,
            _P.INVENTORY_FORECAST_WRITE,
            _P.LABEL_TEMPLATES_WRITE,
            _P.LABEL_JOBS_CREATE,
        ),
    ),
    ((see("maintenance"),), (_P.MAINTENANCE_READ, _P.SPARE_PARTS_READ)),
    (
        (do("maintenance"),),
        (
            _P.MAINTENANCE_CREATE,
            _P.MAINTENANCE_UPDATE,
            _P.MAINTENANCE_DELETE,
            _P.SPARE_PARTS_UPDATE,
            _P.SPARE_PARTS_MANAGE,
        ),
    ),
    ((do("plugs"),), (_P.SMART_PLUGS_CONTROL,)),
    ((do("printers"),), (_P.PRINTERS_UPDATE, _P.PRINTERS_DELETE)),
    (
        (do("settings"),),
        (
            _P.SETTINGS_UPDATE,
            _P.NOTIFICATION_TEMPLATES_UPDATE,
            _P.EXTERNAL_LINKS_CREATE,
            _P.EXTERNAL_LINKS_UPDATE,
            _P.EXTERNAL_LINKS_DELETE,
        ),
    ),
    ((do("update"),), (_P.UPDATES_APPLY,)),
    ((do("firmware"),), (_P.FIRMWARE_UPDATE,)),
    (
        (do("people"),),
        (
            _P.USERS_CREATE,
            _P.USERS_UPDATE,
            _P.USERS_DELETE,
            _P.GROUPS_CREATE,
            _P.GROUPS_UPDATE,
            _P.GROUPS_DELETE,
            _P.API_KEYS_CREATE,
            _P.API_KEYS_UPDATE,
            _P.API_KEYS_DELETE,
        ),
    ),
    ((do("backups"),), (_P.SETTINGS_BACKUP, _P.SETTINGS_RESTORE, _P.GIT_BACKUP, _P.GIT_RESTORE)),
    (
        (do("integration_secrets"),),
        (
            _P.SMART_PLUGS_CREATE,
            _P.SMART_PLUGS_UPDATE,
            _P.SMART_PLUGS_DELETE,
            _P.SMART_SENSORS_CREATE,
            _P.SMART_SENSORS_UPDATE,
            _P.SMART_SENSORS_DELETE,
            _P.NOTIFICATIONS_CREATE,
            _P.NOTIFICATIONS_UPDATE,
            _P.NOTIFICATIONS_DELETE,
            _P.NOTIFICATIONS_USER_EMAIL,
            _P.LABEL_DEVICES_MANAGE,
            _P.LABEL_DEVICES_POLL,
        ),
    ),
    # A new printer is not seen from afar until it is opened for the portal, and that is done at home.
    ((do("pairing"),), (_P.CLOUD_LINK_MANAGE, _P.PRINTERS_CREATE, _P.DISCOVERY_SCAN)),
)

NEEDS: Mapping[Permission, tuple[Need, ...]] = MappingProxyType(
    {right: needs for needs, rights in _ROWS for right in rights}
)
assert len(NEEDS) == sum(len(rights) for _, rights in _ROWS), "a right is named twice"

_UNDESCRIBED = (do("people"),)


def needs_of(permission: str) -> tuple[Need, ...]:
    """What a right needs from afar. One the release does not describe is never possible."""
    return NEEDS.get(permission, _UNDESCRIBED)  # type: ignore[call-overload]


@dataclass(frozen=True)
class RemoteLimits:
    """The state of every group: what a person from afar is left with of their own rights."""

    states: Mapping[str, str]

    def meets(self, need: Need) -> bool:
        if need.group is None:
            return True
        if need.group not in ACTIONS:
            return False
        rank = RANK.get(self.states.get(need.group, HIDDEN), 0)
        return rank >= (RANK[FULL] if need.do else RANK[VIEW])

    def allows(self, permission: str) -> bool:
        return all(self.meets(need) for need in needs_of(permission))


DEFAULT_STATES: Mapping[str, str] = MappingProxyType({key: action.default for key, action in ACTIONS.items()})
# The portal has said nothing yet: everything that can be hidden is hidden, nothing can be done.
CLOSED = RemoteLimits(MappingProxyType({key: action.states[-1] for key, action in ACTIONS.items()}))
