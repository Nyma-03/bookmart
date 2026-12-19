from django.urls import path

from . import views

urlpatterns = [
    path("", views.lc_list, name="lc_list"),
    path("new/", views.lc_add, name="lc_add"),
    path("report/", views.lc_report, name="lc_report"),
    path("charges/", views.charge_type_list, name="charge_type_list"),
    path("charges/new/", views.charge_type_add, name="charge_type_add"),
    path("charges/quick-add/", views.charge_type_quick_add, name="charge_type_quick_add"),
    path("charges/<int:pk>/edit/", views.charge_type_edit, name="charge_type_edit"),
    path("charges/<int:pk>/delete/", views.charge_type_delete, name="charge_type_delete"),
    path("<int:pk>/", views.lc_detail, name="lc_detail"),
    path("<int:pk>/edit/", views.lc_edit, name="lc_edit"),
    path("<int:pk>/delete/", views.lc_delete, name="lc_delete"),
    path("<int:pk>/close/", views.lc_close, name="lc_close"),
    path("<int:pk>/reopen/", views.lc_reopen, name="lc_reopen"),
    path("<int:pk>/ledger/", views.lc_ledger, name="lc_ledger"),
    path("<int:pk>/products/add/", views.lc_item_add, name="lc_item_add"),
    path("<int:pk>/products/<int:item_pk>/edit/", views.lc_item_edit, name="lc_item_edit"),
    path("<int:pk>/products/<int:item_pk>/delete/", views.lc_item_delete, name="lc_item_delete"),
    path("<int:pk>/charges/add/", views.lc_charge_add, name="lc_charge_add"),
    path("<int:pk>/charges/<int:charge_pk>/edit/", views.lc_charge_edit, name="lc_charge_edit"),
    path("<int:pk>/charges/<int:charge_pk>/delete/", views.lc_charge_delete, name="lc_charge_delete"),
]
