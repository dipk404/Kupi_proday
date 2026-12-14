import logging


class SkipHealthSuccessFilter(logging.Filter):
    """Фильтр журнала доступа: не выводит успешные health-check в лог django.server.

    Ошибки (4xx/5xx) по этому пути по-прежнему записываются в лог.
    """

    HEALTH_PATHS = ("/health", "/health/", "/healthz", "/healthz/")

    def filter(self, record):
        args = record.args
        if not isinstance(args, tuple) or len(args) < 3:
            return True
        path = str(args[0])
        status = args[2]
        if path in self.HEALTH_PATHS and str(status) == "200":
            return False
        return True
