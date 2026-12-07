"""
api/pagination.py

Пагинация API совпадает с веб-сайтом: те же допустимые размеры страницы
(10/20/50) из core.views.PageSizeMixin. Неверное значение размера страницы —
понятная ошибка 400 в формате проекта, а не молчаливая подмена.
"""

from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.pagination import PageNumberPagination

from core.params import parse_int
from core.views import PageSizeMixin


class ApiPagination(PageNumberPagination):
    page_size = PageSizeMixin.PAGE_SIZES[1]
    page_size_query_param = "page_size"
    max_page_size = max(PageSizeMixin.PAGE_SIZES)
    page_query_param = "page"

    def get_page_size(self, request):
        raw = request.query_params.get(self.page_size_query_param)
        if raw not in (None, ""):
            size = parse_int(raw, None, minimum=1, maximum=max(PageSizeMixin.PAGE_SIZES))
            if size not in PageSizeMixin.PAGE_SIZES:
                raise ValidationError({"page_size": PageSizeMixin.PAGE_SIZE_ERROR})
        return super().get_page_size(request)

    def get_page_number(self, request, paginator):
        """Номер страницы без прямого int() по строке любой длины."""
        raw = request.query_params.get(self.page_query_param)
        if raw in (None, ""):
            return 1
        if raw in self.last_page_strings:
            return paginator.num_pages
        number = parse_int(raw, None, minimum=1)
        if number is None:
            raise NotFound(
                self.invalid_page_message.format(
                    page_number=raw,
                    message="Некорректный номер страницы",
                )
            )
        return number

    def paginate_queryset(self, queryset, request, view=None):
        try:
            return super().paginate_queryset(queryset, request, view)
        except NotFound as exc:
            raise ValidationError(
                {"page": "Некорректный номер страницы. Показана первая страница"}
            ) from exc
