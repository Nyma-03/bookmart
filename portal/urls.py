from django.urls import path

from . import views

urlpatterns = [
    path("", views.portal_home, name="portal_home"),
    path("invoice/<int:pk>/", views.portal_invoice, name="portal_invoice"),
    path("payments/", views.portal_payments, name="portal_payments"),
    path("receipt/<int:pk>/", views.portal_receipt, name="portal_receipt"),
]
