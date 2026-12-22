from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.config import get_settings
from app.models import (
    AnalyticsItemMapping,
    AnalyticsMappingVersion,
    AnalyticsProduct,
    ProcessingStatus,
    Receipt,
    ReceiptItem,
    ReceiptItemDetails,
    ReceiptVat,
)
from app.parsers.base import ReceiptParseError
from app.parsers.receipts import ParserRegistry
from app.schemas import EmailMessage, ParsedItem
from app.services.analytical_identity import fingerprint
from app.services.gmail import GmailRequestError
from app.services.normalization import ProductNormalizer

PARSER_VERSION = 1
_MARKER = re.compile(r"^(\[[мm]\+?\])\s*", re.I)
_PACKAGE = re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(мл|кг|г|л)(?![а-яa-z])", re.I)
_DETAIL_FIELDS = ("vat_rate", "subject_type", "settlement_method", "marking_status", "ean13")


def detail_values(item: ParsedItem) -> dict:
    marker = _MARKER.match(item.original_name.lstrip())
    return {
        **{field: getattr(item, field) for field in _DETAIL_FIELDS},
        "name_marker": marker.group(1).upper() if marker else None,
        "parser_version": PARSER_VERSION,
    }


def _period(session: Session, start: date, end: date):
    if start >= end:
        raise ValueError("Начало периода должно предшествовать концу")
    zone = ZoneInfo(get_settings().default_timezone)
    begin, stop = (datetime.combine(day, time.min, zone) for day in (start, end))
    # SQLite stores the local wall clock from the receipt parser without an offset.
    if session.get_bind().dialect.name == "sqlite":
        begin, stop = begin.replace(tzinfo=None), stop.replace(tzinfo=None)
    else:
        begin, stop = begin.astimezone(UTC), stop.astimezone(UTC)
    return (
        Receipt.status == ProcessingStatus.PARSED,
        Receipt.purchased_at >= begin,
        Receipt.purchased_at < stop,
    )


def _candidate_name(name: str) -> str:
    return " ".join(_MARKER.sub("", name.lstrip(), count=1).casefold().split())


def _mapping_status(item: ReceiptItem, mapping: AnalyticsItemMapping | None) -> str:
    if mapping is None:
        return "unmatched"
    if mapping.source_item_id != item.id or mapping.source_fingerprint != fingerprint(item):
        return "stale"
    return mapping.status


def _evidence_group(key, rows):
    items = [item for item, _ in rows]
    codes = sorted({item.details.ean13 for item in items if item.details and item.details.ean13})
    names = sorted({item.original_name for item in items})
    packages = sorted(
        {f"{n} {unit}" for name in names for n, unit in _PACKAGE.findall(name.lower())}
    )
    return {
        "key": key,
        "item_ids": [item.id for item in items],
        "rows": len(items),
        "original_names": names,
        "units": sorted({item.unit for item in items if item.unit}),
        "ean13": codes,
        "package_hints": packages,
        "different_codes": len(codes) > 1,
        "different_package_hints": len(packages) > 1,
        "mapping_statuses": dict(Counter(status for _, status in rows)),
        "amount": str(sum(item.total for item in items)),
        "unconfirmed_amount": str(
            sum((item.total for item, status in rows if status != "confirmed"), Decimal("0.00"))
        ),
    }


def _rank(groups):
    return sorted(groups, key=lambda group: (-Decimal(group["unconfirmed_amount"]), group["key"]))


def candidate_report(
    session: Session, start: date, end: date, mapping_version: str | None = None
) -> dict:
    if (
        mapping_version is not None
        and session.get(AnalyticsMappingVersion, mapping_version) is None
    ):
        raise ValueError("Версия каталога не найдена")
    statement = (
        select(Receipt, ReceiptItem, AnalyticsItemMapping, AnalyticsProduct.comparison_unit)
        .outerjoin(ReceiptItem, ReceiptItem.receipt_id == Receipt.id)
        .outerjoin(
            AnalyticsItemMapping,
            and_(
                AnalyticsItemMapping.mapping_version_id == mapping_version,
                AnalyticsItemMapping.source_item_id == ReceiptItem.id,
            ),
        )
        .outerjoin(AnalyticsProduct, AnalyticsProduct.id == AnalyticsItemMapping.product_id)
        .options(joinedload(ReceiptItem.details), joinedload(ReceiptItem.receipt))
        .where(*_period(session, start, end))
        .order_by(Receipt.id, ReceiptItem.id)
    )
    coverage = defaultdict(Counter)
    names = defaultdict(list)
    codes = defaultdict(list)
    receipt_sums = defaultdict(Decimal)
    receipt_totals = {}
    stages = Counter()
    statuses = Counter()
    amounts = defaultdict(Decimal)
    confirmed_prices = []
    comparable_amount = Decimal(0)
    purchase_amount = Decimal(0)
    for receipt, item, mapping, comparison_unit in session.execute(statement):
        receipt_totals[receipt.id] = receipt.total
        if item is None:
            continue
        status = _mapping_status(item, mapping)
        statuses[status] += 1
        amounts[status] += item.total
        receipt_sums[receipt.id] += item.total
        if (
            receipt.currency == "RUB"
            and (receipt.operation_type or "").casefold().strip() == "приход"
            and receipt.total is not None
            and receipt.total > 0
            and min(item.total, item.unit_price, item.quantity) > 0
        ):
            purchase_amount += item.total
            if status == "confirmed" and mapping.factor and comparison_unit:
                comparable_amount += item.total
                confirmed_prices.append(
                    {
                        "item_id": item.id,
                        "product_id": mapping.product_id,
                        "unit": comparison_unit,
                        "paid_price": str(item.total / (item.quantity * mapping.factor)),
                    }
                )
        provider = coverage[receipt.ofd_provider or "unknown"]
        provider["rows"] += 1
        details = item.details
        name = _candidate_name(item.original_name)
        if name:
            names[name].append((item, status))
        provider["name_marker"] += bool(_MARKER.match(item.original_name.lstrip()))
        provider["vat_rate"] += bool((details and details.vat_rate) or item.vat_rate)
        provider["details"] += details is not None
        for field in ("ean13", "subject_type", "settlement_method", "marking_status"):
            provider[field] += bool(details and getattr(details, field))
        if details and details.ean13 and name:
            codes[details.ean13].append((item, status))
        if details and details.subject_type == "услуга":
            stages["service_rows"] += 1
        if details and details.settlement_method in {"предоплата 100%", "предоплата", "аванс"}:
            stages["prepayment_rows"] += 1
    name_groups = _rank(
        _evidence_group(key, rows)
        for key, rows in names.items()
        if len({ProductNormalizer.clean(item.original_name) for item, _ in rows}) > 1
    )
    code_conflicts = _rank(
        group
        for key, rows in names.items()
        if (group := _evidence_group(key, rows))["different_codes"]
    )
    code_groups = _rank(
        _evidence_group(key, rows)
        for key, rows in codes.items()
        if len({_candidate_name(item.original_name) for item, _ in rows}) > 1
    )
    return {
        "rules_version": 1,
        "start": start.isoformat(),
        "end_exclusive": end.isoformat(),
        "mapping_version": mapping_version,
        "price_coverage_rub": {
            "eligible_amount": str(purchase_amount),
            "confirmed_amount": str(comparable_amount),
            "confirmed_share": str(comparable_amount / purchase_amount)
            if purchase_amount
            else None,
        },
        "confirmed_prices": confirmed_prices,
        "coverage_by_provider": {name: dict(counts) for name, counts in sorted(coverage.items())},
        "mapping_statuses": dict(statuses),
        "amount_by_mapping_status": {status: str(amount) for status, amount in amounts.items()},
        "reconciliation": {
            "receipts": len(receipt_totals),
            "missing_total": sum(total is None for total in receipt_totals.values()),
            "no_rows": len(receipt_totals.keys() - receipt_sums.keys()),
            "sum_differs": sum(
                total is not None and receipt_sums.get(receipt_id, Decimal(0)) != total
                for receipt_id, total in receipt_totals.items()
            ),
        },
        "service_and_prepayment": {
            field: stages[field] for field in ("service_rows", "prepayment_rows")
        },
        "name_groups": name_groups,
        "ean_groups": code_groups,
        "ean_conflicts_by_name": code_conflicts,
    }


def _line_values(item):
    return item.original_name, item.unit_price, item.quantity, item.unit, item.total


def enrich_history(
    session: Session,
    fetch: Callable[[str], EmailMessage | None],
    start: date,
    end: date,
    limit: int,
    *,
    apply: bool = False,
    pending_vat_only: bool = False,
) -> dict[str, int]:
    if not 1 <= limit <= 500:
        raise ValueError("Выберите от 1 до 500 чеков")
    statement = select(Receipt.id, Receipt.gmail_message_id).where(*_period(session, start, end))
    if pending_vat_only:
        statement = statement.outerjoin(ReceiptVat).where(or_(
            ReceiptVat.receipt_id.is_(None),
            and_(Receipt.operation_type.is_(None), ReceiptVat.operation_type.is_(None)),
        ))
    targets = session.execute(
        statement.order_by(Receipt.purchased_at, Receipt.id).limit(limit + 1)
    ).all()
    session.rollback()
    counts = Counter(selected=min(limit, len(targets)), more_available=int(len(targets) > limit))
    registry = ParserRegistry()
    for receipt_id, message_id in targets[:limit]:
        try:
            message = fetch(message_id)
        except GmailRequestError:
            counts["gmail_error"] += 1
            continue
        if message is None or message.message_id != message_id:
            counts["missing_message"] += 1
            continue
        try:
            parsed = registry.parse(message)
        except (ReceiptParseError, ValueError):
            counts["parse_error"] += 1
            continue
        statement = (
            select(Receipt)
            .where(
                Receipt.id == receipt_id,
                Receipt.gmail_message_id == message_id,
                *_period(session, start, end),
            )
            .options(selectinload(Receipt.items).selectinload(ReceiptItem.details))
        )
        if apply:
            if session.get_bind().dialect.name == "sqlite":
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            else:
                statement = statement.with_for_update()
        receipt = session.scalar(statement)
        if not receipt or not receipt.fiscal_fingerprint:
            counts["missing_fiscal_key"] += 1
        elif (
            receipt.fiscal_fingerprint != parsed.fiscal_fingerprint
            or receipt.total != parsed.total
            or receipt.ofd_provider != parsed.ofd_provider
        ):
            counts["receipt_mismatch"] += 1
        elif [_line_values(item) for item in receipt.items] != [
            _line_values(item) for item in parsed.items
        ]:
            counts["line_mismatch"] += 1
        else:
            counts["matched"] += 1
            amounts = {key: str(value) for key, value in parsed.vat_amounts.items()}
            if not amounts:
                counts["vat_unavailable"] += 1
            elif receipt.vat:
                if receipt.vat.amounts != amounts:
                    counts["vat_conflict"] += 1
                elif parsed.operation_type and not receipt.vat.operation_type:
                    counts["vat_operation_written" if apply else "vat_operation_would_write"] += 1
                    if apply:
                        receipt.vat.operation_type = parsed.operation_type
                else:
                    counts["vat_unchanged"] += 1
            else:
                counts["vat_written" if apply else "vat_would_write"] += 1
                if apply:
                    receipt.vat = ReceiptVat(amounts=amounts, operation_type=parsed.operation_type)
            for old, new in zip(receipt.items, parsed.items, strict=True):
                values = detail_values(new)
                details = old.details
                if details and details.parser_version > PARSER_VERSION:
                    counts["newer_details"] += 1
                elif details and all(
                    getattr(details, key) == value for key, value in values.items()
                ):
                    counts["unchanged_rows"] += 1
                else:
                    counts["written_rows" if apply else "would_write_rows"] += 1
                    if apply and details:
                        for key, value in values.items():
                            setattr(details, key, value)
                    elif apply:
                        old.details = ReceiptItemDetails(**values)
        if apply:
            session.commit()
        else:
            session.rollback()
    return dict(counts)
