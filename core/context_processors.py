"""
core/context_processors.py

Добавляет unread_notifications_count и формы аутентификации в контекст
шаблонов. Формы нужны только для модального окна входа/регистрации,
которое base.html показывает анонимным посетителям.
"""


def notifications(request):
    if request.user.is_authenticated:
        return {
            "unread_notifications_count": request.user.notifications.filter(is_read=False).count()
        }
    return {"unread_notifications_count": 0}


def auth_forms(request):
    """Формы входа/регистрации — только для неавторизованных пользователей."""
    if request.user.is_authenticated:
        return {}
    from accounts.forms import LoginForm, RegistrationForm

    return {
        "login_form": LoginForm(),
        "register_form": RegistrationForm(),
    }
