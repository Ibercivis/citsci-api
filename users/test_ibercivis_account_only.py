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
