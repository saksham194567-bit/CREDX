"""Add shop-scoped persisted notifications.

Revision ID: 20261216_0005
Revises: 20261216_0004
"""
from alembic import op
from app.models import ShopNotification

revision = "20261216_0005"
down_revision = "20261216_0004"
branch_labels = None
depends_on = None

def upgrade():
    ShopNotification.__table__.create(bind=op.get_bind(), checkfirst=True)

def downgrade():
    pass
