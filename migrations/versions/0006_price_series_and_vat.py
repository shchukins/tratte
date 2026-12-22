"""Store verified price series per chain and receipt-level VAT totals."""

import sqlalchemy as sa
from alembic import op

revision = "0006_price_series_and_vat"
down_revision = "0005_receipt_item_details"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("receipt_items", sa.Column("price_history_name", sa.Text()))
    op.create_table(
        "store_price_aliases",
        sa.Column("store", sa.String(100), primary_key=True),
        sa.Column("source_name", sa.Text(), primary_key=True),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("expected_ean13", sa.String(13)),
    )
    op.create_table(
        "receipt_vat",
        sa.Column(
            "receipt_id",
            sa.Integer(),
            sa.ForeignKey("receipts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("amounts", sa.JSON(), nullable=False),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("REVOKE ALL ON store_price_aliases, receipt_vat FROM PUBLIC")


def downgrade():
    op.drop_table("receipt_vat")
    op.drop_table("store_price_aliases")
    op.drop_column("receipt_items", "price_history_name")
