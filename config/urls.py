from decouple import config
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path, register_converter

from core.converters import LimitedIntConverter

# Ограниченный числовой id: строки длиннее 18 цифр не совпадают с маршрутом
# и дают 404, а не ошибку переполнения поля БД.
register_converter(LimitedIntConverter, "id")

admin_path = config("ADMIN_URL", default="admins/")

# Своя обработка 403: отличаем Ratelimited от отказа в правах и пишем причину
# в консоль. CSRF обрабатывается отдельно через CSRF_FAILURE_VIEW.
handler403 = "core.views.permission_denied_view"

urlpatterns = [
    path(admin_path, admin.site.urls),
    path("api/", include("api.urls")),
    path("accounts/", include("accounts.urls")),
    path("ads/", include("ads.urls")),
    path("requests/", include("buyrequests.urls")),
    path("matches/", include("matching.urls")),
    path("notifications/", include("notifications.urls")),
    path("deals/", include("deals.urls")),
    path("", include("core.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
