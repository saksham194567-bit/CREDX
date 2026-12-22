"""Add catalog archive and bill adjustment snapshots.

Revision ID: 20261216_0008
Revises: 20261216_0007
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261216_0008"
down_revision = "20261216_0007"
branch_labels = None
depends_on = None


def upgrade():
    additions = {
        "shops": [sa.Column("tax_bps", sa.Integer(), nullable=False, server_default="0"),
                  sa.Column("discount_bps", sa.Integer(), nullable=False, server_default="0")],
        "product_varieties": [sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=sa.false())],
        "bills": [sa.Column(name, sa.Integer(), nullable=False, server_default="0")
                  for name in ("tax_bps", "discount_bps", "tax_paise", "discount_paise")],
        "bill_items": [sa.Column("category_name", sa.String(80), nullable=True)],
    }
    for table, columns in additions.items():
        existing = {column["name"] for column in inspect(op.get_bind()).get_columns(table)}
        for column in columns:
            if column.name not in existing:
                op.add_column(table, column)


def downgrade():
    pass
