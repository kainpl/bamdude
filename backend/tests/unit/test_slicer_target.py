"""``slicer_routing.resolve_slicer``: which slicer, and how it is reached."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.app.api.routes import slicer_presets
from backend.app.services import slicer_routing
from backend.app.services.slicer_routing import SlicerTarget, refuse_unready, resolve_slicer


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
