from django.urls import path

from . import views

app_name = "buyrequests"

urlpatterns = [
    path("", views.BuyRequestListView.as_view(), name="list"),
    path(
        "my/",
        views.BuyRequestListView.as_view(mine_only=True),
        name="my_requests",
    ),
    path("add/", views.BuyRequestCreateView.as_view(), name="add"),
    path("<id:pk>/edit/", views.BuyRequestUpdateView.as_view(), name="edit"),
    path("<id:pk>/delete/", views.BuyRequestDeleteView.as_view(), name="delete"),
    path("<id:pk>/archive/", views.request_archive_toggle_view, name="archive"),
    path("<id:pk>/favorite/", views.request_toggle_favorite_view, name="toggle_favorite"),
    path("favorites/", views.favorites_view, name="favorites"),
    path("moderation/", views.RequestModerationListView.as_view(), name="moderation"),
    path(
        "moderation/<id:pk>/approve/",
        views.request_moderate_approve_view,
        name="moderate_approve",
    ),
    path(
        "moderation/<id:pk>/reject/",
        views.request_moderate_reject_view,
        name="moderate_reject",
    ),
    path("<id:pk>/admin-delete/", views.request_admin_delete_view, name="admin_delete"),
    path("<id:pk>/complain/", views.request_complain_view, name="complain"),
    path("<id:pk>/", views.BuyRequestDetailView.as_view(), name="detail"),
]
