from django.db import migrations


EXTRA_KEYS = {
    ("orders", "shipping_address_id"): "customer_id",
    ("refunds", "order_item_id"): "order_id",
    ("refunds", "payment_id"): "order_id",
}


def scoped_relations(apps):
    for model in apps.get_app_config("commerce").get_models():
        source = model._meta.db_table
        for field in model._meta.local_fields:
            target = field.related_model
            if not target or target._meta.app_label != "commerce":
                continue
            extra = EXTRA_KEYS.get((source, field.column))
            source_columns = ["workspace_id"]
            target_columns = ["workspace_id"]
            if extra:
                source_columns.append(extra)
                target_columns.append(extra)
            source_columns.append(field.column)
            target_columns.append("id")
            name = f"{source}_{field.name}_workspace_fk"
            yield source, name, source_columns, target._meta.db_table, target_columns


def add_workspace_keys(apps, schema_editor):
    quote = schema_editor.quote_name
    for table, name, columns, target, keys in scoped_relations(apps):
        source_sql = ", ".join(map(quote, columns))
        target_sql = ", ".join(map(quote, keys))
        schema_editor.execute(
            f"ALTER TABLE {quote(table)} ADD CONSTRAINT {quote(name)} "
            f"FOREIGN KEY ({source_sql}) REFERENCES {quote(target)} ({target_sql})"
        )


def drop_workspace_keys(apps, schema_editor):
    quote = schema_editor.quote_name
    for table, name, *_ in scoped_relations(apps):
        schema_editor.execute(f"ALTER TABLE {quote(table)} DROP CONSTRAINT {quote(name)}")


CREATE_SNAPSHOT_TRIGGERS = """
CREATE FUNCTION commerce_reject_snapshot_change() RETURNS trigger
LANGUAGE plpgsql AS $body$
BEGIN
    RAISE check_violation USING MESSAGE = 'Order-time snapshots are immutable.';
END;
$body$;

CREATE TRIGGER order_snapshot_immutable BEFORE UPDATE ON orders FOR EACH ROW
WHEN (
    (OLD.workspace_id, OLD.customer_id, OLD.shipping_address_id, OLD.shipping_city, OLD.placed_at)
    IS DISTINCT FROM
    (NEW.workspace_id, NEW.customer_id, NEW.shipping_address_id, NEW.shipping_city, NEW.placed_at)
)
EXECUTE FUNCTION commerce_reject_snapshot_change();

CREATE TRIGGER order_item_snapshot_immutable BEFORE UPDATE ON order_items FOR EACH ROW
WHEN (
    (OLD.workspace_id, OLD.order_id, OLD.variant_id, OLD.category_slug, OLD.category_name,
     OLD.quantity, OLD.unit_price, OLD.line_discount)
    IS DISTINCT FROM
    (NEW.workspace_id, NEW.order_id, NEW.variant_id, NEW.category_slug, NEW.category_name,
     NEW.quantity, NEW.unit_price, NEW.line_discount)
)
EXECUTE FUNCTION commerce_reject_snapshot_change();
"""

DROP_SNAPSHOT_TRIGGERS = """
DROP TRIGGER order_item_snapshot_immutable ON order_items;
DROP TRIGGER order_snapshot_immutable ON orders;
DROP FUNCTION commerce_reject_snapshot_change();
"""


class Migration(migrations.Migration):
    dependencies = [("commerce", "0001_initial")]

    operations = [
        migrations.RunPython(add_workspace_keys, drop_workspace_keys),
        migrations.RunSQL(CREATE_SNAPSHOT_TRIGGERS, DROP_SNAPSHOT_TRIGGERS),
    ]
