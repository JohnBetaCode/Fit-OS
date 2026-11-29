"""photo kind (body | meal), pose and analysis

Revision ID: c4e1a7d2b9f3
Revises: fd08e17bcfba
Create Date: 2026-11-29 10:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = 'c4e1a7d2b9f3'
down_revision = 'fd08e17bcfba'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('progress_photos', schema=None) as batch_op:
        batch_op.add_column(sa.Column('kind', sa.String(length=8), server_default='body', nullable=False))
        batch_op.add_column(sa.Column('pose', sa.String(length=8), nullable=True))
        batch_op.add_column(sa.Column('analysis', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('analyzed_at', sa.DateTime(), nullable=True))
        batch_op.create_index(batch_op.f('ix_progress_photos_kind'), ['kind'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('progress_photos', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_progress_photos_kind'))
        batch_op.drop_column('analyzed_at')
        batch_op.drop_column('analysis')
        batch_op.drop_column('pose')
        batch_op.drop_column('kind')
