"""Store an optional email address on cloud accounts."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261216_0010"
down_revision = "20261216_0009"
branch_labels = None
depends_on = None


def upgrade():
    inspector = inspect(op.get_bind())
    if not inspector.has_table("user_accounts"):
        return
    columns = {column["name"] for column in inspector.get_columns("user_accounts")}
    if "email" not in columns:
        op.add_column("user_accounts", sa.Column("email", sa.String(length=254), nullable=True))
    indexes = {index["name"] for index in inspect(op.get_bind()).get_indexes("user_accounts")}
    if "ix_user_accounts_email" not in indexes:
        op.create_index("ix_user_accounts_email", "user_accounts", ["email"], unique=True)


def downgrade():
    indexes = {index["name"] for index in inspect(op.get_bind()).get_indexes("user_accounts")}
    if "ix_user_accounts_email" in indexes:
        op.drop_index("ix_user_accounts_email", table_name="user_accounts")
    columns = {column["name"] for column in inspect(op.get_bind()).get_columns("user_accounts")}
    if "email" in columns:
        op.drop_column("user_accounts", "email")
