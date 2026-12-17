"""A Django session is signed out 10 hours after signing in, as a browser's
sign-in token is. The rule is in `users/session_lifetime.py`.

The clock is moved by patching `timezone.now`, which the session store reads
for its own expiry too, so these cases see what a browser would.

Where a case saves the session on every request, it is because every save is
the moment Django counts the session's expiry from again. Without the saves the
store would expire the session by itself, and the case would not need the rule.
"""
from datetime import timedelta
from unittest import mock

from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from users.models import SignInToken
from users.session_lifetime import SIGNED_IN_AT

ADMIN = '/admin/'
ADMIN_SIGN_IN = '/admin/login/'
API_SIGN_IN = '/api/users/authentication/login/'
PASSWORD = 'their-own-password'

TEN_HOURS = timedelta(hours=10)
NEARLY_TEN_HOURS = TEN_HOURS - timedelta(minutes=1)


class Clock:
    def __init__(self, case):
        self.now = timezone.now()
        patcher = mock.patch('django.utils.timezone.now', side_effect=lambda: self.now)
        patcher.start()
        case.addCleanup(patcher.stop)

    def tick(self, delta):
        self.now += delta


class AnAdminSession(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            'staff', 'staff@geonity.invalid', PASSWORD, is_staff=True, is_superuser=True,
        )
        EmailAddress.objects.create(user=self.staff, email=self.staff.email, verified=True, primary=True)
        self.clock = Clock(self)

    def sign_in(self):
        response = self.client.post(ADMIN_SIGN_IN, {'username': 'staff', 'password': PASSWORD, 'next': ADMIN})
        self.assertRedirects(response, ADMIN)

    def assert_signed_in(self):
        self.assertEqual(self.client.get(ADMIN).status_code, 200)

    def assert_signed_out(self):
        self.assertRedirects(self.client.get(ADMIN), f'{ADMIN_SIGN_IN}?next={ADMIN}')

    def test_a_minute_short_of_ten_hours_it_is_still_signed_in(self):
        self.sign_in()
        self.clock.tick(NEARLY_TEN_HOURS)

        self.assert_signed_in()

    def test_ten_hours_after_signing_in_it_is_signed_out(self):
        self.sign_in()
        self.clock.tick(TEN_HOURS)

        self.assert_signed_out()

    @override_settings(SESSION_SAVE_EVERY_REQUEST=True)
    def test_requests_that_save_the_session_do_not_make_it_last_longer(self):
        self.sign_in()
        for _ in range(9):
            self.clock.tick(timedelta(hours=1))
            self.assert_signed_in()
        self.clock.tick(timedelta(hours=1))

        self.assert_signed_out()

    def test_a_session_signed_in_before_this_rule_ends_ten_hours_after_its_next_request(self):
        # As it was saved then: Django's default of two weeks, and no note of when it was
        # signed in. `force_login` goes round the middleware.
        with override_settings(SESSION_COOKIE_AGE=60 * 60 * 24 * 14):
            self.client.force_login(self.staff)
        self.assertNotIn(SIGNED_IN_AT, self.client.session)

        self.clock.tick(timedelta(days=3))
        self.assert_signed_in()
        self.clock.tick(TEN_HOURS)

        self.assert_signed_out()

    @override_settings(SESSION_SAVE_EVERY_REQUEST=True)
    def test_the_session_an_api_sign_in_opens_ends_at_ten_hours_too(self):
        # The session `users/session_lifetime.py` says every sign-in opens beside the token.
        response = self.client.post(
            API_SIGN_IN, {'email': self.staff.email, 'password': PASSWORD}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 200, response.content)
        for _ in range(9):
            self.clock.tick(timedelta(hours=1))
            self.assert_signed_in()
        self.clock.tick(timedelta(hours=1))

        self.assert_signed_out()


class ARequestWithoutASession(TestCase):
    """The rule reads a session only where one exists, so a request without one
    is not marked as varying with its cookies, and a cache may keep the answer."""

    def assert_no_vary_cookie(self, response):
        self.assertNotIn('cookie', response.get('Vary', '').lower())

    def test_an_anonymous_api_request(self):
        self.assert_no_vary_cookie(self.client.get('/api/users/authentication/user/'))

    def test_a_request_with_a_token(self):
        user = User.objects.create_user('volunteer', 'volunteer@geonity.invalid', PASSWORD)
        token = SignInToken.objects.create(user=user)

        self.assert_no_vary_cookie(
            self.client.get('/api/users/authentication/user/', HTTP_AUTHORIZATION=f'Token {token.key}'),
        )
