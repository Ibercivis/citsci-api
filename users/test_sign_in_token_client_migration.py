"""The migration that records which client a token went to signs no phone out:
every existing token becomes a phone's, last used when the migration ran. The
migration says why.
"""
from datetime import timedelta

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

BEFORE = [('users', '0010_ibercivis_account_link')]
AFTER = [('users', '0011_sign_in_token_client')]


class MigratingTheTokens(TransactionTestCase):
    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        self.migrate(executor.loader.graph.leaf_nodes())

    def test_every_existing_token_becomes_a_phone_s_last_used_at_the_migration(self):
        apps = self.migrate(BEFORE)
        User = apps.get_model('auth', 'User')
        SignInToken = apps.get_model('users', 'SignInToken')
        long_ago = timezone.now() - timedelta(days=90)
        for name in ('volunteer', 'steward'):
            SignInToken.objects.create(
                key=name[0] * 40, user=User.objects.create(username=name), created=long_ago,
            )

        before = timezone.now()
        apps = self.migrate(AFTER)
        SignInToken = apps.get_model('users', 'SignInToken')

        self.assertEqual(
            sorted(SignInToken.objects.values_list('key', 'client')),
            [('s' * 40, 'phone'), ('v' * 40, 'phone')],
        )
        for token in SignInToken.objects.all():
            self.assertEqual(token.created, long_ago)
            self.assertGreaterEqual(token.last_used, before)
