"""Add revocable server-side cloud identity sessions.

Revision ID: 20261216_0002
Revises: 20261216_0001
"""
from alembic import op
from app.models import IdentitySession

revision = "20261216_0002"
down_revision = "20261216_0001"
branch_labels = None
depends_on = None

def upgrade():
    IdentitySession.__table__.create(bind=op.get_bind(), checkfirst=True)

def downgrade():
    # Session records are security history; retain them during a downgrade.
    pass
