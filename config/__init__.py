"""
config/__init__.py

Импорт celery-приложения нужен до создания приложения Django, иначе задачи
не зарегистрируются (типичная схема документации Django + Celery).
"""

from .celery import app as celery_app

__all__ = ("celery_app",)
