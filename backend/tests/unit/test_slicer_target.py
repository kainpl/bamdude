"""``slicer_routing.resolve_slicer``: which slicer, and how it is reached."""

from types import SimpleNamespace
from typing import get_args
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.app.api.routes import slicer_presets
from backend.app.api.routes.library import refuse_unsliceable_request
from backend.app.services import slicer_routing
from backend.app.services.slice_dispatch import http_exception_to_job_error
from backend.app.services.slicer_routing import (
    INSTALLED_REFUSALS,
    SlicerTarget,
    any_sidecar_online,
    installed_slicers,
    refuse_unready,
    resolve_slicer,
)


@pytest.mark.asyncio
async def test_the_callers_pick_and_the_preferred_one(db_session):
    from backend.app.api.routes.settings import set_setting

    await set_setting(db_session, "orcaslicer_api_url", " http://orca:3003 ")
    await set_setting(db_session, "bambu_studio_api_url", "http://bambu:3001")
    assert await resolve_slicer(db_session) == SlicerTarget("bambu_studio", base_url="http://bambu:3001")
    assert (await resolve_slicer(db_session, slicer_override="orcaslicer")).base_url == "http://orca:3003"
    assert (await resolve_slicer(db_session, slicer_override="cura")).kind == "bambu_studio"

    await set_setting(db_session, "preferred_slicer", "cura")
    assert await resolve_slicer(db_session) == SlicerTarget(None)


@pytest.mark.parametrize(
    ("target", "said"),
    [(SlicerTarget(None), "Unknown preferred_slicer"), (SlicerTarget("orcaslicer"), "OrcaSlicer API URL is empty")],
)
def test_nothing_to_talk_to_is_refused(target, said):
    with pytest.raises(HTTPException) as refused:
        refuse_unready(target)
    assert refused.value.status_code == 400
    assert said in refused.value.detail
    with pytest.raises(RuntimeError):
        target.service()


@pytest.mark.asyncio
async def test_two_slicers_have_two_lists_of_presets():
    """One list for all: after the preferred slicer was changed, the other's presets stayed for an hour."""
    slicer_presets._bundled_cache.clear()

    def target(kind):
        service = MagicMock()
        service.__aenter__ = AsyncMock(return_value=service)
        service.__aexit__ = AsyncMock(return_value=False)
        service.list_bundled_profiles = AsyncMock(return_value={"printer": [{"name": f"{kind} printer"}]})
        found = MagicMock(base_url=f"http://{kind}", service=lambda: service, cache_key=lambda: (kind,))
        return found, service

    bambu, asked = target("bambu_studio")
    orca, _ = target("orcaslicer")
    with patch.object(slicer_routing, "resolve_slicer", AsyncMock(side_effect=[bambu, orca, bambu])):
        names = [(await slicer_presets._fetch_bundled_presets(None))["printer"][0].name for _ in range(3)]
    assert names == ["bambu_studio printer", "orcaslicer printer", "bambu_studio printer"]
    assert asked.list_bundled_profiles.await_count == 1
    slicer_presets._bundled_cache.clear()


@pytest.fixture
def installed(monkeypatch):
    """The slicers installed on this computer: ``installed.state`` is what they answer."""
    from backend.app.services.local_slicer import runtime

    answer = SimpleNamespace(state="ready", asked=[])

    async def target(kind, *, wait=True):
        answer.asked.append((kind, wait))
        ready = answer.state == "ready"
        return SlicerTarget(
            kind,
            "installed",
            "http://127.0.0.1:5000" if ready else None,
            state=answer.state,
            version="2.5.4" if ready else None,
            client=MagicMock() if ready else None,
        )

    monkeypatch.setattr(runtime.local_slicers, "target", target)
    return answer


@pytest.mark.asyncio
async def test_each_slicer_has_a_source_of_its_own(db_session, installed):
    from backend.app.api.routes.settings import set_setting

    await set_setting(db_session, "use_slicer_api", "true")
    await set_setting(db_session, "slicer_source_orcaslicer", "installed")
    orca = await resolve_slicer(db_session, slicer_override="orcaslicer")
    assert (orca.source, orca.base_url) == ("installed", "http://127.0.0.1:5000")
    assert orca.service().installed
    assert (await resolve_slicer(db_session, slicer_override="bambu_studio")).source == "sidecar"
    assert installed.asked == [("orcaslicer", True)]
    assert await installed_slicers(db_session) == {"orcaslicer"}


@pytest.mark.asyncio
async def test_with_slicing_on_the_server_off_nothing_starts_the_installed_slicer(db_session, installed):
    """The preset lists are read whatever that switch says: they started its service, and OrcaSlicer's download."""
    from backend.app.api.routes.settings import set_setting

    await set_setting(db_session, "slicer_source_orcaslicer", "installed")
    assert await installed_slicers(db_session) == set()
    target = await resolve_slicer(db_session, slicer_override="orcaslicer")
    assert (target.source, target.state, target.base_url) == ("installed", "off", None)
    assert installed.asked == []
    with pytest.raises(HTTPException) as refused:
        refuse_unready(target)
    assert refused.value.detail["state"] == "off"
    assert (await slicer_presets.get_slicer_health(slicer="orcaslicer", db=db_session))["state"] == "off"


@pytest.mark.asyncio
async def test_an_installed_slicer_that_is_not_ready_is_refused_and_never_replaced(db_session, installed):
    from backend.app.api.routes.settings import set_setting

    await set_setting(db_session, "use_slicer_api", "true")
    await set_setting(db_session, "slicer_source_orcaslicer", "installed")
    await set_setting(db_session, "orcaslicer_api_url", "http://orca:3003")
    installed.state = "too_old"
    target = await resolve_slicer(db_session, slicer_override="orcaslicer")
    assert target.base_url is None
    with pytest.raises(HTTPException) as refused:
        refuse_unready(target)
    assert refused.value.status_code == 503
    assert refused.value.detail["error"] == "slicer_not_ready"
    assert (refused.value.detail["state"], refused.value.detail["slicer"]) == ("too_old", "orcaslicer")
    # Inside a slice job the same refusal is its sentence, not a printed dict.
    assert http_exception_to_job_error(refused.value).detail == refused.value.detail["message"]
    assert refused.value.detail["message"] == "OrcaSlicer on this computer is too old for BamDude. Update it."


def test_every_state_has_its_sentence():
    assert set(INSTALLED_REFUSALS) == set(get_args(slicer_routing.SlicerState)) - {"ready"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "passes"), [("ready", True), ("starting", True), ("restarting", True), ("failed", False)]
)
async def test_a_slice_request_is_refused_at_once_unless_the_slicer_is_starting(db_session, installed, state, passes):
    from backend.app.api.routes.settings import set_setting

    await set_setting(db_session, "use_slicer_api", "true")
    await set_setting(db_session, "slicer_source_orcaslicer", "installed")
    installed.state = state
    request = SimpleNamespace(slicer="orcaslicer", bed_type=None)
    if passes:
        await refuse_unsliceable_request(db_session, request)
    else:
        with pytest.raises(HTTPException) as refused:
            await refuse_unsliceable_request(db_session, request)
        assert refused.value.status_code == 503
    assert installed.asked == [("orcaslicer", False)]


@pytest.mark.asyncio
async def test_calibration_counts_an_installed_slicer_that_is_ready(db_session, installed, monkeypatch):
    from backend.app.api.routes.settings import set_setting

    monkeypatch.setattr(slicer_routing, "_any_sidecar_cache", (float("inf"), ["http://bambu:3001"], False))
    await set_setting(db_session, "use_slicer_api", "true")
    await set_setting(db_session, "bambu_studio_api_url", "http://bambu:3001")
    await set_setting(db_session, "slicer_source_orcaslicer", "installed")
    assert await any_sidecar_online(db_session) is True
    installed.state = "starting"
    assert await any_sidecar_online(db_session) is False


@pytest.mark.asyncio
async def test_the_answer_of_one_address_is_not_given_for_another(db_session, monkeypatch):
    from backend.app.api.routes.settings import set_setting

    asked = []

    async def get(_self, url, **_):
        asked.append(url)
        return SimpleNamespace(status_code=200 if "alive" in url else 503)

    monkeypatch.setattr(slicer_routing, "_any_sidecar_cache", None)
    monkeypatch.setattr("httpx.AsyncClient.get", get)
    await set_setting(db_session, "use_slicer_api", "true")
    await set_setting(db_session, "orcaslicer_api_url", "http://dead:1")
    await set_setting(db_session, "bambu_studio_api_url", "http://dead:2")
    assert await any_sidecar_online(db_session) is False
    assert await any_sidecar_online(db_session) is False
    assert len(asked) == 2
    await set_setting(db_session, "bambu_studio_api_url", "http://alive:2")
    assert await any_sidecar_online(db_session) is True
