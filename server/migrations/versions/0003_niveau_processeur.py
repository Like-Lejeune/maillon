"""Machines sans GPU : niveau CPU, exigences par modèle, disponibilité.

- machine_tier gagne la valeur 'CPU' : machines sans GPU suffisant, qui servent
  les modèles légers ;
- models.cpu_ok : le modèle peut tourner sur processeur seul ;
- models.min_ram_mb : mémoire vive nécessaire pour le servir sur processeur ;
- machines.accepting : la machine accepte du travail en ce moment (horaires
  choisis par le propriétaire, machine inoccupée). Annoncé par l'agent.

Revision ID: 0003
Revises: 0002
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Une nouvelle valeur d'enum ne peut pas servir dans la transaction qui la crée :
    # on l'ajoute à part.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE machine_tier ADD VALUE IF NOT EXISTS 'CPU'")
    op.execute("ALTER TABLE models ADD COLUMN cpu_ok boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE models ADD COLUMN min_ram_mb integer NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE machines ADD COLUMN accepting boolean NOT NULL DEFAULT true")


def downgrade() -> None:
    op.execute("ALTER TABLE machines DROP COLUMN IF EXISTS accepting")
    op.execute("ALTER TABLE models DROP COLUMN IF EXISTS min_ram_mb")
    op.execute("ALTER TABLE models DROP COLUMN IF EXISTS cpu_ok")
    # PostgreSQL ne sait pas retirer une valeur d'enum : on remet à NULL les
    # machines CPU, la valeur reste dans le type sans être utilisée.
    op.execute("UPDATE machines SET tier = NULL WHERE tier = 'CPU'")
