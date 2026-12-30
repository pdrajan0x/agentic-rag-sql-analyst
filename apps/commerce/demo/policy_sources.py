from dataclasses import dataclass
from datetime import date

from .profiles import CITIES


@dataclass(frozen=True)
class PolicySource:
    document_id: str
    version: int
    title: str
    area: str
    effective_from: date
    effective_to: date | None
    section: str
    text: str
    visibility: str = "workspace"


ELECTRONICS_RETURNS = (
    PolicySource(
        "RET-ELEC", 1, "Electronics return window", "returns", date(2025, 1, 1), date(2025, 7, 1),
        "3. Standard window",
        "Submit electronics return requests within ten calendar days after delivery, inclusive. "
        "The delivery day is day zero.",
    ),
    PolicySource(
        "RET-ELEC", 2, "Electronics return window", "returns", date(2025, 7, 1), date(2026, 1, 1),
        "3. Standard window",
        "Submit electronics return requests within seven calendar days after delivery, inclusive. "
        "The delivery day is day zero.",
    ),
    PolicySource(
        "RET-ELEC", 3, "Electronics return window", "returns", date(2026, 1, 1), None,
        "3. Standard window",
        "Submit electronics return requests within fourteen calendar days after delivery, inclusive. "
        "The delivery day is day zero.",
    ),
)

LOCAL_PROCEDURES = {
    "returns": (
        ("Pickup handoff", "Keep the collection receipt and scan the label before confirming pickup."),
        ("Incorrect items", "Record the SKU supplied by the customer and compare it with the dispatch label."),
        ("Packaging damage", "Note whether the seal was damaged when the item arrived and attach the intake photographs."),
        ("Return inspection", "Inspect the contents and serial number before marking an item as received."),
    ),
    "suppliers": (
        ("Purchase acknowledgments", "Match accepted quantities and dates to each purchase order line."),
        ("Contract extensions", "Record the signed extension and its effective date before updating procurement terms."),
        ("Short deliveries", "Report the shortfall to procurement and reconcile the remaining quantity with the supplier."),
        ("Receiving evidence", "Match the goods-received record to documented cartons and the purchase order."),
        ("Quality hold", "Keep rejected units segregated until procurement records a disposition."),
    ),
    "operations": (
        ("Delayed shipments", "Compare actual delivery against the promised timestamp and record the carrier event."),
        ("Stock shortage", "Count the bin before adjusting available stock and link the open stock alert."),
        ("Warehouse transfer", "Record dispatch and receipt separately so stock in transit stays visible."),
        ("Inventory reconciliation", "Record the counted quantity and attach the most recent stock-movement references."),
        ("Delivery exceptions", "Review the latest tracking event and record the new promise separately from the original."),
    ),
    "support": (
        ("Ticket ownership", "Assign a single owner until the support queue accepts the handoff."),
        ("Duplicate tickets", "Link duplicate cases and retain the primary case reference in all updates."),
        ("Customer updates", "Record commitments in the ticket and distinguish confirmed dates from estimates."),
        ("Escalation", "Escalate unresolved payment or delivery concerns with the supporting case reference."),
        ("Case closure", "Confirm the resolution with the customer and record the decision before closing the case."),
    ),
}

COMMON_RETURN_PROCEDURES = (
    PolicySource(
        "RET-EXCEPT", 1, "Return exception review", "returns", date(2025, 1, 1), None, "2. Review",
        "Record the manager's approval and cited policy when a return is accepted as an exception.",
    ),
    PolicySource(
        "RET-RECON", 1, "Return reconciliation", "returns", date(2025, 1, 1), None, "2. Reconciliation",
        "Compare the approved request, the inspection decision and the refund allocation before closing a return.",
    ),
)


def policy_sources():
    yield from ELECTRONICS_RETURNS
    yield from COMMON_RETURN_PROCEDURES
    for area, topics in LOCAL_PROCEDURES.items():
        for city_index, city in enumerate(CITIES, start=1):
            for index, (title, procedure) in enumerate(topics, start=1):
                yield PolicySource(
                    document_id=f"{area.upper()}-{city_index:02}-{index:02}", version=1,
                    title=f"{title} in {city}", area=area, effective_from=date(2025, 1, 1),
                    effective_to=None, section="2. Local procedure",
                    text=f"For the {city} workspace operations queue: {procedure}",
                )
