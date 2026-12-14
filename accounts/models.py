"""
accounts/models.py

Соответствует классу «Пользователь» (abstract) и его наследникам
«Продавец», «Покупатель», «Администратор» из диаграммы классов ЛР16.

Реализация в Django: вместо многотабличного наследования используется
подход "один пользователь + профиль по роли" (стандартный для Django
паттерн, эквивалентный UML-наследованию):

    Пользователь (ЛР16)          -> accounts.User (расширяет AbstractUser)
        id                       -> id (PK, создаётся автоматически)
        логин                    -> username
        пароль                   -> password (хранится хешированным)
        email                    -> email (уникальный, обязателен)
        телефон                  -> phone
        датаРегистрации          -> date_joined (есть в AbstractUser)
        войти() / выйти()        -> реализуется стандартными
                                     django.contrib.auth views (Этап 2)
        редактироватьПрофиль()   -> реализуется view'ю профиля (Этап 2/3)

    Каждый обычный пользователь (role=USER) автоматически получает
    SellerProfile И BuyerProfile (создаётся сигналом post_save).
"""

from django.conf import settings
from django.contrib.auth.models import AbstractUser, UserManager as DjangoUserManager
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone

from core.normalize import normalize_email, normalize_phone

# Диапазон срока блокировки, общий для формы и проверки в представлении.
BAN_DAYS_MIN = 1
BAN_DAYS_MAX = 36500


class UserManager(DjangoUserManager):
    """Менеджер пользователей: суперпользователь сразу подтверждён.

    Записи, созданные через `createsuperuser` или Django-админку, раньше
    получали `email_confirmed=False` и не могли войти через форму. Для
    суперпользователя флаг подтверждения и роль администратора ставятся
    автоматически. `create_user` сохраняет прежнее поведение: регистрация
    по почте сама управляет подтверждением.
    """

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("email_confirmed", True)
        extra_fields.setdefault("is_active", True)
        extra_fields.setdefault("role", User.Role.ADMIN)
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    """
    Базовый пользователь системы «Купи-Продай».

    username выполняет роль «логина» из ТЗ, email обязателен и уникален
    (используется для уведомлений и восстановления пароля).
    """

    class Role(models.TextChoices):
        USER = "user", "Пользователь"
        ADMIN = "admin", "Администратор"

    objects = UserManager()

    email = models.EmailField("Email", unique=True)
    phone = models.CharField(
        "Контактный телефон",
        max_length=32,
        blank=True,
        null=True,  # пустой телефон хранится как NULL, чтобы действовал UNIQUE
        unique=True,
        validators=[
            RegexValidator(
                regex=r"^\+?[1-9]\d{7,14}$",
                message="Введите номер в международном формате, например +375291234567",
            )
        ],
    )
    role = models.CharField("Роль", max_length=16, choices=Role.choices, default=Role.USER)
    banned_until = models.DateTimeField("Заблокирован до", null=True, blank=True)
    email_confirmed = models.BooleanField("Email подтверждён", default=False)
    is_blocked = models.BooleanField("Заблокирован администрацией", default=False)
    pending_email = models.EmailField("Ожидающий email", null=True, blank=True)
    pending_phone = models.CharField("Ожидающий телефон", max_length=32, blank=True, null=True)
    pending_change_requested_at = models.DateTimeField(
        "Запрос на смену контактов", null=True, blank=True
    )

    REQUIRED_FIELDS = ["email"]  # username остаётся USERNAME_FIELD (логин)

    class Meta:
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"
        indexes = [
            # Список пользователей в админке: фильтр по роли + сортировка
            # по дате регистрации (новые сверху).
            models.Index(fields=["role", "-date_joined"], name="user_role_joined_idx"),
        ]

    def __str__(self):
        return f"{self.email} ({self.get_role_display()})"

    def save(self, *args, **kwargs):
        # Пустой телефон храним как NULL (иначе сломается UNIQUE-индекс).
        if not self.phone:
            self.phone = None
        else:
            try:
                self.phone = normalize_phone(self.phone)
            except ValueError:
                pass  # Некорректный ввод отвергнет форма, значение не меняем.
        if self.is_superuser and self.role != self.Role.ADMIN:
            self.role = self.Role.ADMIN
        super().save(*args, **kwargs)

    # --- Удобные свойства для шаблонов и представлений ----------------------
    @property
    def can_trade(self):
        """Участник торговли: может создавать объявления и запросы."""
        return self.role == self.Role.USER

    @property
    def can_create_listings(self):
        """Может создавать предложения и запросы: торговец или суперпользователь."""
        return self.is_superuser or self.can_trade

    @property
    def is_owner(self):
        """Владелец сервиса: суперпользователь с адресом из OWNER_EMAIL."""
        return (
            bool(settings.OWNER_EMAIL)
            and self.is_superuser
            and (self.email or "").lower() == settings.OWNER_EMAIL
        )

    @property
    def is_admin_role(self):
        return self.role == self.Role.ADMIN

    @property
    def is_currently_banned(self):
        return self.banned_until is not None and self.banned_until > timezone.now()

    def get_profiles(self):
        """Вернуть {'seller': SellerProfile|None, 'buyer': BuyerProfile|None}."""
        return {
            "seller": getattr(self, "seller_profile", None),
            "buyer": getattr(self, "buyer_profile", None),
        }


class SellerProfile(models.Model):
    """Продавец (наследник Пользователя, ЛР16)."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="seller_profile")
    rating = models.FloatField("Рейтинг", default=0.0)
    deals_count = models.PositiveIntegerField("Количество сделок", default=0)
    company = models.CharField("Компания", max_length=255, blank=True)

    class Meta:
        verbose_name = "Профиль продавца"
        verbose_name_plural = "Профили продавцов"

    def __str__(self):
        return f"Продавец: {self.user.email}"


class BuyerProfile(models.Model):
    """Покупатель (наследник Пользователя, ЛР16)."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="buyer_profile")
    rating = models.FloatField("Рейтинг", default=0.0)
    requests_count = models.PositiveIntegerField("Количество запросов", default=0)

    class Meta:
        verbose_name = "Профиль покупателя"
        verbose_name_plural = "Профили покупателей"

    def __str__(self):
        return f"Покупатель: {self.user.email}"


class BannedContact(models.Model):
    """
    Чёрный список email/телефонов, которым запрещена регистрация —
    заполняется при действии «Забанить и удалить», переживает
    удаление самого User (иначе освободившийся email/телефон снова
    можно было бы использовать для регистрации).
    """

    email = models.EmailField("Email", blank=True)
    phone = models.CharField("Телефон", max_length=32, blank=True)
    email_normalized = models.EmailField(
        "Нормализованный email", max_length=254, blank=True, db_index=True
    )
    phone_normalized = models.CharField(
        "Нормализованный телефон", max_length=32, blank=True, db_index=True
    )
    reason = models.CharField("Причина", max_length=255, blank=True)
    banned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Кем заблокирован",
    )
    created_at = models.DateTimeField("Дата", auto_now_add=True)

    class Meta:
        verbose_name = "Заблокированный контакт"
        verbose_name_plural = "Заблокированные контакты"

    def __str__(self):
        return self.email or self.phone or f"BannedContact#{self.pk}"

    def save(self, *args, **kwargs):
        """Хранить канонические значения для сравнения при регистрации."""
        self.email_normalized = normalize_email(self.email)
        try:
            self.phone_normalized = normalize_phone(self.phone)
        except ValueError:
            self.phone_normalized = ""
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = set(update_fields) | {
                "email_normalized",
                "phone_normalized",
            }
        super().save(*args, **kwargs)


class UserSession(models.Model):
    """Активная сессия пользователя: ключ сессии Django, IP и User-Agent.

    Заполняется сигналом user_logged_in, поэтому список виден на странице
    «Активные сессии» без изменений в коде входа. Ключ хранится так же, как
    в самой django.contrib.sessions: без него нельзя завершить сессию
    другого устройства (по отпечатку ключ обратно не восстановить).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sessions_log",
        verbose_name="Пользователь",
    )
    session_key = models.CharField("Ключ сессии", max_length=40, unique=True, db_index=True)
    ip_address = models.GenericIPAddressField("IP-адрес", null=True, blank=True)
    user_agent = models.TextField("User-Agent", blank=True)
    created_at = models.DateTimeField("Вход", auto_now_add=True)

    class Meta:
        verbose_name = "Сессия"
        verbose_name_plural = "Сессии"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "-created_at"], name="user_session_created_idx")]

    def __str__(self):
        return f"{self.user} @ {self.ip_address or 'unknown IP'}"
