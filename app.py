from flask import Flask, jsonify, render_template
from flask_migrate import Migrate
from flask_login import LoginManager, current_user
from flask_wtf import CSRFProtect
from dotenv import load_dotenv
from contextlib import contextmanager
import logging
import os
from model import db, Uzytkownik, Prowadzacy, Zajecia
from utils import (
    load_db_settings,
    purge_expired_tokens,
    email_do_koordynatora,
    month_name,
)
from doc_generator import generuj_raport_miesieczny
from ksef_invoice import warsaw_today
from io import BytesIO
import smtplib
import click

logger = logging.getLogger(__name__)

load_dotenv()

migrate = Migrate()
login_manager = LoginManager()
login_manager.login_view = "routes.login"  # Redirect to login page when unauthorized
csrf = CSRFProtect()


def inject_is_admin():
    """Expose an ``is_admin`` flag to all templates."""
    return {"is_admin": current_user.is_authenticated and current_user.role == "admin"}


def inject_table_widths():
    from utils import TABLE_COLUMN_WIDTHS
    return {"table_widths": TABLE_COLUMN_WIDTHS}


def inject_course_name():
    """Expose the configurable project name to all templates."""
    return {"course_name": os.getenv("COURSE_NAME", "ShareOKO")}


@contextmanager
def temporary_env_var(name: str, value: str | None):
    previous = os.environ.get(name)
    if value is None:
        yield
        return
    os.environ[name] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


def create_app():
    logging.basicConfig(level=logging.INFO)
    app = Flask(__name__)
    default_database_url = f"sqlite:///{os.path.join(app.instance_path, 'obecnosc.db')}"

    # Konfiguracja aplikacji
    secret_key = os.getenv("SECRET_KEY")
    if not secret_key:
        raise RuntimeError("SECRET_KEY environment variable must be set")
    app.config["SECRET_KEY"] = secret_key
    app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv(
        "DATABASE_URL", default_database_url
    )
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

    # Inicjalizacja rozszerzeń
    db.init_app(app)
    migrate.init_app(app, db)
    load_db_settings(app)

    smtp_host = os.getenv("SMTP_HOST")
    smtp_port = os.getenv("SMTP_PORT")
    email_login = os.getenv("EMAIL_LOGIN")
    email_password = os.getenv("EMAIL_PASSWORD")

    try:
        int(smtp_port or "")
    except ValueError:
        logger.error("Invalid SMTP_PORT: %s", smtp_port)
        raise RuntimeError("Invalid SMTP_PORT")

    missing = [
        v
        for v, val in {
            "SMTP_HOST": smtp_host,
            "SMTP_PORT": smtp_port,
            "EMAIL_LOGIN": email_login,
            "EMAIL_PASSWORD": email_password,
        }.items()
        if not val
    ]
    if missing:
        logger.error("Missing mail configuration: %s", ", ".join(missing))
        raise RuntimeError("Incomplete mail configuration")

    # Ensure required document templates are available
    from doc_generator import ensure_template_exists

    for template in ("szablon.docx", "rejestr.docx"):
        ensure_template_exists(template)

    login_manager.init_app(app)
    csrf.init_app(app)

    # Rejestracja blueprintów
    from routes import routes_bp

    app.register_blueprint(routes_bp)

    app.context_processor(inject_is_admin)
    app.context_processor(inject_table_widths)
    app.context_processor(inject_course_name)
    app.add_template_filter(month_name, "month_name")

    @app.get("/healthz")
    def healthz():
        return jsonify({"status": "ok"})

    @app.cli.command("purge-tokens")
    def purge_tokens_command() -> None:
        """Remove expired password reset tokens."""
        purge_expired_tokens()
        click.echo("Expired tokens removed")

    @app.cli.command("generate-reports")
    @click.option("--month", required=True, type=int, help="Month number (1-12)")
    @click.option("--year", required=True, type=int, help="Full year")
    @click.option("--email", is_flag=True, help="Send reports via e-mail")
    def generate_reports_command(month: int, year: int, email: bool) -> None:
        """Generate monthly reports for all trainers."""
        if not 1 <= month <= 12 or year < 2000:
            raise click.BadParameter("Invalid month or year")

        reports_dir = os.path.join("reports")
        os.makedirs(reports_dir, exist_ok=True)
        generation_day = warsaw_today()

        with app.app_context():
            trainers = (
                db.session.query(Prowadzacy)
                .join(Zajecia)
                .filter(
                    db.extract("month", Zajecia.data) == month,
                    db.extract("year", Zajecia.data) == year,
                )
                .distinct()
                .all()
            )

            for trainer in trainers:
                sessions = Zajecia.query.filter_by(prowadzacy_id=trainer.id).all()
                doc = generuj_raport_miesieczny(
                    trainer, sessions, "rejestr.docx", "static", month, year, generation_day
                )

                filename = f"raport_{trainer.id}_{month}_{year}.docx"
                path = os.path.join(reports_dir, filename)
                doc.save(path)
                click.echo(f"Saved {path}")

                if email:
                    buf = BytesIO()
                    doc.save(buf)
                    buf.seek(0)

                    # Automatyczne generowanie faktury
                    invoice_pdf_buffer = None
                    from invoice_helper import generate_invoice_for_report
                    invoice_success, invoice_msg, invoice_pdf_buffer = generate_invoice_for_report(
                        month=month,
                        year=year,
                        prowadzacy_id=trainer.id,
                        trainer_name=f"{trainer.imie} {trainer.nazwisko}",
                        issue_date=generation_day,
                    )

                    if invoice_success:
                        click.echo(f"Invoice: {invoice_msg}")
                    else:
                        click.echo(f"Invoice error: {invoice_msg}", err=True)

                    # Wysyłanie emaila z raportem i fakturą
                    try:
                        email_do_koordynatora(
                            buf,
                            generation_day.isoformat(),
                            typ="raport",
                            trainer=trainer,
                            invoice_pdf_buf=invoice_pdf_buffer,
                        )
                        click.echo(f"Sent {filename}")
                        if invoice_pdf_buffer:
                            click.echo("Invoice PDF attached to email")

                    except smtplib.SMTPException:
                        logger.exception("Failed to send report e-mail")
                        click.echo(f"Failed to send e-mail for {filename}", err=True)

    @app.cli.command("issue-invoice")
    @click.option("--month", required=True, type=int, help="Month number (1-12)")
    @click.option("--year", required=True, type=int, help="Full year")
    @click.option("--trainer-id", required=True, type=int, help="Trainer ID")
    @click.option(
        "--issue-date",
        required=True,
        type=click.DateTime(formats=["%Y-%m-%d"]),
        help="Issue and sale date YYYY-MM-DD (Europe/Warsaw). Must not be in the future.",
    )
    def issue_invoice_command(month: int, year: int, trainer_id: int, issue_date) -> None:
        """Create and, when KSeF is enabled, send one invoice with an explicit date.

        Does not send the monthly report. Use this to backdate a single invoice
        after a rejected send. The XML creation time stays the moment of the call.
        """
        if not 1 <= month <= 12 or year < 2000:
            raise click.BadParameter("Invalid month or year")

        with app.app_context():
            trainer = db.session.get(Prowadzacy, trainer_id)
            if trainer is None:
                raise click.BadParameter(f"Trainer {trainer_id} not found")

            from invoice_helper import generate_and_send_invoice

            success, result, error, _pdf = generate_and_send_invoice(
                prowadzacy_id=trainer.id,
                month=month,
                year=year,
                trainer_name=f"{trainer.imie} {trainer.nazwisko}",
                issue_date=issue_date.date(),
            )
            if not success:
                raise click.ClickException(error or "Nie udało się wystawić faktury")
            click.echo(result or "Faktura wystawiona")

    @app.cli.command("send-demo-invoice")
    @click.option("--month", required=True, type=int, help="Month number (1-12)")
    @click.option("--year", required=True, type=int, help="Full year")
    @click.option("--trainer-id", required=True, type=int, help="Trainer ID")
    @click.option("--email-to", type=str, help="Override EMAIL_RECIPIENT for this run")
    def send_demo_invoice_command(month: int, year: int, trainer_id: int, email_to: str | None) -> None:
        """Generate report, invoice PDF and run KSeF demo flow for one trainer."""
        if not 1 <= month <= 12 or year < 2000:
            raise click.BadParameter("Invalid month or year")

        generation_day = warsaw_today()
        with app.app_context():
            trainer = db.session.get(Prowadzacy, trainer_id)
            if trainer is None:
                raise click.BadParameter(f"Trainer {trainer_id} not found")

            sessions = Zajecia.query.filter_by(prowadzacy_id=trainer.id).all()
            doc = generuj_raport_miesieczny(
                trainer,
                sessions,
                "rejestr.docx",
                "static",
                month,
                year,
                generation_day,
            )

            report_buffer = BytesIO()
            doc.save(report_buffer)
            report_buffer.seek(0)

            from invoice_helper import generate_invoice_for_report

            invoice_success, invoice_message, invoice_pdf_buffer = generate_invoice_for_report(
                month=month,
                year=year,
                prowadzacy_id=trainer.id,
                trainer_name=f"{trainer.imie} {trainer.nazwisko}",
                issue_date=generation_day,
            )

            if not invoice_success:
                raise click.ClickException(invoice_message)

            click.echo(invoice_message)

            with temporary_env_var("EMAIL_RECIPIENT", email_to):
                try:
                    email_do_koordynatora(
                        report_buffer,
                        generation_day.isoformat(),
                        typ="raport",
                        trainer=trainer,
                        invoice_pdf_buf=invoice_pdf_buffer,
                    )
                except smtplib.SMTPException as error:
                    logger.exception("Failed to send demo invoice e-mail")
                    raise click.ClickException(str(error)) from error

            if email_to:
                click.echo(f"Email sent to {email_to}")
            else:
                click.echo("Email sent to configured coordinator address")

    @app.cli.command("archive-edition")
    @click.option("--yes", is_flag=True, help="Required. Archives, then deletes the live edition.")
    @click.option("--name", default=None, help="Archive name. Defaults to the current course name.")
    @click.option("--new-name", default=None, help="Name of the next edition. Empty clears it.")
    @click.option("--new-start-date", default=None, help="Start of the next edition (YYYY-MM-DD). Empty clears it.")
    @click.option("--new-total-hours", default=None, help="Hour limit for the next edition. Empty keeps the current limit.")
    @click.option(
        "--include-test-accounts",
        is_flag=True,
        help="Keep unapproved trainers and participants with random-letter names.",
    )
    @click.option(
        "--exclude-trainer",
        "exclude_trainers",
        multiple=True,
        type=int,
        help="Trainer id to leave out of the snapshot. Their edition sessions are still deleted.",
    )
    def archive_edition_command(yes, name, new_name, new_start_date, new_total_hours, include_test_accounts, exclude_trainers):
        """Snapshot the edition, verify it, then clear live data and open the next one."""
        if not yes:
            raise click.ClickException(
                "Refusing to archive. This copies the edition, then deletes its "
                "participants, attendance and sessions. Trainers, users, the invoice "
                "counter, KSeF settings and the archive stay. Re-run with --yes."
            )
        from archive_service import (
            ArchiveError,
            archive_current_edition,
            parse_cli_date,
            parse_optional_hours,
        )

        try:
            result = archive_current_edition(
                name=name,
                exclude_trainer_ids=set(exclude_trainers),
                include_test_trainers=include_test_accounts,
                exclude_test_participants=not include_test_accounts,
                new_name=new_name,
                new_start=parse_cli_date(new_start_date),
                new_total_hours=parse_optional_hours(new_total_hours),
            )
        except ArchiveError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(
            f"Archived {result.name} as id {result.project_id}: "
            f"{result.sessions_added} sessions, {result.participants_added} participants, "
            f"{result.attendance_added} attendance rows, {result.documents_added} documents. "
            f"Removed {result.sessions_removed} live sessions, "
            f"{result.participants_removed} participants and "
            f"{result.attendance_removed} attendance rows. "
            "Trainers, users and the archive were kept."
        )

    @app.cli.command("upgrade-shareoko-iv")
    @click.option("--project-id", default=2, show_default=True, type=int)
    @click.option(
        "--start-date",
        default=None,
        help="Edition start (YYYY-MM-DD). Default: stored date, setting, or 2026-04-18.",
    )
    @click.option(
        "--include-test-accounts",
        is_flag=True,
        help="Also copy unapproved random-letter trainers and participants.",
    )
    @click.option(
        "--exclude-trainer",
        "exclude_trainers",
        multiple=True,
        type=int,
        help="Trainer id to leave out.",
    )
    @click.option(
        "--then-reset",
        is_flag=True,
        help="After a verified snapshot, clear the live edition and reset its settings.",
    )
    @click.option("--new-name", default=None, help="Next edition name, used with --then-reset.")
    @click.option("--new-start-date", default=None, help="Next edition start (YYYY-MM-DD), used with --then-reset.")
    @click.option("--new-total-hours", default=None, help="Next hour limit, used with --then-reset. Empty keeps the current limit.")
    def upgrade_shareoko_iv_command(
        project_id,
        start_date,
        include_test_accounts,
        exclude_trainers,
        then_reset,
        new_name,
        new_start_date,
        new_total_hours,
    ):
        """Fill the ShareOKO IV stats archive from live data. Idempotent."""
        from archive_service import (
            ArchiveError,
            parse_cli_date,
            parse_optional_hours,
            upgrade_shareoko_iv,
        )

        try:
            result = upgrade_shareoko_iv(
                project_id=project_id,
                start=parse_cli_date(start_date),
                include_test_trainers=include_test_accounts,
                exclude_test_participants=not include_test_accounts,
                exclude_trainer_ids=set(exclude_trainers),
                then_reset=then_reset,
                new_name=new_name,
                new_start=parse_cli_date(new_start_date),
                new_total_hours=parse_optional_hours(new_total_hours),
            )
        except ArchiveError as exc:
            raise click.ClickException(str(exc)) from exc
        message = (
            f"Upgraded {result.name} id {result.project_id}: "
            f"+{result.sessions_added} sessions, +{result.participants_added} participants, "
            f"+{result.attendance_added} attendance, +{result.documents_added} documents. "
            "Existing summary stats were kept."
        )
        if then_reset:
            message += (
                f" Removed {result.sessions_removed} live sessions, "
                f"{result.participants_removed} participants and "
                f"{result.attendance_removed} attendance rows."
            )
        else:
            message += " Live data was not deleted."
        click.echo(message)

    @app.cli.command("reset-edition")
    @click.option(
        "--yes",
        is_flag=True,
        help="Required. Deletes live attendance, edition sessions and participants.",
    )
    def reset_edition_command(yes):
        """Clear the live edition without archiving it. Settings stay."""
        if not yes:
            raise click.ClickException(
                "Refusing to reset the live edition. This deletes attendance, "
                "sessions from project_start_date onward, and participants. "
                "Archive rows are kept. Re-run with --yes."
            )
        from archive_service import reset_current_edition

        result = reset_current_edition()
        click.echo(
            f"Removed {result.sessions_deleted} sessions, "
            f"{result.participants_deleted} participants, "
            f"{result.attendance_deleted} attendance rows. "
            "Trainers, users and the archive were not touched."
        )

    @app.errorhandler(403)
    def forbidden(_):
        return render_template("403.html"), 403

    @app.errorhandler(404)
    def not_found(_):
        return render_template("404.html"), 404

    return app


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(Uzytkownik, int(user_id))


if __name__ == "__main__":
    app = create_app()
    app.run(host="0.0.0.0", port=5000)
