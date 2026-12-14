"""Диагностика входа: почему учётная запись не может войти.

Команда ничего не меняет и не печатает пароли или хэши. Аргумент — e-mail
(или логин). С `--check-password` пароль запрашивается через getpass.
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from accounts.models import BannedContact, User
from core.normalize import normalize_email, normalize_phone

LOGIN_OK = "вход возможен"
NOT_FOUND = (
    "пользователь не найден: проверьте e-mail или создайте запись "
    "командой create_test_user"
)
EMAIL_NOT_CONFIRMED = (
    "e-mail не подтверждён: выполните create_test_user или подтвердите "
    "e-mail в админке"
)
ACCOUNT_BLOCKED = "аккаунт заблокирован администрацией: снимите блокировку в админке"
WRONG_PASSWORD = "неверный пароль: задайте новый через create_test_user"
AXES_LOCKED = "слишком много неудачных попыток входа: выполните python manage.py axes_reset"


class Command(BaseCommand):
    help = "Показать причину, по которой пользователь не может войти."

    def add_arguments(self, parser):
        parser.add_argument("identifier", help="E-mail или логин пользователя")
        parser.add_argument(
            "--check-password",
            action="store_true",
            help="Запросить пароль и проверить его (пароль не печатается)",
        )

    def handle(self, *args, **options):
        identifier = str(options["identifier"] or "").strip()
        if not identifier:
            self.stderr.write("Укажите e-mail или логин.")
            return

        by_email = User.objects.filter(email__iexact=identifier).first()
        by_username = User.objects.filter(username__iexact=identifier).first()
        user = by_email or by_username

        if user is None:
            self.stdout.write("Пользователь: не найден")
        else:
            found_by = "e-mail" if by_email is not None else "логину"
            self.stdout.write(f"Пользователь: найден по {found_by}")
            self.stdout.write(f"  username: {user.username}")
            self.stdout.write(f"  email: {user.email}")
            self.stdout.write(f"  role: {user.role}")
            self.stdout.write(f"  is_active: {user.is_active}")
            self.stdout.write(f"  email_confirmed: {user.email_confirmed}")
            self.stdout.write(f"  is_blocked: {user.is_blocked}")
            self.stdout.write(f"  banned_until: {user.banned_until or 'нет'}")
            self.stdout.write(f"  is_superuser: {user.is_superuser}")

        attempts = self._access_attempts(identifier, user)
        self._print_axes(attempts)
        self._print_banned(identifier, user)

        password_ok = None
        if options["check_password"]:
            if user is None:
                self.stdout.write("Пароль: проверить нельзя — пользователь не найден")
            else:
                import getpass

                password = getpass.getpass("Пароль: ")
                password_ok = user.check_password(password)
                self.stdout.write(f"Пароль: {'верен' if password_ok else 'неверен'}")

        self.stdout.write(f"ИТОГ: {self._verdict(user, password_ok, attempts)}")

    def _access_attempts(self, identifier, user):
        from axes.models import AccessAttempt

        names = {identifier}
        if user is not None:
            names.update({user.username, user.email})
        query = Q()
        for name in names:
            if name:
                query |= Q(username__iexact=name)
        if not query:
            return AccessAttempt.objects.none()
        return AccessAttempt.objects.filter(query).order_by("-attempt_time")

    def _print_axes(self, attempts):
        if not attempts:
            self.stdout.write("django-axes: записей о неудачных попытках нет")
            return
        latest = attempts[0]
        self.stdout.write(
            "django-axes: "
            f"записей {len(attempts)}, "
            f"последняя {latest.attempt_time:%d.%m.%Y %H:%M}, "
            f"неудач подряд {latest.failures_since_start}, "
            f"IP {latest.ip_address or 'неизвестен'}"
        )

    def _print_banned(self, identifier, user):
        email = normalize_email(identifier)
        banned_email = bool(email) and BannedContact.objects.filter(
            email_normalized__iexact=email
        ).exists()
        banned_phone = False
        if user is not None and user.phone:
            try:
                phone = normalize_phone(user.phone)
            except ValueError:
                phone = ""
            if phone:
                banned_phone = BannedContact.objects.filter(phone_normalized=phone).exists()
        self.stdout.write(
            f"Чёрный список: e-mail {'заблокирован' if banned_email else 'не найден'}, "
            f"телефон {'заблокирован' if banned_phone else 'не найден'}"
        )

    def _verdict(self, user, password_ok, attempts):
        if user is None:
            return NOT_FOUND
        if not user.is_active or not user.email_confirmed:
            return EMAIL_NOT_CONFIRMED
        if user.is_blocked:
            return ACCOUNT_BLOCKED
        if self._axes_locked(attempts):
            return AXES_LOCKED
        if password_ok is False:
            return WRONG_PASSWORD
        return LOGIN_OK

    @staticmethod
    def _axes_locked(attempts):
        if not attempts:
            return False
        cooloff = settings.AXES_COOLOFF_TIME
        if isinstance(cooloff, timedelta):
            delta = cooloff
        elif isinstance(cooloff, (int, float)):
            delta = timedelta(hours=cooloff)
        else:
            delta = timedelta(hours=1)
        latest = attempts[0]
        failures = max(attempt.failures_since_start for attempt in attempts)
        return (
            failures >= settings.AXES_FAILURE_LIMIT
            and latest.attempt_time >= timezone.now() - delta
        )
