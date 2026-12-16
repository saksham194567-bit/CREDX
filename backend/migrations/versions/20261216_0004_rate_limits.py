"""Add persistent hashed-key rate limit events.

Revision ID: 20261216_0004
Revises: 20261216_0003
"""
from alembic import op
from app.models import RateLimitEvent

revision = "20261216_0004"
down_revision = "20261216_0003"
branch_labels = None
depends_on = None

def upgrade():
    RateLimitEvent.__table__.create(bind=op.get_bind(), checkfirst=True)

def downgrade():
    pass
