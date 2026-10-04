# syntax=docker/dockerfile:1
#
# Docker-образ проекта «Купи-Продай»: Python 3.14-slim, gunicorn, whitenoise.
# Сборка: docker build -t kupi-prodai:latest .
# Запуск: docker compose up --build
FROM python:3.14-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DJANGO_SETTINGS_MODULE=config.settings \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TZ=Europe/Minsk

WORKDIR /app

# Системные пакеты: сборка wheels для Pillow/argon2-cffi и клиент mysql.
# Затем удаляются apt-списки, чтобы образ не разрастался.
RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        build-essential \
        default-libmysqlclient-dev \
        pkg-config \
        curl \
    && rm -rf /var/lib/apt/lists/*

# Зависимости отдельным слоем: правка requirements.txt не пересобирает pip.
COPY requirements.txt requirements-dev.txt ./
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements.txt

COPY . .

# Каталоги, в которые приложение пишет при работе: статика, медиа, логи.
RUN mkdir -p /app/staticfiles /app/media /app/logs

# Непривилегированный пользователь: приложение не должно работать от root.
RUN groupadd --system --gid 1001 django \
    && useradd --system --uid 1001 --gid django --create-home django \
    && chown -R django:django /app
USER django

EXPOSE 8000

# Healthcheck: проверяем, что приложение отвечает по /healthz/.
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=5 \
    CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz/', timeout=4).status == 200 else 1)"

ENTRYPOINT ["./docker/entrypoint.sh"]
CMD ["gunicorn", "config.wsgi:application", \
     "--bind", "0.0.0.0:8000", \
     "--workers", "3", \
     "--timeout", "60", \
     "--access-logfile", "-", \
     "--error-logfile", "-"]
