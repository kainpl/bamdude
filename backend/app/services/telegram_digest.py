"""A Telegram production day uses the farm clock and completed attempts. Queued events are its drill-down."""

from collections import Counter
from datetime import datetime, time, timedelta, timezone
from functools import partial

from sqlalchemy import case, func, select

from backend.app.i18n import t
from backend.app.models.archive import PrintArchive as A
from backend.app.models.printer import Printer
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.project import Project
from backend.app.models.spool import Spool
from backend.app.models.spool_usage_history import SpoolUsageHistory
from backend.app.services import auto_stock_spool, order_metrics, production_metrics
from backend.app.services.order_queue import live_archive_conditions
from backend.app.services.statistics import outcomes
from backend.app.services.statistics.aggregate import TERMINAL_STATUSES


def _midnight(day):
    # Convert each local midnight separately. Yesterday need not have lasted 24 hours.
    return datetime.combine(day, time.min).astimezone(timezone.utc).replace(tzinfo=None)


def _short(value):
    return " ".join(value.split())[:45]


def _list(names):
    return ", ".join(names[:4]) + (f" +{len(names) - 4}" if len(names) > 4 else "")


def compact(entries, lang):
    counts = Counter(e.event_type for e in entries)
    lines = [t(lang, "telegram_ui", "digest.events", count=len(entries))]
    for kind, count in counts.most_common(10):
        key = f"digest.types.{kind}"
        label = t(lang, "telegram_ui", key)
        lines.append(f"{_short(kind.replace('_', ' ').capitalize()) if label == key else label} · {count}")
    if len(counts) > 10:
        lines.append(t(lang, "telegram_ui", "digest.other", count=sum(n for _, n in counts.most_common()[10:])))
    return "\n".join(lines)


async def _production(db, tr, start, end, scope, finance):
    from backend.app.api.routes.settings import get_setting
    from backend.app.schemas.settings import AppSettings

    conditions = [A.completed_at >= start, A.completed_at < end]
    if scope is not None:
        conditions.append(A.printer_id.in_(scope))
    completed = outcomes.completed()
    good = case((completed & (A.quantity >= A.defective_count), A.quantity - A.defective_count))
    row = (
        await db.execute(
            select(
                func.count(case((completed, 1))),
                func.count(case((outcomes.physical_failure(), 1))),
                func.count(case((outcomes.stopped(), 1))),
                func.sum(good),
                func.count(good),
                func.sum(A.filament_used_grams),
                func.count(A.filament_used_grams),
                func.sum(A.cost),
                func.count(A.cost),
                func.sum(A.wear_cost),
                func.count(A.wear_cost),
            ).where(
                *live_archive_conditions(),
                *conditions,
                A.status.in_(TERMINAL_STATUSES),
                outcomes.not_dispatch_failure(),
            )
        )
    ).one()
    done, failed, stopped, pieces, counted, grams, weighed, cost, priced, wear, valued = row
    total = done + failed + stopped
    if not total:
        return []
    currency = ""
    if finance:
        currency = _short(await get_setting(db, "currency") or AppSettings.model_fields["currency"].default)

    lines = [tr("digest.prints", done=done, failed=failed, stopped=stopped)]
    if counted == done and done:
        lines.append(tr("digest.parts", count=pieces))
    if weighed == total:
        text = tr("digest.filament", kg=f"{grams / 1000:.2f}")
        if finance and priced == total:
            text += f" · {cost:.2f} {currency}"
        lines.append(text)
    if finance and valued == total:
        lines.append(tr("digest.wear", cost=f"{wear:.2f} {currency}"))

    losses = production_metrics.print_losses(*conditions)
    rows = (
        await db.execute(
            select(
                losses.c.reason,
                func.count(),
                func.sum(losses.c.grams),
                func.count(losses.c.grams),
                func.sum(losses.c.cost),
                func.count(losses.c.cost),
            )
            .where(losses.c.basis != "unverified")
            .group_by(losses.c.reason)
            .order_by(losses.c.reason)
        )
    ).all()
    if rows and all(n == known for _, n, _, known, _, _ in rows):
        text = tr("digest.loss", grams=round(sum(r[2] for r in rows)))
        if finance and all(r[1] == r[5] for r in rows):
            text += f" · {sum(r[4] for r in rows):.2f} {currency}"
        lines.extend([text, " · ".join(tr(f"digest.{r[0]}", grams=round(r[2])) for r in rows)])
    return lines


async def _stock(db, tr, week, end):
    count, grams = (
        await db.execute(
            select(func.count(), func.sum(Spool.label_weight)).where(*auto_stock_spool.available_filters())
        )
    ).one()
    if not count and not await db.scalar(select(Spool.id).where(Spool.archived_at.is_(None)).limit(1)):
        return []
    text = tr("digest.stock", count=count, kg=f"{(grams or 0) / 1000:.1f}")
    usage = await db.scalar(
        select(func.sum(SpoolUsageHistory.weight_used)).where(
            SpoolUsageHistory.created_at >= week,
            SpoolUsageHistory.created_at < end,
            SpoolUsageHistory.print_contribution_filter(),
        )
    )
    if grams and usage and usage > 0:
        text += " · " + tr("digest.days", days=round(grams * 7 / usage), rate=f"{usage / 7000:.1f}")
    return [text]


def _order(ctx, tr, since, start, end):
    awards = []
    figures, _ = order_metrics.attribute(ctx, part_attributions=awards)
    # Measure parts credited to this order. A part and a kit are different units.
    finished = {a.id: a.completed_at for a in ctx.archives if a.status == "completed" and a.completed_at}
    recent = Counter()
    today = 0
    for award in awards:
        at = finished.get(award.archive_id)
        if at and since <= at < end:
            recent[award.line_id, award.part_id] += award.quantity
            if at >= start:
                today += award.quantity
    plan = sum(f.quantity for f in figures.values())
    covered = sum(f.covered_units for f in figures.values())
    if not plan or (not today and (covered >= plan or ctx.project.status != "active")):
        return None
    text = f"{_short(ctx.project.name)} · {covered}/{plan} ({covered / plan:.1%})"
    if today:
        text += " · " + tr("digest.added", count=today)
    # Estimate only when every missing part has a rate. A busy line cannot stand in for an idle one.
    needs = [
        (p.remaining, recent[line_id, p.part_id])
        for line_id, line in figures.items()
        for p in line.parts
        if p.remaining
    ]
    if covered < plan and needs and all(rate for _, rate in needs):
        hours = max(missing * 72 / rate for missing, rate in needs)
        text += " · " + (
            tr("digest.etaHours", n=max(1, round(hours))) if hours < 24 else tr("digest.etaDays", n=f"{hours / 24:.1f}")
        )
    return today, text


async def _orders(db, tr, since, start, end):
    moved = select(A.project_id).where(
        *live_archive_conditions(), outcomes.completed(), A.completed_at >= start, A.completed_at < end
    )
    ids = list(
        await db.scalars(
            select(Project.id)
            .where((Project.status == "active") | ((Project.status == "completed") & Project.id.in_(moved)))
            .order_by(Project.id)
            .limit(production_metrics.MAX_ORDERS + 1)
        )
    )
    if not ids:
        return []
    if not await production_metrics.orders_fit(db, ids):
        return [tr("digest.large")]
    rows = [_order(ctx, tr, since, start, end) for ctx in await order_metrics.batch_contexts(db, ids)]
    shown = sorted((r for r in rows if r), reverse=True)
    if not shown:
        return []
    lines = [tr("digest.orders"), *(text for _, text in shown[:5])]
    if len(shown) > 5:
        lines.append(tr("digest.more", count=len(shown) - 5))
    return lines


async def _farm(db, tr, scope, permissions, clock):
    from backend.app.services.printer_manager import printer_manager

    query = (
        select(Printer, PrinterQueue.is_paused)
        .outerjoin(PrinterQueue, PrinterQueue.printer_id == Printer.id)
        .where(Printer.is_active.is_(True), Printer.archived.is_(False))
        .order_by(Printer.id)
    )
    if scope is not None:
        query = query.where(Printer.id.in_(scope))
    rows = (await db.execute(query)).all()
    if not rows:
        return []
    alerts = {"offline": [], "check": [], "paused": [], "clear": [], "low": []}
    low = set()
    if "inventory:read" in permissions:
        from backend.app.models.spool_assignment import SpoolAssignment
        from backend.app.services.inventory_service import build_spool_filters

        filters = await build_spool_filters(db, archived="active", usage="lowstock")
        low = set(
            await db.scalars(
                select(SpoolAssignment.printer_id)
                .join(Spool)
                .where(*filters, SpoolAssignment.printer_id.in_([p.id for p, _ in rows]))
            )
        )
    online = running = held = 0
    for printer, paused in rows:
        pid, name = printer.id, printer.name
        held += bool(paused)
        state, received, stale = printer_manager.peek_status(pid)
        if not state or not state.connected or stale or not received:
            alerts["offline"].append(_short(name))
            continue
        online += 1
        running += state.state == "RUNNING"
        if pid in low:
            alerts["low"].append(_short(name))
        if state.hms_errors:
            alerts["check"].append(_short(name))
        if state.state == "PAUSE":
            alerts["paused"].append(_short(name))
        elif (
            printer.require_plate_clear
            and state.state not in printer_manager.ACTIVE_PRINT_STATES
            and (printer.awaiting_plate_clear or printer_manager.is_awaiting_plate_clear(pid))
        ):
            alerts["clear"].append(_short(name))
    lines = [tr("digest.farm", time=clock, online=online, total=len(rows), running=running)]
    if "queue:read" in permissions and held:
        lines.append(tr("digest.held", count=held))
    attention = [tr(f"digest.{key}", names=_list(names)) for key, names in alerts.items() if names]
    if "maintenance:read" in permissions:
        from backend.app.api.routes.maintenance import maintenance_summary

        report = await maintenance_summary(db, [p for p, _ in rows])
        due = sum(bool(p["due_count"]) for p in report["printers_with_issues"])
        if due:
            attention.append(tr("digest.maintenance", count=due))
    if attention:
        lines.extend([tr("digest.attention"), *attention])
    return lines


async def production(db, chat, lang, now):
    tr = partial(t, lang, "telegram_ui")
    local = now.replace(tzinfo=timezone.utc).astimezone()
    day = local.date()
    start, end = _midnight(day - timedelta(days=1)), _midnight(day)
    scope = chat.printer_scope()
    permissions = chat.get_permissions()
    sections = []
    if {"printers:read", "stats:read", "archives:read_all"} <= permissions:
        sections.append(await _production(db, tr, start, end, scope, chat.digest_finance))
        if scope is None and "orders:read" in permissions:
            sections.append(await _orders(db, tr, _midnight(day - timedelta(days=3)), start, end))
        if scope is None and "inventory:read" in permissions:
            sections.append(await _stock(db, tr, _midnight(day - timedelta(days=7)), end))
    if "printers:read" in permissions:
        sections.append(await _farm(db, tr, scope, permissions, local.strftime("%H:%M")))
    return "\n\n".join("\n".join(section) for section in sections if section)


async def summary(chat, own, parts, lang, now):
    """Prepare the chat's text and keep only this chat's already-filtered event pages."""
    from uuid import uuid4

    from backend.app.core.database import async_session
    from backend.app.models.telegram_chat import TelegramChat

    async with async_session() as db:
        text = ""
        if chat.digest_format == "production":
            text = await production(db, chat, lang, now)
            if text:
                day = now.replace(tzinfo=timezone.utc).astimezone().date() - timedelta(days=1)
                text = f"🏭 BamDude · {day:%d.%m.%Y}\n\n{text}"
        if not text and own:
            text = compact(own, lang)
        if not text or not parts:
            return text, None

        from sqlalchemy import update

        key = uuid4().hex
        details = {
            "key": key,
            "printers": sorted({e.printer_id for e in own if e.printer_id is not None}),
            "pages": [f"{title}\n{body}" for title, body in parts],
        }
        await db.execute(
            update(TelegramChat)
            .where(
                TelegramChat.id == chat.id,
                TelegramChat.provider_id == chat.provider_id,
                TelegramChat.chat_id == chat.chat_id,
            )
            .values(digest_details=details, updated_at=TelegramChat.updated_at)
        )
        await db.commit()
        return text, details_keyboard(lang, key)


def details_keyboard(lang, key, page=None, total=0):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    def button(label, index):
        return InlineKeyboardButton(text=label, callback_data=f"digest:{key}:{index}")

    if page is None:
        buttons = [button(t(lang, "telegram_ui", "digest.details"), 0)]
    else:
        buttons = []
        if page > 0:
            buttons.append(button("◀", page - 1))
        if page + 1 < total:
            buttons.append(button("▶", page + 1))
    return InlineKeyboardMarkup(inline_keyboard=[buttons]) if buttons else None
