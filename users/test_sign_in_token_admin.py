"""Staff sign a person out of one client, such as a lost phone, from that
person's page in the admin.
"""
import re
from datetime import timedelta

from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.admin.utils import display_for_value
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from users.models import IbercivisAccountSignOut, SignInToken


class SignInTokensInTheAdmin(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser('staff', 'staff@geonity.invalid', 'pass'))
        self.person = User.objects.create_user('ada', 'ada@geonity.invalid', 'pass')
        self.phone = SignInToken.objects.create(user=self.person, client=SignInToken.Client.PHONE)
        self.browser = SignInToken.objects.create(user=self.person, client=SignInToken.Client.BROWSER)
        self.page = reverse('admin:auth_user_change', args=[self.person.pk])

    def save_page_deleting(self, page, token):
        """Posts the person's page back as a browser would, with `token`'s row ticked."""
        form = page.context['adminform'].form
        data = {name: value for name, value in form.initial.items() if value is not None}
        for name in ('last_login', 'groups', 'user_permissions'):
            data.pop(name, None)
        data.update(
            date_joined_0=self.person.date_joined.strftime('%Y-%m-%d'),
            date_joined_1=self.person.date_joined.strftime('%H:%M:%S'),
        )
        html = page.content.decode()
        for name, value in re.findall(r'<input type="hidden" name="(sign_in_tokens-[^"]+)" value="([^"]*)"', html):
            data[name] = value
        row = re.search(rf'name="sign_in_tokens-(\d+)-key" value="{token.key}"', html).group(1)
        data[f'sign_in_tokens-{row}-DELETE'] = 'on'
        response = self.client.post(self.page, data)
        self.assertEqual(response.status_code, 302, response.context and response.context['errors'])

    def test_the_person_s_page_lists_their_sign_ins_and_links_no_key(self):
        response = self.client.get(self.page)

        for client in ('Móvil', 'Navegador'):
            self.assertContains(response, f'<td class="field-client"><p>{client}</p></td>', html=True)
        self.assertContains(response, '<td class="field-created">', count=2)
        # Only a phone's use is recorded.
        last_uses = re.findall(r'<td class="field-last_use">\s*<p>(.*?)</p>', response.content.decode())
        self.assertCountEqual(last_uses, [display_for_value(self.phone.last_used, '-'), '-'])
        for token in (self.phone, self.browser):
            # Once, in the row's hidden field.
            self.assertContains(response, token.key, count=1)
            self.assertRegex(
                response.content.decode(),
                rf'<input type="hidden" name="sign_in_tokens-\d+-key" value="{token.key}"',
            )

    def test_an_expired_sign_in_is_not_listed(self):
        now = timezone.now()
        old_browser = SignInToken.objects.create(
            user=self.person, client=SignInToken.Client.BROWSER,
            created=now - settings.SIGN_IN_TOKEN_BROWSER_LIFETIME - timedelta(seconds=1),
        )
        idle_phone = SignInToken.objects.create(
            user=self.person, client=SignInToken.Client.PHONE,
            last_used=now - settings.SIGN_IN_TOKEN_PHONE_IDLE_LIFETIME - timedelta(seconds=1),
        )

        response = self.client.get(self.page)

        for token in (old_browser, idle_phone):
            self.assertNotContains(response, token.key)
        for token in (self.phone, self.browser):
            self.assertContains(response, token.key)

    def page_seen_by_staff_with(self, *codenames):
        staff = User.objects.create_user('+'.join(codenames), password='pass', is_staff=True)
        staff.user_permissions.set(Permission.objects.filter(codename__in=codenames))
        self.client.force_login(staff)
        return self.client.get(self.page)

    def test_only_staff_who_can_sign_a_client_out_see_the_list(self):
        for codenames in (
            ('view_user', 'view_signintoken'),
            ('change_user', 'view_signintoken'),
            ('view_user', 'delete_signintoken'),
        ):
            with self.subTest(codenames):
                response = self.page_seen_by_staff_with(*codenames)

                self.assertContains(response, 'ada')
                self.assertNotContains(response, self.phone.key)

        response = self.page_seen_by_staff_with('change_user', 'delete_signintoken')

        self.assertContains(response, self.phone.key, count=1)
        self.assertContains(response, 'type="checkbox" name="sign_in_tokens-', count=2)

    def test_deleting_a_sign_in_there_signs_out_that_client_only(self):
        for token in (self.phone, self.browser):
            IbercivisAccountSignOut.objects.create(token=token, url='https://account.invalid/logout')

        self.save_page_deleting(self.client.get(self.page), self.phone)

        self.assertEqual(list(SignInToken.objects.values_list('key', flat=True)), [self.browser.key])
        self.assertEqual(
            list(IbercivisAccountSignOut.objects.values_list('token_id', flat=True)), [self.browser.key],
        )

    def test_a_sign_in_while_the_page_is_open_does_not_change_which_token_is_deleted(self):
        page = self.client.get(self.page)
        # Sorted first, it would take the phone's row if rows were matched by position.
        newer = SignInToken.objects.create(key='0' * 40, user=self.person, client=SignInToken.Client.BROWSER)

        self.save_page_deleting(page, self.phone)

        self.assertEqual(
            sorted(SignInToken.objects.values_list('key', flat=True)), sorted([self.browser.key, newer.key]),
        )

    def test_the_admin_log_does_not_keep_the_key(self):
        self.save_page_deleting(self.client.get(self.page), self.phone)

        entry = LogEntry.objects.get()
        self.assertNotIn(self.phone.key, entry.change_message)
        self.assertIn('sesión iniciada “Sesión de ada (Móvil)”', entry.get_change_message())

    def test_the_page_that_confirms_deleting_the_person_shows_no_key(self):
        IbercivisAccountSignOut.objects.create(token=self.phone, url='https://account.invalid/logout')

        response = self.client.get(reverse('admin:auth_user_delete', args=[self.person.pk]))

        self.assertContains(response, 'Sesión de ada (Móvil)')
        self.assertNotContains(response, self.phone.key)

    def test_drf_s_empty_tokens_page_is_gone(self):
        response = self.client.get('/admin/authtoken/tokenproxy/')

        self.assertEqual(response.status_code, 404)
