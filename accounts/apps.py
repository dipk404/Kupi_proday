from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = 'accounts'
    verbose_name = 'Пользователи и роли'

    def ready(self):
        # Регистрируем сигнал автосоздания профиля по роли.
        from . import signals  # noqa: F401
