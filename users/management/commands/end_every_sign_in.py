"""Ends every sign-in Geonity issued itself, once IBERCIVIS_ACCOUNT_ONLY is on.

Deletes, in one transaction:

- every API token, which signs every client out. Signing in again takes an
  Ibercivis account.
- every session, which signs staff out of the Django admin.
- every stored address confirmation link.

Password reset links and the confirmation links that allauth signs instead of
storing are not in the database, so there is nothing to delete. While the
setting is on, no route accepts one. Passwords, accounts and their Google
connections are left as they are. So is each project's anonymous contribution
token, which belongs to a project and not to a person.
"""
from allauth.account.models import EmailConfirmation
from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from users.models import SignInToken


def _delete_every(model):
    # delete() counts what went with each row too, such as a token's sign-out
    # address, so the count is read for this model alone.
    return model.objects.all().delete()[1].get(model._meta.label, 0)


class Command(BaseCommand):
    help = 'Delete every API token, session and stored address confirmation link.'

    def handle(self, *args, **options):
        if not settings.IBERCIVIS_ACCOUNT_ONLY:
            raise CommandError(
                'IBERCIVIS_ACCOUNT_ONLY is off: everyone signed out could sign back in with a password.'
            )
        with transaction.atomic():
            tokens = _delete_every(SignInToken)
            sessions = _delete_every(Session)
            confirmations = _delete_every(EmailConfirmation)
        self.stdout.write(
            f'Deleted {tokens} API tokens, {sessions} sessions and {confirmations} confirmation links.'
        )
