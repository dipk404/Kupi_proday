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

    Администратор -> AdminProfile (OneToOne к User, role=ADMIN)
        уровеньДоступа  -> access_level
        подразделение   -> department
"""

from django.contrib.auth.models import AbstractUser
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone


class User(AbstractUser):
    """
    Базовый пользователь системы «Купи-Продай».

    username выполняет роль «логина» из ТЗ, email обязателен и уникален
    (используется для уведомлений и восстановления пароля).
    """

    class Role(models.TextChoices):
        USER = "user", "Пользователь"
        ADMIN = "admin", "Администратор"

    email = models.EmailField("Email", unique=True)
    phone = models.CharField(
        "Контактный телефон",
        max_length=32,
        blank=True,
        validators=[
            RegexValidator(
                regex=r"^\+?[1-9]\d{7,14}$",
                message="Введите номер в международном формате, например +375291234567",
            )
        ],
    )
    role = models.CharField(
        "Роль", max_length=16, choices=Role.choices, default=Role.USER
    )
    banned_until = models.DateTimeField("Заблокирован до", null=True, blank=True)

    REQUIRED_FIELDS = ["email"]  # username остаётся USERNAME_FIELD (логин)

    class Meta:
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"

    def __str__(self):
        return f"{self.email} ({self.get_role_display()})"

    # --- Удобные свойства для шаблонов и представлений ----------------------
    @property
    def is_seller(self):
        return self.role == self.Role.USER

    @property
    def is_buyer(self):
        return self.role == self.Role.USER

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

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="seller_profile"
    )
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

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="buyer_profile"
    )
    rating = models.FloatField("Рейтинг", default=0.0)
    requests_count = models.PositiveIntegerField("Количество запросов", default=0)

    class Meta:
        verbose_name = "Профиль покупателя"
        verbose_name_plural = "Профили покупателей"

    def __str__(self):
        return f"Покупатель: {self.user.email}"


class AdminProfile(models.Model):
    """Администратор (наследник Пользователя, ЛР16)."""

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="admin_profile"
    )
    access_level = models.PositiveSmallIntegerField("Уровень доступа", default=1)
    department = models.CharField("Подразделение", max_length=255, blank=True)

    class Meta:
        verbose_name = "Профиль администратора"
        verbose_name_plural = "Профили администраторов"

    def __str__(self):
        return f"Администратор: {self.user.email}"
