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

from .models import BannedContact, SellerProfile, User

PHONE_TAKEN_MSG = "Пользователь с таким номером телефона уже зарегистрирован."


class LoginForm(AuthenticationForm):
    username = forms.EmailField(
        label="Email",
        widget=forms.EmailInput(attrs={
            "class": "form-control",
            "placeholder": "you@example.com",
            "autofocus": True,
        }),
    )
    password = forms.CharField(
        label="Пароль",
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
    )

    def clean(self):
        email = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")

        if email and password:
            user_obj = User.objects.filter(email__iexact=email).first()
            if user_obj is None:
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
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "+375ХХХХХХХХХ",
        }),
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email", "phone")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            field.widget.attrs["class"] = "form-control"

    def clean_email(self):
        email = self.cleaned_data["email"]
        if BannedContact.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                "Регистрация с этим email заблокирована администрацией."
            )
        return email

    def clean_phone(self):
        phone = self.cleaned_data.get("phone")
        if phone:
            if User.objects.filter(phone=phone).exists():
                raise forms.ValidationError(PHONE_TAKEN_MSG)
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
            "phone": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "+375ХХХХХХХХХ",
            }),
        }

    def clean_email(self):
        email = self.cleaned_data.get("email")
        if email:
            qs = User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError("Пользователь с таким email уже зарегистрирован.")
        return email

    def clean_phone(self):
        phone = self.cleaned_data.get("phone")
        if phone:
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
        widget=forms.EmailInput(attrs={
            "class": "form-control",
            "placeholder": "you@example.com",
            "autofocus": True,
        }),
    )


class StyledSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            field.widget.attrs["class"] = "form-control"
