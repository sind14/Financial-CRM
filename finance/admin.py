from typing import ClassVar

from django import forms
from django.contrib import admin
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm
from django.utils.translation import gettext_lazy as _

from finance.models import (
    Client,
    EmailConfirmation,
    Master,
    MonthlyExpense,
    Payment,
    PaymentService,
    Salon,
    SalonMember,
)
from finance.users import random_username

User = get_user_model()


class EmailAuthenticationForm(AdminAuthenticationForm):
    username = forms.EmailField(
        label=_("Email"),
        widget=forms.EmailInput(attrs={"autofocus": True, "autocomplete": "username"}),
    )
    error_messages: ClassVar = {
        **AdminAuthenticationForm.error_messages,
        "invalid_login": _("Wrong email or password, or no access to this page."),
    }


admin.site.login_form = EmailAuthenticationForm


class UniqueEmailMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "email" in self.fields:
            self.fields["email"].required = True

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if (
            User.objects.filter(email__iexact=email)
            .exclude(pk=self.instance.pk)
            .exists()
        ):
            raise forms.ValidationError(_("An account with this email already exists."))
        return email


class EmailUserCreationForm(UniqueEmailMixin, AdminUserCreationForm):
    class Meta:
        model = User
        fields = ("email",)

    def save(self, commit=True):
        self.instance.username = random_username()
        return super().save(commit)


class EmailUserChangeForm(UniqueEmailMixin, UserChangeForm):
    pass


admin.site.unregister(User)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    form = EmailUserChangeForm
    add_form = EmailUserCreationForm
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (_("Personal info"), {"fields": ("first_name", "last_name")}),
        *BaseUserAdmin.fieldsets[2:],
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "usable_password", "password1", "password2"),
            },
        ),
    )
    list_display = ("email", "first_name", "last_name", "is_active", "is_staff")
    search_fields = ("email", "first_name", "last_name")
    ordering = ("email",)


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = (
        "amount",
        "payment_type",
        "date",
        "service",
        "master",
        "owner",
        "salon",
    )
    list_filter = ("payment_type", "date", "master", "owner")
    search_fields = ("service", "description")


@admin.register(MonthlyExpense)
class MonthlyExpenseAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "amount",
        "owner",
    )
    list_filter = ("owner",)
    search_fields = ("name", "owner__email")


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("name", "surname", "phone", "owner", "created_at")
    list_filter = ("owner",)
    search_fields = ("name", "surname", "phone", "owner__email")


@admin.register(Master)
class MasterAdmin(admin.ModelAdmin):
    list_display = ("name", "phone", "is_active", "owner", "salon")
    list_filter = ("is_active", "owner")
    search_fields = ("name", "phone", "owner__email")


@admin.register(PaymentService)
class PaymentServiceAdmin(admin.ModelAdmin):
    list_display = ("name", "default_amount", "owner", "salon")
    list_filter = ("owner",)
    search_fields = ("name", "owner__email")


@admin.register(EmailConfirmation)
class EmailConfirmationAdmin(admin.ModelAdmin):
    """Users who signed up but have not confirmed their email yet."""

    list_display = ("user", "sent_at")
    search_fields = ("user__email",)


class SalonMemberInline(admin.TabularInline):
    model = SalonMember
    extra = 0


@admin.register(Salon)
class SalonAdmin(admin.ModelAdmin):
    list_display = ("__str__", "created_at")
    search_fields = ("name", "members__user__email")
    inlines = (SalonMemberInline,)
