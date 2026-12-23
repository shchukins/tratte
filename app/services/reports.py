from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from html import escape
from zoneinfo import ZoneInfo

from app.models import Receipt
from app.services.stats import ImportStatus, PeriodStats


def money(value: Decimal) -> str:
    return f"{value:,.2f} ₽".replace(",", " ").replace(".", ",")


def quantity(value: Decimal) -> str:
    return format(value.normalize(), "f").replace(".", ",")


def label(value: str) -> str:
    """Keep external text on one line and bound its display length before escaping."""
    text = " ".join(value.split())
    if len(text) > 160:
        text = text[:159] + "…"
    return escape(text)


def receipt_local_time(value: datetime, timezone: str) -> datetime:
    return value.astimezone(ZoneInfo(timezone)) if value.tzinfo is not None else value


def message_chunks(text: str) -> Iterable[str]:
    """Split self-contained HTML lines without breaking tags or entities.

    Counting the encoded source in UTF-16 is conservative for Telegram's limit.
    External labels are bounded, so every individual report line fits.
    """
    lines: list[str] = []
    size = 0
    for line in text.splitlines():
        line_size = len(line.encode("utf-16-le")) // 2
        if line_size > 4096:
            raise ValueError("Report line exceeds Telegram's message limit")
        if lines and size + 1 + line_size > 4096:
            yield "\n".join(lines).strip()
            lines, size = [], 0
        size += line_size + bool(lines)
        lines.append(line)
    if lines:
        chunk = "\n".join(lines).strip()
        if chunk:
            yield chunk


def ranking(title: str, rows: list[tuple[str, Decimal]], *, by_quantity: bool = False) -> str:
    formatter = quantity if by_quantity else money
    return "\n".join(
        [f"<b>{title}</b>"]
        + [
            f"{index}. {label(name)} — <b>{formatter(value)}</b>"
            for index, (name, value) in enumerate(rows, 1)
        ]
    )


def vat_line(stats: PeriodStats) -> str:
    if stats.total_vat is None:
        return "НДС по чекам: нет данных"
    line = f"НДС по чекам: <b>{money(stats.total_vat)}</b>"
    if stats.vat_receipt_count < stats.purchase_receipt_count:
        line += f" · указано в {stats.vat_receipt_count} из {stats.purchase_receipt_count} чеков"
    return line


def period_report(stats: PeriodStats, title: str, *, show_categories: bool = False) -> str:
    last_day = stats.end
    dates = stats.start.strftime("%d.%m.%Y")
    if last_day.date() != stats.start.date():
        dates += f" — {last_day:%d.%m.%Y}"
    lines = [f"📊 <b>{label(title)}</b>", f"<i>{dates} · до {stats.end:%H:%M}</i>", ""]
    if not stats.receipt_count:
        lines.extend(["За этот период расходов пока нет.", vat_line(stats)])
        return "\n".join(lines)
    lines.extend(
        [
            f"Всего потрачено: <b>{money(stats.total)}</b>",
            vat_line(stats),
            f"Чеков: <b>{stats.receipt_count}</b>",
            f"Средний чек: <b>{money(stats.average)}</b>",
        ]
    )
    if stats.previous_total is not None:
        if stats.previous_total:
            change = (stats.comparison_total - stats.previous_total) / stats.previous_total * 100
            change_text = f"{change:+.1f}%".replace(".", ",")
            lines.append(f"<i>К такому же интервалу прошлого периода: {change_text}</i>")
        else:
            lines.append("<i>В прошлом периоде расходов не было</i>")
        lines.append(
            f"<i>Сравнение: {stats.start:%d.%m.%Y} — {stats.comparison_end:%d.%m.%Y %H:%M}"
            f" и {stats.previous_start:%d.%m.%Y} — {stats.previous_end:%d.%m.%Y %H:%M}</i>"
        )
        if stats.comparison_end < stats.end:
            lines.append(
                f"<i>Суммы за сравниваемые интервалы: {money(stats.comparison_total)}"
                f" и {money(stats.previous_total)}</i>"
            )
    else:
        lines.append("<i>Нет данных для сравнения с прошлым периодом.</i>")
    if show_categories and stats.categories:
        category_total = sum((value for _, value in stats.categories), Decimal("0"))
        lines.extend(["", "<b>По категориям</b>", "<i>Доли от суммы товарных строк</i>"])
        for name, value in stats.categories:
            share = (
                f"{value / category_total * 100:.1f}%".replace(".", ",") if category_total else "—"
            )
            lines.append(f"• {label(name)} — <b>{money(value)}</b> · {share}")
    if stats.stores:
        lines.extend(["", "<b>По магазинам</b>"])
        lines.extend(f"• {label(name)} — <b>{money(value)}</b>" for name, value in stats.stores)
    if stats.top_by_spend:
        lines.extend(["", ranking("Топ по расходам", stats.top_by_spend)])
    if stats.top_by_quantity:
        lines.extend(["", ranking("Топ по количеству", stats.top_by_quantity, by_quantity=True)])
    return "\n".join(lines)


def receipt_report(receipt: Receipt | None, timezone: str = "Europe/Moscow") -> str:
    lines = ["🧾 <b>Последний чек</b>", ""]
    if receipt is None:
        return "\n".join(lines + ["Разобранных чеков пока нет."])
    lines.extend(
        [
            f"<b>{label(receipt.store or receipt.seller or 'Неизвестный магазин')}</b>",
            f"<i>{receipt_local_time(receipt.purchased_at, timezone):%d.%m.%Y %H:%M}</i>"
            if receipt.purchased_at
            else "<i>Дата неизвестна</i>",
            "",
            f"Итого: <b>{money(receipt.total or Decimal('0'))}</b>",
            "",
            "<b>Покупки</b>",
        ]
    )
    lines.extend(
        f"• {label(item.original_name)} — <b>{money(item.total)}</b>" for item in receipt.items[:30]
    )
    if len(receipt.items) > 30:
        lines.append(f"<i>Показаны 30 из {len(receipt.items)} позиций.</i>")
    return "\n".join(lines)


def prices_report(
    query: str, rows: list[tuple[datetime | None, str, Decimal]], timezone: str = "Europe/Moscow"
) -> str:
    lines = ["🏷 <b>История цены</b>", f"Поиск: {label(query)}", ""]
    if not rows:
        return "\n".join(lines + ["Ничего не найдено."])
    for date_, name, price in rows:
        date_text = (
            receipt_local_time(date_, timezone).strftime("%d.%m.%Y") if date_ else "Дата неизвестна"
        )
        lines.extend([f"<b>{money(price)}</b> · {date_text}", label(name), ""])
    return "\n".join(lines).rstrip()


def top_report(
    spend: list[tuple[str, Decimal]],
    counts: list[tuple[str, Decimal]],
    period_title: str = "За всё время",
) -> str:
    lines = ["🛒 <b>Топ товаров</b>", f"<i>{label(period_title)}</i>", ""]
    if not spend and not counts:
        return "\n".join(lines + ["Данных о покупках пока нет."])
    if spend:
        lines.extend([ranking("По расходам", spend), ""])
    if counts:
        lines.append(ranking("По количеству", counts, by_quantity=True))
    return "\n".join(lines).rstrip()


def stores_report(
    rows: list[tuple[str | None, Decimal, int, Decimal]],
    period_title: str = "За всё время",
) -> str:
    lines = ["🏪 <b>Расходы по магазинам</b>", f"<i>{label(period_title)}</i>", ""]
    if not rows:
        return "\n".join(lines + ["Данных о покупках пока нет."])
    for store, total, count, average in rows:
        lines.extend(
            [
                f"<b>{label(store or 'Неизвестный магазин')}</b>",
                f"Всего: <b>{money(total)}</b>",
                f"Чеков: {count} · Средний чек: {money(average)}",
                "",
            ]
        )
    return "\n".join(lines).rstrip()


def status_report(status: ImportStatus, timezone: str = "Europe/Moscow") -> str:
    def timestamp(value: datetime | None) -> str:
        return (
            receipt_local_time(value, timezone).strftime("%d.%m.%Y %H:%M")
            if value
            else "нет данных"
        )

    lines = [
        "🔎 <b>Состояние импорта</b>",
        "",
        f"Последняя успешная синхронизация: <b>{timestamp(status.last_success)}</b>",
        f"Последний чек по дате покупки: <b>{timestamp(status.last_purchase)}</b>",
        f"Неразобранных чеков с ошибкой: <b>{status.failed_receipts}</b>",
    ]
    run = status.latest_run
    if run is None:
        lines.extend(["", "Синхронизация ещё не запускалась."])
    else:
        state = {
            "running": "нет отметки о завершении",
            "completed": "завершён с ошибками" if run.failed else "успешно завершён",
            "failed": "завершён с ошибкой",
        }.get(run.status, "неизвестен")
        lines.extend(
            [
                "",
                "<b>Последний запуск</b>",
                f"Начало: {timestamp(run.started_at)}",
                f"Завершение: {timestamp(run.finished_at)}",
                f"Статус: {state}",
                f"Разобрано: {run.parsed} · Пропущено: {run.skipped} · Ошибок: {run.failed}",
            ]
        )
    return "\n".join(lines)


def weekly_summary_report(stats: PeriodStats) -> str:
    last_day = stats.end - timedelta(days=1)
    lines = [
        "📊 <b>Итоги недели</b>",
        f"<i>{stats.start:%d.%m.%Y} — {last_day:%d.%m.%Y}</i>",
        "",
        f"Всего потрачено: <b>{money(stats.total)}</b>",
        vat_line(stats),
        f"Чеков: <b>{stats.receipt_count}</b>",
        f"Средний чек: <b>{money(stats.average)}</b>",
    ]
    if not stats.receipt_count:
        lines.append("За эту неделю разобранных чеков нет.")
    if stats.previous_total is None:
        lines.append("<i>Нет данных для сравнения с предыдущей неделей.</i>")
    else:
        difference = stats.total - stats.previous_total
        signed_money = ("+" if difference >= 0 else "−") + money(abs(difference))
        if stats.previous_total:
            percent = f"{difference / stats.previous_total * 100:+.1f}%".replace(".", ",")
            lines.append(f"К предыдущей неделе: <b>{signed_money} · {percent}</b>")
        else:
            lines.append(f"К предыдущей неделе: <b>{signed_money}</b>")
            lines.append("<i>Сумма прошлой недели — 0 ₽; процент не рассчитывается.</i>")
        previous_last_day = stats.previous_end - timedelta(days=1)
        lines.append(
            f"<i>Предыдущая неделя: {stats.previous_start:%d.%m.%Y}"
            f" — {previous_last_day:%d.%m.%Y} · {money(stats.previous_total)}</i>"
        )
    if stats.categories:
        category_total = sum((value for _, value in stats.categories), Decimal("0"))
        lines.extend(["", "<b>Основные категории</b>", "<i>Доли от суммы товарных строк</i>"])
        for name, value in stats.categories[:5]:
            share = (
                f"{value / category_total * 100:.1f}%".replace(".", ",") if category_total else "—"
            )
            lines.append(f"• {label(name)} — <b>{money(value)}</b> · {share}")
        if len(stats.categories) > 5:
            remainder = sum((value for _, value in stats.categories[5:]), Decimal("0"))
            lines.append(f"• Остальные категории — <b>{money(remainder)}</b>")
    lines.extend(["", "<i>По разобранным чекам на момент отправки.</i>"])
    return "\n".join(lines)
