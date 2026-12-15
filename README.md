# Lista Obecnosci

This is a small Flask application for managing attendance.

## Quick start

Copy `.env.example` to `.env` and adjust the variables. The table below shows the defaults from this file.

| Variable | Default | Description |
| --- | --- | --- |
| SECRET_KEY | your-secret-key | Flask session secret |
| ADMIN_LOGIN | admin | Administrator login |
| ADMIN_PASSWORD | changeme | Administrator password |
| DATABASE_URL | sqlite:///obecnosc.db | Database URI |
| EMAIL_RECIPIENT | coord@example.com | Address for sending lists and reports |
| SMTP_HOST | smtp.example.com | SMTP server host |
| SMTP_PORT | 465 | SMTP port |
| EMAIL_LOGIN | user@example.com | SMTP login |
| EMAIL_PASSWORD | pass | SMTP password |
| EMAIL_SENDER_NAME | Vest Media | Name used in the From header |
| EMAIL_USE_TRAINER_NAME | 0 | Use trainer name in the From header |
| EMAIL_FOOTER | Pozdrawiamy | Footer appended to every email |
| EMAIL_LIST_HTML_BODY | - | HTML template for attendance list e-mails |
| EMAIL_REPORT_HTML_BODY | - | HTML template for monthly report e-mails |
| REGISTRATION_EMAIL_HTML_BODY | - | HTML template for registration notification |
| REG_EMAIL_HTML_BODY | - | HTML template for activation e-mails |
| RESET_EMAIL_HTML_BODY | - | HTML template for password reset e-mails |

## Environment variables

The application expects several settings to be provided through environment variables.
Copy `.env.example` to `.env` and adjust the values, or export them manually:

- `SECRET_KEY` – secret used by Flask for sessions. The application will fail to start if this variable is not set.
- `ADMIN_LOGIN` – e-mail address of the administrator account created by `init_db.py`.
- `ADMIN_PASSWORD` – password for the administrator account.
- `DATABASE_URL` – optional database URI (default `sqlite:///obecnosc.db`).
- Mail configuration used when sending attendance lists and reports:
  - `EMAIL_RECIPIENT` – address of the coordinator receiving emails.
  - `SMTP_HOST` – SMTP server hostname.
  - `SMTP_PORT` – port of the SMTP server (465 enables SSL).
  - `EMAIL_LOGIN` – SMTP user name.
  - `EMAIL_PASSWORD` – SMTP password.
  - `EMAIL_SENDER_NAME` – name used in the *From* header.
  - `EMAIL_USE_TRAINER_NAME` – when set to `1`, use the trainer's full name in the *From* header.
  - `EMAIL_FOOTER` – text appended to every outgoing message.
  - `MAX_SIGNATURE_SIZE` – optional limit for uploaded signature images in bytes (default `1048576`).
  - `REMOVE_SIGNATURE_BG` – when set to `1`, white background is removed from uploaded signatures.
  - `EMAIL_LIST_SUBJECT` / `EMAIL_LIST_BODY` – templates for attendance lists (`{date}` and `{course}` placeholders).
  - `EMAIL_REPORT_SUBJECT` / `EMAIL_REPORT_BODY` – templates for monthly reports (`{date}` placeholder).

### KSeF Invoice Integration

The application supports automatic invoice generation and submission to KSeF 2.0 when monthly reports are sent. The XML is generated in FA(3) format and the PDF is prepared for invoices with VAT exemption (`zw`) as well as regular VAT invoices.

Configure the following variables:

- **KSeF Configuration:**
  - `KSEF_ENABLED` – set to `1` to enable automatic invoice generation
  - `KSEF_ENVIRONMENT` – `test`, `demo`, or `production` 
  - `KSEF_NIP` – your tax identification number (NIP) for KSeF
  - `KSEF_TOKEN` – authorization token for KSeF API

- **Invoice Issuer (Your Data):**
  - `INVOICE_ISSUER_NAME` – your company name
  - `INVOICE_ISSUER_NIP` – your NIP
  - `INVOICE_ISSUER_ADDRESS` – street address
  - `INVOICE_ISSUER_POSTAL` – postal code
  - `INVOICE_ISSUER_CITY` – city
  - `INVOICE_ISSUER_COUNTRY` – country code (e.g., PL)
  - `INVOICE_ISSUER_EMAIL` – email address
  - `INVOICE_ISSUER_PHONE` – phone number
  - `INVOICE_ISSUER_BANK_ACCOUNT` – bank account number shown on the invoice
  - `INVOICE_ISSUER_BANK_NAME` – bank name

- **Invoice Recipient (Contractor Data):**
  - `INVOICE_RECIPIENT_NAME` – contractor's company name
  - `INVOICE_RECIPIENT_NIP` – contractor's NIP
  - `INVOICE_RECIPIENT_ADDRESS` – contractor's street address
  - `INVOICE_RECIPIENT_POSTAL` – contractor's postal code
  - `INVOICE_RECIPIENT_CITY` – contractor's city
  - `INVOICE_RECIPIENT_COUNTRY` – contractor's country code

- **Service Configuration:**
  - `INVOICE_SERVICE_NAME` – base service name (month and year are appended automatically)
  - `INVOICE_HOURLY_RATE` – rate per hour in PLN
  - `INVOICE_CURRENCY` – currency code (default: PLN)
  - `INVOICE_VAT_RATE` – VAT rate or `zw`
  - `INVOICE_VAT_EXEMPTION_REASON` – legal basis for VAT exemption
  - `INVOICE_PKWIU` – optional PKWiU code
  - `INVOICE_PAYMENT_DEADLINE_DAYS` – payment deadline in days (default: 14)
  - `INVOICE_PAYMENT_METHOD` – payment method code (6=transfer, 1=cash, 2=card, 7=mobile)
  - `INVOICE_PAYMENT_DESCRIPTION` – payment title for transfer
  - `INVOICE_ISSUE_PLACE` – place of issue shown on the invoice

- **Invoice Numbering:**
  - `INVOICE_NUMBER_PREFIX` – invoice number prefix (e.g., FV)
  - `INVOICE_NUMBER_COUNTER` – next invoice number within the current report month
  - `INVOICE_NUMBER_TEMPLATE` – numbering template using `{prefix}`, `{counter}`, `{counter_padded}`, `{month}`, `{month_padded}`, `{year}`

The invoice issue date (P_1), the sale date (P_6) and the date in the report e-mail are the day the user sends the report, in Europe/Warsaw. `DataWytworzeniaFa` is that same moment converted to UTC. Older settings `INVOICE_ISSUE_DATE_MODE`, `INVOICE_ISSUE_DAY_OF_MONTH` and `INVOICE_SALE_DATE_MODE` are ignored, including a stored `report_month_day` of the 26th. KSeF rejects an issue date later than the day it receives the invoice. The payment deadline is still that issue date plus `INVOICE_PAYMENT_DEADLINE_DAYS`. The line `w MM.RRRR` in the Word report stays the settlement month.

When a monthly report is sent via email, the system automatically:
1. Calculates total hours for the month
2. Generates an invoice in FA(3) XML format
3. Generates a PDF version of the invoice
4. Attaches both the monthly report (DOCX) and invoice (PDF) to the email
5. If `KSEF_ENABLED=1`, authenticates to KSeF 2.0 using `challenge` + encrypted KSeF token, opens an online session, sends the encrypted invoice, closes the session, and polls for invoice status
6. If `KSEF_ENABLED=0`, saves the invoice XML locally to `invoices/YYYY/MM/`
7. Increments the invoice counter

For an explicit end-to-end demo run there is also a CLI command:

`flask send-demo-invoice --month 5 --year 2025 --trainer-id 1 --email-to you@example.com`

This command generates the monthly report buffer, builds the invoice, sends it to KSeF when enabled, and emails the report with the invoice PDF attached.

To issue one invoice for a past date without sending the report again, from inside the running container:

```bash
docker compose -f docker-compose.prod.yml exec web \
  flask issue-invoice --month 12 --year 2026 --trainer-id 1 --issue-date 2026-12-14
```

`--issue-date` is `YYYY-MM-DD` in Europe/Warsaw and cannot be in the future. The command uses the same send path as the panel: it submits to KSeF when `KSEF_ENABLED=1`. P_1 and P_6 are the given date, the payment deadline is counted from that date, and `DataWytworzeniaFa` stays the moment the command runs. The same call from Python:

```bash
docker compose -f docker-compose.prod.yml exec web python -c "
from datetime import date
from app import create_app
from invoice_helper import generate_and_send_invoice
app = create_app()
with app.app_context():
    ok, result, error, _pdf = generate_and_send_invoice(
        prowadzacy_id=1, month=12, year=2026,
        issue_date=date(2026, 12, 14),
    )
    print(ok, result, error)
"
```

By default invoice numbers follow the Vest Media style: `PREFIXN/M/YYYY` (e.g., `A2/5/2026`). The counter is tracked separately for each report month. You can change this through `INVOICE_NUMBER_TEMPLATE`, for example to `PREFIX/NNN/MM/YYYY` using `{prefix}/{counter_padded}/{month_padded}/{year}`.

  - `REGISTRATION_EMAIL_SUBJECT` / `REGISTRATION_EMAIL_BODY` – templates for registration notifications (`{name}`, `{login}`, `{link}`).
  - `REG_EMAIL_SUBJECT` / `REG_EMAIL_BODY` – templates for the account activation e-mail.
  - `RESET_EMAIL_SUBJECT` / `RESET_EMAIL_BODY` – templates for password reset messages (`{link}`).

All of the above mail variables (except `EMAIL_RECIPIENT`) must be provided. `SMTP_PORT` has to be an integer and the application will refuse to start when any of these settings are missing or invalid.

The placeholders shown above are substituted automatically when the e-mails are
sent. For example, `{date}` is the attendance-list date, or the send date of a
monthly report (Europe/Warsaw, `YYYY-MM-DD`). `{course}` is the course name
and `{link}` is the appropriate URL.

You can export them in your shell or copy `.env.example` to `.env` when using docker-compose.

A `.dockerignore` file keeps the image small by skipping development files like `.git` and the `migrations` directory when building.

### Asynchronous e-mail sending

The helper functions `send_plain_email` and `email_do_koordynatora` accept a
`queue=True` argument. When enabled, outgoing messages are queued and delivered
by a background thread instead of being sent immediately.

## Database setup

Install the required packages first:

```bash
pip install -r requirements.txt
```
The file pins exact versions of the dependencies to avoid unexpected upgrades.
The list includes `Pillow` for image handling.  Installing `rembg` is optional
but enables better signature background removal when `REMOVE_SIGNATURE_BG` is
set.

To create the database and initial admin user, run:

```bash
python init_db.py
```

If migrations are used, apply them with:

```bash
flask db upgrade
```

Remember to set `FLASK_APP=app:create_app` before running Flask commands.

## Templates

The files `szablon.docx` (attendance template) and `rejestr.docx` (monthly report template) must be present in the project root. They are ignored by Git so provide your own copies.

## Signature images

Only PNG and JPG files are accepted when uploading signature images in the admin
or trainer panels. Files with other extensions or MIME types will be rejected.
Uploads larger than the value of `MAX_SIGNATURE_SIZE` (default 1 MB) will also be refused.
If `REMOVE_SIGNATURE_BG` is set, the application removes white background from
uploaded signatures and stores them as PNG files. The helper
`utils.process_signature(file)` performs this conversion and returns the saved
filename using the `Pillow` library. Installing the optional `rembg` package
allows for more advanced background removal when the option is enabled.

## Login format

All user logins are e-mail addresses. The administrator login specified by
`ADMIN_LOGIN` and the login provided during trainer registration must be valid
e-mail addresses. The application will reject invalid addresses during
registration and login.

## Admin settings

The administrator can change mail-related options from `/admin/settings`.
SMTP credentials and footer are followed by a set of tabs with message
templates for the different e-mails sent by the application (attendance list,
monthly report, registration notification, account activation and password
reset). Each tab contains inputs for the subject and body of a single e-mail.
Values entered here are stored in the database and override environment
variables on the next start.  The same form allows changing the admin login and
password.

## Participant lists

Participant lists in the trainer and admin panels have an **Edytuj** button.
Clicking it switches the list into edit mode so you can rename or remove
existing entries and add new participants.  Press **Zakończ edycję** to return to
the normal view.  When not editing, each participant row shows a progress bar
with their attendance percentage and a counter of attended versus total
sessions.

## Archiving an edition

An edition is the current project: `course_name`, `project_total_hours` and `project_start_date` (for example ShareOKO IV). **Archiwizuj edycję** copies that edition, checks that the copy matches the live rows, and only then clears the live edition and prepares the next one. If the copy or the check fails, nothing is deleted.

The copy stores:

- project name, start and end dates, hour limit, hourly rate, hours used, and non-secret settings
- every session in the edition (date, hours, trainer, whether the list was sent)
- every attendance link
- every participant, including the existing present/total/percent summary
- copies of monthly reports (`reports/raport_<trainer>_<month>_<year>.docx`) and invoices (`invoices/YYYY/MM/*.xml` and `*.pdf`) whose month falls inside the edition

Reports and invoices are copied under `instance/archive_files/<project id>/`. On production that directory is inside the `obecnosc-instance` volume, so the copies survive a new container. The originals stay in `reports/` and `invoices/`. Those filenames are reused by the next edition, which is why the archive keeps its own files.

Relational tables (`archived_session`, `archived_attendance`, `archived_document`, plus the existing project and participant rows) are used so the admin page can show a participant × session grid and serve individual downloads. A stats-only row such as ShareOKO III stays readable: open it and the page shows the summary table and says that sessions were not stored.

Unapproved users whose names are random letter strings (single letters, keyboard walks such as `asdf`, placeholders such as `test`) are left out, together with random-letter participants that belong to an unapproved account. Approved trainers and trainers without a user account are kept, including the real ShareOKO names. On the archive form those test trainers start unchecked, and the participant filter is a checkbox. From the shell, pass `--include-test-accounts` to keep them or repeat `--exclude-trainer <id>` to drop someone else.

In the admin panel **Archiwizuj edycję** asks for confirmation and shows how many sessions and participants will be removed. The form can set the next edition's name, start date and hour limit. A blank name or start date clears that setting. A blank hour limit keeps the current one. Trainers, user accounts, the invoice counter, KSeF settings and the archive stay. Sessions dated before `project_start_date` stay too.

Unchecked trainers are left out of the copy, but the clear still removes every session of the edition and every participant. Do not uncheck a real trainer.

### archive-edition

`--yes` is required because the command deletes the live edition after the snapshot checks out.

```bash
flask archive-edition --yes
flask archive-edition --yes --name "ShareOKO IV" --new-name "ShareOKO V" --new-start-date 2027-01-01
flask archive-edition --yes --include-test-accounts
```

Without `--yes` the command stops and deletes nothing. `--new-total-hours` changes the hour limit; omitting it keeps the current limit.

### upgrade-shareoko-iv

ShareOKO IV was first archived as summary stats only (`ArchivedProject` id 2) while the live sessions remained. This command attaches the full snapshot to that row. It reads sessions from `--start-date`, then from a start date already stored on the archive, then from `project_start_date`, and otherwise from 2026-04-18. It matches existing participant rows by name and trainer, keeps their summary numbers, and skips rows it already copied. Run it again and it adds nothing new.

On the production host, after this change is deployed, fill the existing archive and then clear the live edition in one step:

```bash
cd /home/suchokrates1/obecnosc
docker compose -f docker-compose.prod.yml run --rm web flask upgrade-shareoko-iv --then-reset --start-date 2026-04-18
```

Optional `--new-name`, `--new-start-date` and `--new-total-hours` set the next edition. Without them the name and start date are cleared and the hour limit stays. Without `--then-reset` the command only fills the archive and leaves live data in place. Do not use **Archiwizuj edycję** for this existing ShareOKO IV row: that would create a second archive. The command refuses to touch an archive that is not named ShareOKO IV, so ShareOKO III stays stats-only.

### reset-edition

Advanced clear without making a new archive. Settings are not changed.

```bash
flask reset-edition --yes
```

Without `--yes` the command stops and deletes nothing. The same form is hidden under **Opcja zaawansowana** on the archive page.

## Command-line usage

### purge-tokens

Expired password reset tokens are deleted automatically whenever the `/reset-request` or `/reset/<token>` routes are accessed. For scheduled maintenance run:

```bash
flask purge-tokens
```

This command removes old entries and can be triggered from cron.

### generate-reports

Use the `generate-reports` command to create reports for all trainers with sessions in a given month:

```bash
flask generate-reports --month 5 --year 2025 --email
```

Reports are saved under `reports/` using names like `raport_<id>_5_2025.docx`. When `--email` is supplied each generated file is also sent to the coordinator.

## Running tests

Install pytest and run the test suite with:

```bash
pip install pytest
pytest
```
The tests create a temporary SQLite database and verify route availability, registration, login, access control and helper utilities.

## Invoice Module Files

The invoice functionality is provided by four modules:

- **`ksef_invoice.py`** – FA(3) XML invoice generator and invoice domain model
- **`invoice_pdf.py`** – PDF invoice generator using ReportLab
- **`ksef_client.py`** – KSeF 2.0 client with token authentication, encryption, session handling, and invoice download helpers
- **`invoice_helper.py`** – Helper functions for invoice generation integrated with monthly reports

Generated invoice files (both XML and PDF) are saved to `invoices/YYYY/MM/` directory when invoicing is enabled.
The PDF invoice is automatically attached to the monthly report email sent to the coordinator.
