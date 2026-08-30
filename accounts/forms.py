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
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm

from .models import SellerProfile, User


class LoginForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs["class"] = "form-control"
        self.fields["username"].label = "Логин"
        self.fields["password"].widget.attrs["class"] = "form-control"
        self.fields["password"].label = "Пароль"

    def clean(self):
        username = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")

        if username and password:
            from .models import User
            try:
                user = User.objects.get(username=username)
                if not user.is_active:
                    raise forms.ValidationError(
                        "Подтвердите email перед входом",
                        code="inactive_user",
                    )
            except User.DoesNotExist:
                pass

        return super().clean()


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
    role = forms.ChoiceField(
        choices=[
            (User.Role.SELLER, User.Role.SELLER.label),
            (User.Role.BUYER, User.Role.BUYER.label),
        ],
        label="Я хочу зарегистрироваться как",
        widget=forms.RadioSelect,
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email", "phone", "role")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name == "role":
                field.widget.attrs["class"] = "form-check-input"
            else:
                field.widget.attrs["class"] = "form-control"

    def clean_email(self):
        email = self.cleaned_data["email"]
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("Пользователь с таким email уже зарегистрирован.")
        return email

    def clean_phone(self):
        phone = self.cleaned_data.get("phone")
        if phone and User.objects.filter(phone=phone).exists():
            raise forms.ValidationError(
                "Пользователь с таким номером телефона уже зарегистрирован."
            )
        return phone

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data["email"]
        user.phone = self.cleaned_data["phone"]
        user.role = self.cleaned_data["role"]
        if commit:
            user.save()  # сигнал post_save создаст нужный профиль автоматически
        return user


class UserProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ("email", "phone")
        labels = {"email": "Email", "phone": "Контактный телефон"}
        widgets = {
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "phone": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "+375ХХХХХХХХХ",
            }),
        }

    def clean_phone(self):
        phone = self.cleaned_data.get("phone")
        if phone:
            qs = User.objects.filter(phone=phone).exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError(
                    "Пользователь с таким номером телефона уже зарегистрирован."
                )
        return phone


class SellerProfileForm(forms.ModelForm):
    class Meta:
        model = SellerProfile
        fields = ("company",)
        labels = {"company": "Компания"}
        widgets = {"company": forms.TextInput(attrs={"class": "form-control"})}
