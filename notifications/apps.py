from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    name = "notifications"
    verbose_name = "Уведомления"

    def ready(self):
        # Сигнал ставит письмо-уведомление в очередь Celery.
        from . import signals  # noqa: F401
