from django.contrib.auth import views as auth_views
from django.urls import path

from . import views
from .forms import RoleLoginForm

urlpatterns = [
    path("", views.account_dashboard, name="account_dashboard"),
    path("receivable/", views.receivable, name="receivable"),
    path("payable/", views.payable, name="payable"),
    path("login/", auth_views.LoginView.as_view(template_name="accounts/login.html",
                                                redirect_authenticated_user=True,
                                                authentication_form=RoleLoginForm), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("company/", views.company_settings, name="company_settings"),
    path("password/", auth_views.PasswordChangeView.as_view(template_name="accounts/password_change.html",
                                                            success_url="/"), name="password_change"),
    path("team/", views.team, name="team"),
    path("team/add/", views.team_add, name="team_add"),
    path("team/<int:pk>/toggle/", views.team_toggle, name="team_toggle"),
    path("team/<int:pk>/reset/", views.team_reset, name="team_reset"),
]
