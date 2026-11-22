"""
core/context_processors.py

Добавляет unread_notifications_count, формы аутентификации и ссылки
«Мои предложения/Мои запросы» с учётом запомненной вкладки в контекст
шаблонов. Формы нужны только для модального окна входа/регистрации,
которое base.html показывает анонимным посетителям.
"""

from django.urls import reverse

from core.safety import is_my_list_path, safe_redirect_url

MY_LIST_LINKS = (
    ("my_ads_url", "ads", "ads:my_ads"),
    ("my_requests_url", "requests", "buyrequests:my_requests"),
)


def my_list_links(request):
    """Ссылки на «Мои» списки: из сессии, если путь валиден, иначе по умолчанию."""
    result = {}
    for context_name, section, url_name in MY_LIST_LINKS:
        fallback = reverse(url_name)
        stored = request.session.get(f"last_my_list:{section}")
        url = safe_redirect_url(stored, request, fallback) if stored else fallback
        result[context_name] = url if is_my_list_path(url, section) else fallback
    return result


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

    return {"login_form": LoginForm(), "register_form": RegistrationForm()}
