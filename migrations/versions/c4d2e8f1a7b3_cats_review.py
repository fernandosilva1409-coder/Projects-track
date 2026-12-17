"""CATS review module tables

Revision ID: c4d2e8f1a7b3
Revises: b7e1c4a9d2f0
Create Date: 2026-12-17 17:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = 'c4d2e8f1a7b3'
down_revision = 'b7e1c4a9d2f0'
branch_labels = None
depends_on = None


def upgrade():
    # Only creates new tables: no existing table is altered or recreated.
    # Each table is skipped if it exists, so a re-run after a partial upgrade is safe.
    existing = set(sa.inspect(op.get_bind()).get_table_names())

    if 'cats_order' not in existing:
        op.create_table(
            'cats_order',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('project', sa.String(length=60), nullable=False),
            sa.Column('project_text', sa.String(length=255), nullable=False),
            sa.Column('subproject', sa.String(length=60), nullable=False),
            sa.Column('subproject_text', sa.String(length=255), nullable=False),
            sa.Column('contract_position', sa.String(length=60), nullable=False),
            sa.Column('contract_position_text', sa.String(length=255), nullable=False),
            sa.Column('product', sa.String(length=60), nullable=False),
            sa.Column('activity', sa.String(length=60), nullable=False),
            sa.Column('allowed', sa.Boolean(), nullable=False),
            sa.Column('category_override', sa.String(length=20), nullable=True),
            sa.Column('needs_review', sa.Boolean(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('project', 'subproject', 'contract_position', name='uq_cats_order'),
        )

    if 'cats_rule' not in existing:
        op.create_table(
            'cats_rule',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('scope', sa.String(length=10), nullable=False),
            sa.Column('order_id', sa.Integer(), nullable=True),
            sa.Column('category', sa.String(length=20), nullable=True),
            sa.Column('user_id', sa.Integer(), nullable=True),
            sa.Column('min_hours', sa.Float(), nullable=True),
            sa.Column('max_hours', sa.Float(), nullable=True),
            sa.Column('min_pct', sa.Float(), nullable=True),
            sa.Column('max_pct', sa.Float(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['order_id'], ['cats_order.id'], name='fk_cats_rule_order', ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['user_id'], ['user.id'], name='fk_cats_rule_user', ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
        )

    if 'cats_upload' not in existing:
        op.create_table(
            'cats_upload',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('period', sa.String(length=7), nullable=False),
            sa.Column('filename', sa.String(length=255), nullable=True),
            sa.Column('row_count', sa.Integer(), nullable=False),
            sa.Column('total_hours', sa.Float(), nullable=False),
            sa.Column('uploaded_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['user_id'], ['user.id'], name='fk_cats_upload_user', ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index('ix_cats_upload_user_id', 'cats_upload', ['user_id'])

    if 'cats_entry' not in existing:
        op.create_table(
            'cats_entry',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('upload_id', sa.Integer(), nullable=False),
            sa.Column('date', sa.Date(), nullable=False),
            sa.Column('contract_position', sa.String(length=60), nullable=False),
            sa.Column('contract_position_text', sa.String(length=255), nullable=False),
            sa.Column('project', sa.String(length=60), nullable=False),
            sa.Column('project_text', sa.String(length=255), nullable=False),
            sa.Column('subproject', sa.String(length=60), nullable=False),
            sa.Column('subproject_text', sa.String(length=255), nullable=False),
            sa.Column('product', sa.String(length=60), nullable=False),
            sa.Column('product_text', sa.String(length=255), nullable=False),
            sa.Column('activity', sa.String(length=60), nullable=False),
            sa.Column('activity_text', sa.String(length=255), nullable=False),
            sa.Column('ticket', sa.String(length=120), nullable=False),
            sa.Column('ticket_system', sa.String(length=60), nullable=False),
            sa.Column('comment', sa.Text(), nullable=False),
            sa.Column('hours', sa.Float(), nullable=False),
            sa.Column('category', sa.String(length=20), nullable=False),
            sa.Column('corrected_subproject', sa.String(length=60), nullable=True),
            sa.Column('corrected_subproject_text', sa.String(length=255), nullable=True),
            sa.Column('corrected_contract_position', sa.String(length=60), nullable=True),
            sa.Column('corrected_product', sa.String(length=60), nullable=True),
            sa.Column('corrected_activity', sa.String(length=60), nullable=True),
            sa.Column('dismissed', sa.Boolean(), nullable=False),
            sa.ForeignKeyConstraint(['upload_id'], ['cats_upload.id'], name='fk_cats_entry_upload', ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index('ix_cats_entry_upload_id', 'cats_entry', ['upload_id'])

    if 'cats_review_summary' not in existing:
        op.create_table(
            'cats_review_summary',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('period', sa.String(length=7), nullable=False),
            sa.Column('total_hours', sa.Float(), nullable=False),
            sa.Column('billable_pct', sa.Integer(), nullable=False),
            sa.Column('flagged_count', sa.Integer(), nullable=False),
            sa.Column('reclass_count', sa.Integer(), nullable=False),
            sa.Column('reviewed_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['user_id'], ['user.id'], name='fk_cats_review_summary_user', ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('user_id', 'period', name='uq_cats_review_summary'),
        )


def downgrade():
    for t in ('cats_review_summary', 'cats_entry', 'cats_upload', 'cats_rule', 'cats_order'):
        op.drop_table(t)
