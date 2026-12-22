"""Store additional parsed fiscal line fields."""

import sqlalchemy as sa
from alembic import op

revision = "0005_receipt_item_details"
down_revision = "0004_analytical_marts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "receipt_item_details",
        sa.Column(
            "item_id",
            sa.Integer(),
            sa.ForeignKey("receipt_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("parser_version", sa.Integer(), nullable=False),
        sa.Column("vat_rate", sa.String(30)),
        sa.Column("subject_type", sa.String(30)),
        sa.Column("settlement_method", sa.String(30)),
        sa.Column("name_marker", sa.String(4)),
        sa.Column("marking_status", sa.String(4)),
        sa.Column("ean13", sa.String(13)),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("REVOKE ALL ON receipt_item_details FROM PUBLIC")


def downgrade():
    op.drop_table("receipt_item_details")
