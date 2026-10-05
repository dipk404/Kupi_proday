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

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import EmailMultiAlternatives, send_mail
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.http import require_POST
from django.views.generic import ListView
from django_otp import login as otp_login
from django_otp import match_token
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice
from django_ratelimit.decorators import ratelimit

from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.audit import log_action
from core.views import PageSizeMixin
from deals.models import Review
from notifications.models import Notification, NotificationType

from .forms import (
    RegistrationForm,
    SellerProfileForm,
    TOTPDisableForm,
    TOTPSetupForm,
    TOTPVerifyForm,
    UserProfileForm,
)
from .models import BannedContact, User, UserSession
from .permissions import AdminRequiredMixin, admin_required
from .sessions import current_session_key, drop_sessions, prune_dead_sessions

logger = logging.getLogger("accounts")


@ratelimit(key="ip", rate="5/h", method="POST", block=True)
def register_view(request):
    if request.user.is_authenticated:
        return redirect("core:home")

    if request.method == "POST":
        form = RegistrationForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data["email"]
            phone = form.cleaned_data["phone"]
            existing = User.objects.filter(email__iexact=email).first()

            if existing is not None:
                # Не подтверждаем и не опровергаем существование аккаунта:
                # шлём письмо владельцу и показываем тот же «пустой» экран,
                # что и при успешной регистрации.
                login_url = request.build_absolute_uri(reverse("accounts:login"))
                context = {
                    "username": existing.username,
                    "email": existing.email,
                    "login_url": login_url,
                }
                text_body = render_to_string("accounts/email/already_registered.txt", context)
                html_body = render_to_string("accounts/email/already_registered.html", context)
                email_msg = EmailMultiAlternatives(
                    subject="Попытка регистрации — Купи-Продай",
                    body=text_body,
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    to=[email],
                )
                email_msg.attach_alternative(html_body, "text/html")
                try:
                    email_msg.send(fail_silently=False)
                except Exception:
                    logger.exception("Не удалось отправить письмо о повторной регистрации")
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
                    send_mail(
                        subject="Подтверждение регистрации на Купи-Продай",
                        message=(
                            f"Здравствуйте, {user.username}!\n\n"
                            f"Для завершения регистрации перейдите по ссылке:\n"
                            f"{confirm_url}\n\n"
                            f"Ссылка действительна 1 сутки (24 часа).\n\n"
                            f"Если вы не регистрировались на нашем сайте, просто "
                            f"игнорируйте это письмо."
                        ),
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        recipient_list=[user.email],
                        fail_silently=False,
                    )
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
        form = RegistrationForm()

    return render(request, "accounts/register.html", {"form": form})


@ratelimit(key="ip", rate="20/h", method="GET", block=True)
def confirm_email_view(request, uidb64, token):
    try:
        uid = urlsafe_base64_decode(uidb64).decode()
    except TypeError, ValueError, OverflowError:
        uid = None

    user = User.objects.filter(pk=uid).first() if uid else None

    if user is not None and default_token_generator.check_token(user, token):
        if user.is_active:
            messages.info(request, "Аккаунт уже активирован. Войдите в систему.")
            return redirect("accounts:login")
        user.is_active = True
        user.email_confirmed = True
        user.save(update_fields=["is_active", "email_confirmed"])
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        messages.success(request, "Email успешно подтверждён. Добро пожаловать!")
        return redirect("core:home")

    return render(request, "accounts/confirm_invalid.html")


def public_profile_view(request, pk):
    """Публичная страница профиля пользователя (доступна без входа)."""

    user = get_object_or_404(User, pk=pk)
    viewer_is_admin = request.user.is_authenticated and (
        request.user.is_superuser or request.user.is_admin_role
    )
    if not viewer_is_admin and not user.is_active:
        raise Http404("Профиль недоступен.")
    ads_count = Ad.objects.filter(
        seller=user, status__in=[AdStatus.PUBLISHED, AdStatus.ARCHIVED]
    ).count()
    requests_count = BuyRequest.objects.filter(
        buyer=user, status__in=[RequestStatus.ACTIVE, RequestStatus.ARCHIVED]
    ).count()
    reviews_count = Review.objects.filter(target=user).count()
    return render(
        request,
        "accounts/public_profile.html",
        {
            "profile_user": user,
            "profiles": user.get_profiles(),
            "ads_count": ads_count,
            "requests_count": requests_count,
            "reviews_count": reviews_count,
            "viewer_is_admin": viewer_is_admin,
            "reviews": Review.objects.filter(target=user)
            .select_related("author")
            .order_by("-created_at"),
        },
    )


# --- Управление учётными записями (Администратор) -------------------------------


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

        self.query = self.request.GET.get("q", "").strip()
        if self.query:
            qs = qs.filter(
                Q(email__icontains=self.query)
                | Q(username__icontains=self.query)
                | Q(phone__icontains=self.query)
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
        ctx["page_size"] = self.get_page_size()
        ctx["query"] = getattr(self, "query", "")
        ctx["status_filter"] = getattr(self, "status", "")
        ctx["role_filter"] = getattr(self, "role", "")
        ctx["status_choices"] = (
            ("active", "Активен"),
            ("blocked", "Заблокирован"),
            ("banned", "В бане"),
        )
        ctx["role_choices"] = User.Role.choices
        return ctx


@admin_required
def user_block_view(request, pk):
    if request.method != "POST":
        return redirect("accounts:user_list")
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "Нельзя заблокировать самого себя.")
        return redirect("accounts:user_list")
    if target.is_superuser:
        messages.error(request, "Нельзя заблокировать суперпользователя.")
        return redirect("accounts:user_list")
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
    if target.is_superuser:
        messages.error(request, "Нельзя удалить суперпользователя.")
        return redirect("accounts:user_list")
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
    if target.is_superuser:
        messages.error(request, "Нельзя заблокировать суперпользователя.")
        return redirect("accounts:user_list")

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
            try:
                days = int(request.POST.get("days", 0))
            except TypeError, ValueError:
                days = 0
            if days <= 0:
                messages.error(request, "Укажите положительное число дней.")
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
        if not request.user.check_password(password):
            return render(
                request,
                "accounts/profile_confirm_delete.html",
                {"error": "Неверный пароль"},
            )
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
    if target.is_superuser:
        messages.error(request, "Нельзя удалить суперпользователя.")
        return redirect("accounts:user_list")

    if request.method == "POST":
        reason = request.POST.get("reason", "")
        BannedContact.objects.create(
            email=target.email,
            phone=target.phone,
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


@admin_required
def banned_contacts_list_view(request):
    contacts = BannedContact.objects.all().order_by("-created_at")
    return render(request, "accounts/banned_contacts_list.html", {"contacts": contacts})


@admin_required
def banned_contact_unban_view(request, pk):
    contact = get_object_or_404(BannedContact, pk=pk)
    if request.method == "POST":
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

        if (email_changed or phone_changed) and not user.check_password(
            request.POST.get("password", "")
        ):
            # Откатываем мутацию, произведённую формой, и рендерим ошибку.
            user.email = old_email
            user.phone = old_phone
            messages.error(request, "Для смены email или телефона введите текущий пароль.")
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
            "ads_count": Ad.objects.filter(
                seller=user, status__in=[AdStatus.PUBLISHED, AdStatus.ARCHIVED]
            ).count(),
            "requests_count": BuyRequest.objects.filter(
                buyer=user, status__in=[RequestStatus.ACTIVE, RequestStatus.ARCHIVED]
            ).count(),
            "reviews_count": Review.objects.filter(target=user).count(),
            "reviews": (
                Review.objects.filter(target=user).select_related("author").order_by("-created_at")
            ),
        },
    )


CONTACT_CHANGE_MAX_AGE = timedelta(days=1)
_contact_change_signer = TimestampSigner()


def _send_email_change_confirmation(request, user, new_email):
    """Отправить письмо с ссылкой подтверждения на новый email."""
    signed = _contact_change_signer.sign(f"{user.pk}|{new_email}")
    payload = urlsafe_base64_encode(force_bytes(signed))
    confirm_url = request.build_absolute_uri(
        reverse("accounts:confirm_contact_change", kwargs={"payload": payload})
    )
    send_mail(
        subject="Подтвердите новый email — Купи-Продай",
        message=(
            f"Здравствуйте, {user.username}!\n\n"
            f"Вы запросили смену email аккаунта на «Купи-Продай».\n\n"
            f"Текущий email: {user.email}\n"
            f"Новый email: {new_email}\n\n"
            f"Чтобы подтвердить новый адрес, перейдите по ссылке:\n"
            f"{confirm_url}\n\n"
            f"Ссылка действительна на протяжении суток. "
            f"Если это были не вы — просто игнорируйте письмо, "
            f"email останется прежним."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[new_email],
        fail_silently=False,
    )


def _notify_old_email_changed(request, user, old_email):
    """Уведомить старый адрес после успешной смены email."""
    try:
        send_mail(
            subject="Email изменён — Купи-Продай",
            message=(
                f"Здравствуйте!\n\n"
                f"Email для вашего аккаунта на «Купи-Продай» изменён:\n"
                f"{old_email} -> {user.email}\n\n"
                f"Если это сделали не вы — как можно скорее свяжитесь "
                f"с поддержкой и восстановите доступ.\n"
                f"Если это были вы — ничего делать не нужно."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[old_email],
            fail_silently=False,
        )
    except Exception:
        logger.exception("Не удалось отправить уведомление о смене email")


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
    except BadSignature, SignatureExpired, ValueError, TypeError, UnicodeDecodeError:
        user = None

    if user is None or not user.pending_email or user.pending_email.lower() != new_email.lower():
        return render(request, "accounts/confirm_contact_invalid.html")

    old_email = user.email
    user.email = user.pending_email
    user.pending_email = ""
    if not user.pending_phone:
        user.pending_change_requested_at = None
    user.save(update_fields=["email", "pending_email", "pending_change_requested_at"])
    _notify_old_email_changed(request, user, old_email)
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    messages.success(request, "Новый email подтверждён и применён.")
    return redirect("accounts:settings")


@login_required
def settings_password_view(request):
    from django.contrib.auth.forms import PasswordChangeForm

    if request.method == "POST":
        form = PasswordChangeForm(user=request.user, data=request.POST)
        if form.is_valid():
            form.save()
            from django.contrib.auth import update_session_auth_hash

            update_session_auth_hash(request, request.user)
            messages.success(request, "Пароль успешно изменён.")
            return redirect("accounts:settings_password")
    else:
        form = PasswordChangeForm(user=request.user)

    return render(
        request,
        "accounts/settings_password.html",
        {"form": form, "active_section": "password"},
    )


# ---------------------------------------------------------------------------
# Двухфакторная аутентификация (TOTP) для администраторов
# ---------------------------------------------------------------------------
BACKUP_CODES_COUNT = 10


def _qr_svg(config_url):
    """QR-код в виде инлайнового SVG: не требует Pillow и не подключается
    к внешним сервисам, поэтому CSP остаётся строгим (img-src 'self' data:)."""
    import qrcode
    import qrcode.image.svg

    image = qrcode.make(config_url, image_factory=qrcode.image.svg.SvgImage, box_size=10, border=2)
    return image.to_string().decode("utf-8")


def _get_or_create_totp_device(user):
    """Незавершённое устройство (confirmed=False) переиспользуется, чтобы
    при перезаходе на страницу настройки QR-код оставался прежним."""
    device = TOTPDevice.objects.filter(user=user, confirmed=False).first()
    if device is None:
        device = TOTPDevice.objects.create(user=user, name="Аутентификатор", confirmed=False)
    return device


def _generate_backup_codes(user):
    """Резервные коды: 10 одноразовых строк, показываются пользователю
    ровно один раз."""
    device, _ = StaticDevice.objects.get_or_create(user=user, name="Резервные коды")
    device.token_set.all().delete()
    tokens = [
        StaticToken(token=StaticToken.random_token(), device=device)
        for _ in range(BACKUP_CODES_COUNT)
    ]
    StaticToken.objects.bulk_create(tokens)
    return tokens


@login_required
@admin_required
def otp_setup_view(request):
    """Настройка 2FA: QR-код, секретный ключ и подтверждение кодом."""
    device = _get_or_create_totp_device(request.user)
    config_url = device.config_url

    if request.method == "POST":
        form = TOTPSetupForm(request.POST)
        if form.is_valid():
            if device.verify_token(form.cleaned_data["token"]):
                device.confirmed = True
                device.save(update_fields=["confirmed"])
                _generate_backup_codes(request.user)
                log_action(
                    request,
                    "otp.setup",
                    request.user,
                    method="totp",
                )
                messages.success(request, "Двухфакторная аутентификация включена.")
                return redirect("accounts:otp_codes")
            form.add_error(
                "token", "Неверный код. Проверьте время на устройстве и попробуйте снова."
            )
    else:
        form = TOTPSetupForm()

    return render(
        request,
        "accounts/otp_setup.html",
        {
            "form": form,
            "device": device,
            "config_url": config_url,
            "qr_svg": _qr_svg(config_url),
        },
    )


@login_required
@admin_required
def otp_codes_view(request):
    """Резервные коды доступны для повторного просмотра: они хранятся в БД
    и остаются активными до использования."""
    device = StaticDevice.objects.filter(user=request.user).first()
    tokens = list(device.token_set.order_by("id")) if device else []
    return render(request, "accounts/otp_codes.html", {"backup_codes": tokens})


@login_required
@admin_required
def otp_verify_view(request):
    """Второй фактор при доступе к админке: код TOTP или резервный код."""
    if request.user.otp_device is not None:
        return redirect("core:admin_dashboard")

    if request.method == "POST":
        form = TOTPVerifyForm(request.POST)
        if form.is_valid():
            device = match_token(request.user, form.cleaned_data["token"])
            if device is not None:
                otp_login(request, device)
                log_action(
                    request,
                    "otp.verify",
                    request.user,
                    device=device.model_label(),
                )
                messages.success(request, "Второй фактор подтверждён.")
                nxt = request.GET.get("next") or request.POST.get("next") or ""
                return redirect(nxt if nxt.startswith("/") else reverse("core:admin_dashboard"))
            form.add_error("token", "Неверный код. Проверьте его или используйте резервный код.")
    else:
        form = TOTPVerifyForm()

    return render(
        request,
        "accounts/otp_verify.html",
        {"form": form, "next": request.GET.get("next", "")},
    )


@login_required
@admin_required
def otp_disable_view(request):
    """Отключение 2FA: нужен пароль и действующий код."""
    device_count = TOTPDevice.objects.filter(user=request.user).count()

    if request.method == "POST":
        form = TOTPDisableForm(request.POST, user=request.user)
        if form.is_valid():
            match = match_token(request.user, form.cleaned_data["token"])
            if match is None:
                form.add_error("token", "Неверный код подтверждения.")
            else:
                TOTPDevice.objects.filter(user=request.user).delete()
                StaticDevice.objects.filter(user=request.user).delete()
                log_action(
                    request,
                    "otp.disable",
                    request.user,
                )
                messages.success(request, "Двухфакторная аутентификация отключена.")
                return redirect("core:admin_dashboard")
    else:
        form = TOTPDisableForm(user=request.user)

    return render(
        request,
        "accounts/otp_disable.html",
        {"form": form, "device_count": device_count},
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
