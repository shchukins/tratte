from dataclasses import replace
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.models import (
    AnalyticsItemMapping,
    AnalyticsMappingVersion,
    AnalyticsProduct,
    ProcessingStatus,
    Receipt,
    ReceiptItemDetails,
)
from app.parsers.receipts import ParserRegistry
from app.schemas import EmailMessage
from app.services.analytical_identity import fingerprint
from app.services.importer import ReceiptImporter
from app.services.receipt_enrichment import candidate_report, enrich_history

START = date(2026, 8, 28)
END = date(2026, 8, 31)
EAN = "0123456789012"


def test_first_ofd_bounds_fiscal_metadata_to_line(html):
    raw = (
        html("first_ofd.html")
        .replace(
            "<tr><td>Товар</td></tr><tr><td>Полный расчет</td></tr><tr><td>НДС 22%</td></tr>",
            f"<tr><td>[M+]</td></tr><tr><td>Код товара</td></tr><tr><td>{EAN}</td></tr>"
            "<tr><td>Услуга</td></tr><tr><td>Предоплата 100%</td></tr><tr><td>НДС 22%</td></tr>",
        )
        .replace(
            "<tr><td>НДС 10%</td></tr>",
            "<tr><td>СУММА НДС 10%</td></tr><tr><td>11.77</td></tr>",
        )
    )
    receipt = ParserRegistry().parse(EmailMessage("first", "echeck@1-ofd.ru", "Чек", raw))
    first, second = receipt.items
    assert (first.ean13, first.vat_rate) == (EAN, "НДС 22%")
    assert (first.subject_type, first.settlement_method) == ("услуга", "предоплата 100%")
    assert first.marking_status is None
    assert second.vat_rate is None


def test_magnit_keeps_only_valid_standalone_ean_and_exact_marking_status(html):
    raw = (
        html("magnit_generic.html")
        .replace(
            "</tbody></table></td>",
            f"<tr><td>КОД ТОВАРА</td><td>{EAN}</td></tr>"
            "<tr><td>РЕЗ. ПРОВ. СВЕД. О ТОВАРЕ</td><td>М+</td></tr>"
            "<tr><td>СПОСОБ РАСЧЕТА</td><td>ПОЛНЫЙ РАСЧЕТ</td></tr>"
            "</tbody></table></td>",
        )
        .replace("75.00", "75,00")
    )
    message = EmailMessage("magnit", "info@ofd-magnit.ru", "Чек", raw)
    registry = ParserRegistry()
    item = registry.parse(message).items[0]
    assert (item.ean13, item.marking_status, item.settlement_method) == (
        EAN,
        "М+",
        "полный расчет",
    )
    for invalid in ("0123456789013", EAN + "serial"):
        item = registry.parse(replace(message, html=raw.replace(EAN, invalid))).items[0]
        assert item.ean13 is None


def test_import_report_and_history_keep_original_rows(session, html):
    raw = (
        html("beeline.html")
        .replace("Яблоки сезонные", "[M] Молоко 3,2% 930 мл")
        .replace("149.50 * 0.740 кг = 110.63", "110.63 * 1 шт. = 110.63")
    )
    message = EmailMessage("beeline", "ofdreceipt@beeline.ru", "Чек", raw)
    importer = ReceiptImporter(session)
    assert importer.import_message(message) == ProcessingStatus.PARSED
    assert importer.import_message(message) == ProcessingStatus.SKIPPED
    receipt = session.scalar(select(Receipt))
    before = [(item.id, item.normalized_name, item.total, item.vat_rate) for item in receipt.items]
    assert [item.details.name_marker for item in receipt.items] == ["[М+]", "[M]"]

    report = candidate_report(session, START, END)
    (group,) = report["name_groups"]
    assert group["item_ids"] == [item.id for item in receipt.items]
    assert group["rows"] == 2
    assert group["unconfirmed_amount"] == "290.61"
    assert report["reconciliation"]["sum_differs"] == 0
    assert candidate_report(session, date(2026, 8, 27), START)["name_groups"] == []

    for item in receipt.items:
        item.details = None
    receipt.items[0].vat_rate = None
    before[0] = (*before[0][:-1], None)
    session.commit()
    assert len(candidate_report(session, START, END)["name_groups"]) == 1

    def fetch(message_id):
        assert message_id == message.message_id
        return message

    assert enrich_history(session, fetch, START, END, 5)["would_write_rows"] == 2
    assert list(session.scalars(select(ReceiptItemDetails))) == []
    changed = replace(message, html=raw.replace("110.63 * 1", "110.63 * 2"))
    assert (
        enrich_history(session, lambda _: changed, START, END, 5, apply=True)["line_mismatch"] == 1
    )
    assert list(session.scalars(select(ReceiptItemDetails))) == []
    assert enrich_history(session, fetch, START, END, 5, apply=True)["written_rows"] == 2
    assert enrich_history(session, fetch, START, END, 5, apply=True)["unchanged_rows"] == 2
    assert [
        (item.id, item.normalized_name, item.total, item.vat_rate) for item in receipt.items
    ] == (before)
    assert receipt.items[0].details.vat_rate == "НДС 10%"


def test_report_prices_only_confirmed_current_source_rows(session, html):
    message = EmailMessage("b", "ofdreceipt@beeline.ru", "Чек", html("beeline.html"))
    assert ReceiptImporter(session).import_message(message) == ProcessingStatus.PARSED
    first, second = session.scalar(select(Receipt)).items
    session.add_all(
        [
            AnalyticsMappingVersion(id="review", rules_version="test", manifest="{}"),
            AnalyticsProduct(id="milk", specification="{}", comparison_unit="l"),
        ]
    )
    session.flush()
    for item, source_fingerprint in ((first, fingerprint(first)), (second, "stale")):
        session.add(
            AnalyticsItemMapping(
                mapping_version_id="review",
                item_id=item.id,
                source_item_id=item.id,
                source_fingerprint=source_fingerprint,
                product_id="milk",
                status="confirmed",
                source="test",
                note="",
                quantity_basis="package_count",
                factor=Decimal("0.93"),
            )
        )
    session.commit()
    report = candidate_report(session, START, END, "review")
    assert report["mapping_statuses"] == {"confirmed": 1, "stale": 1}
    (price,) = report["confirmed_prices"]
    assert price["item_id"] == first.id and price["unit"] == "l"
    assert Decimal(price["paid_price"]).quantize(Decimal("0.01")) == Decimal("96.76")
    assert report["price_coverage_rub"]["confirmed_amount"] == "179.98"
