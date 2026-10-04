from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils.text import slugify


class StatusTransitionMixin:
    """Миксин для моделей со статусными переходами.

    Модель должна иметь поле `status` и класс `Status` с атрибутами
    REJECTED, ARCHIVED, PUBLISHED и полем updated_at.
    """

    def reject(self):
        self.status = self.Status.REJECTED
        self.save(update_fields=["status", "updated_at"])

    def archive(self):
        self.status = self.Status.ARCHIVED
        self.save(update_fields=["status", "updated_at"])

    def unarchive(self):
        self.status = self.Status.PUBLISHED
        self.save(update_fields=["status", "updated_at"])


class Complaint(models.Model):
    """Жалоба пользователя на объект (объявление, запрос, отзыв).

    Позволяет запрещать повторные жалобы одного пользователя на один объект
    через UniqueConstraint (user, content_type, object_id).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="complaints",
        verbose_name="Автор жалобы",
    )
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField("ID объекта")
    content_object = GenericForeignKey("content_type", "object_id")
    reason = models.TextField("Причина жалобы", blank=True)
    created_at = models.DateTimeField("Дата жалобы", auto_now_add=True)

    class Meta:
        verbose_name = "Жалоба"
        verbose_name_plural = "Жалобы"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "content_type", "object_id"],
                name="unique_user_object_complaint",
            )
        ]

    def __str__(self):
        return f"Жалоба от {self.user_id} на объект #{self.object_id}"


class CategoryQuerySet(models.QuerySet):
    def leaves(self):
        """Листовые категории (без потомков) — для выпадающих списков форм."""
        return self.filter(children__isnull=True).select_related("parent", "parent__parent")


class Category(models.Model):
    """
    Товарная категория (общая для объявлений и запросов), необязательная —
    сопоставление по названию работает и без неё.
    """

    objects = CategoryQuerySet.as_manager()

    name = models.CharField("Название", max_length=100, unique=True)
    slug = models.SlugField("Адресный идентификатор", max_length=120, unique=True)
    parent = models.ForeignKey(
        "self",
        verbose_name="Родительская категория",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="children",
    )

    class Meta:
        verbose_name = "Категория товара"
        verbose_name_plural = "Категории товаров"
        ordering = ["name"]

    def __str__(self):
        return self.label()

    def label(self):
        """Название с отступом по глубине вложенности."""
        prefix = "— " * self.depth()
        return f"{prefix}{self.name}"

    def depth(self) -> int:
        depth = 0
        parent = self.parent
        while parent is not None and depth < 5:
            depth += 1
            parent = parent.parent
        return depth

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name, allow_unicode=True)[:110] or "category"
            slug = base
            suffix = 2
            while Category.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base}-{suffix}"
                suffix += 1
            self.slug = slug
        super().save(*args, **kwargs)


class AuditLog(models.Model):
    """
    Журнал административных действий (ТЗ ЛР2-3, п.1.1.1 «для администратора»).

    Текстовый logger остаётся основным сигналом для разработчика, а эта
    таблица даёт администратору наглядную историю: кто, что и с каким
    объектом сделал. Записи только читаются — в админке и на странице
    «Журнал действий» их нельзя изменить или удалить.
    """

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Кто выполнил",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_logs",
    )
    action = models.CharField("Действие", max_length=64, db_index=True)
    target_type = models.CharField(
        "Тип объекта", max_length=64, blank=True, default="", db_index=True
    )
    target_id = models.PositiveIntegerField("ID объекта", null=True, blank=True)
    details = models.JSONField("Детали", default=dict, blank=True)
    ip = models.GenericIPAddressField("IP-адрес", null=True, blank=True)
    created_at = models.DateTimeField("Время", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Запись журнала действий"
        verbose_name_plural = "Журнал действий"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        actor = self.actor.username if self.actor_id else "система"
        return f"{self.created_at:%d.%m.%Y %H:%M} — {actor}: {self.action}"
