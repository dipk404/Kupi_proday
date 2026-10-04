"""
core/testing.py

Общие помощники для тестов. Здесь живёт логика «пройти второй фактор»:
административные маршруты закрыты AdminTwoFactorEnforcementMiddleware,
поэтому бизнес-тесты админки обязаны сначала подтвердить вход кодом TOTP.
Вынесено в отдельный модуль, чтобы accounts/ads/buyrequests/deals/core
не импортировали helpers друг друга в тестах.
"""

import time

from django.urls import reverse
from django_otp import DEVICE_ID_SESSION_KEY, oath
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice

BACKUP_CODES_COUNT = 10


def grant_two_factor(user, confirmed=True):
    """Выдать пользователю TOTP-устройство и 10 резервных кодов, минуя
    HTTP-форму настройки (в тестах интересует бизнес-логика, а не QR).

    При confirmed=False не создаётся подтверждённых устройств вовсе —
    так проверяется состояние «2FA ещё не настроена».
    """
    device = TOTPDevice.objects.create(
        user=user,
        name="Аутентификатор",
        confirmed=confirmed,
    )
    if confirmed:
        static, _ = StaticDevice.objects.get_or_create(
            user=user, name="Резервные коды", defaults={"confirmed": True}
        )
        static.confirmed = True
        static.save(update_fields=["confirmed"])
        StaticToken.objects.bulk_create(
            [
                StaticToken(token=StaticToken.random_token(), device=static)
                for _ in range(BACKUP_CODES_COUNT)
            ]
        )
    return device


def _totp(device, timestamp=None):
    """Экземпляр oath.TOTP с параметрами устройства."""
    totp = oath.TOTP(device.bin_key, step=device.step, t0=device.t0, digits=device.digits)
    if timestamp is not None:
        totp.time = timestamp
    return totp


def current_totp_token(device):
    """Действующий шестизначный код устройства.

    Ключ хранится в hex, а oath.TOTP ждёт бинарный — берём device.bin_key,
    ровно как это делает сам TOTPDevice.verify_token. django-otp возвращает
    код без ведущих нулей, поэтому дополняем до device.digits: так код
    выглядит так же, как в приложении-аутентификаторе.
    """
    return str(_totp(device).token()).zfill(device.digits)


def next_totp_token(device):
    """Код следующего временного шага.

    TOTPDevice.verify_token отклоняет коды с шагом <= last_t (защита от
    повторного использования одного и того же кода), поэтому в тестах,
    где один и тот же код уже вводился, нужен «следующий» код.
    """
    return str(_totp(device, time.time() + device.step).token()).zfill(device.digits)


def pass_two_factor(client, user):
    """Войти и подтвердить второй фактор так, как это делает браузер:
    force_login + POST кода на accounts:otp_verify.

    Возвращает устройство, по которому был введён код.
    """
    client.force_login(user)
    device = TOTPDevice.objects.filter(user=user, confirmed=True).first()
    if device is None:
        raise AssertionError("У пользователя нет подтверждённого TOTP-устройства")
    response = client.post(
        reverse("accounts:otp_verify"),
        {"token": current_totp_token(device)},
    )
    if response.status_code != 302:
        raise AssertionError(f"Второй фактор не подтвердился: HTTP {response.status_code}")
    return device


class TwoFactorAdminTestMixin:
    """Миксин для тестов административной части.

    AdminTwoFactorEnforcementMiddleware закрывает /admin/ и административные
    представления, пока администратор не подтвердил вход кодом. Бизнес-тесты
    админки не должны повторять эту форму, поэтому миксин подменяет
    client.force_login: устройство выдаётся, а код вводится автоматически.
    Тесты самой 2FA этот миксин не используют.

    Подмена сделана в _pre_setup, а не в setUp: Django создаёт клиент
    классовым присваиванием cls.client = cls.client_class(), а многие
    тест-классы переопределяют setUp без super().setUp().
    """

    @classmethod
    def _pre_setup(cls):
        super()._pre_setup()
        cls.client = wrap_force_login(cls.client)


def mark_two_factor_verified(client, user):
    """Записать подтверждённое устройство в сессию тестового клиента.

    Так же поступает django_otp.login(), но без записи в AuditLog: бизнес-тесты
    админки не должны получать побочный «otp.verify» в журнале аудита.
    """
    device = TOTPDevice.objects.filter(user=user, confirmed=True).first()
    if device is None:
        return None
    session = client.session
    session[DEVICE_ID_SESSION_KEY] = device.persistent_id
    session.save()
    return device


def needs_two_factor(user):
    """2FA в проекте обязателен только для администраторов."""
    return bool(getattr(user, "is_superuser", False) or getattr(user, "is_admin_role", False))


def wrap_force_login(client):
    """Оборачивает force_login тестового клиента: администратору выдаётся
    устройство и фактор сразу отмечается подтверждённым, чтобы админка была
    доступна. Обычные пользователи логинятся как обычно."""
    original_force_login = client.force_login

    def force_login_with_second_factor(user, *args, **kwargs):
        if not needs_two_factor(user):
            return original_force_login(user, *args, **kwargs)
        if not TOTPDevice.objects.filter(user=user, confirmed=True).exists():
            grant_two_factor(user)
        original_force_login(user, *args, **kwargs)
        mark_two_factor_verified(client, user)

    client.force_login = force_login_with_second_factor
    return client
