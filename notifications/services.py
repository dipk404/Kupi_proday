"""
notifications/services.py — общие операции над уведомлениями.

notify_admins используется везде, где событие нужно сообщить всем
администраторам площадки (новое объявление/запрос на модерации, жалоба),
чтобы не повторять выборку администраторов и цикл создания в каждом
представлении.
"""

from accounts.models import User

from .models import Notification


def notify_admins(notif_type, text, **kwargs):
    """Создать по уведомлению каждому администратору и вернуть их число.

    Ноль в ответе означает, что администраторов в системе нет — вызывающий
    код может показать предупреждение. Через kwargs передаются связанные
    объекты уведомления (``ad=...``, ``buy_request=...``, ``match=...``).

    Уведомления создаются по одному: сигнал post_save (notifications.signals)
    ставит письмо в очередь на каждое новое уведомление, а bulk_create его
    бы пропустил.
    """
    admins = User.objects.filter(role=User.Role.ADMIN)
    count = 0
    for admin in admins:
        Notification.objects.create(user=admin, notif_type=notif_type, text=text, **kwargs)
        count += 1
    return count
