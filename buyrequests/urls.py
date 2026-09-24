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
    path("<int:pk>/edit/", views.BuyRequestUpdateView.as_view(), name="edit"),
    path("<int:pk>/delete/", views.BuyRequestDeleteView.as_view(), name="delete"),
    path("<int:pk>/archive/", views.request_archive_toggle_view, name="archive"),
    path("<int:pk>/favorite/", views.request_toggle_favorite_view, name="toggle_favorite"),
    path("favorites/", views.favorites_view, name="favorites"),
    path("moderation/", views.RequestModerationListView.as_view(), name="moderation"),
    path(
        "moderation/<int:pk>/approve/",
        views.request_moderate_approve_view,
        name="moderate_approve",
    ),
    path(
        "moderation/<int:pk>/reject/",
        views.request_moderate_reject_view,
        name="moderate_reject",
    ),
    path("<int:pk>/admin-delete/", views.request_admin_delete_view, name="admin_delete"),
    path("<int:pk>/complain/", views.request_complain_view, name="complain"),
    path("<int:pk>/", views.BuyRequestDetailView.as_view(), name="detail"),
]
