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


class LetterOfCredit(models.Model):
    IMPORT, EXPORT = "import", "export"
    TYPES = [(IMPORT, "IMPORT"), (EXPORT, "EXPORT")]
    ACTIVE, CLOSED = "active", "closed"
    STATUS = [(ACTIVE, "ACTIVE"), (CLOSED, "CLOSED")]

    company = models.ForeignKey("accounts.Company", on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField(editable=False)          # the "L/C ID": 1, 2, 3 ... per company
    lc_type = models.CharField("L/C type", max_length=10, choices=TYPES, default=IMPORT)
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
        """What this L/C really cost in taka: its value plus every charge booked against it."""
        return self.lc_bdt + self.total_charges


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
