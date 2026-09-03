from django.contrib.auth import views as auth_views
from django.urls import path
from django.views.decorators.http import require_POST

from . import views
from .forms import LoginForm

app_name = "accounts"

urlpatterns = [
    path("register/", views.register_view, name="register"),
    path(
        "login/",
        auth_views.LoginView.as_view(
            template_name="accounts/login.html", authentication_form=LoginForm
        ),
        name="login",
    ),
    path(
        "logout/",
        require_POST(auth_views.LogoutView.as_view()),
        name="logout",
    ),
    path("profile/", views.profile_view, name="profile"),
    path("profile/delete/", views.profile_delete_view, name="profile_delete"),
    path("users/", views.user_list_view, name="user_list"),
    path("users/<int:pk>/block/", views.user_block_view, name="user_block"),
    path("users/<int:pk>/delete/", views.user_delete_view, name="user_delete"),
    path("users/<int:pk>/ban/", views.user_ban_view, name="user_ban"),
    path("users/<int:pk>/ban-delete/", views.user_ban_delete_view, name="user_ban_delete"),
    path("banned-contacts/", views.banned_contacts_list_view, name="banned_contacts"),
    path(
        "confirm/<uidb64>/<token>/",
        views.confirm_email_view,
        name="confirm_email",
    ),
]
