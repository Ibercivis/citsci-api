"""Signing out after signing in with an Ibercivis account, through
`POST /api/users/authentication/logout/`; the flow is described in `LOCAL-DEV.md`.

The sign-in is the one `test_ibercivis_account_sign_in.py` makes, against the
same stand-in for the service.
"""
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from rest_framework.test import APIClient

from users.models import IbercivisAccountSignOut, SignInToken
from users.test_ibercivis_account_sign_in import (
    END_SESSION_ENDPOINT, MOBILE_REDIRECT_URI, SignInCase, an_id_token,
)

SIGN_OUT = '/api/users/authentication/logout/'
WHO_AM_I = '/api/users/authentication/user/'

# The web app's address, as the service holds it: the origin of the callback, no trailing slash.
WEB_APP = 'http://geonity.test'


class SignOutCase(SignInCase):
    def client_with(self, key):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Token {key}')
        return client

    def sign_out(self, key):
        return self.client_with(key).post(SIGN_OUT, format='json')

    def signed_in(self, id_token, **posted):
        response = self.sign_in(id_token, **posted)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['key']

    def id_token_hint(self, response):
        return parse_qs(urlsplit(response.json()['ibercivis_sign_out_url']).query)['id_token_hint']


class SigningOutOfTheWebApp(SignOutCase):
    def test_the_answer_names_the_service_s_sign_out_with_the_id_token_and_the_web_app(self):
        id_token = an_id_token()
        key = self.signed_in(id_token)

        response = self.sign_out(key)

        self.assertEqual(response.status_code, 200, response.content)
        url = urlsplit(response.json()['ibercivis_sign_out_url'])
        self.assertEqual(f'{url.scheme}://{url.netloc}{url.path}', END_SESSION_ENDPOINT)
        self.assertEqual(parse_qs(url.query), {
            'id_token_hint': [id_token],
            'post_logout_redirect_uri': [WEB_APP],
        })

    def test_the_token_is_deleted_without_a_word_to_the_service(self):
        key = self.signed_in(an_id_token())
        calls_before = len(self.service.calls)

        self.sign_out(key)

        self.assertFalse(SignInToken.objects.filter(key=key).exists())
        self.assertFalse(IbercivisAccountSignOut.objects.exists())
        self.assertEqual(len(self.service.calls), calls_before)

    def test_each_browser_is_handed_its_own_sign_in_s_id_token(self):
        library, home = an_id_token(sid='the-library-s-session'), an_id_token(sid='the-home-session')
        at_the_library, at_home = self.signed_in(library), self.signed_in(home)

        self.assertEqual(self.id_token_hint(self.sign_out(at_the_library)), [library])
        self.assertEqual(self.id_token_hint(self.sign_out(at_home)), [home])

    def test_the_mobile_app_stays_signed_in(self):
        browser = self.signed_in(an_id_token(sid='the-browser-s-session'))
        phone = self.signed_in(an_id_token(sid='the-phone-s-session'), redirect_uri=MOBILE_REDIRECT_URI)

        self.sign_out(browser)

        self.assertEqual(self.client_with(phone).get(WHO_AM_I).status_code, 200)


class SigningOutWithNothingToEndAtTheService(SignOutCase):
    """The answer every sign-out got before: the token deleted, and no address."""

    def assert_signed_out_as_before(self, key):
        response = self.sign_out(key)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(list(response.json()), ['detail'])
        self.assertFalse(SignInToken.objects.filter(key=key).exists())

    def test_an_account_that_signs_in_with_a_password(self):
        user = User.objects.create_user('veteran', 'veteran@geonity.invalid', 'a-password')

        self.assert_signed_out_as_before(SignInToken.objects.create(user=user).key)

    def test_the_mobile_app_s_sign_in(self):
        phone = self.signed_in(an_id_token(), redirect_uri=MOBILE_REDIRECT_URI)

        self.assert_signed_out_as_before(phone)

    def test_another_token_of_an_account_that_signed_in_on_the_web(self):
        # The admin panel's, say: the same account, a token of its own.
        self.signed_in(an_id_token())
        other = SignInToken.objects.create(user=User.objects.get())

        self.assert_signed_out_as_before(other.key)
