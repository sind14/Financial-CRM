from django.apps import AppConfig


class FinanceConfig(AppConfig):
    name = "finance"

    def ready(self):
        from django.contrib.auth import get_user_model

        from finance.users import show_email_instead_of_username

        show_email_instead_of_username(get_user_model())
