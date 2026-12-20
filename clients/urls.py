from django.urls import path

from . import views

urlpatterns = [
    path("", views.client_list, name="client_list"),
    path("add/", views.client_add, name="client_add"),
    path("quick-add/", views.client_quick_add, name="client_quick_add"),
    path("<int:pk>/", views.client_detail, name="client_detail"),
    path("<int:pk>/edit/", views.client_edit, name="client_edit"),
    path("<int:pk>/ledger/", views.client_ledger, name="client_ledger"),
    path("<int:pk>/receive/", views.client_receive, name="client_receive"),
    path("<int:pk>/login/", views.client_login, name="client_login"),
]
