REPORTING_SCHEMA = "reporting"

REPORTING_COLUMNS = {
    "order_lines": {
        "line_id": "BIGINT",
        "city": "VARCHAR",
        "placed_at": "TIMESTAMPTZ",
        "order_status": "VARCHAR",
        "category_slug": "VARCHAR",
        "quantity": "INT",
        "unit_price": "DECIMAL",
        "line_discount": "DECIMAL",
    },
    "refund_allocations": {
        "line_id": "BIGINT",
        "amount": "DECIMAL",
        "recorded_at": "TIMESTAMPTZ",
    },
}
