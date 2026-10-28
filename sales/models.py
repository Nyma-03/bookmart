from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone


class Invoice(models.Model):
    DRAFT, CONFIRMED, CANCELLED = "draft", "confirmed", "cancelled"
    STATUS = [(DRAFT, "Draft"), (CONFIRMED, "Confirmed"), (CANCELLED, "Cancelled")]
    CASH, CREDIT = "cash", "credit"
    PAYMENT_TYPES = [(CASH, "Cash"), (CREDIT, "Credit")]

    company = models.ForeignKey("accounts.Company", on_delete=models.PROTECT, related_name="+")
    number = models.CharField(max_length=20, blank=True, db_index=True)
    client = models.ForeignKey("clients.Client", on_delete=models.PROTECT, related_name="invoices")
    date = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=10, choices=STATUS, default=DRAFT)
    payment_type = models.CharField(max_length=10, choices=PAYMENT_TYPES, default=CASH)
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    paid = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    edited_at = models.DateTimeField(null=True, blank=True)  # last edit or cancellation of a confirmed bill
    edited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-date", "-id"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_invoice_no_per_company")]

    def __str__(self):
        return self.number or f"Draft #{self.pk}"

    def save(self, *args, **kwargs):
        if not self.number:
            self.number = f"INV-{self.company.next_number('inv'):06d}"
        super().save(*args, **kwargs)

    @property
    def subtotal(self):
        return sum((i.line_total for i in self.items.all()), Decimal("0"))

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

    @property
    def profit(self):
        return sum((i.line_profit for i in self.items.all()), Decimal("0")) - self.discount


class InvoiceItem(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    book = models.ForeignKey("inventory.Book", on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2, default=0)  # snapshot at confirmation

    @property
    def line_total(self):
        return self.quantity * self.unit_price

    @property
    def line_profit(self):
        return self.quantity * (self.unit_price - self.unit_cost)


class Payment(models.Model):
    """Money received from a client. One receipt per payment."""
    METHODS = [("cash", "Cash"), ("bank", "Bank"), ("bkash", "bKash"), ("nagad", "Nagad"), ("cheque", "Cheque")]

    company = models.ForeignKey("accounts.Company", on_delete=models.PROTECT, related_name="+")
    receipt_no = models.CharField(max_length=20, blank=True, db_index=True)
    client = models.ForeignKey("clients.Client", on_delete=models.PROTECT, related_name="payments")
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

    def __str__(self):
        return self.receipt_no

    def save(self, *args, **kwargs):
        if not self.receipt_no:
            self.receipt_no = f"PAY-{self.company.next_number('pay'):06d}"
        super().save(*args, **kwargs)


class PaymentAllocation(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name="allocations")
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="allocations")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
