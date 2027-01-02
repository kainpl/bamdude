"""A route nobody thought of for a request from afar fails here, not at somebody's farm."""

import inspect
import re
import typing

import pytest
from fastapi import Depends, FastAPI, Form as FormField, Request
from fastapi.params import Form
from fastapi.routing import APIRoute, APIWebSocketRoute
from pydantic import BaseModel

from backend.app.core.auth import RequirePermission
from backend.app.core.permissions import Permission
from backend.app.core.remote_gate import Asks, asked_of, remote_gate, route_open
from backend.app.main import app
from backend.app.services.remote_access.groups import ACTIONS, FULL, Need, RemoteLimits, needs_of
from backend.app.services.remote_access.routes import API, FAMILIES, NEVER, PAGE, TABLE, row_of

WRITES = {"POST", "PUT", "PATCH", "DELETE"}
EVERYTHING = RemoteLimits(dict.fromkeys(ACTIONS, FULL))


def routes_of(application):
    for route in application.routes:
        if isinstance(route, APIRoute):
            for method in sorted(route.methods):
                yield method, route
        elif isinstance(route, APIWebSocketRoute):
            yield "WEBSOCKET", route


API_ROUTES = [(method, route) for method, route in routes_of(app) if route.path.startswith(API + "/")]


def does(asks: Asks) -> bool:
    """Whether meeting the gate takes a right to change something."""
    answers = [any(need.do for need in needs_of(right)) for right in asks.rights]
    return all(answers) if asks.any_of else any(answers)


def unanswered(application) -> list[str]:
    missing = []
    for method, route in routes_of(application):
        if row_of(method, route.path) is not None:
            continue
        asked = list(asked_of(route.dependant))
        if not asked:
            missing.append(f"{method} {route.path}: no right and no row")
        elif method in WRITES and not any(does(asks) for asks in asked):
            missing.append(f"{method} {route.path}: writes with rights to read, and has no row")
    return missing


def test_every_route_has_an_answer():
    assert unanswered(type("Api", (), {"routes": [route for _, route in API_ROUTES]})) == []


def test_every_row_names_a_route():
    named = {(method, route.path) for method, route in API_ROUTES}
    paths = {path for _, path in named}
    assert [row for row in TABLE if row not in named and not (row[0] == "*" and row[1] in paths)] == []
    for method, family, _ in FAMILIES:
        assert any(path.startswith(family) and method in ("*", m) for m, path in named), f"{method} {family}**"


def test_what_is_not_the_api_has_no_way_in_but_the_page():
    """The entrance passes on ``/api/`` and the files of the page alone."""
    gateless = {
        getattr(route, "path", "") for route in app.routes if not isinstance(route, (APIRoute, APIWebSocketRoute))
    }
    assert not [path for path in gateless if path.startswith("/api")]
    rest = [(method, route) for method, route in routes_of(app) if not route.path.startswith(API + "/")]
    opened = {(method, route.path) for method, route in rest if route_open(route, method, EVERYTHING)}
    assert {path for _, path in opened} == PAGE | {"/{full_path:path}"}
    assert {method for method, _ in opened} == {"GET", "HEAD"}
    assert ("GET", "/health") in {(method, route.path) for method, route in rest} - opened


def test_the_fence_stands_before_every_route():
    for method, route in API_ROUTES:
        assert route.dependant.dependencies[0].call is remote_gate, f"{method} {route.path}"


def test_a_new_route_without_an_answer_is_told():
    made = FastAPI(dependencies=[Depends(remote_gate)])

    @made.get("/api/v1/new")
    async def read(): ...

    @made.post("/api/v1/new")
    async def write(_=RequirePermission(Permission.PRINTERS_READ)): ...

    @made.post("/api/v1/known")
    async def known(_=RequirePermission(Permission.PRINTERS_CONTROL)): ...

    told = [line for line in unanswered(made) if "/api/v1/" in line]
    assert told == [
        "GET /api/v1/new: no right and no row",
        "POST /api/v1/new: writes with rights to read, and has no row",
    ]
    answers = {(m, r.path): route_open(r, m, EVERYTHING) for m, r in routes_of(made) if r.path.startswith(API)}
    assert answers == {("GET", "/api/v1/new"): False, ("POST", "/api/v1/new"): True, ("POST", "/api/v1/known"): True}


# --- An address, a path or a secret in a request ----------------------------------------------------------------

WORD = re.compile(
    r"url|host|(^|_)ip($|_)|address|path|endpoint|broker|password|secret|access_code|api_key|webhook|(^|_)token$"
)

# Every field so named on a route that may be opened from afar, and why it may be sent.
SENDABLE = {
    # Written, never read back; where BamDude signs in with it is changed at home (below).
    "PrinterUpdate.access_code",
    # What is typed to sign in.
    "LoginRequest.password",
    "TwoFAVerifyRequest.pre_auth_token",
    "EmailOTPSendRequest.pre_auth_token",
    "OIDCExchangeRequest.oidc_token",
    # Links a person follows; BamDude itself does not.
    "ArchiveUpdate.external_url",
    "FileExternalUrlUpdate.external_url",
    "ExternalLinkCreate.url",
    "ExternalLinkUpdate.url",
    "MaintenanceTypeCreate.wiki_url",
    "MaintenanceTypeUpdate.wiki_url",
    "MakerWorldResolveRequest.url",
    "ProductCreate.source_url",
    "ProductUpdate.source_url",
    "ProductPartCreate.sourcing_url",
    "ProductPartUpdate.sourcing_url",
    "ProjectCreate.url",
    "ProjectUpdate.url",
    "SparePartItemUpdate.purchase_url",
    # Where a person hands their parcels over, in the words of Nova Poshta's own directory.
    "Origin.address",
    # A file on the printer, within its own storage.
    "ArchiveRemoteFile.path",
    "PrinterDownloadRequest.paths",
    # Words of a document and of a bug report.
    "AppSettingsUpdate.document_supplier_address",
    "EnvironmentSurvey.host",
    "EnvironmentSurvey.host_other",
    # A mark of what the window showed, checked when it comes back.
    "ReplanRequest.inputs_token",
    "ReplanRequest.proposal_token",
    "ResourceReplan.inputs_token",
    "ResourceReplan.proposal_token",
    "ResourceUpdate.expected_token",
    "RecountWrite.expected_token",
    "RecoveryApplyRequest.preview_token",
    "QueueAutoTransferApply.token",
    "StockClaim.preview_token",
    "PlateAnswerIn.expected_gate_token",
    "DraftEntry.line_token",
    "DraftEntry.source_token",
    "DraftPreviewRequest.inputs_token",
    "WorkingAction.inputs_token",
    "WorkingEntry.line_token",
    "WorkingEntry.source_token",
    "WorkingWrite.inputs_token",
    "SlicerSettingCreate.replaces_token",
}
# On such a route too, and refused by the route itself from afar: ``test_remote_gate.py`` sends each of them.
REFUSED_BY_THE_ROUTE = {
    "PrinterCreate": {"external_camera_url", "external_camera_snapshot_url", "secret_actions", "base_url"},
    "PrinterUpdate": {
        "ip_address",
        "external_camera_url",
        "external_camera_snapshot_url",
        "secret_actions",
        "base_url",
    },
    "AppSettingsUpdate": None,  # ADMIN_SETTING_FIELDS, whole
}


def _models(annotation, found):
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation in found:
            return
        found.add(annotation)
        for field in annotation.model_fields.values():
            _models(field.annotation, found)
    for inner in typing.get_args(annotation) or ():
        _models(inner, found)


def _bodies(dependant):
    return _params(dependant, "body_params")


def _params(dependant, kind):
    yield from getattr(dependant, kind)
    for inner in dependant.dependencies:
        yield from _params(inner, kind)


# What the address of a request or a form may name so. ``token`` anywhere is the short-lived one of a picture, the
# camera or a download: whoever shows it is checked.
ASKABLE = {
    # Compared with the saved one, never called.
    "GET /api/v1/settings/spoolman/address-change-preview: url",
    # Only from the picture servers of MakerWorld, by a list in the code.
    "GET /api/v1/makerworld/thumbnail: url",
    # A file on the printer, within its own storage.
    "DELETE /api/v1/printers/{printer_id}/files: path",
    "GET /api/v1/printers/{printer_id}/files: path",
    "GET /api/v1/printers/{printer_id}/files/download: path",
    "GET /api/v1/printers/{printer_id}/files/gcode: path",
    "GET /api/v1/printers/{printer_id}/files/plates: path",
}
# A body that says nothing of what is in it, or that the route reads itself: gone through by hand, no address and no
# secret.
WITHOUT_A_MODEL = {
    "PATCH /api/v1/archives/{archive_id}/project-page",
    "POST /api/v1/archives/{archive_id}/geometry-preview",
    "POST /api/v1/archives/{archive_id}/slice",
    "POST /api/v1/archives/{archive_id}/slice-mixes",
    "POST /api/v1/archives/{archive_id}/slice-plan",
    "POST /api/v1/archives/{archive_id}/timelapse/process",
    "POST /api/v1/drukarmy/orders/{project_id}/videos",
    "POST /api/v1/inventory/spools/reset-consumed-counter-bulk",
    "POST /api/v1/library/files/{file_id}/geometry-preview",
    "POST /api/v1/library/files/{file_id}/slice",
    "POST /api/v1/library/files/{file_id}/slice-mixes",
    "POST /api/v1/library/files/{file_id}/slice-plan",
    "POST /api/v1/printers/{printer_id}/files/download-zip",
    "POST /api/v1/printers/{printer_id}/files/import-to-library",
    "POST /api/v1/settings/overlay-logo",
    "POST /api/v1/spoolman/inventory/spools/reset-consumed-counter-bulk",
    "PUT /api/v1/archives/tags/{tag_name}",
    "PUT /api/v1/products/{product_id}/cover-image",
}


def _beside_the_models(routes):
    """Of every route that may be opened: addresses and secrets in the query or a form, and bodies without a model."""
    named, loose = set(), set()
    for method, route in routes:
        if not isinstance(route, APIRoute) or not route_open(route, method, EVERYTHING):
            continue
        where = f"{method} {route.path}"
        forms = [param for param in _bodies(route.dependant) if isinstance(param.field_info, Form)]
        for param in [*_params(route.dependant, "query_params"), *forms]:
            if param.alias != "token" and WORD.search(param.alias):
                named.add(f"{where}: {param.alias}")
        by_hand = READS_IT_ITSELF.search(inspect.getsource(route.endpoint))
        if by_hand or any(_says_nothing(param.field_info.annotation) for param in _bodies(route.dependant)):
            loose.add(where)
    return named, loose


READS_IT_ITSELF = re.compile(r"\brequest\.(json|body|form|stream)\(")


def _says_nothing(annotation) -> bool:
    parts = typing.get_args(annotation)
    if annotation in (dict, typing.Any) or typing.get_origin(annotation) is dict:
        return True
    return any(_says_nothing(part) for part in parts)


def test_an_address_in_the_query_a_form_or_a_body_without_a_model_is_thought_of_too():
    assert _beside_the_models(API_ROUTES) == (ASKABLE, WITHOUT_A_MODEL)


def test_one_added_there_is_seen():
    made = FastAPI()

    @made.get("/api/v1/printers/{printer_id}/camera/status")
    async def status(stream_url: str | None = None, _=RequirePermission(Permission.PRINTERS_READ)): ...

    @made.post("/api/v1/printers/{printer_id}/jog")
    async def form(server_host: str = FormField(""), _=RequirePermission(Permission.PRINTERS_CONTROL)): ...

    @made.post("/api/v1/macros/{macro_id}/execute")
    async def body(what: dict[str, str], _=RequirePermission(Permission.PRINTERS_CONTROL)): ...

    @made.post("/api/v1/printers/{printer_id}/clear-plate")
    async def raw(request: Request, _=RequirePermission(Permission.PRINTERS_CONTROL)):
        return await request.json()

    assert _beside_the_models(list(routes_of(made))) == (
        {
            "GET /api/v1/printers/{printer_id}/camera/status: stream_url",
            "POST /api/v1/printers/{printer_id}/jog: server_host",
        },
        {"POST /api/v1/macros/{macro_id}/execute", "POST /api/v1/printers/{printer_id}/clear-plate"},
    )


def test_every_address_and_secret_a_request_may_carry_is_thought_of():
    from backend.app.api.routes.settings import ADMIN_SETTING_FIELDS

    carried = set()
    for method, route in API_ROUTES:
        if not route_open(route, method, EVERYTHING) or not isinstance(route, APIRoute):
            continue
        for param in _bodies(route.dependant):
            found: set[type[BaseModel]] = set()
            _models(param.field_info.annotation, found)
            bodies = {model.__name__ for model in found} & REFUSED_BY_THE_ROUTE.keys()
            for model in found:
                for name in model.model_fields:
                    if not WORD.search(name):
                        continue
                    if "AppSettingsUpdate" in bodies and name in ADMIN_SETTING_FIELDS | {"secret_actions"}:
                        continue
                    if any(name in (REFUSED_BY_THE_ROUTE[body] or ()) for body in bodies):
                        continue
                    carried.add(f"{model.__name__}.{name}")
    assert carried - SENDABLE == set()
    assert SENDABLE - carried == set()


# --- Written by hand, so that a mistake in the table shows ------------------------------------------------------

CLOSED_WHEN_ONLY_LOOKING = {
    "print": "POST /queue/, POST /queue/{item_id}/start, POST /auto-queue/, POST /archives/{archive_id}/reprint, "
    "POST /system/farm-startup/resume, POST /projects/{project_id}/plan/enqueue",
    "printer_control": "POST /printers/{printer_id}/print/stop, POST /printers/{printer_id}/jog, "
    "POST /macros/{macro_id}/execute, POST /printers/{printer_id}/clear-plate, POST /library/files/{file_id}/print",
    "files": "POST /library/files/, POST /archives/{archive_id}/slicer-token, GET /media-downloads/{grant}/{filename}, "
    "GET /archives/export, POST /library/files/{file_id}/slice, PATCH /archives/{archive_id}",
    "delete": "DELETE /library/files/{file_id}, DELETE /archives/{archive_id}, POST /library/bulk-delete",
    "workshop": "POST /projects/, PATCH /products/{product_id}, POST /drukarmy/requests/{request_id}/take, "
    "PUT /projects/{project_id}/lines/{line_id}/configuration",
    "spools": "POST /inventory/spools, PATCH /inventory/spools/{spool_id}, POST /inventory/labels, POST /label-jobs",
    "maintenance": "POST /maintenance/items/{item_id}/perform, POST /maintenance/types",
    "plugs": "POST /smart-plugs/{plug_id}/control",
    "printers": "PATCH /printers/{printer_id}, DELETE /printers/{printer_id}",
    "settings": "PATCH /settings/, POST /settings/electricity-price, PUT /notification-templates/{template_id}",
    "update": "POST /updates/apply",
    "firmware": "POST /firmware/batch, POST /firmware/updates/{printer_id}/upload",
}
CLOSED_WHEN_HIDDEN = {
    "camera": "GET /printers/{printer_id}/camera/snapshot, POST /printers/camera/stream-token, "
    "GET /printers/{printer_id}/camera/stream",
    "archive": "GET /archives/, GET /archives/{archive_id}, GET /archives/{archive_id}/timelapse, "
    "POST /archives/{archive_id}/reprint, DELETE /archives/{archive_id}",
    "statistics": "GET /statistics/overview, GET /ams-history/{printer_id}/{ams_id}",
    "workshop": "GET /projects/, GET /products/, GET /customers/, GET /stock/items",
    "spools": "GET /inventory/spools, GET /inventory/forecast",
    "maintenance": "GET /maintenance/overview, GET /spare-parts/items",
}
NEVER_OPEN = (
    "POST /printers/, POST /printers/diagnostic, POST /discovery/start, POST /auth/setup, POST /auth/forgot-password, POST /auth/reset-password, POST /users/me/change-password, "
    "POST /auth/2fa/totp/setup, DELETE /auth/2fa/admin/{user_id}, POST /users/, PATCH /users/{user_id}, "
    "POST /cloud-link/remote/enable, GET /cloud-link/status, PATCH /groups/{group_id}, POST /api-keys/, POST /auth/tokens, GET /auth/smtp, POST /auth/ldap/provision, "
    "GET /auth/oidc/providers/all, POST /auth/oidc/providers, GET /settings/backup, POST /settings/restore, "
    "GET /git-backup/config, POST /git-backup/restore, GET /local-backup/status, POST /cloud/login, "
    "POST /drukarmy/device/start, POST /cameras/, POST /cameras/test, POST /smart-plugs/, "
    "PATCH /smart-plugs/{plug_id}, POST /smart-plugs/discover/scan, POST /notifications/, POST /notifications/test-config, "
    "PATCH /label-devices/{device_id}, POST /library/folders/external, POST /virtual-printers, "
    "GET /virtual-printers/my-access-code, POST /cloud-link/pair, GET /metrics, POST /connector/files, "
    "GET /printers/{printer_id}/overlay-status, POST /notifications/external-message, "
    "PUT /nova-poshta/key, DELETE /nova-poshta/key"
)
ALWAYS_OPEN = (
    "GET /auth/status, POST /auth/login, POST /auth/refresh, GET /auth/me, POST /auth/2fa/verify, GET /printers/, "
    "GET /queue/, GET /library/files/, GET /settings/, GET /updates/version, POST /inbox/read-all, "
    "POST /cloud-link/remote/disable, POST /cloud-link/remote/end-sessions"
)


def _named(text):
    by_name = {(method, route.path): route for method, route in API_ROUTES}
    for line in text.split(", "):
        method, path = line.split()
        assert (method, API + path) in by_name, f"no such route: {line}"
        yield line, method, by_name[method, API + path]


def _only(group, state):
    return RemoteLimits({**dict.fromkeys(ACTIONS, FULL), group: state})


@pytest.mark.parametrize("group", ACTIONS)
def test_a_group_that_may_only_be_looked_at_does_nothing(group):
    if "view" not in ACTIONS[group].states:
        assert group not in CLOSED_WHEN_ONLY_LOOKING
        return
    for line, method, route in _named(CLOSED_WHEN_ONLY_LOOKING[group]):
        assert route_open(route, method, EVERYTHING), line
        assert not route_open(route, method, _only(group, "view")), line


@pytest.mark.parametrize("group", CLOSED_WHEN_HIDDEN)
def test_a_hidden_group_is_not_read(group):
    for line, method, route in _named(CLOSED_WHEN_HIDDEN[group]):
        assert route_open(route, method, EVERYTHING), line
        assert not route_open(route, method, _only(group, "hidden")), line


def test_what_is_changed_at_home_alone_never_opens():
    for line, method, route in _named(NEVER_OPEN):
        assert not route_open(route, method, EVERYTHING), line


def test_signing_in_and_the_first_pages_open_with_the_narrowest_list():
    narrowest = RemoteLimits({key: action.states[-1] for key, action in ACTIONS.items()})
    for line, method, route in _named(ALWAYS_OPEN):
        assert route_open(route, method, narrowest), line


def test_a_row_never_opens_what_the_rights_close():
    for method, route in API_ROUTES:
        row = row_of(method, route.path)
        if row is None or row is NEVER:
            continue
        for group in ACTIONS:
            limits = _only(group, ACTIONS[group].states[-1])
            if not all(asks.met_by(limits) for asks in asked_of(route.dependant)):
                assert not route_open(route, method, limits), f"{method} {route.path}"
            if isinstance(row, Need) and not limits.meets(row):
                assert not route_open(route, method, limits), f"{method} {route.path}"
