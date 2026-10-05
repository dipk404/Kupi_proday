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
    PasswordResetForm,
    SetPasswordForm,
    UserCreationForm,
)

from .captcha import TurnstileField, captcha_enabled, verify_turnstile
from .models import BannedContact, SellerProfile, User

PHONE_TAKEN_MSG = "Пользователь с таким номером телефона уже зарегистрирован."


class LoginForm(AuthenticationForm):
    error_messages = {
        "invalid_login": "Введите корректный email и пароль. Оба поля чувствительны к регистру.",
        "inactive": "Этот аккаунт неактивен.",
    }

    username = forms.EmailField(
        label="Email",
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "you@example.com",
                "autofocus": True,
            }
        ),
    )
    password = forms.CharField(
        label="Пароль",
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
    )

    def confirm_login_allowed(self, user):
        # Заблокированному администрацией или не подтвердившему email
        # пользователю вход запрещён — сообщение не раскрывает причину.
        if user.is_blocked or not user.email_confirmed:
            raise forms.ValidationError(
                self.error_messages["invalid_login"],
                code="invalid_login",
                params={"username": self.username_field.verbose_name},
            )
        super().confirm_login_allowed(user)

    def clean(self):
        email = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")

        if email and password:
            user_obj = User.objects.filter(email__iexact=email).first()
            if user_obj is None:
                # Выполняем фиктивное хеширование, чтобы время ответа
                # не раскрывало существование аккаунта.
                User().set_password(password)
                raise self.get_invalid_login_error()

            self.user_cache = authenticate(
                self.request, username=user_obj.username, password=password
            )
            if self.user_cache is None:
                raise self.get_invalid_login_error()
            else:
                self.confirm_login_allowed(self.user_cache)

        return self.cleaned_data


class RegistrationForm(UserCreationForm):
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
        email = self.cleaned_data["email"]
        if BannedContact.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("Регистрация с этим email заблокирована администрацией.")
        return email

    def clean_phone(self):
        phone = self.cleaned_data.get("phone")
        if phone:
            if BannedContact.objects.filter(phone=phone).exists():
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


class UserProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ("first_name", "email", "phone")
        labels = {"first_name": "Имя", "email": "Email", "phone": "Контактный телефон"}
        help_texts = {"first_name": "Обязательно для размещения объявлений и запросов."}
        widgets = {
            "first_name": forms.TextInput(attrs={"class": "form-control"}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "phone": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "+375ХХХХХХХХХ",
                }
            ),
        }

    def clean_email(self):
        email = self.cleaned_data.get("email")
        if email:
            if BannedContact.objects.filter(email__iexact=email).exists():
                raise forms.ValidationError(
                    "Регистрация с этим email заблокирована администрацией."
                )
            qs = User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError("Пользователь с таким email уже зарегистрирован.")
        return email

    def clean_phone(self):
        phone = self.cleaned_data.get("phone")
        if phone:
            if BannedContact.objects.filter(phone=phone).exists():
                raise forms.ValidationError(
                    "Регистрация с этим номером телефона заблокирована администрацией."
                )
            qs = User.objects.filter(phone=phone).exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError(PHONE_TAKEN_MSG)
        return phone


class SellerProfileForm(forms.ModelForm):
    class Meta:
        model = SellerProfile
        fields = ("company",)
        labels = {"company": "Компания"}
        widgets = {"company": forms.TextInput(attrs={"class": "form-control"})}


class StyledPasswordResetForm(PasswordResetForm):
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
        from django.contrib.auth.tokens import default_token_generator
        from django.urls import reverse
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode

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


class StyledSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"


class TOTPSetupForm(forms.Form):
    """Подтверждение нового TOTP-устройства шестизначным кодом."""

    token = forms.CharField(
        label="Код из приложения",
        max_length=6,
        min_length=6,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "inputmode": "numeric",
                "autocomplete": "one-time-code",
                "autofocus": True,
                "placeholder": "123456",
            }
        ),
        help_text="Введите код, который показывает приложение-аутентификатор.",
    )


class TOTPVerifyForm(forms.Form):
    """Второй фактор при входе: код TOTP либо один из резервных кодов."""

    token = forms.CharField(
        label="Код подтверждения",
        max_length=16,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "autocomplete": "one-time-code",
                "autofocus": True,
                "placeholder": "6 цифр или резервный код",
            }
        ),
        help_text="Введите код из приложения-аутентификатора или один из резервных кодов.",
    )


class TOTPDisableForm(forms.Form):
    """Отключение 2FA требует пароль от аккаунта и подтверждение кодом."""

    password = forms.CharField(
        label="Текущий пароль",
        widget=forms.PasswordInput(attrs={"class": "form-control", "autofocus": True}),
    )
    token = forms.CharField(
        label="Код из приложения",
        max_length=16,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "6 цифр или резервный код"}
        ),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields[
            "token"
        ].help_text = "Введите код из приложения-аутентификатора или один из резервных кодов."

    def clean_password(self):
        password = self.cleaned_data["password"]
        if self.user is None or not self.user.check_password(password):
            raise forms.ValidationError("Неверный пароль.")
        return password
