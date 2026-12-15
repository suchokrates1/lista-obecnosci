"""Full snapshots of a project edition.

Relational archive tables are used instead of one JSON blob. The admin view
needs sessions, a participant-by-session grid and per-file downloads, and the
ShareOKO IV upgrade has to attach that detail to stats rows that already
exist. A row per session, attendance link and document keeps that idempotent
via source ids. Report and invoice files are copied into the instance
directory because ``reports/raport_<trainer>_<month>_<year>.docx`` is reused
by the next edition and would otherwise overwrite the previous file.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import re
import shutil
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from flask import current_app
from werkzeug.utils import secure_filename

from model import (
    ArchivedAttendance,
    ArchivedDocument,
    ArchivedParticipant,
    ArchivedProject,
    ArchivedSession,
    Prowadzacy,
    Setting,
    Uczestnik,
    Zajecia,
    db,
    obecnosci,
)

logger = logging.getLogger(__name__)

SHAREOKO_IV_DEFAULT_START = datetime(2026, 4, 18)
_SENSITIVE_SETTING_PARTS = ("password", "token", "secret", "haslo", "hasło")
_VOWELS = set("aeiouyąęó")
_KEYBOARD_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
_TEST_TOKENS = {
    "test",
    "tester",
    "testing",
    "testowy",
    "testowa",
    "testowe",
    "foo",
    "bar",
    "baz",
    "asdf",
    "asdfg",
    "qwer",
    "qwert",
    "qwerty",
    "zxcv",
    "zxcvb",
    "xxx",
    "yyy",
    "zzz",
    "abc",
    "abcd",
}
_PROJECT_SETTING_FALLBACKS = (
    "course_name",
    "project_total_hours",
    "project_hourly_rate",
    "project_start_date",
)


class ArchiveError(Exception):
    """The archive action cannot be completed safely."""


@dataclass
class ArchiveResult:
    project_id: int
    name: str
    created: bool
    sessions_added: int
    participants_added: int
    attendance_added: int
    documents_added: int
    sessions_removed: int = 0
    participants_removed: int = 0
    attendance_removed: int = 0


@dataclass
class ResetResult:
    sessions_deleted: int
    participants_deleted: int
    attendance_deleted: int


def trainer_name(trainer: Prowadzacy) -> str:
    return " ".join(
        part.strip() for part in (trainer.imie or "", trainer.nazwisko or "") if part and part.strip()
    )


def name_looks_random(full_name: str) -> bool:
    """True when every word looks like a test placeholder, not a personal name.

    Real ShareOKO names (including short Polish surnames such as Stysz and
    names with clusters such as Szczepan) stay False. Keyboard walks, vowel-free
    strings, single letters and obvious placeholders such as "asdf" are True.
    """

    tokens = [token for token in re.split(r"\s+", (full_name or "").strip()) if token]
    if not tokens:
        return True
    return all(_token_looks_random(token) for token in tokens)


def is_suspicious_test_trainer(trainer: Prowadzacy) -> bool:
    """Unapproved user whose own name is a random-letter placeholder."""

    user = trainer.user
    if user is None or user.approved:
        return False
    return name_looks_random(trainer_name(trainer))


def is_suspicious_test_participant(participant: Uczestnik) -> bool:
    """Random-letter participant belonging to an unapproved trainer account."""

    trainer = participant.prowadzacy
    user = trainer.user if trainer is not None else None
    if user is None or user.approved:
        return False
    return name_looks_random(participant.imie_nazwisko or "")


def is_shareoko_iv(name: str) -> bool:
    compact = re.sub(r"[^a-z0-9]", "", (name or "").casefold())
    return compact in {"shareokoiv", "shareoko4"}


def current_course_name() -> str:
    return _setting_value("course_name") or "ShareOKO"


def edition_start() -> datetime | None:
    return _parse_datetime(_setting_value("project_start_date"))


def archive_files_root() -> Path:
    configured = current_app.config.get("ARCHIVE_FILES_DIR")
    if configured:
        root = Path(configured)
    else:
        root = Path(current_app.instance_path) / "archive_files"
    root.mkdir(parents=True, exist_ok=True)
    return root


def archived_file_path(document: ArchivedDocument) -> Path | None:
    stored = document.stored_name or ""
    if not stored or stored != Path(stored).name:
        return None
    directory = (archive_files_root() / str(document.project_id)).resolve()
    path = (directory / stored).resolve()
    if path.parent != directory:
        return None
    return path


def trainer_choices() -> list[dict]:
    start = edition_start()
    rows = []
    trainers = Prowadzacy.query.order_by(Prowadzacy.nazwisko, Prowadzacy.imie, Prowadzacy.id)
    for trainer in trainers:
        session_query = Zajecia.query.filter_by(prowadzacy_id=trainer.id)
        if start is not None:
            session_query = session_query.filter(Zajecia.data >= start)
        user = trainer.user
        rows.append(
            {
                "id": trainer.id,
                "name": trainer_name(trainer) or f"Prowadzący {trainer.id}",
                "suspicious": is_suspicious_test_trainer(trainer),
                "approved": bool(user and user.approved),
                "has_user": user is not None,
                "participants": len(list(trainer.uczestnicy)),
                "sessions": session_query.count(),
            }
        )
    return rows


def incomplete_archive_named(name: str) -> ArchivedProject | None:
    target = _norm(name)
    if not target:
        return None
    projects = ArchivedProject.query.order_by(ArchivedProject.id).all()
    for project in projects:
        if _norm(project.name) != target:
            continue
        if project.snapshot_complete:
            continue
        if project.sessions:
            continue
        return project
    return None


def reset_preview() -> dict:
    start = edition_start()
    session_query = Zajecia.query
    kept_sessions = 0
    if start is not None:
        session_query = session_query.filter(Zajecia.data >= start)
        kept_sessions = Zajecia.query.filter(Zajecia.data < start).count()
    return {
        "start": start,
        "sessions": session_query.count(),
        "participants": Uczestnik.query.count(),
        "kept_sessions": kept_sessions,
        "course_name": current_course_name(),
    }


def reset_phrase_matches(phrase: str) -> bool:
    expected = current_course_name().strip()
    given = (phrase or "").strip()
    if expected:
        return given == expected
    return given.upper() == "RESET"


def detail_context(project: ArchivedProject) -> dict:
    sessions = sorted(project.sessions, key=lambda item: (item.session_date, item.id))
    participants = sorted(project.participants, key=lambda item: _norm(item.participant_name))
    marks: dict[int, set[int]] = defaultdict(set)
    for row in project.attendances:
        marks[row.participant_id].add(row.session_id)
    settings: dict = {}
    if project.settings_json:
        try:
            loaded = json.loads(project.settings_json)
        except json.JSONDecodeError:
            loaded = {}
        if isinstance(loaded, dict):
            settings = loaded
    documents = sorted(
        project.documents,
        key=lambda item: (item.period or "", item.kind or "", item.label or ""),
    )
    available_documents = set()
    for document in documents:
        path = archived_file_path(document)
        if path is not None and path.is_file():
            available_documents.add(document.id)
    return {
        "project": project,
        "sessions": sessions,
        "participants": participants,
        "marks": marks,
        "documents": documents,
        "available_documents": available_documents,
        "settings": settings,
        "has_details": bool(sessions or documents),
        "show_upgrade": is_shareoko_iv(project.name) and not sessions,
        "upgrade_start": resolve_upgrade_start(project, None),
        "reset_info": reset_preview(),
        "total_hours": _setting_value("project_total_hours"),
    }


def export_tables(project: ArchivedProject) -> dict[str, list[list[str]]]:
    participants = sorted(project.participants, key=lambda item: _norm(item.participant_name))
    sessions = sorted(project.sessions, key=lambda item: (item.session_date, item.id))
    present = {(row.participant_id, row.session_id) for row in project.attendances}

    participant_rows = [["Uczestnik", "Prowadzący", "Obecności", "Zajęcia", "Frekwencja %"]]
    for person in participants:
        participant_rows.append(
            [
                person.participant_name or "",
                person.trainer_name or "",
                str(person.sessions_present or 0),
                str(person.total_sessions or 0),
                _format_number(person.percent or 0),
            ]
        )

    session_rows = [["Data", "Godziny", "Prowadzący", "Wysłano", "ID zajęć"]]
    for session in sessions:
        session_rows.append(
            [
                session.session_date.strftime("%Y-%m-%d %H:%M") if session.session_date else "",
                _format_number(session.duration_hours or 0),
                session.trainer_name or "",
                "tak" if session.report_sent else "nie",
                str(session.source_zajecia_id or ""),
            ]
        )

    labels = _session_labels(sessions)
    matrix = [["Uczestnik", "Prowadzący", *labels]]
    for person in participants:
        matrix.append(
            [
                person.participant_name or "",
                person.trainer_name or "",
                *[
                    "1" if (person.id, session.id) in present else "0"
                    for session in sessions
                ],
            ]
        )
    return {
        "uczestnicy": participant_rows,
        "zajecia": session_rows,
        "obecnosci": matrix,
    }


def render_csv(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


def render_xlsx(sheets: list[tuple[str, list[list[str]]]]) -> bytes:
    shared: list[str] = []
    index: dict[str, int] = {}

    def shared_index(value: str) -> int:
        if value not in index:
            index[value] = len(shared)
            shared.append(value)
        return index[value]

    sheet_xml: list[tuple[str, str]] = []
    for number, (title, rows) in enumerate(sheets, start=1):
        sheet_xml.append((f"sheet{number}.xml", _worksheet_xml(rows, shared_index)))

    content_overrides = [
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>',
    ]
    for number in range(1, len(sheets) + 1):
        content_overrides.append(
            f'<Override PartName="/xl/worksheets/sheet{number}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        + "".join(content_overrides)
        + "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    sheet_tags = []
    workbook_rels = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
    ]
    for number, (title, _rows) in enumerate(sheets, start=1):
        safe_title = escape(title[:31])
        sheet_tags.append(
            f'<sheet name="{safe_title}" sheetId="{number}" r:id="rId{number}"/>'
        )
        workbook_rels.append(
            f'<Relationship Id="rId{number}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{number}.xml"/>'
        )
    style_id = len(sheets) + 1
    strings_id = len(sheets) + 2
    workbook_rels.append(
        f'<Relationship Id="rId{style_id}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
    )
    workbook_rels.append(
        f'<Relationship Id="rId{strings_id}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
        'Target="sharedStrings.xml"/>'
    )
    workbook_rels.append("</Relationships>")
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{''.join(sheet_tags)}</sheets></workbook>"
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
        "<borders count=\"1\"><border/></borders>"
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
        "</styleSheet>"
    )
    string_items = "".join(f"<si><t>{escape(value)}</t></si>" for value in shared)
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(shared)}" uniqueCount="{len(shared)}">{string_items}</sst>'
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", "".join(workbook_rels))
        archive.writestr("xl/styles.xml", styles)
        archive.writestr("xl/sharedStrings.xml", shared_xml)
        for filename, xml in sheet_xml:
            archive.writestr(f"xl/worksheets/{filename}", xml)
    return buffer.getvalue()


def archive_current_edition(
    *,
    name: str | None = None,
    exclude_trainer_ids: set[int] | None = None,
    include_test_trainers: bool = False,
    exclude_test_participants: bool = True,
    new_name: str | None = None,
    new_start: datetime | None = None,
    new_total_hours: float | None = None,
) -> ArchiveResult:
    """Snapshot the edition, check the copy, then clear it and open the next one.

    The database work is one transaction. Copied report and invoice files are
    removed again when that transaction rolls back. A failed snapshot deletes
    nothing.
    """

    project_name = (name or current_course_name()).strip()
    if not project_name:
        raise ArchiveError("Brak nazwy projektu. Ustaw course_name albo podaj nazwę.")
    existing = _archive_named(project_name)
    if existing is not None:
        raise ArchiveError(
            f"Archiwum „{existing.name}” już istnieje (id {existing.id}). "
            "Dla ShareOKO IV uruchom "
            "flask upgrade-shareoko-iv --then-reset --start-date 2026-04-18, "
            "żeby uzupełnić ten wpis i dopiero potem wyczyścić edycję."
        )
    window_start = edition_start()
    created_files: list[Path] = []
    try:
        project = ArchivedProject(
            name=project_name,
            archived_at=datetime.utcnow(),
            snapshot_complete=False,
        )
        db.session.add(project)
        db.session.flush()
        counts = _snapshot_into(
            project,
            start=window_start,
            exclude_trainer_ids=exclude_trainer_ids or set(),
            include_test_trainers=include_test_trainers,
            exclude_test_participants=exclude_test_participants,
            preserve_existing_stats=False,
            pin_course_name=False,
            created_files=created_files,
            commit=False,
        )
        removed = _delete_live_edition(window_start)
        pending_env = _apply_next_edition_settings(
            new_name=new_name,
            new_start=new_start,
            new_total_hours=new_total_hours,
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        _discard_copied_files(created_files)
        raise
    os.environ.update(pending_env)
    return ArchiveResult(
        project.id,
        project.name,
        True,
        *counts,
        sessions_removed=removed.sessions_deleted,
        participants_removed=removed.participants_deleted,
        attendance_removed=removed.attendance_deleted,
    )


def resolve_upgrade_start(project: ArchivedProject, explicit: datetime | None) -> datetime:
    if explicit is not None:
        return explicit
    if project.start_date is not None:
        return datetime.combine(project.start_date, datetime.min.time())
    configured = edition_start()
    if configured is not None:
        return configured
    return SHAREOKO_IV_DEFAULT_START


def load_shareoko_iv(project_id: int) -> ArchivedProject:
    project = db.session.get(ArchivedProject, project_id)
    if project is None:
        raise ArchiveError(
            f"Archiwum id {project_id} nie istnieje. "
            "Na produkcji ShareOKO IV to ArchivedProject id 2."
        )
    if not is_shareoko_iv(project.name):
        raise ArchiveError(
            f"Archiwum {project_id} nazywa się {project.name!r}, nie ShareOKO IV. "
            "Nie zmieniam tego wpisu."
        )
    return project


def upgrade_shareoko_iv(
    *,
    project_id: int = 2,
    start: datetime | None = None,
    include_test_trainers: bool = False,
    exclude_test_participants: bool = True,
    exclude_trainer_ids: set[int] | None = None,
    then_reset: bool = False,
    new_name: str | None = None,
    new_start: datetime | None = None,
    new_total_hours: float | None = None,
) -> ArchiveResult:
    """Fill an existing ShareOKO IV stats archive from live edition data.

    Running this again adds only rows that are still missing. Participant
    summary stats already stored on the archive are left as they were.
    ShareOKO III is refused by the name check. ``then_reset`` clears the live
    edition and opens the next one only after the snapshot checks out.
    """

    project = load_shareoko_iv(project_id)
    window_start = resolve_upgrade_start(project, start)
    created_files: list[Path] = []
    try:
        counts = _snapshot_into(
            project,
            start=window_start,
            exclude_trainer_ids=exclude_trainer_ids or set(),
            include_test_trainers=include_test_trainers,
            exclude_test_participants=exclude_test_participants,
            preserve_existing_stats=True,
            pin_course_name=True,
            created_files=created_files,
            commit=not then_reset,
        )
        removed = ResetResult(0, 0, 0)
        pending_env: dict[str, str] = {}
        if then_reset:
            removed = _delete_live_edition(window_start)
            pending_env = _apply_next_edition_settings(
                new_name=new_name,
                new_start=new_start,
                new_total_hours=new_total_hours,
            )
            db.session.commit()
    except Exception:
        db.session.rollback()
        _discard_copied_files(created_files)
        raise
    if then_reset:
        os.environ.update(pending_env)
    return ArchiveResult(
        project.id,
        project.name,
        False,
        *counts,
        sessions_removed=removed.sessions_deleted,
        participants_removed=removed.participants_deleted,
        attendance_removed=removed.attendance_deleted,
    )


def reset_current_edition() -> ResetResult:
    """Delete the live edition roster, its sessions and attendance.

    Sessions dated before ``project_start_date`` stay, as do trainers, users,
    edition settings and every archive row. Archiving uses the same delete
    after a verified snapshot; this command skips the snapshot.
    """

    removed = _delete_live_edition(edition_start())
    db.session.commit()
    logger.info(
        "Reset live edition sessions=%s participants=%s attendance=%s",
        removed.sessions_deleted,
        removed.participants_deleted,
        removed.attendance_deleted,
    )
    return removed


def _delete_live_edition(start: datetime | None) -> ResetResult:
    """Remove edition sessions, all participants and their attendance. No commit."""

    session_query = Zajecia.query
    if start is not None:
        session_query = session_query.filter(Zajecia.data >= start)
    sessions = session_query.all()
    participants = Uczestnik.query.all()
    session_ids = [session.id for session in sessions]
    participant_ids = [person.id for person in participants]
    attendance_deleted = 0
    if session_ids:
        attendance_deleted += _delete_attendance(obecnosci.c.zajecia_id.in_(session_ids))
    if participant_ids:
        attendance_deleted += _delete_attendance(obecnosci.c.uczestnik_id.in_(participant_ids))
    for session in sessions:
        db.session.delete(session)
    for person in participants:
        db.session.delete(person)
    return ResetResult(len(sessions), len(participants), attendance_deleted)


def _apply_next_edition_settings(
    *,
    new_name: str | None,
    new_start: datetime | None,
    new_total_hours: float | None,
) -> dict[str, str]:
    """Set the live edition up for the next project.

    A missing name or start date clears that setting. The hour limit stays
    unless a new one is given. Invoice counters and KSeF settings are untouched.
    The returned mapping is applied to the environment only after commit.
    """

    pending = {
        "COURSE_NAME": (new_name or "").strip(),
        "PROJECT_START_DATE": "" if new_start is None else new_start.date().isoformat(),
    }
    _write_setting("course_name", pending["COURSE_NAME"])
    _write_setting("project_start_date", pending["PROJECT_START_DATE"])
    if new_total_hours is not None:
        if float(new_total_hours).is_integer():
            hours = str(int(new_total_hours))
        else:
            hours = str(new_total_hours)
        _write_setting("project_total_hours", hours)
        pending["PROJECT_TOTAL_HOURS"] = hours
    return pending


def _write_setting(key: str, value: str) -> None:
    row = db.session.get(Setting, key)
    if row is None:
        db.session.add(Setting(key=key, value=value))
    else:
        row.value = value


def _archive_named(name: str) -> ArchivedProject | None:
    target = _norm(name)
    if not target:
        return None
    for project in ArchivedProject.query.order_by(ArchivedProject.id).all():
        if _norm(project.name) == target:
            return project
    return None


def _discard_copied_files(paths: list[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)
    paths.clear()


def _snapshot_into(
    project: ArchivedProject,
    *,
    start: datetime | None,
    exclude_trainer_ids: set[int],
    include_test_trainers: bool,
    exclude_test_participants: bool,
    preserve_existing_stats: bool,
    pin_course_name: bool,
    created_files: list[Path] | None = None,
    commit: bool = True,
) -> tuple[int, int, int, int]:
    trainers = _select_trainers(exclude_trainer_ids, include_test_trainers)
    if Prowadzacy.query.count() and not trainers:
        raise ArchiveError(
            "Po wykluczeniu kont testowych nie został żaden prowadzący. "
            "Zaznacz prowadzącego albo użyj --include-test-accounts."
        )
    trainer_ids = [trainer.id for trainer in trainers]
    live_sessions = _edition_sessions(trainer_ids, start)
    live_participants = _edition_participants(trainers, exclude_test_participants)
    if created_files is None:
        created_files = []
    try:
        sessions_added, session_by_source = _ensure_sessions(project, live_sessions)
        participants_added, participant_by_source, created_participants = _ensure_participants(
            project,
            live_participants,
            preserve_existing_stats=preserve_existing_stats,
        )
        db.session.flush()
        attendance_added = _ensure_attendance(
            project, live_sessions, session_by_source, participant_by_source
        )
        db.session.flush()
        if not preserve_existing_stats:
            created_participants = list(participant_by_source.values())
        _recompute_stats(created_participants, list(session_by_source.values()))
        documents_added = _ensure_documents(
            project,
            trainers,
            _month_span(start, live_sessions),
            created_files,
        )
        _fill_metadata(project, start, pin_course_name, list(session_by_source.values()))
        project.snapshot_complete = True
        db.session.flush()
        _verify_snapshot(project, live_sessions, live_participants)
        if commit:
            db.session.commit()
            created_files.clear()
    except Exception:
        db.session.rollback()
        _discard_copied_files(created_files)
        raise
    logger.info(
        "Archived project id=%s name=%s sessions+%s participants+%s attendance+%s documents+%s",
        project.id,
        project.name,
        sessions_added,
        participants_added,
        attendance_added,
        documents_added,
    )
    return sessions_added, participants_added, attendance_added, documents_added


def _verify_snapshot(
    project: ArchivedProject,
    live_sessions: list[Zajecia],
    live_participants: list[Uczestnik],
) -> None:
    """Require every included live row to appear exactly once in the snapshot."""

    expected_sessions = [session for session in live_sessions if session.data is not None]
    archived_sessions = ArchivedSession.query.filter_by(project_id=project.id).all()
    archived_participants = ArchivedParticipant.query.filter_by(project_id=project.id).all()
    archived_attendance = ArchivedAttendance.query.filter_by(project_id=project.id).all()

    session_counts: dict[int, int] = defaultdict(int)
    for row in archived_sessions:
        if row.source_zajecia_id is not None:
            session_counts[row.source_zajecia_id] += 1
    missing_sessions = [
        session.id for session in expected_sessions if session_counts.get(session.id) != 1
    ]

    participant_counts: dict[int, int] = defaultdict(int)
    for row in archived_participants:
        if row.source_uczestnik_id is not None:
            participant_counts[row.source_uczestnik_id] += 1
    missing_participants = [
        person.id for person in live_participants if participant_counts.get(person.id) != 1
    ]

    included_ids = {person.id for person in live_participants}
    expected_pairs = []
    for session in expected_sessions:
        for person in session.obecni:
            if person.id in included_ids:
                expected_pairs.append((session.id, person.id))
    session_by_source = {
        row.source_zajecia_id: row
        for row in archived_sessions
        if row.source_zajecia_id is not None
    }
    participant_by_source = {
        row.source_uczestnik_id: row
        for row in archived_participants
        if row.source_uczestnik_id is not None
    }
    archived_pairs = {(row.session_id, row.participant_id) for row in archived_attendance}
    missing_attendance = 0
    for source_session_id, source_participant_id in expected_pairs:
        archived_session = session_by_source.get(source_session_id)
        archived_participant = participant_by_source.get(source_participant_id)
        pair = (
            None if archived_session is None else archived_session.id,
            None if archived_participant is None else archived_participant.id,
        )
        if pair not in archived_pairs:
            missing_attendance += 1

    if missing_sessions or missing_participants or missing_attendance:
        raise ArchiveError(
            "Weryfikacja kopii nie powiodła się: "
            f"zajęcia {len(expected_sessions) - len(missing_sessions)}/{len(expected_sessions)}, "
            f"uczestnicy {len(live_participants) - len(missing_participants)}/{len(live_participants)}, "
            f"brakujące obecności {missing_attendance}. Nic nie zostało usunięte."
        )


def _select_trainers(exclude_trainer_ids: set[int], include_test_trainers: bool) -> list[Prowadzacy]:
    chosen = []
    for trainer in Prowadzacy.query.order_by(Prowadzacy.id).all():
        if trainer.id in exclude_trainer_ids:
            continue
        if not include_test_trainers and is_suspicious_test_trainer(trainer):
            continue
        chosen.append(trainer)
    return chosen


def _edition_sessions(trainer_ids: list[int], start: datetime | None) -> list[Zajecia]:
    if not trainer_ids:
        return []
    query = Zajecia.query.filter(Zajecia.prowadzacy_id.in_(trainer_ids))
    if start is not None:
        query = query.filter(Zajecia.data >= start)
    return query.order_by(Zajecia.data, Zajecia.id).all()


def _edition_participants(
    trainers: list[Prowadzacy], exclude_test_participants: bool
) -> list[Uczestnik]:
    chosen = []
    for trainer in trainers:
        for participant in trainer.uczestnicy:
            if exclude_test_participants and is_suspicious_test_participant(participant):
                continue
            chosen.append(participant)
    return chosen


def _ensure_sessions(
    project: ArchivedProject, live_sessions: list[Zajecia]
) -> tuple[int, dict[int, ArchivedSession]]:
    session_by_source = {
        session.source_zajecia_id: session
        for session in project.sessions
        if session.source_zajecia_id is not None
    }
    added = 0
    for live in live_sessions:
        if live.id in session_by_source:
            continue
        if live.data is None:
            logger.warning("Skipping session %s without a date", live.id)
            continue
        trainer = live.prowadzacy
        row = ArchivedSession(
            project_id=project.id,
            source_zajecia_id=live.id,
            trainer_source_id=live.prowadzacy_id,
            trainer_name=trainer_name(trainer) if trainer is not None else "",
            session_date=live.data,
            duration_hours=float(live.czas_trwania or 0),
            report_sent=bool(live.wyslano),
        )
        project.sessions.append(row)
        session_by_source[live.id] = row
        added += 1
    return added, session_by_source


def _ensure_participants(
    project: ArchivedProject,
    live_participants: list[Uczestnik],
    *,
    preserve_existing_stats: bool,
) -> tuple[int, dict[int, ArchivedParticipant], list[ArchivedParticipant]]:
    by_source = {
        row.source_uczestnik_id: row
        for row in project.participants
        if row.source_uczestnik_id is not None
    }
    unmatched = [row for row in project.participants if row.source_uczestnik_id is None]
    added = 0
    created: list[ArchivedParticipant] = []
    for person in live_participants:
        existing = by_source.get(person.id)
        person_trainer = trainer_name(person.prowadzacy) if person.prowadzacy is not None else ""
        if existing is None:
            existing = _take_matching_participant(unmatched, person.imie_nazwisko or "", person_trainer)
            if existing is not None:
                existing.source_uczestnik_id = person.id
                existing.trainer_source_id = person.prowadzacy_id
                by_source[person.id] = existing
        if existing is not None:
            if not preserve_existing_stats:
                created.append(existing)
            continue
        row = ArchivedParticipant(
            project_id=project.id,
            participant_name=(person.imie_nazwisko or "").strip() or "(bez nazwy)",
            trainer_name=person_trainer,
            source_uczestnik_id=person.id,
            trainer_source_id=person.prowadzacy_id,
            sessions_present=0,
            total_sessions=0,
            percent=0,
        )
        project.participants.append(row)
        by_source[person.id] = row
        created.append(row)
        added += 1
    return added, by_source, created


def _ensure_attendance(
    project: ArchivedProject,
    live_sessions: list[Zajecia],
    session_by_source: dict[int, ArchivedSession],
    participant_by_source: dict[int, ArchivedParticipant],
) -> int:
    existing_pairs = {(row.session_id, row.participant_id) for row in project.attendances}
    added = 0
    for live in live_sessions:
        session = session_by_source.get(live.id)
        if session is None or session.id is None:
            continue
        for person in live.obecni:
            participant = participant_by_source.get(person.id)
            if participant is None or participant.id is None:
                continue
            pair = (session.id, participant.id)
            if pair in existing_pairs:
                continue
            project.attendances.append(
                ArchivedAttendance(
                    project_id=project.id,
                    session_id=session.id,
                    participant_id=participant.id,
                )
            )
            existing_pairs.add(pair)
            added += 1
    return added


def _recompute_stats(
    participants: list[ArchivedParticipant], sessions: list[ArchivedSession]
) -> None:
    for participant in participants:
        own_sessions = [session for session in sessions if _same_trainer(session, participant)]
        total = len(own_sessions)
        # Attendance rows are queried after flush, including ones just added.
        present = 0
        if participant.id is not None and own_sessions:
            session_ids = [session.id for session in own_sessions if session.id is not None]
            if session_ids:
                present = (
                    ArchivedAttendance.query.filter(
                        ArchivedAttendance.participant_id == participant.id,
                        ArchivedAttendance.session_id.in_(session_ids),
                    ).count()
                )
        participant.total_sessions = total
        participant.sessions_present = present
        participant.percent = round(present / total * 100, 1) if total else 0


def _ensure_documents(
    project: ArchivedProject,
    trainers: list[Prowadzacy],
    months: list[tuple[int, int]],
    created_files: list[Path],
) -> int:
    if not months:
        return 0
    existing = {(row.kind, row.original_path): row for row in project.documents}
    added = 0
    destination_dir = archive_files_root() / str(project.id)
    destination_dir.mkdir(parents=True, exist_ok=True)
    for spec in _iter_edition_files(trainers, months):
        key = (spec["kind"], spec["original_path"])
        current = existing.get(key)
        if current is not None:
            path = archived_file_path(current)
            if path is not None and not path.is_file():
                _copy_into(spec["source"], path, created_files)
            continue
        stored_name = _stored_name(spec["kind"], spec["period"], spec["source"])
        target = destination_dir / stored_name
        _copy_into(spec["source"], target, created_files)
        row = ArchivedDocument(
            project_id=project.id,
            kind=spec["kind"],
            label=spec["label"],
            period=spec["period"],
            trainer_name=spec["trainer_name"],
            original_path=spec["original_path"],
            stored_name=stored_name,
        )
        project.documents.append(row)
        existing[key] = row
        added += 1
    return added


def _fill_metadata(
    project: ArchivedProject,
    start: datetime | None,
    pin_course_name: bool,
    sessions: list[ArchivedSession],
) -> None:
    settings = _settings_snapshot()
    if pin_course_name:
        settings["course_name"] = project.name
    if start is not None:
        settings["project_start_date"] = start.date().isoformat()
        if project.start_date is None:
            project.start_date = start.date()
    if project.total_hours is None:
        project.total_hours = _as_float(settings.get("project_total_hours"))
    if project.hourly_rate is None:
        project.hourly_rate = _as_float(
            settings.get("project_hourly_rate") or settings.get("invoice_hourly_rate")
        )
    if not project.settings_json:
        project.settings_json = json.dumps(settings, ensure_ascii=False, sort_keys=True)
    dated = [session.session_date for session in sessions if session.session_date]
    if dated:
        project.end_date = max(dated).date()
    project.used_hours = round(sum(float(session.duration_hours or 0) for session in sessions), 2)


def _iter_edition_files(trainers: list[Prowadzacy], months: list[tuple[int, int]]):
    reports_root = Path("reports").resolve()
    invoices_root = Path("invoices").resolve()
    for trainer in trainers:
        for year, month in months:
            candidates = (
                Path("reports") / f"raport_{trainer.id}_{month}_{year}.docx",
                Path("reports") / f"raport_{trainer.id}_{month:02d}_{year}.docx",
            )
            seen_reports = set()
            for path in candidates:
                if not path.is_file() or not _is_inside(path, reports_root):
                    continue
                resolved = path.resolve()
                if resolved in seen_reports:
                    continue
                seen_reports.add(resolved)
                period = f"{year:04d}-{month:02d}"
                yield {
                    "kind": "report",
                    "source": path,
                    "original_path": _relative_path(path),
                    "period": period,
                    "trainer_name": trainer_name(trainer),
                    "label": f"Raport {month:02d}/{year} — {trainer_name(trainer)}",
                }
    for year, month in months:
        folder = Path("invoices") / str(year) / f"{month:02d}"
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if not path.is_file():
                continue
            if "failed" in {part.casefold() for part in path.parts}:
                continue
            suffix = path.suffix.casefold()
            if suffix == ".xml":
                kind = "invoice_xml"
            elif suffix == ".pdf":
                kind = "invoice_pdf"
            else:
                continue
            if not _is_inside(path, invoices_root):
                continue
            period = f"{year:04d}-{month:02d}"
            yield {
                "kind": kind,
                "source": path,
                "original_path": _relative_path(path),
                "period": period,
                "trainer_name": None,
                "label": f"Faktura {path.name}",
            }


def _month_span(start: datetime | None, sessions: list[Zajecia]) -> list[tuple[int, int]]:
    dates = [session.data for session in sessions if session.data is not None]
    if not dates:
        return []
    first = min(dates)
    last = max(dates)
    if start is not None and start < first:
        first = start
    return list(_iter_months(first, last))


def _iter_months(first: datetime, last: datetime):
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        yield year, month
        month += 1
        if month == 13:
            month = 1
            year += 1


def _copy_into(source: Path, target: Path, created_files: list[Path]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        return
    shutil.copy2(source, target)
    created_files.append(target)


def _stored_name(kind: str, period: str, source: Path) -> str:
    digest = hashlib.sha256(str(source.resolve()).encode()).hexdigest()[:10]
    base = secure_filename(source.name) or "plik"
    return f"{kind}_{period}_{digest}_{base}"


def _settings_snapshot() -> dict[str, str]:
    data: dict[str, str] = {}
    for row in Setting.query.all():
        key = row.key or ""
        if any(part in key.casefold() for part in _SENSITIVE_SETTING_PARTS):
            continue
        data[key] = "" if row.value is None else str(row.value)
    for key in _PROJECT_SETTING_FALLBACKS:
        if str(data.get(key) or "").strip():
            continue
        env_value = os.getenv(key.upper(), "").strip()
        if env_value:
            data[key] = env_value
    return data


def _setting_value(key: str) -> str:
    row = db.session.get(Setting, key)
    if row is not None and row.value is not None and str(row.value).strip():
        return str(row.value).strip()
    return os.getenv(key.upper(), "").strip()


def _parse_datetime(value: str | None) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    logger.warning("Invalid project date %r", value)
    return None


def _as_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None


def _delete_attendance(condition) -> int:
    result = db.session.execute(obecnosci.delete().where(condition))
    return int(result.rowcount or 0)


def _take_matching_participant(
    unmatched: list[ArchivedParticipant], name: str, trainer: str
) -> ArchivedParticipant | None:
    for row in list(unmatched):
        if _norm(row.participant_name) == _norm(name) and _norm(row.trainer_name or "") == _norm(trainer):
            unmatched.remove(row)
            return row
    return None


def _same_trainer(session: ArchivedSession, participant: ArchivedParticipant) -> bool:
    if session.trainer_source_id and participant.trainer_source_id:
        return session.trainer_source_id == participant.trainer_source_id
    return _norm(session.trainer_name) == _norm(participant.trainer_name or "")


def _norm(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").strip()).casefold()


def _token_looks_random(token: str) -> bool:
    raw = token.strip()
    if not raw:
        return True
    if "-" in raw or "–" in raw:
        parts = [part for part in re.split(r"[-–]", raw) if part.strip()]
        if not parts:
            return True
        return all(_token_looks_random(part) for part in parts)
    letters = "".join(ch for ch in raw if ch.isalpha())
    if len(letters) <= 2:
        return True
    folded = letters.casefold()
    if folded in _TEST_TOKENS:
        return True
    for row in _KEYBOARD_ROWS:
        if folded in row or folded[::-1] in row:
            return True
    vowel_count = sum(1 for ch in folded if ch in _VOWELS)
    if vowel_count / len(folded) < 0.2:
        return True
    if any(ch in "ąćęłńóśźż" for ch in folded):
        return False
    run = 0
    longest = 0
    for ch in folded:
        if ch in _VOWELS:
            run = 0
        else:
            run += 1
            longest = max(longest, run)
    return longest >= 5


def _relative_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except ValueError:
        return False
    return True


def _format_number(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{float(value):.1f}"


def _session_labels(sessions: list[ArchivedSession]) -> list[str]:
    keys = [
        session.session_date.strftime("%Y-%m-%d") if session.session_date else ""
        for session in sessions
    ]
    counts: dict[str, int] = defaultdict(int)
    for key in keys:
        counts[key] += 1
    labels = []
    for session, key in zip(sessions, keys):
        if counts[key] > 1:
            labels.append(f"{key} #{session.source_zajecia_id or session.id}")
        else:
            labels.append(key)
    return labels


def _worksheet_xml(rows: list[list[str]], shared_index) -> str:
    xml_rows = []
    for row_number, row in enumerate(rows, start=1):
        cells = []
        for column, value in enumerate(row, start=1):
            ref = f"{_column_letter(column)}{row_number}"
            cells.append(f'<c r="{ref}" t="s"><v>{shared_index(str(value))}</v></c>')
        xml_rows.append(f'<row r="{row_number}">{"".join(cells)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(xml_rows)}</sheetData></worksheet>"
    )


def _column_letter(number: int) -> str:
    letters = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def parse_optional_hours(value: str | None) -> float | None:
    text = (value or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        return float(text)
    except ValueError as exc:
        raise ArchiveError("Niepoprawny limit godzin.") from exc


def parse_cli_date(value: str | None) -> datetime | None:
    if value is None or not str(value).strip():
        return None
    parsed = _parse_datetime(value)
    if parsed is None:
        raise ArchiveError(f"Niepoprawna data: {value}. Użyj RRRR-MM-DD.")
    return parsed
