"""Quarantine auto-extracted lab records until explicit source-linked review."""
from alembic import op
import sqlalchemy as sa

revision = '018'
down_revision = '017'
branch_labels = depends_on = None


def upgrade():
    op.add_column('reports', sa.Column('lab_drafts', sa.JSON(none_as_null=True), nullable=True))
    op.add_column('reports', sa.Column('lab_review', sa.JSON(none_as_null=True), nullable=True))
    op.add_column('reports', sa.Column('lab_reviewed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint('reports_lab_review_pair_check', 'reports', '(lab_reviewed_at IS NULL) = (lab_review IS NULL)')


def downgrade():
    # Older code trusts automatic measurements. Do not silently re-expose them
    # or destroy review receipts; operator must use a reviewed data rollback.
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM reports WHERE lab_drafts IS NOT NULL OR lab_review IS NOT NULL)
        OR EXISTS (SELECT 1 FROM report_values) OR EXISTS (SELECT 1 FROM timeline_events) THEN
        RAISE EXCEPTION 'Lab review downgrade blocked: preserve evidence and review data before rollback';
        END IF; END $$;""")
    op.drop_constraint('reports_lab_review_pair_check', 'reports', type_='check')
    op.drop_column('reports', 'lab_reviewed_at')
    op.drop_column('reports', 'lab_review')
    op.drop_column('reports', 'lab_drafts')
