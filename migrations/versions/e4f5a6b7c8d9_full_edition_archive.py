"""full edition archive snapshot

Revision ID: e4f5a6b7c8d9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-15 18:00:00
"""

from alembic import op
import sqlalchemy as sa


revision = "e4f5a6b7c8d9"
down_revision = "c3d4e5f6a7b8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("archived_project", sa.Column("start_date", sa.Date(), nullable=True))
    op.add_column("archived_project", sa.Column("end_date", sa.Date(), nullable=True))
    op.add_column("archived_project", sa.Column("total_hours", sa.Float(), nullable=True))
    op.add_column("archived_project", sa.Column("hourly_rate", sa.Float(), nullable=True))
    op.add_column("archived_project", sa.Column("used_hours", sa.Float(), nullable=True))
    op.add_column("archived_project", sa.Column("settings_json", sa.Text(), nullable=True))
    op.add_column(
        "archived_project",
        sa.Column(
            "snapshot_complete",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )

    op.add_column(
        "archived_participant",
        sa.Column("source_uczestnik_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "archived_participant",
        sa.Column("trainer_source_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_archived_participant_project_id",
        "archived_participant",
        ["project_id"],
    )
    op.create_index(
        "uq_archived_participant_source",
        "archived_participant",
        ["project_id", "source_uczestnik_id"],
        unique=True,
        sqlite_where=sa.text("source_uczestnik_id IS NOT NULL"),
    )

    op.create_table(
        "archived_session",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("archived_project.id"),
            nullable=False,
        ),
        sa.Column("source_zajecia_id", sa.Integer(), nullable=True),
        sa.Column("trainer_source_id", sa.Integer(), nullable=True),
        sa.Column("trainer_name", sa.String(), nullable=False),
        sa.Column("session_date", sa.DateTime(), nullable=False),
        sa.Column("duration_hours", sa.Float(), nullable=False),
        sa.Column("report_sent", sa.Boolean(), nullable=False, server_default=sa.text("0")),
    )
    op.create_index("ix_archived_session_project_id", "archived_session", ["project_id"])
    op.create_index(
        "uq_archived_session_source",
        "archived_session",
        ["project_id", "source_zajecia_id"],
        unique=True,
        sqlite_where=sa.text("source_zajecia_id IS NOT NULL"),
    )

    op.create_table(
        "archived_attendance",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("archived_project.id"),
            nullable=False,
        ),
        sa.Column(
            "session_id",
            sa.Integer(),
            sa.ForeignKey("archived_session.id"),
            nullable=False,
        ),
        sa.Column(
            "participant_id",
            sa.Integer(),
            sa.ForeignKey("archived_participant.id"),
            nullable=False,
        ),
        sa.UniqueConstraint("session_id", "participant_id", name="uq_archived_attendance_pair"),
    )
    op.create_index("ix_archived_attendance_project_id", "archived_attendance", ["project_id"])
    op.create_index("ix_archived_attendance_session_id", "archived_attendance", ["session_id"])
    op.create_index(
        "ix_archived_attendance_participant_id", "archived_attendance", ["participant_id"]
    )

    op.create_table(
        "archived_document",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("archived_project.id"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("period", sa.String(), nullable=True),
        sa.Column("trainer_name", sa.String(), nullable=True),
        sa.Column("original_path", sa.String(), nullable=False),
        sa.Column("stored_name", sa.String(), nullable=False),
        sa.UniqueConstraint(
            "project_id", "kind", "original_path", name="uq_archived_document_source"
        ),
    )
    op.create_index("ix_archived_document_project_id", "archived_document", ["project_id"])


def downgrade():
    op.drop_table("archived_document")
    op.drop_table("archived_attendance")
    op.drop_index("uq_archived_session_source", table_name="archived_session")
    op.drop_table("archived_session")
    op.drop_index("uq_archived_participant_source", table_name="archived_participant")
    op.drop_index("ix_archived_participant_project_id", table_name="archived_participant")
    op.drop_column("archived_participant", "trainer_source_id")
    op.drop_column("archived_participant", "source_uczestnik_id")
    op.drop_column("archived_project", "snapshot_complete")
    op.drop_column("archived_project", "settings_json")
    op.drop_column("archived_project", "used_hours")
    op.drop_column("archived_project", "hourly_rate")
    op.drop_column("archived_project", "total_hours")
    op.drop_column("archived_project", "end_date")
    op.drop_column("archived_project", "start_date")
