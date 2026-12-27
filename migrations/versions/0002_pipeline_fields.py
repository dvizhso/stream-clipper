"""Поля для обработки видео, баннеров, публикаций и OAuth.

Revision ID: 0002_pipeline
Revises: 0001_initial
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_pipeline"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("streams", sa.Column("source_path", sa.Text(), nullable=True))

    op.add_column("moments", sa.Column("score_details", sa.JSON(), nullable=True))
    op.add_column("moments", sa.Column("transcript_segments", sa.JSON(), nullable=True))

    op.add_column("clips", sa.Column("source_start", sa.Float(), nullable=True))
    op.add_column("clips", sa.Column("source_end", sa.Float(), nullable=True))

    op.add_column(
        "clip_settings",
        sa.Column(
            "banner_placement",
            sa.String(length=16),
            nullable=False,
            server_default="top_right",
        ),
    )

    op.add_column(
        "banners",
        sa.Column(
            "placement",
            sa.String(length=16),
            nullable=False,
            server_default="top_right",
        ),
    )

    op.add_column("publications", sa.Column("external_url", sa.Text(), nullable=True))

    op.create_table(
        "oauth_states",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_oauth_states")),
        sa.UniqueConstraint("state", name=op.f("uq_oauth_states_state")),
    )


def downgrade() -> None:
    op.drop_table("oauth_states")

    op.drop_column("publications", "external_url")

    op.drop_column("banners", "placement")
    op.drop_column("clip_settings", "banner_placement")

    op.drop_column("clips", "source_end")
    op.drop_column("clips", "source_start")

    op.drop_column("moments", "transcript_segments")
    op.drop_column("moments", "score_details")

    op.drop_column("streams", "source_path")
