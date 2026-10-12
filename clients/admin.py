from django.contrib import admin

from .models import Client


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("name", "phone", "email", "self_registered", "user", "created_at")
    list_filter = ("self_registered",)
    search_fields = ("name", "phone", "email")
