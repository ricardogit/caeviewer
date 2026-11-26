"""Manufacturing digital twin (FASE 11.6): scans of real parts.

Revision ID: c3e5a7b9d1f2
Revises: b5e7d9f1a3c6
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'c3e5a7b9d1f2'
down_revision = 'b5e7d9f1a3c6'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'twin_scans',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('graph_id', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('fmt', sa.String(length=16), nullable=True),
        sa.Column('original_filename', sa.String(length=500), nullable=True),
        sa.Column('units', sa.String(length=8), nullable=False),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.Column('size_bytes', sa.BigInteger(), nullable=True),
        sa.Column('n_points', sa.Integer(), nullable=True),
        sa.Column('bbox', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('file_uri', sa.String(length=1000), nullable=False),
        sa.Column('points_uri', sa.String(length=1000), nullable=False),
        sa.Column('summary', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.ForeignKeyConstraint(['graph_id'], ['design_graphs.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_unique_constraint('twin_scans_id_key', 'twin_scans', ['id'])   # BaseModel.id unique=True
    op.create_index('ix_twin_scans_graph_id', 'twin_scans', ['graph_id'])
    op.create_index('ix_twin_scans_sha256', 'twin_scans', ['sha256'])


def downgrade():
    op.drop_index('ix_twin_scans_sha256', table_name='twin_scans')
    op.drop_index('ix_twin_scans_graph_id', table_name='twin_scans')
    op.drop_table('twin_scans')
