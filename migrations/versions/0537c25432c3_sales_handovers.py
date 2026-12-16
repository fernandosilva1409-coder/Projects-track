"""sales handovers

Revision ID: 0537c25432c3
Revises: 6dfd4fffa897
Create Date: 2026-12-16 07:38:15.360562

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0537c25432c3'
down_revision = '6dfd4fffa897'
branch_labels = None
depends_on = None


def upgrade():
    # Safe to re-run after a partial upgrade: an earlier version of this
    # migration created the tables and then failed, so skip what exists.
    # The user column is added with a plain ALTER TABLE: batch mode would
    # drop and recreate "user", which foreign keys referencing it forbid.
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    user_cols = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('user')}

    if 'handover' not in existing:
      op.create_table('handover',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('customer_id', sa.Integer(), nullable=False),
    sa.Column('template_id', sa.Integer(), nullable=True),
    sa.Column('project_name', sa.String(length=200), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('sales_owner_id', sa.Integer(), nullable=True),
    sa.Column('proposed_pm_id', sa.Integer(), nullable=True),
    sa.Column('contract_reference', sa.String(length=120), nullable=True),
    sa.Column('effort_man_days', sa.Numeric(precision=10, scale=2), nullable=True),
    sa.Column('man_day_rate', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('fixed_price', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('currency', sa.String(length=3), nullable=True),
    sa.Column('payment_terms', sa.String(length=200), nullable=True),
    sa.Column('contract_start', sa.Date(), nullable=True),
    sa.Column('contract_end', sa.Date(), nullable=True),
    sa.Column('sharepoint_url', sa.String(length=500), nullable=True),
    sa.Column('expected_start', sa.Date(), nullable=True),
    sa.Column('target_go_live', sa.Date(), nullable=True),
    sa.Column('scope', sa.Text(), nullable=True),
    sa.Column('customer_contacts', sa.Text(), nullable=True),
    sa.Column('sites_cmos', sa.Text(), nullable=True),
    sa.Column('commitments', sa.Text(), nullable=True),
    sa.Column('risks', sa.Text(), nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('submitted_at', sa.DateTime(), nullable=True),
    sa.Column('submitted_by_id', sa.Integer(), nullable=True),
    sa.Column('approved_by_id', sa.Integer(), nullable=True),
    sa.Column('approved_at', sa.DateTime(), nullable=True),
    sa.Column('sent_at', sa.DateTime(), nullable=True),
    sa.Column('signed_date', sa.Date(), nullable=True),
    sa.Column('project_id', sa.Integer(), nullable=True),
    sa.Column('handed_over_at', sa.DateTime(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('created_by_id', sa.Integer(), nullable=True),
    sa.ForeignKeyConstraint(['approved_by_id'], ['user.id'], ),
    sa.ForeignKeyConstraint(['created_by_id'], ['user.id'], ),
    sa.ForeignKeyConstraint(['customer_id'], ['customer.id'], ),
    sa.ForeignKeyConstraint(['project_id'], ['project.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['proposed_pm_id'], ['user.id'], ),
    sa.ForeignKeyConstraint(['sales_owner_id'], ['user.id'], ),
    sa.ForeignKeyConstraint(['submitted_by_id'], ['user.id'], ),
    sa.ForeignKeyConstraint(['template_id'], ['project_template.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    if 'handover_event' not in existing:
      op.create_table('handover_event',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('handover_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('action', sa.String(length=30), nullable=False),
    sa.Column('comment', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['handover_id'], ['handover.id'], ),
    sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    if 'handover_file' not in existing:
      op.create_table('handover_file',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('handover_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('description', sa.String(length=300), nullable=True),
    sa.Column('original_name', sa.String(length=300), nullable=False),
    sa.Column('stored_name', sa.String(length=100), nullable=False),
    sa.Column('size', sa.Integer(), nullable=True),
    sa.Column('uploaded_by_id', sa.Integer(), nullable=True),
    sa.Column('uploaded_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['handover_id'], ['handover.id'], ),
    sa.ForeignKeyConstraint(['uploaded_by_id'], ['user.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('stored_name')
    )
    if 'can_approve_contracts' not in user_cols:
        op.add_column('user', sa.Column('can_approve_contracts', sa.Boolean(), nullable=False,
                                        server_default=sa.false()))


def downgrade():
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_column('user', 'can_approve_contracts')

    op.drop_table('handover_file')
    op.drop_table('handover_event')
    op.drop_table('handover')
    # ### end Alembic commands ###
