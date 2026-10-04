"""
core/management/commands/seed_categories.py

Наполняет справочник товарных категорий (общий для объявлений и запросов).

Использование:
    python manage.py seed_categories

Команда идемпотентна: категории определяются по слагу, повторный запуск
ничего не меняет. В формах доступны только листовые категории (те, у которых
нет потомков), поэтому у групп есть дочерние категории.
"""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils.text import slugify

from core.models import Category

CATEGORIES = [
    ("Фрукты", ["Яблоки", "Груши"]),
    ("Овощи", ["Картофель", "Капуста"]),
    ("Зерно", []),
    ("Молочные продукты", []),
    ("Мясо и рыба", []),
    ("Бакалея", []),
    ("Напитки", []),
]


class Command(BaseCommand):
    help = "Наполняет справочник товарных категорий (демонстрационные данные)."

    @transaction.atomic
    def handle(self, *args, **options):
        created_count = 0
        for parent_name, children_names in CATEGORIES:
            parent, parent_created = self._get_or_create(parent_name)
            created_count += int(parent_created)
            for child_name in children_names:
                child, child_created = self._get_or_create(child_name, parent=parent)
                created_count += int(child_created)
                if child_created:
                    self.stdout.write(f"  создана категория: {child.label()}")
            if parent_created:
                self.stdout.write(self.style.SUCCESS(
                    f"  создана категория: {parent.label()}"
                ))
        self.stdout.write(self.style.SUCCESS(
            f"\nГотово. Всего категорий в справочнике: {Category.objects.count()} "
            f"(создано новых: {created_count})."
        ))

    @staticmethod
    def _get_or_create(name, parent=None):
        slug = slugify(name, allow_unicode=True)[:120]
        category, created = Category.objects.get_or_create(
            slug=slug, defaults={"name": name, "parent": parent}
        )
        return category, created