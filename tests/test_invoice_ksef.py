import os
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pypdf import PdfReader

from ksef_client import resolve_ksef_token
from invoice_pdf import generate_correction_pdf_from_xml, generate_invoice_pdf
from ksef_invoice import (
    create_invoice_from_monthly_report,
    create_payment_method_correction_xml,
    generate_fa3_xml,
)


def test_create_invoice_matches_vest_media_numbering_and_dates(monkeypatch):
    env = {
        "INVOICE_ISSUER_NAME": "Jan Kowalski",
        "INVOICE_ISSUER_NIP": "1234567890",
        "INVOICE_ISSUER_ADDRESS": "ul. Testowa 1",
        "INVOICE_ISSUER_POSTAL": "00-001",
        "INVOICE_ISSUER_CITY": "Warszawa",
        "INVOICE_RECIPIENT_NAME": "Vest Media",
        "INVOICE_RECIPIENT_NIP": "0987654321",
        "INVOICE_RECIPIENT_ADDRESS": "ul. Klienta 2",
        "INVOICE_RECIPIENT_POSTAL": "00-002",
        "INVOICE_RECIPIENT_CITY": "Krakow",
        "INVOICE_SERVICE_NAME": "Prowadzenie zajec podcastowych",
        "INVOICE_HOURLY_RATE": "150.00",
        "INVOICE_VAT_RATE": "zw",
        "INVOICE_PAYMENT_DEADLINE_DAYS": "14",
        "INVOICE_NUMBER_PREFIX": "A",
        "INVOICE_NUMBER_COUNTER": "1",
        "INVOICE_NUMBER_TEMPLATE": "{prefix}{counter}/{month}/{year}",
        "INVOICE_ISSUE_DATE_MODE": "report_month_day",
        "INVOICE_ISSUE_DAY_OF_MONTH": "26",
        "INVOICE_SALE_DATE_MODE": "month_end",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    frozen = datetime(2026, 1, 20, 15, 30, tzinfo=ZoneInfo("Europe/Warsaw"))
    monkeypatch.setattr("ksef_invoice.warsaw_now", lambda: frozen)

    invoice = create_invoice_from_monthly_report(hours=6.5, month=1, year=2026)

    assert invoice.invoice_number == "A1/1/2026"
    assert invoice.issue_date.strftime("%Y-%m-%d") == "2026-01-20"
    assert invoice.sale_date.strftime("%Y-%m-%d") == "2026-01-20"
    assert invoice.payment_deadline.strftime("%Y-%m-%d") == "2026-02-03"


def test_create_invoice_falls_back_when_number_template_is_blank(monkeypatch):
    env = {
        "INVOICE_ISSUER_NAME": "Jan Kowalski",
        "INVOICE_ISSUER_NIP": "1234567890",
        "INVOICE_ISSUER_ADDRESS": "ul. Testowa 1",
        "INVOICE_ISSUER_POSTAL": "00-001",
        "INVOICE_ISSUER_CITY": "Warszawa",
        "INVOICE_RECIPIENT_NAME": "Vest Media",
        "INVOICE_RECIPIENT_NIP": "0987654321",
        "INVOICE_RECIPIENT_ADDRESS": "ul. Klienta 2",
        "INVOICE_RECIPIENT_POSTAL": "00-002",
        "INVOICE_RECIPIENT_CITY": "Krakow",
        "INVOICE_SERVICE_NAME": "Prowadzenie zajec podcastowych",
        "INVOICE_HOURLY_RATE": "150.00",
        "INVOICE_VAT_RATE": "zw",
        "INVOICE_PAYMENT_DEADLINE_DAYS": "14",
        "INVOICE_NUMBER_PREFIX": "A",
        "INVOICE_NUMBER_COUNTER": "4",
        "INVOICE_NUMBER_COUNTER_PERIOD": "2026-05",
        "INVOICE_NUMBER_TEMPLATE": "   ",
        "INVOICE_ISSUE_DATE_MODE": "report_month_day",
        "INVOICE_ISSUE_DAY_OF_MONTH": "26",
        "INVOICE_SALE_DATE_MODE": "issue_date",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    invoice = create_invoice_from_monthly_report(hours=8, month=5, year=2026)

    assert invoice.invoice_number == "A4/5/2026"


def test_create_invoice_resets_counter_for_new_report_month(monkeypatch):
    env = {
        "INVOICE_ISSUER_NAME": "Jan Kowalski",
        "INVOICE_ISSUER_NIP": "1234567890",
        "INVOICE_ISSUER_ADDRESS": "ul. Testowa 1",
        "INVOICE_ISSUER_POSTAL": "00-001",
        "INVOICE_ISSUER_CITY": "Warszawa",
        "INVOICE_RECIPIENT_NAME": "Vest Media",
        "INVOICE_RECIPIENT_NIP": "0987654321",
        "INVOICE_RECIPIENT_ADDRESS": "ul. Klienta 2",
        "INVOICE_RECIPIENT_POSTAL": "00-002",
        "INVOICE_RECIPIENT_CITY": "Krakow",
        "INVOICE_SERVICE_NAME": "Prowadzenie zajec podcastowych",
        "INVOICE_HOURLY_RATE": "150.00",
        "INVOICE_VAT_RATE": "zw",
        "INVOICE_PAYMENT_DEADLINE_DAYS": "14",
        "INVOICE_NUMBER_PREFIX": "A",
        "INVOICE_NUMBER_COUNTER": "7",
        "INVOICE_NUMBER_COUNTER_PERIOD": "2026-05",
        "INVOICE_NUMBER_TEMPLATE": "   ",
        "INVOICE_ISSUE_DATE_MODE": "report_month_day",
        "INVOICE_ISSUE_DAY_OF_MONTH": "26",
        "INVOICE_SALE_DATE_MODE": "issue_date",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    invoice = create_invoice_from_monthly_report(hours=8, month=6, year=2026)

    assert invoice.invoice_number == "A1/6/2026"


def test_create_invoice_uses_existing_local_numbers(monkeypatch, tmp_path):
    env = {
        "INVOICE_ISSUER_NAME": "Jan Kowalski",
        "INVOICE_ISSUER_NIP": "1234567890",
        "INVOICE_ISSUER_ADDRESS": "ul. Testowa 1",
        "INVOICE_ISSUER_POSTAL": "00-001",
        "INVOICE_ISSUER_CITY": "Warszawa",
        "INVOICE_RECIPIENT_NAME": "Vest Media",
        "INVOICE_RECIPIENT_NIP": "0987654321",
        "INVOICE_RECIPIENT_ADDRESS": "ul. Klienta 2",
        "INVOICE_RECIPIENT_POSTAL": "00-002",
        "INVOICE_RECIPIENT_CITY": "Krakow",
        "INVOICE_SERVICE_NAME": "Prowadzenie zajec podcastowych",
        "INVOICE_HOURLY_RATE": "150.00",
        "INVOICE_VAT_RATE": "zw",
        "INVOICE_PAYMENT_DEADLINE_DAYS": "14",
        "INVOICE_NUMBER_PREFIX": "A",
        "INVOICE_NUMBER_COUNTER": "1",
        "INVOICE_NUMBER_TEMPLATE": "   ",
        "INVOICE_ISSUE_DATE_MODE": "report_month_day",
        "INVOICE_ISSUE_DAY_OF_MONTH": "26",
        "INVOICE_SALE_DATE_MODE": "issue_date",
        "KSEF_ENABLED": "0",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    monkeypatch.chdir(tmp_path)
    invoice_dir = Path("invoices") / "2026" / "05"
    invoice_dir.mkdir(parents=True)
    (invoice_dir / "faktura_A2_5_2026.xml").write_text("test", encoding="utf-8")

    invoice = create_invoice_from_monthly_report(hours=8, month=5, year=2026)

    assert invoice.invoice_number == "A3/5/2026"


def test_fixed_day_setting_cannot_produce_a_future_issue_date(monkeypatch):
    env = {
        "INVOICE_ISSUER_NAME": "Jan Kowalski",
        "INVOICE_ISSUER_NIP": "1234567890",
        "INVOICE_PAYMENT_DEADLINE_DAYS": "14",
        "INVOICE_NUMBER_PREFIX": "A",
        "INVOICE_NUMBER_COUNTER": "1",
        "INVOICE_NUMBER_TEMPLATE": "{prefix}{counter}/{month}/{year}",
        "INVOICE_ISSUE_DATE_MODE": "report_month_day",
        "INVOICE_ISSUE_DAY_OF_MONTH": "26",
        "INVOICE_SALE_DATE_MODE": "month_end",
        "KSEF_ENABLED": "0",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    frozen = datetime(2026, 12, 14, 15, 30, tzinfo=ZoneInfo("Europe/Warsaw"))
    monkeypatch.setattr("ksef_invoice.warsaw_now", lambda: frozen)

    invoice = create_invoice_from_monthly_report(hours=6.5, month=12, year=2026)
    xml = generate_fa3_xml(invoice)

    assert invoice.issue_date.strftime("%Y-%m-%d") == "2026-12-14"
    assert invoice.sale_date.strftime("%Y-%m-%d") == "2026-12-14"
    assert invoice.payment_deadline.strftime("%Y-%m-%d") == "2026-12-28"
    assert "<P_1>2026-12-14</P_1>" in xml
    assert "<P_6>2026-12-14</P_6>" in xml
    assert "<DataWytworzeniaFa>2026-12-14T14:30:00Z</DataWytworzeniaFa>" in xml


def test_early_morning_warsaw_date_is_not_a_future_utc_timestamp(monkeypatch):
    monkeypatch.setenv("KSEF_ENABLED", "0")
    monkeypatch.setenv("INVOICE_ISSUE_DAY_OF_MONTH", "26")
    frozen = datetime(2026, 12, 15, 0, 30, tzinfo=ZoneInfo("Europe/Warsaw"))
    monkeypatch.setattr("ksef_invoice.warsaw_now", lambda: frozen)

    invoice = create_invoice_from_monthly_report(hours=1, month=12, year=2026)
    xml = generate_fa3_xml(invoice)

    assert "<P_1>2026-12-15</P_1>" in xml
    assert "<P_6>2026-12-15</P_6>" in xml
    assert "<DataWytworzeniaFa>2026-12-14T23:30:00Z</DataWytworzeniaFa>" in xml


def test_explicit_issue_date_backdates_sale_and_payment_deadline(monkeypatch):
    monkeypatch.setenv("INVOICE_PAYMENT_DEADLINE_DAYS", "14")
    monkeypatch.setenv("INVOICE_ISSUE_DATE_MODE", "report_month_day")
    monkeypatch.setenv("INVOICE_ISSUE_DAY_OF_MONTH", "26")
    monkeypatch.setenv("KSEF_ENABLED", "0")
    frozen = datetime(2026, 12, 15, 11, 0, tzinfo=ZoneInfo("Europe/Warsaw"))
    monkeypatch.setattr("ksef_invoice.warsaw_now", lambda: frozen)

    invoice = create_invoice_from_monthly_report(
        hours=4,
        month=12,
        year=2026,
        issue_date=date(2026, 12, 14),
    )
    xml = generate_fa3_xml(invoice)

    assert invoice.issue_date.strftime("%Y-%m-%d") == "2026-12-14"
    assert invoice.sale_date.strftime("%Y-%m-%d") == "2026-12-14"
    assert invoice.payment_deadline.strftime("%Y-%m-%d") == "2026-12-28"
    assert "<P_1>2026-12-14</P_1>" in xml
    assert "<P_6>2026-12-14</P_6>" in xml
    assert "<DataWytworzeniaFa>2026-12-15T10:00:00Z</DataWytworzeniaFa>" in xml


def test_future_issue_date_is_rejected(monkeypatch):
    frozen = datetime(2026, 12, 14, 15, 30, tzinfo=ZoneInfo("Europe/Warsaw"))
    monkeypatch.setattr("ksef_invoice.warsaw_now", lambda: frozen)

    with pytest.raises(ValueError, match="przyszłości"):
        create_invoice_from_monthly_report(
            hours=1,
            month=12,
            year=2026,
            issue_date=date(2026, 12, 26),
        )


def test_generate_fa3_xml_for_vat_exempt_invoice(monkeypatch):
    env = {
        "INVOICE_ISSUER_NAME": "Jan Kowalski",
        "INVOICE_ISSUER_NIP": "1234567890",
        "INVOICE_ISSUER_ADDRESS": "ul. Testowa 1",
        "INVOICE_ISSUER_POSTAL": "00-001",
        "INVOICE_ISSUER_CITY": "Warszawa",
        "INVOICE_RECIPIENT_NAME": "Vest Media",
        "INVOICE_RECIPIENT_NIP": "0987654321",
        "INVOICE_RECIPIENT_ADDRESS": "ul. Klienta 2",
        "INVOICE_RECIPIENT_POSTAL": "00-002",
        "INVOICE_RECIPIENT_CITY": "Krakow",
        "INVOICE_SERVICE_NAME": "Prowadzenie zajec podcastowych",
        "INVOICE_HOURLY_RATE": "150.00",
        "INVOICE_VAT_RATE": "zw",
        "INVOICE_VAT_EXEMPTION_REASON": "Zwolnienie na podstawie art. 113 ust. 1 lub 9 Ustawy o VAT",
        "INVOICE_PKWIU": "85.59.19.0",
        "INVOICE_PAYMENT_METHOD": "6",
        "INVOICE_NUMBER_PREFIX": "FV",
        "INVOICE_NUMBER_COUNTER": "1",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    invoice = create_invoice_from_monthly_report(hours=10, month=1, year=2026, trainer_name="Jan Test")
    xml = generate_fa3_xml(invoice)

    assert 'kodSystemowy="FA (3)"' in xml
    assert 'wersjaSchemy="1-0E"' in xml
    assert "<P_12>zw</P_12>" in xml
    assert "<P_19>1</P_19>" in xml
    assert "<P_19A>Zwolnienie na podstawie art. 113 ust. 1 lub 9 Ustawy o VAT</P_19A>" in xml
    assert "<JST>2</JST>" in xml
    assert "<GV>2</GV>" in xml
    assert "<P_16>2</P_16>" in xml
    assert "<P_PMarzyN>1</P_PMarzyN>" in xml
    assert "PKWiU 85.59.19.0" in xml
    assert "<DaneIdentyfikacyjne>" in xml
    assert "<AdresKoresp>" in xml
    assert "<FormaPlatnosci>6</FormaPlatnosci>" in xml
    assert invoice.payment_method_label == "Przelew"


def test_resolve_ksef_token_prefers_environment_specific_value(monkeypatch):
    monkeypatch.setenv("KSEF_TOKEN", "legacy-token")
    monkeypatch.setenv("KSEF_TOKEN_DEMO", "demo-token")
    monkeypatch.setenv("KSEF_TOKEN_PRODUCTION", "production-token")

    assert resolve_ksef_token("demo") == "demo-token"
    assert resolve_ksef_token("production") == "production-token"


def test_resolve_ksef_token_falls_back_to_demo_for_test(monkeypatch):
    monkeypatch.delenv("KSEF_TOKEN_TEST", raising=False)
    monkeypatch.setenv("KSEF_TOKEN_DEMO", "demo-token")
    monkeypatch.setenv("KSEF_TOKEN", "legacy-token")

    assert resolve_ksef_token("test") == "demo-token"


def test_generate_invoice_pdf_embeds_unicode_font(monkeypatch):
    env = {
        "INVOICE_ISSUER_NAME": "Dawid Suchodolski",
        "INVOICE_ISSUER_NIP": "1234567890",
        "INVOICE_ISSUER_ADDRESS": "ul. Wrocławska 15 / 7",
        "INVOICE_ISSUER_POSTAL": "59-220",
        "INVOICE_ISSUER_CITY": "Legnica",
        "INVOICE_RECIPIENT_NAME": "FUNDACJA WIDZIMY INACZEJ",
        "INVOICE_RECIPIENT_NIP": "5242785036",
        "INVOICE_RECIPIENT_ADDRESS": "ul. Stanisława Skarżyńskiego 6A",
        "INVOICE_RECIPIENT_POSTAL": "02-377",
        "INVOICE_RECIPIENT_CITY": "Warszawa",
        "INVOICE_SERVICE_NAME": "Prowadzenie zajęć z tworzenia podcastów",
        "INVOICE_HOURLY_RATE": "160.00",
        "INVOICE_VAT_RATE": "zw",
        "INVOICE_VAT_EXEMPTION_REASON": "Zwolnienie na podstawie art. 113 ust. 1 lub 9 Ustawy o VAT",
        "INVOICE_PKWIU": "85.59.19.0",
        "INVOICE_PAYMENT_METHOD": "6",
        "INVOICE_NUMBER_PREFIX": "A1",
        "INVOICE_NUMBER_COUNTER": "1",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    invoice = create_invoice_from_monthly_report(hours=6.5, month=1, year=2026, trainer_name="Dawid Suchodolski")
    pdf_buffer = generate_invoice_pdf(invoice)
    pdf_bytes = pdf_buffer.getvalue()

    assert b"DejaVuSans" in pdf_bytes or b"Arial" in pdf_bytes

    reader = PdfReader(pdf_buffer)
    extracted_text = "\n".join((page.extract_text() or "") for page in reader.pages)
    assert "Wrocławska" in extracted_text
    assert "Stanisława Skarżyńskiego" in extracted_text
    assert "Data wystawienia:" in extracted_text
    assert "Faktura nr" in extracted_text
    assert "Wystawca" in extracted_text
    assert "Nabywca" in extracted_text
    assert "Rozliczenie VAT (PLN)" in extracted_text
    assert "Do zapłaty" in extracted_text
    assert "przelew" in extracted_text.lower()
    assert "jeden tysiąc czterdzieści 00/100 PLN" in extracted_text
    assert "godz." in extracted_text
    assert "mOrganizer finansów" not in extracted_text


ORIGINAL_FA3_XML = """<?xml version="1.0" encoding="utf-8"?>
<Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
  <Naglowek>
    <KodFormularza kodSystemowy="FA (3)" wersjaSchemy="1-0E">FA</KodFormularza>
    <WariantFormularza>3</WariantFormularza>
    <DataWytworzeniaFa>2026-02-15T12:00:00Z</DataWytworzeniaFa>
    <SystemInfo>Lista Obecnosci</SystemInfo>
  </Naglowek>
  <Podmiot1>
    <DaneIdentyfikacyjne>
      <NIP>1111111111</NIP>
      <Nazwa>Wystawca Test</Nazwa>
    </DaneIdentyfikacyjne>
    <Adres>
      <KodKraju>PL</KodKraju>
      <AdresL1>ul. Testowa 1</AdresL1>
      <AdresL2>00-001 Warszawa</AdresL2>
    </Adres>
  </Podmiot1>
  <Podmiot2>
    <DaneIdentyfikacyjne>
      <NIP>2222222222</NIP>
      <Nazwa>Nabywca Test</Nazwa>
    </DaneIdentyfikacyjne>
    <Adres>
      <KodKraju>PL</KodKraju>
      <AdresL1>ul. Kupiecka 2</AdresL1>
      <AdresL2>00-002 Krakow</AdresL2>
    </Adres>
  </Podmiot2>
  <Fa>
    <KodWaluty>PLN</KodWaluty>
    <P_1>2026-02-15</P_1>
    <P_1M>Warszawa</P_1M>
    <P_2>FV2026/02/150</P_2>
    <P_15>100.00</P_15>
    <Adnotacje>
      <P_16>2</P_16>
    </Adnotacje>
    <RodzajFaktury>VAT</RodzajFaktury>
    <Platnosc>
      <FormaPlatnosci>6</FormaPlatnosci>
    </Platnosc>
  </Fa>
</Faktura>
"""


def test_create_payment_method_correction_xml_uses_kor_and_zero_delta():
    correction_xml = create_payment_method_correction_xml(
        ORIGINAL_FA3_XML,
        original_ksef_number="9999999999-20230908-8BEF280C8D35-4D",
        corrected_payment_method="6",
        reason="korekta formy płatności - przelew",
        correction_date=datetime(2026, 10, 25, 12, 0, 0),
    )

    assert "<RodzajFaktury>KOR</RodzajFaktury>" in correction_xml
    assert "<P_15>0</P_15>" in correction_xml
    assert "<PrzyczynaKorekty>korekta formy płatności - przelew</PrzyczynaKorekty>" in correction_xml
    assert "<NrFaKorygowanej>FV2026/02/150</NrFaKorygowanej>" in correction_xml
    assert "<NrKSeFFaKorygowanej>9999999999-20230908-8BEF280C8D35-4D</NrKSeFFaKorygowanej>" in correction_xml
    assert "<FormaPlatnosci>6</FormaPlatnosci>" in correction_xml


def test_generate_correction_pdf_contains_reference_and_payment_labels():
    original_xml = ORIGINAL_FA3_XML.replace(
        "<FormaPlatnosci>6</FormaPlatnosci>",
        "<FormaPlatnosci>1</FormaPlatnosci>",
    )
    correction_xml = create_payment_method_correction_xml(
        original_xml,
        original_ksef_number="9999999999-20230908-8BEF280C8D35-4D",
        corrected_payment_method="6",
        reason="korekta formy płatności - przelew",
        correction_date=datetime(2026, 10, 25, 12, 0, 0),
    )

    pdf_buffer = generate_correction_pdf_from_xml(correction_xml, original_xml)
    extracted_text = "\n".join((page.extract_text() or "") for page in PdfReader(pdf_buffer).pages)

    assert "Faktura korygująca nr" in extracted_text
    assert "FV2026/02/150" in extracted_text
    assert "9999999999-20230908-8BEF280C8D35-4D" in extracted_text
    assert "gotówka" in extracted_text.lower()
    assert "przelew" in extracted_text.lower()
