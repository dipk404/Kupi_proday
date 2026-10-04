from django.urls import path

from . import views

app_name = "deals"

urlpatterns = [
    path("<int:deal_pk>/reviews/", views.deal_reviews_view, name="deal_reviews"),
    path(
        "users/<int:target_pk>/review/",
        views.profile_review_create_view,
        name="profile_review_create",
    ),
    path("reviews/<int:pk>/update/", views.review_update_view, name="review_update"),
    path("reviews/<int:pk>/delete-own/", views.review_delete_own_view, name="review_delete_own"),
    path("reviews/<int:pk>/delete/", views.review_delete_view, name="review_delete"),
    path("reviews/<int:pk>/report/", views.review_report_view, name="review_report"),
    path("reviews/moderation/", views.ReportedReviewsListView.as_view(), name="reported_reviews"),
    path(
        "reviews/<int:pk>/dismiss-report/",
        views.review_dismiss_report_view,
        name="review_dismiss_report",
    ),
]
