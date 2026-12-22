"""Keep the fiscal operation alongside VAT evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0007_vat_operation"
down_revision = "0006_price_series_and_vat"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("receipt_vat", sa.Column("operation_type", sa.String(40)))


def downgrade():
    op.drop_column("receipt_vat", "operation_type")
