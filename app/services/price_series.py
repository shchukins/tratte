from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.models import StorePriceAlias

MARKING_PREFIX = re.compile(r"^(\[[мm]\+?\])\s*", re.I)
PACKAGE = re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(мл|кг|г|л)(?![а-яa-z])", re.I)


def price_name_key(name: str) -> str:
    return " ".join(MARKING_PREFIX.sub("", name.lstrip(), count=1).casefold().split())


def price_series_name(
    session: Session,
    store: str | None,
    original_name: str,
    unit: str | None,
    ean13: str | None = None,
) -> str | None:
    if not store or (unit or "").casefold().strip() not in {"шт", "шт.", "шт. или ед."}:
        return None
    key = price_name_key(original_name)
    alias = session.get(StorePriceAlias, (store, key))
    if alias is None:
        return None
    if alias.expected_ean13:
        return alias.label if ean13 == alias.expected_ean13 else None
    return alias.label if PACKAGE.search(key) else None
