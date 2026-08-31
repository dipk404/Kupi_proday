"""
deals/models.py

Соответствует классу «Сделка» из диаграммы классов (ЛР16).
Создаётся при завершении сделки (кнопка «Завершить сделку → Архив»
на Экране 4, LABA_21.html) и переводит связанные объявление и запрос
в архив (см. диаграмму состояний ЛР15: «Сделка завершена» -> «В архиве»).
"""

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
