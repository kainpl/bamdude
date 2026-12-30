"""The text of a daily digest, cut into as many messages as the service takes it (nothing is left out)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.app.services.notification_digest import MESSAGE_LIMIT, digest_messages

NOW = datetime(2026, 12, 30, 12, 0)


def event(title="Print Completed", kind="print_complete", *, minutes=5, printer="P1S-01"):
    return SimpleNamespace(
        event_type=kind, title=title, printer_name=printer, created_at=NOW - timedelta(minutes=minutes)
    )


def length(text: str) -> int:
    """As Telegram counts it: UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def local(moment: datetime) -> datetime:
    return moment.replace(tzinfo=timezone.utc).astimezone()


def test_a_short_digest_is_one_message_as_before():
    entries = [event("Done"), event("Broken", "print_failed", printer=None), event("Done too")]
    [(title, body)] = digest_messages(entries, NOW, limit=4096)
    clock = local(NOW - timedelta(minutes=5)).strftime("%H:%M")
    assert title == "Daily Digest - 3 Events"
    assert body.rstrip("\n").split("\n") == [
        "== Print Complete (2) ==",
        f"  {clock} [P1S-01] Done",
        f"  {clock} [P1S-01] Done too",
        "",
        "== Print Failed (1) ==",
        f"  {clock} Broken",
    ]


def test_times_are_the_farms_not_utc():
    [(_, body)] = digest_messages([event("Yesterday", minutes=60 * 30)], NOW)
    assert local(NOW - timedelta(hours=30)).strftime("%d.%m %H:%M") in body


@pytest.mark.parametrize("letter", ["a", "я", "🖨"])
def test_a_long_digest_is_cut_between_events_and_loses_none(letter):
    entries = [event(f"{letter * 20} #{n:03d}.") for n in range(300)]
    entries += [event(f"{letter * 20} #{n:03d}!", "print_failed") for n in range(40)]
    messages = digest_messages(entries, NOW, limit=4096)

    assert len(messages) > 1
    assert all(length(f"{title}\n{body}") <= 4096 for title, body in messages)
    assert [title for title, _ in messages] == [
        f"Daily Digest - 340 Events ({n}/{len(messages)})" for n in range(1, len(messages) + 1)
    ]
    lines = [line for _, body in messages for line in body.split("\n") if line.startswith("  ")]
    assert [line.split("] ")[1] for line in lines] == [entry.title for entry in entries]


def test_every_message_names_the_events_it_goes_on_with():
    entries = [event(f"Job {n}") for n in range(300)] + [event(f"Bad {n}", "print_failed") for n in range(5)]
    messages = digest_messages(entries, NOW, limit=4096)
    for _, body in messages:
        rows = body.rstrip("\n").split("\n")
        assert rows[0].startswith("== ")
        assert not rows[-1].startswith("== "), "a heading with nothing under it"


def test_the_messages_are_filled_not_one_per_group():
    entries = [event(f"Job {n}", f"kind_{n}") for n in range(60)]
    assert len(digest_messages(entries, NOW, limit=4096)) == 1


def test_one_endless_title_is_shortened_not_refused():
    messages = digest_messages([event("x" * 9000), event("Done")], NOW, limit=4096)
    assert all(length(f"{title}\n{body}") <= 4096 for title, body in messages)
    text = "\n".join(body for _, body in messages)
    assert "xxx…" in text and "Done" in text


def test_a_service_without_a_limit_gets_it_whole():
    [(title, body)] = digest_messages([event("x" * 9000) for _ in range(300)], NOW)
    assert title == "Daily Digest - 300 Events"
    assert body.count("x" * 9000) == 300


def test_the_services_that_refuse_a_longer_message():
    assert MESSAGE_LIMIT == {"telegram": 4096, "discord": 4096}
