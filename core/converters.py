"""
core/converters.py — конвертер числовых идентификаторов в адресах.

Стандартный <int:pk> принимает строку любой длины. Число из 25 цифр не
помещается в поле БД (MySQL BIGINT), и запрос с таким id мог закончиться
ошибкой 500 вместо честной 404. Конвертер ограничивает номер 18 цифрами:
всё, что длиннее, просто не совпадает с маршрутом.
"""


class LimitedIntConverter:
    regex = r"[0-9]{1,18}"

    def to_python(self, value):
        return int(value)

    def to_url(self, value):
        return str(value)
