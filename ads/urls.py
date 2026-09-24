from django.urls import path

from . import views

app_name = "ads"

urlpatterns = [
    path("", views.AdListView.as_view(), name="list"),
    path("my/", views.AdListView.as_view(mine_only=True), name="my_ads"),
    path("add/", views.AdCreateView.as_view(), name="add"),
    path("<int:pk>/edit/", views.AdUpdateView.as_view(), name="edit"),
    path("<int:pk>/delete/", views.AdDeleteView.as_view(), name="delete"),
    path("<int:pk>/archive/", views.ad_archive_toggle_view, name="archive"),
    path("<int:pk>/print/", views.ad_print_view, name="print"),
    path("<int:pk>/favorite/", views.ad_toggle_favorite_view, name="toggle_favorite"),
    path("favorites/", views.favorites_view, name="favorites"),
    path("moderation/", views.AdModerationListView.as_view(), name="moderation"),
    path("moderation/<int:pk>/approve/", views.ad_moderate_approve_view, name="moderate_approve"),
    path("moderation/<int:pk>/reject/", views.ad_moderate_reject_view, name="moderate_reject"),
    path("<int:pk>/admin-delete/", views.ad_admin_delete_view, name="admin_delete"),
    path("<int:pk>/complain/", views.ad_complain_view, name="complain"),
    path("<int:pk>/", views.AdDetailView.as_view(), name="detail"),
]
