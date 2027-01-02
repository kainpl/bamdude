"""What may be done from afar: every right belongs to a group the release names."""

import pytest

from backend.app.core.permissions import Permission
from backend.app.services.remote_access.groups import ACTIONS, CLOSED, NEEDS, NEVER, Need, RemoteLimits, needs_of

# The agreement with the portal, written out apart from the code (vault: farm-remote-access-plan).
DO_OR_VIEW = {"print", "printer_control", "files", "delete", "plugs"}
THREE = {"workshop", "spools", "maintenance"}
SHOWN_OR_HIDDEN = {"camera", "archive", "statistics"}
CLOSED_BY_DEFAULT = {"printers", "settings", "update", "firmware"}


def everything(state: str = "full") -> RemoteLimits:
    return RemoteLimits({key: state if state in action.states else "full" for key, action in ACTIONS.items()})


def test_the_groups_are_the_ones_agreed_with_the_portal():
    agreed = dict.fromkeys(DO_OR_VIEW, (("full", "view"), "full"))
    agreed |= dict.fromkeys(THREE, (("full", "view", "hidden"), "full"))
    agreed |= dict.fromkeys(SHOWN_OR_HIDDEN, (("full", "hidden"), "full"))
    agreed |= dict.fromkeys(CLOSED_BY_DEFAULT, (("full", "view"), "view"))
    assert {key: (action.states, action.default) for key, action in ACTIONS.items()} == agreed
    assert set(NEVER) == {"people", "backups", "integration_secrets", "pairing"}
    assert not set(NEVER) & set(ACTIONS)


def test_every_right_says_what_it_needs_from_afar():
    missing = sorted(p.value for p in Permission if p not in NEEDS)
    assert not missing, (
        f"new rights: say in remote_access/groups.NEEDS which group of actions they belong to: {missing}"
    )
    named = {need.group for needs in NEEDS.values() for need in needs}
    assert named - {None} <= set(ACTIONS) | set(NEVER)


def test_a_right_nobody_described_is_never_possible():
    assert not everything().allows("something:new")
    assert needs_of("something:new") == (Need("people", True),)


@pytest.mark.parametrize("group", NEVER)
def test_a_group_closed_forever_stays_closed_whatever_the_list_says(group):
    limits = RemoteLimits({**everything().states, group: "full"})
    assert not limits.meets(Need(group, True))
    assert not limits.meets(Need(group, False))


@pytest.mark.parametrize(
    "right",
    [
        "users:create",
        "groups:update",
        "api_keys:create",
        "settings:backup",
        "settings:restore",
        "git:backup",
        "git:restore",
        "smart_plugs:update",
        "smart_sensors:create",
        "notifications:create",
        "label_devices:manage",
        "cloud_link:manage",
    ],
)
def test_people_backups_addresses_and_pairing_are_never_changed_from_afar(right):
    assert not everything().allows(right)


def test_what_a_hidden_group_holds_cannot_be_seen():
    limits = RemoteLimits({**everything().states, "camera": "hidden", "workshop": "hidden", "archive": "hidden"})
    for right in ("camera:view", "orders:read", "customers:read", "stock:read", "archives:read_all"):
        assert not limits.allows(right), right
    # A print nobody may see cannot be repeated, changed or deleted either.
    for right in ("archives:reprint_all", "archives:update_all", "archives:delete_all"):
        assert not limits.allows(right), right
    assert limits.allows("queue:create")
    assert limits.allows("library:delete_all")


def test_view_leaves_the_reading_and_takes_the_doing():
    limits = RemoteLimits({**everything().states, "workshop": "view", "print": "view", "delete": "view"})
    assert limits.allows("orders:read") and not limits.allows("orders:update")
    assert limits.allows("queue:read_all") and not limits.allows("queue:reorder")
    assert limits.allows("library:read_all") and not limits.allows("library:delete_own")
    assert limits.allows("library:upload")


def test_before_the_portal_has_said_anything_nothing_can_be_done():
    for right in Permission:
        doing = any(need.do for need in NEEDS[right])
        hideable = any(need.group and "hidden" in ACTIONS[need.group].states for need in NEEDS[right] if not need.do)
        if doing or hideable:
            assert not CLOSED.allows(right), right
    assert CLOSED.allows("printers:read")


def test_reading_is_never_closed_except_by_a_group_that_hides():
    only_view = RemoteLimits({key: "view" if "view" in a.states else "full" for key, a in ACTIONS.items()})
    for right in Permission:
        if right.value.split(":")[1].startswith("read") or right.value.endswith(":view"):
            assert only_view.allows(right), right
