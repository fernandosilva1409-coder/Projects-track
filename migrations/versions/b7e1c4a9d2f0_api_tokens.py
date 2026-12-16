"""api tokens for the MCP endpoint

Revision ID: b7e1c4a9d2f0
Revises: 0537c25432c3
Create Date: 2026-12-16 14:20:00

"""
from alembic import op
import sqlalchemy as sa


revision = 'b7e1c4a9d2f0'
down_revision = '0537c25432c3'
branch_labels = None
depends_on = None


def upgrade():
    # Only creates a new table: no existing table is altered or recreated.
    # Skips if it already exists, so a re-run after a partial upgrade is safe.
    if 'api_token' in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        'api_token',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('prefix', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('created_by_id', sa.Integer(), nullable=True),
        sa.Column('last_used_at', sa.DateTime(), nullable=True),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['created_by_id'], ['user.id'], name='fk_api_token_created_by', ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('token_hash', name='uq_api_token_hash'),
    )


def downgrade():
    op.drop_table('api_token')
