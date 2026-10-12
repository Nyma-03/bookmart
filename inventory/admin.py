from django.contrib import admin

from .models import Book, StockMovement


@admin.register(Book)
class BookAdmin(admin.ModelAdmin):
    list_display = ("title", "author", "cost_price", "sell_price", "stock", "is_active")
    search_fields = ("title", "author")


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    list_display = ("created_at", "book", "change", "balance_after", "reason", "reference")
    list_filter = ("reason",)
