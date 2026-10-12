from decimal import Decimal

from django.conf import settings
from django.db import models


class Book(models.Model):
    company = models.ForeignKey("accounts.Company", on_delete=models.PROTECT, related_name="+")
    title = models.CharField(max_length=200)
    author = models.CharField(max_length=200, blank=True)
    cost_price = models.DecimalField("Cost price", max_digits=10, decimal_places=2, default=0)
    sell_price = models.DecimalField("Selling price", max_digits=10, decimal_places=2, default=0)
    stock = models.PositiveIntegerField("Quantity in stock", default=0)
    low_stock_level = models.PositiveIntegerField(default=10, help_text="Warn when stock falls to this number")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["title"]
        verbose_name = "product"

    def __str__(self):
        return self.title

    @property
    def stock_value(self):
        return (self.cost_price or Decimal("0")) * self.stock

    def total_stock_value(self):  # kept for older templates
        return self.stock_value

    @property
    def margin(self):
        return self.sell_price - self.cost_price

    @property
    def is_low(self):
        return self.stock <= self.low_stock_level


class StockMovement(models.Model):
    OPENING, PURCHASE, SALE, ADJUST = "opening", "purchase", "sale", "adjust"
    REASONS = [(OPENING, "Opening stock"), (PURCHASE, "Purchase"), (SALE, "Sale"), (ADJUST, "Manual edit")]

    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="movements")
    change = models.IntegerField()
    balance_after = models.IntegerField()
    reason = models.CharField(max_length=10, choices=REASONS)
    reference = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-created_at", "-id"]
