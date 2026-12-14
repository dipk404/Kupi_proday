"""
accounts/forms.py

RegistrationForm  — реализует сценарий «регистрация» для Продавца и
                     Покупателя (из ТЗ ЛР2-3: «регистрация и
                     аутентификация» для обеих ролей). Публичная
                     регистрация Администратора не предусмотрена из
                     соображений безопасности — учётные записи
                     администраторов создаются через `createsuperuser`
                     или существующим администратором в admin-панели.

UserProfileForm / SellerProfileForm
                  — реализуют метод «редактироватьПрофиль()» из
                     диаграммы классов (ЛР16).
"""

from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordChangeForm,
    PasswordResetForm,
    SetPasswordForm,
    UserCreationForm,
)
from django.contrib.auth.tokens import default_token_generator
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core.forms import RussianErrorMessagesMixin
from core.limits import (
    COMPANY_MAX,
    EMAIL_MAX,
    FIRST_NAME_MAX,
    FIRST_NAME_MIN,
    PASSWORD_MAX,
    USERNAME_MAX,
    USERNAME_MIN,
)
from core.normalize import normalize_email

from .captcha import TurnstileField, captcha_enabled, verify_turnstile
from .models import BannedContact, SellerProfile, User

PHONE_TAKEN_MSG = "Пользователь с таким номером телефона уже зарегистрирован."
EMAIL_NOT_CONFIRMED_MSG = (
    "E-mail ещё не подтверждён. Откройте письмо, отправленное при регистрации, "
    "и перейдите по ссылке. Если письма нет, зарегистрируйтесь заново или "
    "обратитесь к администратору"
)
ACCOUNT_BLOCKED_MSG = "Аккаунт заблокирован администрацией"
USERNAME_INSTEAD_OF_EMAIL_MSG = "Для входа используйте e-mail аккаунта, а не логин"


class LoginForm(RussianErrorMessagesMixin, AuthenticationForm):
    field_limits = {
        "username": {"label": "Email", "email": True, "max_length": EMAIL_MAX},
        "password": {"label": "Пароль", "max_length": PASSWORD_MAX},
    }

    error_messages = {
        "invalid_login": "Введите корректный email и пароль. Оба поля чувствительны к регистру.",
        "inactive": "Этот аккаунт неактивен.",
    }

    username = forms.EmailField(
        label="Email",
        help_text="Войти можно по e-mail, а не по логину",
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "you@example.com",
                "autofocus": True,
            }
        ),
    )
    # Пароль не обрезается: пробелы в пароле допустимы.
    password = forms.CharField(
        label="Пароль",
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
    )

    def confirm_login_allowed(self, user):
        # Пароль верный, но вход запрещён: называем безопасную причину,
        # не раскрывая существование аккаунта при неверных данных.
        if not user.is_active or not user.email_confirmed:
            raise forms.ValidationError(EMAIL_NOT_CONFIRMED_MSG, code="email_not_confirmed")
        if user.is_blocked:
            raise forms.ValidationError(ACCOUNT_BLOCKED_MSG, code="account_blocked")
        super().confirm_login_allowed(user)

    def _hint_username_instead_of_email(self, raw_username):
        """Подсказать про e-mail, если ввели существующий логин без «@»."""
        if "@" in raw_username:
            return False
        if not User.objects.filter(username__iexact=raw_username).exists():
            return False
        # Заменяем общую ошибку поля «Email» понятной подсказкой, не
        # показывая сам адрес аккаунта.
        self._errors.pop("username", None)
        self.add_error("username", forms.ValidationError(USERNAME_INSTEAD_OF_EMAIL_MSG))
        return True

    def clean(self):
        email = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")
        raw_username = str(self.data.get("username") or "").strip()

        if email and password:
            user_obj = User.objects.filter(email__iexact=email).first()
            if user_obj is None:
                # Выполняем фиктивное хеширование, чтобы время ответа
                # не раскрывало существование аккаунта.
                User().set_password(password)
                if self._hint_username_instead_of_email(raw_username):
                    return self.cleaned_data
                raise self.get_invalid_login_error()

            if not user_obj.check_password(password):
                # Неверный пароль — общий ответ, даже если аккаунт существует.
                raise self.get_invalid_login_error()

            # Пароль верный: теперь можно назвать безопасную причину запрета.
            if not user_obj.is_active or not user_obj.email_confirmed:
                raise forms.ValidationError(EMAIL_NOT_CONFIRMED_MSG, code="email_not_confirmed")
            if user_obj.is_blocked:
                raise forms.ValidationError(ACCOUNT_BLOCKED_MSG, code="account_blocked")

            self.user_cache = authenticate(
                self.request, username=user_obj.username, password=password
            )
            if self.user_cache is None:
                raise self.get_invalid_login_error()
            self.confirm_login_allowed(self.user_cache)
        elif raw_username and self._hint_username_instead_of_email(raw_username):
            return self.cleaned_data

        return self.cleaned_data


class RegistrationForm(RussianErrorMessagesMixin, UserCreationForm):
    field_limits = {
        "username": {
            "label": "Логин",
            "min_length": USERNAME_MIN,
            "max_length": USERNAME_MAX,
            "regex": r"[A-Za-z0-9.@+\-_]+",
            "pattern": r"[A-Za-z0-9.@+\-_]+",
            "pattern_message": (
                "В поле «Логин» допустимы только латинские буквы, цифры и @ . + - _"
            ),
        },
        "email": {"label": "Email", "email": True, "max_length": EMAIL_MAX},
        "phone": {"label": "Контактный телефон", "phone": True},
        "password1": {"label": "Пароль", "max_length": PASSWORD_MAX},
        "password2": {"label": "Подтверждение пароля", "max_length": PASSWORD_MAX},
    }

    email = forms.EmailField(required=True, label="Email")
    phone = forms.CharField(
        required=True,
        label="Контактный телефон",
        max_length=32,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "+375ХХХХХХХХХ",
            }
        ),
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email", "phone")

    def __init__(self, *args, **kwargs):
        self.request = kwargs.pop("request", None)
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"
        self.fields["email"].widget.attrs["placeholder"] = "you@example.com"
        self.fields["phone"].widget.attrs["placeholder"] = "+375291234567"
        # Капча Turnstile: поле нужно только при фактическом ответе сервера,
        # в DEBUG и тестах форма работает как раньше.
        if captcha_enabled():
            self.fields["captcha"] = TurnstileField()

    def clean_captcha(self):
        token = self.cleaned_data.get("captcha", "")
        if not verify_turnstile(token, self.request):
            raise forms.ValidationError("Подтвердите, что вы не робот.")
        return token

    def validate_unique(self):
        # Email/телефон проверяются отдельно во view, чтобы ответ для
        # существующего и нового аккаунта был одинаковым (без раскрытия).
        try:
            self.instance.validate_unique(exclude=["email", "phone"])
        except forms.ValidationError as e:
            self._update_errors(e)

    def clean_email(self):
        email = normalize_email(self.cleaned_data["email"])
        if BannedContact.objects.filter(email_normalized=email).exists():
            raise forms.ValidationError("Регистрация с этим email заблокирована администрацией.")
        return email

    def clean_phone(self):
        phone = super().clean_phone()
        if phone:
            if BannedContact.objects.filter(phone_normalized=phone).exists():
                raise forms.ValidationError(
                    "Регистрация с этим номером телефона заблокирована администрацией."
                )
        return phone

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data["email"]
        user.phone = self.cleaned_data["phone"]
        user.role = User.Role.USER
        user.is_active = False
        user.email_confirmed = False
        if commit:
            user.save()
        return user


class UserProfileForm(RussianErrorMessagesMixin, forms.ModelForm):
    field_limits = {
        "first_name": {
            "label": "Имя",
            "min_length": FIRST_NAME_MIN,
            "max_length": FIRST_NAME_MAX,
            "no_digits": True,
            "plain_text": True,
        },
        "email": {"label": "Email", "email": True, "max_length": EMAIL_MAX},
        "phone": {"label": "Контактный телефон", "phone": True},
    }

    class Meta:
        model = User
        fields = ("first_name", "email", "phone")
        labels = {"first_name": "Имя", "email": "Email", "phone": "Контактный телефон"}
        help_texts = {"first_name": "Обязательно для размещения объявлений и запросов."}
        widgets = {
            "first_name": forms.TextInput(
                attrs={"class": "form-control", "data-no-digits": "true"}
            ),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "phone": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "+375ХХХХХХХХХ",
                }
            ),
        }

    def clean_email(self):
        email = normalize_email(self.cleaned_data.get("email"))
        if email:
            if BannedContact.objects.filter(email_normalized=email).exists():
                raise forms.ValidationError(
                    "Регистрация с этим email заблокирована администрацией."
                )
            qs = User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError("Пользователь с таким email уже зарегистрирован.")
        return email

    def clean_phone(self):
        phone = super().clean_phone()
        if phone:
            if BannedContact.objects.filter(phone_normalized=phone).exists():
                raise forms.ValidationError(
                    "Регистрация с этим номером телефона заблокирована администрацией."
                )
            qs = User.objects.filter(phone=phone).exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError(PHONE_TAKEN_MSG)
        return phone


class SellerProfileForm(RussianErrorMessagesMixin, forms.ModelForm):
    field_limits = {"company": {"label": "Компания", "max_length": COMPANY_MAX, "plain_text": True}}

    class Meta:
        model = SellerProfile
        fields = ("company",)
        labels = {"company": "Компания"}
        widgets = {"company": forms.TextInput(attrs={"class": "form-control"})}


class StyledPasswordResetForm(RussianErrorMessagesMixin, PasswordResetForm):
    field_limits = {"email": {"label": "Email", "email": True, "max_length": EMAIL_MAX}}

    email = forms.EmailField(
        label="Email",
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "you@example.com",
                "autofocus": True,
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        self.request = kwargs.pop("request", None)
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        # Сброс пароля тоже защищён капчей: иначе бот перебирает email и
        # заваливает почту письмами.
        if captcha_enabled():
            self.fields["captcha"] = TurnstileField()

    def clean_captcha(self):
        token = self.cleaned_data.get("captcha", "")
        if not verify_turnstile(token, self.request):
            raise forms.ValidationError("Подтвердите, что вы не робот.")
        return token

    def save(self, request, **kwargs):
        """Собрать письмо так же, как Django, но отправку отдать в очередь.

        Штатный PasswordResetForm.save() пишет письмо сам и падает, если
        SMTP недоступен, — из-за этого форма сброса пароля переставала бы
        работать при временной проблеме с почтой.
        """
        from .tasks import send_password_reset

        email = self.cleaned_data["email"]
        reset_url = None
        for user in self.get_users(email):
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            reset_url = request.build_absolute_uri(
                reverse("accounts:password_reset_confirm", kwargs={"uidb64": uid, "token": token})
            )
            # По одной задаче на пользователя: get_users() может вернуть
            # несколько аккаунтов с одинаковым email.
            send_password_reset.delay(
                user_id=user.pk,
                reset_url=reset_url,
                token=token,
            )
        return reset_url


class StyledSetPasswordForm(RussianErrorMessagesMixin, SetPasswordForm):
    field_limits = {
        "new_password1": {"label": "Новый пароль", "max_length": PASSWORD_MAX},
        "new_password2": {"label": "Подтверждение пароля", "max_length": PASSWORD_MAX},
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"


class StyledPasswordChangeForm(RussianErrorMessagesMixin, PasswordChangeForm):
    field_limits = {
        "old_password": {"label": "Текущий пароль", "max_length": PASSWORD_MAX},
        "new_password1": {"label": "Новый пароль", "max_length": PASSWORD_MAX},
        "new_password2": {"label": "Подтверждение пароля", "max_length": PASSWORD_MAX},
    }
