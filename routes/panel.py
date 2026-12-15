from flask import render_template, redirect, url_for, flash, send_file, request, abort
from flask_login import current_user
from utils.auth import role_required
from io import BytesIO
from model import db, Uczestnik, Zajecia
from doc_generator import generuj_liste_obecnosci, generuj_raport_miesieczny
from datetime import datetime
from ksef_invoice import warsaw_today
from . import routes_bp
import os
import smtplib
import logging
from utils import (
    validate_signature,
    SignatureValidationError,
    process_signature,
    email_do_koordynatora,
    send_attendance_list,
    get_current_edition_sessions_query,
    get_participant_stats,
    get_monthly_summary,
)

logger = logging.getLogger(__name__)


@routes_bp.route("/panel")
@role_required("prowadzacy")
def panel():

    prow = current_user.prowadzacy
    if not prow:
        abort(404)

    uczestnicy, all_zajecia, stats, total_sessions = get_participant_stats(prow)
    edit_mode = request.args.get("edit") == "1"
    edit_profile = request.args.get("edit_profile") == "1"
    page = request.args.get("page", 1, type=int)
    pagination = (
        get_current_edition_sessions_query(prow.id)
        .order_by(Zajecia.data.desc())
        .paginate(page=page, per_page=10, error_out=False)
    )
    zajecia = pagination.items
    ostatnie = all_zajecia[0] if all_zajecia else None
    domyslny_czas = (
        str(prow.domyslny_czas).replace(".", ",").rstrip("0").rstrip(",")
        if prow.domyslny_czas is not None
        else ""
    )
    podsumowanie = get_monthly_summary(all_zajecia)
    project_total_hours = float(os.getenv("PROJECT_TOTAL_HOURS", "0") or "0")
    project_used_hours = float(sum(podsumowanie.values()))
    project_progress_percent = (
        min(project_used_hours / project_total_hours * 100, 100)
        if project_total_hours
        else 0
    )
    return render_template(
        "panel.html",
        prowadzacy=prow,
        uczestnicy=uczestnicy,
        zajecia=zajecia,
        pagination=pagination,
        ostatnie=ostatnie,
        domyslny_czas=domyslny_czas,
        podsumowanie=podsumowanie,
        project_total_hours=project_total_hours,
        project_used_hours=project_used_hours,
        project_progress_percent=project_progress_percent,
        stats=stats,
        total_sessions=total_sessions,
        edit_mode=edit_mode,
        edit_profile=edit_profile,
    )


@routes_bp.route("/panel/profil", methods=["POST"])
@role_required("prowadzacy")
def panel_update_profile():

    prow = current_user.prowadzacy
    if not prow:
        abort(404)

    prow.imie = request.form.get("imie")
    prow.nazwisko = request.form.get("nazwisko")
    prow.numer_umowy = request.form.get("numer_umowy")
    prow.nazwa_zajec = request.form.get("nazwa_zajec")
    prow.assistant_name = request.form.get("assistant_name", "").strip() or None
    czas_val = request.form.get("domyslny_czas", "").strip()
    if czas_val:
        try:
            prow.domyslny_czas = float(czas_val.replace(",", "."))
        except ValueError:
            prow.domyslny_czas = None
    else:
        prow.domyslny_czas = None

    podpis = request.files.get("podpis")
    assistant_signature = request.files.get("podpis_asystenta")
    sanitized = None
    assistant_sanitized = None
    if podpis and podpis.filename:
        try:
            sanitized, error = validate_signature(podpis)
        except SignatureValidationError:
            flash("Nie udało się przetworzyć obrazu podpisu", "danger")
            return redirect(url_for("routes.panel"))
        if error:
            flash(error, "danger")
            return redirect(url_for("routes.panel"))

    if assistant_signature and assistant_signature.filename:
        try:
            assistant_sanitized, error = validate_signature(assistant_signature)
        except SignatureValidationError:
            flash("Nie udało się przetworzyć obrazu podpisu asystenta", "danger")
            return redirect(url_for("routes.panel"))
        if error:
            flash(error, "danger")
            return redirect(url_for("routes.panel"))

    if podpis and sanitized:
        try:
            filename = process_signature(podpis.stream)
        except Exception:
            flash("Nie udało się przetworzyć obrazu podpisu", "danger")
            return redirect(url_for("routes.panel"))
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
            return redirect(url_for("routes.panel"))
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
    flash("Dane zaktualizowane", "success")
    return redirect(url_for("routes.panel"))


@routes_bp.route("/panel/dodaj_uczestnika", methods=["POST"])
@role_required("prowadzacy")
def dodaj_uczestnika():
    """Add a participant for the logged in trainer."""

    prow = current_user.prowadzacy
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
    return redirect(url_for("routes.panel", edit="1" if edit else None))


@routes_bp.route("/panel/zmien_uczestnika/<int:id>", methods=["POST"])
@role_required("prowadzacy")
def zmien_uczestnika(id):
    """Rename a participant belonging to the logged in trainer."""

    uczestnik = db.session.get(Uczestnik, id)
    if not uczestnik or uczestnik.prowadzacy_id != current_user.prowadzacy_id:
        abort(403)

    new_name = request.form.get("new_name", "").strip()
    if new_name:
        uczestnik.imie_nazwisko = new_name
        db.session.commit()
        flash("Uczestnik zaktualizowany", "success")
    else:
        flash("Brak nazwy uczestnika", "danger")

    edit = request.args.get("edit") == "1"
    return redirect(url_for("routes.panel", edit="1" if edit else None))


@routes_bp.route("/usun_uczestnika/<int:id>", methods=["POST"])
@role_required("prowadzacy")
def usun_uczestnika(id):
    """Delete a participant belonging to the logged in trainer."""

    uczestnik = db.session.get(Uczestnik, id)
    if not uczestnik or uczestnik.prowadzacy_id != current_user.prowadzacy_id:
        abort(403)

    db.session.delete(uczestnik)
    db.session.commit()
    flash("Uczestnik usunięty", "info")
    edit = request.args.get("edit") == "1"
    return redirect(url_for("routes.panel", edit="1" if edit else None))


@routes_bp.route("/pobierz_zajecie/<int:id>")
@role_required("prowadzacy")
def pobierz_zajecie(id):
    zaj = db.session.get(Zajecia, id)
    if not zaj or zaj.prowadzacy_id != current_user.prowadzacy_id:
        abort(403)

    prow = current_user.prowadzacy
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


@routes_bp.route("/wyslij_zajecie/<int:id>")
@role_required("prowadzacy")
def wyslij_zajecie(id):
    """Send the attendance list for the given session via e-mail."""
    zaj = db.session.get(Zajecia, id)
    if not zaj or zaj.prowadzacy_id != current_user.prowadzacy_id:
        abort(403)

    if send_attendance_list(zaj):
        flash("Lista została wysłana e-mailem", "success")
    else:
        flash("Nie udało się wysłać e-maila", "danger")

    return redirect(url_for("routes.panel"))


@routes_bp.route("/usun_moje_zajecie/<int:id>", methods=["POST"])
@role_required("prowadzacy")
def usun_moje_zajecie(id):
    zaj = db.session.get(Zajecia, id)
    if not zaj or zaj.prowadzacy_id != current_user.prowadzacy_id:
        abort(403)

    db.session.delete(zaj)
    db.session.commit()
    flash("Zaj\u0119cia usuni\u0119te", "info")
    return redirect(url_for("routes.panel"))


@routes_bp.route("/panel/edytuj_zajecie/<int:id>", methods=["GET", "POST"])
@role_required("prowadzacy")
def panel_edytuj_zajecie(id):
    zaj = db.session.get(Zajecia, id)
    if not zaj or zaj.prowadzacy_id != current_user.prowadzacy_id:
        abort(403)

    prow = current_user.prowadzacy
    uczestnicy = sorted(prow.uczestnicy, key=lambda x: x.imie_nazwisko.lower())

    if request.method == "POST":
        data_str = request.form.get("data")
        czas = request.form.get("czas")
        obecni_ids = request.form.getlist("obecny")

        if not data_str or not czas:
            flash("Brakuje wymaganych danych", "danger")
            return redirect(url_for("routes.panel_edytuj_zajecie", id=id))

        zaj.data = datetime.strptime(data_str, "%Y-%m-%d")
        try:
            zaj.czas_trwania = float(czas.replace(",", "."))
        except ValueError:
            zaj.czas_trwania = 0
        zaj.obecni = Uczestnik.query.filter(Uczestnik.id.in_(obecni_ids)).all()
        db.session.commit()
        flash("Zajęcia zaktualizowane", "success")
        return redirect(url_for("routes.panel"))

    obecni_ids = [u.id for u in zaj.obecni]
    czas = str(zaj.czas_trwania).replace(".", ",")
    return render_template(
        "edit_zajecie.html",
        zajecie=zaj,
        uczestnicy=uczestnicy,
        obecni_ids=obecni_ids,
        czas=czas,
        back_url=url_for("routes.panel"),
    )


@routes_bp.route("/panel/raport", methods=["GET"])
@role_required("prowadzacy")
def panel_raport():
    """Generate or send a monthly report for the logged in trainer."""

    prow = current_user.prowadzacy
    if not prow:
        abort(404)

    ostatnie = (
        Zajecia.query.filter_by(prowadzacy_id=prow.id)
        .order_by(Zajecia.data.desc())
        .first()
    )
    if not ostatnie:
        abort(404)

    try:
        miesiac = int(request.args.get("miesiac", ostatnie.data.month))
        rok = int(request.args.get("rok", ostatnie.data.year))
    except (TypeError, ValueError):
        flash("Niepoprawny miesiąc lub rok", "danger")
        return redirect(url_for("routes.panel"))
    if not 1 <= miesiac <= 12 or rok < 2000:
        flash("Niepoprawny miesiąc lub rok", "danger")
        return redirect(url_for("routes.panel"))
    wyslij = request.args.get("wyslij") == "1"
    generation_day = warsaw_today()

    wszystkie = Zajecia.query.filter_by(prowadzacy_id=prow.id).all()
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
        return redirect(url_for("routes.panel"))

    return send_file(
        buf,
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        as_attachment=True,
        download_name=f"raport_{miesiac}_{rok}.docx",
    )


@routes_bp.route("/panel/session/<int:id>/update_inline", methods=["POST"])
@role_required("prowadzacy")
def panel_update_session_inline(id):
    """Inline update of a session from the panel history table."""
    zaj = db.session.get(Zajecia, id)
    if not zaj or zaj.prowadzacy_id != current_user.prowadzacy_id:
        abort(403)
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
    return redirect(url_for("routes.panel", edit=1))


