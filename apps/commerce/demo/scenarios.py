from dataclasses import dataclass
from datetime import timedelta

from apps.commerce import models as m

from .profiles import CATEGORIES, CITIES, local_date


@dataclass(frozen=True)
class ScenarioReferences:
    segment: m.CustomerSegment
    brands: list[m.Brand]
    categories: dict[str, m.Category]
    customers: dict[str, m.Customer]
    addresses: dict[str, m.Address]
    variants: dict[str, m.ProductVariant]
    zones: dict[str, m.DeliveryZone]
    partner: m.DeliveryPartner
    reason: m.ReturnReason


def create_references(workspace):
    segment = m.CustomerSegment.objects.create(workspace=workspace, name="Retail")
    brand = m.Brand.objects.create(workspace=workspace, name="North Loop")
    partner = m.DeliveryPartner.objects.create(workspace=workspace, name="Parcel Relay")
    reason = m.ReturnReason.objects.create(workspace=workspace, code="changed-mind", label="Changed mind")
    categories = {}
    variants = {}
    customers = {}
    addresses = {}
    zones = {}
    for slug, name in CATEGORIES:
        category = m.Category.objects.create(workspace=workspace, slug=slug, name=name)
        product = m.Product.objects.create(
            workspace=workspace, code=f"scenario-{slug}", name=f"{name} essentials",
            category=category, brand=brand,
        )
        categories[slug] = category
        variants[slug] = m.ProductVariant.objects.create(
            workspace=workspace, product=product, sku=f"scenario-{slug}", label="Standard", price=1000,
        )
    for number, city in enumerate(CITIES, start=1):
        customer = m.Customer.objects.create(
            workspace=workspace, code=f"scenario-{number}", name=f"Demo customer {number}",
            segment=segment, joined_at=local_date(1, 1, 0),
        )
        customers[city] = customer
        addresses[city] = m.Address.objects.create(
            workspace=workspace, customer=customer, label="Home", city=city, region=city,
            postal_code=f"10000{number}",
        )
        zones[city] = m.DeliveryZone.objects.create(workspace=workspace, name=city, region=city)
    return ScenarioReferences(
        segment, [brand], categories, customers, addresses, variants, zones, partner, reason,
    )


def checkout(workspace, refs, *, city, category, month, tag, prices, cancelled=False):
    timestamp = local_date(month, 20)
    order = m.Order.objects.create(
        workspace=workspace, reference=f"scenario-{tag}", customer=refs.customers[city],
        shipping_address=refs.addresses[city], shipping_city=city, placed_at=timestamp,
        status=m.Order.Status.CANCELLED if cancelled else m.Order.Status.COMPLETED,
    )
    items = m.OrderItem.objects.bulk_create([
        m.OrderItem(
            workspace=workspace, order=order, variant=refs.variants[category],
            category_slug=category, category_name=refs.categories[category].name,
            quantity=1, unit_price=price, line_discount=0,
        )
        for price in prices
    ])
    return order, items


def deliver(workspace, refs, order):
    shipped = order.placed_at + timedelta(days=1)
    return m.Shipment.objects.create(
        workspace=workspace, order=order, partner=refs.partner, zone=refs.zones[order.shipping_city],
        status=m.ShipmentStatus.DELIVERED, shipped_at=shipped, promised_at=shipped + timedelta(days=2),
        delivered_at=shipped + timedelta(days=3),
    )


def approve_return(workspace, refs, item, shipment, tag, offset):
    filed = shipment.delivered_at + timedelta(days=offset)
    m.ReturnRequest.objects.create(
        workspace=workspace, order_item=item, reason=refs.reason, reference=f"scenario-{tag}",
        status=m.ReturnStatus.APPROVED, submitted_at=filed, decided_at=filed + timedelta(days=2),
    )


def seed_primary(workspace, refs, *, expanded):
    checkout(workspace, refs, city="Mumbai", category="electronics", month=10, tag="oct", prices=[10000])
    order, items = checkout(
        workspace, refs, city="Mumbai", category="electronics", month=11, tag="nov", prices=[6000, 2000],
    )
    checkout(
        workspace, refs, city="Mumbai", category="electronics", month=11, tag="cancelled",
        prices=[9000], cancelled=True,
    )
    payment = m.Payment.objects.create(
        workspace=workspace, order=order, reference="scenario-payment", amount=8000,
        status=m.FinanceStatus.SUCCEEDED, recorded_at=order.placed_at,
    )
    m.Refund.objects.bulk_create([
        m.Refund(
            workspace=workspace, payment=payment, order=order, order_item=items[0],
            reference=f"scenario-refund-{index}", amount=amount,
            status=status, recorded_at=local_date(12, 4 + index),
        )
        for index, (amount, status) in enumerate([
            (500, m.FinanceStatus.SUCCEEDED),
            (300, m.FinanceStatus.SUCCEEDED),
            (200, m.FinanceStatus.FAILED),
        ])
    ])
    shipment = deliver(workspace, refs, order)
    approve_return(workspace, refs, items[0], shipment, "on-time", 7)
    approve_return(workspace, refs, items[1], shipment, "late", 8)
    if expanded:
        seed_ranked_cities(workspace, refs)


def seed_ranked_cities(workspace, refs):
    city_totals = (
        ("Mumbai", "home", 2000, 3000),
        ("Delhi", "electronics", 1000, 1300),
        ("Delhi", "home", 18000, 9000),
        ("Pune", "electronics", 13000, 8000),
        ("Pune", "home", 1000, 3500),
        ("Bengaluru", "electronics", 12500, 6500),
        ("Bengaluru", "home", 3000, 4000),
        ("Chennai", "electronics", 3000, 2500),
        ("Chennai", "home", 10000, 5200),
    )
    for index, (city, category, october, november) in enumerate(city_totals):
        checkout(
            workspace, refs, city=city, category=category, month=10, tag=f"city-{index}-oct", prices=[october],
        )
        order, items = checkout(
            workspace, refs, city=city, category=category, month=11, tag=f"city-{index}-nov", prices=[november],
        )
        if category == "electronics" and city in {"Pune", "Bengaluru"}:
            shipment = deliver(workspace, refs, order)
            approve_return(workspace, refs, items[0], shipment, f"city-{index}", 8 if city == "Pune" else 7)


def seed_secondary(workspace, refs):
    checkout(
        workspace, refs, city="Mumbai", category="electronics", month=11, tag="other", prices=[48000],
    )
