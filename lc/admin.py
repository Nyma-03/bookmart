from django.contrib import admin

from .models import ChargeType, LCCharge, LetterOfCredit


@admin.register(LetterOfCredit)
class LetterOfCreditAdmin(admin.ModelAdmin):
    list_display = ("number", "lc_no", "lc_type", "lc_date", "bank_name", "lc_usd", "lc_bdt", "status", "company")
    list_filter = ("lc_type", "status")
    search_fields = ("lc_no", "bank_name", "pi_no")


@admin.register(ChargeType)
class ChargeTypeAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "is_active", "company")
    list_filter = ("kind", "is_active")


@admin.register(LCCharge)
class LCChargeAdmin(admin.ModelAdmin):
    list_display = ("lc", "charge_type", "amount", "date")
