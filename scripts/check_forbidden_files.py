"""
scripts/check_forbidden_files.py

Локальный pre-commit хук: запрещает добавлять в репозиторий файлы с
секретами, дампами базы, логами и резервными копиями.

Запуск вручную: python scripts/check_forbidden_files.py <файл> [<файл> ...]
"""

from __future__ import annotations

import fnmatch
import re
import sys
from pathlib import Path

# Разрешённые исключения — сам шаблон окружения должен попадать в репозиторий.
ALLOWLIST = (
    ".env.example",
    ".env.sample",
    "*.env.example",
)

FORBIDDEN_PATTERNS = (
    # Реальное окружение и его варианты.
    ".env",
    ".env.*",
    "*.env",
    # Дампы базы и бэкапы.
    "*.sql",
    "*.sql.gz",
    "*.sql.gz.age",
    "*.sql.gz.gpg",
    "*.dump",
    "*.bak",
    # Логи и отчёты.
    "*.log",
    "*.log.*",
    "*.sqlite3",
    # Ключи и сертификаты.
    "*.pem",
    "*.key",
    "*.crt",
    "id_rsa",
    "id_ed25519",
    # Конфигурация nginx/SSH может содержать секреты.
    "*.ppk",
    "known_hosts",
)

# Файлы миграций и служебные каталоги — вне области проверки.
SKIP_PARTS = ("migrations", ".venv", "venv", "htmlcov", "node_modules", "__pycache__")


def is_allowed(path: Path) -> bool:
    name = path.name
    return any(fnmatch.fnmatch(name, pattern) for pattern in ALLOWLIST)


def is_forbidden(path: Path) -> str | None:
    if is_allowed(path):
        return None
    posix = path.as_posix()
    if any(part in SKIP_PARTS for part in path.parts):
        return None
    for pattern in FORBIDDEN_PATTERNS:
        if fnmatch.fnmatch(path.name, pattern) or fnmatch.fnmatch(posix, f"**/{pattern}"):
            return pattern
    # Скрытые копии редактора и временные файлы.
    if re.search(r"(^|/)(#.*#|\..*\.swp|~)$", path.name):
        return "временный файл редактора"
    return None


def main(argv: list[str]) -> int:
    problems: list[str] = []
    for raw in argv[1:]:
        path = Path(raw)
        pattern = is_forbidden(path)
        if pattern:
            problems.append(f"{raw} (запрещённый шаблон: {pattern})")

    if problems:
        sys.stderr.write(
            "Нельзя добавлять в репозиторий секреты, логи и дампы базы:\n"
            + "\n".join(f"  - {item}" for item in problems)
            + "\nИсключение сделано только для .env.example.\n"
        )
        return 1

    if not argv[1:]:
        sys.stdout.write("check_forbidden_files: запрещённых файлов не найдено\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
