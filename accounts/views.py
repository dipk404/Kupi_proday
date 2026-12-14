"""
accounts/views.py

register_view — сценарий «регистрация» (ТЗ ЛР2-3).
settings_view  — сценарий «редактироватьПрофиль()» (диаграмма классов ЛР16).
confirm_email_view — подтверждение email по ссылке.

Вход/выход (войти()/выйти() из ЛР16) реализованы стандартными
django.contrib.auth.views.LoginView / LogoutView — см. accounts/urls.py.
Переопределять их вручную нет смысла: они уже полностью соответствуют
требованиям ТЗ (сессии, защита от подбора, CSRF).

UserListView / user_block_view / user_delete_view / user_ban_view —
«для администратора: просмотр, блокировка и удаление учётных записей
пользователей» (ТЗ ЛР2-3, п.1.1.1). Список — с пагинацией, поиском и
фильтрами; суперпользователь остаётся недоступен обычному администратору.
"""

import logging
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.tokens import default_token_generator
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.http import require_POST
from django.views.generic import ListView
from django_ratelimit.decorators import ratelimit

from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.audit import log_action
from core.limits import BANNED_REASON_MAX, PASSWORD_MAX, check_text
from core.normalize import normalize_email, normalize_phone
from core.params import parse_int
from core.search import validate_search_filter
from core.validators import plain_text_error
from core.views import PageSizeMixin
from deals.models import Review
from notifications.models import Notification, NotificationType

from . import tasks
from .forms import RegistrationForm, SellerProfileForm, StyledPasswordChangeForm, UserProfileForm
from .models import BAN_DAYS_MAX, BAN_DAYS_MIN, BannedContact, User, UserSession
from .permissions import AdminRequiredMixin, admin_required, can_manage_user
from .sessions import current_session_key, drop_sessions, prune_dead_sessions

logger = logging.getLogger("accounts")


@ratelimit(key="ip", rate="5/h", method="POST", block=True)
def register_view(request):
    if request.user.is_authenticated:
        return redirect("core:home")

    if request.method == "POST":
        form = RegistrationForm(request.POST, request=request)
        if form.is_valid():
            email = form.cleaned_data["email"]
            phone = form.cleaned_data["phone"]
            existing = User.objects.filter(email__iexact=email).first()

            if existing is not None:
                # Не подтверждаем и не опровергаем существование аккаунта:
                # письмо владельцу уходит в очередь, а пользователь видит тот
                # же «пустой» экран, что и при успешной регистрации.
                login_url = request.build_absolute_uri(reverse("accounts:login"))
                tasks.send_already_registered_notice.delay(
                    email=existing.email,
                    username=existing.username,
                    login_url=login_url,
                )
                return render(request, "accounts/check_email.html", {"email": email})

            if User.objects.filter(phone=phone).exists():
                # Ответ не раскрывает факт регистрации телефона — тот же экран,
                # письма посторонним не отправляются.
                return render(request, "accounts/check_email.html", {"email": email})

            try:
                with transaction.atomic():
                    user = form.save()
                    user.is_active = False
                    user.save(update_fields=["is_active"])

                    uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
                    token = default_token_generator.make_token(user)
                    confirm_url = request.build_absolute_uri(
                        reverse("accounts:confirm_email", kwargs={"uidb64": uidb64, "token": token})
                    )
                # Письмо уходит в очередь уже после коммита транзакции:
                # недоступность очереди или почты не должна откатывать
                # регистрацию — пользователь всё равно увидит «проверьте почту»
                # и сможет запросить письмо повторно.
                try:
                    tasks.send_registration_confirmation.delay(
                        user_id=user.pk, confirm_url=confirm_url
                    )
                except Exception:
                    logger.exception("Не удалось поставить письмо о регистрации в очередь")
                return render(request, "accounts/check_email.html", {"email": user.email})
            except Exception:
                logger.exception("Ошибка при регистрации пользователя")
                messages.error(
                    request,
                    "Не удалось отправить письмо с подтверждением "
                    "(проблема с почтовым сервером или сетью). "
                    "Попробуйте зарегистрироваться ещё раз.",
                )
    else:
        form = RegistrationForm(request=request)

    return render(request, "accounts/register.html", {"form": form})


@ratelimit(key="ip", rate="20/h", method="GET", block=True)
def confirm_email_view(request, uidb64, token):
    try:
        uid = urlsafe_base64_decode(uidb64).decode()
    except (TypeError, ValueError, OverflowError):
        uid = None

    user = User.objects.filter(pk=uid).first() if uid else None

    if user is not None and default_token_generator.check_token(user, token):
        if user.is_active:
            messages.info(request, "Аккаунт уже активирован. Войдите в систему.")
            return redirect("accounts:login")
        user.is_active = True
        user.email_confirmed = True
        user.save(update_fields=["is_active", "email_confirmed"])
        messages.success(request, "E-mail подтверждён. Войдите в систему")
        return redirect("accounts:login")

    return render(request, "accounts/confirm_invalid.html")


def profile_summary(user):
    """Счётчики профиля: предложения, запросы, отзывы.

    Публичная страница профиля и настройки собирали эти три почти
    одинаковых запроса вручную — теперь общий помощник.
    """
    return {
        "ads_count": Ad.objects.filter(
            seller=user, status__in=[AdStatus.PUBLISHED, AdStatus.ARCHIVED]
        ).count(),
        "requests_count": BuyRequest.objects.filter(
            buyer=user, status__in=[RequestStatus.ACTIVE, RequestStatus.ARCHIVED]
        ).count(),
        "reviews_count": Review.objects.filter(target=user).count(),
    }


def profile_reviews(user):
    """Отзывы о пользователе: сначала новые, автор подтягивается одним запросом."""
    return Review.objects.filter(target=user).select_related("author").order_by("-created_at")


def public_profile_view(request, pk):
    """Публичная страница профиля пользователя (доступна без входа)."""

    user = get_object_or_404(User, pk=pk)
    viewer_is_admin = request.user.is_authenticated and (
        request.user.is_superuser or request.user.is_admin_role
    )
    if not viewer_is_admin and not user.is_active:
        raise Http404("Профиль недоступен.")
    return render(
        request,
        "accounts/public_profile.html",
        {
            "profile_user": user,
            "profiles": user.get_profiles(),
            "viewer_is_admin": viewer_is_admin,
            "can_manage": can_manage_user(request.user, user),
            "reviews": profile_reviews(user),
            **profile_summary(user),
        },
    )


# --- Управление учётными записями (Администратор) -------------------------------


def _deny_manage(request, target):
    """Сообщение об отказе в управлении и возврат к списку пользователей."""
    if target.pk == request.user.pk:
        messages.error(request, "Нельзя управлять собственной учётной записью.")
    elif target.is_owner:
        messages.error(request, "Владельцем сервиса управлять нельзя.")
    elif target.is_superuser:
        messages.error(request, "Управлять суперпользователем может только владелец сервиса.")
    elif target.is_admin_role:
        messages.error(request, "Управлять администраторами может только главный администратор.")
    else:
        messages.error(request, "У вас нет прав на управление этой учётной записью.")
    return redirect("accounts:user_list")


class UserListView(AdminRequiredMixin, PageSizeMixin, ListView):
    """
    Список учётных записей: поиск (email / логин / телефон), фильтры по
    статусу и роли, пагинация 10/20/50.

    Обычный администратор не видит суперпользователей и не может ими
    управлять — это дополнительно проверяется в действиях над записью.
    """

    model = User
    template_name = "accounts/user_list.html"
    context_object_name = "users"

    def get_queryset(self):
        qs = User.objects.exclude(pk=self.request.user.pk)
        if not self.request.user.is_superuser:
            # Суперпользователями управляет только суперпользователь.
            qs = qs.exclude(is_superuser=True)

        self.query = self.request.GET.get("q", "")
        clean_query, search_error = validate_search_filter(self.query, max_length=100)
        self.query_error = plain_text_error(self.query, "Поиск") or search_error
        if self.query_error and self.query:
            # Невалидный непустой поиск даёт пустой список, а не всех пользователей.
            return qs.none()
        if clean_query:
            qs = qs.filter(
                Q(email__icontains=clean_query)
                | Q(username__icontains=clean_query)
                | Q(phone__icontains=clean_query)
            )

        self.status = self.request.GET.get("status", "")
        if self.status == "active":
            qs = qs.filter(is_active=True, is_blocked=False, banned_until__isnull=True)
        elif self.status == "blocked":
            qs = qs.filter(is_blocked=True)
        elif self.status == "banned":
            qs = qs.filter(banned_until__gt=timezone.now())

        self.role = self.request.GET.get("role", "")
        if self.role in dict(User.Role.choices):
            qs = qs.filter(role=self.role)

        return qs.order_by("-date_joined", "pk")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["query"] = getattr(self, "query", "")
        ctx["query_error"] = getattr(self, "query_error", "")
        ctx["status_filter"] = getattr(self, "status", "")
        ctx["role_filter"] = getattr(self, "role", "")
        ctx["status_choices"] = (
            ("active", "Активен"),
            ("blocked", "Заблокирован"),
            ("banned", "В бане"),
        )
        ctx["role_choices"] = User.Role.choices
        ctx["filter_fields"] = [
            {
                "name": "q",
                "label": "Поиск",
                "col": "col-md-4",
                "value": ctx["query"],
                "placeholder": "email, логин или телефон",
                "maxlength": 100,
            },
            {
                "name": "status",
                "label": "Статус",
                "col": "col-md-2",
                "value": ctx["status_filter"],
                "choices": ctx["status_choices"],
                "empty_label": "любой",
            },
            {
                "name": "role",
                "label": "Роль",
                "col": "col-md-4",
                "value": ctx["role_filter"],
                "choices": ctx["role_choices"],
                "empty_label": "любая",
            },
        ]
        ctx["filters_active"] = any(field.get("value") for field in ctx["filter_fields"])
        ctx["filter_submit_label"] = "Найти"
        ctx["filter_submit_col"] = "col-md-4"
        ctx["filter_reset_url"] = reverse("accounts:user_list")
        return ctx


@admin_required
def user_block_view(request, pk):
    if request.method != "POST":
        return redirect("accounts:user_list")
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "Нельзя заблокировать самого себя.")
        return redirect("accounts:user_list")
    if not can_manage_user(request.user, target):
        return _deny_manage(request, target)
    target.is_blocked = not target.is_blocked
    target.save(update_fields=["is_blocked"])
    Notification.objects.create(
        user=target,
        notif_type=(
            NotificationType.ACCOUNT_BLOCKED
            if target.is_blocked
            else NotificationType.ACCOUNT_UNBLOCKED
        ),
        text=(
            "Ваш аккаунт заблокирован администратором."
            if target.is_blocked
            else "Ваш аккаунт снова активирован."
        ),
    )
    action = "заблокирован" if target.is_blocked else "разблокирован"
    logger.info("Админ %s %s вход для %s", request.user.username, action, target.username)
    log_action(
        request,
        "user.block" if target.is_blocked else "user.unblock",
        target,
        email=target.email,
    )
    messages.success(
        request,
        f"Пользователь «{target.email}» "
        f"{'заблокирован' if target.is_blocked else 'разблокирован'}.",
    )
    return redirect("accounts:user_list")


@admin_required
def user_delete_view(request, pk):
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "Нельзя удалить самого себя.")
        return redirect("accounts:user_list")
    if not can_manage_user(request.user, target):
        return _deny_manage(request, target)
    if request.method == "POST":
        user_email = target.email
        username = target.username
        log_action(request, "user.delete", target, email=user_email)
        target.delete()
        logger.info("Админ %s удалил аккаунт %s", request.user.username, username)
        messages.success(request, f"Учётная запись «{user_email}» полностью удалена.")
        return redirect("accounts:user_list")
    return render(request, "accounts/user_confirm_delete.html", {"target": target})


@require_POST
@admin_required
def user_promote_admin_view(request, pk):
    if not request.user.is_superuser:
        messages.error(
            request, "Назначать и снимать права администратора может только суперпользователь."
        )
        return redirect("accounts:user_list")
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "Нельзя изменить статус администратора у самого себя.")
        return redirect("accounts:user_list")
    if not can_manage_user(request.user, target):
        return _deny_manage(request, target)
    if target.is_superuser:
        messages.error(request, "Роль суперпользователя изменить нельзя.")
        return redirect("accounts:user_list")

    if target.role == User.Role.ADMIN:
        target.role = User.Role.USER
        target.save(update_fields=["role"])
        log_action(request, "user.role_revoke", target, role=User.Role.USER)
        messages.success(request, f"«{target.username}» больше не администратор.")
    else:
        target.role = User.Role.ADMIN
        target.save(update_fields=["role"])
        log_action(request, "user.role_grant", target, role=User.Role.ADMIN)
        messages.success(request, f"«{target.username}» назначен администратором.")
    return redirect("accounts:user_list")


@admin_required
def user_ban_view(request, pk):
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "Нельзя заблокировать самого себя.")
        return redirect("accounts:user_list")
    if not can_manage_user(request.user, target):
        return _deny_manage(request, target)

    if request.method == "POST":
        if "unban" in request.POST:
            target.banned_until = None
            target.save(update_fields=["banned_until"])
            Notification.objects.create(
                user=target,
                notif_type=NotificationType.ACCOUNT_UNBANNED,
                text="Блокировка вашего аккаунта снята администратором.",
            )
            logger.info("Админ %s снял бан с %s", request.user.username, target.username)
            log_action(request, "user.unban", target, email=target.email)
            messages.success(request, f"Блокировка «{target.username}» снята.")
        else:
            raw_days = request.POST.get("days", "")
            if not isinstance(raw_days, str) or len(raw_days) > 12:
                days = None
            else:
                days = parse_int(raw_days, None, minimum=BAN_DAYS_MIN, maximum=BAN_DAYS_MAX)
            if days is None:
                messages.error(
                    request,
                    f"Срок блокировки: от {BAN_DAYS_MIN} до {BAN_DAYS_MAX} дней.",
                )
                return redirect("accounts:user_ban", pk=pk)
            target.banned_until = timezone.now() + timedelta(days=days)
            target.save(update_fields=["banned_until"])
            Notification.objects.create(
                user=target,
                notif_type=NotificationType.ACCOUNT_BANNED,
                text=f"Ваш аккаунт заблокирован до {target.banned_until:%d.%m.%Y %H:%M}.",
            )
            logger.info(
                "Админ %s забанил %s на %s дней",
                request.user.username,
                target.username,
                days,
            )
            log_action(
                request,
                "user.ban",
                target,
                email=target.email,
                days=days,
                banned_until=target.banned_until.isoformat(),
            )
            messages.success(
                request,
                f"«{target.username}» заблокирован до {target.banned_until:%d.%m.%Y %H:%M}.",
            )
        return redirect("accounts:user_list")

    return render(request, "accounts/user_ban.html", {"target": target})


@login_required
def profile_delete_view(request):
    if request.method == "POST":
        password = request.POST.get("password", "")
        if len(password) > PASSWORD_MAX:
            error = (
                f"Поле «Пароль» слишком длинное: максимум {PASSWORD_MAX} символов "
                f"(введено {len(password)})"
            )
        elif not password or not request.user.check_password(password):
            error = "В поле «Пароль»: Неверный пароль."
        else:
            error = ""
        if error:
            return render(request, "accounts/profile_confirm_delete.html", {"error": error})
        user_email = request.user.email
        user_to_delete = request.user
        logout(request)
        user_to_delete.delete()
        messages.success(request, f"Учётная запись «{user_email}» удалена.")
        return redirect("core:home")
    return render(request, "accounts/profile_confirm_delete.html")


@require_POST
@admin_required
def user_quick_unban_view(request, pk):
    target = get_object_or_404(User, pk=pk)
    if not can_manage_user(request.user, target):
        return _deny_manage(request, target)
    if not target.is_currently_banned:
        messages.info(request, f"«{target.username}» не заблокирован.")
        return redirect("accounts:user_list")
    target.banned_until = None
    target.save(update_fields=["banned_until"])
    log_action(request, "user.quick_unban", target, email=target.email)
    messages.success(request, f"Блокировка «{target.username}» снята.")
    return redirect("accounts:user_list")


@admin_required
def user_ban_delete_view(request, pk):
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "Нельзя удалить самого себя.")
        return redirect("accounts:user_list")
    if not can_manage_user(request.user, target):
        return _deny_manage(request, target)

    if request.method == "POST":
        reason = request.POST.get("reason", "").strip()
        error = plain_text_error(reason, "Причина", multiline=True) or check_text(
            reason, "Причина", BANNED_REASON_MAX, required_message=""
        )
        if error:
            messages.error(request, error)
            return redirect("accounts:user_list")
        BannedContact.objects.create(
            email=normalize_email(target.email),
            phone=normalize_phone(target.phone) if target.phone else "",
            reason=reason,
            banned_by=request.user,
        )
        username = target.username
        log_action(
            request,
            "user.ban_delete",
            target,
            email=target.email,
            phone=target.phone,
            reason=reason,
        )
        target.delete()
        logger.info(
            "Админ %s забанил и удалил %s (причина: %s)",
            request.user.username,
            username,
            reason,
        )
        messages.success(
            request,
            f"Учётная запись «{username}» удалена, email и телефон "
            f"занесены в чёрный список — повторная регистрация с ними "
            f"невозможна.",
        )
        return redirect("accounts:user_list")

    return render(request, "accounts/user_ban_delete_confirm.html", {"target": target})


class BannedContactListView(AdminRequiredMixin, PageSizeMixin, ListView):
    """Чёрный список контактов: постранично, как и остальные админские списки."""

    model = BannedContact
    template_name = "accounts/banned_contacts_list.html"
    context_object_name = "contacts"
    queryset = BannedContact.objects.select_related("banned_by").order_by("-created_at", "-pk")


@admin_required
def banned_contact_unban_view(request, pk):
    contact = get_object_or_404(BannedContact, pk=pk)
    if request.method == "POST":
        banned_by = contact.banned_by
        if banned_by and (banned_by.is_owner or banned_by.is_superuser):
            if request.user.pk != banned_by.pk:
                messages.error(
                    request,
                    "Снять блокировку, внесённую владельцем (суперпользователем), может только он",
                )
                return redirect("accounts:banned_contacts")
        identifier = contact.email or contact.phone
        log_action(
            request,
            "banned_contact.delete",
            contact,
            email=contact.email,
            phone=contact.phone,
        )
        contact.delete()
        messages.success(request, f"«{identifier}» удалён из чёрного списка.")
    return redirect("accounts:banned_contacts")


@login_required
def settings_view(request):
    user = request.user
    seller_profile = getattr(user, "seller_profile", None)

    # Снимок старых значений ДО создания формы — ModelForm с
    # instance=user мутирует user.email/user.phone уже во время
    # is_valid(), поэтому сравнивать нужно именно с этим снимком.
    old_email = user.email
    old_phone = user.phone

    user_form = UserProfileForm(request.POST if request.method == "POST" else None, instance=user)
    seller_form = (
        SellerProfileForm(
            request.POST if request.method == "POST" else None,
            instance=seller_profile,
        )
        if seller_profile is not None
        else None
    )

    if (
        request.method == "POST"
        and user_form.is_valid()
        and (seller_form is None or seller_form.is_valid())
    ):
        new_email = user_form.cleaned_data.get("email")
        new_phone = user_form.cleaned_data.get("phone")
        email_changed = bool(new_email and new_email.lower() != old_email.lower())
        phone_changed = bool(new_phone and new_phone != old_phone)

        current_password = request.POST.get("password", "")
        if (email_changed or phone_changed) and (
            len(current_password) > PASSWORD_MAX
            or not current_password
            or not user.check_password(current_password)
        ):
            # Откатываем мутацию, произведённую формой, и рендерим ошибку.
            user.email = old_email
            user.phone = old_phone
            messages.error(
                request,
                "В поле «Пароль»: Для смены email или телефона введите текущий пароль.",
            )
        else:
            if email_changed:
                # Email применяется только после клика по ссылке из письма,
                # отправленного на новый адрес. Текущий email не трогаем.
                user.email = old_email
                user.pending_email = new_email
            if phone_changed:
                # Телефон применяется автоматически через 3 дня.
                user.phone = old_phone
                user.pending_phone = new_phone
            if email_changed or phone_changed:
                user.pending_change_requested_at = timezone.now()

            user.save()
            if seller_form is not None:
                seller_form.save()

            if email_changed:
                try:
                    _send_email_change_confirmation(request, user, new_email)
                    messages.info(
                        request,
                        "На новый email отправлено письмо с подтверждением. "
                        "Email изменится после перехода по ссылке из письма.",
                    )
                except Exception:
                    logger.exception("Не удалось отправить письмо для подтверждения email")
                    user.pending_email = ""
                    if not user.pending_phone:
                        user.pending_change_requested_at = None
                    user.save(update_fields=["pending_email", "pending_change_requested_at"])
                    messages.error(
                        request,
                        "Не удалось отправить письмо для подтверждения нового email. "
                        "Попробуйте ещё раз.",
                    )
            elif phone_changed:
                messages.info(
                    request,
                    "Новый телефон будет применён автоматически через 3 дня.",
                )
            else:
                messages.success(request, "Профиль успешно обновлён.")
            return redirect("accounts:settings")

    return render(
        request,
        "accounts/settings.html",
        {
            "user_form": user_form,
            "seller_form": seller_form,
            "active_section": "profile",
            "profiles": user.get_profiles(),
            "pending_applies_at": (
                user.pending_change_requested_at + timedelta(days=3)
                if user.pending_change_requested_at
                else None
            ),
            "reviews": profile_reviews(user),
            **profile_summary(user),
        },
    )


CONTACT_CHANGE_MAX_AGE = timedelta(days=1)
_contact_change_signer = TimestampSigner()


def _send_email_change_confirmation(request, user, new_email):
    """Поставить в очередь письмо со ссылкой подтверждения нового email."""
    signed = _contact_change_signer.sign(f"{user.pk}|{new_email}")
    payload = urlsafe_base64_encode(force_bytes(signed))
    confirm_url = request.build_absolute_uri(
        reverse("accounts:confirm_contact_change", kwargs={"payload": payload})
    )
    tasks.send_email_change_confirmation.delay(
        user_id=user.pk, new_email=new_email, confirm_url=confirm_url
    )


def _notify_old_email_changed(request, user, old_email):
    """Поставить в очередь уведомление старому адресу о смене email."""
    tasks.send_email_changed_notice.delay(
        old_email=old_email, new_email=user.email, username=user.username
    )


def confirm_contact_change_view(request, payload):
    """Применяет новый email после перехода по ссылке из письма."""
    user = None
    new_email = None
    try:
        value = force_str(urlsafe_base64_decode(payload))
        unsigned = _contact_change_signer.unsign(
            value, max_age=CONTACT_CHANGE_MAX_AGE.total_seconds()
        )
        user_pk, new_email = unsigned.rsplit("|", 1)
        user = User.objects.filter(pk=user_pk).first()
    except (BadSignature, SignatureExpired, ValueError, TypeError, UnicodeDecodeError):
        user = None

    if (
        user is None
        or not request.user.is_authenticated
        or request.user.pk != user.pk
        or not user.pending_email
        or user.pending_email.lower() != new_email.lower()
    ):
        return render(request, "accounts/confirm_contact_invalid.html")

    taken = (
        User.objects.filter(email__iexact=user.pending_email).exclude(pk=user.pk).exists()
        or BannedContact.objects.filter(
            email_normalized=normalize_email(user.pending_email)
        ).exists()
    )
    if taken:
        user.pending_email = ""
        if not user.pending_phone:
            user.pending_change_requested_at = None
        user.save(update_fields=["pending_email", "pending_change_requested_at"])
        return render(request, "accounts/confirm_contact_invalid.html")

    old_email = user.email
    user.email = user.pending_email
    user.pending_email = ""
    if not user.pending_phone:
        user.pending_change_requested_at = None
    user.save(update_fields=["email", "pending_email", "pending_change_requested_at"])
    _notify_old_email_changed(request, user, old_email)
    messages.success(request, "Новый email подтверждён и применён.")
    return redirect("accounts:settings")


@login_required
def settings_password_view(request):
    if request.method == "POST":
        form = StyledPasswordChangeForm(user=request.user, data=request.POST)
        if form.is_valid():
            form.save()
            update_session_auth_hash(request, request.user)
            messages.success(request, "Пароль успешно изменён.")
            return redirect("accounts:settings_password")
    else:
        form = StyledPasswordChangeForm(user=request.user)

    return render(
        request,
        "accounts/settings_password.html",
        {"form": form, "active_section": "password"},
    )


@login_required
def sessions_view(request):
    """«Активные сессии»: где пользователь сейчас залогинен.

    Список формируется сигналом user_logged_in, поэтому здесь только
    чтение. Перед показом подчищаются записи об истёкших сессиях.
    """
    current = current_session_key(request)
    sessions = UserSession.objects.filter(user=request.user)
    prune_dead_sessions(sessions)
    rows = [
        {
            "is_current": row.session_key == current,
            "user_agent": row.user_agent,
            "ip_address": row.ip_address,
            "created_at": row.created_at,
        }
        for row in sessions
    ]
    return render(
        request,
        "accounts/sessions.html",
        {
            "sessions": rows,
            "other_sessions": [row for row in rows if not row["is_current"]],
            "current_fingerprint": current,
            "active_section": "sessions",
        },
    )


@login_required
@require_POST
def logout_other_sessions_view(request):
    """Выход со всех устройств, кроме текущего.

    Текущая сессия по умолчанию сохраняется: иначе после нажатия кнопки
    пользователь терял бы доступ к сайту до повторного входа. Чтобы
    разлогинить и текущее устройство, на странице есть отдельная форма
    (logout_key=current).
    """
    logout_everywhere = request.POST.get("logout_key") == "current"
    user = request.user
    others = UserSession.objects.filter(user=user).exclude(session_key=current_session_key(request))
    message = (
        "Вы вышли из системы на всех устройствах."
        if logout_everywhere
        else "Вы вышли из системы на всех других устройствах."
    )

    terminated = drop_sessions(others, others.values_list("session_key", flat=True))

    if logout_everywhere:
        # Свою сессию завершает сам Django: удалять её запись вручную
        # нельзя — SessionMiddleware прервёт запрос (SessionInterrupted).
        # logout() шлёт user_logged_out, и учёт убирает свою строку.
        terminated += 1

    if terminated:
        # Аудит пишется до logout(): после него request.user уже аноним.
        log_action(
            request,
            "account.logout_other_sessions",
            user,
            sessions_terminated=terminated,
        )

    if logout_everywhere:
        logout(request)

    if terminated:
        messages.success(request, message)

    return redirect("accounts:sessions")
