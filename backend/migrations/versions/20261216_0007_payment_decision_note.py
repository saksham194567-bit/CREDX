"""Store owner reasons for rejected payments.

Revision ID: 20261216_0007
Revises: 20261216_0006
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261216_0007"
down_revision = "20261216_0006"
branch_labels = None
depends_on = None

def upgrade():
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns("payment_transactions")}
    if "decision_note" not in columns:
        op.add_column("payment_transactions", sa.Column("decision_note", sa.String(length=300), nullable=True))

def downgrade():
    pass
