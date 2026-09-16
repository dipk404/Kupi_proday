"""
deals/models.py

Соответствует классу «Сделка» из диаграммы классов (ЛР16).
Создаётся при завершении сделки (кнопка «Завершить сделку → Архив»
на Экране 4, LABA_21.html) и переводит связанные объявление и запрос
в архив (см. диаграмму состояний ЛР15: «Сделка завершена» -> «В архиве»).
"""

from django.conf import settings
from django.db import models, transaction

from matching.models import Match


class DealStatus(models.TextChoices):
    REGISTERED = "registered", "Зарегистрирована"
    ARCHIVED = "archived", "В архиве"


class Deal(models.Model):
    """Завершённая сделка («Сделка» в ЛР16)."""

    match = models.OneToOneField(
        Match, on_delete=models.CASCADE, related_name="deal"
    )
    amount = models.DecimalField("Сумма сделки", max_digits=14, decimal_places=2)
    status = models.CharField(
        "Статус", max_length=16, choices=DealStatus.choices,
        default=DealStatus.REGISTERED,
    )
    created_at = models.DateTimeField("Дата сделки", auto_now_add=True)

    class Meta:
        verbose_name = "Сделка"
        verbose_name_plural = "Сделки"
        ordering = ["-created_at"]

    def __str__(self):
        pk = self.pk or "?"
        return f"Сделка №{pk} на {self.amount} руб."

    def archive(self):
        """Перевод сделки и связанных объявления/запроса в архив."""
        with transaction.atomic():
            self.status = DealStatus.ARCHIVED
            self.save(update_fields=["status"])
            self.match.ad.archive()
            self.match.request.archive()


class Review(models.Model):
    """Отзыв о пользователе по сделке."""

    deal = models.ForeignKey(Deal, on_delete=models.CASCADE, related_name="reviews")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reviews_given"
    )
    target = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reviews_received"
    )
    rating = models.PositiveSmallIntegerField("Оценка", choices=[(i, str(i)) for i in range(1, 6)])
    comment = models.TextField("Комментарий", blank=True)
    created_at = models.DateTimeField("Дата создания", auto_now_add=True)

    class Meta:
        verbose_name = "Отзыв"
        verbose_name_plural = "Отзывы"
        unique_together = ("deal", "author")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.author.username} → {self.target.username}: {self.rating}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self._update_target_rating()

    def _update_target_rating(self):
        from accounts.models import SellerProfile, BuyerProfile
        from django.db.models import Avg

        avg = Review.objects.filter(target=self.target).aggregate(avg=Avg("rating"))["avg"]
        rating = round(avg, 1) if avg else 0.0

        seller_profile = getattr(self.target, "seller_profile", None)
        if seller_profile:
            seller_profile.rating = rating
            seller_profile.save(update_fields=["rating"])

        buyer_profile = getattr(self.target, "buyer_profile", None)
        if buyer_profile:
            buyer_profile.rating = rating
            buyer_profile.save(update_fields=["rating"])
