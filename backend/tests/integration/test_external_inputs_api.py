"""A person's name and link for each external spool input (upstream #3874).

Keyed by the input's stored index (255, 0..8), never the global tray id; only http(s) links
written as a browser reads them; the row dies with its printer.
"""

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from backend.app.models.external_input_setting import ExternalInputSetting


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nothing_named_reads_empty(async_client: AsyncClient, printer_factory):
    printer = await printer_factory()
    response = await async_client.get(f"/api/v1/printers/{printer.id}/external-inputs")
    assert response.status_code == 200
    assert response.json() == {}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_name_and_link_are_kept_per_input(async_client: AsyncClient, printer_factory):
    printer = await printer_factory()
    saved = await async_client.put(
        f"/api/v1/printers/{printer.id}/external-inputs/1",
        json={"name": "  Dryer box ", "link": "http://192.168.1.40:8080/status"},
    )
    assert saved.status_code == 200
    assert saved.json() == {"name": "Dryer box", "link": "http://192.168.1.40:8080/status"}

    listed = await async_client.get(f"/api/v1/printers/{printer.id}/external-inputs")
    assert listed.json() == {"1": {"name": "Dryer box", "link": "http://192.168.1.40:8080/status"}}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_empty_name_and_link_clear_the_input(async_client: AsyncClient, printer_factory, db_session):
    printer = await printer_factory()
    await async_client.put(f"/api/v1/printers/{printer.id}/external-inputs/0", json={"name": "Feeder"})
    cleared = await async_client.put(f"/api/v1/printers/{printer.id}/external-inputs/0", json={"name": " ", "link": ""})
    assert cleared.status_code == 200
    assert (await async_client.get(f"/api/v1/printers/{printer.id}/external-inputs")).json() == {}
    rows = (await db_session.execute(select(ExternalInputSetting))).scalars().all()
    assert rows == []


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("ext_index", [-1, 9, 254])
async def test_an_index_outside_the_inputs_is_refused(async_client: AsyncClient, printer_factory, ext_index):
    printer = await printer_factory()
    response = await async_client.put(f"/api/v1/printers/{printer.id}/external-inputs/{ext_index}", json={"name": "X"})
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.integration
async def test_an_unknown_printer_is_404(async_client: AsyncClient):
    response = await async_client.put("/api/v1/printers/999999/external-inputs/0", json={"name": "X"})
    assert response.status_code == 404


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize(
    "link",
    [
        "javascript:alert(1)",
        "data:text/html,x",
        "ftp://nas.local/",
        "printer.local",
        "http://exa mple.com/",
        "http://example.com\\@evil.com/",
        "http://192.168.1/",
        "http://0x7f000001/",
        "http://host:0/",
        "http://host:70000/",
        "http://[fe80::1%25eth0]/",
        "http://a​b.com/",
    ],
)
async def test_a_link_a_browser_would_not_open_as_written_is_refused(async_client: AsyncClient, printer_factory, link):
    printer = await printer_factory()
    response = await async_client.put(f"/api/v1/printers/{printer.id}/external-inputs/0", json={"link": link})
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize(
    "link",
    ["http://192.168.1.40/", "https://dryer.lan:8443/ui", "http://[2001:db8::1]:8080/", "HTTP://Feeder.Local/"],
)
async def test_lan_and_plain_http_links_are_accepted(async_client: AsyncClient, printer_factory, link):
    printer = await printer_factory()
    response = await async_client.put(f"/api/v1/printers/{printer.id}/external-inputs/0", json={"link": link})
    assert response.status_code == 200
    assert response.json()["link"] == link


@pytest.mark.asyncio
@pytest.mark.integration
async def test_the_batch_answers_each_printer_as_the_single_route(async_client: AsyncClient, printer_factory):
    first = await printer_factory()
    second = await printer_factory()
    await async_client.put(f"/api/v1/printers/{first.id}/external-inputs/0", json={"name": "Ext dryer"})
    response = await async_client.get(
        "/api/v1/printers/external-inputs/batch", params=[("ids", first.id), ("ids", second.id)]
    )
    assert response.status_code == 200
    assert response.json() == {str(first.id): {"0": {"name": "Ext dryer", "link": None}}, str(second.id): {}}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_the_rows_go_with_their_printer(async_client: AsyncClient, printer_factory, db_session):
    printer = await printer_factory()
    await async_client.put(f"/api/v1/printers/{printer.id}/external-inputs/2", json={"name": "Ext-3 buffer"})
    deleted = await async_client.delete(f"/api/v1/printers/{printer.id}")
    assert deleted.status_code == 200
    rows = (await db_session.execute(select(ExternalInputSetting))).scalars().all()
    assert rows == []
