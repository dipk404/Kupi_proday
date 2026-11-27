from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Основной модуль"

    def ready(self):
        from . import checks  # noqa: F401 — регистрация deploy-проверок
