"""Несколько аккаунтов на платформу и публикация YouTube Shorts.

Revision ID: 0003_multi_accounts
Revises: 0002_pipeline
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_multi_accounts"
down_revision: str | None = "0002_pipeline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. social_accounts: снимаем уникальность по платформе, добавляем is_active
    #    и разрешаем платформу youtube. Таблица пересоздаётся ДО того, как на неё
    #    появится ссылка из publications: переименование таблицы в SQLite иначе
    #    переписало бы внешний ключ на временное имя.
    with op.batch_alter_table("social_accounts", recreate="always") as batch:
        batch.add_column(
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.drop_constraint("uq_social_accounts_platform", type_="unique")
        batch.drop_constraint(op.f("ck_social_accounts_platform"), type_="check")
        batch.create_check_constraint(
            op.f("ck_social_accounts_platform"),
            "platform IN ('tiktok', 'instagram', 'youtube')",
        )
        batch.create_unique_constraint(
            "uq_social_accounts_platform_external", ["platform", "external_account_id"]
        )

    # Существующие подключённые аккаунты становятся активными (до миграции их
    # было не больше одного на платформу).
    op.execute(
        sa.text(
            "UPDATE social_accounts SET is_active = true WHERE connection_status = 'connected'"
        )
    )

    # 2. publications: публикация привязывается к конкретному аккаунту.
    with op.batch_alter_table("publications", recreate="always") as batch:
        batch.add_column(sa.Column("account_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("account_name", sa.String(length=128), nullable=True))
        batch.drop_constraint("uq_publications_clip_platform", type_="unique")
        batch.drop_constraint(op.f("ck_publications_platform"), type_="check")
        batch.create_check_constraint(
            op.f("ck_publications_platform"),
            "platform IN ('tiktok', 'instagram', 'youtube')",
        )
        batch.create_unique_constraint(
            "uq_publications_clip_platform_account", ["clip_id", "platform", "account_id"]
        )
        batch.create_foreign_key(
            op.f("fk_publications_account_id_social_accounts"),
            "social_accounts",
            ["account_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index(op.f("ix_publications_account_id"), ["account_id"], unique=False)

    # Старые публикации привязываем к единственному аккаунту своей платформы.
    op.execute(
        sa.text(
            "UPDATE publications SET "
            "account_id = (SELECT sa.id FROM social_accounts sa "
            "WHERE sa.platform = publications.platform ORDER BY sa.id LIMIT 1), "
            "account_name = (SELECT sa.account_name FROM social_accounts sa "
            "WHERE sa.platform = publications.platform ORDER BY sa.id LIMIT 1) "
            "WHERE account_id IS NULL"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()

    # В старой схеме допустим только один аккаунт на платформу и только
    # TikTok/Instagram — лишние данные удаляем.
    bind.execute(sa.text("DELETE FROM publications WHERE platform = 'youtube'"))
    bind.execute(sa.text("DELETE FROM social_accounts WHERE platform = 'youtube'"))
    bind.execute(
        sa.text(
            "DELETE FROM publications WHERE id NOT IN ("
            "SELECT MIN(id) FROM publications GROUP BY clip_id, platform)"
        )
    )
    bind.execute(
        sa.text(
            "DELETE FROM social_accounts WHERE id NOT IN ("
            "SELECT MIN(id) FROM social_accounts GROUP BY platform)"
        )
    )

    with op.batch_alter_table("publications", recreate="always") as batch:
        batch.drop_index(op.f("ix_publications_account_id"))
        batch.drop_constraint(
            op.f("fk_publications_account_id_social_accounts"), type_="foreignkey"
        )
        batch.drop_constraint("uq_publications_clip_platform_account", type_="unique")
        batch.drop_constraint(op.f("ck_publications_platform"), type_="check")
        batch.create_check_constraint(
            op.f("ck_publications_platform"), "platform IN ('tiktok', 'instagram')"
        )
        batch.create_unique_constraint("uq_publications_clip_platform", ["clip_id", "platform"])
        batch.drop_column("account_name")
        batch.drop_column("account_id")

    with op.batch_alter_table("social_accounts", recreate="always") as batch:
        batch.drop_constraint("uq_social_accounts_platform_external", type_="unique")
        batch.drop_constraint(op.f("ck_social_accounts_platform"), type_="check")
        batch.create_check_constraint(
            op.f("ck_social_accounts_platform"), "platform IN ('tiktok', 'instagram')"
        )
        batch.create_unique_constraint("uq_social_accounts_platform", ["platform"])
        batch.drop_column("is_active")
