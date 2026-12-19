"""A printer's module report is the answer to a ``get_version`` BamDude asked in this connection
(spec equipment-wear §2): a reply nobody here asked for installs and removes nothing."""

from unittest.mock import MagicMock

from backend.app.services.bambu_mqtt import BambuMQTTClient, ModuleReport, ReportedModule


def _client(reports: list) -> BambuMQTTClient:
    client = BambuMQTTClient(
        ip_address="192.168.1.100",
        serial_number="PRINTER-SN",
        access_code="12345678",
        on_module_report=reports.append,
    )
    client._client = MagicMock()
    client.state.connected = True
    return client


def _reply(client: BambuMQTTClient, modules: list[dict]) -> None:
    client._handle_version_info({"command": "get_version", "module": modules})


_AMS = {"name": "n3f/0", "product_name": "AMS 2 Pro (1)", "sw_ver": "1", "sn": "19C06A552504488"}


def test_reply_without_request_is_not_a_report():
    reports: list = []
    client = _client(reports)

    _reply(client, [_AMS])

    assert reports == []


def test_reply_after_request_is_a_report():
    reports: list = []
    client = _client(reports)

    assert client.request_version() is True
    _reply(client, [_AMS])
    _reply(client, [_AMS])  # the second is nobody's answer

    assert reports == [ModuleReport(modules=(ReportedModule(name="n3f/0", serial="19C06A552504488", ams_unit=0),))]


def test_a_request_of_the_previous_connection_is_not_this_ones():
    reports: list = []
    client = _client(reports)
    client.request_version()

    client._on_disconnect(None, None)
    _reply(client, [_AMS])

    assert reports == []


def test_ams_unit_normalised_a2l_16():
    reports: list = []
    client = _client(reports)
    client.request_version()

    _reply(client, [{"name": "ams_f1/16", "product_name": "AMS Lite", "sn": "LITE-1"}])

    assert reports[0].modules == (ReportedModule(name="ams_f1/16", serial="LITE-1", ams_unit=6),)


def test_the_report_names_accessories_only():
    """The printer body and its internal boards are no accessory: not reported, never «unaccounted»."""
    reports: list = []
    client = _client(reports)
    client.request_version()

    _reply(
        client,
        [
            {"name": "ota", "product_name": "Bambu Lab X2D", "sw_ver": "01.00", "sn": "PRINTER-SN"},
            {"name": "mc", "product_name": "", "sn": "BOARD-1"},
            {"name": "rv1126", "sw_ver": "00.00.14.74"},
            {"name": "ahb", "product_name": "AMS HUB", "sn": "HUB-1"},
            {"name": "n3f/1", "product_name": "AMS 2 Pro (2)", "sn": ""},
        ],
    )

    assert reports[0].modules == (
        ReportedModule(name="ahb", serial="HUB-1", ams_unit=None),
        ReportedModule(name="n3f/1", serial=None, ams_unit=1),
    )


def test_a_request_on_a_disconnected_client_sends_nothing():
    client = _client([])
    client.state.connected = False

    assert client.request_version() is False
    client._client.publish.assert_not_called()
