"""
accounts/views.py

register_view — сценарий «регистрация» (ТЗ ЛР2-3).
profile_view  — сценарий «редактироватьПрофиль()» (диаграмма классов ЛР16).
confirm_email_view — подтверждение email по ссылке.

Вход/выход (войти()/выйти() из ЛР16) реализованы стандартными
django.contrib.auth.views.LoginView / LogoutView — см. accounts/urls.py.
Переопределять их вручную нет смысла: они уже полностью соответствуют
требованиям ТЗ (сессии, защита от подбора, CSRF).

user_list_view / user_block_view / user_delete_view — «для администратора:
просмотр, блокировка и удаление учётных записей пользователей» (ТЗ ЛР2-3,
п.1.1.1).
"""

from datetime import timedelta
import logging

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import EmailMultiAlternatives, send_mail
from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django_ratelimit.decorators import ratelimit

logger = logging.getLogger("accounts")

from .forms import RegistrationForm, SellerProfileForm, UserProfileForm
from .models import AdminProfile, BannedContact, User
from .permissions import admin_required
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from deals.models import Review
from notifications.models import Notification, NotificationType


@ratelimit(key="ip", rate="5/h", method="POST", block=True)
def register_view(request):
    if request.user.is_authenticated:
        return redirect("core:home")

    if request.method == "POST":
        form = RegistrationForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data["email"]
            existing = User.objects.filter(email__iexact=email).first()

            if existing is not None:
                # Не подтверждаем и не опровергаем существование аккаунта
                text_body = render_to_string(
                    "accounts/email/already_registered.txt",
                    {"username": existing.username},
                )
                html_body = render_to_string(
                    "accounts/email/already_registered.html",
                    {"username": existing.username},
                )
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
                    logger.exception(
                        "Не удалось отправить письмо о повторной регистрации на %s", email
                    )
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
                            f"Здравствуйте, {user.email}!\n\n"
                            f"Для завершения регистрации перейдите по ссылке:\n"
                            f"{confirm_url}\n\n"
                            f"Ссылка действительна 1 день.\n\n"
                            f"Если вы не регистрировались на нашем сайте, просто "
                            f"проигнорируйте это письмо."
                        ),
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        recipient_list=[user.email],
                        fail_silently=False,
                    )
                return render(request, "accounts/check_email.html", {"email": user.email})
            except Exception:
                logger.exception("Ошибка при регистрации пользователя %s", email)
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
    except (TypeError, ValueError, OverflowError):
        uid = None

    user = User.objects.filter(pk=uid).first() if uid else None

    if user is not None and default_token_generator.check_token(user, token):
        if user.is_active:
            messages.info(request, "Аккаунт уже активирован. Войдите в систему.")
            return redirect("accounts:login")
        user.is_active = True
        user.save(update_fields=["is_active"])
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        messages.success(request, "Email успешно подтверждён. Добро пожаловать!")
        return redirect("core:home")

    return render(request, "accounts/confirm_invalid.html")


@login_required
def profile_view(request):
    user = request.user
    seller_form = None

    # Снимок старых значений ДО создания формы — ModelForm с
    # instance=user мутирует user.email/user.phone уже во время
    # is_valid(), поэтому сравнивать нужно именно с этим снимком,
    # а не с user.email после валидации.
    old_email = user.email
    old_phone = user.phone

    if request.method == "POST":
        user_form = UserProfileForm(request.POST, instance=user)
        forms_valid = user_form.is_valid()
        if user.is_seller:
            seller_form = SellerProfileForm(request.POST, instance=user.seller_profile)
            forms_valid = forms_valid and seller_form.is_valid()

        if forms_valid:
            new_email = user_form.cleaned_data.get("email")
            new_phone = user_form.cleaned_data.get("phone")
            contact_changed = False

            # На этом этапе user.email/user.phone УЖЕ изменены
            # Django-формой — откатываем на старые значения и
            # переносим новые в pending-поля.
            if new_email and new_email != old_email:
                user.email = old_email
                user.pending_email = new_email
                user.pending_change_requested_at = timezone.now()
                contact_changed = True
            else:
                user.pending_email = ""

            if new_phone and new_phone != old_phone:
                user.phone = old_phone
                user.pending_phone = new_phone
                user.pending_change_requested_at = timezone.now()
                contact_changed = True
            else:
                user.pending_phone = ""

            user.save()
            if seller_form is not None:
                seller_form.save()

            if contact_changed:
                messages.info(
                    request,
                    "Изменения email/телефона вступят в силу через 3 дня. "
                    "До этого момента действуют текущие данные.",
                )
            else:
                messages.success(request, "Профиль успешно обновлён.")
            return redirect("accounts:profile")
    else:
        user_form = UserProfileForm(instance=user)
        if user.is_seller:
            seller_form = SellerProfileForm(instance=user.seller_profile)

    return render(
        request,
        "accounts/profile.html",
        {
            "user_form": user_form,
            "seller_form": seller_form,
            "profiles": user.get_profiles(),
            "pending_applies_at": (
                user.pending_change_requested_at + timedelta(days=3)
                if user.pending_change_requested_at else None
            ),
            "ads_count": Ad.objects.filter(
                seller=user, status__in=[AdStatus.PUBLISHED, AdStatus.ARCHIVED]
            ).count(),
            "requests_count": BuyRequest.objects.filter(
                buyer=user, status__in=[RequestStatus.ACTIVE, RequestStatus.ARCHIVED]
            ).count(),
            "reviews_count": Review.objects.filter(target=user).count(),
            "reviews": (
                Review.objects.filter(target=user)
                .select_related("author")
                .order_by("-created_at")
            ),
        },
    )


def public_profile_view(request, pk):
    """Публичная страница профиля пользователя (доступна без входа)."""

    user = get_object_or_404(User, pk=pk)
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
            "viewer_is_admin": request.user.is_authenticated and (request.user.is_superuser or request.user.is_admin_role),
            "reviews": Review.objects.filter(target=user).select_related("author").order_by("-created_at"),
        },
    )


# --- Управление учётными записями (Администратор) -------------------------------

@admin_required
def user_list_view(request):
    users = User.objects.exclude(pk=request.user.pk).order_by("-date_joined")
    return render(request, "accounts/user_list.html", {"users": users})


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
    target.is_active = not target.is_active
    target.save(update_fields=["is_active"])
    Notification.objects.create(
        user=target,
        notif_type=(
            NotificationType.ACCOUNT_BLOCKED
            if not target.is_active else NotificationType.ACCOUNT_UNBLOCKED
        ),
        text=(
            "Ваш аккаунт деактивирован администратором."
            if not target.is_active
            else "Ваш аккаунт снова активирован."
        ),
    )
    action = "разблокирован" if target.is_active else "заблокирован"
    logger.info("Админ %s %s вход для %s", request.user.username, action, target.username)
    messages.success(
        request,
        f"Пользователь «{target.email}» "
        f"{'разблокирован' if target.is_active else 'заблокирован'}.",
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
        target.delete()
        logger.info("Админ %s удалил аккаунт %s", request.user.username, username)
        messages.success(request, f"Учётная запись «{user_email}» полностью удалена.")
        return redirect("accounts:user_list")
    return render(request, "accounts/user_confirm_delete.html", {"target": target})


@login_required
def user_promote_admin_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет доступа к этому разделу.")
        return redirect("core:home")
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "Нельзя изменить статус администратора у самого себя.")
        return redirect("accounts:user_list")

    if target.role == User.Role.ADMIN:
        target.role = User.Role.USER
        target.save(update_fields=["role"])
        messages.success(request, f"«{target.username}» больше не администратор.")
    else:
        target.role = User.Role.ADMIN
        target.save(update_fields=["role"])
        AdminProfile.objects.get_or_create(user=target)
        messages.success(request, f"«{target.username}» назначен администратором.")
    return redirect("accounts:user_list")


@login_required
def user_ban_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет доступа к этому разделу.")
        return redirect("core:home")
        messages.error(request, "У вас нет доступа к этому разделу.")
        return redirect("core:home")
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "Нельзя заблокировать самого себя.")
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
            messages.success(request, f"Блокировка «{target.username}» снята.")
        else:
            try:
                days = int(request.POST.get("days", 0))
            except (TypeError, ValueError):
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
                request.user.username, target.username, days,
            )
            messages.success(
                request,
                f"«{target.username}» заблокирован до "
                f"{target.banned_until:%d.%m.%Y %H:%M}.",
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


@login_required
def user_quick_unban_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет доступа к этому разделу.")
        return redirect("core:home")
    target = get_object_or_404(User, pk=pk)
    if not target.is_currently_banned:
        messages.info(request, f"«{target.username}» не заблокирован.")
        return redirect("accounts:user_list")
    target.banned_until = None
    target.save(update_fields=["banned_until"])
    messages.success(request, f"Блокировка «{target.username}» снята.")
    return redirect("accounts:user_list")


@login_required
def user_ban_delete_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет доступа к этому разделу.")
        return redirect("core:home")
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "Нельзя удалить самого себя.")
        return redirect("accounts:user_list")

    if request.method == "POST":
        reason = request.POST.get("reason", "")
        BannedContact.objects.create(
            email=target.email, phone=target.phone,
            reason=reason, banned_by=request.user,
        )
        username = target.username
        target.delete()
        logger.info(
            "Админ %s забанил и удалил %s (причина: %s)",
            request.user.username, username, reason,
        )
        messages.success(
            request,
            f"Учётная запись «{username}» удалена, email и телефон "
            f"занесены в чёрный список — повторная регистрация с ними "
            f"невозможна.",
        )
        return redirect("accounts:user_list")

    return render(request, "accounts/user_ban_delete_confirm.html", {"target": target})


@login_required
def banned_contacts_list_view(request):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет доступа к этому разделу.")
        return redirect("core:home")
    contacts = BannedContact.objects.all().order_by("-created_at")
    return render(request, "accounts/banned_contacts_list.html", {"contacts": contacts})


@login_required
def banned_contact_unban_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет доступа к этому разделу.")
        return redirect("core:home")
    contact = get_object_or_404(BannedContact, pk=pk)
    if request.method == "POST":
        identifier = contact.email or contact.phone
        contact.delete()
        messages.success(request, f"«{identifier}» удалён из чёрного списка.")
    return redirect("accounts:banned_contacts")


@login_required
def settings_view(request):
    user = request.user
    seller_profile = getattr(user, "seller_profile", None)

    if request.method == "POST":
        user_form = UserProfileForm(request.POST, instance=user)
        seller_form = (
            SellerProfileForm(request.POST, instance=seller_profile)
            if seller_profile is not None else None
        )
        forms_valid = user_form.is_valid()
        if seller_form is not None:
            forms_valid = forms_valid and seller_form.is_valid()

        if forms_valid:
            user_form.save()
            if seller_form is not None:
                seller_form.save()
            messages.success(request, "Профиль успешно обновлён.")
            return redirect("accounts:settings")
    else:
        user_form = UserProfileForm(instance=user)
        seller_form = (
            SellerProfileForm(instance=seller_profile)
            if seller_profile is not None else None
        )

    return render(
        request,
        "accounts/settings.html",
        {
            "user_form": user_form,
            "seller_form": seller_form,
            "active_section": "profile",
        },
    )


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
