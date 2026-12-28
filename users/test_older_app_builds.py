"""What the API answers to a build of the mobile app that sends no `X-Citsci-App`.

`older_app_builds.py` says why. Each request below is one that such a build
makes, with the headers it sends.
"""
from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from project.models import Project
from users.models import SignInToken

OLDER_BUILD = {'HTTP_USER_AGENT': 'Dart/3.10 (dart:io)', 'HTTP_ACCEPT_LANGUAGE': 'es'}
NEW_RELEASE = {**OLDER_BUILD, 'HTTP_X_CITSCI_APP': 'geonity/1.4.0+15'}
BROWSER = {'HTTP_USER_AGENT': 'Mozilla/5.0', 'HTTP_ACCEPT_LANGUAGE': 'es'}

PROJECTS = '/api/project/'
MY_PROJECTS = '/api/project/my_projects/'
THE_NOTICE = '/api/project/0/'
LOGIN = '/api/users/authentication/login/'
GOOGLE = '/api/users/auth/google/'
WHO_AM_I = '/api/users/authentication/user/'

GOOGLE_PLAY = 'https://play.google.com/store/apps/details?id=es.ibercivis.geonity'
APP_STORE = 'https://apps.apple.com/app/id6478667802'


class OlderBuildCase(TestCase):
    def setUp(self):
        self.person = User.objects.create_user('chiara', 'chiara@geonity.invalid', 'a-password')
        EmailAddress.objects.create(
            user=self.person, email=self.person.email, verified=True, primary=True,
        )
        self.project = Project.objects.create(name='Birds', description='', creator=self.person)
        Project.objects.filter(pk=self.project.pk).update(draft=False)
        self.key = SignInToken.objects.create(
            user=self.person, client=SignInToken.Client.PHONE,
        ).key

    def get(self, path, headers=OLDER_BUILD, key=None):
        return APIClient().get(path, HTTP_AUTHORIZATION=f'Token {key or self.key}', **headers)

    def ids(self, path, headers=OLDER_BUILD):
        return [project['id'] for project in self.get(path, headers).json()]


@override_settings(OLDER_APP_BUILDS_NOTICE=True, IBERCIVIS_ACCOUNT_ONLY=False)
class WhileTheOtherWaysInAreOpen(OlderBuildCase):
    def test_the_notice_is_above_the_projects_of_both_lists(self):
        self.assertEqual(self.ids(PROJECTS), [0, self.project.pk])
        self.assertEqual(self.ids(MY_PROJECTS), [0, self.project.pk])

    def test_it_opens_and_links_to_both_stores(self):
        notice = self.get(THE_NOTICE).json()

        self.assertIn('versión nueva', notice['description']['es'])
        for text in notice['description'].values():
            self.assertIn(GOOGLE_PLAY, text)
            self.assertIn(APP_STORE, text)

    def test_it_takes_no_contribution_and_cannot_be_kept_for_offline_use(self):
        """The app hides the button to contribute when a project has ended, and
        needs the field form's id to keep a project."""
        notice = self.get(THE_NOTICE).json()

        self.assertIs(notice['ended'], True)
        self.assertNotIn('field_form', notice)

    def test_its_cover_is_an_image_in_the_language_of_the_app(self):
        [cover] = self.get(THE_NOTICE).json()['cover']
        image = self.get(cover['image'])

        self.assertTrue(cover['image'].endswith('/es.png'))
        self.assertEqual(image['Content-Type'], 'image/png')
        self.assertTrue(b''.join(image.streaming_content).startswith(b'\x89PNG'))

    def test_a_language_without_a_cover_gets_the_english_one(self):
        [cover] = self.get(THE_NOTICE, {**OLDER_BUILD, 'HTTP_ACCEPT_LANGUAGE': 'nl'}).json()['cover']

        self.assertTrue(cover['image'].endswith('/en.png'))

    def test_a_language_the_api_does_not_have_gets_cover_and_text_in_spanish(self):
        notice = self.get(THE_NOTICE, {**OLDER_BUILD, 'HTTP_ACCEPT_LANGUAGE': 'ca'}).json()

        self.assertTrue(notice['cover'][0]['image'].endswith('/es.png'))
        self.assertEqual(notice['name']['default'], notice['name']['es'])
        self.assertEqual(notice['description']['default'], notice['description']['es'])

    def test_nobody_else_sees_it(self):
        for headers in (NEW_RELEASE, BROWSER):
            self.assertEqual(self.ids(PROJECTS, headers), [self.project.pk])
            self.assertEqual(self.get(THE_NOTICE, headers).status_code, 404)

    def test_everything_else_works_as_it_did(self):
        response = APIClient().post(
            LOGIN, {'email': 'chiara@geonity.invalid', 'password': 'a-password'}, format='json',
            **OLDER_BUILD,
        )

        self.assertEqual(self.get(WHO_AM_I, key=response.json()['key']).json()['pk'], self.person.pk)

    @override_settings(OLDER_APP_BUILDS_NOTICE=False)
    def test_there_is_no_notice_until_somebody_turns_it_on(self):
        self.assertEqual(self.ids(PROJECTS), [self.project.pk])
        self.assertEqual(self.get(THE_NOTICE).status_code, 404)

    def test_a_token_that_was_deleted_still_gets_a_401_and_no_notice(self):
        response = self.get(MY_PROJECTS, key='deleted')

        self.assertEqual(response.status_code, 401)
        self.assertEqual(list(response.json()), ['detail'])

    @override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
    def test_with_both_settings_on_the_notice_is_alone_and_appears_once(self):
        self.assertEqual(self.ids(PROJECTS), [0])
        self.assertEqual(self.ids(MY_PROJECTS), [0])


@override_settings(IBERCIVIS_ACCOUNT_ONLY=True)
class OnceOnlyAnIbercivisAccountIsAccepted(OlderBuildCase):
    #: What the home screen asks for, and the answers it shows as nothing at all.
    EMPTY = [
        '/api/project/drafts/', '/api/project/topics/', '/api/project/countries/',
        '/api/organization/', '/api/users/invitations/',
    ]

    def post(self, path, body=None, headers=OLDER_BUILD):
        return APIClient().post(path, body or {}, format='json', **headers)

    def test_every_sign_in_gets_the_same_answer(self):
        answers = {
            self.post(path, body).content
            for path in (LOGIN, GOOGLE)
            for body in (
                {'email': 'chiara@geonity.invalid', 'password': 'a-password'},
                {'email': 'nobody@geonity.invalid', 'password': 'wrong'},
                {'access_token': 'anything'},
            )
        }

        self.assertEqual(len(answers), 1)
        self.assertEqual(self.post(LOGIN).status_code, 200)

    def test_its_token_is_nobodys(self):
        key = self.post(LOGIN).json()['key']

        self.assertFalse(SignInToken.objects.filter(key=key).exists())
        for headers in (NEW_RELEASE, BROWSER):
            self.assertEqual(self.get(WHO_AM_I, headers, key).status_code, 401)

    def test_the_home_screen_has_the_notice_alone(self):
        """Also with a token that was deleted: an older build answers one 401 by
        going back to its sign-in screen."""
        SignInToken.objects.all().delete()

        self.assertEqual(self.ids(PROJECTS), [0])
        self.assertEqual(self.ids(MY_PROJECTS), [0])
        self.assertEqual([self.get(path).json() for path in self.EMPTY], [[]] * len(self.EMPTY))
        self.assertEqual(self.get(THE_NOTICE).json()['id'], 0)

    def test_who_am_i_skips_the_consent_screen_and_names_nobody(self):
        me = self.get(WHO_AM_I).json()

        self.assertTrue(me['terms_accepted_at'])
        self.assertNotIn('chiara', str(me))

    def test_every_other_request_is_refused_and_none_with_a_401(self):
        """An older build keeps an observation until an upload succeeds, so a 200
        here would delete it from the phone."""
        refused = [
            self.post('/api/observations/'),
            self.post(PROJECTS),
            self.post(f'/api/projects/{self.project.pk}/toggle-like/'),
            self.post('/api/users/consent/'),
            self.get(f'/api/project/{self.project.pk}/'),
            self.get('/api/users/profile/'),
        ]

        self.assertEqual({response.status_code for response in refused}, {403})

    def test_registration_still_answers_with_its_own_notice(self):
        response = self.post('/api/users/registration/', {'email': 'new@geonity.invalid'})

        self.assertEqual(response.status_code, 400)
        self.assertIn('actualízala', response.json()['detail'])

    def test_the_new_release_and_the_browser_are_answered_as_before(self):
        for headers in (NEW_RELEASE, BROWSER):
            self.assertEqual(self.post(LOGIN, headers=headers).status_code, 403)
            self.assertEqual(self.ids(PROJECTS, headers), [self.project.pk])

    def test_the_cover_opens(self):
        [cover] = self.get(THE_NOTICE).json()['cover']

        self.assertEqual(self.get(cover['image']).status_code, 200)
