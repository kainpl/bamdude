"""A test waiting for something that does happen waits ``bounds.EVENTUALLY``, not a second or two.

Every CI integration run of 2026-11-29/30 had exactly one red test, a different one each time, and each was the same
thing: ``asyncio.wait_for(<an event, a task, a gather>, 1)`` on a loaded runner. Those bounds only name a hang, so they
are ``EVENTUALLY`` now. This guard keeps new ones from coming back: a ``wait_for`` of an event's ``wait()``, a task or a
gather with a literal bound under 5 s fails, unless a ``TimeoutError`` is the expectation (``pytest.raises``, an
``except``, ``suppress``) or the function is listed below, where the bound is what the test proves.
"""

import ast
import functools
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
ROOT = TESTS.parents[1]
TIMEOUTS = {"TimeoutError", "asyncio.TimeoutError"}

# (file, function): the short bound is the claim, as each name says ("at once", "without waiting", a stalled peer
# that must not block the healthy one).
CLAIMS = {
    (
        "backend/tests/integration/test_connector_camera_recheck.py",
        "test_check_timeout_closes_delivery_but_restore_still_owns_sql",
    ),
    ("backend/tests/integration/test_media_download_jobs.py", "test_the_queue_is_bounded_per_caller"),
    ("backend/tests/test_cloud_link_client.py", "test_a_stop_during_a_long_backoff_returns_at_once"),
    (
        "backend/tests/unit/services/test_g01_d_live_authority.py",
        "test_new_metadata_demand_immediately_schedules_after_inflight_batch",
    ),
    (
        "backend/tests/unit/services/test_g01_g_capture_bounds.py",
        "test_partial_body_timeout_and_cancel_release_actual_byte_charge",
    ),
    (
        "backend/tests/unit/services/test_g01_g_snapshot_byte_budget.py",
        "test_full_partial_byte_budget_aborts_without_waiting_or_reading_more_then_recovers",
    ),
    (
        "backend/tests/unit/services/test_g01_g_snapshot_byte_budget.py",
        "test_native_timeout_and_cancel_keep_input_charged_until_actual_future_completion",
    ),
    (
        "backend/tests/unit/services/test_g01_g_snapshot_byte_budget.py",
        "test_six_prefix_stalled_bodies_charge_only_received_bytes_and_recover",
    ),
    (
        "backend/tests/unit/services/test_g01_g_snapshot_contention.py",
        "test_headers_and_body_and_decode_share_original_capture_budget",
    ),
    (
        "backend/tests/unit/services/test_g01_g_snapshot_contention.py",
        "test_six_stalled_headers_do_not_starve_two_healthy_cameras_and_one_shot",
    ),
    ("backend/tests/unit/test_extract_video_last_frame.py", "short_wait_for"),
    ("backend/tests/unit/test_finish_photo_from_timelapse.py", "test_a_cancel_during_the_extraction_leaves_no_file"),
    ("backend/tests/unit/test_websocket_delivery.py", "test_overflow_evicts_only_the_slow_client_and_releases_owners"),
    ("backend/tests/unit/test_websocket_delivery.py", "test_shutdown_interrupts_a_stalled_close"),
    ("backend/tests/unit/test_websocket_delivery.py", "test_stalled_first_browser_does_not_block_a_healthy_viewer"),
}


def _dotted(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _dotted(node.value) + "." + node.attr
    return ""


def _names(node) -> list[str]:
    if node is None:
        return []
    return [_dotted(e) for e in node.elts] if isinstance(node, ast.Tuple) else [_dotted(node)]


def _expects_timeout(node) -> bool:
    if isinstance(node, (ast.With, ast.AsyncWith)):
        for item in node.items:
            call = item.context_expr
            if not isinstance(call, ast.Call) or not call.args:
                continue
            name = _dotted(call.func)
            if name == "pytest.raises" and TIMEOUTS & set(_names(call.args[0])):
                return True
            if name.endswith("suppress") and TIMEOUTS & {_dotted(a) for a in call.args}:
                return True
    if isinstance(node, ast.Try):
        return any(TIMEOUTS & set(_names(handler.type)) for handler in node.handlers)
    return False


def _eventual(awaited) -> bool:
    """An event's wait(), a task or future by name, or a gather/shield of them: something the test expects to end."""
    if isinstance(awaited, (ast.Name, ast.Attribute, ast.Subscript)):
        return True
    if isinstance(awaited, ast.Call):
        name = _dotted(awaited.func)
        return (name.endswith(".wait") and not awaited.args) or name in ("asyncio.gather", "asyncio.shield")
    return False


def short_eventual_waits(root: Path, base: Path = ROOT) -> list[tuple[str, str, int]]:
    found = []
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "wait_for(" not in text:
            continue
        tree = ast.parse(text)
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call) and _dotted(call.func).endswith("wait_for") and call.args):
                continue
            bound = (
                call.args[1]
                if len(call.args) > 1
                else next((k.value for k in call.keywords if k.arg == "timeout"), None)
            )
            if not (isinstance(bound, ast.Constant) and isinstance(bound.value, int | float) and bound.value < 5):
                continue
            if not _eventual(call.args[0]):
                continue
            node, function, negative = call, "<module>", False
            while node in parents:
                node = parents[node]
                if _expects_timeout(node):
                    negative = True
                    break
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    function = node.name
                    break
            if not negative:
                found.append((path.relative_to(base).as_posix(), function, call.lineno))
    return found


@functools.cache
def _tree() -> tuple:
    return tuple(short_eventual_waits(TESTS))


def test_a_wait_for_something_that_happens_uses_eventually():
    offenders = [(f, fn, line) for f, fn, line in _tree() if (f, fn) not in CLAIMS]
    assert not offenders, (
        "a wait for an event, a task or a gather with a bound under 5 s: use backend.tests.bounds.EVENTUALLY, or list "
        "the function in CLAIMS when the short bound is what it proves:\n"
        + "\n".join(f"{f}:{line} ({fn})" for f, fn, line in offenders)
    )


def test_every_listed_claim_still_has_its_short_bound():
    present = {(f, fn) for f, fn, _ in _tree()}
    assert not CLAIMS - present, sorted(CLAIMS - present)


def test_the_scan_sees_a_short_eventual_wait_and_not_an_expected_timeout(tmp_path):
    (tmp_path / "test_x.py").write_text(
        "import asyncio, pytest\n"
        "async def test_short(event):\n"
        "    await asyncio.wait_for(event.wait(), 1)\n"
        "async def test_negative(event):\n"
        "    with pytest.raises(asyncio.TimeoutError):\n"
        "        await asyncio.wait_for(event.wait(), 0.2)\n"
        "async def test_long(event):\n"
        "    await asyncio.wait_for(event.wait(), 15)\n"
        "async def test_a_call(client):\n"
        "    await asyncio.wait_for(client.get('/x'), 1)\n",
        encoding="utf-8",
    )
    found = short_eventual_waits(tmp_path, tmp_path)
    assert [(fn, line) for _, fn, line in found] == [("test_short", 3)]
