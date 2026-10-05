"""
accounts/captcha.py

Проверка капчи Cloudflare Turnstile на стороне сервера.

Ключи приходят из окружения (TURNSTILE_SITE_KEY / TURNSTILE_SECRET_KEY).
Проверка отключается в DEBUG и во время тестов — иначе разработка и
автотесты зависели бы от внешнего сервиса.

Протокол Turnstile: клиент кладёт токен в поле cf-turnstile-response,
сервер отправляет POST на
https://challenges.cloudflare.com/turnstile/v0/siteverify с секретом и IP
посетителя; при сетевой ошибке ответ считается неуспешным (fail closed),
чтобы недоступность внешнего сервиса не превращалась в способ обойти капчу.
"""

import json
import logging
import sys
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django import forms
from django.conf import settings

logger = logging.getLogger(__name__)

VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TIMEOUT_SECONDS = 5


class TurnstileWidget(forms.TextInput):
    """Виджет с готовым блоком Turnstile.

    Отдельный шаблон нужен, чтобы скрипт challenges.cloudflare.com
    подключался только на страницах с капчей, а не во всех формах.
    """

    template_name = "accounts/widgets/turnstile.html"

    def value_from_datadict(self, data, files, name):
        # Turnstile подставляет токен в поле cf-turnstile-response,
        # а не в имя нашего поля, — читаем именно его.
        return data.get("cf-turnstile-response") or data.get(name)

    def get_context(self, name, value, attrs):
        # В шаблоне нельзя обратиться к ключу с дефисом
        # (widget.attrs.data-sitekey), поэтому отдаём отдельное поле.
        context = super().get_context(name, value, attrs)
        context["widget"]["sitekey"] = context["widget"]["attrs"].get("data-sitekey", "")
        return context


class TurnstileField(forms.CharField):
    """Поле формы с виджетом Turnstile.

    Виджет подставляет токен в скрытое поле `cf-turnstile-response`, которое
    Django читает как обычное CharField. Поле добавляется в форму только
    когда проверка включена (см. captcha_enabled), поэтому в тестах и в
    DEBUG формы выглядят как раньше.
    """

    widget = TurnstileWidget(
        attrs={"autocomplete": "off", "data-sitekey": ""}  # sitekey из настроек
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("label", "Подтвердите, что вы не робот")
        kwargs.setdefault("required", True)
        kwargs.setdefault("help_text", "")
        super().__init__(*args, **kwargs)
        self.widget.attrs["data-sitekey"] = getattr(settings, "TURNSTILE_SITE_KEY", "")


def captcha_enabled() -> bool:
    """Включена ли проверка капчи в текущем окружении."""
    if settings.DEBUG or "test" in sys.argv:
        return False
    return bool(getattr(settings, "TURNSTILE_SECRET_KEY", "")) and getattr(
        settings, "TURNSTILE_ENABLED", True
    )


def _client_ip(request) -> str:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "") or None


def verify_turnstile(token: str, request=None) -> bool:
    """Проверить токен капчи. True — проверка пройдена."""
    if not captcha_enabled():
        return True
    if not token:
        return False

    secret = settings.TURNSTILE_SECRET_KEY
    remote_ip = _client_ip(request) if request is not None else None
    data = {"secret": secret, "response": token}
    if remote_ip:
        data["remoteip"] = remote_ip

    request_obj = Request(
        VERIFY_URL,
        data=urlencode(data).encode("utf-8"),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    try:
        # nosec B310 — адрес жёстко задан константой VERIFY_URL (официальный
        # HTTPS-эндпоинт Turnstile), схема и хост не берутся из данных запроса,
        # а ответ только разбирается как JSON и никогда не пишется в файл.
        with urlopen(request_obj, timeout=TIMEOUT_SECONDS) as response:  # nosec B310
            result = json.loads(response.read().decode("utf-8"))
    except (URLError, OSError, ValueError) as error:
        # Fail closed: при недоступности Cloudflare форма не проходит.
        logger.warning("Проверка капчи Turnstile недоступна: %s", error)
        return False

    if result.get("success"):
        return True

    logger.info("Капча Turnstile отклонена: %s", result.get("error-codes"))
    return False
