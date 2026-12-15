"""KSeF invoice domain model and FA(3) XML generator."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import logging
import os
from pathlib import Path
import re
from typing import Dict, Optional
import uuid
import xml.etree.ElementTree as ET
from xml.dom import minidom
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

WARSAW = ZoneInfo("Europe/Warsaw")


def warsaw_now() -> datetime:
    """Current time in Europe/Warsaw."""
    return datetime.now(WARSAW)


def warsaw_today() -> date:
    """Calendar day of the panel click, in Europe/Warsaw."""
    return warsaw_now().date()


def warsaw_now_naive() -> datetime:
    """Warsaw wall time without tzinfo, for date fields stored as naive datetimes."""
    return warsaw_now().replace(tzinfo=None)


def format_data_wytworzenia(moment: Optional[datetime] = None) -> str:
    """UTC timestamp for DataWytworzeniaFa.

    Naive values are treated as Europe/Warsaw wall time. The ``Z`` suffix is
    real UTC, so the instant is never ahead of KSeF's clock. Between 00:00 and
    01:00 (02:00 in summer) the UTC calendar date is still the previous day.
    """
    if moment is None:
        moment = warsaw_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=WARSAW)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _calendar_day(value: date | datetime) -> date:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(WARSAW)
        return value.date()
    if isinstance(value, date):
        return value
    raise TypeError("issue_date must be a date or datetime")


def resolve_issue_date(explicit: date | datetime | None = None) -> datetime:
    """Issue date for a normal send, or an explicit one-off date.

    Stored ``invoice_issue_date_mode`` / ``INVOICE_ISSUE_DATE_MODE`` and
    ``invoice_issue_day_of_month`` are ignored. A fixed day such as the 26th
    made P_1 later than the day KSeF received the invoice, and KSeF rejects
    that with "Data wystawienia faktury nie może być późniejsza niż data
    przyjęcia do systemu".
    """
    if explicit is None:
        day = warsaw_today()
    else:
        day = _calendar_day(explicit)
        if day > warsaw_today():
            raise ValueError(
                f"Data wystawienia {day.isoformat()} jest w przyszłości. "
                "KSeF odrzuca fakturę, gdy data wystawienia jest późniejsza "
                "niż dzień przyjęcia do systemu."
            )
    return datetime(day.year, day.month, day.day)

KSEF_FA3_NS = "http://crd.gov.pl/wzor/2025/06/25/13775/"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
XSD_NS = "http://www.w3.org/2001/XMLSchema"
ETD_NS = "http://crd.gov.pl/xml/schematy/dziedzinowe/mf/2022/01/05/eD/DefinicjeTypy/"

MONTH_NAMES = {
    1: "styczeń",
    2: "luty",
    3: "marzec",
    4: "kwiecień",
    5: "maj",
    6: "czerwiec",
    7: "lipiec",
    8: "sierpień",
    9: "wrzesień",
    10: "październik",
    11: "listopad",
    12: "grudzień",
}

PAYMENT_METHOD_LABELS = {
    "1": "Gotówka",
    "2": "Karta płatnicza",
    "6": "Przelew",
    "7": "Płatność mobilna",
}


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _format_decimal(value: Decimal) -> str:
    return f"{_quantize(value):.2f}"


def _address_line(postal_code: str, city: str) -> str:
    return " ".join(part for part in (postal_code, city) if part).strip()


def _append_text(parent: ET.Element, name: str, value: Optional[str]) -> Optional[ET.Element]:
    if value in (None, ""):
        return None
    child = ET.SubElement(parent, name)
    child.text = value
    return child


def prettify_xml(elem: ET.Element) -> str:
    rough_string = ET.tostring(elem, encoding="utf-8")
    reparsed = minidom.parseString(rough_string)
    return reparsed.toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")


def _deep_copy_element(element: Optional[ET.Element]) -> Optional[ET.Element]:
    if element is None:
        return None
    return ET.fromstring(ET.tostring(element, encoding="utf-8"))


def _fa3_name(name: str) -> str:
    return f"{{{KSEF_FA3_NS}}}{name}"


def _find_required_text(parent: ET.Element, path: str, namespaces: Dict[str, str]) -> str:
    value = parent.findtext(path, namespaces=namespaces)
    if value in (None, ""):
        raise ValueError(f"Missing required FA(3) field: {path}")
    return value


def _correction_invoice_number(original_invoice_number: str, correction_date: datetime) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9/-]+", "-", original_invoice_number.strip()).strip("-")
    timestamp = correction_date.strftime("%Y%m%d%H%M%S")
    return f"KOR-{sanitized.replace('/', '-')}-{timestamp}"


@dataclass
class InvoiceData:
    issuer_name: str = ""
    issuer_nip: str = ""
    issuer_address: str = ""
    issuer_postal: str = ""
    issuer_city: str = ""
    issuer_country: str = "PL"
    issuer_email: str = ""
    issuer_phone: str = ""
    issuer_bank_account: str = ""
    issuer_bank_name: str = ""

    recipient_name: str = ""
    recipient_nip: str = ""
    recipient_address: str = ""
    recipient_postal: str = ""
    recipient_city: str = ""
    recipient_country: str = "PL"
    recipient_email: str = ""
    recipient_phone: str = ""

    invoice_number: str = ""
    issue_date: datetime = field(default_factory=warsaw_now_naive)
    sale_date: datetime = field(default_factory=warsaw_now_naive)
    created_at: datetime = field(default_factory=warsaw_now)
    payment_deadline: datetime = field(default_factory=lambda: warsaw_now_naive() + timedelta(days=14))
    payment_method: str = "6"
    issue_place: str = ""

    service_name: str = ""
    service_unit: str = "godz."
    hours: Decimal = field(default_factory=lambda: Decimal("0"))
    hourly_rate: Decimal = field(default_factory=lambda: Decimal("0"))
    currency: str = "PLN"
    vat_rate: str = "zw"
    vat_exemption_reason: str = "Zwolnienie na podstawie art. 113 ust. 1 lub 9 Ustawy o VAT"
    pkwiu: str = "85.59.19.0"
    payment_description: str = ""

    net_amount: Decimal = field(default_factory=lambda: Decimal("0"))
    vat_amount: Decimal = field(default_factory=lambda: Decimal("0"))
    gross_amount: Decimal = field(default_factory=lambda: Decimal("0"))

    def calculate_amounts(self) -> None:
        self.net_amount = _quantize(self.hours * self.hourly_rate)
        if self.is_vat_exempt:
            self.vat_amount = Decimal("0.00")
        else:
            rate = Decimal(self.vat_rate)
            self.vat_amount = _quantize(self.net_amount * rate / Decimal("100"))
        self.gross_amount = _quantize(self.net_amount + self.vat_amount)

    @property
    def is_vat_exempt(self) -> bool:
        return self.vat_rate.strip().lower() in {"zw", "exempt"}

    @property
    def payment_method_label(self) -> str:
        return PAYMENT_METHOD_LABELS.get(self.payment_method, self.payment_method)


def load_invoice_settings_from_env() -> Dict[str, str]:
    return {
        "ksef_enabled": os.getenv("KSEF_ENABLED", "0"),
        "ksef_environment": os.getenv("KSEF_ENVIRONMENT", "demo"),
        "ksef_nip": os.getenv("KSEF_NIP", ""),
        "ksef_token": os.getenv("KSEF_TOKEN", ""),
        "ksef_token_demo": os.getenv("KSEF_TOKEN_DEMO", ""),
        "ksef_token_test": os.getenv("KSEF_TOKEN_TEST", ""),
        "ksef_token_production": os.getenv("KSEF_TOKEN_PRODUCTION", ""),
        "invoice_issuer_name": os.getenv("INVOICE_ISSUER_NAME", ""),
        "invoice_issuer_nip": os.getenv("INVOICE_ISSUER_NIP", ""),
        "invoice_issuer_address": os.getenv("INVOICE_ISSUER_ADDRESS", ""),
        "invoice_issuer_postal": os.getenv("INVOICE_ISSUER_POSTAL", ""),
        "invoice_issuer_city": os.getenv("INVOICE_ISSUER_CITY", ""),
        "invoice_issuer_country": os.getenv("INVOICE_ISSUER_COUNTRY", "PL"),
        "invoice_issuer_email": os.getenv("INVOICE_ISSUER_EMAIL", ""),
        "invoice_issuer_phone": os.getenv("INVOICE_ISSUER_PHONE", ""),
        "invoice_issuer_bank_account": os.getenv("INVOICE_ISSUER_BANK_ACCOUNT", ""),
        "invoice_issuer_bank_name": os.getenv("INVOICE_ISSUER_BANK_NAME", ""),
        "invoice_recipient_name": os.getenv("INVOICE_RECIPIENT_NAME", ""),
        "invoice_recipient_nip": os.getenv("INVOICE_RECIPIENT_NIP", ""),
        "invoice_recipient_address": os.getenv("INVOICE_RECIPIENT_ADDRESS", ""),
        "invoice_recipient_postal": os.getenv("INVOICE_RECIPIENT_POSTAL", ""),
        "invoice_recipient_city": os.getenv("INVOICE_RECIPIENT_CITY", ""),
        "invoice_recipient_country": os.getenv("INVOICE_RECIPIENT_COUNTRY", "PL"),
        "invoice_service_name": os.getenv("INVOICE_SERVICE_NAME", "Prowadzenie zajęć podcastowych"),
        "invoice_hourly_rate": os.getenv("INVOICE_HOURLY_RATE", "0.00"),
        "invoice_currency": os.getenv("INVOICE_CURRENCY", "PLN"),
        "invoice_vat_rate": os.getenv("INVOICE_VAT_RATE", "zw"),
        "invoice_vat_exemption_reason": os.getenv(
            "INVOICE_VAT_EXEMPTION_REASON",
            "Zwolnienie na podstawie art. 113 ust. 1 lub 9 Ustawy o VAT",
        ),
        "invoice_pkwiu": os.getenv("INVOICE_PKWIU", "85.59.19.0"),
        "invoice_payment_deadline_days": os.getenv("INVOICE_PAYMENT_DEADLINE_DAYS", "14"),
        "invoice_payment_method": os.getenv("INVOICE_PAYMENT_METHOD", "6"),
        "invoice_payment_description": os.getenv("INVOICE_PAYMENT_DESCRIPTION", ""),
        "invoice_issue_place": os.getenv("INVOICE_ISSUE_PLACE", ""),
        "invoice_number_prefix": os.getenv("INVOICE_NUMBER_PREFIX", "FV"),
        "invoice_number_counter": os.getenv("INVOICE_NUMBER_COUNTER", "1"),
        "invoice_number_counter_period": os.getenv("INVOICE_NUMBER_COUNTER_PERIOD", ""),
        "invoice_number_template": os.getenv(
            "INVOICE_NUMBER_TEMPLATE", "{prefix}{counter}/{month}/{year}"
        ),
    }


def _invoice_period(month: int, year: int) -> str:
    return f"{year:04d}-{month:02d}"


def _invoice_number_pattern(prefix: str, month: int, year: int) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(prefix)}(?P<counter>\d+)/{month}/{year}$")


def _extract_invoice_counter(
    invoice_number: Optional[str], prefix: str, month: int, year: int
) -> Optional[int]:
    if not invoice_number:
        return None
    match = _invoice_number_pattern(prefix, month, year).match(invoice_number.strip())
    if not match:
        return None
    return int(match.group("counter"))


def _max_local_invoice_counter(prefix: str, month: int, year: int) -> Optional[int]:
    year_dir = Path("invoices") / str(year)
    if not year_dir.exists():
        return None

    counters: list[int] = []
    for path in year_dir.rglob("faktura_*.xml"):
        if "failed" in {part.lower() for part in path.parts}:
            continue
        invoice_number = path.stem[len("faktura_") :].replace("_", "/")
        counter = _extract_invoice_counter(invoice_number, prefix, month, year)
        if counter is not None:
            counters.append(counter)
    return max(counters) if counters else None


def _max_recent_ksef_invoice_counter(settings: Dict[str, str], prefix: str, month: int, year: int) -> Optional[int]:
    if (settings.get("ksef_enabled") or "0") not in {"1", "true", "True", "yes", "on"}:
        return None

    environment = (settings.get("ksef_environment") or "demo").strip().lower()
    token = (
        settings.get(f"ksef_token_{environment}")
        or settings.get("ksef_token")
        or ""
    ).strip()
    nip = (settings.get("ksef_nip") or "").strip()
    if not token or not nip:
        return None

    try:
        from ksef_client import KSeFClient

        client = KSeFClient(environment=environment, nip=nip, token=token)
        now = datetime.utcnow()
        from_dt = (now - timedelta(days=89)).isoformat(timespec="seconds") + "Z"
        to_dt = now.isoformat(timespec="seconds") + "Z"
        page_offset = 0
        counters: list[int] = []

        while True:
            response = client._authorized_request(
                "POST",
                f"/invoices/query/metadata?sortOrder=Desc&pageOffset={page_offset}&pageSize=250",
                json_data={
                    "subjectType": "Subject1",
                    "dateRange": {"dateType": "Issue", "from": from_dt, "to": to_dt},
                    "formType": "FA",
                },
            )
            data = response.json()
            for invoice in data.get("invoices") or []:
                counter = _extract_invoice_counter(
                    invoice.get("invoiceNumber"), prefix, month, year
                )
                if counter is not None:
                    counters.append(counter)
            if not data.get("hasMore"):
                break
            page_offset += 1
            if page_offset >= 4:
                break

        return max(counters) if counters else None
    except Exception as exc:
        logger.warning("Could not inspect recent KSeF invoice numbers: %s", exc)
        return None


def _invoice_counter_for_period(settings: Dict[str, str], month: int, year: int) -> int:
    raw_counter = settings.get("invoice_number_counter", "1") or "1"
    try:
        counter = int(raw_counter)
    except ValueError:
        logger.warning("Invalid INVOICE_NUMBER_COUNTER %r, falling back to 1", raw_counter)
        counter = 1

    stored_period = (settings.get("invoice_number_counter_period") or "").strip()
    if stored_period != _invoice_period(month, year):
        return 1
    return max(counter, 1)


def _next_invoice_counter(settings: Dict[str, str], prefix: str, month: int, year: int) -> int:
    next_counter = _invoice_counter_for_period(settings, month, year)
    local_counter = _max_local_invoice_counter(prefix, month, year)
    if local_counter is not None:
        next_counter = max(next_counter, local_counter + 1)

    ksef_counter = _max_recent_ksef_invoice_counter(settings, prefix, month, year)
    if ksef_counter is not None:
        next_counter = max(next_counter, ksef_counter + 1)

    return next_counter


def generate_invoice_number(month: int, year: int) -> str:
    settings = load_invoice_settings_from_env()
    prefix = settings.get("invoice_number_prefix", "FV") or "FV"
    counter = _next_invoice_counter(settings, prefix, month, year)
    template = (settings.get("invoice_number_template") or "").strip()
    if not template:
        template = "{prefix}{counter}/{month}/{year}"
    values = {
        "prefix": prefix,
        "counter": counter,
        "counter_padded": f"{counter:03d}",
        "month": month,
        "month_padded": f"{month:02d}",
        "year": year,
    }
    try:
        return template.format(**values)
    except (KeyError, ValueError) as exc:
        logger.warning("Invalid INVOICE_NUMBER_TEMPLATE %r: %s", template, exc)
        return f"{prefix}{counter}/{month}/{year}"


def increment_invoice_counter(month: int, year: int, invoice_number: Optional[str] = None) -> None:
    from model import Setting, db

    counter_setting = Setting.query.filter_by(key="invoice_number_counter").first()
    if counter_setting is None:
        counter_setting = Setting(key="invoice_number_counter", value="1")
        db.session.add(counter_setting)

    period_setting = Setting.query.filter_by(key="invoice_number_counter_period").first()
    if period_setting is None:
        period_setting = Setting(key="invoice_number_counter_period", value="")
        db.session.add(period_setting)

    current_period = _invoice_period(month, year)
    prefix_setting = Setting.query.filter_by(key="invoice_number_prefix").first()
    prefix = prefix_setting.value if prefix_setting and prefix_setting.value else "FV"
    issued_counter = _extract_invoice_counter(invoice_number, prefix, month, year)

    if issued_counter is not None:
        next_counter = issued_counter + 1
    elif (period_setting.value or "").strip() == current_period:
        try:
            current_counter = int(counter_setting.value or "1")
        except ValueError:
            logger.warning(
                "Invalid invoice_number_counter %r in settings, resetting to 2",
                counter_setting.value,
            )
            current_counter = 1
        next_counter = max(current_counter, 1) + 1
    else:
        next_counter = 2

    counter_setting.value = str(next_counter)
    period_setting.value = current_period
    db.session.commit()


def create_invoice_from_monthly_report(
    hours: float,
    month: int,
    year: int,
    trainer_name: Optional[str] = None,
    issue_date: date | datetime | None = None,
) -> InvoiceData:
    """Build an invoice for one trainer-month.

    ``issue_date`` is only for a one-off backdated invoice. Leave it empty in
    the panel flow: the issue date and the sale date are then the Warsaw
    calendar day of the call. ``created_at`` (DataWytworzeniaFa) is always the
    moment the XML is built. A future ``issue_date`` raises ``ValueError``.
    """
    now = warsaw_now()
    if issue_date is None:
        resolved_issue = datetime(now.year, now.month, now.day)
    else:
        resolved_issue = resolve_issue_date(issue_date)
    settings = load_invoice_settings_from_env()
    invoice = InvoiceData()

    invoice.issuer_name = settings["invoice_issuer_name"]
    invoice.issuer_nip = settings["invoice_issuer_nip"]
    invoice.issuer_address = settings["invoice_issuer_address"]
    invoice.issuer_postal = settings["invoice_issuer_postal"]
    invoice.issuer_city = settings["invoice_issuer_city"]
    invoice.issuer_country = settings["invoice_issuer_country"]
    invoice.issuer_email = settings["invoice_issuer_email"]
    invoice.issuer_phone = settings["invoice_issuer_phone"]
    invoice.issuer_bank_account = settings["invoice_issuer_bank_account"]
    invoice.issuer_bank_name = settings["invoice_issuer_bank_name"]

    invoice.recipient_name = settings["invoice_recipient_name"]
    invoice.recipient_nip = settings["invoice_recipient_nip"]
    invoice.recipient_address = settings["invoice_recipient_address"]
    invoice.recipient_postal = settings["invoice_recipient_postal"]
    invoice.recipient_city = settings["invoice_recipient_city"]
    invoice.recipient_country = settings["invoice_recipient_country"]

    invoice.invoice_number = generate_invoice_number(month, year)
    invoice.created_at = now
    invoice.issue_date = resolved_issue
    invoice.sale_date = resolved_issue
    invoice.payment_deadline = invoice.issue_date + timedelta(
        days=int(settings["invoice_payment_deadline_days"] or "14")
    )
    invoice.payment_method = settings["invoice_payment_method"]
    invoice.issue_place = settings["invoice_issue_place"]

    base_service_name = settings["invoice_service_name"]
    service_suffix = f"{MONTH_NAMES[month]} {year}"
    trainer_suffix = f" ({trainer_name})" if trainer_name else ""
    invoice.service_name = f"{base_service_name} - {service_suffix}{trainer_suffix}"
    invoice.hours = Decimal(str(hours))
    invoice.hourly_rate = Decimal(settings["invoice_hourly_rate"] or "0.00")
    invoice.currency = settings["invoice_currency"] or "PLN"
    invoice.vat_rate = (settings["invoice_vat_rate"] or "zw").strip()
    invoice.vat_exemption_reason = settings["invoice_vat_exemption_reason"]
    invoice.pkwiu = settings["invoice_pkwiu"]
    invoice.payment_description = settings["invoice_payment_description"] or invoice.service_name
    invoice.calculate_amounts()
    return invoice


def create_payment_method_correction_xml(
    original_invoice_xml: str,
    *,
    original_ksef_number: str,
    corrected_payment_method: str = "6",
    reason: str = "korekta formy płatności - przelew",
    correction_type: str = "1",
    correction_date: Optional[datetime] = None,
) -> str:
    correction_date = correction_date or warsaw_now()
    namespaces = {"fa": KSEF_FA3_NS}
    root = ET.fromstring(original_invoice_xml)

    original_invoice_number = _find_required_text(root, "fa:Fa/fa:P_2", namespaces)
    original_issue_date = _find_required_text(root, "fa:Fa/fa:P_1", namespaces)
    currency = _find_required_text(root, "fa:Fa/fa:KodWaluty", namespaces)

    issue_place = root.findtext("fa:Fa/fa:P_1M", namespaces=namespaces) or ""
    adnotacje = root.find("fa:Fa/fa:Adnotacje", namespaces)
    if adnotacje is None:
        raise ValueError("Missing required FA(3) element: Fa/Adnotacje")

    podmiot1 = root.find("fa:Podmiot1", namespaces)
    podmiot2 = root.find("fa:Podmiot2", namespaces)
    if podmiot1 is None or podmiot2 is None:
        raise ValueError("Missing required FA(3) party data")

    ET.register_namespace("", KSEF_FA3_NS)
    ET.register_namespace("xsi", XSI_NS)
    ET.register_namespace("xsd", XSD_NS)
    ET.register_namespace("etd", ETD_NS)

    correction_root = ET.Element(_fa3_name("Faktura"))

    naglowek = ET.SubElement(correction_root, "Naglowek")
    kod_formularza = ET.SubElement(naglowek, "KodFormularza")
    kod_formularza.set("kodSystemowy", "FA (3)")
    kod_formularza.set("wersjaSchemy", "1-0E")
    kod_formularza.text = "FA"
    ET.SubElement(naglowek, "WariantFormularza").text = "3"
    ET.SubElement(naglowek, "DataWytworzeniaFa").text = format_data_wytworzenia(correction_date)
    ET.SubElement(naglowek, "SystemInfo").text = "Lista Obecnosci"

    correction_root.append(_deep_copy_element(podmiot1))
    correction_root.append(_deep_copy_element(podmiot2))

    fa = ET.SubElement(correction_root, "Fa")
    ET.SubElement(fa, "KodWaluty").text = currency
    ET.SubElement(fa, "P_1").text = correction_date.strftime("%Y-%m-%d")
    if issue_place:
        ET.SubElement(fa, "P_1M").text = issue_place
    ET.SubElement(fa, "P_2").text = _correction_invoice_number(original_invoice_number, correction_date)
    ET.SubElement(fa, "P_15").text = "0"
    fa.append(_deep_copy_element(adnotacje))
    ET.SubElement(fa, "RodzajFaktury").text = "KOR"
    ET.SubElement(fa, "PrzyczynaKorekty").text = reason
    ET.SubElement(fa, "TypKorekty").text = correction_type

    dane_fa_korygowanej = ET.SubElement(fa, "DaneFaKorygowanej")
    ET.SubElement(dane_fa_korygowanej, "DataWystFaKorygowanej").text = original_issue_date
    ET.SubElement(dane_fa_korygowanej, "NrFaKorygowanej").text = original_invoice_number
    ET.SubElement(dane_fa_korygowanej, "NrKSeF").text = "1"
    ET.SubElement(dane_fa_korygowanej, "NrKSeFFaKorygowanej").text = original_ksef_number

    platnosc = ET.SubElement(fa, "Platnosc")
    ET.SubElement(platnosc, "FormaPlatnosci").text = corrected_payment_method

    stopka = root.find("fa:Stopka", namespaces)
    if stopka is not None:
        correction_root.append(_deep_copy_element(stopka))

    return prettify_xml(correction_root)


def generate_fa3_xml(invoice: InvoiceData) -> str:
    ET.register_namespace("", KSEF_FA3_NS)
    ET.register_namespace("xsi", XSI_NS)
    ET.register_namespace("xsd", XSD_NS)
    ET.register_namespace("etd", ETD_NS)

    root = ET.Element(f"{{{KSEF_FA3_NS}}}Faktura")

    naglowek = ET.SubElement(root, "Naglowek")
    kod_formularza = ET.SubElement(naglowek, "KodFormularza")
    kod_formularza.set("kodSystemowy", "FA (3)")
    kod_formularza.set("wersjaSchemy", "1-0E")
    kod_formularza.text = "FA"
    ET.SubElement(naglowek, "WariantFormularza").text = "3"
    ET.SubElement(naglowek, "DataWytworzeniaFa").text = format_data_wytworzenia(invoice.created_at)
    ET.SubElement(naglowek, "SystemInfo").text = "Lista Obecnosci"

    podmiot1 = ET.SubElement(root, "Podmiot1")
    dane_id_1 = ET.SubElement(podmiot1, "DaneIdentyfikacyjne")
    ET.SubElement(dane_id_1, "NIP").text = invoice.issuer_nip
    ET.SubElement(dane_id_1, "Nazwa").text = invoice.issuer_name
    adres_1 = ET.SubElement(podmiot1, "Adres")
    ET.SubElement(adres_1, "KodKraju").text = invoice.issuer_country
    ET.SubElement(adres_1, "AdresL1").text = invoice.issuer_address
    ET.SubElement(adres_1, "AdresL2").text = _address_line(invoice.issuer_postal, invoice.issuer_city)
    if invoice.issuer_email or invoice.issuer_phone:
        kontakt_1 = ET.SubElement(podmiot1, "DaneKontaktowe")
        _append_text(kontakt_1, "Email", invoice.issuer_email)
        _append_text(kontakt_1, "Telefon", invoice.issuer_phone)

    podmiot2 = ET.SubElement(root, "Podmiot2")
    dane_id_2 = ET.SubElement(podmiot2, "DaneIdentyfikacyjne")
    ET.SubElement(dane_id_2, "NIP").text = invoice.recipient_nip
    ET.SubElement(dane_id_2, "Nazwa").text = invoice.recipient_name
    adres_2 = ET.SubElement(podmiot2, "AdresKoresp")
    ET.SubElement(adres_2, "KodKraju").text = invoice.recipient_country
    ET.SubElement(adres_2, "AdresL1").text = invoice.recipient_address
    ET.SubElement(adres_2, "AdresL2").text = _address_line(invoice.recipient_postal, invoice.recipient_city)
    ET.SubElement(podmiot2, "JST").text = "2"
    ET.SubElement(podmiot2, "GV").text = "2"

    fa = ET.SubElement(root, "Fa")
    ET.SubElement(fa, "KodWaluty").text = invoice.currency
    ET.SubElement(fa, "P_1").text = invoice.issue_date.strftime("%Y-%m-%d")
    if invoice.issue_place:
        ET.SubElement(fa, "P_1M").text = invoice.issue_place
    ET.SubElement(fa, "P_2").text = invoice.invoice_number
    ET.SubElement(fa, "P_6").text = invoice.sale_date.strftime("%Y-%m-%d")
    ET.SubElement(fa, "P_15").text = _format_decimal(invoice.gross_amount)
    if not invoice.is_vat_exempt:
        ET.SubElement(fa, "P_13_1").text = _format_decimal(invoice.net_amount)
        ET.SubElement(fa, "P_14_1").text = _format_decimal(invoice.vat_amount)

    adnotacje = ET.SubElement(fa, "Adnotacje")
    ET.SubElement(adnotacje, "P_16").text = "2"
    ET.SubElement(adnotacje, "P_17").text = "2"
    ET.SubElement(adnotacje, "P_18").text = "2"
    ET.SubElement(adnotacje, "P_18A").text = "2"
    if invoice.is_vat_exempt:
        zwolnienie = ET.SubElement(adnotacje, "Zwolnienie")
        ET.SubElement(zwolnienie, "P_19").text = "1"
        ET.SubElement(zwolnienie, "P_19A").text = invoice.vat_exemption_reason
    else:
        zwolnienie = ET.SubElement(adnotacje, "Zwolnienie")
        ET.SubElement(zwolnienie, "P_19N").text = "1"
    nowe_srodki_transportu = ET.SubElement(adnotacje, "NoweSrodkiTransportu")
    ET.SubElement(nowe_srodki_transportu, "P_22N").text = "1"
    ET.SubElement(adnotacje, "P_23").text = "2"
    p_marzy = ET.SubElement(adnotacje, "PMarzy")
    ET.SubElement(p_marzy, "P_PMarzyN").text = "1"
    ET.SubElement(fa, "RodzajFaktury").text = "VAT"

    fa_wiersz = ET.SubElement(fa, "FaWiersz")
    ET.SubElement(fa_wiersz, "NrWierszaFa").text = "1"
    ET.SubElement(fa_wiersz, "UU_ID").text = str(uuid.uuid4())
    description = invoice.service_name
    if invoice.pkwiu:
        description = f"{description} (PKWiU {invoice.pkwiu})"
    ET.SubElement(fa_wiersz, "P_7").text = description
    ET.SubElement(fa_wiersz, "P_8A").text = invoice.service_unit
    ET.SubElement(fa_wiersz, "P_8B").text = _format_decimal(invoice.hours)
    ET.SubElement(fa_wiersz, "P_9A").text = _format_decimal(invoice.hourly_rate)
    ET.SubElement(fa_wiersz, "P_11").text = _format_decimal(invoice.net_amount)
    ET.SubElement(fa_wiersz, "P_12").text = "zw" if invoice.is_vat_exempt else invoice.vat_rate

    platnosc = ET.SubElement(fa, "Platnosc")
    ET.SubElement(platnosc, "FormaPlatnosci").text = invoice.payment_method

    return prettify_xml(root)


def generate_invoice_xml(invoice: InvoiceData) -> str:
    return generate_fa3_xml(invoice)


def generate_fa2_xml(invoice: InvoiceData) -> str:
    return generate_fa3_xml(invoice)


def save_invoice_xml(invoice: InvoiceData, output_path: str) -> str:
    xml_content = generate_invoice_xml(invoice)
    filename = f"faktura_{invoice.invoice_number.replace('/', '_')}.xml"
    filepath = os.path.join(output_path, filename)
    with open(filepath, "w", encoding="utf-8") as file_handle:
        file_handle.write(xml_content)
    logger.info("Invoice XML saved to %s", filepath)
    return filepath


def is_ksef_enabled() -> bool:
    enabled = os.getenv("KSEF_ENABLED", "0")
    return enabled.lower() in {"1", "true", "yes"}
