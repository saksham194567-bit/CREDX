"""Allow customer directory records before credit consent.

Revision ID: 20261216_0009
Revises: 20261216_0008
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261216_0009"
down_revision = "20261216_0008"
branch_labels = None
depends_on = None


def upgrade():
    columns = {c["name"]: c for c in inspect(op.get_bind()).get_columns("shop_customers")}
    if "previous_phones" not in columns or not columns["consent_at"]["nullable"]:
        with op.batch_alter_table("shop_customers") as batch:
            if "previous_phones" not in columns:
                batch.add_column(sa.Column("previous_phones", sa.Text(), nullable=False, server_default="[]"))
            if not columns["consent_at"]["nullable"]:
                batch.alter_column("consent_at", existing_type=sa.DateTime(timezone=True), nullable=True)


def downgrade():
    pass
