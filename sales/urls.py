from django.urls import path

from . import views

urlpatterns = [
    path("", views.sales_list, name="sales_list"),
    path("new/", views.create_sale, name="create_sale"),
    path("<int:pk>/", views.invoice_detail, name="invoice_detail"),
    path("<int:pk>/edit/", views.edit_invoice, name="edit_invoice"),
    path("<int:pk>/receipt/", views.invoice_receipt, name="invoice_receipt"),
    path("<int:pk>/cancel/", views.delete_invoice, name="delete_invoice"),
    path("<int:pk>/email/", views.invoice_email, name="invoice_email"),
    path("<int:pk>/confirm/", views.confirm_draft, name="confirm_draft"),
    path("<int:pk>/delete/", views.delete_draft, name="delete_draft"),
    path("payments/", views.payment_list, name="payment_list"),
    path("payments/<int:pk>/", views.payment_detail, name="payment_detail"),
]
