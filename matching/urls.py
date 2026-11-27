from django.urls import path

from . import views

app_name = "matching"

urlpatterns = [
    path("", views.MatchListView.as_view(), name="list"),
    path("<int:pk>/", views.match_detail_view, name="detail"),
]
