"""What the mobile app sends to the Ibercivis sign-in and reads back.

A build of the app that reads these answers cannot be updated once it is in the
stores. So nothing checked here is removed, renamed or given another meaning;
adding to an answer is free. When a case here fails, it is the API that changed,
and the fix is in the API.
"""
from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from users.test_ibercivis_account_sign_in import CLIENT_ID, ISSUER, SAYS, SignInCase

LINK = '/api/users/auth/ibercivis/link/'

#: The headers of the app's requests: its name, version and build number.
FROM_THE_APP = {
    'HTTP_X_CITSCI_APP': 'geonity/1.4.0+15',
    'HTTP_USER_AGENT': 'Dart/3.10 (dart:io)',
}

#: The callback the app has compiled in and posts with every code. Written out,
#: because no setting can change it in a published build. It is the value
#: `IBERCIVIS_ACCOUNT_MOBILE_REDIRECT_URI` needs in production.
THE_APPS_CALLBACK = 'es.ibercivis.geonity:/oauth2redirect'

# What the app reads from the offer's `wording`. It shows each one as it comes.
WORDING_FIELDS = {'version', 'title', 'body', 'terms', 'decline_note', 'accept', 'decline'}


@override_settings(
    IBERCIVIS_ACCOUNT_MOBILE_REDIRECT_URI=THE_APPS_CALLBACK,
    IBERCIVIS_ACCOUNT_REDIRECT_URIS=[THE_APPS_CALLBACK],
)
class WhatTheMobileAppReads(SignInCase):
    CLIENT_HEADERS = FROM_THE_APP

    def sign_in_from_the_app(self):
        return self.sign_in(redirect_uri=THE_APPS_CALLBACK)

    def an_account_at_the_address(self, confirmed=True):
        user = User.objects.create_user('veteran', SAYS['email'], 'the-password-they-had')
        EmailAddress.objects.create(user=user, email=SAYS['email'], verified=confirmed, primary=True)

    def test_a_sign_in_answers_200_with_a_key(self):
        response = self.sign_in_from_the_app()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsInstance(response.json()['key'], str)

    def test_an_address_in_use_answers_400_with_one_message_under_email(self):
        self.an_account_at_the_address()

        response = self.sign_in_from_the_app()

        self.assertEqual(response.status_code, 400, response.content)
        [message] = response.json()['email']
        self.assertIsInstance(message, str)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_an_address_refused_with_linking_on_answers_the_same_way(self):
        self.an_account_at_the_address(confirmed=False)

        response = self.sign_in_from_the_app()

        self.assertEqual(response.status_code, 400, response.content)
        [message] = response.json()['email']
        self.assertIsInstance(message, str)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_an_offer_answers_202_with_a_ticket_the_address_and_the_text(self):
        self.an_account_at_the_address()

        response = self.sign_in_from_the_app()

        self.assertEqual(response.status_code, 202, response.content)
        offer = response.json()
        self.assertIsInstance(offer['link_ticket'], str)
        self.assertIsInstance(offer['email'], str)
        self.assertLessEqual(WORDING_FIELDS, set(offer['wording']))
        for field in WORDING_FIELDS:
            self.assertIsInstance(offer['wording'][field], str, field)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_accepting_with_the_ticket_and_the_version_answers_200_with_a_key(self):
        self.an_account_at_the_address()
        offer = self.sign_in_from_the_app().json()

        response = APIClient().post(LINK, {
            'link_ticket': offer['link_ticket'],
            'wording': offer['wording']['version'],
        }, format='json', **FROM_THE_APP)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsInstance(response.json()['key'], str)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_a_refused_acceptance_answers_400_without_a_key(self):
        self.an_account_at_the_address()
        offer = self.sign_in_from_the_app().json()

        response = APIClient().post(LINK, {
            'link_ticket': offer['link_ticket'],
            'wording': 'not-the-version-it-carried',
        }, format='json', **FROM_THE_APP)

        self.assertEqual(response.status_code, 400, response.content)
        self.assertNotIn('key', response.json())


CONFIGURED = {
    'IBERCIVIS_ACCOUNT_ISSUER': ISSUER,
    'IBERCIVIS_ACCOUNT_CLIENT_ID': CLIENT_ID,
    'IBERCIVIS_ACCOUNT_MOBILE_REDIRECT_URI': THE_APPS_CALLBACK,
}


class WhatTheMobileAppAsksBeforeSigningIn(TestCase):
    """The sign-in screen reads which ways in are open, before anyone signs in.

    `app_sign_in` is the service the app opens in the browser. The app has no copy
    of it, so its address can still change after the app is published."""

    def options(self):
        response = APIClient().get('/api/users/authentication/sign-in-options/', **FROM_THE_APP)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True, **CONFIGURED)
    def test_an_ibercivis_account_alone_with_the_service_to_open(self):
        options = self.options()

        self.assertIs(options['ibercivis_account_only'], True)
        self.assertEqual(options['app_sign_in']['issuer'], ISSUER)
        self.assertEqual(options['app_sign_in']['client_id'], CLIENT_ID)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False, **CONFIGURED)
    def test_the_service_is_named_before_the_other_ways_in_close(self):
        """The people who test the sign-in ask for it from the app's hidden gesture."""
        options = self.options()

        self.assertIs(options['ibercivis_account_only'], False)
        self.assertEqual(options['app_sign_in']['issuer'], ISSUER)
        self.assertEqual(options['app_sign_in']['client_id'], CLIENT_ID)

    @override_settings(**{**CONFIGURED, 'IBERCIVIS_ACCOUNT_ISSUER': ''})
    def test_it_is_null_without_the_service(self):
        self.assertIsNone(self.options()['app_sign_in'])

    @override_settings(**{**CONFIGURED, 'IBERCIVIS_ACCOUNT_MOBILE_REDIRECT_URI': ''})
    def test_it_is_null_when_this_api_refuses_the_apps_callback(self):
        self.assertIsNone(self.options()['app_sign_in'])


class TheOldestBuildAccepted(TestCase):
    """`GET /api/minimum-app-build/`, asked at every launch. `minimum_app_build.py`
    says what it is for."""

    def ask(self, **headers):
        return APIClient().get('/api/minimum-app-build/', **FROM_THE_APP, **headers)

    @override_settings(MINIMUM_APP_BUILD=20, APP_DOWNLOAD_URL='https://geonity.test/app/')
    def test_it_answers_the_build_number_and_where_to_update(self):
        response = self.ask()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['minimum_build'], 20)
        self.assertEqual(response.json()['download_url'], 'https://geonity.test/app/')

    @override_settings(MINIMUM_APP_BUILD=0)
    def test_every_build_is_accepted_until_somebody_sets_a_minimum(self):
        self.assertEqual(self.ask().json()['minimum_build'], 0)

    @override_settings(APP_DOWNLOAD_URL='')
    def test_without_a_download_page_the_address_is_empty(self):
        """The app then opens its page in the store of the phone."""
        self.assertEqual(self.ask().json()['download_url'], '')

    def test_a_token_that_no_longer_exists_does_not_stop_it_answering(self):
        response = self.ask(HTTP_AUTHORIZATION='Token deleted-long-ago')

        self.assertEqual(response.status_code, 200, response.content)
