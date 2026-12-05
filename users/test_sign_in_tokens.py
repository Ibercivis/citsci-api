"""One API token per sign-in, so signing out with one leaves the others signed
in. `SignInToken` says why.
"""
from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from users.models import SignInToken

SIGN_IN = '/api/users/authentication/login/'
SIGN_OUT = '/api/users/authentication/logout/'
WHO_AM_I = '/api/users/authentication/user/'


class TokenPerSignIn(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('volunteer', 'volunteer@geonity.invalid', 'a-password')
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)

    def sign_in(self):
        response = APIClient().post(
            SIGN_IN, {'email': self.user.email, 'password': 'a-password'}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['key']

    def client_with(self, key):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Token {key}')
        return client

    def test_each_sign_in_gets_its_own_token(self):
        browser, phone = self.sign_in(), self.sign_in()

        self.assertNotEqual(browser, phone)
        self.assertEqual(self.client_with(browser).get(WHO_AM_I).status_code, 200)
        self.assertEqual(self.client_with(phone).get(WHO_AM_I).status_code, 200)

    def test_signing_out_deletes_the_token_it_was_sent_with_and_no_other(self):
        browser, phone = self.sign_in(), self.sign_in()

        response = self.client_with(browser).post(SIGN_OUT)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(list(response.json()), ['detail'])
        self.assertFalse(SignInToken.objects.filter(key=browser).exists())
        self.assertEqual(self.client_with(browser).get(WHO_AM_I).status_code, 401)
        self.assertEqual(self.client_with(phone).get(WHO_AM_I).status_code, 200)

    def test_deleting_the_account_deletes_every_token(self):
        self.sign_in()
        self.sign_in()

        self.user.delete()

        self.assertFalse(SignInToken.objects.exists())
