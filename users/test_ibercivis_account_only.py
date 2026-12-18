"""What `IBERCIVIS_ACCOUNT_ONLY` closes, and what it leaves as it was when it is off.

The rule is in `users/ibercivis_account_only.py`.
"""
from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.test import TestCase, override_settings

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
