from django.urls import path

from . import views

app_name = "deals"

urlpatterns = [
    path("<int:deal_pk>/reviews/", views.deal_reviews_view, name="deal_reviews"),
]
