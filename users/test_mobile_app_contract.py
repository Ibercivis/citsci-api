"""What the mobile app sends to the Ibercivis sign-in and reads back.

A build of the app that reads these answers cannot be updated once it is in the
stores. So nothing checked here is removed, renamed or given another meaning;
adding to an answer is free. When a case here fails, it is the API that changed,
and the fix is in the API.
"""
from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.test import override_settings
from rest_framework.test import APIClient

from users.test_ibercivis_account_sign_in import MOBILE_REDIRECT_URI, SAYS, SignInCase

LINK = '/api/users/auth/ibercivis/link/'

# What the app reads from the offer's `wording`. It shows each one as it comes.
WORDING_FIELDS = {'version', 'title', 'body', 'terms', 'decline_note', 'accept', 'decline'}


class WhatTheMobileAppReads(SignInCase):
    def sign_in_from_the_app(self):
        return self.sign_in(redirect_uri=MOBILE_REDIRECT_URI)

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
        }, format='json')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsInstance(response.json()['key'], str)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_a_refused_acceptance_answers_400_without_a_key(self):
        self.an_account_at_the_address()
        offer = self.sign_in_from_the_app().json()

        response = APIClient().post(LINK, {
            'link_ticket': offer['link_ticket'],
            'wording': 'not-the-version-it-carried',
        }, format='json')

        self.assertEqual(response.status_code, 400, response.content)
        self.assertNotIn('key', response.json())


class TheWaysInTheMobileAppAsksAbout(SignInCase):
    """The sign-in screen asks before anybody signs in which ways in are open (R7)."""

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_it_answers_without_a_session_with_one_boolean(self):
        response = APIClient().get('/api/users/authentication/sign-in-options/')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertIs(response.json()['ibercivis_account_only'], True)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_it_answers_false_while_the_old_ways_in_are_open(self):
        response = APIClient().get('/api/users/authentication/sign-in-options/')

        self.assertIs(response.json()['ibercivis_account_only'], False)
