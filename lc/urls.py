from django.urls import path

from . import views

urlpatterns = [
    path("", views.lc_list, name="lc_list"),
    path("new/", views.lc_add, name="lc_add"),
    path("report/", views.lc_report, name="lc_report"),
    path("charges/", views.charge_type_list, name="charge_type_list"),
    path("charges/new/", views.charge_type_add, name="charge_type_add"),
    path("charges/<int:pk>/edit/", views.charge_type_edit, name="charge_type_edit"),
    path("<int:pk>/", views.lc_detail, name="lc_detail"),
    path("<int:pk>/edit/", views.lc_edit, name="lc_edit"),
    path("<int:pk>/delete/", views.lc_delete, name="lc_delete"),
    path("<int:pk>/charges/add/", views.lc_charge_add, name="lc_charge_add"),
    path("<int:pk>/charges/<int:charge_pk>/delete/", views.lc_charge_delete, name="lc_charge_delete"),
]
