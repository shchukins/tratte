from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select

from app.models import Receipt, StorePriceAlias
from app.parsers.receipts import ParserRegistry
from app.schemas import EmailMessage
from app.services.importer import ReceiptImporter
from app.services.price_series import price_series_name
from app.services.reports import period_report
from app.services.stats import StatsService
from app.services.vat import vat_summary


def test_new_receipt_joins_price_series_only_for_exact_store_and_package(session, html):
    name = "молоко 3,2% 930 мл"
    label = name + " · пятёрочка"
    session.add(StorePriceAlias(store="Пятёрочка", source_name=name, label=label))
    session.commit()
    assert price_series_name(session, "Пятёрочка", "[M] " + name, "шт.") == label
    assert price_series_name(session, "Пятёрочка", "[М+] " + name, "шт") == label
    assert price_series_name(session, "ВкусВилл", name, "шт") is None
    assert price_series_name(session, None, name, "шт") is None
    assert price_series_name(session, "Пятёрочка", name.replace("930", "950"), "шт") is None
    assert price_series_name(session, "Пятёрочка", name, "кг") is None
    session.add(StorePriceAlias(store="Пятёрочка", source_name="скир", label="скир"))
    session.commit()
    assert price_series_name(session, "Пятёрочка", "[М] скир", "шт") is None
    session.add(
        StorePriceAlias(
            store="ВкусВилл",
            source_name="скир",
            label="скир · вкусвилл",
            expected_ean13="0123456789012",
        )
    )
    session.commit()
    assert price_series_name(session, "ВкусВилл", "[М] скир", "шт") is None
    assert price_series_name(session, "ВкусВилл", "[М] скир", "шт", "0123456789013") is None
    assert (
        price_series_name(session, "ВкусВилл", "[М] скир", "шт", "0123456789012")
        == "скир · вкусвилл"
    )

    raw = html("beeline.html").replace("[М+] Молоко", "[M] Молоко")
    msg = EmailMessage("price-positive", "ofdreceipt@beeline.ru", "Чек ООО АГРОТОРГ", raw)
    ReceiptImporter(session).import_message(msg)
    receipt = session.scalar(select(Receipt))
    assert receipt.items[0].price_history_name == label
    (result,) = StatsService(session).price_history("3,2% 930")
    assert result[1:] == (label, Decimal("89.99"))


def test_vat_uses_only_receipt_totals_and_reports_coverage(session, html):
    first = html("first_ofd.html").replace(
        "<tr><td>ИТОГО:</td>",
        "<tr><td>СУММА НДС 22%</td><td>35.89</td></tr>"
        "<tr><td>СУММА НДС 10%</td><td>11.77</td></tr>"
        "<tr><td>ИТОГО:</td>",
    )
    first = first.replace("Кассовый чек.</td></tr><tr><td>Приход", "Кассовый чек. Приход")
    magnit = html("magnit_generic.html").replace("<p>N ФД:", "<p>НДС 10%: 6,82</p><p>N ФД:")
    beeline = html("beeline.html")
    messages = [
        EmailMessage("vat-first", "echeck@1-ofd.ru", "Чек", first),
        EmailMessage("vat-magnit", "info@ofd-magnit.ru", "Чек", magnit),
        EmailMessage("vat-missing", "ofdreceipt@beeline.ru", "Чек", beeline),
    ]
    registry = ParserRegistry()
    marked = first.replace(
        "<tr><td>Товар</td></tr>",
        "<tr><td>Код товара</td><td>010012345678901221testSerial</td></tr><tr><td>Товар</td></tr>",
        1,
    )
    parsed = registry.parse(EmailMessage("marked", "echeck@1-ofd.ru", "Чек", marked))
    assert parsed.items[0].marked_ean13 == "0123456789012"
    assert parsed.items[0].ean13 is None
    assert registry.parse(messages[0]).vat_amounts == {
        "22%": Decimal("35.89"),
        "10%": Decimal("11.77"),
    }
    assert registry.parse(messages[1]).vat_amounts == {"10%": Decimal("6.82")}
    assert registry.parse(messages[2]).vat_amounts == {}
    exempt = beeline.replace(
        "<tr><td>ФД</td>", "<tr><td>СУММА БЕЗ НДС</td><td>290.61</td></tr><tr><td>ФД</td>"
    )
    assert registry.parse(
        EmailMessage("exempt", "ofdreceipt@beeline.ru", "Чек", exempt)
    ).vat_amounts == {"без НДС": Decimal("0.00")}
    importer = ReceiptImporter(session)
    for message in messages:
        importer.import_message(message)
    summary = vat_summary(session, date(2026, 8, 1), date(2026, 9, 1))
    assert summary["total_vat_rub"] == "54.48"
    assert summary["rates"] == {"10%": "18.59", "22%": "35.89"}
    assert summary["covered_receipts"] == 2
    assert summary["missing_vat_receipts"] == 1
    stats = StatsService(session).period("month", datetime(2026, 8, 31, 23, 59))
    report = period_report(stats, "Текущий месяц")
    assert "НДС по чекам: <b>54,48 ₽</b> · указано в 2 из 3 чеков" in report
