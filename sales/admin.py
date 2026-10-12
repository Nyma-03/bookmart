from django.contrib import admin

from .models import Invoice, InvoiceItem, Payment


class InvoiceItemInline(admin.TabularInline):
    model = InvoiceItem
    extra = 0


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ("number", "client", "date", "status", "payment_type", "total", "paid")
    list_filter = ("status", "payment_type")
    search_fields = ("number", "client__name")
    inlines = [InvoiceItemInline]


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("receipt_no", "client", "amount", "date", "method")
    search_fields = ("receipt_no", "client__name")
