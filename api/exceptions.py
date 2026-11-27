"""
api/exceptions.py

Единый формат ошибок API. DRF по умолчанию отдаёт разные тела для разных
кодов (например, {"detail": ...} для 403 и {"email": [...]} для 400),
из-за чего клиенту неудобно разбирать ответы. Здесь все ошибки
приводятся к одному виду с ключом "detail" и списком "errors" для полей
формы; HTTP-коды при этом не меняются.
"""

from rest_framework.views import exception_handler


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None

    data = response.data
    if isinstance(data, dict) and set(data) == {"detail"}:
        # Уже в нужном виде.
        return response

    detail = getattr(exc, "detail", None)
    if isinstance(data, dict):
        # DRF допускает и строку, и список как значение ошибки поля. Строку
        # нельзя перебирать напрямую: она превратится в список отдельных
        # символов вместо одного понятного сообщения.
        errors = {
            key: [str(item) for item in (value if isinstance(value, (list, tuple)) else [value])]
            for key, value in data.items()
        }
        message = "Проверьте правильность заполнения полей."
    else:
        errors = None
        message = str(detail) if detail is not None else "Запрос не выполнен."

    response.data = {"detail": message, "errors": errors}
    return response
