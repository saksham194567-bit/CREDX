"""Create any missing CredX tables without modifying existing records.

Revision ID: 20261216_0001
Revises:
"""
from app.database import Base
import app.models

revision = "20261216_0001"
down_revision = None
branch_labels = None
depends_on = None

def upgrade():
    # Additive baseline: safe for an existing database created by create_all.
    # Existing tables and rows are left in place; missing current tables are added.
    from alembic import op
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)

def downgrade():
    # Deliberately retain financial data. Rollbacks require a reviewed data migration.
    pass
