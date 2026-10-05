"""
config/celery.py

Celery для отправки писем и фоновой уборки. Брокер — тот же Redis, что уже
используется для кэша (в Docker это сервис `redis` из docker-compose.yml).

Запуск:
    celery -A config worker -l info
    celery -A config beat -l info
"""

import os

from celery import Celery
from celery.signals import setup_logging

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("kupi_prodai")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@setup_logging.connect
def config_loggers(*args, **kwargs):
    """Логирование берём из настроек Django, а не из дефолтов Celery."""
    from logging.config import dictConfig

    from django.conf import settings

    dictConfig(settings.LOGGING)


@app.task(bind=True, ignore_result=True)
def debug_task(self):
    """Проверка связности: celery -A config call config.celery.debug_task."""
    return f"ok from {self.request.hostname}"
