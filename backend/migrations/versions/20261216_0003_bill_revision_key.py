"""Make modified bill submissions idempotent.

Revision ID: 20261216_0003
Revises: 20261216_0002
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261216_0003"
down_revision = "20261216_0002"
branch_labels = None
depends_on = None

def upgrade():
    columns = {column["name"] for column in inspect(op.get_bind()).get_columns("bills")}
    if "revision_request_key" not in columns:
        op.add_column("bills", sa.Column("revision_request_key", sa.String(length=64), nullable=True))
    indexes = {index["name"] for index in inspect(op.get_bind()).get_indexes("bills")}
    if "uq_bills_revision_request_key" not in indexes:
        op.create_index("uq_bills_revision_request_key", "bills", ["revision_request_key"], unique=True)

def downgrade():
    # Keep revision request keys with financial records.
    pass
