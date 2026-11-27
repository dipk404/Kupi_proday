"""
core/checks.py — проверки боевой конфигурации с тегом `deploy`.

Раньше unset-секреты приводили к исключению при импорте settings: локальные
команды и тесты падали ещё до запуска. Теперь проблема выводится как обычное
сообщение `manage.py check --deploy`, а импорт настроек остаётся безопасным.
"""

from django.conf import settings
from django.core.checks import Error, Tags, register
from django.core.checks import Warning as CheckWarning

CONSOLE_EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"


@register(Tags.security, deploy=True)
def deploy_check(app_configs, **kwargs):
    """Проверить email, Turnstile и учётные данные БД на боевом стенде."""
    issues = []

    if not settings.DEBUG and settings.EMAIL_BACKEND == CONSOLE_EMAIL_BACKEND:
        issues.append(
            Error(
                "Вне DEBUG нельзя использовать console EmailBackend: письма видны в логах.",
                hint="Задайте EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend.",
                id="core.E001",
            )
        )

    if getattr(settings, "TURNSTILE_ENABLED", False) and not getattr(
        settings, "TURNSTILE_SECRET_KEY", ""
    ):
        issues.append(
            Error(
                "Turnstile включён, но TURNSTILE_SECRET_KEY пуст.",
                hint="Задайте секрет или отключите TURNSTILE_ENABLED.",
                id="core.E002",
            )
        )

    database = settings.DATABASES.get("default", {})
    if database.get("USER") == "root":
        issues.append(
            CheckWarning(
                "Подключение к БД использует пользователя root.",
                hint="Создайте отдельного пользователя БД с минимальными правами.",
                id="core.W001",
            )
        )
    if not database.get("PASSWORD"):
        issues.append(
            CheckWarning(
                "Пароль пользователя БД пуст.",
                hint="Задайте DB_PASSWORD в окружении.",
                id="core.W002",
            )
        )

    return issues
