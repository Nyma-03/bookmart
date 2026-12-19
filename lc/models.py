from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum
from django.utils import timezone

# Standard charges loaded the first time a company opens its L/C charges list.
DEFAULT_CHARGES = [
    ("bank", "MARGIN ON L/C"), ("bank", "COMMISSION ON L/C"), ("bank", "SWIFT CHARGE"),
    ("bank", "AMENDMENT ON L/C"), ("bank", "L/C Adjustment Full (Bank)"), ("bank", "L/C CLOSING CHARGE"),
    ("bank", "LTR"), ("bank", "CREDIT REPORT INQUIRY"), ("bank", "MISCELLANEOUS COST ON L/C"),
    ("bank", "STAMP CHARGE"), ("bank", "Vessel and Container Tracking Charges"),
    ("lc", "C&F COMMISSION"), ("lc", "LABOR & TRANSPORT COST"), ("lc", "CUSTOM DUTY"),
    ("lc", "FREIGHT CHARGE"), ("lc", "LC Adjustment Full (T.T)"), ("lc", "T.T"),
    ("lc", "INSURANCE (Marine Insurance)"), ("lc", "PORT CHARGE"), ("lc", "OTHERS COST"),
]


# Suggestions for the "L/C type" box (it is free text, so owners can type their own, e.g. BACK TO BACK).
DEFAULT_LC_TYPES = ["IMPORT", "EXPORT"]


class LetterOfCredit(models.Model):
    ACTIVE, CLOSED = "active", "closed"
    STATUS = [(ACTIVE, "ACTIVE"), (CLOSED, "CLOSED")]

    company = models.ForeignKey("accounts.Company", on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField(editable=False)          # the "L/C ID": 1, 2, 3 ... per company
    lc_type = models.CharField("L/C type", max_length=40, default="IMPORT")
    lc_no = models.CharField("L/C no", max_length=60)
    lc_date = models.DateField("L/C date", default=timezone.localdate)
    bank_name = models.CharField("Bank name", max_length=120, blank=True)
    importer_name = models.CharField("Importer name", max_length=120, blank=True)
    pi_no = models.CharField("PI no", max_length=60, blank=True)
    pi_date = models.DateField("PI date", null=True, blank=True)
    beneficiary = models.CharField("Beneficiary", max_length=120, blank=True)
    beneficiary_bank = models.CharField("Beneficiary bank", max_length=120, blank=True)
    beneficiary_details = models.CharField("Beneficiary details", max_length=200, blank=True)
    mc_name = models.CharField("MC name", max_length=120, blank=True)
    mc_no = models.CharField("MC no", max_length=60, blank=True)
    mc_date = models.DateField("MC date", null=True, blank=True)
    lc_usd = models.DecimalField("L/C USD", max_digits=14, decimal_places=2, default=0)
    exchange_rate = models.DecimalField("L/C exchange rate", max_digits=12, decimal_places=4, default=0)
    lc_bdt = models.DecimalField("L/C BDT", max_digits=16, decimal_places=2, default=0)
    remarks = models.CharField("Remarks", max_length=500, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default=ACTIVE)
    closed_at = models.DateTimeField(null=True, blank=True)   # goods go into stock at this moment
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-lc_date", "-number"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_lc_number_per_company")]

    def __str__(self):
        return f"L/C {self.lc_no}"

    @property
    def display_id(self):
        return f"{self.number:05d}"

    @property
    def is_closed(self):
        return self.status == self.CLOSED

    def _charges_total(self, kind=None):
        qs = self.charges.all()
        if kind:
            qs = qs.filter(charge_type__kind=kind)
        return qs.aggregate(t=Sum("amount"))["t"] or Decimal("0")

    @property
    def bank_charges(self):
        return self._charges_total(ChargeType.BANK)

    @property
    def lc_charges(self):
        return self._charges_total(ChargeType.LC)

    @property
    def total_charges(self):
        return self._charges_total()

    @property
    def total_cost(self):
        """What this L/C really cost in taka: its value plus every charge booked against it (the bank cost)."""
        return self.lc_bdt + self.total_charges

    @property
    def total_qty(self):
        return self.items.aggregate(t=Sum("quantity"))["t"] or 0

    @property
    def default_unit_cost(self):
        """Cost of one unit when nothing was typed: the whole cost of the L/C shared over all the quantity."""
        qty = self.total_qty
        return (self.total_cost / qty).quantize(Decimal("0.01")) if qty else Decimal("0")


class LCItem(models.Model):
    """A product that arrives on this L/C. It goes into stock only when the L/C is closed."""
    lc = models.ForeignKey(LetterOfCredit, on_delete=models.CASCADE, related_name="items")
    product_name = models.CharField("Product name", max_length=200)
    quantity = models.PositiveIntegerField("Qty (net weight)")
    cost_price = models.DecimalField("Cost price", max_digits=10, decimal_places=2, null=True, blank=True,
                                     help_text="Empty = the whole L/C cost shared over the quantity")
    sell_price = models.DecimalField("Selling price", max_digits=10, decimal_places=2, null=True, blank=True,
                                     help_text="Empty = same as the cost price")
    book = models.ForeignKey("inventory.Book", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    stocked_cost = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)   # cost used when stocked

    class Meta:
        ordering = ["id"]

    @property
    def unit_cost(self):
        return self.cost_price if self.cost_price is not None else self.lc.default_unit_cost

    @property
    def unit_sell(self):
        return self.sell_price if self.sell_price is not None else self.unit_cost

    @property
    def cost_value(self):
        return self.unit_cost * self.quantity


class LCSetup(models.Model):
    """Remembers that the standard charge names were already loaded, so deleting them never brings them back."""
    company = models.OneToOneField("accounts.Company", on_delete=models.CASCADE, related_name="+")
    defaults_loaded = models.BooleanField(default=False)


class ChargeType(models.Model):
    """The list of charge names (L/C CHARGES INFORMATION)."""
    BANK, LC = "bank", "lc"
    KINDS = [(BANK, "BANK"), (LC, "L/C")]

    company = models.ForeignKey("accounts.Company", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField("Type", max_length=10, choices=KINDS, default=BANK)
    name = models.CharField("Charge name", max_length=150)
    remarks = models.CharField("Remarks", max_length=200, blank=True)
    is_active = models.BooleanField("Active", default=True)

    class Meta:
        ordering = ["kind", "id"]
        constraints = [models.UniqueConstraint(fields=["company", "name"], name="uniq_charge_name_per_company")]

    def __str__(self):
        return self.name


class LCCharge(models.Model):
    """One amount paid against an L/C (e.g. SWIFT charge, tk 1,500)."""
    lc = models.ForeignKey(LetterOfCredit, on_delete=models.CASCADE, related_name="charges")
    charge_type = models.ForeignKey(ChargeType, on_delete=models.PROTECT, related_name="charges")
    amount = models.DecimalField("Amount (BDT)", max_digits=14, decimal_places=2)
    date = models.DateField(default=timezone.localdate)
    note = models.CharField("Note", max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "id"]
