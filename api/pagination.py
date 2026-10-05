"""
api/pagination.py

Пагинация API совпадает с веб-сайтом: те же допустимые размеры страницы
(10/20/50) из core.views.PageSizeMixin, но заданы стандартными полями DRF,
поэтому работают и ?page_size=, и проверка max_page_size.
"""

from rest_framework.pagination import PageNumberPagination

from core.views import PageSizeMixin


class ApiPagination(PageNumberPagination):
    page_size = PageSizeMixin.PAGE_SIZES[1]
    page_size_query_param = "page_size"
    max_page_size = max(PageSizeMixin.PAGE_SIZES)
    page_query_param = "page"
