"""What `IBERCIVIS_ACCOUNT_ONLY` closes, and what it leaves as it was when it is off.

The rule is in `users/ibercivis_account_only.py`. Each way in below is tried once with the
setting on and once with it off, so that reopening is shown as plainly as closing.
"""
from datetime import datetime, timedelta
from io import StringIO
from unittest import mock
from urllib.parse import urlsplit

import responses
from allauth.account.forms import default_token_generator as allauth_token_generator
from allauth.account.models import EmailAddress, EmailConfirmation, EmailConfirmationHMAC
from allauth.account.utils import user_pk_to_url_str
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator as django_token_generator
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import URLResolver, get_resolver
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.test import APIClient

from project.models import Project
from users.ibercivis_account_only import CLOSED, CODE, is_closed
from users.models import SignInToken
from users.test_ibercivis_account_sign_in import SAYS, SignInCase

WHO_AM_I = '/api/users/authentication/user/'

PASSWORD = 'their-own-password-1'
GOOGLE_USERINFO = 'https://www.googleapis.com/oauth2/v2/userinfo'
NEW_PASSWORD = 'a-new-and-long-enough-password'


def a_person(email='someone@geonity.invalid', *, verified=True, **extra):
    person = User.objects.create_user(
        username=email.split('@')[0], email=email, password=PASSWORD, **extra,
    )
    EmailAddress.objects.create(user=person, email=email, verified=verified, primary=True)
    return person


class AWayIn:
    """One way in. A subclass says how to try it, and what trying it does when it is open."""

    #: What the closed way in answers. Two routes answer 400 with `detail` alone, for the mobile
    #: builds already installed: see REFUSED_WITH_A_NOTICE in users/ibercivis_account_only.py.
    closed_status = 403

    def attempt(self):
        raise NotImplementedError

    def assert_it_worked(self, response):
        raise NotImplementedError

    def assert_nothing_happened(self):
        raise NotImplementedError

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_is_refused_with_the_setting_on(self):
        response = self.attempt()

        self.assertEqual(response.status_code, self.closed_status, response.content)
        if self.closed_status == 403:
            self.assertEqual(response.json()['code'], CODE)
        else:
            self.assertEqual(list(response.json()), ['detail'])
        self.assertIn('Ibercivis', response.json()['detail'])
        self.assert_nothing_happened()

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_works_again_with_the_setting_off(self):
        self.assert_it_worked(self.attempt())


class SigningInWithAPassword(AWayIn, TestCase):
    """The password sign-in."""

    def setUp(self):
        self.person = a_person()

    def attempt(self):
        return APIClient().post(
            '/api/users/authentication/login/',
            {'email': 'someone@geonity.invalid', 'password': PASSWORD}, format='json',
        )

    def assert_it_worked(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(SignInToken.objects.get(key=response.json()['key']).user, self.person)

    def assert_nothing_happened(self):
        self.assertFalse(SignInToken.objects.exists())


class Registering(AWayIn, TestCase):
    """Registration, which mobile builds already installed still post to."""

    closed_status = 400

    def attempt(self):
        return APIClient().post(
            '/api/users/registration/',
            {'email': 'newcomer@geonity.invalid', 'password1': NEW_PASSWORD, 'password2': NEW_PASSWORD},
            format='json',
        )

    def assert_it_worked(self, response):
        self.assertEqual(response.status_code, 201, response.content)
        self.assertTrue(User.objects.filter(email='newcomer@geonity.invalid').exists())

    def assert_nothing_happened(self):
        self.assertFalse(User.objects.exists())
        self.assertEqual(mail.outbox, [])


class ConfirmingAnAddress(AWayIn, TestCase):
    """The last step of registering."""

    def setUp(self):
        self.person = a_person(verified=False)
        self.address = EmailAddress.objects.get(user=self.person)

    def attempt(self):
        return APIClient().post(
            '/api/users/registration/verify-email/',
            {'key': EmailConfirmationHMAC(self.address).key}, format='json',
        )

    def assert_it_worked(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        self.address.refresh_from_db()
        self.assertTrue(self.address.verified)

    def assert_nothing_happened(self):
        self.address.refresh_from_db()
        self.assertFalse(self.address.verified)


class ConfirmingAnAddressFromTheMailedLink(ConfirmingAnAddress):
    """The link in the confirmation mail opens a page of this API, which asks
    before it confirms, so a mail client's preview confirms nothing."""

    def attempt(self):
        return self.client.post(f'/api/users/activate-account/{EmailConfirmationHMAC(self.address).key}/')

    def assert_it_worked(self, response):
        self.address.refresh_from_db()
        self.assertTrue(self.address.verified)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_works_again_with_the_setting_off(self):
        # The page confirms by posting to this API over HTTP, which a test has no server for.
        with mock.patch('users.api.views.requests.post', side_effect=self.post_in_process):
            super().test_works_again_with_the_setting_off()

    def post_in_process(self, url, data):
        return self.client.post(url.replace('http://localhost:8000', ''), data)


class AskingForTheConfirmationMailAgain(AWayIn, TestCase):

    def setUp(self):
        # allauth counts in the cache, which outlives the test database.
        patcher = mock.patch('allauth.core.ratelimit.consume', return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        a_person(verified=False)

    def attempt(self):
        return APIClient().post(
            '/api/users/registration/resend-email/', {'email': 'someone@geonity.invalid'}, format='json',
        )

    def assert_it_worked(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(mail.outbox), 1)

    def assert_nothing_happened(self):
        self.assertEqual(mail.outbox, [])


class AskingForAPasswordReset(AWayIn, TestCase):
    """The "forgot your password" screen of the web app and of the mobile app."""

    closed_status = 400

    def setUp(self):
        a_person()

    def attempt(self):
        return APIClient().post(
            '/api/users/authentication/password/reset/', {'email': 'someone@geonity.invalid'}, format='json',
        )

    def assert_it_worked(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(mail.outbox), 1)

    def assert_nothing_happened(self):
        self.assertEqual(mail.outbox, [])


class FollowingAPasswordResetLink(AWayIn, TestCase):
    """The link the reset mail carries, posted by a client. One mailed before the
    setting went on is refused, and the password it would replace stays."""

    def setUp(self):
        self.person = a_person()

    def attempt(self):
        return APIClient().post(
            '/api/users/authentication/password/reset/confirm/',
            {'uid': user_pk_to_url_str(self.person),
             'token': allauth_token_generator.make_token(self.person),
             'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD},
            format='json',
        )

    def assert_it_worked(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        self.person.refresh_from_db()
        self.assertTrue(self.person.check_password(NEW_PASSWORD))

    def assert_nothing_happened(self):
        self.person.refresh_from_db()
        self.assertTrue(self.person.check_password(PASSWORD))


class FollowingAPasswordResetLinkInItsOwnAddress(FollowingAPasswordResetLink):
    """The same, with the link's two parts in the address of the route."""

    def attempt(self):
        uid = user_pk_to_url_str(self.person)
        token = allauth_token_generator.make_token(self.person)
        return APIClient().post(
            f'/api/users/authentication/password/reset/confirm/{uid}/{token}',
            {'uid': uid, 'token': token, 'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD},
            format='json',
        )


class TheResetPageOfThisAPI(TestCase):
    """`email_recovery/`, whose form posts the reset link."""

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_is_refused_with_the_setting_on(self):
        self.assertEqual(self.client.get('/api/users/email_recovery/?resetUrl=x').status_code, 403)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_works_again_with_the_setting_off(self):
        self.assertEqual(self.client.get('/api/users/email_recovery/?resetUrl=x').status_code, 200)


class ChangingAPassword(AWayIn, TestCase):
    """Signed in, an account with no password tries to set one."""

    def setUp(self):
        self.person = a_person()
        self.person.set_unusable_password()
        self.person.save()
        self.api = APIClient()
        self.api.credentials(HTTP_AUTHORIZATION=f'Token {SignInToken.objects.create(user=self.person).key}')

    def attempt(self):
        return self.api.post(
            '/api/users/authentication/password/change/',
            {'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD}, format='json',
        )

    def assert_it_worked(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        self.person.refresh_from_db()
        self.assertTrue(self.person.check_password(NEW_PASSWORD))

    def assert_nothing_happened(self):
        self.person.refresh_from_db()
        self.assertFalse(self.person.has_usable_password())


class DjangosOwnPagesUnderThePasswordReset(TestCase):
    """`django.contrib.auth.urls`, mounted under the password reset."""

    PREFIX = '/api/users/authentication/password/reset/'

    def setUp(self):
        self.person = a_person(is_staff=True)

    def sign_in(self):
        return self.client.post(f'{self.PREFIX}login/', {'username': 'someone', 'password': PASSWORD})

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_its_sign_in_opens_no_session_with_the_setting_on(self):
        response = self.sign_in()

        self.assertEqual(response.status_code, 403)
        self.assertNotIn(SESSION_KEY, self.client.session)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_its_sign_in_opens_a_session_again_with_the_setting_off(self):
        self.sign_in()

        self.assertEqual(self.client.session[SESSION_KEY], str(self.person.pk))

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_every_page_is_refused_with_the_setting_on(self):
        uid = urlsafe_base64_encode(force_bytes(self.person.pk))
        token = django_token_generator.make_token(self.person)
        for page in ('login/', 'password_reset/', 'password_change/', f'reset/{uid}/{token}/'):
            with self.subTest(page):
                self.assertEqual(self.client.get(f'{self.PREFIX}{page}').status_code, 403)


class SigningInWithGoogle(AWayIn, TestCase):
    """Geonity's own Google sign-in."""

    def setUp(self):
        self.google = responses.RequestsMock(assert_all_requests_are_fired=False)
        self.google.start()
        self.addCleanup(self.google.stop)
        self.addCleanup(self.google.reset)
        self.google.get(GOOGLE_USERINFO, json={
            'id': '1234567890', 'email': 'someone@geonity.invalid', 'verified_email': True,
        })

    def attempt(self):
        return APIClient().post('/api/users/auth/google/', {'access_token': 'a-google-token'}, format='json')

    def assert_it_worked(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(SignInToken.objects.filter(key=response.json()['key']).exists())

    def assert_nothing_happened(self):
        self.assertFalse(SignInToken.objects.exists())
        self.assertEqual(len(self.google.calls), 0)


class AllauthsOwnPages(TestCase):
    """Everything under `/accounts/`: allauth's own sign-in, sign-up, password
    reset and Google pages. No client links to them, and each signs somebody in."""

    PAGES = [
        '/accounts/login/',
        '/accounts/signup/',
        '/accounts/password/reset/',
        '/accounts/google/login/',
        '/accounts/3rdparty/signup/',
    ]

    def setUp(self):
        self.person = a_person()

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_every_page_is_refused_with_the_setting_on(self):
        for page in self.PAGES:
            with self.subTest(page):
                self.assertEqual(self.client.get(page).status_code, 403)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_its_password_form_signs_nobody_in(self):
        response = self.client.post(
            '/accounts/login/', {'login': 'someone@geonity.invalid', 'password': PASSWORD},
        )

        self.assertEqual(response.status_code, 403)
        self.assertNotIn(SESSION_KEY, self.client.session)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_its_password_form_works_again_with_the_setting_off(self):
        self.client.post('/accounts/login/', {'login': 'someone@geonity.invalid', 'password': PASSWORD})

        self.assertEqual(self.client.session[SESSION_KEY], str(self.person.pk))


CHANGE_EMAIL = '/accounts/email/'


class ChangingTheAddressOnAllauthsPage(TestCase):
    """allauth's `/accounts/email/` adds an address, removes one, and makes one the main one."""

    def setUp(self):
        self.user = User.objects.create_user('veteran', 'veteran@geonity.invalid', 'a-password')
        EmailAddress.objects.create(
            user=self.user, email='veteran@geonity.invalid', verified=True, primary=True,
        )
        self.client.force_login(self.user)

    def add_an_address(self):
        return self.client.post(CHANGE_EMAIL, {'action_add': '', 'email': 'other@geonity.invalid'})

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_with_the_setting_off_the_page_adds_an_address_as_before(self):
        self.assertEqual(self.client.get(CHANGE_EMAIL).status_code, 200)

        self.add_an_address()

        self.assertTrue(EmailAddress.objects.filter(user=self.user, email='other@geonity.invalid').exists())

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_with_the_setting_on_the_page_is_refused(self):
        response = self.client.get(CHANGE_EMAIL)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['code'], 'ibercivis_account_only')

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_with_the_setting_on_no_address_is_added(self):
        response = self.add_an_address()

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            list(EmailAddress.objects.filter(user=self.user).values_list('email', flat=True)),
            ['veteran@geonity.invalid'],
        )


class TheAddressInTheAdmin(TestCase):
    """Staff change an address in the Django admin: the user form, and allauth's addresses."""

    def setUp(self):
        self.user = User.objects.create_user('veteran', 'veteran@geonity.invalid', 'a-password')
        self.address = EmailAddress.objects.create(
            user=self.user, email='veteran@geonity.invalid', verified=True, primary=True,
        )
        self.client.force_login(User.objects.create_superuser('staff', 'staff@geonity.invalid', 'x'))

    def change_the_user_s_address(self):
        return self.client.post(f'/admin/auth/user/{self.user.pk}/change/', {
            'username': 'veteran', 'email': 'other@geonity.invalid', 'is_active': 'on',
            'date_joined_0': '2026-01-01', 'date_joined_1': '00:00:00',
            # The list of the person's sign-ins, here empty.
            'sign_in_tokens-TOTAL_FORMS': '0', 'sign_in_tokens-INITIAL_FORMS': '0',
        })

    def change_allauth_s_address(self):
        return self.client.post(f'/admin/account/emailaddress/{self.address.pk}/change/', {
            'user': self.user.pk, 'email': 'other@geonity.invalid', 'verified': 'on', 'primary': 'on',
        })

    def editable(self, url, field):
        form = self.client.get(url).context['adminform'].form
        return field in form.fields

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_with_the_setting_off_staff_change_the_address_as_before(self):
        self.assertTrue(self.editable(f'/admin/auth/user/{self.user.pk}/change/', 'email'))
        self.assertTrue(self.editable(f'/admin/account/emailaddress/{self.address.pk}/change/', 'email'))

        self.assertEqual(self.change_the_user_s_address().status_code, 302)
        self.assertEqual(self.change_allauth_s_address().status_code, 302)

        self.user.refresh_from_db()
        self.address.refresh_from_db()
        self.assertEqual((self.user.email, self.address.email), ('other@geonity.invalid',) * 2)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_with_the_setting_on_the_user_form_shows_the_address_read_only(self):
        self.assertFalse(self.editable(f'/admin/auth/user/{self.user.pk}/change/', 'email'))

        self.change_the_user_s_address()

        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'veteran@geonity.invalid')

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_with_the_setting_on_allauth_s_address_is_read_only(self):
        url = f'/admin/account/emailaddress/{self.address.pk}/change/'
        for field in ('email', 'user', 'verified', 'primary'):
            self.assertFalse(self.editable(url, field), field)

        self.change_allauth_s_address()

        self.address.refresh_from_db()
        self.assertEqual((self.address.email, self.address.user), ('veteran@geonity.invalid', self.user))

    def actions(self):
        return self.client.get('/admin/account/emailaddress/').context['action_form'].fields['action'].choices

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_with_the_setting_on_staff_cannot_mark_an_address_confirmed(self):
        # The check before an existing account is offered reads `verified`.
        self.assertNotIn('make_verified', dict(self.actions()))

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_with_the_setting_off_staff_mark_an_address_confirmed_as_before(self):
        self.assertIn('make_verified', dict(self.actions()))
        self.assertTrue(self.editable(f'/admin/account/emailaddress/{self.address.pk}/change/', 'verified'))

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_with_the_setting_on_staff_add_no_address(self):
        self.assertEqual(self.client.get('/admin/account/emailaddress/add/').status_code, 403)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_with_the_setting_off_staff_add_an_address_as_before(self):
        self.assertEqual(self.client.get('/admin/account/emailaddress/add/').status_code, 200)


class SettingAPasswordInTheAdmin(TestCase):
    """The admin's form that sets another account's password. It asks for no old
    password, so an account with none, such as one an Ibercivis account created,
    could get one that works the moment the setting is off."""

    def setUp(self):
        self.user = User.objects.create_user('newcomer', 'newcomer@geonity.invalid')
        self.client.force_login(User.objects.create_superuser('staff', 'staff@geonity.invalid', 'x'))

    def set_a_password(self):
        return self.client.post(f'/admin/auth/user/{self.user.pk}/password/', {
            'password1': 'Quiet-Lantern-47', 'password2': 'Quiet-Lantern-47',
        })

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_with_the_setting_on_staff_set_no_password(self):
        self.assertEqual(self.set_a_password().status_code, 403)

        self.user.refresh_from_db()
        self.assertFalse(self.user.has_usable_password())

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_with_the_setting_off_staff_set_one_as_before(self):
        self.assertEqual(self.set_a_password().status_code, 302)

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('Quiet-Lantern-47'))


class AddingAnAccountInTheAdmin(TestCase):
    """The admin's form that creates an account sets its password too."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('staff', 'staff@geonity.invalid', 'x'))

    def add_an_account(self):
        return self.client.post('/admin/auth/user/add/', {
            'username': 'newcomer', 'usable_password': 'true',
            'password1': 'Quiet-Lantern-47', 'password2': 'Quiet-Lantern-47',
        })

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_with_the_setting_on_staff_add_no_account(self):
        self.assertEqual(self.add_an_account().status_code, 403)

        self.assertFalse(User.objects.filter(username='newcomer').exists())

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_with_the_setting_off_staff_add_one_as_before(self):
        self.assertEqual(self.add_an_account().status_code, 302)

        self.assertTrue(User.objects.get(username='newcomer').check_password('Quiet-Lantern-47'))


class StaffAtTheAdmin(TestCase):
    """The admin's password form."""

    def setUp(self):
        self.staff = a_person('staff@geonity.invalid', is_staff=True)

    def password_form(self):
        return self.client.post(
            '/admin/login/?next=/admin/',
            {'username': self.staff.username, 'password': PASSWORD, 'next': '/admin/'},
        )

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_the_password_form_is_refused_and_says_how_staff_get_in(self):
        page = self.client.get('/admin/login/?next=/admin/')
        response = self.password_form()

        self.assertEqual(page.status_code, 403)
        self.assertContains(page, 'admin_sign_in_link', status_code=403)
        self.assertNotContains(page, 'type="password"', status_code=403)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(SESSION_KEY, self.client.session)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_the_password_form_works_again_with_the_setting_off(self):
        response = self.password_form()

        self.assertRedirects(response, '/admin/', fetch_redirect_response=False)
        self.assertEqual(self.client.get('/admin/').status_code, 200)


@override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
class AnAdminSignInLinkFromTheServer(TestCase):
    """`manage.py admin_sign_in_link`, how staff reach the admin with the setting
    on. It takes the address a staff member knows rather than a username."""

    def setUp(self):
        self.staff = a_person('staff@geonity.invalid', is_staff=True)

    def link(self, who='staff@geonity.invalid'):
        out = StringIO()
        call_command('admin_sign_in_link', who, stdout=out)
        url = next(word for word in out.getvalue().split() if word.startswith('http'))
        return urlsplit(url).path

    def follow(self, link):
        return self.client.post(link)

    def test_the_link_opens_the_admin_as_that_staff_member(self):
        response = self.follow(self.link())

        self.assertRedirects(response, '/admin/', fetch_redirect_response=False)
        admin = self.client.get('/admin/')
        self.assertEqual(admin.status_code, 200)
        self.assertEqual(admin.context['user'], self.staff)

    @override_settings(BASE_URL='https://api.geonity.invalid/')
    def test_it_names_this_apis_address(self):
        out = StringIO()
        call_command('admin_sign_in_link', 'staff@geonity.invalid', stdout=out)

        self.assertIn('https://api.geonity.invalid/admin/sign-in/', out.getvalue())

    def test_opening_the_link_only_asks(self):
        """A mail client's or a chat's preview signs nobody in, and does not use the link up."""
        link = self.link()

        page = self.client.get(link)

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '<form method="post"')
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertEqual(self.follow(link).status_code, 302)

    def test_the_username_works_too(self):
        self.assertEqual(self.follow(self.link(self.staff.username)).status_code, 302)

    def test_it_works_once(self):
        link = self.link()
        self.follow(link)
        self.client.logout()

        again = self.follow(link)

        self.assertEqual(again.status_code, 403)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_it_expires_after_ten_minutes(self):
        link = self.link()
        later = datetime.now() + timedelta(minutes=11)

        # Naive local time, which is what Django's token generator reads.
        with mock.patch('users.admin_sign_in_link.AdminSignInLinkGenerator._now', return_value=later):
            response = self.follow(link)

        self.assertEqual(response.status_code, 403)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_a_password_reset_token_is_not_a_link(self):
        uid = self.link().split('/')[-3]
        reset_token = django_token_generator.make_token(self.staff)

        response = self.follow(f'/admin/sign-in/{uid}/{reset_token}/')

        self.assertEqual(response.status_code, 403)

    def test_a_link_with_an_account_number_too_large_does_nothing(self):
        token = self.link().split('/')[-2]
        uid = urlsafe_base64_encode(b'999999999999999999999')

        response = self.follow(f'/admin/sign-in/{uid}/{token}/')

        self.assertEqual(response.status_code, 403)

    def test_it_is_not_made_for_an_account_that_is_not_staff(self):
        a_person('volunteer@geonity.invalid')

        with self.assertRaises(CommandError):
            self.link('volunteer@geonity.invalid')

    def test_it_is_not_made_when_two_staff_accounts_have_the_address(self):
        User.objects.create_user('staff2', 'Staff@geonity.invalid', PASSWORD, is_staff=True)

        with self.assertRaises(CommandError):
            self.link('staff@geonity.invalid')

    def test_it_is_not_made_for_an_empty_address(self):
        User.objects.create_user('staff2', '', PASSWORD, is_staff=True)

        with self.assertRaises(CommandError):
            self.link('')

    def test_a_link_for_an_account_made_inactive_does_nothing(self):
        link = self.link()
        User.objects.filter(pk=self.staff.pk).update(is_active=False)

        self.assertEqual(self.follow(link).status_code, 403)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_a_link_for_somebody_who_stopped_being_staff_does_nothing(self):
        link = self.link()
        User.objects.filter(pk=self.staff.pk).update(is_staff=False)

        self.assertEqual(self.follow(link).status_code, 403)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_it_is_not_made_while_the_admin_takes_a_password(self):
        with override_settings(IBERCIVIS_ACCOUNT_ONLY=False), self.assertRaises(CommandError):
            self.link()

    def test_a_link_does_nothing_while_the_admin_takes_a_password(self):
        link = self.link()

        with override_settings(IBERCIVIS_ACCOUNT_ONLY=False):
            asked = self.client.get(link)
            followed = self.follow(link)

        self.assertEqual(asked.status_code, 404)
        self.assertEqual(followed.status_code, 404)
        self.assertNotIn(SESSION_KEY, self.client.session)


SIGN_IN_OPTIONS = '/api/users/authentication/sign-in-options/'


class TheClientsAskWhichWaysInAreOpen(TestCase):
    """`GET /api/users/authentication/sign-in-options/`, read before anybody signs
    in: by the web app and the admin panel before they show a password form, the
    reset page or the Google button, and by the sign-in screen of the mobile app."""

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_it_says_so_when_only_an_ibercivis_account_signs_in(self):
        response = APIClient().get(SIGN_IN_OPTIONS)

        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()['ibercivis_account_only'], True)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
    def test_and_when_not(self):
        response = APIClient().get(SIGN_IN_OPTIONS)

        self.assertIs(response.json()['ibercivis_account_only'], False)

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_a_token_that_no_longer_exists_does_not_stop_it_answering(self):
        """A client that was signed in before the revocation still sends its token."""
        response = APIClient().get(SIGN_IN_OPTIONS, HTTP_AUTHORIZATION='Token revoked-long-ago')

        self.assertEqual(response.status_code, 200)


@override_settings(IBERCIVIS_ACCOUNT_ONLY=False)
class EndingEverySignIn(SignInCase):
    """`manage.py end_every_sign_in`: every API token, session and stored
    confirmation link issued before it, refused after it."""

    def setUp(self):
        super().setUp()
        self.person = a_person()
        self.staff = a_person('staff@geonity.invalid', is_staff=True)

    def signed_in_with_a_password(self):
        response = APIClient().post(
            '/api/users/authentication/login/',
            {'email': 'someone@geonity.invalid', 'password': PASSWORD}, format='json',
        )
        return response.json()['key']

    def end_every_sign_in(self):
        out = StringIO()
        call_command('end_every_sign_in', stdout=out)
        return out.getvalue()

    def test_an_api_token_issued_before_is_refused_after(self):
        key = self.signed_in_with_a_password()
        with override_settings(IBERCIVIS_ACCOUNT_ONLY=True):
            self.end_every_sign_in()

            response = APIClient().get(WHO_AM_I, HTTP_AUTHORIZATION=f'Token {key}')

        self.assertEqual(response.status_code, 401, response.content)

    def test_a_token_from_an_ibercivis_sign_in_before_is_refused_after(self):
        key = self.sign_in().json()['key']
        with override_settings(IBERCIVIS_ACCOUNT_ONLY=True):
            self.end_every_sign_in()

            response = APIClient().get(WHO_AM_I, HTTP_AUTHORIZATION=f'Token {key}')

        self.assertEqual(response.status_code, 401, response.content)

    def test_a_session_opened_before_is_refused_after(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get('/admin/').status_code, 200)
        with override_settings(IBERCIVIS_ACCOUNT_ONLY=True):
            self.end_every_sign_in()

            response = self.client.get('/admin/')

        self.assertEqual(response.status_code, 302)

    def test_a_stored_confirmation_link_is_deleted(self):
        unconfirmed = a_person('newcomer@geonity.invalid', verified=False)
        confirmation = EmailConfirmation.create(EmailAddress.objects.get(user=unconfirmed))
        with override_settings(IBERCIVIS_ACCOUNT_ONLY=True):
            self.end_every_sign_in()

        self.assertFalse(EmailConfirmation.objects.filter(pk=confirmation.pk).exists())

    def test_an_ibercivis_sign_in_after_it_gets_a_token_that_works(self):
        with override_settings(IBERCIVIS_ACCOUNT_ONLY=True):
            self.end_every_sign_in()
            response = self.sign_in()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.me(response.json()['key'])['email'], SAYS['email'])

    def test_it_says_what_it_ended(self):
        self.signed_in_with_a_password()
        self.client.force_login(self.staff)
        with override_settings(IBERCIVIS_ACCOUNT_ONLY=True):
            out = self.end_every_sign_in()

        self.assertIn('1 API tokens', out)
        # The password sign-in opens a session as well as the token (dj-rest-auth's
        # REST_SESSION_LOGIN), and the staff member has one in the admin.
        self.assertIn('2 sessions', out)

    def test_it_refuses_to_run_while_the_other_ways_in_are_open(self):
        """Ending every sign-in first would leave a moment in which somebody signs
        in with a password and keeps a token that survives."""
        key = self.signed_in_with_a_password()

        with self.assertRaises(CommandError):
            self.end_every_sign_in()

        self.assertTrue(SignInToken.objects.filter(key=key).exists())

    def test_no_password_is_touched(self):
        before = User.objects.get(pk=self.person.pk).password
        with override_settings(IBERCIVIS_ACCOUNT_ONLY=True):
            self.end_every_sign_in()

        self.assertEqual(User.objects.get(pk=self.person.pk).password, before)

    def test_a_projects_anonymous_contribution_token_is_left_as_it_was(self):
        """The token in a QR belongs to a project, not to a person."""
        token = Project.objects.create(name='A project', description='', creator=self.person).anonymous_token
        with override_settings(IBERCIVIS_ACCOUNT_ONLY=True):
            self.end_every_sign_in()

        self.assertTrue(Project.objects.filter(anonymous_token=token).exists())


#: Routes that stay open with the setting on, each with the reason it is not a way in.
OPEN_WITH_THE_SETTING_ON = {
    'ibercivis_account_login': 'the way in that remains',
    'ibercivis_account_link': 'the step that links an existing account to it',
    'admin-sign-in-link': 'takes only a link printed by a shell on the server',
    'rest_logout': 'ends a sign-in',
    'sign-in-options': 'says whether this setting is on',
    'minimum-app-build': 'says which builds of the mobile app are too old, and signs nobody in',
    'update-notice-cover': 'a picture',
    'schema': 'the API description',
    'swagger-ui': 'the API description',
    'rest_user_details': "the signed-in account's own details, which set no password",
    'recovery_success': 'a page that says a password was reset, and resets nothing',
    'newsletter-unsubscribe': "the newsletter mail's link, which unsubscribes and signs nobody in",
}

#: Geonity's own data, and the uploaded files. Read by anybody; writing needs an
#: account, or a project's anonymous contribution token. Nothing in these
#: modules signs anybody in.
ANONYMOUS_READING = ('project.', 'organizations.', 'markers.', 'django.views.static')

#: Views that need an account without saying so in DRF's terms.
NEEDS_STAFF = ('admin:',)

#: The sign-in libraries. A route of theirs can set a credential for an account
#: already signed in, as `rest_password_change` does, so each one is decided
#: even when it needs an account.
SIGN_IN_LIBRARIES = ('dj_rest_auth.', 'allauth.', 'django.contrib.auth.')


def every_route(resolver=None, prefix='', namespace=''):
    for pattern in (resolver or get_resolver()).url_patterns:
        if isinstance(pattern, URLResolver):
            inner = namespace + (f'{pattern.namespace}:' if pattern.namespace else '')
            yield from every_route(pattern, prefix + str(pattern.pattern), inner)
        else:
            route = prefix + str(pattern.pattern)
            name = namespace + (pattern.name or route)
            yield name, route, pattern.callback


def needs_an_account(name, callback):
    if name.startswith(NEEDS_STAFF):
        return name != 'admin:login'
    if callback.__module__.startswith(SIGN_IN_LIBRARIES):
        return False
    view = getattr(callback, 'cls', None)
    return view is not None and any(
        issubclass(permission, (IsAuthenticated, IsAdminUser))
        for permission in view.permission_classes
    )


class TheInventory(TestCase):
    """Every route reachable without an account, and every route of the sign-in
    libraries, is either closed by the setting or listed above as no way in. A
    route added later that is neither fails here until somebody decides which
    it is."""

    def test_every_route_without_an_account_is_closed_or_named(self):
        undecided = sorted({
            f'{name}  {route}' for name, route, callback in every_route()
            if not needs_an_account(name, callback)
            and not callback.__module__.startswith(ANONYMOUS_READING)
            and not is_closed(name, route)
            and name not in OPEN_WITH_THE_SETTING_ON
        })

        self.assertEqual(undecided, [])

    def test_everything_named_still_exists(self):
        """So that a route renamed by a library upgrade is noticed, rather than
        its old name sitting in the list protecting nothing."""
        names = {name for name, _route, _callback in every_route()}

        self.assertEqual(sorted(CLOSED - names), [])
        self.assertEqual(sorted(set(OPEN_WITH_THE_SETTING_ON) - names), [])
