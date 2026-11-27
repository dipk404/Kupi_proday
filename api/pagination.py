"""
api/pagination.py

Пагинация API совпадает с веб-сайтом: те же допустимые размеры страницы
(10/20/50) из core.views.PageSizeMixin. Неверное значение размера страницы —
понятная ошибка 400 в формате проекта, а не молчаливая подмена.
"""

from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.pagination import PageNumberPagination

from core.views import PageSizeMixin


class ApiPagination(PageNumberPagination):
    page_size = PageSizeMixin.PAGE_SIZES[1]
    page_size_query_param = "page_size"
    max_page_size = max(PageSizeMixin.PAGE_SIZES)
    page_query_param = "page"

    def get_page_size(self, request):
        raw = request.query_params.get(self.page_size_query_param)
        if raw not in (None, ""):
            try:
                size = int(raw)
            except (TypeError, ValueError):
                size = None
            if size not in PageSizeMixin.PAGE_SIZES:
                raise ValidationError({"page_size": PageSizeMixin.PAGE_SIZE_ERROR})
        return super().get_page_size(request)

    def paginate_queryset(self, queryset, request, view=None):
        try:
            return super().paginate_queryset(queryset, request, view)
        except NotFound as exc:
            raise ValidationError(
                {"page": "Некорректный номер страницы. Показана первая страница"}
            ) from exc
