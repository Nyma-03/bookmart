from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum


class Client(models.Model):
    company = models.ForeignKey("accounts.Company", on_delete=models.PROTECT, related_name="+")
    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True,
                                on_delete=models.SET_NULL, related_name="client")
    self_registered = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def _sum(self, field):
        return self.invoices.filter(status="confirmed").aggregate(s=Sum(field))["s"] or Decimal("0")

    @property
    def total_billed(self):
        return self._sum("total")

    @property
    def total_paid(self):
        return self._sum("paid")

    @property
    def balance(self):
        """What this client still owes us (accounts receivable)."""
        return self.total_billed - self.total_paid
