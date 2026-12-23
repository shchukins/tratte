from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Receipt, ReceiptVat
from app.services.receipt_enrichment import _period


def is_purchase_operation(operation: str | None) -> bool:
    return (operation or "").strip().casefold() == "приход"


def vat_summary(session: Session, start: date, end: date) -> dict:
    zone = ZoneInfo(get_settings().default_timezone)
    rows = session.execute(
        select(
            Receipt.purchased_at,
            Receipt.store,
            func.coalesce(ReceiptVat.operation_type, Receipt.operation_type),
            ReceiptVat.amounts,
        )
        .outerjoin(ReceiptVat)
        .where(*_period(session, start, end), Receipt.currency == "RUB")
    )
    rates = defaultdict(Decimal)
    buckets = defaultdict(Decimal)
    purchases = covered = other = 0
    for purchased_at, store, operation, amounts in rows:
        if not is_purchase_operation(operation):
            other += 1
            continue
        purchases += 1
        if not amounts:
            continue
        covered += 1
        local = purchased_at.astimezone(zone) if purchased_at.tzinfo else purchased_at
        for rate, amount in amounts.items():
            value = Decimal(amount)
            rates[rate] += value
            buckets[local.strftime("%Y-%m"), store or "Магазин неизвестен", rate] += value

    return {
        "start": start.isoformat(),
        "end_exclusive": end.isoformat(),
        "purchase_receipts": purchases,
        "covered_receipts": covered,
        "missing_vat_receipts": purchases - covered,
        "other_operation_receipts": other,
        "total_vat_rub": str(sum(rates.values(), Decimal("0.00"))) if covered else None,
        "rates": {rate: str(amount) for rate, amount in sorted(rates.items())},
        "breakdown": [
            {"month": month, "store": store, "rate": rate, "vat_rub": str(amount)}
            for (month, store, rate), amount in sorted(buckets.items())
        ],
    }
