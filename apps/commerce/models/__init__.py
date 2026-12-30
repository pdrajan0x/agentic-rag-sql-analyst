from .customers import Address, Customer, CustomerSegment, Wishlist
from .dataset import Dataset
from .finance import FinanceStatus, Invoice, Payment, Refund, Transaction
from .inventory import Inventory, StockAlert, StockMovement, Warehouse
from .logistics import DeliveryPartner, DeliveryZone, Shipment, ShipmentStatus, ShipmentTracking
from .products import Brand, Category, Product, ProductVariant, Review
from .sales import Cart, CartItem, Coupon, Discount, Order, OrderItem
from .suppliers import PurchaseOrder, PurchaseOrderItem, PurchaseStatus, Supplier, SupplierContract
from .support import ReturnReason, ReturnRequest, ReturnStatus, Ticket, TicketMessage, TicketStatus

BUSINESS_MODELS = (
    Address, Brand, Cart, CartItem, Category, Coupon, Customer, CustomerSegment,
    DeliveryPartner, DeliveryZone, Discount, Inventory, Invoice, Order, OrderItem,
    Payment, Product, ProductVariant, PurchaseOrder, PurchaseOrderItem, Refund,
    ReturnReason, ReturnRequest, Review, Shipment, ShipmentTracking, StockAlert,
    StockMovement, Supplier, SupplierContract, Ticket, TicketMessage, Transaction,
    Warehouse, Wishlist,
)
