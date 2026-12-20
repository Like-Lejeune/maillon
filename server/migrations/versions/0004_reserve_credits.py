"""Facturation : réserve de crédits pendant une tâche.

- balances.reserved : crédits bloqués par les tâches en cours. Le client peut
  dépenser available - reserved.
- jobs.reserved : montant bloqué par cette tâche, remis à zéro au règlement
  ou à l'échec.

Revision ID: 0004
Revises: 0003
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE balances ADD COLUMN reserved bigint NOT NULL DEFAULT 0 CHECK (reserved >= 0)")
    op.execute("ALTER TABLE jobs ADD COLUMN reserved bigint NOT NULL DEFAULT 0 CHECK (reserved >= 0)")


def downgrade() -> None:
    op.execute("ALTER TABLE jobs DROP COLUMN IF EXISTS reserved")
    op.execute("ALTER TABLE balances DROP COLUMN IF EXISTS reserved")
