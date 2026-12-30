from django.db import models

from .base import WorkspaceRecord, money, scoped_unique


class Category(WorkspaceRecord):
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=80)

    class Meta(WorkspaceRecord.Meta):
        db_table = "categories"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("slug")]


class Brand(WorkspaceRecord):
    name = models.CharField(max_length=120)

    class Meta(WorkspaceRecord.Meta):
        db_table = "brands"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("name")]


class Product(WorkspaceRecord):
    code = models.CharField(max_length=24)
    name = models.CharField(max_length=150)
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    brand = models.ForeignKey(Brand, on_delete=models.PROTECT)

    class Meta(WorkspaceRecord.Meta):
        db_table = "products"
        constraints = [*WorkspaceRecord.Meta.constraints, scoped_unique("code")]


class ProductVariant(WorkspaceRecord):
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    sku = models.CharField(max_length=32)
    label = models.CharField(max_length=80)
    price = money()

    class Meta(WorkspaceRecord.Meta):
        db_table = "product_variants"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("sku"),
            models.CheckConstraint(condition=models.Q(price__gte=0), name="variant_nonnegative_price"),
        ]


class Review(WorkspaceRecord):
    customer = models.ForeignKey("commerce.Customer", on_delete=models.PROTECT)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    rating = models.PositiveSmallIntegerField()
    body = models.TextField(blank=True)
    posted_at = models.DateTimeField()

    class Meta(WorkspaceRecord.Meta):
        db_table = "reviews"
        constraints = [
            *WorkspaceRecord.Meta.constraints, scoped_unique("customer", "product"),
            models.CheckConstraint(condition=models.Q(rating__range=(1, 5)), name="review_rating_range"),
        ]
