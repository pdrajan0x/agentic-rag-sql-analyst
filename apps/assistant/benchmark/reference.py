"""Calculate expected values from source records without using Ask or reporting queries."""

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from apps.commerce.models import OrderItem, Refund, ReturnRequest, Shipment


IST = ZoneInfo("Asia/Kolkata")
ZERO = Decimal(0)
RETURN_EDITIONS = (
    (date(2025, 1, 1), 1, 10),
    (date(2025, 7, 1), 2, 7),
    (date(2026, 1, 1), 3, 14),
)


class Reference:
    def __init__(self, dataset):
        scope = {"workspace_id": dataset.workspace_id}
        self.snapshot = dataset.snapshot
        self.net = defaultdict(Decimal)
        self.refunded_lines = Counter()
        refunds = defaultdict(Decimal)
        for line_id, amount in Refund.objects.filter(
            **scope, status="succeeded", recorded_at__lte=self.snapshot,
        ).values_list("order_item_id", "amount").iterator():
            refunds[line_id] += amount
        for pk, city, placed, category, quantity, price, discount in OrderItem.objects.filter(
            **scope, order__status="completed", order__placed_at__lte=self.snapshot,
        ).values_list(
            "pk", "order__shipping_city", "order__placed_at", "category_slug",
            "quantity", "unit_price", "line_discount",
        ).iterator():
            month = placed.astimezone(IST).month
            self.net[month, city, category] += quantity * price - discount - refunds.get(pk, ZERO)
            self.refunded_lines[month, city] += pk in refunds

        self.returns = defaultdict(list)
        deliveries = dict(Shipment.objects.filter(**scope).values_list("order_id", "delivered_at"))
        for city, placed, order_id, submitted in ReturnRequest.objects.filter(
            **scope, status="approved", decided_at__lte=self.snapshot,
            order_item__category_slug="electronics", order_item__order__placed_at__lte=self.snapshot,
        ).values_list(
            "order_item__order__shipping_city", "order_item__order__placed_at",
            "order_item__order_id", "submitted_at",
        ).iterator():
            self.returns[placed.astimezone(IST).month, city].append((placed, deliveries.get(order_id), submitted))

    def comparison(self, prior, current, city, category):
        before_key, after_key = (prior, city, category), (current, city, category)
        if before_key not in self.net and after_key not in self.net:
            return ()
        before, after = self.net.get(before_key, ZERO), self.net.get(after_key, ZERO)
        change = after - before
        percent = (change * 100 / before).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if before else None
        return ((city, before, after, change, percent),)

    def joined_value(self, month, city, measure):
        if measure == "refunded_lines":
            return self.refunded_lines[month, city]
        return sum(amount for (period, location, _), amount in self.net.items() if (period, location) == (month, city))

    def return_timing(self, month, city):
        late = on_time = review = 0
        citations = set()
        for placed, delivered, submitted in self.returns[month, city]:
            if delivered is None or delivered > self.snapshot or delivered < placed or submitted < delivered:
                review += 1
                continue
            delivery_day = delivered.astimezone(IST).date()
            submitted_day = submitted.astimezone(IST).date()
            _, version, days = next(edition for edition in reversed(RETURN_EDITIONS) if delivery_day >= edition[0])
            if (submitted_day - delivery_day).days > days:
                late += 1
            else:
                on_time += 1
            citations.add(("RET-ELEC", version, "3. Standard window"))
        return (late, on_time, review), citations
