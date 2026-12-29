"""The Slice dialog's preset values are flattened by the sidecar of the slicer it slices with.

``GET /slicer/preset-values`` asked the preferred slicer's sidecar whatever the
dialog had picked, so a slice on OrcaSlicer showed – and counted its slots
from – Bambu Studio's profile tree when Bambu Studio was preferred. Each
sidecar bundles its own profiles, and the slice route resolves the preset on
the slice's own sidecar; the dialog now names its slicer and is answered from
the same one.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient

from backend.app.services import slicer_api

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

URLS = {"bambu_studio": "http://bambu-sidecar:3001", "orcaslicer": "http://orca-sidecar:3003"}


async def _values(
    async_client: AsyncClient, db_session, resolved: list | None = None, **params
) -> tuple[dict, list[str]]:
    from backend.app.api.routes import slicer_presets
    from backend.app.api.routes.settings import set_setting
    from backend.app.services.slicer_api import ResolvedProfile

    await set_setting(db_session, "preferred_slicer", "bambu_studio")
    await set_setting(db_session, "bambu_studio_api_url", URLS["bambu_studio"])
    await set_setting(db_session, "orcaslicer_api_url", URLS["orcaslicer"])
    await db_session.commit()

    asked: list[str] = []

    def service(*, base_url, **_kwargs):
        asked.append(base_url)
        svc = MagicMock()

        async def resolve(_profile, category):
            if resolved is not None:
                resolved.append(("category", category))
            return ResolvedProfile({"wall_loops": "3"}, "ok")

        svc.resolve_profile = AsyncMock(side_effect=resolve)
        svc.close = AsyncMock()
        return svc

    async def preset(_db, _user, ref, slot, **_kwargs) -> str:
        if resolved is not None:
            resolved.append(("slot", slot))
        return json.dumps({"name": ref.id, "inherits": ref.id, "from": "system"})

    with (
        patch.object(slicer_presets, "resolve_preset_ref", new=AsyncMock(side_effect=preset)),
        patch.object(slicer_api, "SlicerApiService", side_effect=service),
    ):
        r = await async_client.get(
            "/api/v1/slicer/preset-values", params={"source": "standard", "id": "0.20mm Standard @BBL X1C", **params}
        )
    assert r.status_code == 200, r.text
    return r.json(), asked


async def test_the_dialogs_slicer_answers(async_client: AsyncClient, db_session):
    body, asked = await _values(async_client, db_session, slicer="orcaslicer")

    assert asked == [URLS["orcaslicer"]]
    assert body == {"resolved": True, "values": {"wall_loops": "3"}, "reason": "ok"}


async def test_without_a_slicer_the_preferred_one_answers(async_client: AsyncClient, db_session):
    _, asked = await _values(async_client, db_session)

    assert asked == [URLS["bambu_studio"]]


async def test_an_unknown_slicer_is_the_preferred_one(async_client: AsyncClient, db_session):
    """As every other door that takes a slicer reads it (``resolve_slicer``)."""
    _, asked = await _values(async_client, db_session, slicer="cura")

    assert asked == [URLS["bambu_studio"]]


async def test_a_process_preset_is_flattened_as_a_process(async_client: AsyncClient, db_session):
    resolved: list = []
    await _values(async_client, db_session, resolved, slicer="orcaslicer")

    assert resolved == [("slot", "process"), ("category", "process")]


async def test_a_printer_preset_is_flattened_as_a_machine(async_client: AsyncClient, db_session):
    """The dialog reads the printer's nozzle diameters, which the slicer's `validate` holds the line widths
    to; the sidecar's resolver names a printer preset by its profile directory, `machine`."""
    resolved: list = []
    body, asked = await _values(async_client, db_session, resolved, slicer="orcaslicer", slot="printer")

    assert resolved == [("slot", "printer"), ("category", "machine")]
    assert asked == [URLS["orcaslicer"]]
    assert body["resolved"] is True


async def test_another_slot_is_refused(async_client: AsyncClient, db_session):
    r = await async_client.get(
        "/api/v1/slicer/preset-values", params={"source": "standard", "id": "Generic PLA", "slot": "plate"}
    )

    assert r.status_code == 400
    assert r.json()["detail"] == "Only the 'process', 'printer' and 'filament' slots are supported"
