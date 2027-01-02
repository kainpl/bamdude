"""The slicer sidecar's code version, and what the Slice dialog is told about it (G12, decision 6).

The sidecar images are built from the fork whenever the operator rebuilds
them, independently of this BamDude. The sidecar reports its own code version
on ``/health``; the backend states the version it needs, and the health answer
the Slice dialog's slicer cards read says when the running sidecar is older.
An older sidecar is still a healthy one: slicing goes on as far as it can.
"""

from __future__ import annotations

import httpx
import pytest

from backend.app.api.routes import slicer_presets
from backend.app.services import slicer_routing
from backend.app.services.slicer_api import (
    REQUIRED_SIDECAR_VERSION,
    SidecarVersion,
    sidecar_facts,
    sidecar_is_outdated,
    sidecar_version_of,
)

COMMIT = "ff37f0609951e6c61005244edfa9efb31219b216"


class TestReadingTheVersion:
    def test_the_version_is_the_health_bodys_api_version(self):
        # The whole number beside it is for a BamDude that knows no x.y.z; it stopped at 10.
        body = {"status": "healthy", "apiVersion": "1.12.3", "sidecarVersion": 10}
        assert sidecar_version_of(body) == SidecarVersion(1, 12, 3)
        assert str(sidecar_version_of(body)) == "1.12.3"

    @pytest.mark.parametrize("number", [1, 3, 9])
    def test_an_image_older_than_x_y_z_says_a_whole_number(self, number):
        assert sidecar_version_of({"status": "healthy", "sidecarVersion": number}) == (1, number, 0)

    def test_the_parts_are_compared_as_numbers(self):
        assert SidecarVersion(1, 10, 0) > SidecarVersion(1, 9, 5) > SidecarVersion(1, 9)
        assert SidecarVersion(2) > SidecarVersion(1, 99, 99)

    @pytest.mark.parametrize(
        "value", ["3", "1.2", "1.2.3.4", "1.2.3-rc1", "v1.2.3", " 1.2.3", "1.²3.4", 1.2, None, [1, 2, 3]]
    )
    def test_an_api_version_that_is_not_x_y_z_is_none(self, value):
        assert sidecar_version_of({"apiVersion": value}) is None

    def test_an_image_that_reports_none_has_no_version(self):
        assert sidecar_version_of({"status": "healthy", "checks": {}}) is None

    @pytest.mark.parametrize("value", ["3", 3.0, True, None, -1, [3]])
    def test_anything_but_a_whole_positive_number_is_no_version(self, value):
        assert sidecar_version_of({"sidecarVersion": value}) is None

    def test_a_body_that_is_not_an_object_has_no_version(self):
        assert sidecar_version_of(["sidecarVersion", 3]) is None
        assert sidecar_version_of(None) is None


class TestOlderThanNeeded:
    def test_no_version_is_older(self):
        assert sidecar_is_outdated(None) is True

    def test_a_lower_version_is_older(self):
        major, minor, patch = REQUIRED_SIDECAR_VERSION
        assert sidecar_is_outdated(SidecarVersion(major, minor - 1, 99)) is True

    def test_the_needed_version_and_any_later_one_are_not(self):
        assert sidecar_is_outdated(REQUIRED_SIDECAR_VERSION) is False
        major, minor, patch = REQUIRED_SIDECAR_VERSION
        for later in ((major, minor, patch + 1), (major, minor + 5, 0), (major + 1, 0, 0)):
            assert sidecar_is_outdated(SidecarVersion(*later)) is False

    def test_the_backend_needs_a_real_version(self):
        assert isinstance(REQUIRED_SIDECAR_VERSION, SidecarVersion)
        assert REQUIRED_SIDECAR_VERSION >= (1, 1, 0)

    def test_a_sidecar_without_the_stock_named_printer_fix_is_older(self):
        # Sidecar 1.1.0 hands a cloud / imported copy of a stock 0.6 printer preset
        # to the CLI as a user preset of its 0.4 sibling; 1.2.0 does not.
        assert sidecar_is_outdated(SidecarVersion(1, 1)) is True

    def test_a_sidecar_that_drops_a_minus_one_is_older(self):
        # Sidecars 1.1.0 to 1.3.0 drop every -1 a slice is sent, so an automatic value
        # picked in the Slice dialog is sliced with the preset's; 1.4.0 keeps it.
        assert sidecar_is_outdated(SidecarVersion(1, 3)) is True

    def test_a_sidecar_without_every_flow_class_is_older(self):
        # Sidecar 1.4.0 knows only Standard and High Flow and resolves no filament
        # `include` template, which the nozzle plan needs (G01·П1); 1.5.0 does both.
        assert sidecar_is_outdated(SidecarVersion(1, 4)) is True

    def test_a_sidecar_without_the_renumbering_is_older(self):
        # Sidecar 1.5.0 slices where a filament added to a project with mixed filaments
        # needs Bambu Studio's own renumbering first (G01·Н); 1.6.0 renumbers.
        assert sidecar_is_outdated(SidecarVersion(1, 5)) is True

    def test_a_sidecar_without_coded_cli_refusals_is_older(self):
        # Sidecar 1.6.0 answers a slicer CLI refusal in English text only; 1.7.0 adds its
        # number, plate and the slicer's words, which the farm says by its sentence.
        assert sidecar_is_outdated(SidecarVersion(1, 6)) is True

    def test_a_sidecar_without_the_rack_is_older(self):
        # Sidecar 1.7.0 knows one flow per extruder, so an H3C or a P3C is sliced for one hotend
        # whatever its rack holds (#3987); 1.8.0 takes the hotend of every position.
        assert sidecar_is_outdated(SidecarVersion(1, 7)) is True
        assert sidecar_is_outdated(SidecarVersion(1, 8)) is False


class TestWhatASidecarSaysOfItself:
    def test_its_version_node_and_commit(self):
        body = {"apiVersion": "1.10.0", "sidecarVersion": 10, "nodeVersion": "26.15.1", "commit": COMMIT}
        assert sidecar_facts(body) == {
            "sidecar_version": "1.10.0",
            "sidecar_node_version": "26.15.1",
            "sidecar_commit": COMMIT,
        }

    def test_an_older_image_names_its_version_only(self):
        assert sidecar_facts({"sidecarVersion": 9}) == {
            "sidecar_version": "1.9.0",
            "sidecar_node_version": None,
            "sidecar_commit": None,
        }

    def test_what_is_no_version_and_no_commit_is_not_repeated(self):
        # It is written into the support pack and shown to a person: only what it is meant to be.
        said = sidecar_facts({"nodeVersion": "<b>26</b>", "commit": "http://nas/secret", "apiVersion": {"a": 1}})
        assert set(said.values()) == {None}
        assert set(sidecar_facts("<html>").values()) == {None}


@pytest.fixture
def sidecar(monkeypatch):
    """Point the health route at a hand-built sidecar answer."""
    slicer_presets._health_cache.clear()

    async def resolve(db, *, slicer_override=None, wait=True):
        return slicer_routing.SlicerTarget("orcaslicer", base_url="http://sidecar:3003")

    monkeypatch.setattr(slicer_routing, "resolve_slicer", resolve)
    answer: dict = {"status": 200, "json": {}}

    def handler(request: httpx.Request) -> httpx.Response:
        if answer.get("error"):
            raise httpx.ConnectError("refused")
        return httpx.Response(answer["status"], json=answer["json"])

    real_client = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_client(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    yield answer
    slicer_presets._health_cache.clear()


def _health_body(**extra) -> dict:
    return {"status": "healthy", "checks": {"orcaslicer": {"available": True, "version": "2.5.0"}}, **extra}


class TestWhatTheSliceDialogIsTold:
    @pytest.mark.asyncio
    async def test_a_current_sidecar_is_not_called_outdated(self, sidecar):
        sidecar["json"] = _health_body(
            apiVersion=str(REQUIRED_SIDECAR_VERSION), sidecarVersion=10, nodeVersion="26.15.1", commit=COMMIT
        )
        payload = await slicer_presets.get_slicer_health("orcaslicer", db=None, _=None)
        assert payload["healthy"] is True
        assert payload["version"] == "2.5.0"
        assert payload["sidecar_version"] == str(REQUIRED_SIDECAR_VERSION)
        assert payload["sidecar_required"] == str(REQUIRED_SIDECAR_VERSION)
        assert (payload["sidecar_node_version"], payload["sidecar_commit"]) == ("26.15.1", COMMIT)
        assert payload["sidecar_outdated"] is False

    @pytest.mark.asyncio
    async def test_a_sidecar_that_reports_no_version_is_older_but_still_usable(self, sidecar):
        # Every image built before the version existed.
        sidecar["json"] = _health_body()
        payload = await slicer_presets.get_slicer_health("orcaslicer", db=None, _=None)
        assert payload["healthy"] is True
        assert payload["sidecar_version"] is None
        assert payload["sidecar_outdated"] is True

    @pytest.mark.asyncio
    async def test_a_lower_version_is_older(self, sidecar, monkeypatch):
        monkeypatch.setattr("backend.app.services.slicer_api.REQUIRED_SIDECAR_VERSION", SidecarVersion(1, 4))
        sidecar["json"] = _health_body(sidecarVersion=3)
        payload = await slicer_presets.get_slicer_health("orcaslicer", db=None, _=None)
        assert payload["healthy"] is True
        assert payload["sidecar_version"] == "1.3.0"
        assert payload["sidecar_required"] == "1.4.0"
        assert payload["sidecar_outdated"] is True

    @pytest.mark.asyncio
    async def test_an_unreachable_sidecar_is_offline_not_outdated(self, sidecar):
        # "Rebuild the containers" is advice for a sidecar that answered.
        sidecar["error"] = True
        payload = await slicer_presets.get_slicer_health("orcaslicer", db=None, _=None)
        assert payload["healthy"] is False
        assert not payload.get("sidecar_outdated")

    @pytest.mark.asyncio
    async def test_a_sidecar_that_answers_an_error_is_offline_not_outdated(self, sidecar):
        sidecar["status"] = 503
        sidecar["json"] = {"status": "unhealthy", "sidecarVersion": 0}
        payload = await slicer_presets.get_slicer_health("orcaslicer", db=None, _=None)
        assert payload["healthy"] is False
        assert not payload.get("sidecar_outdated")
