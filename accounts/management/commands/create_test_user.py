"""Создать подтверждённую тестовую учётную запись (только при DEBUG=True)."""

import re
import secrets
import string

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from core.normalize import normalize_email

USERNAME_SYMBOLS = re.compile(r"[^A-Za-z0-9.@+\-_]+")
PASSWORD_ALPHABET = string.ascii_letters + string.digits


class Command(BaseCommand):
    help = "Создать (или обновить) пользователя с подтверждённым e-mail."

    def add_arguments(self, parser):
        parser.add_argument("email", help="E-mail новой учётной записи")
        parser.add_argument("--password", help="Пароль; иначе будет сгенерирован")
        parser.add_argument("--username", help="Логин; по умолчанию — из e-mail")
        parser.add_argument("--first-name", default="", help="Имя пользователя")
        parser.add_argument(
            "--admin",
            action="store_true",
            help="Сделать пользователя администратором (role=admin, is_staff=True)",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "Команда работает только при DEBUG=True: она предназначена "
                "для локального тестирования."
            )

        email = normalize_email(options["email"]).strip()
        if not email or "@" not in email:
            raise CommandError("Укажите корректный e-mail, например friend@example.com")

        user = User.objects.filter(email__iexact=email).first()
        created = user is None
        username = self._username(options.get("username"), email, user)
        password = options.get("password") or self._generate_password()
        if options.get("password") and len(password) < 8:
            raise CommandError("Пароль слишком короткий: минимум 8 символов")

        if created:
            user = User(username=username, email=email)
        else:
            user.username = username

        user.email = email
        user.email_confirmed = True
        user.is_active = True
        user.is_blocked = False
        user.banned_until = None
        if options.get("first_name"):
            user.first_name = options["first_name"]
        if options.get("admin"):
            user.role = User.Role.ADMIN
            user.is_staff = True
        elif created:
            user.role = User.Role.USER
        user.set_password(password)
        user.save()

        action = "создана" if created else "обновлена"
        self.stdout.write(self.style.SUCCESS(f"Учётная запись {action}."))
        self.stdout.write(f"  e-mail: {user.email}")
        self.stdout.write(f"  логин: {user.username}")
        self.stdout.write(f"  пароль: {password}")
        self.stdout.write("Вход выполняется по e-mail, а не по логину.")

    def _username(self, requested, email, user):
        if requested:
            candidate = requested.strip()
            if not candidate:
                raise CommandError("Логин не может быть пустым.")
        else:
            candidate = USERNAME_SYMBOLS.sub("", email.split("@", 1)[0]) or "user"
        candidate = candidate[:150]
        queryset = User.objects.filter(username__iexact=candidate)
        if user is not None:
            queryset = queryset.exclude(pk=user.pk)
        if queryset.exists():
            if requested:
                raise CommandError(f"Логин «{candidate}» уже занят.")
            base = candidate
            number = 1
            while queryset.filter(username__iexact=f"{base}{number}").exists():
                number += 1
            candidate = f"{base}{number}"[:150]
        return candidate

    @staticmethod
    def _generate_password(length=16):
        return "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(length))
