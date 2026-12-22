from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utc_now() -> datetime:
    return datetime.now(UTC)


class ProcessingStatus(StrEnum):
    IMPORTED = "imported"
    PARSED = "parsed"
    SKIPPED = "skipped"
    FAILED = "failed"


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Moscow")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class GmailIntegration(Base):
    __tablename__ = "gmail_integrations"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    encrypted_token: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Receipt(Base):
    __tablename__ = "receipts"
    __table_args__ = (UniqueConstraint("fiscal_fingerprint", name="uq_receipt_fiscal"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    gmail_message_id: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    ofd_provider: Mapped[str | None] = mapped_column(String(100))
    seller: Mapped[str | None] = mapped_column(String(255))
    store: Mapped[str | None] = mapped_column(String(100), index=True)
    inn: Mapped[str | None] = mapped_column(String(20))
    location: Mapped[str | None] = mapped_column(Text)
    purchased_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    operation_type: Mapped[str | None] = mapped_column(String(40))
    currency: Mapped[str] = mapped_column(String(3), default="RUB")
    total: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    payment_method: Mapped[str | None] = mapped_column(String(100))
    fiscal_drive_number: Mapped[str | None] = mapped_column(String(64))
    fiscal_document_number: Mapped[str | None] = mapped_column(String(64))
    fiscal_sign: Mapped[str | None] = mapped_column(String(64))
    fiscal_fingerprint: Mapped[str | None] = mapped_column(String(220))
    status: Mapped[str] = mapped_column(String(20), default=ProcessingStatus.IMPORTED)
    parse_error: Mapped[str | None] = mapped_column(Text)
    source_sender: Mapped[str | None] = mapped_column(String(320))
    source_subject: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    vat: Mapped[ReceiptVat | None] = relationship(
        cascade="all, delete-orphan", passive_deletes=True
    )
    items: Mapped[list[ReceiptItem]] = relationship(
        back_populates="receipt", cascade="all, delete-orphan", order_by="ReceiptItem.id"
    )


class ReceiptItem(Base):
    __tablename__ = "receipt_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[int] = mapped_column(
        ForeignKey("receipts.id", ondelete="CASCADE"), index=True
    )
    original_name: Mapped[str] = mapped_column(Text)
    normalized_name: Mapped[str] = mapped_column(Text, index=True)
    price_history_name: Mapped[str | None] = mapped_column(Text)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    unit: Mapped[str | None] = mapped_column(String(20))
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    category: Mapped[str] = mapped_column(String(80), default="другое")
    vat_rate: Mapped[str | None] = mapped_column(String(30))
    receipt: Mapped[Receipt] = relationship(back_populates="items")
    details: Mapped[ReceiptItemDetails | None] = relationship(
        cascade="all, delete-orphan", passive_deletes=True
    )


class ReceiptItemDetails(Base):
    __tablename__ = "receipt_item_details"

    item_id: Mapped[int] = mapped_column(
        ForeignKey("receipt_items.id", ondelete="CASCADE"), primary_key=True
    )
    parser_version: Mapped[int]
    vat_rate: Mapped[str | None] = mapped_column(String(30))
    subject_type: Mapped[str | None] = mapped_column(String(30))
    settlement_method: Mapped[str | None] = mapped_column(String(30))
    name_marker: Mapped[str | None] = mapped_column(String(4))
    marking_status: Mapped[str | None] = mapped_column(String(4))
    ean13: Mapped[str | None] = mapped_column(String(13))


class ReceiptVat(Base):
    __tablename__ = "receipt_vat"

    receipt_id: Mapped[int] = mapped_column(
        ForeignKey("receipts.id", ondelete="CASCADE"), primary_key=True
    )
    amounts: Mapped[dict[str, str]] = mapped_column(JSON)
    operation_type: Mapped[str | None] = mapped_column(String(40))


class StorePriceAlias(Base):
    __tablename__ = "store_price_aliases"

    store: Mapped[str] = mapped_column(String(100), primary_key=True)
    source_name: Mapped[str] = mapped_column(Text, primary_key=True)
    label: Mapped[str] = mapped_column(Text)
    expected_ean13: Mapped[str | None] = mapped_column(String(13))


class ProductAlias(Base):
    __tablename__ = "product_aliases"
    id: Mapped[int] = mapped_column(primary_key=True)
    alias: Mapped[str] = mapped_column(Text, unique=True)
    normalized_name: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(80), default="другое")


class SyncRun(Base):
    __tablename__ = "sync_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="running")
    messages_seen: Mapped[int] = mapped_column(default=0)
    parsed: Mapped[int] = mapped_column(default=0)
    skipped: Mapped[int] = mapped_column(default=0)
    failed: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)


class WeeklySummaryDelivery(Base):
    __tablename__ = "weekly_summary_deliveries"
    __table_args__ = (
        UniqueConstraint("telegram_user_id", "week_start", name="uq_weekly_summary_user_week"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger)
    week_start: Mapped[date] = mapped_column(Date)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AnalyticsProduct(Base):
    """One physical variant; IDs and specifications are never reassigned."""

    __tablename__ = "analytics_products"
    __table_args__ = (
        CheckConstraint("comparison_unit IN ('kg', 'l', 'piece')", name="ck_product_unit"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    specification: Mapped[str] = mapped_column(Text)
    comparison_unit: Mapped[str] = mapped_column(String(10))


class AnalyticsMappingVersion(Base):
    __tablename__ = "analytics_mapping_versions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    rules_version: Mapped[str] = mapped_column(String(64))
    manifest: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AnalyticsItemMapping(Base):
    __tablename__ = "analytics_item_mappings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('confirmed', 'rejected', 'unresolved')", name="ck_mapping_status"
        ),
        CheckConstraint(
            "(status = 'confirmed' AND product_id IS NOT NULL "
            "AND factor IS NOT NULL AND factor > 0 "
            "AND quantity_basis IS NOT NULL AND quantity_basis IN "
            "('source_weight', 'source_volume', 'package_count', 'piece_count')) "
            "OR (status != 'confirmed' AND product_id IS NULL AND factor IS NULL "
            "AND quantity_basis IS NULL)",
            name="ck_mapping_decision",
        ),
        CheckConstraint(
            "source_item_id IS NULL OR source_item_id = item_id", name="ck_mapping_item"
        ),
    )
    mapping_version_id: Mapped[str] = mapped_column(
        ForeignKey("analytics_mapping_versions.id"), primary_key=True
    )
    # Historical ID survives reprocess; the live FK becomes NULL on source deletion.
    item_id: Mapped[int] = mapped_column(primary_key=True)
    source_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("receipt_items.id", ondelete="SET NULL"), index=True
    )
    source_fingerprint: Mapped[str] = mapped_column(String(64))
    product_id: Mapped[str | None] = mapped_column(ForeignKey("analytics_products.id"))
    status: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(Text)
    note: Mapped[str] = mapped_column(Text)
    quantity_basis: Mapped[str | None] = mapped_column(String(20))
    factor: Mapped[Decimal | None] = mapped_column(Numeric(18, 9))
