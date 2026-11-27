"""
scripts/check_deploy.py

Прогон `manage.py check --deploy` с боевыми настройками безопасности:
DEBUG=False, SECRET_KEY из окружения, ALLOWED_HOSTS и CSRF_TRUSTED_ORIGINS.
Секреты не читаются из .env и не печатаются — используется заведомо
тестовое значение, достаточно длинное и случайное для проверки.
Дополнительно проверяются кастомные проверки core.checks (email, Turnstile,
пользователь и пароль БД): подставленные значения не вызывают ошибок.

Запуск: python scripts/check_deploy.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Значение нужно только для проверки настроек; в бою SECRET_KEY задаётся в .env.
TEST_SECRET_KEY = "deploy-check-only-not-a-real-secret-6f4d1c9b7a2e8f35"


def _interpreter_with_django() -> str:
    """Путь к интерпретатору, в котором установлен Django."""
    candidates = [
        BASE_DIR / ".venv" / "Scripts" / "python.exe",  # Windows
        BASE_DIR / ".venv" / "bin" / "python",  # Linux/macOS
        BASE_DIR / "venv" / "Scripts" / "python.exe",
        BASE_DIR / "venv" / "bin" / "python",
    ]
    for candidate in candidates:
        if not candidate.exists():
            continue
        probe = subprocess.run(
            [str(candidate), "-c", "import django"],
            capture_output=True,
            text=True,
        )
        if probe.returncode == 0:
            return str(candidate)
    return sys.executable


def main() -> int:
    env = dict(os.environ)
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "DEBUG": "False",
            "SECRET_KEY": TEST_SECRET_KEY,
            "ALLOWED_HOSTS": "example.com,www.example.com",
            "CSRF_TRUSTED_ORIGINS": "https://example.com",
            # База из .env не используется: достаточно заглушки, check
            # не подключается к серверу базы данных.
            "DB_ENGINE": "django.db.backends.sqlite3",
            "DB_NAME": ":memory:",
            "DB_USER": "deploy_check",
            "DB_PASSWORD": "deploy-check-password",
            "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "TURNSTILE_ENABLED": "False",
            "TURNSTILE_SITE_KEY": "deploy-check-site-key",
            "TURNSTILE_SECRET_KEY": "deploy-check-secret-key",
        }
    )
    env.pop("USE_PROXY", None)

    proc = subprocess.run(
        [_interpreter_with_django(), "manage.py", "check", "--deploy"],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    sys.stdout.write(proc.stdout)
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        sys.stderr.write("check --deploy завершился с ошибкой.\n")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
