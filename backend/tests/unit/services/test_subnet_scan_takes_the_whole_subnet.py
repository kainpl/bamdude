"""A subnet scan covers the subnet it was given, or does not start.

It used to stop after the first 1024 addresses: on a farm's /21 (2046 addresses)
the printers in the upper half were never probed and read as absent, with
nothing saying that half had been skipped.
"""

from unittest.mock import AsyncMock, patch

from backend.app.services.discovery import SCAN_WIDEST_PREFIX, SubnetScanner


async def _probed(subnet: str) -> list[str]:
    scanner = SubnetScanner()
    with patch.object(SubnetScanner, "_probe_host", new_callable=AsyncMock) as probe:
        await scanner.scan_subnet(subnet, timeout=0.01)
    return [call.args[0] for call in probe.await_args_list]


async def test_a_21_is_scanned_to_its_last_address():
    probed = await _probed("10.10.32.0/21")
    assert len(probed) == 2046
    assert probed[0] == "10.10.32.1"
    assert probed[-1] == "10.10.39.254"


async def test_the_widest_subnet_is_scanned_whole():
    assert len(await _probed(f"10.10.32.0/{SCAN_WIDEST_PREFIX}")) == 2 ** (32 - SCAN_WIDEST_PREFIX) - 2


async def test_a_wider_subnet_is_not_scanned_in_part():
    assert await _probed(f"10.10.0.0/{SCAN_WIDEST_PREFIX - 1}") == []


async def test_progress_counts_the_whole_subnet():
    scanner = SubnetScanner()
    with patch.object(SubnetScanner, "_probe_host", new_callable=AsyncMock):
        await scanner.scan_subnet("10.10.32.0/21", timeout=0.01)
    assert scanner.progress == (2046, 2046)
