"""
core/forms.py — общие миксины форм.

TempImageFormMixin решает проблему поля input type="file": браузер не даёт
заполнить его после ошибки валидации. Корректно загруженное фото сохраняется
во временном хранилище, а пользователь получает токен вместо файла.
"""

import os
import re
import time
import uuid

from django import forms
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.validators import (
    DecimalValidator,
    MaxLengthValidator,
    MaxValueValidator,
    MinLengthValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db.models.fields.files import FieldFile
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from .choices import PAYMENT_CHECKBOX_CHOICES, join_payment, split_payment
from .limits import (
    NUMERIC_INPUT_MAX_LENGTH,
    SEARCH_MAX_LENGTH,
    SEARCH_MAX_WORDS,
    SEARCH_MIN_LENGTH,
    build_error_messages,
    number_invalid_message,
    other_filters_filled,
)
from .normalize import normalize_decimal_text, normalize_phone
from .search import SEARCH_MEANINGLESS_MESSAGE, validate_search_query
from .validators import validate_plain_text

PENDING_SESSION_KEY = "pending_uploads"
TEMP_DIR = "tmp_uploads"
STALE_AFTER_SECONDS = 24 * 60 * 60

TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
TEMP_PATH_RE = re.compile(r"^tmp_uploads/[0-9a-f]{32}\.(jpg|jpeg|png|webp)$")

CONTENT_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
}


_NAME_SYMBOLS = {" ", "-", "'", "’", ".", ",", "(", ")", "%", "«", "»", '"'}

# Ошибки, которые Django добавляет через add_error() вне валидаторов поля.
_PASSWORD_ERROR_MESSAGES = {
    "password_too_short": "Пароль слишком короткий: минимум %(min_length)s символов",
    "password_too_common": "Пароль слишком простой, выберите другой",
    "password_entirely_numeric": "Пароль не может состоять только из цифр",
    "password_too_similar": "Пароль слишком похож на логин или email",
    "password_mismatch": "Пароли не совпадают",
}


def _replace_validator(field, validator_class, limit, message):
    """Меняет предел у существующего валидатора или добавляет новый."""
    for validator in field.validators:
        if isinstance(validator, validator_class):
            validator.limit_value = limit
            validator.message = message
            return
    field.validators.append(validator_class(limit, message=message))


def validate_name_symbols(value, label="Название"):
    """Запрещает цифры и символы вне разрешённого набора в названии/имени."""
    text = str(value or "")
    digits = list(dict.fromkeys(char for char in text if char.isdigit()))
    if digits:
        raise ValidationError(
            f"В поле «{label}» нельзя использовать цифры (найдены: {', '.join(digits)})"
        )
    for char in text:
        if char.isalpha() or char in _NAME_SYMBOLS:
            continue
        raise ValidationError(f"В поле «{label}» недопустим символ «{char}»")
    return value


class PaymentCheckboxSelectMultiple(forms.CheckboxSelectMultiple):
    """Два флажка в одну строку, без списка и без inline-стилей."""

    def render(self, name, value, attrs=None, renderer=None):
        # Форма рендерится в Python: штатный виджет ищет шаблон только в
        # встроенных шаблонах Django и в templates/ приложений, а общий
        # каталог templates/ проекта им не читается.
        context = self.get_context(name, value, attrs)
        items = []
        for _group, options, _index in context["widget"]["optgroups"]:
            for option in options:
                option_id = option["attrs"].get("id", "")
                checked = " checked" if option["selected"] else ""
                items.append(
                    format_html(
                        '<div class="form-check">'
                        '<input type="checkbox" class="form-check-input" name="{}" '
                        'value="{}" id="{}"{}>'
                        '<label class="form-check-label" for="{}">{}</label></div>',
                        option["name"],
                        option["value"],
                        option_id,
                        mark_safe(checked),
                        option_id,
                        option["label"],
                    )
                )
        return format_html(
            '<div class="d-flex flex-wrap gap-3">{}</div>', mark_safe("".join(items))
        )


class PaymentMethodField(forms.MultipleChoiceField):
    """Поле оплаты: из БД строка, в форме флажки, обратно каноническая строка."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("choices", PAYMENT_CHECKBOX_CHOICES)
        kwargs.setdefault("widget", PaymentCheckboxSelectMultiple())
        # Своя ошибка «выберите хотя бы один» вместо общей «Заполните поле».
        kwargs.setdefault("required", False)
        super().__init__(*args, **kwargs)

    def prepare_value(self, value):
        if isinstance(value, str):
            return split_payment(value)
        return value or []

    def clean(self, value):
        selected = super().clean(value)
        if not selected:
            raise ValidationError("Выберите хотя бы одну форму оплаты")
        return join_payment(selected)


class NormalizedDecimalField(forms.DecimalField):
    """Decimal-поле, принимающее «100 », «12 500,5», «.5» и «100.».

    Сначала строка приводится к обычной записи normalize_decimal_text(), затем
    работают стандартные проверки DecimalField (границы, max_digits, знаки
    после запятой), поэтому сообщение об ошибке содержит название поля.
    """

    def to_python(self, value):
        if isinstance(value, str) and value.strip():
            normalized = normalize_decimal_text(value)
            if normalized is None:
                raise ValidationError(
                    number_invalid_message(self.label or "число"), code="invalid"
                )
            value = normalized
        return super().to_python(value)


class NormalizedIntegerField(forms.IntegerField):
    """Целое поле с теми же допустимыми пробелами и разделителями тысяч."""

    def to_python(self, value):
        if isinstance(value, str) and value.strip():
            normalized = normalize_decimal_text(value)
            if normalized is None or "." in normalized:
                raise ValidationError(
                    number_invalid_message(self.label or "число"), code="invalid"
                )
            value = normalized
        return super().to_python(value)


class ProductSearchFilterMixin:
    """Общая проверка поля «Товар» в фильтрах списков объявлений и запросов.

    Пустой параметр без остальных фильтров даёт сообщение (как при нажатии
    «Найти»), а строка из пробелов или знаков — сообщение и пустой результат;
    осмысленный запрос возвращается нормализованным.
    """

    search_field = "product"

    def clean_product(self):
        if self.search_field not in self.data:
            return ""
        raw = self.data.get(self.search_field, "")
        raw_text = "" if raw is None else str(raw)
        clean, error = validate_search_query(
            raw_text,
            max_length=SEARCH_MAX_LENGTH,
            min_meaningful=SEARCH_MIN_LENGTH,
            max_words=SEARCH_MAX_WORDS,
        )
        if raw_text == "":
            if other_filters_filled(self.data):
                return ""
            raise ValidationError(error or SEARCH_MEANINGLESS_MESSAGE)
        if error:
            raise ValidationError(error)
        return clean


class RussianErrorMessagesMixin:
    """Единые русские сообщения и HTML-атрибуты для всех форм проекта.

    Набор ``field_limits`` задаёт границы, которые меньше границ моделей:
    модели не меняются, поэтому новые миграции не нужны. Ключи options:
    ``label``, ``min_length``, ``max_length``, ``min_value``, ``max_value``,
    ``email``, ``number``, ``file``, ``phone``, ``no_digits``.
    """

    field_limits = {}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            options = dict(self.field_limits.get(name, {}))
            label = options.get("label") or str(field.label or name)
            if options.get("phone"):
                options.setdefault("max_length", 16)
            for key in ("min_length", "max_length"):
                if key in options:
                    setattr(field, key, options[key])
            for key, validator_class in (
                ("min_length", MinLengthValidator),
                ("max_length", MaxLengthValidator),
                ("min_value", MinValueValidator),
                ("max_value", MaxValueValidator),
            ):
                if key not in options:
                    continue
                message_key = key
                _replace_validator(
                    field,
                    validator_class,
                    options[key],
                    build_error_messages(label, **{message_key: options[key]})[message_key],
                )
            flags = {
                "email": options.get("email", isinstance(field, forms.EmailField)),
                "number": options.get(
                    "number",
                    isinstance(field, (forms.DecimalField, forms.FloatField, forms.IntegerField)),
                ),
                "file": options.get("file", isinstance(field, forms.FileField)),
            }
            messages = build_error_messages(label, **flags)
            field.error_messages.update(messages)
            for validator in field.validators:
                self._localize_validator(validator, field, label)
            if options.get("no_digits"):
                field.validators.append(
                    lambda value, label=label: validate_name_symbols(value, label)
                )
            if options.get("regex"):
                # Валидатор модели (например, UnicodeUsernameValidator)
                # заменяется: Логин намеренно ограничен латиницей.
                field.validators = [
                    validator
                    for validator in field.validators
                    if not isinstance(validator, RegexValidator)
                ]
                field.validators.append(self._regex_validator(options, label))
            if options.get("phone"):
                self._prepare_phone_field(field, label)
            if options.get("range"):
                self._apply_range(field, options, label)
            if options.get("plain_text"):
                self._prepare_plain_text(field, options, label)
            if isinstance(field, (forms.DecimalField, forms.FloatField, forms.IntegerField)):
                self._prepare_numeric_length(field, label)
            self._set_widget_attrs(field, options)

    @staticmethod
    def _apply_range(field, options, label):
        """Границы фильтра с одним понятным сообщением «от … до …»."""
        minimum, maximum = options["range"]
        minimum_text = f"{minimum:,}".replace(",", " ")
        maximum_text = f"{maximum:,}".replace(",", " ")
        message = options.get("range_message") or (
            f"Значение в поле «{label}» должно быть от {minimum_text} до {maximum_text}"
        )
        _replace_validator(field, MinValueValidator, minimum, message)
        _replace_validator(field, MaxValueValidator, maximum, message)
        field.min_value = minimum
        field.max_value = maximum

    @staticmethod
    def _prepare_plain_text(field, options, label):
        """Нормализует текст и отклоняет HTML-теги до остальных проверок."""
        multiline = bool(options.get("multiline"))
        original_clean = field.clean

        def clean(value):
            normalized = validate_plain_text(value, label, multiline=multiline)
            return original_clean(normalized)

        field.clean = clean

    @staticmethod
    def _prepare_numeric_length(field, label):
        """Привести строку числа к обычной записи до стандартной проверки поля.

        Так «100 », «12 500,5» и «.5» принимаются одинаково во всех формах,
        а научная запись, единицы измерения и слишком длинный ввод отклоняются
        с понятным сообщением.
        """
        original_clean = field.clean

        def clean(value):
            if isinstance(value, str) and value.strip():
                normalized = normalize_decimal_text(value)
                if normalized is None:
                    raise ValidationError(number_invalid_message(label))
                value = normalized
            return original_clean(value)

        field.clean = clean

    @staticmethod
    def _regex_validator(options, label):
        pattern = re.compile(rf"\A(?:{options['regex']})\Z")
        message = options.get("pattern_message", f"В поле «{label}» есть недопустимые символы")
        # Код, отличный от "invalid": иначе Field.run_validators подменит
        # сообщение общим «Проверьте значение поля» из error_messages.
        return RegexValidator(pattern, message=message, code="invalid_symbols")

    def add_error(self, field, error):
        """Переводит ошибки паролей и несовпадения пар, приходящие из Django."""
        if isinstance(error, ValidationError) and not getattr(error, "error_dict", None):
            label = str(self.fields[field].label) if field in self.fields else str(field)
            messages = []
            for item in error.error_list:
                template = _PASSWORD_ERROR_MESSAGES.get(item.code)
                if template:
                    params = getattr(item, "params", None) or {}
                    text = template % params
                    messages.append(f"В поле «{label}»: {text}")
                else:
                    messages.extend(item.messages)
            error = ValidationError(messages)
        super().add_error(field, error)

    def _localize_validator(self, validator, field, label):
        if isinstance(validator, DecimalValidator):
            validator.messages = dict(validator.messages)
            validator.messages.update(
                {
                    "invalid": f"В поле «{label}» введите число без единиц измерения, например 12,5",
                    "max_digits": f"Слишком большое число в поле «{label}»",
                    "max_decimal_places": (
                        f"В поле «{label}» не более %(max)s знаков после запятой"
                    ),
                    "max_whole_digits": f"Слишком большое число в поле «{label}»",
                }
            )
            return
        for validator_class, key in (
            (MinLengthValidator, "min_length"),
            (MaxLengthValidator, "max_length"),
            (MinValueValidator, "min_value"),
            (MaxValueValidator, "max_value"),
        ):
            if isinstance(validator, validator_class):
                validator.message = field.error_messages[key]
                return

    def _prepare_phone_field(self, field, label):
        # RegexValidator модели не принимает пробелы и скобки; канонизацию
        # делает normalize_phone(), поэтому модельный валидатор здесь не нужен.
        field.validators = [v for v in field.validators if not isinstance(v, RegexValidator)]
        field.widget.attrs.update(
            {
                "type": "tel",
                "inputmode": "tel",
                "maxlength": "16",
                "placeholder": "+375291234567",
                "data-phone": "true",
            }
        )

    def _set_widget_attrs(self, field, options):
        attrs = field.widget.attrs
        # Значения из core/limits.py важнее атрибутов, Django поставил от
        # модели: лимиты намеренно уже границ модели.
        if getattr(field, "max_length", None) is not None:
            attrs["maxlength"] = field.max_length
        if getattr(field, "min_length", None) is not None:
            attrs["minlength"] = field.min_length
        if options.get("pattern"):
            attrs.setdefault("pattern", options["pattern"])
        if options.get("no_digits"):
            attrs.setdefault("data-no-digits", "true")
            attrs.setdefault("pattern", "[^0-9]*")
        if isinstance(field, (forms.DecimalField, forms.FloatField, forms.IntegerField)):
            self._set_numeric_widget_attrs(field, attrs)

    @staticmethod
    def _validator_limit(field, validator_class):
        for validator in field.validators:
            if isinstance(validator, validator_class):
                return getattr(validator, "limit_value", None)
        return None

    def _set_numeric_widget_attrs(self, field, attrs):
        """Числовое поле — обычный текст: type="number" не принимает пробелы."""
        if isinstance(field.widget, forms.NumberInput):
            field.widget = forms.TextInput(attrs=dict(field.widget.attrs))
        attrs = field.widget.attrs
        attrs["type"] = "text"
        attrs["inputmode"] = "decimal"
        attrs["autocomplete"] = "off"
        attrs["maxlength"] = NUMERIC_INPUT_MAX_LENGTH
        attrs.pop("step", None)
        attrs.pop("min", None)
        attrs.pop("max", None)
        attrs.setdefault("data-numeric", "true")

    def clean_phone(self):
        return normalize_phone(self.cleaned_data.get("phone"))


class TempImageFormMixin:
    """Сохраняет загруженное фото, если форма не прошла проверку в другом поле.

    Форма получает ``request`` через get_form_kwargs() представлений. Токен
    живёт только в сессии пользователя: путь от клиента не принимается,
    а имя файла проверяется регулярным выражением перед чтением из storage.
    """

    def __init__(self, *args, request=None, **kwargs):
        self.request = request
        self.pending_image_name = ""
        self._pending_token = ""
        self._temp_upload_done = False

        data = kwargs.get("data")
        files = kwargs.get("files")
        if request is not None and data is not None:
            self._cleanup_stale_uploads()
            token = str(data.get("image_token") or "").strip()
            if TOKEN_RE.fullmatch(token) and not self._has_new_image(files):
                path = self._path_for_token(token)
                if path and TEMP_PATH_RE.fullmatch(path) and default_storage.exists(path):
                    files = dict(files or {})
                    files["image"] = self._upload_from_storage(path)
                    kwargs["files"] = files
                    self._pending_token = token
                    self.pending_image_name = os.path.basename(path)

        super().__init__(*args, **kwargs)
        # Поле объявляется здесь, а не на уровне класса: миксин не является
        # наследником Form, поэтому метакласс не собрал бы его как declared field.
        self.fields["image_token"] = forms.CharField(required=False, widget=forms.HiddenInput())
        if self.request is not None:
            self.fields["image"].error_messages["required"] = "Фото обязательно"

    def is_valid(self):
        valid = super().is_valid()
        if not valid and self.is_bound and not self._temp_upload_done:
            self._store_valid_image()
        return valid

    def save(self, commit=True):
        instance = super().save(commit=commit)
        self._remove_session_uploads()
        return instance

    def _has_new_image(self, files):
        uploaded = files.get("image") if files else None
        return bool(uploaded and getattr(uploaded, "name", "") and getattr(uploaded, "size", 0))

    def _session(self):
        return getattr(self.request, "session", None)

    def _pending_uploads(self, session):
        pending = session.get(PENDING_SESSION_KEY)
        return dict(pending) if isinstance(pending, dict) else {}

    def _write_pending(self, session, pending):
        if pending:
            session[PENDING_SESSION_KEY] = pending
        else:
            session.pop(PENDING_SESSION_KEY, None)

    def _path_for_token(self, token):
        session = self._session()
        if session is None or not TOKEN_RE.fullmatch(token):
            return ""
        path = self._pending_uploads(session).get(token, "")
        if not isinstance(path, str) or not TEMP_PATH_RE.fullmatch(path):
            return ""
        return path

    def _extension_for(self, uploaded):
        content_type = getattr(uploaded, "content_type", "") or ""
        if content_type.startswith("image/"):
            subtype = content_type.split("/", 1)[1].lower()
            if subtype in CONTENT_TYPES:
                return subtype
        name = getattr(uploaded, "name", "") or ""
        extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        return extension if extension in CONTENT_TYPES else "png"

    def _upload_from_storage(self, path):
        with default_storage.open(path, "rb") as stored:
            content = stored.read()
        extension = path.rsplit(".", 1)[-1]
        return SimpleUploadedFile(
            os.path.basename(path),
            content,
            content_type=CONTENT_TYPES.get(extension, "application/octet-stream"),
        )

    def _set_bound_token(self, token):
        data = self.data.copy()
        data["image_token"] = token
        self.data = data
        self.initial["image_token"] = token

    def _store_valid_image(self):
        if self._pending_token:
            self._set_bound_token(self._pending_token)
            return
        uploaded = self.cleaned_data.get("image")
        if not uploaded or isinstance(uploaded, FieldFile) or self.errors.get("image"):
            return
        session = self._session()
        if session is None:
            return

        # Новый файл заменяет предыдущий временный загрузки этой формы.
        self._remove_session_uploads()
        token = uuid.uuid4().hex
        extension = self._extension_for(uploaded)
        path = f"{TEMP_DIR}/{token}.{extension}"
        uploaded.seek(0)
        saved_path = default_storage.save(path, ContentFile(uploaded.read()))
        if not TEMP_PATH_RE.fullmatch(saved_path):
            default_storage.delete(saved_path)
            return

        pending = self._pending_uploads(session)
        pending[token] = saved_path
        self._write_pending(session, pending)
        self._pending_token = token
        self.pending_image_name = getattr(uploaded, "name", "") or os.path.basename(saved_path)
        self._set_bound_token(token)
        self._temp_upload_done = True

    def _is_stale(self, path, cutoff):
        try:
            modified = default_storage.get_modified_time(path)
        except (OSError, ValueError, NotImplementedError):
            return False
        return modified.timestamp() < cutoff

    def _cleanup_stale_uploads(self):
        session = self._session()
        if session is None:
            return
        pending = self._pending_uploads(session)
        cutoff = time.time() - STALE_AFTER_SECONDS
        changed = False
        for token, path in list(pending.items()):
            if not isinstance(path, str) or not TEMP_PATH_RE.fullmatch(path):
                pending.pop(token, None)
                changed = True
                continue
            if not default_storage.exists(path) or self._is_stale(path, cutoff):
                default_storage.delete(path)
                pending.pop(token, None)
                changed = True
        if changed:
            self._write_pending(session, pending)

        try:
            _, names = default_storage.listdir(TEMP_DIR)
        except (OSError, NotImplementedError):
            return
        for name in names:
            path = f"{TEMP_DIR}/{name}"
            if TEMP_PATH_RE.fullmatch(path) and self._is_stale(path, cutoff):
                default_storage.delete(path)

    def _remove_session_uploads(self):
        session = self._session()
        if session is None:
            return
        pending = self._pending_uploads(session)
        for path in pending.values():
            if isinstance(path, str) and TEMP_PATH_RE.fullmatch(path):
                default_storage.delete(path)
        session.pop(PENDING_SESSION_KEY, None)
