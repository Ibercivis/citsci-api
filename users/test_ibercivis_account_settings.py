"""The Ibercivis account is declared by the environment, and only by it.

`users/ibercivis_account_settings.py` holds that decision as a function, so most
of this calls it with a configuration and reads the answer. What the function
does not decide is read from outside the process instead, because settings are
read once, at import: the list of callbacks `settings.py` derives, and that a
half-configured deployment does not start. Both run `manage.py` in one.
"""
import os
import subprocess
import sys

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from users.ibercivis_account_settings import checked_ibercivis_account_only, ibercivis_account_provider

ISSUER = 'http://ibercivis.test/realms/citsci'
WEB_CALLBACK = 'http://geonity.test/auth/ibercivis/callback'
MOBILE_CALLBACK = 'es.ibercivis.geonity.test:/oauth2redirect'
ADMIN_PANEL_CALLBACK = 'http://admin.geonity.test/auth/ibercivis/callback'

CONFIGURED = {
    'IBERCIVIS_ACCOUNT_ISSUER': ISSUER,
    'IBERCIVIS_ACCOUNT_CLIENT_ID': 'geonity',
    'IBERCIVIS_ACCOUNT_CLIENT_SECRET': 'not-a-secret',
    'IBERCIVIS_ACCOUNT_REDIRECT_URI': WEB_CALLBACK,
}

UNSET = dict.fromkeys(CONFIGURED, '')


def provider_from(**configuration):
    return ibercivis_account_provider(
        {**CONFIGURED, **configuration}, provider_id='ibercivis',
    )


def manage_py(command, **variables):
    """`manage.py <command>`, in a process whose only IBERCIVIS_ACCOUNT_* are the ones given."""
    environment = {
        name: value for name, value in os.environ.items()
        if not name.startswith('IBERCIVIS_ACCOUNT_')
    }
    environment.update(variables)
    return subprocess.run(
        [sys.executable, 'manage.py', command],
        cwd=settings.BASE_DIR, env=environment, capture_output=True, text=True, check=False,
    )


def about_this_account(printed):
    """The lines of `diffsettings` that name this way in.

    `diffsettings` prints every setting a deployment has, its secrets included, and a
    failed assertion prints what it was given. Only these lines are looked at.
    """
    return '\n'.join(
        line for line in printed.splitlines()
        if line.startswith(('IBERCIVIS_ACCOUNT_', 'SOCIALACCOUNT_PROVIDERS'))
    )


def settings_read_with(**variables):
    read = manage_py('diffsettings', **variables)
    assert read.returncode == 0, read.stderr
    return about_this_account(read.stdout)


class DeclaringTheProvider(SimpleTestCase):
    def test_without_an_issuer_nothing_is_declared(self):
        self.assertIsNone(ibercivis_account_provider(UNSET, provider_id='ibercivis'))

    def test_with_an_issuer_it_is_declared_from_the_environment(self):
        provider = provider_from()

        [app] = provider['APPS']
        self.assertEqual(provider['SCOPE'], ['openid', 'email'])
        self.assertEqual(app['provider_id'], 'ibercivis')
        self.assertEqual(app['client_id'], 'geonity')
        self.assertEqual(app['secret'], 'not-a-secret')
        self.assertEqual(app['settings']['server_url'], ISSUER)
        self.assertIs(app['settings']['fetch_userinfo'], False)

    def test_an_issuer_without_the_other_three_is_refused(self):
        with self.assertRaises(ImproperlyConfigured) as refused:
            ibercivis_account_provider(
                {**UNSET, 'IBERCIVIS_ACCOUNT_ISSUER': ISSUER}, provider_id='ibercivis',
            )

        said = str(refused.exception)
        self.assertIn('IBERCIVIS_ACCOUNT_CLIENT_ID', said)
        self.assertIn('IBERCIVIS_ACCOUNT_CLIENT_SECRET', said)
        self.assertIn('IBERCIVIS_ACCOUNT_REDIRECT_URI', said)

    def test_it_names_only_what_is_missing(self):
        with self.assertRaises(ImproperlyConfigured) as refused:
            provider_from(IBERCIVIS_ACCOUNT_REDIRECT_URI='')

        said = str(refused.exception)
        self.assertIn('IBERCIVIS_ACCOUNT_REDIRECT_URI', said)
        self.assertNotIn('IBERCIVIS_ACCOUNT_CLIENT_ID', said)


class TheSwitch(SimpleTestCase):
    """`IBERCIVIS_ACCOUNT_ONLY` and the issuer it needs."""

    def test_on_without_an_issuer_is_refused_because_nobody_could_sign_in(self):
        with self.assertRaisesMessage(ImproperlyConfigured, 'IBERCIVIS_ACCOUNT_ISSUER'):
            checked_ibercivis_account_only(True, issuer='')

    def test_on_with_an_issuer_is_on(self):
        self.assertIs(checked_ibercivis_account_only(True, issuer=ISSUER), True)

    def test_off_needs_no_issuer(self):
        self.assertIs(checked_ibercivis_account_only(False, issuer=''), False)


class TheCallbacksASignInMayHaveUsed(SimpleTestCase):
    """`IBERCIVIS_ACCOUNT_REDIRECT_URIS`, which settings.py derives rather than the function."""

    def test_without_an_issuer_no_callback_is_allowed(self):
        read = settings_read_with()

        self.assertIn('IBERCIVIS_ACCOUNT_REDIRECT_URIS = []', read)

    def test_the_web_app_s_is_the_list_when_it_is_the_only_one_set(self):
        read = settings_read_with(**CONFIGURED)

        self.assertIn(f'IBERCIVIS_ACCOUNT_REDIRECT_URIS = [{WEB_CALLBACK!r}]', read)
        self.assertIn(f'IBERCIVIS_ACCOUNT_REDIRECT_URI = {WEB_CALLBACK!r}', read)

    def test_the_mobile_callback_joins_the_list_when_the_environment_sets_it(self):
        read = settings_read_with(
            **CONFIGURED, IBERCIVIS_ACCOUNT_MOBILE_REDIRECT_URI=MOBILE_CALLBACK,
        )

        self.assertIn(
            f'IBERCIVIS_ACCOUNT_REDIRECT_URIS = [{WEB_CALLBACK!r}, {MOBILE_CALLBACK!r}]', read,
        )
        self.assertIn(
            f'IBERCIVIS_ACCOUNT_REDIRECT_URI = {WEB_CALLBACK!r}', read,
            "a sign-in naming no callback is still the web app's",
        )

    def test_the_admin_panel_s_callback_joins_the_list_when_the_environment_sets_it(self):
        read = settings_read_with(
            **CONFIGURED, IBERCIVIS_ACCOUNT_MOBILE_REDIRECT_URI=MOBILE_CALLBACK,
            IBERCIVIS_ACCOUNT_ADMIN_PANEL_REDIRECT_URI=ADMIN_PANEL_CALLBACK,
        )

        self.assertIn(
            f'IBERCIVIS_ACCOUNT_REDIRECT_URIS = '
            f'[{WEB_CALLBACK!r}, {MOBILE_CALLBACK!r}, {ADMIN_PANEL_CALLBACK!r}]',
            read,
        )


class WhatSettingsReads(SimpleTestCase):
    def test_the_google_provider_keeps_its_own_declaration(self):
        self.assertIn(
            'google', settings.SOCIALACCOUNT_PROVIDERS,
            'Google sign-in must not depend on an Ibercivis account being configured',
        )

    def test_the_four_variables_arrive_under_the_names_settings_py_reads(self):
        # A typo in one of the `env()` calls would leave the provider undeclared and the
        # endpoint answering 404, with every case above still passing: they call the function
        # themselves, and nothing they do says settings.py hands it the environment.
        read = settings_read_with(**CONFIGURED)

        self.assertIn(f'IBERCIVIS_ACCOUNT_ISSUER = {ISSUER!r}', read)
        self.assertIn("'provider_id': 'ibercivis'", read)
        self.assertIn("'client_id': 'geonity'", read)
        self.assertIn("'secret': 'not-a-secret'", read)

    def test_a_half_configured_deployment_does_not_start(self):
        # Only `manage.py` can say whether settings.py asks for the refusal at all. What the
        # refusal is for sits with the function, next to the three names it needs.
        checked = manage_py('check', IBERCIVIS_ACCOUNT_ISSUER=ISSUER)

        self.assertNotEqual(checked.returncode, 0, checked.stdout)
        self.assertIn('ImproperlyConfigured', checked.stderr)
        self.assertIn('IBERCIVIS_ACCOUNT_CLIENT_ID', checked.stderr)

    def test_the_mobile_app_s_two_variables_arrive_too(self):
        read = manage_py(
            'diffsettings', MINIMUM_APP_BUILD='20', APP_DOWNLOAD_URL='https://geonity.test/app/',
        )
        lines = read.stdout.splitlines()

        self.assertTrue(any(line.startswith('MINIMUM_APP_BUILD = 20') for line in lines))
        self.assertTrue(any(
            line.startswith("APP_DOWNLOAD_URL = 'https://geonity.test/app/'") for line in lines
        ))
