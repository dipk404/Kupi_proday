from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_POST
from django.views.generic import RedirectView
from django_ratelimit.decorators import ratelimit

from core.limits import LOGIN_IP_RATE, LOGIN_USERNAME_RATE, TOO_MANY_LOGINS
from core.ratelimits import method_post_limit

from . import views
from .forms import LoginForm, StyledPasswordResetForm, StyledSetPasswordForm

app_name = "accounts"


@method_decorator(ratelimit(key="ip", rate="5/h", method="POST", block=True), name="dispatch")
class RateLimitedPasswordResetView(auth_views.PasswordResetView):
    pass


@method_post_limit("login_ip", LOGIN_IP_RATE, "ip", TOO_MANY_LOGINS)
@method_post_limit("login_username", LOGIN_USERNAME_RATE, "post:username", TOO_MANY_LOGINS)
class RateLimitedLoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    authentication_form = LoginForm


urlpatterns = [
    path("register/", views.register_view, name="register"),
    path(
        "login/",
        RateLimitedLoginView.as_view(),
        name="login",
    ),
    path(
        "logout/",
        require_POST(auth_views.LogoutView.as_view()),
        name="logout",
    ),
    path(
        "profile/",
        RedirectView.as_view(pattern_name="accounts:settings", permanent=False),
        name="profile",
    ),
    path("users/<int:pk>/profile/", views.public_profile_view, name="public_profile"),
    path("profile/delete/", views.profile_delete_view, name="profile_delete"),
    path("settings/", views.settings_view, name="settings"),
    path("settings/password/", views.settings_password_view, name="settings_password"),
    path("settings/sessions/", views.sessions_view, name="sessions"),
    path(
        "settings/sessions/logout-others/",
        views.logout_other_sessions_view,
        name="logout_other_sessions",
    ),
    path("users/", views.UserListView.as_view(), name="user_list"),
    path("users/<int:pk>/promote/", views.user_promote_admin_view, name="user_promote"),
    path("users/<int:pk>/block/", views.user_block_view, name="user_block"),
    path("users/<int:pk>/delete/", views.user_delete_view, name="user_delete"),
    path("users/<int:pk>/ban/", views.user_ban_view, name="user_ban"),
    path("users/<int:pk>/quick-unban/", views.user_quick_unban_view, name="user_quick_unban"),
    path("users/<int:pk>/ban-delete/", views.user_ban_delete_view, name="user_ban_delete"),
    path(
        "banned-contacts/",
        views.BannedContactListView.as_view(),
        name="banned_contacts",
    ),
    path(
        "banned-contacts/<int:pk>/unban/",
        views.banned_contact_unban_view,
        name="banned_contact_unban",
    ),
    path(
        "confirm/<uidb64>/<token>/",
        views.confirm_email_view,
        name="confirm_email",
    ),
    path(
        "confirm-contact/<str:payload>/",
        views.confirm_contact_change_view,
        name="confirm_contact_change",
    ),
    path(
        "password-reset/",
        RateLimitedPasswordResetView.as_view(
            template_name="accounts/password_reset_form.html",
            email_template_name="accounts/email/password_reset_email.txt",
            html_email_template_name="accounts/email/password_reset_email.html",
            subject_template_name="accounts/email/password_reset_subject.txt",
            form_class=StyledPasswordResetForm,
            success_url=reverse_lazy("accounts:password_reset_done"),
        ),
        name="password_reset",
    ),
    path(
        "password-reset/done/",
        auth_views.PasswordResetDoneView.as_view(
            template_name="accounts/password_reset_done.html",
        ),
        name="password_reset_done",
    ),
    path(
        "reset/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(
            template_name="accounts/password_reset_confirm.html",
            form_class=StyledSetPasswordForm,
            success_url=reverse_lazy("accounts:password_reset_complete"),
        ),
        name="password_reset_confirm",
    ),
    path(
        "reset/done/",
        auth_views.PasswordResetCompleteView.as_view(
            template_name="accounts/password_reset_complete.html",
        ),
        name="password_reset_complete",
    ),
]
