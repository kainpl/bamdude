"""Only services/channel_failures.py writes the ``failure_*`` columns of a notification channel and a Telegram chat.

What a failure is, when it is over and whether administrators were told are one state: a second writer is how a
failure would be told twice, or never. The shapes looked for: an assignment to the attribute, a keyword argument, a
string (``setattr``, a dict key, SQL). ``failure_reason`` is not looked for: a print archive has a column of that name.
"""

import ast
from pathlib import Path

from backend.app.models.channel_failure import ChannelFailureColumns
from backend.app.models.notification import NotificationProvider
from backend.app.models.telegram_chat import TelegramChat

APP = Path(__file__).resolve().parents[2] / "app"
WRITER = APP / "services" / "channel_failures.py"
# What the API shows of the state under the columns' own names: read there, never written.
SHOWN = {
    APP / "api" / "routes" / "notifications.py",
    APP / "api" / "routes" / "telegram.py",
    APP / "schemas" / "notification.py",
    APP / "schemas" / "telegram_chat.py",
}
STATE = {name for name in vars(ChannelFailureColumns) if name.startswith("failure_")}
COLUMNS = STATE - {"failure_reason"}


def _targets(node: ast.AST) -> list[ast.expr]:
    if isinstance(node, ast.Assign):
        return [leaf for target in node.targets for leaf in ast.walk(target)]
    if isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        return [node.target]
    return []


def _writes(source: str, *, shown: bool = False) -> list[int]:
    hits = []
    for node in ast.walk(ast.parse(source)):
        if any(isinstance(target, ast.Attribute) and target.attr in COLUMNS for target in _targets(node)):
            hits.append(node.lineno)
        if shown:
            continue
        if isinstance(node, ast.Call) and any(keyword.arg in COLUMNS for keyword in node.keywords):
            hits.append(node.lineno)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and any(c in node.value for c in COLUMNS):
            hits.append(node.lineno)
    return hits


def test_the_state_is_six_columns_of_both_rows():
    assert len(STATE) == 6
    for model in (NotificationProvider, TelegramChat):
        assert set(model.__table__.columns.keys()) >= STATE


def test_nobody_else_writes_the_failure_state():
    found = {}
    for path in APP.rglob("*.py"):
        if path == WRITER or path.name in ("channel_failure.py", "m337_notification_channel_failures.py"):
            continue
        if hits := _writes(path.read_text(encoding="utf-8"), shown=path in SHOWN):
            found[path.relative_to(APP).as_posix()] = hits
    assert not found, f"write the failure state through services/channel_failures.py: {found}"


def test_the_guard_sees_every_shape():
    for source in (
        "row.failure_since = now",
        "a, row.failure_since = b",
        "update(P).values(failure_ended_at=now)",
        "setattr(row, 'failure_kind', kind)",
        "values = {'failure_last_at': now}",
        "text('UPDATE telegram_chats SET failure_notified_at = NULL')",
    ):
        assert _writes(source), source
    assert not _writes("print(row.failure_since)")
