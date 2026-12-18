"""Ends every sign-in Geonity issued itself, once IBERCIVIS_ACCOUNT_ONLY is on.

Deletes, in one transaction:

- every API token, which signs out the web app, the admin panel and the mobile
  app. Signing in again takes an Ibercivis account.
- every session, which signs staff out of the Django admin.
- every stored address confirmation link.

Password reset links and the confirmation links that allauth signs instead of
storing are not in the database, so there is nothing to delete. While the
setting is on, no route accepts one. Passwords, accounts and their Google
connections are left as they are. So is each project's anonymous contribution
token, which belongs to a project and not to a person.

Refused while the setting is off: everyone signed out could sign straight back in
with a password.
"""
from allauth.account.models import EmailConfirmation
from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from users.models import SignInToken


class Command(BaseCommand):
    help = 'Delete every API token, session and stored address confirmation link.'

    def handle(self, *args, **options):
        if not settings.IBERCIVIS_ACCOUNT_ONLY:
            raise CommandError(
                'IBERCIVIS_ACCOUNT_ONLY is off: everyone signed out could sign back in with a password.'
            )
        with transaction.atomic():
            # delete() counts what went with each row too, such as a token's
            # sign-out address, so each count is read for its own model.
            tokens = SignInToken.objects.all().delete()[1].get(SignInToken._meta.label, 0)
            sessions = Session.objects.all().delete()[1].get(Session._meta.label, 0)
            confirmations = EmailConfirmation.objects.all().delete()[1].get(
                EmailConfirmation._meta.label, 0,
            )
        self.stdout.write(
            f'Deleted {tokens} API tokens, {sessions} sessions and {confirmations} confirmation links.'
        )
