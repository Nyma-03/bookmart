from django.urls import path

from . import views

urlpatterns = [
    path("", views.stock_list, name="stock_list"),
    path("save/", views.stock_bulk_save, name="stock_bulk_save"),
    path("add/", views.add_book, name="add_book"),
    path("quick-add/", views.book_quick_add, name="book_quick_add"),
    path("edit/<int:pk>/", views.edit_book, name="edit_book"),
    path("delete/<int:pk>/", views.delete_book, name="delete_book"),
]
