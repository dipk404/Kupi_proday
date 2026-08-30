"""
matching/models.py

Соответствует классам «Пара» и «СистемаСопоставления» из диаграммы
классов (ЛР16), а также экрану 4 из вайрфреймов (ЛР21 / LABA_21.html)
«Сопоставление предложения и запроса».

Класс «СистемаСопоставления» из ЛР16 в Django реализован не как модель
(у него нет собственных постоянных данных, кроме параметров алгоритма),
а как модуль с бизнес-логикой matching/services.py — он будет добавлен
на Этапе 4 вместе с самим алгоритмом поиска совпадений. Здесь, на
Этапе 1, фиксируется только структура данных результата сопоставления.

mismatches хранит явные расхождения (например, по форме оплаты) в виде
JSON — это соответствует требованию ТЗ (ЛР2-3) выводить пользователю
не только совпадения [✓], но и расхождения [!] с указанием значений
обеих сторон.
"""

from django.db import models

from ads.models import Ad
from buyrequests.models import BuyRequest


class MatchStatus(models.TextChoices):
    FOUND = "found", "Совпадение найдено"
    NOTIFIED = "notified", "Уведомление отправлено"
    CONFIRMED = "confirmed", "Сделка подтверждена"
    DECLINED = "declined", "Отказ от сделки"


class Match(models.Model):
    """Пара «объявление – запрос» («Пара» в ЛР16)."""

    ad = models.ForeignKey(Ad, on_delete=models.CASCADE, related_name="matches")
    request = models.ForeignKey(
        BuyRequest, on_delete=models.CASCADE, related_name="matches"
    )

    status = models.CharField(
        "Статус", max_length=16, choices=MatchStatus.choices, default=MatchStatus.FOUND
    )
    match_percentage = models.FloatField("Процент совпадения", default=0.0)

    # Явные расхождения по параметрам, например:
    # {"payment_method": {"buyer": "cashless", "seller": "cash"}}
    mismatches = models.JSONField("Расхождения", default=dict, blank=True)

    matched_at = models.DateTimeField("Дата сопоставления", auto_now_add=True)

    class Meta:
        verbose_name = "Сопоставление (пара)"
        verbose_name_plural = "Сопоставления (пары)"
        ordering = ["-matched_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["ad", "request"], name="unique_ad_request_match"
            )
        ]

    def __str__(self):
        return f"{self.ad.product_name} ↔ {self.request.product_name} ({self.match_percentage:.0f}%)"

    def confirm(self):
        self.status = MatchStatus.CONFIRMED
        self.save(update_fields=["status"])

    def decline(self):
        self.status = MatchStatus.DECLINED
        self.save(update_fields=["status"])
