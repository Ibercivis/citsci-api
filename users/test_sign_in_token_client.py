"""Each sign-in token says whether it went to a phone or a browser.

The password and Google sign-ins go by the request: the mobile app's own header,
or the `User-Agent` every Flutter build sends. The Ibercivis sign-in goes by the
callback the code came back to. `users/authentication.py` says why.
"""
import re

import responses
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialApp
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from users.models import SignInToken
from users.test_ibercivis_account_sign_in import MOBILE_REDIRECT_URI, REDIRECT_URI, SignInCase

PASSWORD_SIGN_IN = '/api/users/authentication/login/'
GOOGLE_SIGN_IN = '/api/users/auth/google/'

# What the mobile app's requests carry, as `users/authentication.py` reads them.
APP_HEADER = {'HTTP_X_CITSCI_APP': 'geonity/1.4.0+15'}
DART = {'HTTP_USER_AGENT': 'Dart/3.5 (dart:io)'}
A_BROWSER = {
    'HTTP_USER_AGENT': (
        'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/131.0.0.0 Safari/537.36'
    ),
}

PHONE, BROWSER = SignInToken.Client.PHONE, SignInToken.Client.BROWSER


def client_of(response):
    return SignInToken.objects.get(key=response.json()['key']).client


class PasswordSignIn(TestCase):
    def setUp(self):
        user = User.objects.create_user('volunteer', 'volunteer@geonity.invalid', 'a-password')
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)

    def sign_in(self, **headers):
        response = APIClient().post(
            PASSWORD_SIGN_IN, {'email': 'volunteer@geonity.invalid', 'password': 'a-password'},
            format='json', **headers,
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response

    def test_the_mobile_app_s_header_gets_a_phone_token(self):
        self.assertEqual(client_of(self.sign_in(**APP_HEADER, **A_BROWSER)), PHONE)

    def test_a_dart_user_agent_gets_a_phone_token(self):
        self.assertEqual(client_of(self.sign_in(**DART)), PHONE)

    def test_a_browser_gets_a_browser_token(self):
        self.assertEqual(client_of(self.sign_in(**A_BROWSER)), BROWSER)

    def test_a_request_that_says_nothing_gets_a_browser_token(self):
        self.assertEqual(client_of(self.sign_in()), BROWSER)


def google_answers(case):
    """Google, as far as a sign-in with an access token reaches it, for one test case."""
    SocialApp.objects.create(provider='google', name='Google', client_id='geonity', secret='x')
    # Whichever userinfo address allauth asks, it is answered here and nothing leaves.
    google = responses.RequestsMock(assert_all_requests_are_fired=False)
    google.start()
    case.addCleanup(google.stop)
    case.addCleanup(google.reset)
    google.get(re.compile(r'https://(www|openidconnect)\.googleapis\.com/.*userinfo.*'), json={
        'id': '1234567890', 'sub': '1234567890', 'email': 'volunteer@geonity.invalid',
        'verified_email': True, 'email_verified': True, 'name': 'Volunteer',
    })


def google_sign_in(**headers):
    return APIClient().post(
        GOOGLE_SIGN_IN, {'access_token': 'a-google-access-token'}, format='json', **headers,
    )


class GoogleSignIn(TestCase):
    def setUp(self):
        google_answers(self)

    def sign_in(self, **headers):
        response = google_sign_in(**headers)
        self.assertEqual(response.status_code, 200, response.content)
        return response

    def test_the_mobile_app_s_header_gets_a_phone_token(self):
        self.assertEqual(client_of(self.sign_in(**APP_HEADER)), PHONE)

    def test_a_dart_user_agent_gets_a_phone_token(self):
        self.assertEqual(client_of(self.sign_in(**DART)), PHONE)

    def test_a_browser_gets_a_browser_token(self):
        self.assertEqual(client_of(self.sign_in(**A_BROWSER)), BROWSER)


class IbercivisAccountSignIn(SignInCase):
    def test_the_mobile_callback_gets_a_phone_token(self):
        self.assertEqual(client_of(self.sign_in(redirect_uri=MOBILE_REDIRECT_URI)), PHONE)

    def test_the_web_callback_gets_a_browser_token(self):
        self.assertEqual(client_of(self.sign_in(redirect_uri=REDIRECT_URI)), BROWSER)

    def test_a_sign_in_naming_no_callback_is_the_web_app_s(self):
        self.assertEqual(client_of(self.sign_in()), BROWSER)

    @override_settings(IBERCIVIS_ACCOUNT_REDIRECT_URIS=[
        REDIRECT_URI, MOBILE_REDIRECT_URI, 'http://admin.geonity.test/auth/ibercivis/callback',
    ])
    def test_any_callback_but_the_mobile_app_s_gets_a_browser_token(self):
        # Another web front end added to the list is a browser too.
        response = self.sign_in(redirect_uri='http://admin.geonity.test/auth/ibercivis/callback')

        self.assertEqual(client_of(response), BROWSER)
