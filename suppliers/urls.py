from django.urls import path

from . import views

urlpatterns = [
    path("", views.supplier_list, name="supplier_list"),
    path("add/", views.supplier_add, name="supplier_add"),
    path("quick-add/", views.supplier_quick_add, name="supplier_quick_add"),
    path("<int:pk>/", views.supplier_detail, name="supplier_detail"),
    path("<int:pk>/edit/", views.supplier_edit, name="supplier_edit"),
    path("<int:pk>/ledger/", views.supplier_ledger, name="supplier_ledger"),
    path("<int:pk>/pay/", views.supplier_pay, name="supplier_pay"),
    path("purchases/", views.purchase_list, name="purchase_list"),
    path("purchases/new/", views.purchase_create, name="purchase_create"),
    path("purchases/<int:pk>/", views.purchase_detail, name="purchase_detail"),
    path("purchases/<int:pk>/edit/", views.purchase_edit, name="purchase_edit"),
    path("purchases/<int:pk>/receipt/", views.purchase_receipt, name="purchase_receipt"),
    path("purchases/<int:pk>/cancel/", views.purchase_cancel, name="purchase_cancel"),
    path("purchases/<int:pk>/confirm/", views.purchase_confirm, name="purchase_confirm"),
    path("purchases/<int:pk>/delete/", views.purchase_delete, name="purchase_delete"),
]
