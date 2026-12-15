import os
from datetime import datetime
from io import BytesIO
from pathlib import Path
import zipfile

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from archive_service import (
    ArchiveError,
    archive_current_edition,
    name_looks_random,
    reset_current_edition,
    upgrade_shareoko_iv,
)
from model import (
    ArchivedParticipant,
    ArchivedProject,
    ArchivedSession,
    Prowadzacy,
    Setting,
    Uczestnik,
    Uzytkownik,
    Zajecia,
    db,
)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    os.environ["SECRET_KEY"] = "testsecret"
    os.environ["DATABASE_URL"] = "sqlite:///" + str(tmp_path / "test.db")
    os.environ["MAX_SIGNATURE_SIZE"] = "10"
    os.environ["SMTP_HOST"] = "smtp"
    os.environ["SMTP_PORT"] = "25"
    os.environ["EMAIL_LOGIN"] = "user"
    os.environ["EMAIL_PASSWORD"] = "pass"
    Path("szablon.docx").touch()
    Path("rejestr.docx").touch()
    application = create_app()
    application.config["WTF_CSRF_ENABLED"] = False
    application.config["ARCHIVE_FILES_DIR"] = str(tmp_path / "archive_files")
    try:
        with application.app_context():
            db.create_all()
            yield application
            db.session.remove()
            db.drop_all()
    finally:
        Path("szablon.docx").unlink(missing_ok=True)
        Path("rejestr.docx").unlink(missing_ok=True)


@pytest.fixture
def client(app):
    return app.test_client()


def test_real_shareoko_names_are_not_treated_as_random():
    for name in (
        "Dawid Suchodolski",
        "Zbigniew Haftka",
        "Stanisław Zarzecki",
        "Klaudia Nowak",
        "Aleksandra Bohusz",
        "Justyna Stysz",
        "Marcin Stysz",
        "Katarzyna Noack",
        "Katarzyna Głowacka",
        "Krzysztof Szczepan",
        "Jan Kowalski",
        "Anna Nowak",
    ):
        assert name_looks_random(name) is False
    for name in ("A B", "asdf qwer", "qwerty zxcv", "bcdfg hjklm", "xxx yyy", "test test", ""):
        assert name_looks_random(name) is True


def _seed(app):
    with app.app_context():
        db.session.add_all(
            [
                Setting(key="course_name", value="ShareOKO IV"),
                Setting(key="project_start_date", value="2026-04-18"),
                Setting(key="project_total_hours", value="60"),
                Setting(key="project_hourly_rate", value="170"),
                Setting(key="email_password", value="secret-mail"),
                Setting(key="ksef_token", value="secret-token"),
            ]
        )
        dawid = Prowadzacy(imie="Dawid", nazwisko="Suchodolski")
        jan = Prowadzacy(imie="Jan", nazwisko="Kowalski")
        tester = Prowadzacy(imie="Asdf", nazwisko="Qwer")
        approved_noise = Prowadzacy(imie="Xxx", nazwisko="Yyy")
        db.session.add_all([dawid, jan, tester, approved_noise])
        db.session.flush()
        db.session.add_all(
            [
                Uzytkownik(
                    login="jan@example.com",
                    haslo_hash="x",
                    role="prowadzacy",
                    approved=False,
                    prowadzacy_id=jan.id,
                ),
                Uzytkownik(
                    login="asdf@example.com",
                    haslo_hash="x",
                    role="prowadzacy",
                    approved=False,
                    prowadzacy_id=tester.id,
                ),
                Uzytkownik(
                    login="noise@example.com",
                    haslo_hash="x",
                    role="prowadzacy",
                    approved=True,
                    prowadzacy_id=approved_noise.id,
                ),
            ]
        )
        zbigniew = Uczestnik(imie_nazwisko="Zbigniew Haftka", prowadzacy_id=dawid.id)
        anna = Uczestnik(imie_nazwisko="Anna Nowak", prowadzacy_id=jan.id)
        garbage = Uczestnik(imie_nazwisko="qwerty zxcv", prowadzacy_id=jan.id)
        test_person = Uczestnik(imie_nazwisko="asdf qwer", prowadzacy_id=tester.id)
        kept_noise = Uczestnik(imie_nazwisko="Bcdfg Hjklm", prowadzacy_id=approved_noise.id)
        db.session.add_all([zbigniew, anna, garbage, test_person, kept_noise])
        db.session.flush()

        old = Zajecia(prowadzacy_id=dawid.id, data=datetime(2026, 3, 2), czas_trwania=1)
        old.obecni.append(zbigniew)
        current = Zajecia(
            prowadzacy_id=dawid.id, data=datetime(2026, 5, 2), czas_trwania=2.5, wyslano=True
        )
        current.obecni.append(zbigniew)
        jan_session = Zajecia(prowadzacy_id=jan.id, data=datetime(2026, 5, 4), czas_trwania=1.5)
        jan_session.obecni.extend([anna, garbage])
        test_session = Zajecia(prowadzacy_id=tester.id, data=datetime(2026, 5, 5), czas_trwania=9)
        test_session.obecni.append(test_person)
        noise_session = Zajecia(
            prowadzacy_id=approved_noise.id, data=datetime(2026, 5, 6), czas_trwania=1
        )
        noise_session.obecni.append(kept_noise)
        db.session.add_all([old, current, jan_session, test_session, noise_session])
        db.session.commit()

        report = Path("reports")
        report.mkdir()
        (report / f"raport_{dawid.id}_5_2026.docx").write_bytes(b"may-report")
        (report / f"raport_{dawid.id}_3_2026.docx").write_bytes(b"march-report")
        may_invoice = Path("invoices") / "2026" / "05"
        march_invoice = Path("invoices") / "2026" / "03"
        may_invoice.mkdir(parents=True)
        march_invoice.mkdir(parents=True)
        (may_invoice / "faktura_A1_5_2026.xml").write_text("<Faktura/>", encoding="utf-8")
        (may_invoice / "faktura_A1_5_2026.pdf").write_bytes(b"%PDF")
        (march_invoice / "faktura_old.xml").write_text("<Old/>", encoding="utf-8")
        return {
            "dawid": dawid.id,
            "jan": jan.id,
            "tester": tester.id,
            "noise": approved_noise.id,
            "live_sessions": Zajecia.query.count(),
            "live_participants": Uczestnik.query.count(),
        }


def _login(client):
    client.post(
        "/login",
        data={"login": "admin@example.com", "hasło": "pass"},
    )


def test_archive_verifies_then_clears_and_resets_settings(app):
    ids = _seed(app)
    with app.app_context():
        db.session.add(Setting(key="invoice_number_counter", value="7"))
        db.session.commit()
        kept_ids = {
            session.id
            for session in Zajecia.query.filter(Zajecia.data >= datetime(2026, 4, 18))
            if session.prowadzacy_id != ids["tester"]
        }
        users_before = Uzytkownik.query.count()
        result = archive_current_edition(new_name="ShareOKO V", new_start=datetime(2027, 1, 10))
        assert result.sessions_removed == 4
        assert result.participants_removed == ids["live_participants"]
        assert Zajecia.query.count() == 1
        assert Zajecia.query.filter(Zajecia.data < datetime(2026, 4, 18)).count() == 1
        assert Uczestnik.query.count() == 0
        assert Prowadzacy.query.count() == 4
        assert Uzytkownik.query.count() == users_before
        project = db.session.get(ArchivedProject, result.project_id)
        assert project.snapshot_complete is True
        assert project.total_hours == 60
        assert project.used_hours == 5
        assert project.start_date.isoformat() == "2026-04-18"
        assert "secret-mail" not in (project.settings_json or "")
        assert "secret-token" not in (project.settings_json or "")
        names = {row.participant_name for row in project.participants}
        assert names == {"Zbigniew Haftka", "Anna Nowak", "Bcdfg Hjklm"}
        assert {row.source_zajecia_id for row in project.sessions} == kept_ids
        zbigniew = next(row for row in project.participants if row.participant_name == "Zbigniew Haftka")
        assert zbigniew.sessions_present == 1
        assert zbigniew.total_sessions == 1
        assert zbigniew.percent == 100
        assert db.session.get(Setting, "course_name").value == "ShareOKO V"
        assert db.session.get(Setting, "project_start_date").value == "2027-01-10"
        assert db.session.get(Setting, "project_total_hours").value == "60"
        assert db.session.get(Setting, "invoice_number_counter").value == "7"
        assert db.session.get(Setting, "ksef_token").value == "secret-token"
        stored = list(Path(app.config["ARCHIVE_FILES_DIR"]).rglob("*"))
        payloads = {path.read_bytes() for path in stored if path.is_file()}
        assert b"may-report" in payloads
        assert b"march-report" not in payloads
        assert b"<Old/>" not in {path.read_text(encoding="utf-8") for path in stored if path.suffix == ".xml"}


def test_failed_snapshot_deletes_nothing(app, monkeypatch):
    _seed(app)

    def boom(*_args, **_kwargs):
        raise ArchiveError("verify failed")

    monkeypatch.setattr("archive_service._verify_snapshot", boom)
    with app.app_context():
        before_sessions = Zajecia.query.count()
        before_people = Uczestnik.query.count()
        with pytest.raises(ArchiveError, match="verify failed"):
            archive_current_edition()
        assert Zajecia.query.count() == before_sessions
        assert Uczestnik.query.count() == before_people
        assert ArchivedProject.query.count() == 0
        assert db.session.get(Setting, "course_name").value == "ShareOKO IV"
        copied = [path for path in Path(app.config["ARCHIVE_FILES_DIR"]).rglob("*") if path.is_file()]
        assert copied == []


def test_admin_archive_pages_export_and_download(app, client):
    ids = _seed(app)
    with app.app_context():
        admin = Uzytkownik(
            login="admin@example.com",
            haslo_hash=generate_password_hash("pass"),
            role="admin",
            approved=True,
        )
        db.session.add(admin)
        db.session.commit()
    _login(client)

    page = client.get("/admin/archiwum/nowy")
    assert page.status_code == 200
    html = page.data.decode()
    assert "konto testowe" in html
    assert "Potwierdzam archiwizację" in html

    rejected = client.post("/admin/archiwum/nowy", data={"name": "ShareOKO IV"})
    assert rejected.status_code == 302
    with app.app_context():
        assert ArchivedProject.query.count() == 0

    saved = client.post(
        "/admin/archiwum/nowy",
        data={
            "name": "ShareOKO IV",
            "confirm_archive": "1",
            "exclude_test_participants": "1",
            "include_trainer": [str(ids["dawid"]), str(ids["jan"]), str(ids["noise"])],
        },
        follow_redirects=True,
    )
    assert saved.status_code == 200
    body = saved.data.decode()
    assert "Zbigniew Haftka" in body
    assert "Anna Nowak" in body
    assert "qwerty zxcv" not in body
    assert "Asdf Qwer" not in body
    assert "✓" in body
    assert "may-report" not in body
    assert "Pobierz" in body

    with app.app_context():
        project = ArchivedProject.query.one()
        project_id = project.id
        document_id = project.documents[0].id
        assert Zajecia.query.count() == 1
        assert Uczestnik.query.count() == 0
        assert Prowadzacy.query.count() == 4

    csv_resp = client.get(f"/admin/archiwum/{project_id}/eksport.csv?tabela=obecnosci")
    assert csv_resp.status_code == 200
    assert "Zbigniew Haftka" in csv_resp.data.decode("utf-8-sig")

    xlsx_resp = client.get(f"/admin/archiwum/{project_id}/eksport.xlsx")
    assert xlsx_resp.status_code == 200
    with zipfile.ZipFile(BytesIO(xlsx_resp.data)) as workbook:
        shared = workbook.read("xl/sharedStrings.xml").decode()
    assert "Zbigniew Haftka" in shared
    assert "2026-05-02" in shared

    downloaded = client.get(f"/admin/archiwum/{project_id}/plik/{document_id}")
    assert downloaded.status_code == 200
    assert downloaded.data in {b"may-report", b"<Faktura/>", b"%PDF"}

    client.get("/logout")
    logged_out = client.get("/admin/archiwum")
    assert logged_out.status_code == 302
    assert "/login" in logged_out.headers["Location"]


def test_upgrade_shareoko_iv_is_idempotent_and_keeps_shareoko_iii(app):
    _seed(app)
    with app.app_context():
        third = ArchivedProject(name="ShareOko III", archived_at=datetime(2026, 4, 1))
        db.session.add(third)
        db.session.flush()
        db.session.add(
            ArchivedParticipant(
                project_id=third.id,
                participant_name="Stara Osoba",
                trainer_name="Dawid Suchodolski",
                sessions_present=3,
                total_sessions=4,
                percent=75,
            )
        )
        fourth = ArchivedProject(name="ShareOKO IV", archived_at=datetime(2026, 12, 1))
        db.session.add(fourth)
        db.session.flush()
        assert fourth.id == 2
        original = ArchivedParticipant(
            project_id=fourth.id,
            participant_name="Zbigniew Haftka",
            trainer_name="Dawid Suchodolski",
            sessions_present=9,
            total_sessions=10,
            percent=90,
        )
        db.session.add(original)
        db.session.commit()
        original_id = original.id

        with pytest.raises(ArchiveError):
            upgrade_shareoko_iv(project_id=third.id)

        first = upgrade_shareoko_iv()
        assert first.project_id == 2
        assert first.sessions_added == 3
        project = db.session.get(ArchivedProject, 2)
        assert project.snapshot_complete is True
        assert project.start_date.isoformat() == "2026-04-18"
        kept = db.session.get(ArchivedParticipant, original_id)
        assert kept.percent == 90
        assert kept.sessions_present == 9
        assert kept.source_uczestnik_id is not None
        names = {row.participant_name for row in project.participants}
        assert "Zbigniew Haftka" in names
        assert "Anna Nowak" in names
        assert "qwerty zxcv" not in names
        assert "asdf qwer" not in names
        assert all(row.session_date >= datetime(2026, 4, 18) for row in project.sessions)
        third_again = db.session.get(ArchivedProject, third.id)
        assert third_again.snapshot_complete is False
        assert list(third_again.sessions) == []
        assert third_again.participants[0].percent == 75

        session_count = ArchivedSession.query.filter_by(project_id=2).count()
        second = upgrade_shareoko_iv()
        assert second.sessions_added == 0
        assert second.participants_added == 0
        assert second.attendance_added == 0
        assert second.documents_added == 0
        assert ArchivedSession.query.filter_by(project_id=2).count() == session_count

        stored = next(Path(app.config["ARCHIVE_FILES_DIR"]).rglob("*.docx"))
        stored.unlink()
        third_run = upgrade_shareoko_iv()
        assert third_run.documents_added == 0
        assert stored.is_file()
        assert stored.read_bytes() == b"may-report"

        Zajecia.query.filter(Zajecia.data >= datetime(2026, 4, 18)).delete()
        db.session.commit()
        fourth_run = upgrade_shareoko_iv()
        assert fourth_run.sessions_added == 0
        assert fourth_run.sessions_removed == 0
        assert ArchivedSession.query.filter_by(project_id=2).count() == session_count


def test_upgrade_then_reset_clears_after_a_verified_snapshot(app):
    _seed(app)
    with app.app_context():
        db.session.add(Setting(key="invoice_number_counter", value="4"))
        db.session.add(ArchivedProject(name="ShareOko III", archived_at=datetime(2026, 4, 1)))
        db.session.flush()
        fourth = ArchivedProject(name="ShareOKO IV", archived_at=datetime(2026, 12, 1))
        db.session.add(fourth)
        db.session.flush()
        db.session.add(
            ArchivedParticipant(
                project_id=fourth.id,
                participant_name="Zbigniew Haftka",
                trainer_name="Dawid Suchodolski",
                sessions_present=9,
                total_sessions=10,
                percent=90,
            )
        )
        db.session.commit()
        result = upgrade_shareoko_iv(
            then_reset=True,
            new_name="ShareOKO V",
            new_start=datetime(2027, 2, 1),
            new_total_hours=40,
        )
        assert result.sessions_added == 3
        assert result.sessions_removed == 4
        assert Uczestnik.query.count() == 0
        assert Zajecia.query.filter(Zajecia.data >= datetime(2026, 4, 18)).count() == 0
        assert Zajecia.query.filter(Zajecia.data < datetime(2026, 4, 18)).count() == 1
        assert Prowadzacy.query.count() == 4
        assert ArchivedSession.query.filter_by(project_id=fourth.id).count() == 3
        kept = ArchivedParticipant.query.filter_by(project_id=fourth.id, participant_name="Zbigniew Haftka").one()
        assert kept.percent == 90
        assert db.session.get(Setting, "course_name").value == "ShareOKO V"
        assert db.session.get(Setting, "project_start_date").value == "2027-02-01"
        assert db.session.get(Setting, "project_total_hours").value == "40"
        assert db.session.get(Setting, "invoice_number_counter").value == "4"
        assert db.session.get(Setting, "ksef_token").value == "secret-token"
        assert ArchivedProject.query.filter_by(name="ShareOko III").one().snapshot_complete is False


def test_upgrade_command_and_reset_are_separate(app):
    _seed(app)
    with app.app_context():
        db.session.add(ArchivedProject(name="ShareOko III", archived_at=datetime(2026, 4, 1)))
        db.session.flush()
        db.session.add(ArchivedProject(name="ShareOKO IV", archived_at=datetime(2026, 12, 1)))
        db.session.commit()
        before_sessions = Zajecia.query.count()

    runner = app.test_cli_runner()
    refused = runner.invoke(args=["reset-edition"])
    assert refused.exit_code != 0
    assert "Re-run with --yes" in refused.output

    upgraded = runner.invoke(args=["upgrade-shareoko-iv", "--start-date", "2026-04-18"])
    assert upgraded.exit_code == 0, upgraded.output
    assert "Live data was not deleted" in upgraded.output

    with app.app_context():
        assert Zajecia.query.count() == before_sessions
        assert ArchivedSession.query.filter_by(project_id=2).count() == 3

    refused_archive = runner.invoke(args=["archive-edition", "--name", "Kopia testowa"])
    assert refused_archive.exit_code != 0
    assert "Re-run with --yes" in refused_archive.output
    with app.app_context():
        assert Zajecia.query.count() == before_sessions

    archived = runner.invoke(
        args=[
            "archive-edition",
            "--yes",
            "--name",
            "Kopia testowa",
            "--new-name",
            "ShareOKO V",
            "--new-start-date",
            "2027-01-01",
        ]
    )
    assert archived.exit_code == 0, archived.output
    with app.app_context():
        assert ArchivedProject.query.filter_by(name="Kopia testowa").count() == 1
        assert Zajecia.query.filter(Zajecia.data >= datetime(2026, 4, 18)).count() == 0
        assert db.session.get(Setting, "course_name").value == "ShareOKO V"
        assert db.session.get(Setting, "project_total_hours").value == "60"

    reset = runner.invoke(args=["reset-edition", "--yes"])
    assert reset.exit_code == 0, reset.output
    with app.app_context():
        assert Zajecia.query.filter(Zajecia.data >= datetime(2026, 4, 18)).count() == 0
        assert Zajecia.query.filter(Zajecia.data < datetime(2026, 4, 18)).count() == 1
        assert Uczestnik.query.count() == 0
        assert Prowadzacy.query.count() == 4
        assert ArchivedSession.query.filter_by(project_id=2).count() == 3


def test_admin_reset_requires_the_project_name(app, client):
    _seed(app)
    with app.app_context():
        admin = Uzytkownik(
            login="admin@example.com",
            haslo_hash=generate_password_hash("pass"),
            role="admin",
            approved=True,
        )
        db.session.add(admin)
        db.session.commit()
        before = Zajecia.query.count()
    _login(client)
    wrong = client.post(
        "/admin/archiwum/reset",
        data={"confirm_reset": "1", "confirm_phrase": "nie ta nazwa"},
    )
    assert wrong.status_code == 302
    with app.app_context():
        assert Zajecia.query.count() == before
    client.post(
        "/admin/archiwum/reset",
        data={"confirm_reset": "1", "confirm_phrase": "ShareOKO IV"},
    )
    with app.app_context():
        assert Uczestnik.query.count() == 0
        assert Zajecia.query.filter(Zajecia.data < datetime(2026, 4, 18)).count() == 1


def test_shareoko_iii_detail_stays_stats_only(app, client):
    with app.app_context():
        admin = Uzytkownik(
            login="admin@example.com",
            haslo_hash=generate_password_hash("pass"),
            role="admin",
            approved=True,
        )
        project = ArchivedProject(name="ShareOko III", archived_at=datetime(2026, 4, 1))
        db.session.add_all([admin, project])
        db.session.flush()
        db.session.add(
            ArchivedParticipant(
                project_id=project.id,
                participant_name="Stara Osoba",
                trainer_name="Dawid Suchodolski",
                sessions_present=3,
                total_sessions=4,
                percent=75,
            )
        )
        db.session.commit()
        project_id = project.id
    _login(client)
    page = client.get(f"/admin/archiwum/{project_id}")
    assert page.status_code == 200
    body = page.data.decode()
    assert "Stara Osoba" in body
    assert "tylko zbiorcze statystyki" in body
    assert "Uzupełnij snapshot" not in body
