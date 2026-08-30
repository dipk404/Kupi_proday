"""
config/urls.py — корневая маршрутизация проекта «Купи-Продай».

Маршруты ads/buyrequests/matching будут подключены на Этапе 3 и 4,
когда появятся соответствующие views (CRUD, поиск, сопоставление).
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("ads/", include("ads.urls")),
    path("requests/", include("buyrequests.urls")),
    path("matches/", include("matching.urls")),
    path("notifications/", include("notifications.urls")),
    path("", include("core.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
