"""Track activity time for cloud session idle expiry.

Revision ID: 20261216_0006
Revises: 20261216_0005
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261216_0006"
down_revision = "20261216_0005"
branch_labels = None
depends_on = None

def upgrade():
    columns = {column["name"] for column in inspect(op.get_bind()).get_columns("identity_sessions")}
    if "last_seen_at" not in columns:
        op.add_column("identity_sessions", sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))
        op.execute("UPDATE identity_sessions SET last_seen_at = created_at WHERE last_seen_at IS NULL")

def downgrade():
    pass
