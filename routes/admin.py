from flask import (
    render_template,
    request,
    redirect,
    url_for,
    flash,
    send_file,
    abort,
    current_app,
)
from flask_login import current_user
from utils.auth import role_required
from model import (
    db,
    Prowadzacy,
    Zajecia,
    Uczestnik,
    Uzytkownik,
    Setting,
    ArchivedProject,
    ArchivedDocument,
)
from archive_service import (
    ArchiveError,
    archive_current_edition,
    archived_file_path,
    current_course_name,
    detail_context,
    edition_start,
    export_tables,
    incomplete_archive_named,
    render_csv,
    render_xlsx,
    parse_cli_date,
    parse_optional_hours,
    reset_current_edition,
    reset_phrase_matches,
    reset_preview,
    trainer_choices,
    upgrade_shareoko_iv,
)
from utils import (
    email_do_koordynatora,
    send_plain_email,
    send_attendance_list,
    validate_signature,
    SignatureValidationError,
    load_db_settings,
    process_signature,
)
from doc_generator import generuj_raport_miesieczny, generuj_liste_obecnosci
from ksef_invoice import warsaw_today
from io import BytesIO
from werkzeug.security import generate_password_hash
from werkzeug.utils import secure_filename
import os
from datetime import datetime
import smtplib
import logging
import json
from . import routes_bp

logger = logging.getLogger(__name__)


@routes_bp.route("/admin")
@role_required("admin")
def admin_dashboard():

    prowadzacy = Prowadzacy.query.all()
    new_users = Uzytkownik.query.filter_by(role="prowadzacy", approved=False).all()

    for p in prowadzacy:
        p.uczestnicy = sorted(p.uczestnicy, key=lambda x: x.imie_nazwisko.lower())

    p_id = request.args.get("p_id", type=int)
    page = request.args.get("page", 1, type=int)
    edit_mode = request.args.get("edit") == "1"
    query = Zajecia.query.order_by(Zajecia.data.desc())
    if p_id:
        query = query.filter_by(prowadzacy_id=p_id)
    pagination = query.paginate(page=page, per_page=10, error_out=False)
    zajecia = pagination.items
    ostatnie = {}
    for p in prowadzacy:
        ostatnie_zajecia = (
            Zajecia.query.filter_by(prowadzacy_id=p.id)
            .order_by(Zajecia.data.desc())
            .first()
        )
        if ostatnie_zajecia:
            ostatnie[p.id] = ostatnie_zajecia.data

    # Project hours tracking
    project_total = float(os.getenv("PROJECT_TOTAL_HOURS", "0") or "0")
    project_start = os.getenv("PROJECT_START_DATE", "")
    used_hours_query = db.session.query(db.func.coalesce(db.func.sum(Zajecia.czas_trwania), 0))
    if project_start:
        try:
            start_dt = datetime.strptime(project_start, "%Y-%m-%d")
            used_hours_query = used_hours_query.filter(Zajecia.data >= start_dt)
        except ValueError:
            pass
    used_hours = float(used_hours_query.scalar())
    remaining_hours = max(project_total - used_hours, 0)

    return render_template(
        "admin.html",
        prowadzacy=prowadzacy,
        zajecia=zajecia,
        pagination=pagination,
        ostatnie=ostatnie,
        new_users=new_users,
        selected_p_id=p_id,
        edit_mode=edit_mode,
        project_total_hours=project_total,
        project_used_hours=used_hours,
        project_remaining_hours=remaining_hours,
    )


@routes_bp.route("/admin/settings", methods=["GET", "POST"])
@role_required("admin")
def admin_settings():

    def _template_info():
        """Return dict with szablon/rejestr file info for the template."""
        info = {}
        for name in ("szablon", "rejestr"):
            path = f"{name}.docx"
            exists = os.path.exists(path)
            info[f"{name}_exists"] = exists
            if exists:
                size = os.path.getsize(path)
                if size >= 1_048_576:
                    info[f"{name}_size"] = f"{size / 1_048_576:.1f} MB"
                elif size >= 1024:
                    info[f"{name}_size"] = f"{size / 1024:.0f} KB"
                else:
                    info[f"{name}_size"] = f"{size} B"
            else:
                info[f"{name}_size"] = ""
        return info

    keys = [
        "course_name",
        "project_total_hours",
        "project_hourly_rate",
        "project_start_date",
        "smtp_host",
        "smtp_port",
        "email_recipient",
        "max_signature_size",
        "remove_signature_bg",
        "email_sender_name",
        "email_use_trainer_name",
        "email_login",
        "email_password",
        "email_footer",
        "email_list_subject",
        "email_list_body",
        "email_report_subject",
        "email_report_body",
        "registration_email_subject",
        "registration_email_body",
        "reg_email_subject",
        "reg_email_body",
        "reset_email_subject",
        "reset_email_body",
        "table_admin_new_users_widths",
        "table_admin_trainers_widths",
        "table_admin_sessions_widths",
        "table_admin_stats_widths",
        "table_panel_history_widths",
        "table_panel_profile_data_widths",
        "table_panel_participants_widths",
        "table_panel_monthly_reports_widths",
        # KSeF and Invoice settings
        "ksef_enabled",
        "ksef_environment",
        "ksef_nip",
        "ksef_token",
        "ksef_token_demo",
        "ksef_token_test",
        "ksef_token_production",
        "invoice_issuer_name",
        "invoice_issuer_nip",
        "invoice_issuer_address",
        "invoice_issuer_postal",
        "invoice_issuer_city",
        "invoice_issuer_country",
        "invoice_issuer_email",
        "invoice_issuer_phone",
        "invoice_issuer_bank_account",
        "invoice_issuer_bank_name",
        "invoice_recipient_name",
        "invoice_recipient_nip",
        "invoice_recipient_address",
        "invoice_recipient_postal",
        "invoice_recipient_city",
        "invoice_recipient_country",
        "invoice_service_name",
        "invoice_hourly_rate",
        "invoice_currency",
        "invoice_vat_rate",
        "invoice_vat_exemption_reason",
        "invoice_pkwiu",
        "invoice_payment_deadline_days",
        "invoice_payment_method",
        "invoice_payment_description",
        "invoice_issue_place",
        "invoice_number_prefix",
        "invoice_number_counter",
        "invoice_number_template",
    ]

    if request.method == "POST":
        for key in keys:
            if key in ("remove_signature_bg", "email_use_trainer_name", "ksef_enabled"):
                val = "1" if request.form.get(key) else "0"
            else:
                val = request.form.get(key)
            if val is None:
                continue
            setting = db.session.get(Setting, key)
            if setting:
                setting.value = val
            else:
                db.session.add(Setting(key=key, value=val))
            os.environ[key.upper()] = val

        widths: dict[str, dict[str, float]] = {}
        for form_key, form_val in request.form.items():
            if not form_key.startswith("width_"):
                continue
            rest = form_key[len("width_") :]
            table, column = rest.rsplit("_", 1)
            try:
                num = float(form_val)
            except (TypeError, ValueError):
                continue
            widths.setdefault(table, {})[column] = num

        invalid = []
        for table, cols in widths.items():
            total = sum(cols.values())
            if abs(total - 100.0) > 0.1:
                invalid.append(table)

        if invalid:
            for table in invalid:
                flash(
                    f"Suma szerokości w tabeli {table.replace('_', ' ')} musi wynosić 100%",
                    "danger",
                )

            values = {}
            for key in keys:
                setting = db.session.get(Setting, key)
                values[key] = os.getenv(key.upper(), setting.value if setting else "")
                if key in ("remove_signature_bg", "email_use_trainer_name", "ksef_enabled"):
                    if request.form.get(key) is not None:
                        values[key] = "1"
                elif key in request.form:
                    values[key] = request.form.get(key)

            admin_user = Uzytkownik.query.filter_by(role="admin").first()
            admin_login = request.form.get(
                "admin_login", admin_user.login if admin_user else ""
            )
            return render_template(
                "settings.html", values=values, widths=widths, admin_login=admin_login,
                **_template_info()
            )

        for key in keys:
            if key in ("remove_signature_bg", "email_use_trainer_name", "ksef_enabled"):
                val = "1" if request.form.get(key) else "0"
            else:
                val = request.form.get(key)
            if val is None:
                continue
            setting = db.session.get(Setting, key)
            if setting:
                setting.value = val
            else:
                db.session.add(Setting(key=key, value=val))
            os.environ[key.upper()] = val

        for table, cols in widths.items():
            parts = [f"{col}={num}" for col, num in cols.items()]
            val = ",".join(parts)
            key = f"table_{table}_widths"
            setting = db.session.get(Setting, key)
            if setting:
                setting.value = val
            else:
                db.session.add(Setting(key=key, value=val))
            os.environ[key.upper()] = val

        # Handle document template uploads
        for field, filename in [("szablon_docx", "szablon.docx"), ("rejestr_docx", "rejestr.docx")]:
            uploaded = request.files.get(field)
            if uploaded and uploaded.filename:
                orig = secure_filename(uploaded.filename)
                if not orig.lower().endswith(".docx"):
                    flash(f"Plik {orig} nie jest plikiem .docx", "danger")
                    continue
                uploaded.save(filename)

        admin_login = request.form.get("admin_login")
        admin_password = request.form.get("admin_password")
        admin_user = Uzytkownik.query.filter_by(role="admin").first()
        if admin_user:
            if admin_login and admin_login != admin_user.login:
                admin_user.login = admin_login
            if admin_password:
                admin_user.haslo_hash = generate_password_hash(admin_password)
        db.session.commit()
        load_db_settings(current_app)
        flash("Ustawienia zostały zapisane", "success")
        return redirect(url_for("routes.admin_settings"))

    values = {}
    for key in keys:
        setting = db.session.get(Setting, key)
        values[key] = os.getenv(key.upper(), setting.value if setting else "")

    widths: dict[str, dict[str, float]] = {}
    for key, val in values.items():
        if not key.startswith("table_") or not key.endswith("_widths"):
            continue
        table = key[len("table_") : -len("_widths")]
        cols: dict[str, float] = {}
        for item in (val or "").split(","):
            if not item:
                continue
            if "=" in item:
                col, num_str = item.split("=", 1)
                try:
                    cols[col] = float(num_str)
                except ValueError:
                    continue
        if cols:
            widths[table] = cols

    admin_user = Uzytkownik.query.filter_by(role="admin").first()
    admin_login = admin_user.login if admin_user else ""
    return render_template(
        "settings.html", values=values, widths=widths, admin_login=admin_login,
        **_template_info()
    )


@routes_bp.route("/usun_zajecie/<int:id>", methods=["POST"])
@role_required("admin")
def usun_zajecie(id):

    zaj = db.session.get(Zajecia, id)
    if not zaj:
        abort(404)

    db.session.delete(zaj)
    db.session.commit()
    flash("Zajęcia zostały usunięte", "info")
    return redirect(url_for("routes.admin_dashboard"))


@routes_bp.route("/raport/<int:prowadzacy_id>", methods=["GET"])
@role_required("admin")
def raport(prowadzacy_id):

    prow = db.session.get(Prowadzacy, prowadzacy_id)
    if not prow:
        abort(404)

    ostatnie = (
        Zajecia.query.filter_by(prowadzacy_id=prowadzacy_id)
        .order_by(Zajecia.data.desc())
        .first()
    )
    if not ostatnie:
        abort(404)

    try:
        miesiac = int(request.args.get("miesiac", ostatnie.data.month))
        rok = int(request.args.get("rok", ostatnie.data.year))
    except (TypeError, ValueError):
        abort(400)
    if not 1 <= miesiac <= 12 or rok < 2000:
        abort(400)
    wyslij = request.args.get("wyslij") == "1"
    generation_day = warsaw_today()

    wszystkie = Zajecia.query.filter_by(prowadzacy_id=prowadzacy_id).all()
    doc = generuj_raport_miesieczny(
        prow, wszystkie, "rejestr.docx", "static", miesiac, rok, generation_day
    )

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)

    if wyslij:
        # Automatyczne generowanie faktury
        invoice_pdf_buffer = None
        from invoice_helper import generate_invoice_for_report
        invoice_success, invoice_msg, invoice_pdf_buffer = generate_invoice_for_report(
            month=miesiac,
            year=rok,
            prowadzacy_id=prow.id,
            trainer_name=f"{prow.imie} {prow.nazwisko}",
            issue_date=generation_day,
        )
        
        if invoice_success:
            flash(invoice_msg, "success")
        else:
            flash(invoice_msg, "warning")
        
        # Wysyłanie emaila z raportem i fakturą
        try:
            email_do_koordynatora(
                buf,
                generation_day.isoformat(),
                typ="raport",
                trainer=prow,
                invoice_pdf_buf=invoice_pdf_buffer,
            )
            flash("Raport został wysłany e-mailem", "success")
            if invoice_pdf_buffer:
                flash("Faktura PDF została dołączona do emaila", "info")
                
        except smtplib.SMTPException:
            logger.exception("Failed to send report email")
            flash("Nie udało się wysłać e-maila", "danger")
        return redirect(url_for("routes.admin_dashboard"))

    return send_file(
        buf,
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        as_attachment=True,
        download_name=f"raport_{miesiac}_{rok}.docx",
    )


@routes_bp.route("/dodaj", methods=["POST"])
@role_required("admin")
def dodaj_prowadzacego():

    id_edit = request.form.get("edit_id")
    imie = request.form.get("nowy_imie")
    nazwisko = request.form.get("nowy_nazwisko")
    numer_umowy = request.form.get("nowy_umowa")
    nazwa_zajec = request.form.get("nazwa_zajec")
    assistant_name = request.form.get("assistant_name", "").strip() or None
    podpis = request.files.get("nowy_podpis")
    assistant_signature = request.files.get("nowy_podpis_asystenta")

    if not imie or not nazwisko:
        flash("Wszystkie pola są wymagane", "danger")
        return redirect(url_for("routes.admin_dashboard"))

    if id_edit:
        prow = db.session.get(Prowadzacy, id_edit)
        if not prow:
            flash("Nie znaleziono prowadącego", "danger")
            return redirect(url_for("routes.admin_dashboard"))
        prow.imie = imie
        prow.nazwisko = nazwisko
        prow.numer_umowy = numer_umowy
        prow.nazwa_zajec = nazwa_zajec
        prow.assistant_name = assistant_name
    else:
        prow = Prowadzacy(
            imie=imie,
            nazwisko=nazwisko,
            numer_umowy=numer_umowy,
            nazwa_zajec=nazwa_zajec,
            assistant_name=assistant_name,
        )
        db.session.add(prow)
        db.session.flush()

    sanitized = None
    assistant_sanitized = None
    if podpis and podpis.filename:
        try:
            sanitized, error = validate_signature(podpis)
        except SignatureValidationError:
            flash("Nie udało się przetworzyć obrazu podpisu", "danger")
            return redirect(url_for("routes.admin_dashboard"))
        if error:
            flash(error, "danger")
            return redirect(url_for("routes.admin_dashboard"))

    if assistant_signature and assistant_signature.filename:
        try:
            assistant_sanitized, error = validate_signature(assistant_signature)
        except SignatureValidationError:
            flash("Nie udało się przetworzyć obrazu podpisu asystenta", "danger")
            return redirect(url_for("routes.admin_dashboard"))
        if error:
            flash(error, "danger")
            return redirect(url_for("routes.admin_dashboard"))

    if podpis and sanitized:
        try:
            filename = process_signature(podpis.stream)
        except Exception:
            flash("Nie udało się przetworzyć obrazu podpisu", "danger")
            return redirect(url_for("routes.admin_dashboard"))
        if prow.podpis_filename:
            old_path = os.path.join("static", prow.podpis_filename)
            try:
                os.remove(old_path)
            except FileNotFoundError:
                logger.warning("Old signature file not found: %s", old_path)
            except Exception:
                logger.exception("Failed to remove old signature file: %s", old_path)
        prow.podpis_filename = filename

    if assistant_signature and assistant_sanitized:
        try:
            assistant_filename = process_signature(assistant_signature.stream)
        except Exception:
            flash("Nie udało się przetworzyć obrazu podpisu asystenta", "danger")
            return redirect(url_for("routes.admin_dashboard"))
        if prow.assistant_signature_filename:
            old_path = os.path.join("static", prow.assistant_signature_filename)
            try:
                os.remove(old_path)
            except FileNotFoundError:
                logger.warning("Old assistant signature file not found: %s", old_path)
            except Exception:
                logger.exception("Failed to remove old assistant signature file: %s", old_path)
        prow.assistant_signature_filename = assistant_filename

    db.session.commit()
    flash("Prowadzący zapisany", "success")
    return redirect(url_for("routes.admin_trainer", id=prow.id))


@routes_bp.route("/usun/<int:id>", methods=["POST"])
@role_required("admin")
def usun_prowadzacego(id):

    prow = db.session.get(Prowadzacy, id)
    if not prow:
        abort(404)

    Uczestnik.query.filter_by(prowadzacy_id=prow.id).delete()
    db.session.delete(prow)
    db.session.commit()

    flash("Prowadzący usunięty", "info")
    return redirect(url_for("routes.admin_dashboard"))


@routes_bp.route("/admin/trainer/<int:id>")
@role_required("admin")
def admin_trainer(id):
    prow = db.session.get(Prowadzacy, id)
    if not prow:
        abort(404)

    uczestnicy = sorted(prow.uczestnicy, key=lambda x: x.imie_nazwisko.lower())
    zajecia = Zajecia.query.filter_by(prowadzacy_id=prow.id).all()
    total_sessions = len(zajecia)
    stats = {}
    for u in uczestnicy:
        present = sum(1 for z in u.zajecia if z.prowadzacy_id == prow.id)
        percent = (present / total_sessions * 100) if total_sessions else 0
        stats[u.id] = {"present": present, "percent": percent}
    edit_mode = request.args.get("edit") == "1"

    return render_template(
        "admin_trainer.html",
        prowadzacy=prow,
        uczestnicy=uczestnicy,
        stats=stats,
        total_sessions=total_sessions,
        edit_mode=edit_mode,
    )


@routes_bp.route("/admin/trainer/<int:id>/add_participant", methods=["POST"])
@role_required("admin")
def admin_add_participant(id):
    prow = db.session.get(Prowadzacy, id)
    if not prow:
        abort(404)

    name = request.form.get("new_participant", "").strip()
    if name:
        prow.uczestnicy.append(Uczestnik(imie_nazwisko=name))
        db.session.commit()
        flash("Uczestnik dodany", "success")
    else:
        flash("Brak nazwy uczestnika", "danger")
    edit = request.args.get("edit") == "1"
    return redirect(url_for("routes.admin_trainer", id=id, edit="1" if edit else None))


@routes_bp.route("/admin/participant/<int:id>/rename", methods=["POST"])
@role_required("admin")
def admin_rename_participant(id):
    uczestnik = db.session.get(Uczestnik, id)
    if not uczestnik:
        abort(404)

    new_name = request.form.get("new_name", "").strip()
    if new_name:
        uczestnik.imie_nazwisko = new_name
        db.session.commit()
        flash("Uczestnik zaktualizowany", "success")
    else:
        flash("Brak nazwy uczestnika", "danger")
    edit = request.args.get("edit") == "1"
    return redirect(url_for("routes.admin_trainer", id=uczestnik.prowadzacy_id, edit="1" if edit else None))


@routes_bp.route("/admin/participant/<int:id>/delete", methods=["POST"])
@role_required("admin")
def admin_delete_participant(id):
    uczestnik = db.session.get(Uczestnik, id)
    if not uczestnik:
        abort(404)
    pid = uczestnik.prowadzacy_id
    db.session.delete(uczestnik)
    db.session.commit()
    flash("Uczestnik usunięty", "info")
    edit = request.args.get("edit") == "1"
    return redirect(url_for("routes.admin_trainer", id=pid, edit="1" if edit else None))


@routes_bp.route("/approve_user/<int:id>", methods=["POST", "GET"])
@role_required("admin")
def approve_user(id):

    user = db.session.get(Uzytkownik, id)
    if not user:
        flash("Nie znaleziono użytkownika", "danger")
        return redirect(url_for("routes.admin_dashboard"))

    user.approved = True
    db.session.commit()

    try:
        send_plain_email(
            user.login,
            "REG_EMAIL_SUBJECT",
            "REG_EMAIL_BODY",
            f"Aktywacja konta w {os.getenv('COURSE_NAME', 'ShareOKO')}",
            "Twoje konto zostało zatwierdzone i jest już aktywne.",
        )
    except smtplib.SMTPException:
        logger.exception("Failed to send activation email")
        flash("Nie udało się wysłać e-maila do użytkownika", "danger")

    flash("Użytkownik zatwierdzony", "success")
    return redirect(url_for("routes.admin_dashboard"))


@routes_bp.route("/edytuj_zajecie/<int:id>", methods=["GET", "POST"])
@role_required("admin")
def edytuj_zajecie(id):

    zaj = db.session.get(Zajecia, id)
    if not zaj:
        abort(404)

    prow = zaj.prowadzacy
    uczestnicy = sorted(prow.uczestnicy, key=lambda x: x.imie_nazwisko.lower())

    if request.method == "POST":
        data_str = request.form.get("data")
        czas = request.form.get("czas")
        obecni_ids = request.form.getlist("obecny")

        if not data_str or not czas:
            flash("Brakuje wymaganych danych", "danger")
            return redirect(url_for("routes.edytuj_zajecie", id=id))

        zaj.data = datetime.strptime(data_str, "%Y-%m-%d")
        try:
            zaj.czas_trwania = float(czas.replace(",", "."))
        except ValueError:
            zaj.czas_trwania = 0
        zaj.obecni = Uczestnik.query.filter(Uczestnik.id.in_(obecni_ids)).all()
        db.session.commit()
        flash("Zajęcia zaktualizowane", "success")
        return redirect(url_for("routes.admin_dashboard"))

    obecni_ids = [u.id for u in zaj.obecni]
    czas = str(zaj.czas_trwania).replace(".", ",")
    return render_template(
        "edit_zajecie.html",
        zajecie=zaj,
        uczestnicy=uczestnicy,
        obecni_ids=obecni_ids,
        czas=czas,
        back_url=url_for("routes.admin_dashboard"),
    )


@routes_bp.route("/pobierz_zajecie_admin/<int:id>")
@role_required("admin")
def pobierz_zajecie_admin(id):

    zaj = db.session.get(Zajecia, id)
    if not zaj:
        abort(404)

    prow = zaj.prowadzacy
    obecni = [u.imie_nazwisko for u in zaj.obecni]
    doc = generuj_liste_obecnosci(
        zaj.data.strftime("%Y-%m-%d"),
        str(zaj.czas_trwania).replace(".", ","),
        obecni,
        prow.attendance_trainer_name,
        os.path.join("static", prow.podpis_filename),
        assistant_name=prow.assistant_name,
        assistant_signature_path=os.path.join("static", prow.assistant_signature_filename) if prow.assistant_signature_filename else None,
    )

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    data_str = zaj.data.strftime("%Y-%m-%d")
    return send_file(
        buf,
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        as_attachment=True,
        download_name=f"lista_{data_str}.docx",
    )


@routes_bp.route("/wyslij_zajecie_admin/<int:id>")
@role_required("admin")
def wyslij_zajecie_admin(id):
    """Send the attendance list for the session via e-mail."""

    zaj = db.session.get(Zajecia, id)
    if not zaj:
        abort(404)

    if send_attendance_list(zaj):
        flash("Lista została wysłana e-mailem", "success")
    else:
        flash("Nie udało się wysłać e-maila", "danger")

    return redirect(url_for("routes.admin_dashboard"))


@routes_bp.route("/admin/statystyki/<int:trainer_id>")
@role_required("admin")
def admin_statystyki(trainer_id):
    """Show attendance statistics for the selected trainer."""

    prow = db.session.get(Prowadzacy, trainer_id)
    if not prow:
        abort(404)

    total = Zajecia.query.filter_by(prowadzacy_id=trainer_id).count()
    uczestnicy = sorted(prow.uczestnicy, key=lambda x: x.imie_nazwisko.lower())
    edit_mode = request.args.get("edit") == "1"

    stats = []
    for u in uczestnicy:
        present = sum(1 for z in u.zajecia if z.prowadzacy_id == trainer_id)
        percent = (present / total * 100) if total else 0
        stats.append({"uczestnik": u, "present": present, "percent": percent})

    return render_template(
        "admin_statystyki.html",
        prowadzacy=prow,
        stats=stats,
        total_sessions=total,
        edit_mode=edit_mode,
    )


@routes_bp.route("/admin/archiwum")
@role_required("admin")
def admin_archiwum():
    """List archived editions and the separate live-data reset."""
    projects = ArchivedProject.query.order_by(ArchivedProject.archived_at.desc()).all()
    return render_template(
        "admin_archiwum.html",
        projects=projects,
        reset_info=reset_preview(),
    )


@routes_bp.route("/admin/archiwum/nowy", methods=["GET", "POST"])
@role_required("admin")
def admin_archive_new():
    """Archive the edition, then clear it and prepare the next one."""
    if request.method == "POST":
        if request.form.get("confirm_archive") != "1":
            flash("Zaznacz potwierdzenie. Bez niego nic nie zostanie usunięte.", "danger")
            return redirect(url_for("routes.admin_archive_new"))
        selected = {int(value) for value in request.form.getlist("include_trainer") if value.isdigit()}
        excluded = {
            trainer.id
            for trainer in Prowadzacy.query.all()
            if trainer.id not in selected
        }
        try:
            new_start_raw = (request.form.get("new_start_date") or "").strip()
            result = archive_current_edition(
                name=(request.form.get("name") or "").strip() or None,
                exclude_trainer_ids=excluded,
                include_test_trainers=True,
                exclude_test_participants=request.form.get("exclude_test_participants") == "1",
                new_name=(request.form.get("new_name") or "").strip() or None,
                new_start=parse_cli_date(new_start_raw) if new_start_raw else None,
                new_total_hours=parse_optional_hours(request.form.get("new_total_hours")),
            )
        except ArchiveError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("routes.admin_archive_new"))
        flash(
            f"Zarchiwizowano {result.name}: {result.sessions_added} zajęć, "
            f"{result.participants_added} uczestników, {result.documents_added} plików. "
            f"Usunięto {result.sessions_removed} zajęć, {result.participants_removed} uczestników "
            f"i {result.attendance_removed} obecności. Prowadzący i archiwum zostały.",
            "success",
        )
        return redirect(url_for("routes.admin_archiwum_detail", project_id=result.project_id))

    course_name = current_course_name()
    hours_row = db.session.get(Setting, "project_total_hours")
    total_hours = ""
    if hours_row is not None and hours_row.value:
        total_hours = hours_row.value
    elif os.getenv("PROJECT_TOTAL_HOURS"):
        total_hours = os.environ["PROJECT_TOTAL_HOURS"]
    return render_template(
        "admin_archiwum_nowy.html",
        trainers=trainer_choices(),
        course_name=course_name,
        start=edition_start(),
        incomplete=incomplete_archive_named(course_name),
        reset_info=reset_preview(),
        total_hours=total_hours,
    )


@routes_bp.route("/admin/archiwum/reset", methods=["POST"])
@role_required("admin")
def admin_archive_reset():
    """Clear the live edition only after a separate, explicit confirmation."""
    if request.form.get("confirm_reset") != "1" or not reset_phrase_matches(
        request.form.get("confirm_phrase", "")
    ):
        flash(
            "Reset anulowany. Wpisz dokładną nazwę bieżącej edycji i zaznacz potwierdzenie.",
            "danger",
        )
        return redirect(url_for("routes.admin_archiwum"))
    result = reset_current_edition()
    flash(
        f"Usunięto {result.sessions_deleted} zajęć, {result.participants_deleted} uczestników "
        f"i {result.attendance_deleted} wpisów obecności. Prowadzący i archiwum zostały.",
        "success",
    )
    return redirect(url_for("routes.admin_archiwum"))


@routes_bp.route("/admin/archiwum/<int:project_id>")
@role_required("admin")
def admin_archiwum_detail(project_id):
    project = db.session.get(ArchivedProject, project_id)
    if project is None:
        abort(404)
    return render_template("admin_archiwum_szczegoly.html", **detail_context(project))


@routes_bp.route("/admin/archiwum/<int:project_id>/uzupelnij", methods=["POST"])
@role_required("admin")
def admin_archiwum_upgrade(project_id):
    """Fill a stats-only ShareOKO IV row from the live edition. Idempotent."""
    if request.form.get("confirm_upgrade") != "1":
        flash("Zaznacz potwierdzenie uzupełnienia archiwum.", "danger")
        return redirect(url_for("routes.admin_archiwum_detail", project_id=project_id))
    then_reset = request.form.get("then_reset") == "1"
    if then_reset and request.form.get("confirm_clear") != "1":
        flash("Zaznacz potwierdzenie czyszczenia edycji. Nic nie zostało usunięte.", "danger")
        return redirect(url_for("routes.admin_archiwum_detail", project_id=project_id))
    try:
        new_start_raw = (request.form.get("new_start_date") or "").strip()
        result = upgrade_shareoko_iv(
            project_id=project_id,
            then_reset=then_reset,
            new_name=(request.form.get("new_name") or "").strip() or None,
            new_start=parse_cli_date(new_start_raw) if new_start_raw else None,
            new_total_hours=parse_optional_hours(request.form.get("new_total_hours")),
        )
    except ArchiveError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("routes.admin_archiwum_detail", project_id=project_id))
    if then_reset:
        flash(
            f"Uzupełniono {result.name} i wyczyszczono edycję: "
            f"usunięto {result.sessions_removed} zajęć i {result.participants_removed} uczestników.",
            "success",
        )
    else:
        flash(
            f"Uzupełniono {result.name}: +{result.sessions_added} zajęć, "
            f"+{result.participants_added} uczestników, +{result.attendance_added} obecności, "
            f"+{result.documents_added} plików. Dane na żywo zostały.",
            "success",
        )
    return redirect(url_for("routes.admin_archiwum_detail", project_id=project_id))


@routes_bp.route("/admin/archiwum/<int:project_id>/plik/<int:document_id>")
@role_required("admin")
def admin_archiwum_file(project_id, document_id):
    document = db.session.get(ArchivedDocument, document_id)
    if document is None or document.project_id != project_id:
        abort(404)
    path = archived_file_path(document)
    if path is None or not path.is_file():
        abort(404)
    return send_file(path, as_attachment=True, download_name=path.name)


@routes_bp.route("/admin/archiwum/<int:project_id>/eksport.csv")
@role_required("admin")
def admin_archiwum_csv(project_id):
    project = db.session.get(ArchivedProject, project_id)
    if project is None:
        abort(404)
    tables = export_tables(project)
    kind = request.args.get("tabela", "uczestnicy")
    if kind not in tables:
        abort(404)
    return send_file(
        BytesIO(render_csv(tables[kind])),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"{project.name}_{kind}.csv",
    )


@routes_bp.route("/admin/archiwum/<int:project_id>/eksport.xlsx")
@role_required("admin")
def admin_archiwum_xlsx(project_id):
    project = db.session.get(ArchivedProject, project_id)
    if project is None:
        abort(404)
    tables = export_tables(project)
    payload = render_xlsx(
        [
            ("Uczestnicy", tables["uczestnicy"]),
            ("Zajecia", tables["zajecia"]),
            ("Obecnosci", tables["obecnosci"]),
        ]
    )
    return send_file(
        BytesIO(payload),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"{project.name}.xlsx",
    )


@routes_bp.route("/admin/trainer/<int:id>/update_inline", methods=["POST"])
@role_required("admin")
def admin_update_trainer_inline(id):
    """Inline update of trainer fields from the dashboard."""
    prow = db.session.get(Prowadzacy, id)
    if not prow:
        abort(404)
    prow.imie = request.form.get("imie", prow.imie)
    prow.nazwisko = request.form.get("nazwisko", prow.nazwisko)
    prow.numer_umowy = request.form.get("numer_umowy", prow.numer_umowy)
    prow.nazwa_zajec = request.form.get("nazwa_zajec", prow.nazwa_zajec)
    if "assistant_name" in request.form:
        prow.assistant_name = request.form.get("assistant_name", "").strip() or None
    db.session.commit()
    flash("Prowadzący zaktualizowany", "success")
    return redirect(url_for("routes.admin_dashboard", edit=1))


@routes_bp.route("/admin/session/<int:id>/update_inline", methods=["POST"])
@role_required("admin")
def admin_update_session_inline(id):
    """Inline update of session fields from the dashboard."""
    zaj = db.session.get(Zajecia, id)
    if not zaj:
        abort(404)
    data_str = request.form.get("data")
    czas = request.form.get("czas")
    if data_str:
        try:
            zaj.data = datetime.strptime(data_str, "%Y-%m-%d")
        except ValueError:
            pass
    if czas:
        try:
            zaj.czas_trwania = float(czas.replace(",", "."))
        except ValueError:
            pass
    db.session.commit()
    flash("Zajęcia zaktualizowane", "success")
    return redirect(url_for("routes.admin_dashboard", edit=1))
