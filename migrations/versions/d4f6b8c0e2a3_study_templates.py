"""Study templates and batches (FASE 11.10).

Revision ID: d4f6b8c0e2a3
Revises: c3e5a7b9d1f2
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'd4f6b8c0e2a3'
down_revision = 'c3e5a7b9d1f2'
branch_labels = None
depends_on = None

J = postgresql.JSONB(astext_type=sa.Text())
U = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        'study_templates',
        sa.Column('id', U, nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('source_graph_id', U, nullable=True),
        sa.Column('project_id', U, nullable=True),
        sa.Column('body', J, nullable=False),
        sa.Column('parameters', J, nullable=True),
        sa.Column('slots', J, nullable=True),
        sa.Column('meta', J, nullable=True),
        sa.ForeignKeyConstraint(['source_graph_id'], ['design_graphs.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_unique_constraint('study_templates_id_key', 'study_templates', ['id'])
    op.create_index('ix_study_templates_source_graph_id', 'study_templates', ['source_graph_id'])
    op.create_table(
        'study_batches',
        sa.Column('id', U, nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('template_id', U, nullable=True),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('items', J, nullable=True),
        sa.Column('settings', J, nullable=True),
        sa.ForeignKeyConstraint(['template_id'], ['study_templates.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_unique_constraint('study_batches_id_key', 'study_batches', ['id'])
    op.create_index('ix_study_batches_template_id', 'study_batches', ['template_id'])


def downgrade():
    op.drop_index('ix_study_batches_template_id', table_name='study_batches')
    op.drop_table('study_batches')
    op.drop_index('ix_study_templates_source_graph_id', table_name='study_templates')
    op.drop_table('study_templates')
