"""
core/context_processors.py

Добавляет unread_notifications_count в контекст всех шаблонов, чтобы
показывать счётчик непрочитанных уведомлений в навигации (base.html)
без дублирования запроса в каждом view.
"""


def notifications(request):
    if request.user.is_authenticated:
        return {
            "unread_notifications_count": request.user.notifications.filter(is_read=False).count()
        }
    return {"unread_notifications_count": 0}
