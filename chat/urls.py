from django.urls import path

from . import views

urlpatterns = [
    path("", views.chat_home, name="chat"),
    path("start/", views.chat_start, name="chat_start"),
    path("<int:pk>/poll/", views.chat_poll, name="chat_poll"),
    path("<int:pk>/send/", views.chat_send, name="chat_send"),
    path("<int:pk>/resolve/", views.chat_resolve, name="chat_resolve"),
]
