"""Signing in with an Ibercivis account, through `POST /api/users/auth/ibercivis/`;
the flow is described in `LOCAL-DEV.md`.

No case talks to the network. The three answers the sign-in service has to give
for this -- its discovery document, its token endpoint and its signing keys --
are registered with `responses`, which intercepts what allauth's requests
session sends; the ID tokens are signed with a key made for the test run. An
address nobody registered raises rather than leaving the machine, which is what
keeps `userinfo` out of this.
"""
import json
import time
from unittest import mock
from urllib.parse import parse_qsl

import jwt
import responses
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from project.models import Project
from users.account_link import WORDING_VERSION
from users.models import IbercivisAccountSignOut, Profile, SignInToken
from rest_framework.test import APIClient

ISSUER = 'http://ibercivis.test/realms/citsci'
CLIENT_ID = 'geonity'
REDIRECT_URI = 'http://geonity.test/auth/ibercivis/callback'
MOBILE_REDIRECT_URI = 'es.ibercivis.geonity.test:/oauth2redirect'
DISCOVERY = f'{ISSUER}/.well-known/openid-configuration'
TOKEN_ENDPOINT = f'{ISSUER}/protocol/openid-connect/token'
JWKS_URI = f'{ISSUER}/protocol/openid-connect/certs'
END_SESSION_ENDPOINT = f'{ISSUER}/protocol/openid-connect/logout'
USERINFO = f'{ISSUER}/protocol/openid-connect/userinfo'

SIGN_IN = '/api/users/auth/ibercivis/'

IBERCIVIS_ACCOUNT = {
    'openid_connect': {
        'SCOPE': ['openid', 'email'],
        'APPS': [{
            'provider_id': 'ibercivis',
            'name': 'Ibercivis',
            'client_id': CLIENT_ID,
            'secret': 'not-a-secret',
            'settings': {'server_url': ISSUER, 'fetch_userinfo': False},
        }],
    },
}

# What the service says in an ID token about somebody who has just signed in. The
# identifier is the only thing it promises never changes, and nothing in it says
# how the person proved who they are: a Google account, an ORCID, a password.
IBERCIVIS_ACCOUNT_ID = '3d7ba8aa-1f1e-4b0e-9a3f-1d2c3b4a5e6f@ibercivis.es'
SAYS = {
    'sub': IBERCIVIS_ACCOUNT_ID,
    'voperson_id': IBERCIVIS_ACCOUNT_ID,
    'email': 'arrival@geonity.invalid',
    'email_verified': True,
    'acr': '1',
}

SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
A_KEY_THE_SERVICE_NEVER_HAD = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def an_id_token(key=SIGNING_KEY, **claims):
    now = int(time.time())
    body = {'iss': ISSUER, 'aud': CLIENT_ID, 'iat': now, 'exp': now + 300, **SAYS, **claims}
    return jwt.encode(body, key, algorithm='RS256', headers={'kid': 'the-key'})


def the_published_key():
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(SIGNING_KEY.public_key()))
    return {**jwk, 'kid': 'the-key', 'use': 'sig', 'alg': 'RS256'}


@override_settings(
    SOCIALACCOUNT_PROVIDERS=IBERCIVIS_ACCOUNT,
    IBERCIVIS_ACCOUNT_REDIRECT_URI=REDIRECT_URI,
    IBERCIVIS_ACCOUNT_MOBILE_REDIRECT_URI=MOBILE_REDIRECT_URI,
    IBERCIVIS_ACCOUNT_REDIRECT_URIS=[REDIRECT_URI, MOBILE_REDIRECT_URI],
)
class SignInCase(TestCase):
    def setUp(self):
        super().setUp()
        # `assert_all_requests_are_fired` is off because a refused sign-in stops before it
        # reaches the service, and that is the point of those cases.
        self.service = responses.RequestsMock(assert_all_requests_are_fired=False)
        self.service.start()
        self.addCleanup(self.service.stop)
        self.addCleanup(self.service.reset)

    #: What the client sends with every request. A browser sends nothing of its own.
    CLIENT_HEADERS = {}

    def sign_in(self, id_token=None, language='es', **posted):
        self.the_service_answers(id_token or an_id_token())
        body = {'code': 'an-authorization-code', 'code_verifier': 'the-verifier', **posted}
        body = {name: value for name, value in body.items() if value is not None}
        headers = {**self.CLIENT_HEADERS, **({'HTTP_ACCEPT_LANGUAGE': language} if language else {})}
        return APIClient().post(SIGN_IN, body, format='json', **headers)

    def the_service_answers(self, id_token):
        self.service.get(DISCOVERY, json={
            'issuer': ISSUER,
            'authorization_endpoint': f'{ISSUER}/protocol/openid-connect/auth',
            'token_endpoint': TOKEN_ENDPOINT,
            'userinfo_endpoint': USERINFO,
            'jwks_uri': JWKS_URI,
            'end_session_endpoint': END_SESSION_ENDPOINT,
            'token_endpoint_auth_methods_supported': ['client_secret_basic', 'client_secret_post'],
        })
        self.service.get(JWKS_URI, json={'keys': [the_published_key()]})
        self.service.post(TOKEN_ENDPOINT, json={
            'access_token': 'an-access-token',
            'token_type': 'Bearer',
            'expires_in': 300,
            'id_token': id_token,
        })

    @property
    def token_requests(self):
        """What was posted to the token endpoint, each body as a dict."""
        return [
            dict(parse_qsl(call.request.body))
            for call in self.service.calls if call.request.url == TOKEN_ENDPOINT
        ]

    def me(self, key):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Token {key}')
        return client.get('/api/users/authentication/user/').json()


class RedeemingTheCode(SignInCase):
    def test_a_valid_code_answers_with_the_token_a_password_sign_in_answers_with(self):
        response = self.sign_in()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(list(response.json()), ['key'])

        self.assertEqual(self.me(response.json()['key'])['email'], SAYS['email'])

    def test_the_token_request_carries_the_verifier_and_the_pinned_callback(self):
        self.sign_in(code_verifier='what-the-browser-kept')

        [sent] = self.token_requests
        self.assertEqual(sent['code'], 'an-authorization-code')
        self.assertEqual(sent['code_verifier'], 'what-the-browser-kept')
        self.assertEqual(sent['redirect_uri'], REDIRECT_URI)
        self.assertEqual(sent['client_id'], CLIENT_ID)
        self.assertEqual(sent['client_secret'], 'not-a-secret')

    def test_a_sign_in_naming_no_callback_is_taken_to_have_used_the_web_app_s(self):
        self.sign_in()

        [sent] = self.token_requests
        self.assertEqual(sent['redirect_uri'], REDIRECT_URI)

    def test_a_sign_in_naming_the_mobile_callback_is_redeemed_against_it(self):
        response = self.sign_in(redirect_uri=MOBILE_REDIRECT_URI)

        self.assertEqual(response.status_code, 200, response.content)
        [sent] = self.token_requests
        self.assertEqual(sent['redirect_uri'], MOBILE_REDIRECT_URI)
        self.assertEqual(sent['code_verifier'], 'the-verifier')

    def test_a_callback_outside_the_list_is_refused_before_the_code_is_redeemed(self):
        response = self.sign_in(redirect_uri='http://elsewhere.test/callback')

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('redirect_uri', response.json())
        self.assertEqual(self.token_requests, [])
        self.assertFalse(User.objects.filter(email=SAYS['email']).exists())

    def test_the_callback_redeemed_against_is_the_one_that_was_checked(self):
        # Whitespace around a listed address: the field does not trim, so there is no pair of
        # values here -- one checked against the list and another sent to the service.
        response = self.sign_in(redirect_uri=f' {MOBILE_REDIRECT_URI} ')

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('redirect_uri', response.json())
        self.assertEqual(self.token_requests, [])

    def test_dj_rest_auth_s_own_callback_field_names_nothing(self):
        # `callback_url` is what dj-rest-auth reads a callback from in its own views. Here the
        # callback comes from `redirect_uri` and the list in settings, so this one is inert.
        self.sign_in(callback_url='http://elsewhere.test/')

        [sent] = self.token_requests
        self.assertEqual(sent['redirect_uri'], REDIRECT_URI)


class RefusingTheIdToken(SignInCase):
    """Every refusal leaves no account behind, and no token."""

    def assert_refused(self, response):
        self.assertEqual(response.status_code, 400, response.content)
        self.assertNotIn('key', response.json())
        self.assertFalse(User.objects.filter(email=SAYS['email']).exists())

    def test_a_token_signed_by_another_key_is_refused(self):
        self.assert_refused(self.sign_in(an_id_token(key=A_KEY_THE_SERVICE_NEVER_HAD)))

    def test_a_token_issued_to_another_application_is_refused(self):
        self.assert_refused(self.sign_in(an_id_token(aud='lostatnight')))

    def test_a_token_from_another_issuer_is_refused(self):
        self.assert_refused(self.sign_in(an_id_token(iss='http://impostor.test/realms/citsci')))

    def test_an_expired_token_is_refused(self):
        an_hour_ago = int(time.time()) - 3600
        self.assert_refused(self.sign_in(an_id_token(iat=an_hour_ago - 300, exp=an_hour_ago)))


class RefusingTheRequest(SignInCase):
    def test_an_access_token_instead_of_a_code_is_refused(self):
        response = self.sign_in(code=None, access_token='a-token-from-somewhere-else')

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('code', response.json())
        self.assertEqual(self.token_requests, [])

    def test_a_code_without_its_verifier_is_refused(self):
        response = self.sign_in(code_verifier=None)

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('code_verifier', response.json())
        self.assertEqual(self.token_requests, [])

    @override_settings(SOCIALACCOUNT_PROVIDERS={})
    def test_without_an_ibercivis_account_configured_the_address_does_not_exist(self):
        self.assertEqual(self.sign_in().status_code, 404)


class TheAccountItCreates(SignInCase):
    def arrival(self, id_token=None):
        response = self.sign_in(id_token)
        self.assertEqual(response.status_code, 200, response.content)
        return User.objects.get(email=SAYS['email'])

    def test_it_has_no_password_and_no_privileges(self):
        user = self.arrival()

        self.assertFalse(user.has_usable_password())
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_it_is_keyed_by_the_identifier(self):
        user = self.arrival()

        [account] = SocialAccount.objects.filter(user=user)
        self.assertEqual((account.provider, account.uid), ('ibercivis', IBERCIVIS_ACCOUNT_ID))

    def test_it_stores_nothing_about_how_the_person_signed_in_there(self):
        # Claims a mapper on the service could add tomorrow. What is stored is what this API
        # names, not whatever the ID token happens to carry.
        user = self.arrival(an_id_token(identity_provider='google', amr=['google'], name='Arrival'))

        [account] = SocialAccount.objects.filter(user=user)
        self.assertEqual(account.extra_data, {'id_token': {
            'sub': IBERCIVIS_ACCOUNT_ID,
            'voperson_id': IBERCIVIS_ACCOUNT_ID,
            'email': SAYS['email'],
            'email_verified': True,
        }})

    def test_the_second_sign_in_lands_on_the_same_account_whatever_the_address_says(self):
        first = self.sign_in().json()['key']
        second = self.sign_in(an_id_token(email='renamed@geonity.invalid')).json()['key']

        self.assertEqual(SignInToken.objects.get(key=first).user, SignInToken.objects.get(key=second).user)
        self.assertEqual(User.objects.count(), 1)


class TheAddressAtEachSignIn(SignInCase):
    """With `IBERCIVIS_ACCOUNT_ONLY` on, the address is the Ibercivis account's: each sign-in
    copies it onto the account it lands on.
    """

    def setUp(self):
        super().setUp()
        response = self.sign_in()
        self.assertEqual(response.status_code, 200, response.content)
        self.user = User.objects.get(email=SAYS['email'])

    def addresses(self):
        return list(EmailAddress.objects.filter(user=self.user).values_list('email', 'verified', 'primary'))

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_a_new_address_is_copied_onto_the_account(self):
        response = self.sign_in(an_id_token(email='renamed@geonity.invalid'))

        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'renamed@geonity.invalid')
        self.assertEqual(self.addresses(), [('renamed@geonity.invalid', True, True)])

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_a_second_address_of_the_account_goes_with_the_old_one(self):
        EmailAddress.objects.create(user=self.user, email='second@geonity.invalid', verified=True)

        self.sign_in(an_id_token(email='renamed@geonity.invalid'))

        self.assertEqual(self.addresses(), [('renamed@geonity.invalid', True, True)])
        self.assertFalse(EmailAddress.objects.filter(email='second@geonity.invalid').exists())

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_the_copied_address_signs_in_to_nothing_else(self):
        # The old address is no longer this account's, so somebody who arrives with it later
        # gets an account of their own.
        self.sign_in(an_id_token(email='renamed@geonity.invalid'))

        response = self.sign_in(an_id_token(sub='another-person', email=SAYS['email']))

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(User.objects.count(), 2)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_with_the_setting_off_the_address_stays_as_it_was(self):
        self.sign_in(an_id_token(email='renamed@geonity.invalid'))

        self.user.refresh_from_db()
        self.assertEqual(self.user.email, SAYS['email'])
        self.assertEqual(self.addresses(), [(SAYS['email'], True, True)])

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_the_same_address_in_other_letter_case_changes_nothing(self):
        self.sign_in(an_id_token(email=SAYS['email'].upper()))

        self.user.refresh_from_db()
        self.assertEqual(self.user.email, SAYS['email'])
        self.assertEqual(self.addresses(), [(SAYS['email'], True, True)])

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_the_same_address_gets_its_confirmed_row_back_after_staff_deleted_it(self):
        EmailAddress.objects.filter(user=self.user).delete()

        response = self.sign_in(an_id_token(email=SAYS['email']))

        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, SAYS['email'])
        self.assertEqual(self.addresses(), [(SAYS['email'], True, True)])

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_an_address_another_account_holds_in_any_letter_case_changes_nothing(self):
        other = User.objects.create_user('veteran', 'Taken@geonity.invalid', 'a-password')

        with self.assertLogs('geonity', 'WARNING') as logged:
            response = self.sign_in(an_id_token(email='taken@geonity.invalid'))

        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, SAYS['email'])
        self.assertEqual(self.addresses(), [(SAYS['email'], True, True)])
        [line] = logged.output
        self.assertIn(f'user {self.user.pk}', line)
        self.assertIn(f'user {other.pk}', line)
        self.assertNotIn('taken@', line.lower())

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_an_address_another_account_holds_only_in_allauths_table_changes_nothing(self):
        other = User.objects.create_user('veteran', 'veteran@geonity.invalid', 'a-password')
        EmailAddress.objects.create(user=other, email='taken@geonity.invalid', verified=False, primary=False)

        with self.assertLogs('geonity', 'WARNING'):
            self.sign_in(an_id_token(email='taken@geonity.invalid'))

        self.user.refresh_from_db()
        self.assertEqual(self.user.email, SAYS['email'])

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_an_address_another_sign_in_takes_at_the_same_moment_changes_nothing_and_is_logged(self):
        # Another account takes the address after the check and before the write, so the
        # database refuses the write. The rollback also removes the other account's row, so
        # nothing below looks for it.
        other = User.objects.create_user('other', 'other@geonity.invalid', 'a-password-1')
        save = User.save

        def another_sign_in_takes_it_first(user, *args, **kwargs):
            if kwargs.get('update_fields') == ['email']:
                EmailAddress.objects.create(user=other, email='renamed@geonity.invalid', verified=True)
            return save(user, *args, **kwargs)

        with mock.patch.object(User, 'save', autospec=True, side_effect=another_sign_in_takes_it_first), \
                self.assertLogs('geonity', 'WARNING') as logged:
            response = self.sign_in(an_id_token(email='renamed@geonity.invalid'))

        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, SAYS['email'])
        self.assertEqual(self.addresses(), [(SAYS['email'], True, True)])
        self.assertIn(f'user {self.user.pk}', logged.output[0])
        self.assertNotIn('renamed', logged.output[0])

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_an_address_the_service_did_not_confirm_changes_nothing(self):
        with self.assertLogs('geonity', 'WARNING'):
            self.sign_in(an_id_token(email='renamed@geonity.invalid', email_verified=False))

        self.user.refresh_from_db()
        self.assertEqual(self.user.email, SAYS['email'])
        self.assertEqual(self.addresses(), [(SAYS['email'], True, True)])


@override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
class AnAddressAlreadyInUse(SignInCase):
    """Somebody who already signs in here with a password, arriving with the same address,
    while linking is off.

    They get no second account, and nothing connects the two.
    """

    def setUp(self):
        super().setUp()
        self.veteran = User.objects.create_user('veteran', SAYS['email'], 'the-password-they-had')
        EmailAddress.objects.create(user=self.veteran, email=SAYS['email'], verified=True, primary=True)

    def test_it_is_refused_with_a_reason_the_web_app_can_show(self):
        response = self.sign_in()

        self.assertEqual(response.status_code, 400, response.content)
        self.assertNotIn('key', response.json())
        # Under `email`, which nothing posted here carries, so the web app can tell
        # this refusal from the others whatever language the message is in.
        self.assertEqual(list(response.json()), ['email'])

    def test_it_says_to_sign_in_with_the_password_the_account_still_has(self):
        [message] = self.sign_in(language='en').json()['email']

        self.assertIn('password', message)

    def test_it_creates_nothing_and_connects_nothing(self):
        self.sign_in()

        self.assertEqual(list(User.objects.values_list('username', flat=True)), ['veteran'])
        self.assertFalse(SocialAccount.objects.exists())

    def test_the_existing_account_still_signs_in_with_its_password(self):
        self.sign_in()

        response = APIClient().post(
            '/api/users/authentication/login/',
            {'email': SAYS['email'], 'password': 'the-password-they-had'}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(SignInToken.objects.get(key=response.json()['key']).user, self.veteran)


LINK = '/api/users/auth/ibercivis/link/'


@override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
class LinkingAnAccountThatAlreadyHoldsTheAddress(SignInCase):
    """Somebody who already has an account here, arriving with its confirmed address.

    They are asked first. Only an answer links the two, and the account keeps
    everything it had.
    """

    def setUp(self):
        super().setUp()
        self.veteran = User.objects.create_user('veteran', SAYS['email'], 'the-password-they-had')
        EmailAddress.objects.create(user=self.veteran, email=SAYS['email'], verified=True, primary=True)

    def offer(self, **posted):
        response = self.sign_in(**posted)
        self.assertEqual(response.status_code, 202, response.content)
        return response.json()

    def test_the_arrival_is_offered_the_link_and_nothing_is_written(self):
        offer = self.offer()

        self.assertEqual(offer['email'], SAYS['email'])
        self.assertTrue(offer['link_ticket'])
        self.assertNotIn('key', offer)
        self.assertFalse(SignInToken.objects.exists())
        self.assertFalse(SocialAccount.objects.exists())
        self.assertEqual(list(User.objects.values_list('username', flat=True)), ['veteran'])

    def accept(self, offer, wording=None):
        wording = wording or offer['wording']['version']
        return APIClient().post(
            LINK, {'link_ticket': offer['link_ticket'], 'wording': wording}, format='json',
        )

    def test_the_offer_carries_the_text_to_show_in_the_language_asked_for(self):
        wording = self.offer(language='en')['wording']

        self.assertEqual(wording['version'], WORDING_VERSION)
        self.assertEqual(wording['title'], 'Link your Geonity account?')
        self.assertIn(SAYS['email'], wording['body'])
        self.assertEqual(wording['accept'], 'Link my account')
        self.assertEqual(wording['decline'], 'No, thanks')
        self.assertTrue(wording['terms'])
        self.assertTrue(wording['decline_note'])

    def test_without_a_language_asked_for_the_text_is_spanish(self):
        self.assertEqual(self.offer(language=None)['wording']['accept'], 'Vincular mi cuenta')

    def test_accepting_signs_in_to_the_account_that_already_existed(self):
        response = self.accept(self.offer())

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(SignInToken.objects.get(key=response.json()['key']).user, self.veteran)
        me = self.me(response.json()['key'])
        self.assertEqual(me['email'], SAYS['email'])
        self.assertEqual(me['ibercivis_account_id'], IBERCIVIS_ACCOUNT_ID)
        self.assertEqual(User.objects.count(), 1)

    def test_the_account_keeps_its_projects_and_its_profile(self):
        project = Project.objects.create(creator=self.veteran, name='Aves', description={})
        profile = Profile.objects.get(user=self.veteran)

        self.accept(self.offer())

        project.refresh_from_db()
        self.assertEqual(project.creator, self.veteran)
        self.assertEqual(Profile.objects.get(user=self.veteran).pk, profile.pk)

    def test_an_offer_made_before_the_text_changed_is_recorded_with_the_text_it_carried(self):
        offer = self.offer()

        with mock.patch('users.account_link.WORDING_VERSION', 'a-newer-wording'):
            response = self.accept(offer)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(SocialAccount.objects.get().link_acceptance.wording, WORDING_VERSION)

    def test_accepting_is_recorded_with_the_wording_shown(self):
        self.accept(self.offer())

        [account] = SocialAccount.objects.filter(user=self.veteran)
        self.assertEqual((account.provider, account.uid), ('ibercivis', IBERCIVIS_ACCOUNT_ID))
        self.assertEqual(account.link_acceptance.wording, WORDING_VERSION)
        self.assertIsNotNone(account.link_acceptance.accepted_at)

    def test_the_linked_account_stores_what_an_account_the_sign_in_creates_stores(self):
        self.accept(self.offer(id_token=an_id_token(identity_provider='google')))

        self.assertEqual(SocialAccount.objects.get().extra_data, {'id_token': {
            'sub': IBERCIVIS_ACCOUNT_ID,
            'voperson_id': IBERCIVIS_ACCOUNT_ID,
            'email': SAYS['email'],
            'email_verified': True,
        }})

    def test_the_next_sign_in_lands_on_the_account_without_asking_again(self):
        self.accept(self.offer())

        response = self.sign_in()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(SignInToken.objects.get(key=response.json()['key']).user, self.veteran)

    def test_linking_leaves_the_password_as_it_was(self):
        # The setting closes the password sign-in, and turning it off opens it again
        # (users/test_ibercivis_account_only.py), so the password has to survive the link.
        self.accept(self.offer())

        with override_settings(IBERCIVIS_ACCOUNT_ONLY=False):
            response = APIClient().post(
                '/api/users/authentication/login/',
                {'email': SAYS['email'], 'password': 'the-password-they-had'}, format='json',
            )
        self.assertEqual(response.status_code, 200, response.content)

    def assert_refused(self, response):
        self.assertEqual(response.status_code, 400, response.content)
        self.assertNotIn('key', response.json())
        self.assertFalse(SignInToken.objects.exists())
        self.assertFalse(SocialAccount.objects.exists())

    def test_an_address_two_accounts_hold_in_different_letter_case_is_refused(self):
        User.objects.create_user('twin', SAYS['email'].upper(), 'another-password')

        response = self.sign_in()

        self.assert_refused(response)
        # Under `email`, as when linking is off: the clients show what it says.
        self.assertEqual(list(response.json()), ['email'])

    def test_a_refused_address_says_where_to_ask_and_not_to_use_a_password(self):
        EmailAddress.objects.filter(user=self.veteran).update(verified=False)

        [message] = self.sign_in(language='en').json()['email']

        # Linking is on once the password sign-in has closed, so a password opens nothing.
        self.assertIn('info@ibercivis.es', message)
        self.assertNotIn('password', message)

    def test_an_address_another_account_holds_only_in_allauths_table_is_refused(self):
        twin = User.objects.create_user('twin', 'twin@geonity.invalid', 'another-password')
        EmailAddress.objects.create(user=twin, email=SAYS['email'].upper(), verified=False)

        self.assert_refused(self.sign_in())

    def test_an_address_the_service_did_not_confirm_is_refused(self):
        self.assert_refused(self.sign_in(an_id_token(email_verified=False)))

    def test_an_address_the_service_said_nothing_about_is_refused(self):
        self.assert_refused(self.sign_in(an_id_token(email_verified=None)))

    def test_an_address_never_confirmed_here_is_refused(self):
        EmailAddress.objects.filter(user=self.veteran).update(verified=False)

        self.assert_refused(self.sign_in())

    def test_an_address_confirmed_only_on_another_row_is_refused(self):
        # `auth_user.email` says the address; allauth's table confirms a different one.
        EmailAddress.objects.filter(user=self.veteran).update(email='elsewhere@geonity.invalid')

        self.assert_refused(self.sign_in())

    def test_an_inactive_account_is_refused(self):
        User.objects.filter(pk=self.veteran.pk).update(is_active=False)

        self.assert_refused(self.sign_in())

    def test_an_account_already_linked_to_another_ibercivis_account_is_refused(self):
        self.accept(self.offer())

        response = self.sign_in(an_id_token(sub='another-person@ibercivis.es'))

        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(SocialAccount.objects.get().uid, IBERCIVIS_ACCOUNT_ID)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_with_linking_off_the_arrival_is_refused_as_before(self):
        response = self.sign_in()

        self.assert_refused(response)
        self.assertEqual(list(response.json()), ['email'])

    def test_a_case_variant_of_the_address_is_offered_the_same_account(self):
        response = self.sign_in(an_id_token(email=SAYS['email'].upper()))

        self.assertEqual(response.status_code, 202, response.content)
        self.assertEqual(self.accept(response.json()).status_code, 200)
        self.assertEqual(SocialAccount.objects.get().user, self.veteran)

    def test_an_acceptance_of_other_wording_is_refused(self):
        response = self.accept(self.offer(), wording='an-older-wording')

        self.assert_refused(response)
        self.assertIn('wording', response.json())

    def test_an_altered_offer_is_refused(self):
        offer = self.offer()

        self.assert_refused(self.accept({**offer, 'link_ticket': offer['link_ticket'][:-4] + 'AAAA'}))

    def test_an_offer_answered_too_late_is_refused(self):
        offer = self.offer()

        with mock.patch('time.time', return_value=time.time() + 301):
            response = self.accept(offer)

        self.assert_refused(response)

    def test_an_address_unconfirmed_while_the_step_was_open_is_refused(self):
        offer = self.offer()
        EmailAddress.objects.filter(user=self.veteran).update(verified=False)

        self.assert_refused(self.accept(offer))

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_an_offer_answered_after_linking_was_switched_off_is_refused(self):
        with override_settings(IBERCIVIS_ACCOUNT_ONLY=True):
            offer = self.offer()

        self.assert_refused(self.accept(offer))

    def test_an_offer_links_once(self):
        offer = self.offer()

        self.assertEqual(self.accept(offer).status_code, 200)
        self.assertEqual(self.accept(offer).status_code, 400)
        self.assertEqual(SocialAccount.objects.count(), 1)
        self.assertEqual(SignInToken.objects.count(), 1)

    def test_an_ibercivis_account_links_one_account_only(self):
        other = User.objects.create_user('other', 'other@geonity.invalid', 'another-password')
        EmailAddress.objects.create(user=other, email='other@geonity.invalid', verified=True, primary=True)
        first = self.offer()
        second = self.offer(id_token=an_id_token(email='other@geonity.invalid'))

        self.assertEqual(self.accept(first).status_code, 200)
        response = self.accept(second)

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('non_field_errors', response.json())
        self.assertEqual(SocialAccount.objects.get().user, self.veteran)

    def test_on_the_web_the_sign_out_is_kept_as_after_any_sign_in(self):
        key = self.accept(self.offer()).json()['key']

        sign_out = IbercivisAccountSignOut.objects.get(token_id=key)
        self.assertTrue(sign_out.url.startswith(END_SESSION_ENDPOINT))

    def test_from_the_mobile_app_no_sign_out_is_kept(self):
        response = self.accept(self.offer(redirect_uri=MOBILE_REDIRECT_URI))

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(IbercivisAccountSignOut.objects.exists())

    def test_on_the_web_accepting_signs_in_with_a_browser_token(self):
        key = self.accept(self.offer(redirect_uri=REDIRECT_URI)).json()['key']

        self.assertEqual(SignInToken.objects.get(key=key).client, SignInToken.Client.BROWSER)

    def test_from_the_mobile_app_accepting_signs_in_with_a_phone_token(self):
        # The app posts only the ticket and the wording's version, with no callback, so the
        # ticket is what remembers where the sign-in began.
        key = self.accept(self.offer(redirect_uri=MOBILE_REDIRECT_URI)).json()['key']

        self.assertEqual(SignInToken.objects.get(key=key).client, SignInToken.Client.PHONE)


class WhoAmI(SignInCase):
    """`/api/users/authentication/user/` names the Ibercivis account a user is, if any."""

    def test_an_account_from_an_ibercivis_sign_in_shows_its_identifier(self):
        self.assertEqual(self.me(self.sign_in().json()['key'])['ibercivis_account_id'], IBERCIVIS_ACCOUNT_ID)

    def test_an_account_with_only_a_password_shows_none(self):
        user = User.objects.create_user('veteran', 'veteran@geonity.invalid', 'a-password')

        self.assertIsNone(self.me(SignInToken.objects.create(user=user).key)['ibercivis_account_id'])

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_it_says_when_the_address_is_changed_in_the_ibercivis_account(self):
        self.assertIs(self.me(self.sign_in().json()['key'])['ibercivis_account_only'], True)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_it_says_when_the_address_is_not(self):
        self.assertIs(self.me(self.sign_in().json()['key'])['ibercivis_account_only'], False)
