"""
Django settings for проекта «Купи-Продай».

Стек и параметры соответствуют обоснованию, сделанному в ЛР №20
(Python 3.14, Django 5.2 LTS, MVT-архитектура, MySQL, Bootstrap 5).
"""

import mimetypes
import sys
from pathlib import Path

# Windows берёт MIME-типы из реестра: там .css/.js часто значатся как text/plain.
# При SECURE_CONTENT_TYPE_NOSNIFF это заставляет Edge игнорировать стили.
mimetypes.add_type("text/css", ".css", True)
mimetypes.add_type("application/javascript", ".js", True)
mimetypes.add_type("image/svg+xml", ".svg", True)

import pymysql
from decouple import Csv, config

DEBUG = config("DEBUG", default=False, cast=bool)
USE_PROXY = config("USE_PROXY", default=False, cast=bool)
if USE_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Разрешённые хосты и доверенные origin задаются в .env. Значение по
# умолчанию безопасно: только локальный запуск, без «*» и чужих IP.
ALLOWED_HOSTS = config("ALLOWED_HOSTS", default="127.0.0.1,localhost", cast=Csv())

# Локальные адреса dev-сервера: Django 5.2 требует схему в trusted origins,
# поэтому Origin: null обрабатывается отдельным middleware только в DEBUG.
LOCAL_CSRF_ORIGINS = ("http://127.0.0.1:8000", "http://localhost:8000")


def csrf_trusted_origins(debug, configured, allowed_hosts):
    """Собрать доверенные origin из .env, локальных адресов и ALLOWED_HOSTS.

    Значения из .env читаются всегда (они нужны и вне DEBUG). При DEBUG к ним
    добавляются локальные адреса и http://<host>:8000 для каждого хоста из
    ALLOWED_HOSTS — так работает доступ по Radmin VPN или локальной сети.
    """
    origins = []
    for origin in configured:
        cleaned = str(origin or "").strip()
        if cleaned and cleaned not in origins:
            origins.append(cleaned)
    if not debug:
        return origins
    for origin in LOCAL_CSRF_ORIGINS:
        if origin not in origins:
            origins.append(origin)
    for host in allowed_hosts:
        host = str(host or "").strip()
        if not host or host == "*":
            continue
        origin = f"http://{host}:8000"
        if origin not in origins:
            origins.append(origin)
    return origins


CSRF_TRUSTED_ORIGINS = csrf_trusted_origins(
    DEBUG,
    [origin.strip() for origin in config("CSRF_TRUSTED_ORIGINS", default="", cast=Csv()) if origin.strip()],
    ALLOWED_HOSTS,
)

# ---------------------------------------------------------------------------
# PyMySQL используется как драйвер MySQL вместо mysqlclient: он не требует
# системных библиотек libmysqlclient-dev и одинаково хорошо работает на
# Windows/Linux/macOS. Если на вашей машине уже установлен mysqlclient и вы
# предпочитаете его — удалите вызов install_as_MySQLdb() и пакет PyMySQL из
# requirements.txt, mysqlclient будет использован автоматически.
# ---------------------------------------------------------------------------
pymysql.install_as_MySQLdb()

BASE_DIR = Path(__file__).resolve().parent.parent

# --- Безопасность / окружение -----------------------------------------------
SECRET_KEY = config("SECRET_KEY")

# --- Безопасность сессий, CSRF и транспорта -----------------------------------
# Secure-флаги и HSTS включаются автоматически только вне DEBUG (то есть
# при реальном деплое на HTTPS) — иначе локальная разработка на
# http://127.0.0.1 сломается, так как браузер не отправит Secure-куки
# по обычному HTTP.
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SAMESITE = "Lax"
# Вместо технического «403 Forbidden» показываем понятную страницу:
# токен мог устареть после смены аккаунта или при возврате из кэша браузера.
CSRF_FAILURE_VIEW = "core.views.csrf_failure"

SECURE_SSL_REDIRECT = not DEBUG
SECURE_HSTS_SECONDS = 31536000 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "no-referrer"

SESSION_COOKIE_AGE = 60 * 60 * 24 * 3  # 3 дня вместо 2 недель по умолчанию
SESSION_SAVE_EVERY_REQUEST = True  # сессия продлевается при активности

# --- Приложения --------------------------------------------------------------
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Приложения проекта «Купи-Продай»
    # (соответствие компонентам из ЛР17: Auth / Ads / Match / Notify)
    "core",  # Главная страница, общие шаблоны и утилиты
    "accounts",  # Пользователь, Продавец, Покупатель, Администратор
    "ads",  # Объявление (предложения продавцов)
    "buyrequests",  # Запрос (запросы покупателей)
    "matching",  # СистемаСопоставления, Пара
    "notifications",  # Уведомление
    "deals",  # Отзывы; модель/таблица Deal — для старых данных
    "axes",  # Защита от brute-force
    "csp",  # Content Security Policy
    "django_cleanup.apps.CleanupConfig",  # Автоочистка файлов при удалении объектов
]

AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # WhiteNoise раздаёт собранную статику (staticfiles) даже без nginx,
    # чтобы контейнер был самодостаточным. nginx предпочтительнее.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "csp.middleware.CSPMiddleware",
    "core.middleware.HealthCheckLogMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    # До CsrfViewMiddleware: локальный Origin: null не должен давать 403.
    "core.middleware.LocalNullOriginMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.ApplyPendingContactChangesMiddleware",
    "axes.middleware.AxesMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "core.middleware.BannedUserRestrictionMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.notifications",
                "core.context_processors.auth_forms",
                "core.context_processors.my_list_links",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# --- База данных: только MySQL -----------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": config("DB_ENGINE", default="django.db.backends.mysql"),
        "NAME": config("DB_NAME", default="kupi_prodai"),
        "USER": config("DB_USER", default="root"),
        "PASSWORD": config("DB_PASSWORD", default=""),
        "HOST": config("DB_HOST", default="127.0.0.1"),
        "PORT": config("DB_PORT", default="3306"),
        "OPTIONS": {
            "charset": "utf8mb4",
            "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
        },
    }
}

# --- Кэш (django-ratelimit, django-axes, ограничение частоты) -------------------
# В Docker и на бою используется Redis (CACHE_BACKEND=django.core.cache.backends.redis.RedisCache,
# CACHE_LOCATION=redis://redis:6379/1). Без него остаётся локальная БД.
CACHES = {
    "default": {
        "BACKEND": config(
            "CACHE_BACKEND",
            default="django.core.cache.backends.db.DatabaseCache",
        ),
        "LOCATION": config("CACHE_LOCATION", default="ratelimit_cache"),
    }
}
if "test" in sys.argv:
    # Тесты должны работать без таблицы кэша и без Redis — locmem подходит.
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# --- Кастомная модель пользователя --------------------------------------------
# Задаётся один раз в начале проекта (ЛР16: класс Пользователь — базовый
# для Продавца/Покупателя/Администратора).
AUTH_USER_MODEL = "accounts.User"

LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

# Частота GET-запросов анонима к публичным каталогам (настраивается без .env).
ANON_CATALOG_RATE_LIMIT = config("ANON_CATALOG_RATE_LIMIT", default="120/m")

# --- Валидация паролей ---------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- Хеширование паролей: Argon2 в приоритете ---------------------------------
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
]

# --- Сброс пароля ---------------------------------------------------------------
# Срок действия токена подтверждения email И ссылки сброса пароля (одна и та же
# настройка django.contrib.auth.tokens): 86400 секунд = 1 сутки.
PASSWORD_RESET_TIMEOUT = 86400

# --- Email ---------------------------------------------------------------------
EMAIL_BACKEND = config(
    "EMAIL_BACKEND",
    default="django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = config("EMAIL_HOST", default="smtp.gmail.com")
EMAIL_PORT = config("EMAIL_PORT", default=587, cast=int)
EMAIL_HOST_USER = config("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = config("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = config("EMAIL_USE_TLS", default=True, cast=bool)
EMAIL_USE_SSL = config("EMAIL_USE_SSL", default=False, cast=bool)
DEFAULT_FROM_EMAIL = config(
    "DEFAULT_FROM_EMAIL",
    default="Купи-Продай <noreply@kupi-prodai.local>",
)

# --- Владелец сервиса (главный администратор) ---------------------------------
# Адрес задаётся в окружении. Пустое значение сохраняет прежнее поведение:
# никто не получает особых прав. Владелец управляет всеми учётными записями,
# включая других суперпользователей.
OWNER_EMAIL = config("OWNER_EMAIL", default="").strip().lower()

# --- Локализация ---------------------------------------------------------------
LANGUAGE_CODE = "ru-ru"
TIME_ZONE = "Europe/Minsk"
USE_I18N = True
USE_TZ = True

# --- Статика и медиа (для необязательных фото к объявлениям) -------------------
STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
# WhiteNoise сжимает и кэширует собранную статику; манифест включён,
# чтобы collectstatic всегда пересобирал файлы при изменении содержимого.
WHITENOISE_AUTOREFRESH = DEBUG
WHITENOISE_USE_ETAGS = True
WHITENOISE_MAX_AGE = 0 if DEBUG else 31536000
WHITENOISE_MIMETYPES = {
    ".css": "text/css",
    ".js": "application/javascript",
}

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Ограничения загрузки файлов ---------------------------------------------
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024  # 10 МБ на весь POST
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

# --- django-axes (brute-force protection) ------------------------------------
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = 1  # 1 hour
AXES_LOCKOUT_PARAMETERS = [["ip_address", "username"]]
AXES_IPWARE_PROXY_COUNT = config("AXES_IPWARE_PROXY_COUNT", default=0, cast=int)
AXES_DISABLE_ACCESS_LOG = True
AXES_RESET_ON_SUCCESS = True
# Понятная русская страница блокировки вместо голого текста с кодом 429.
AXES_LOCKOUT_TEMPLATE = "accounts/lockout.html"

# --- Логирование -------------------------------------------------------------
# Каталог логов находится ВНЕ репозитория (по умолчанию — рядом с папкой
# проекта), поэтому логи не попадают в рабочее дерево и не коммитятся.
LOG_DIR = Path(config("LOG_DIR", default=str(BASE_DIR.parent / "kupi_prodai_logs")))
LOG_DIR.mkdir(parents=True, exist_ok=True)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{asctime} {levelname} {name} {message}",
            "style": "{",
        },
    },
    "filters": {
        "skip_health_success": {
            "()": "core.logging_filters.SkipHealthSuccessFilter",
        },
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler"},
        "file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": str(LOG_DIR / "security.log"),
            "maxBytes": 5 * 1024 * 1024,
            "backupCount": 5,
            "encoding": "utf-8",
            "formatter": "verbose",
        },
        "django_server": {
            "class": "logging.StreamHandler",
            "filters": ["skip_health_success"],
        },
    },
    "loggers": {
        "django.server": {
            "handlers": ["django_server"],
            "level": "INFO",
            "propagate": False,
        },
        "accounts": {
            "handlers": ["console", "file"],
            "level": "INFO",
            "propagate": True,
        },
        "matching": {
            "handlers": ["console", "file"],
            "level": "INFO",
            "propagate": True,
        },
        "audit": {
            "handlers": ["console", "file"],
            "level": "INFO",
            "propagate": True,
        },
        # 403 (CSRF, лимиты, права) пишется и в консоль runserver, и в файл.
        "security": {
            "handlers": ["console", "file"],
            "level": "WARNING",
            "propagate": True,
        },
        "healthcheck": {
            "handlers": ["console", "file"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

# --- Content Security Policy --------------------------------------------------
# script-src и frame-src дополнены только challenges.cloudflare.com —
# ради виджета капчи Turnstile; остальные директивы не ослаблены.
TURNSTILE_ORIGIN = "https://challenges.cloudflare.com"
CONTENT_SECURITY_POLICY = {
    "DIRECTIVES": {
        "default-src": ("'self'",),
        "style-src": ("'self'", "cdn.jsdelivr.net"),
        "script-src": ("'self'", "cdn.jsdelivr.net", TURNSTILE_ORIGIN),
        "frame-src": ("'self'", TURNSTILE_ORIGIN),
        "img-src": ("'self'", "data:"),
        "font-src": ("'self'", "cdn.jsdelivr.net"),
        "connect-src": ("'self'", "cdn.jsdelivr.net"),
        "frame-ancestors": ("'none'",),
        "form-action": ("'self'",),
        "base-uri": ("'self'",),
        "object-src": ("'none'",),
    }
}

# --- Капча Cloudflare Turnstile (регистрация и сброс пароля) ------------------
# Ключи из окружения. Проверка включается только когда секрет задан и
# выключен DEBUG; в тестах она отключена всегда (см. accounts.captcha).
TURNSTILE_ENABLED = config("TURNSTILE_ENABLED", default=True, cast=bool)
TURNSTILE_SITE_KEY = config("TURNSTILE_SITE_KEY", default="")
TURNSTILE_SECRET_KEY = config("TURNSTILE_SECRET_KEY", default="")

# --- Celery: отправка писем и фоновая очистка ---------------------------------
# Брокер и хранилище результатов — Redis из docker-compose. Письма вынесены
# из view, поэтому недоступность SMTP не ломает регистрацию и сброс пароля:
# задача повторяется с backoff, а её падение попадает в логи.
CELERY_BROKER_URL = config("CELERY_BROKER_URL", default="redis://redis:6379/0")
CELERY_RESULT_BACKEND = config("CELERY_RESULT_BACKEND", default="redis://redis:6379/0")
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
# Публикация задачи не должна ждать недоступный Redis: без Docker хост
# «redis» не резолвится, и .delay() иначе висит на таймаутах и повторах.
# Письмо — побочный канал: его потеря фиксируется в логах, но не ломает
# бизнес-операцию (уведомление в БД уже создано).
CELERY_BROKER_CONNECTION_TIMEOUT = config(
    "CELERY_BROKER_CONNECTION_TIMEOUT", default=0.5, cast=float
)
# На локальной машине подключение к закрытому порту ждёт весь socket timeout,
# поэтому он небольшой; для удалённого Redis значение можно поднять через env.
CELERY_BROKER_SOCKET_TIMEOUT = config("CELERY_BROKER_SOCKET_TIMEOUT", default=0.3, cast=float)
CELERY_BROKER_TRANSPORT_OPTIONS = {
    "socket_connect_timeout": CELERY_BROKER_SOCKET_TIMEOUT,
    "socket_timeout": CELERY_BROKER_SOCKET_TIMEOUT,
    # Одна попытка установить соединение: без Redis публикация падает сразу,
    # а не после серии повторов с паузами.
    "max_retries": 0,
    "connect_retries_timeout": CELERY_BROKER_SOCKET_TIMEOUT,
}
CELERY_TASK_PUBLISH_RETRY = False
# Результаты задач нигде не читаются, поэтому при отправке не подключаемся к
# result backend: иначе .delay() ждёт Redis уже на этом шаге.
CELERY_TASK_IGNORE_RESULT = True
CELERY_RESULT_BACKEND_TRANSPORT_OPTIONS = {
    "socket_connect_timeout": 0.3,
    "socket_timeout": 0.3,
}
# Eager-режим для локальной разработки без Redis: CELERY_TASK_ALWAYS_EAGER=1.
# Читается из окружения до тестовой ветки ниже — тесты по-прежнему включают
# его принудительно.
CELERY_TASK_ALWAYS_EAGER = config("CELERY_TASK_ALWAYS_EAGER", default=False, cast=bool)
CELERY_TASK_EAGER_PROPAGATES = CELERY_TASK_ALWAYS_EAGER
# Регион и домен для ссылок в письмах — celery их не вычисляет сам.
CELERY_RESET_DOMAIN = config("CELERY_RESET_DOMAIN", default="localhost:8000")
CELERY_NOTIFICATIONS_URL = config(
    "CELERY_NOTIFICATIONS_URL", default="http://localhost:8000/accounts/notifications/"
)
# Неподтверждённые аккаунты удаляются beat-задачей раз в сутки.
CELERY_BEAT_SCHEDULE = {
    "cleanup-unconfirmed-accounts": {
        "task": "accounts.tasks.cleanup_unconfirmed_accounts",
        "schedule": 60 * 60 * 24,
        "args": (2,),
    },
}
if "test" in sys.argv:
    # В тестах брокера нет: задачи выполняются синхронно, в этом же процессе.
    CELERY_TASK_ALWAYS_EAGER = True
    CELERY_TASK_EAGER_PROPAGATES = True
    CELERY_BROKER_URL = "memory://"
    CELERY_RESULT_BACKEND = "cache+memory://"

# --- REST Framework (публичное API) --------------------------------------------
INSTALLED_APPS += ["rest_framework", "drf_spectacular", "api"]

# Права по умолчанию — минимальные: чтение публичное, запись только
# аутентифицированным (конкретные проверки — в api/permissions.py).
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PAGINATION_CLASS": "api.pagination.ApiPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "api.throttles.WriteRateThrottle",
    ],
    # Лимиты частоты: гостю, авторизованному пользователю и — отдельно —
    # изменяющим запросам (POST/PUT/PATCH/DELETE).
    "DEFAULT_THROTTLE_RATES": {
        "anon": "120/hour",
        "user": "1000/hour",
        "write": "30/hour",
    },
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "api.exceptions.api_exception_handler",
    "DATETIME_FORMAT": "iso-8601",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Купи-Продай API",
    "DESCRIPTION": (
        "Публичное API: чтение объявлений и запросов, создание и правка "
        "своих объектов. Контактные данные видны только владельцу и "
        "администратору."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SCHEMA_PATH_PREFIX": "/api",
    "COMPONENT_SPLIT_REQUEST": True,
    "SORT_OPERATIONS": False,
}
