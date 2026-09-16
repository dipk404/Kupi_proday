"""
core/context_processors.py

Добавляет unread_notifications_count и формы аутентификации в контекст
всех шаблонов (для модального окна входа/регистрации в base.html).
"""


def notifications(request):
    if request.user.is_authenticated:
        return {
            "unread_notifications_count": request.user.notifications.filter(is_read=False).count()
        }
    return {"unread_notifications_count": 0}


def auth_forms(request):
    from accounts.forms import LoginForm, RegistrationForm
    return {
        "login_form": LoginForm(),
        "register_form": RegistrationForm(),
    }
