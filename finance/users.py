"""Users without usernames.

Django's user table requires a unique username. Nobody sees or types it here:
it holds a random code, and the email identifies the user everywhere.
"""

from uuid import uuid4


def random_username():
    return uuid4().hex


def show_email_instead_of_username(user_model):
    """Label users by email in the admin: lists, filters, choices, greeting."""
    user_model.add_to_class("__str__", lambda user: user.email or user.username)
    user_model.add_to_class("get_short_name", lambda user: user.first_name or str(user))
