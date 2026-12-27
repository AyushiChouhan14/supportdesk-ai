"""store catalog and orders with composite tenant keys

Revision ID: 6ba5d65bbbbb
Revises: 592eae927fe8
Create Date: 2026-12-27 20:20:41.418204

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6ba5d65bbbbb'
down_revision: Union[str, None] = '592eae927fe8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ORDER_STATUSES = "'placed', 'packed', 'shipped', 'out_for_delivery', 'delivered', 'cancelled'"


def upgrade() -> None:
    # products: new columns, backfilled for rows created before this revision
    op.add_column('products', sa.Column('sku', sa.String(length=64), nullable=True))
    op.add_column('products', sa.Column('description', sa.Text(), server_default='', nullable=False))
    op.add_column('products', sa.Column('image_url', sa.String(length=255), nullable=True))
    op.execute("UPDATE products SET sku = 'LEGACY-' || replace(id::text, '-', '') WHERE sku IS NULL")
    op.alter_column('products', 'sku', nullable=False)
    op.create_unique_constraint('uq_products_tenant_id_id', 'products', ['tenant_id', 'id'])
    op.create_unique_constraint('uq_products_tenant_sku', 'products', ['tenant_id', 'sku'])
    op.create_check_constraint('ck_products_price_non_negative', 'products', 'price_paise >= 0')

    # product_variants
    op.add_column('product_variants', sa.Column('position', sa.Integer(), server_default='0', nullable=False))
    op.create_unique_constraint('uq_product_variants_tenant_id_id', 'product_variants', ['tenant_id', 'id'])
    op.drop_constraint('product_variants_product_id_fkey', 'product_variants', type_='foreignkey')
    op.create_foreign_key(
        'fk_product_variants_tenant_product', 'product_variants', 'products',
        ['tenant_id', 'product_id'], ['tenant_id', 'id'], ondelete='CASCADE',
    )
    op.create_check_constraint('ck_product_variants_stock_non_negative', 'product_variants', 'stock >= 0')

    # orders
    op.add_column('orders', sa.Column('order_number', sa.String(length=32), nullable=True))
    op.add_column('orders', sa.Column('placed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.add_column('orders', sa.Column('packed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('orders', sa.Column('shipped_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('orders', sa.Column('out_for_delivery_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('orders', sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE orders SET order_number = 'LEGACY-' || upper(left(replace(id::text, '-', ''), 12)), "
        "placed_at = coalesce(delivered_at - interval '4 days', placed_at) "
        "WHERE order_number IS NULL"
    )
    op.alter_column('orders', 'order_number', nullable=False)
    op.create_unique_constraint('uq_orders_tenant_id_id', 'orders', ['tenant_id', 'id'])
    op.create_unique_constraint('uq_orders_tenant_order_number', 'orders', ['tenant_id', 'order_number'])
    op.drop_constraint('orders_customer_id_fkey', 'orders', type_='foreignkey')
    op.create_foreign_key(
        'fk_orders_tenant_customer', 'orders', 'users',
        ['tenant_id', 'customer_id'], ['tenant_id', 'id'], ondelete='CASCADE',
    )
    op.create_check_constraint('ck_orders_status', 'orders', f'status IN ({ORDER_STATUSES})')
    op.create_check_constraint('ck_orders_total_non_negative', 'orders', 'total_paise >= 0')
    op.create_check_constraint(
        'ck_orders_delivered_at', 'orders', "status <> 'delivered' OR delivered_at IS NOT NULL"
    )
    op.create_check_constraint(
        'ck_orders_cancelled_at', 'orders', "status <> 'cancelled' OR cancelled_at IS NOT NULL"
    )
    op.create_index('ix_orders_tenant_customer_placed', 'orders', ['tenant_id', 'customer_id', 'placed_at'], unique=False)

    # order_items
    op.add_column('order_items', sa.Column('position', sa.Integer(), server_default='0', nullable=False))
    op.drop_constraint('order_items_order_id_fkey', 'order_items', type_='foreignkey')
    op.drop_constraint('order_items_variant_id_fkey', 'order_items', type_='foreignkey')
    op.create_foreign_key(
        'fk_order_items_tenant_order', 'order_items', 'orders',
        ['tenant_id', 'order_id'], ['tenant_id', 'id'], ondelete='CASCADE',
    )
    op.create_foreign_key(
        'fk_order_items_tenant_variant', 'order_items', 'product_variants',
        ['tenant_id', 'variant_id'], ['tenant_id', 'id'], ondelete='RESTRICT',
    )
    op.create_check_constraint('ck_order_items_quantity_positive', 'order_items', 'quantity > 0')
    op.create_check_constraint('ck_order_items_price_non_negative', 'order_items', 'price_paise >= 0')
    op.create_index('ix_order_items_tenant_variant', 'order_items', ['tenant_id', 'variant_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_order_items_tenant_variant', table_name='order_items')
    op.drop_constraint('ck_order_items_price_non_negative', 'order_items', type_='check')
    op.drop_constraint('ck_order_items_quantity_positive', 'order_items', type_='check')
    op.drop_constraint('fk_order_items_tenant_variant', 'order_items', type_='foreignkey')
    op.drop_constraint('fk_order_items_tenant_order', 'order_items', type_='foreignkey')
    op.create_foreign_key(
        'order_items_variant_id_fkey', 'order_items', 'product_variants',
        ['variant_id'], ['id'], ondelete='RESTRICT',
    )
    op.create_foreign_key(
        'order_items_order_id_fkey', 'order_items', 'orders', ['order_id'], ['id'], ondelete='CASCADE'
    )
    op.drop_column('order_items', 'position')

    op.drop_index('ix_orders_tenant_customer_placed', table_name='orders')
    op.drop_constraint('ck_orders_cancelled_at', 'orders', type_='check')
    op.drop_constraint('ck_orders_delivered_at', 'orders', type_='check')
    op.drop_constraint('ck_orders_total_non_negative', 'orders', type_='check')
    op.drop_constraint('ck_orders_status', 'orders', type_='check')
    op.drop_constraint('fk_orders_tenant_customer', 'orders', type_='foreignkey')
    op.create_foreign_key(
        'orders_customer_id_fkey', 'orders', 'users', ['customer_id'], ['id'], ondelete='CASCADE'
    )
    op.drop_constraint('uq_orders_tenant_order_number', 'orders', type_='unique')
    op.drop_constraint('uq_orders_tenant_id_id', 'orders', type_='unique')
    op.drop_column('orders', 'cancelled_at')
    op.drop_column('orders', 'out_for_delivery_at')
    op.drop_column('orders', 'shipped_at')
    op.drop_column('orders', 'packed_at')
    op.drop_column('orders', 'placed_at')
    op.drop_column('orders', 'order_number')

    op.drop_constraint('ck_product_variants_stock_non_negative', 'product_variants', type_='check')
    op.drop_constraint('fk_product_variants_tenant_product', 'product_variants', type_='foreignkey')
    op.create_foreign_key(
        'product_variants_product_id_fkey', 'product_variants', 'products',
        ['product_id'], ['id'], ondelete='CASCADE',
    )
    op.drop_constraint('uq_product_variants_tenant_id_id', 'product_variants', type_='unique')
    op.drop_column('product_variants', 'position')

    op.drop_constraint('ck_products_price_non_negative', 'products', type_='check')
    op.drop_constraint('uq_products_tenant_sku', 'products', type_='unique')
    op.drop_constraint('uq_products_tenant_id_id', 'products', type_='unique')
    op.drop_column('products', 'image_url')
    op.drop_column('products', 'description')
    op.drop_column('products', 'sku')
