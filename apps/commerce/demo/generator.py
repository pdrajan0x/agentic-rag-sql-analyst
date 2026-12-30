from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from random import Random

from faker import Faker

from apps.commerce import models as m

from .profiles import CITIES, SNAPSHOT, local_date
from .scenarios import create_references, seed_primary


class CommerceGenerator:
    def __init__(self, workspace, profile, seed):
        self.workspace = workspace
        self.profile = profile
        self.random = Random(seed)
        self.fake = Faker("en_IN")
        self.fake.seed_instance(seed)
        self.refs = create_references(workspace)
        self.totals = defaultdict(Decimal)
        self.items_by_order = defaultdict(list)

    def row(self, model, **fields):
        return model(workspace=self.workspace, **fields)

    def bulk(self, model, rows):
        return model.objects.bulk_create(rows, batch_size=1_000)

    def count(self, full_count):
        return self.profile.scale(full_count)

    def generate(self):
        seed_primary(self.workspace, self.refs, expanded=bool(self.profile.business_row_target))
        if not self.profile.business_row_target:
            return
        self.create_catalog()
        orders = self.create_sales()
        self.create_finance(orders)
        self.create_support(self.create_shipping(orders))
        self.create_inventory()
        self.create_procurement()

    def create_catalog(self):
        self.brands = self.bulk(m.Brand, [
            self.row(m.Brand, name=f"{self.fake.first_name()} Studio {index}")
            for index in range(self.count(60))
        ])
        self.customers = self.bulk(m.Customer, [
            self.row(
                m.Customer, code=f"customer-{index}", name=self.fake.name(),
                segment=self.refs.segment, joined_at=local_date(1, 1, 0),
            )
            for index in range(self.count(5_200))
        ])
        self.addresses = self.bulk(m.Address, [
            self.row(
                m.Address, customer=customer, label="Home", city=CITIES[index % len(CITIES)],
                region=CITIES[index % len(CITIES)], postal_code=f"{400000 + index % 5000}",
            )
            for index, customer in enumerate(self.customers)
        ])
        categories = list(self.refs.categories.values())
        self.products = self.bulk(m.Product, [
            self.row(
                m.Product, code=f"product-{index}", name=f"{categories[index % len(categories)].name} item {index}",
                category=categories[index % len(categories)], brand=self.brands[index % len(self.brands)],
            )
            for index in range(self.count(2_000))
        ])
        self.variants = self.bulk(m.ProductVariant, [
            self.row(
                m.ProductVariant, product=product, sku=f"sku-{index}-{variation}",
                label=("Standard", "Premium")[variation], price=self.random.randrange(200, 4001, 25),
            )
            for index, product in enumerate(self.products)
            for variation in range(2)
        ])
        self.bulk(m.Wishlist, [
            self.row(
                m.Wishlist, customer=self.customers[index], variant=self.random.choice(self.variants),
                added_at=local_date(2 + index % 10, 5),
            )
            for index in range(self.count(1_600))
        ])
        self.bulk(m.Review, [
            self.row(
                m.Review, customer=self.customers[(index + index // len(self.products)) % len(self.customers)],
                product=self.products[index % len(self.products)], rating=self.random.randint(2, 5),
                body="Synthetic product experience.", posted_at=local_date(2 + index % 11, 8),
            )
            for index in range(self.count(8_900))
        ])

    def create_sales(self):
        months = (1, 2, 3, 4, 5, 6, 7, 8, 9, 12)
        month_weights = (6, 6, 7, 7, 8, 7, 8, 9, 11, 21)
        order_count = self.count(13_000)
        order_months = (*months, *self.random.choices(months, weights=month_weights, k=order_count - len(months)))
        orders = []
        for index, month in enumerate(order_months):
            address = self.random.choice(self.addresses)
            status = {
                0: m.Order.Status.CANCELLED,
                1: m.Order.Status.PENDING,
            }.get(index % 13, m.Order.Status.COMPLETED)
            orders.append(self.row(
                m.Order, reference=f"order-{index}", customer_id=address.customer_id,
                shipping_address=address, shipping_city=address.city,
                placed_at=local_date(month, self.random.randint(2, 18)), status=status,
            ))
        self.bulk(m.Order, orders)
        lines = []
        for index, order in enumerate(orders):
            for variant in self.random.sample(self.variants, 1 if index % 6 == 0 else 2):
                category = variant.product.category
                quantity = self.random.randint(1, 3)
                discount = 50 if index % 5 == 0 else 0
                line = self.row(
                    m.OrderItem, order=order, variant=variant, category_slug=category.slug,
                    category_name=category.name, quantity=quantity, unit_price=variant.price,
                    line_discount=discount,
                )
                lines.append(line)
                self.totals[order.pk] += quantity * variant.price - discount
                self.items_by_order[order.pk].append(line)
        self.bulk(m.OrderItem, lines)

        carts = self.bulk(m.Cart, [
            self.row(
                m.Cart, customer=self.random.choice(self.customers), reference=f"cart-{index}",
                created_at=local_date(1 + index % 12, 1),
            )
            for index in range(self.count(2_500))
        ])
        self.bulk(m.CartItem, [
            self.row(m.CartItem, cart=cart, variant=variant, quantity=1)
            for cart in carts
            for variant in self.random.sample(self.variants, 2)
        ])
        discounts = self.bulk(m.Discount, [
            self.row(
                m.Discount, name=f"Sale offer {index}", percentage=5 + index % 25,
                starts_at=local_date(1 + index % 12, 1),
                ends_at=local_date(1 + index % 12, 25),
            )
            for index in range(max(1, self.count(120)))
        ])
        self.bulk(m.Coupon, [
            self.row(m.Coupon, code=f"OFFER-{index:04}", discount=discount, usage_limit=100)
            for index, discount in enumerate(discounts)
        ])
        return [order for order in orders if order.status == m.Order.Status.COMPLETED]

    def create_finance(self, orders):
        payments = self.bulk(m.Payment, [
            self.row(
                m.Payment, order=order, reference=f"payment-{index}",
                amount=self.totals[order.pk], status=m.FinanceStatus.SUCCEEDED, recorded_at=order.placed_at,
            )
            for index, order in enumerate(orders)
        ])
        self.bulk(m.Invoice, [
            self.row(
                m.Invoice, order=order, reference=f"invoice-{index}", subtotal=self.totals[order.pk],
                tax=(self.totals[order.pk] * Decimal("0.18")).quantize(Decimal("0.01")),
                shipping=50, issued_at=order.placed_at,
            )
            for index, order in enumerate(orders[::2])
        ])
        self.bulk(m.Transaction, [
            self.row(
                m.Transaction, payment=payment, reference=f"transaction-{index}",
                amount=payment.amount, status=payment.status, recorded_at=payment.recorded_at,
            )
            for index, payment in enumerate(payments[::5])
        ])
        self.bulk(m.Refund, [
            self.row(
                m.Refund, payment=payment, order=payment.order,
                order_item=self.items_by_order[payment.order_id][0], reference=f"refund-{index}",
                amount=100, status=m.FinanceStatus.SUCCEEDED,
                recorded_at=payment.recorded_at + timedelta(days=9),
            )
            for index, payment in enumerate(payments[::5])
        ])

    def create_shipping(self, orders):
        shipments = []
        for index, order in enumerate(orders):
            if index % 5 >= 3:
                continue
            shipped = order.placed_at + timedelta(days=1)
            delay = index % 11 == 0
            shipments.append(self.row(
                m.Shipment, order=order, zone=self.refs.zones[order.shipping_city], partner=self.refs.partner,
                status=m.ShipmentStatus.DELIVERED, shipped_at=shipped,
                promised_at=shipped + timedelta(days=2),
                delivered_at=shipped + timedelta(days=5 if delay else 2),
            ))
        self.bulk(m.Shipment, shipments)
        self.bulk(m.ShipmentTracking, [
            self.row(
                m.ShipmentTracking, shipment=shipment, status=m.ShipmentStatus.DELIVERED,
                occurred_at=shipment.delivered_at,
            )
            for shipment in shipments[::3]
        ] + [
            self.row(
                m.ShipmentTracking, shipment=shipment, status=m.ShipmentStatus.DELAYED,
                occurred_at=shipment.promised_at,
            )
            for shipment in shipments
            if shipment.delivered_at > shipment.promised_at
        ])
        return shipments

    def create_support(self, shipments):
        returns = []
        for index, shipment in enumerate(self.random.sample(shipments, self.count(1_300))):
            submitted = min(shipment.delivered_at + timedelta(days=6 + index % 4), SNAPSHOT - timedelta(days=1))
            returns.append(self.row(
                m.ReturnRequest, order_item=self.items_by_order[shipment.order_id][0], reason=self.refs.reason,
                reference=f"return-{index}", status=m.ReturnStatus.APPROVED,
                submitted_at=submitted, decided_at=submitted + timedelta(days=1),
            ))
        self.bulk(m.ReturnRequest, returns)
        order_tickets = self.count(1_600) - len(returns)
        tickets = self.bulk(m.Ticket, [
            self.row(
                m.Ticket, return_request=returned, reference=f"return-ticket-{index}",
                subject="Return eligibility", status=m.TicketStatus.RESOLVED, opened_at=returned.submitted_at,
            )
            for index, returned in enumerate(returns)
        ] + [
            self.row(
                m.Ticket, order=shipment.order, reference=f"delivery-ticket-{index}",
                subject="Delivery timing", status=m.TicketStatus.OPEN, opened_at=shipment.shipped_at,
            )
            for index, shipment in enumerate(shipments[:order_tickets])
        ])
        self.bulk(m.TicketMessage, [
            self.row(m.TicketMessage, ticket=ticket, body="Synthetic support response.", sent_at=ticket.opened_at)
            for ticket in tickets
        ] + [
            self.row(
                m.TicketMessage, ticket=ticket, body="Synthetic follow-up.",
                sent_at=ticket.opened_at + timedelta(hours=1),
            )
            for ticket in tickets[:self.count(400)]
        ])

    def create_inventory(self):
        warehouses = self.bulk(m.Warehouse, [
            self.row(m.Warehouse, code=f"wh-{index}", name=f"{city} facility", city=city)
            for index, city in enumerate(CITIES)
        ])
        inventories = self.bulk(m.Inventory, [
            self.row(
                m.Inventory, warehouse=warehouses[index % len(warehouses)],
                variant=self.variants[index // len(warehouses)], on_hand=self.random.randint(0, 25) if index else 0,
                reorder_point=10, counted_at=SNAPSHOT,
            )
            for index in range(self.count(2_200))
        ])
        self.bulk(m.StockMovement, [
            self.row(
                m.StockMovement, inventory=inventories[index % len(inventories)],
                reference=f"movement-{index}", quantity_delta=(1 if index % 2 == 0 else -1) * (1 + index % 4),
                occurred_at=local_date(1 + index % 12, 7),
            )
            for index in range(self.count(4_500))
        ])
        self.bulk(m.StockAlert, [
            self.row(
                m.StockAlert, inventory=inventory, opened_at=local_date(11, 10),
                resolved_at=None if not index else local_date(11, 17),
            )
            for index, inventory in enumerate(inventories[:self.count(1_250)])
        ])

    def create_procurement(self):
        suppliers = self.bulk(m.Supplier, [
            self.row(m.Supplier, code=f"vendor-{index}", name=f"{self.fake.last_name()} Supply {index}")
            for index in range(self.count(120))
        ])
        self.bulk(m.SupplierContract, [
            self.row(
                m.SupplierContract, supplier=suppliers[index % len(suppliers)], reference=f"contract-{index}",
                effective_from=date(2025, 1, 1), effective_to=date(2026, 1, 1),
                terms="Maintain purchase-order lead times and inspected quantities.",
            )
            for index in range(self.count(250))
        ])
        purchases = self.bulk(m.PurchaseOrder, [
            self.row(
                m.PurchaseOrder, supplier=self.random.choice(suppliers), reference=f"po-{index}",
                ordered_at=local_date(1 + index % 12, 3), status=m.PurchaseStatus.RECEIVED,
            )
            for index in range(self.count(1_350))
        ])
        self.bulk(m.PurchaseOrderItem, [
            self.row(m.PurchaseOrderItem, purchase_order=order, variant=variant, quantity=20, unit_cost=150)
            for index, order in enumerate(purchases)
            for variant in self.random.sample(self.variants, 2 + (index % 3 == 0))
        ])
