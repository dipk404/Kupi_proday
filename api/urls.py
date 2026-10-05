"""
api/urls.py

Маршруты публичного API. Схема OpenAPI доступна на /api/schema/,
Swagger UI и ReDoc — на /api/docs/ и /api/redoc/.
"""

from django.urls import path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)

from . import views

app_name = "api"

urlpatterns = [
    path("", views.ApiRootView.as_view(), name="root"),
    # Публичное чтение: доступно всем, но контакты скрыты от посторонних,
    # а записи на модерации наружу не выдаются.
    path("ads/", views.AdListView.as_view(), name="ad-list"),
    path("ads/<int:pk>/", views.AdDetailView.as_view(), name="ad-detail"),
    path("requests/", views.BuyRequestListView.as_view(), name="request-list"),
    path("requests/<int:pk>/", views.BuyRequestDetailView.as_view(), name="request-detail"),
    # Свои объекты: создание, просмотр, изменение и удаление.
    path("my/ads/", views.MyAdListCreateView.as_view(), name="my-ad-list"),
    path("my/ads/<int:pk>/", views.AdOwnerDetailView.as_view(), name="my-ad-detail"),
    path(
        "my/requests/",
        views.MyBuyRequestListCreateView.as_view(),
        name="my-request-list",
    ),
    path(
        "my/requests/<int:pk>/",
        views.BuyRequestOwnerDetailView.as_view(),
        name="my-request-detail",
    ),
    # OpenAPI.
    path("schema/", SpectacularAPIView.as_view(), name="schema"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="api:schema"), name="docs"),
    path("redoc/", SpectacularRedocView.as_view(url_name="api:schema"), name="redoc"),
]
