"""
core/middleware.py

BannedUserRestrictionMiddleware — при действующем бане (is_currently_banned)
пользователю доступны только главная страница, уведомления и собственный
профиль; на любой другой маршрут выполняется редирект на главную с
понятным сообщением. Покрывает всю площадку разом, а не точечными
миксинами на каждом представлении.

AdminTwoFactorEnforcementMiddleware — второй фактор (TOTP) для
администраторов: без подтверждённого устройства или без ввода кода в текущей
сессии административные маршруты недоступны.
"""

from datetime import timedelta

import django_otp
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.shortcuts import redirect
from django.urls import resolve, reverse
from django.utils import timezone

from accounts.models import BannedContact

ALLOWED_VIEW_NAMES_WHILE_BANNED = {
    "core:home",
    "notifications:list",
    "notifications:read",
    "notifications:read_all",
    "notifications:bulk_delete",
    "accounts:profile",
    "accounts:logout",
}

# Административные маршруты проекта: те же представления, что закрыты
# декораторами admin_required / AdminRequiredMixin. Список хранится явно,
# чтобы правило двух факторов нельзя было случайно обойти новым
# представлением.
ADMIN_VIEW_NAMES = {
    "core:admin_dashboard",
    "core:audit_log",
    "accounts:user_list",
    "accounts:user_promote",
    "accounts:user_block",
    "accounts:user_delete",
    "accounts:user_ban",
    "accounts:user_quick_unban",
    "accounts:user_ban_delete",
    "accounts:banned_contacts",
    "accounts:banned_contact_unban",
    "ads:moderation",
    "ads:admin_delete",
    "buyrequests:moderation",
    "buyrequests:admin_delete",
    "deals:reported_reviews",
}

# Django admin по пути /admin/.
DJANGO_ADMIN_PREFIX = "/admin/"

# Эти маршруты должны оставаться доступными всегда, иначе администратор
# без устройства не сможет выйти из тупика (не сможет настроить 2FA).
TOTP_EXEMPT_VIEW_NAMES = {
    "accounts:otp_setup",
    "accounts:otp_verify",
    "accounts:otp_codes",
    "accounts:otp_disable",
    "accounts:logout",
    "accounts:settings",
}

PENDING_CONTACT_APPLY_DELAY = timedelta(days=3)

OTP_VERIFY_URL_NAME = "accounts:otp_verify"

UserModel = get_user_model()


def _is_admin(user):
    """Администратор площадки: роль ADMIN или суперпользователь Django."""
    return bool(user.is_superuser or getattr(user, "is_admin_role", False))


class ApplyPendingContactChangesMiddleware:
    """Применяет только отложенную смену телефона (pending_phone) через
    PENDING_CONTACT_APPLY_DELAY. Email меняется исключительно по ссылке
    подтверждения (confirm_contact_change_view) и здесь не трогается."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            if user.pending_phone and user.pending_change_requested_at:
                if timezone.now() >= user.pending_change_requested_at + PENDING_CONTACT_APPLY_DELAY:
                    can_apply = (
                        not BannedContact.objects.filter(phone=user.pending_phone).exists()
                        and not UserModel.objects.filter(phone=user.pending_phone)
                        .exclude(pk=user.pk)
                        .exists()
                    )
                    if can_apply:
                        user.phone = user.pending_phone
                    user.pending_phone = ""
                    if not user.pending_email:
                        user.pending_change_requested_at = None
                    user.save(
                        update_fields=[
                            "phone",
                            "pending_phone",
                            "pending_change_requested_at",
                        ]
                    )
        return self.get_response(request)


class BannedUserRestrictionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            user
            and user.is_authenticated
            and (getattr(user, "is_currently_banned", False) or getattr(user, "is_blocked", False))
        ):
            try:
                view_name = resolve(request.path_info).view_name
            except Exception:
                view_name = None
            if (
                view_name not in ALLOWED_VIEW_NAMES_WHILE_BANNED
                # /api/ пропускаем: там ответ должен быть JSON (403), а не
                # редирект на главную. Право проверяет api.permissions.NotBanned.
                and not request.path_info.startswith(("/static/", "/media/", "/api/"))
            ):
                if user.is_blocked:
                    message = "Ваш аккаунт заблокирован администрацией."
                else:
                    message = f"Вы временно заблокированы до {user.banned_until:%d.%m.%Y %H:%M}."
                messages.warning(
                    request,
                    f"{message} Доступны только главная страница, уведомления и профиль.",
                )
                return redirect("core:home")
        return self.get_response(request)


class AdminTwoFactorEnforcementMiddleware:
    """Обязательный второй фактор для администраторов.

    Логика:
      * обычные пользователи и анонимы проходят без изменений;
      * администратор без подтверждённого TOTP-устройства при попытке
        попасть в админку отправляется на настройку (QR-код);
      * администратор с устройством, но без введённого в этой сессии кода,
        отправляется на страницу подтверждения;
      * после успешного кода request.user.otp_device заполняется
        django_otp.middleware.OTPMiddleware, и запрос проходит.

    Проверка фактора стоит до бизнес-логики, но после аутентификации,
    поэтому к моменту вызова известен реальный пользователь.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and _is_admin(user):
            try:
                view_name = resolve(request.path_info).view_name
            except Exception:
                view_name = None

            is_protected = request.path_info.startswith(DJANGO_ADMIN_PREFIX) or (
                view_name in ADMIN_VIEW_NAMES
            )
            if is_protected and view_name not in TOTP_EXEMPT_VIEW_NAMES:
                # Устройство уже подтверждено в этой сессии — пропускаем.
                if getattr(user, "otp_device", None) is not None:
                    return self.get_response(request)
                if not django_otp.user_has_device(user, confirmed=True):
                    messages.info(
                        request,
                        "Для доступа к админке включите двухфакторную аутентификацию.",
                    )
                    return redirect("accounts:otp_setup")
                messages.info(request, "Введите код подтверждения для доступа к админке.")
                return redirect(f"{reverse(OTP_VERIFY_URL_NAME)}?next={request.get_full_path()}")
        return self.get_response(request)
