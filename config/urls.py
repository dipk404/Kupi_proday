from decouple import config
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

admin_path = config("ADMIN_URL", default="admins/")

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
