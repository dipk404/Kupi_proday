"""
deals/models.py

Соответствует классу «Сделка» из диаграммы классов (ЛР16).
Создаётся при завершении сделки (кнопка «Подтвердить сделку»
на Экране 4, LABA_21.html).

Сделка бывает частичной: её объём — это минимум из остатков объявления
и запроса, а остатки уменьшаются по правилам, заданным в
matching.views.confirm_match_view (см. ТЗ: партия может быть продана
не полностью). Поэтому модель хранит объём сделки и его единицу изме-
рения, а архивирование объявления/запроса выполняется только по этим
правилам — метод archive() у сделки намеренно отсутствует.
"""

from django.conf import settings
from django.db import models

from core.choices import Unit
from matching.models import Match


class DealStatus(models.TextChoices):
    REGISTERED = "registered", "Зарегистрирована"
    ARCHIVED = "archived", "В архиве"


class Deal(models.Model):
    """Завершённая сделка («Сделка» в ЛР16)."""

    match = models.OneToOneField(Match, on_delete=models.CASCADE, related_name="deal")
    amount = models.DecimalField("Сумма сделки", max_digits=16, decimal_places=2)
    volume = models.DecimalField("Объём сделки", max_digits=12, decimal_places=3)
    unit = models.CharField(
        "Единица измерения",
        max_length=8,
        choices=Unit.choices,
        default=Unit.KILOGRAM,
    )
    status = models.CharField(
        "Статус",
        max_length=16,
        choices=DealStatus.choices,
        default=DealStatus.REGISTERED,
    )
    created_at = models.DateTimeField("Дата сделки", auto_now_add=True)

    class Meta:
        verbose_name = "Сделка"
        verbose_name_plural = "Сделки"
        ordering = ["-created_at"]

    def __str__(self):
        pk = self.pk or "?"
        return f"Сделка №{pk}: {self.volume} {self.get_unit_display()} на {self.amount} руб."


class Review(models.Model):
    """Отзыв о пользователе по сделке или открытый отзыв на профиль."""

    deal = models.ForeignKey(
        Deal,
        on_delete=models.CASCADE,
        related_name="reviews",
        null=True,
        blank=True,
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reviews_given"
    )
    target = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reviews_received"
    )
    rating = models.PositiveSmallIntegerField("Оценка", choices=[(i, str(i)) for i in range(1, 6)])
    comment = models.TextField("Комментарий", blank=True)
    reported = models.BooleanField("Есть жалоба", default=False)
    report_reason = models.TextField("Причина жалобы", blank=True)
    created_at = models.DateTimeField("Дата создания", auto_now_add=True)

    class Meta:
        verbose_name = "Отзыв"
        verbose_name_plural = "Отзывы"
        ordering = ["-created_at"]
        constraints = [
            # Один автор — не более одного отзыва по сделке. Для отзывов без
            # сделки (deal=NULL) ограничения нет: NULL-значения не конфликтуют.
            models.UniqueConstraint(fields=["author", "deal"], name="unique_review_author_deal")
        ]

    def __str__(self):
        return f"{self.author.username} → {self.target.username}: {self.rating}"

    @property
    def stars_display(self):
        return "★" * self.rating + "☆" * (5 - self.rating)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from .services import update_profile_rating

        update_profile_rating(self.target)
