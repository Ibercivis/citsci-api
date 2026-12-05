"""The migration to a token per sign-in signs nobody out: every token issued
before it still authenticates after it, under the same key.
"""
from datetime import timedelta

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

BEFORE = [('users', '0007_subscribe_existing_users'), ('authtoken', '0003_tokenproxy')]
AFTER = [('users', '0008_sign_in_token')]


class MigratingTheTokens(TransactionTestCase):
    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        self.migrate(executor_leaf_nodes())

    def test_every_existing_token_moves_across_with_its_key_and_its_date(self):
        apps = self.migrate(BEFORE)
        User = apps.get_model('auth', 'User')
        Token = apps.get_model('authtoken', 'Token')
        # A historical model has no `save()` of its own, so nothing makes up a key.
        tokens = {
            Token.objects.create(key=name[0] * 40, user=User.objects.create(username=name)).key: name
            for name in ('volunteer', 'steward')
        }
        created = dict(Token.objects.values_list('key', 'created'))

        apps = self.migrate(AFTER)
        SignInToken = apps.get_model('users', 'SignInToken')

        self.assertEqual(
            {t.key: t.user.username for t in SignInToken.objects.select_related('user')}, tokens,
        )
        self.assertEqual(dict(SignInToken.objects.values_list('key', 'created')), created)
        self.assertFalse(apps.get_model('authtoken', 'Token').objects.exists())

    def test_going_back_keeps_the_newest_token_of_each_user(self):
        apps = self.migrate(AFTER)
        User = apps.get_model('auth', 'User')
        SignInToken = apps.get_model('users', 'SignInToken')
        user = User.objects.create(username='volunteer')
        now = timezone.now()
        newest = SignInToken.objects.create(key='a' * 40, user=user, created=now)
        SignInToken.objects.create(key='b' * 40, user=user, created=now - timedelta(days=1))

        apps = self.migrate(BEFORE)

        self.assertEqual(
            list(apps.get_model('authtoken', 'Token').objects.values_list('key', flat=True)),
            [newest.key],
        )


def executor_leaf_nodes():
    executor = MigrationExecutor(connection)
    return executor.loader.graph.leaf_nodes()
