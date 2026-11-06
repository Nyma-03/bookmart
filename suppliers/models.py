from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum
from django.utils import timezone


class Supplier(models.Model):
    company = models.ForeignKey("accounts.Company", on_delete=models.PROTECT, related_name="+")
    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def _sum(self, field):
        return self.purchases.filter(status="confirmed").aggregate(s=Sum(field))["s"] or Decimal("0")

    @property
    def total_purchased(self):
        return self._sum("total")

    @property
    def total_paid(self):
        return self._sum("paid")

    @property
    def balance(self):
        """What we still owe this supplier (accounts payable)."""
        return self.total_purchased - self.total_paid


class Purchase(models.Model):
    DRAFT, CONFIRMED, CANCELLED = "draft", "confirmed", "cancelled"
    STATUS = [(DRAFT, "Draft"), (CONFIRMED, "Confirmed"), (CANCELLED, "Cancelled")]

    company = models.ForeignKey("accounts.Company", on_delete=models.PROTECT, related_name="+")
    number = models.CharField(max_length=20, blank=True, db_index=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="purchases")
    date = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=10, choices=STATUS, default=DRAFT)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    paid = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)  # last edit or cancellation of a confirmed purchase
    edited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return self.number or f"Draft purchase #{self.pk}"

    def save(self, *args, **kwargs):
        if not self.number:
            self.number = f"PUR-{self.company.next_number('pur'):06d}"
        super().save(*args, **kwargs)

    @property
    def due(self):
        return self.total - self.paid

    @property
    def payment_status(self):
        if self.status == self.DRAFT:
            return "Draft"
        if self.status == self.CANCELLED:
            return "Cancelled"
        if self.due <= 0:
            return "Paid"
        return "Partial" if self.paid > 0 else "Unpaid"

    def recalc_total(self):
        self.total = sum((i.line_total for i in self.items.all()), Decimal("0"))


class PurchaseItem(models.Model):
    purchase = models.ForeignKey(Purchase, on_delete=models.CASCADE, related_name="items")
    book = models.ForeignKey("inventory.Book", on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveIntegerField()
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2)

    @property
    def line_total(self):
        return self.quantity * self.unit_cost


class SupplierPayment(models.Model):
    METHODS = [("cash", "Cash"), ("bank", "Bank"), ("bkash", "bKash"), ("nagad", "Nagad"), ("cheque", "Cheque")]

    company = models.ForeignKey("accounts.Company", on_delete=models.PROTECT, related_name="+")
    voucher_no = models.CharField(max_length=20, blank=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    date = models.DateField(default=timezone.localdate)
    method = models.CharField(max_length=10, choices=METHODS, default="cash")
    note = models.CharField(max_length=200, blank=True)
    balance_before = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    balance_after = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]

    def save(self, *args, **kwargs):
        if not self.voucher_no:
            self.voucher_no = f"SPAY-{self.company.next_number('vch'):06d}"
        super().save(*args, **kwargs)


class SupplierPaymentAllocation(models.Model):
    payment = models.ForeignKey(SupplierPayment, on_delete=models.CASCADE, related_name="allocations")
    purchase = models.ForeignKey(Purchase, on_delete=models.PROTECT, related_name="allocations")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
