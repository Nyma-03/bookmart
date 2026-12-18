from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.static import serve

from accounts import views as account_views
from . import pwa

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("", account_views.home, name="home"),
    path("manifest.webmanifest", pwa.manifest, name="manifest"),
    path("sw.js", pwa.service_worker, name="sw"),
    path("offline/", pwa.offline, name="offline"),
    path("pwa/icon/<int:company_id>/<int:size>.png", pwa.icon, name="pwa_icon"),
    path("join/<slug:slug>/", account_views.join, name="join"),
    path("platform/", account_views.platform_home, name="platform_home"),
    path("platform/add/", account_views.platform_company_add, name="platform_company_add"),
    path("platform/<int:pk>/edit/", account_views.platform_company_edit, name="platform_company_edit"),
    path("platform/<int:pk>/block/", account_views.platform_company_block, name="platform_company_block"),
    path("platform/<int:pk>/reset/", account_views.platform_company_reset, name="platform_company_reset"),
    path("", include("dashboard.urls")),
    path("inventory/", include("inventory.urls")),
    path("sales/", include("sales.urls")),
    path("clients/", include("clients.urls")),
    path("suppliers/", include("suppliers.urls")),
    path("accounts/", include("accounts.urls")),
    path("portal/", include("portal.urls")),
    path("chat/", include("chat.urls")),
    path("lc/", include("lc.urls")),
]

# Company logos (small files). Served by Django so no extra web-server setup is needed.
urlpatterns += [
    re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT}),
]
