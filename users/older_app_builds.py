"""How the API tells the older builds of the mobile app to update.

Builds published before the app sent `X-Citsci-App` never ask for the oldest
build accepted (`minimum_app_build.py`), so nothing stops them at launch. They
show the list of projects, and what they show there is what this API sends. So
a project that does not exist, `NOTICE_ID`, tells their users to update.

- `OLDER_APP_BUILDS_NOTICE` puts it above the real projects. Everything else
  works as it did.
- `IBERCIVIS_ACCOUNT_ONLY` sends it alone, without the real projects. The app
  still adds the projects that its user downloaded for offline use. These builds
  cannot sign in with an Ibercivis account, and a refused password would only
  say that the password is wrong.

With `IBERCIVIS_ACCOUNT_ONLY` on, the only API view that an older build reaches
is the notice's cover. `ibercivis_account_only.py` refuses the registration and
the password reset with a notice of its own. So:

- The password and the Google sign-in answer everybody with `NOBODYS_TOKEN`,
  without looking at what was sent. It is no row of `SignInToken`, and nobody
  signs in with it. A newer build that finds it on the phone gets a 401.
- What the home screen asks for answers 200, whatever the token: one 401 sends
  an older build back to its sign-in screen.
- Everything else is refused with a 403. An older build deletes an observation
  kept on the phone once an upload succeeds, so no write here may succeed.
"""
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404, JsonResponse
from django.urls import reverse
from django.utils.translation import get_language

from users.authentication import FLUTTER_USER_AGENT_PREFIX, MOBILE_APP_HEADER

#: No project has it: the ids in the database start at 1.
NOTICE_ID = 0

NOBODYS_TOKEN = 'update-the-app'

GOOGLE_PLAY = 'https://play.google.com/store/apps/details?id=es.ibercivis.geonity'
APP_STORE = 'https://apps.apple.com/app/id6478667802'

COVERS = Path(__file__).resolve().parent / 'update_notice_covers'

NAME = {
    'es': 'Actualiza Geonity',
    'en': 'Update Geonity',
    'it': 'Aggiorna Geonity',
    'pt': 'Atualiza o Geonity',
}

_LINKS = f'<p><a href="{GOOGLE_PLAY}">Android: Google Play</a></p><p><a href="{APP_STORE}">iPhone: App Store</a></p>'

DESCRIPTION = {
    'es': (
        '<p>Hay una versión nueva de Geonity. Instálala para seguir usando la aplicación.</p>'
        f'{_LINKS}'
        '<p>No desinstales esta versión: actualízala. Si la desinstalas, pierdes las observaciones '
        'que aún no se han enviado.</p>'
    ),
    'en': (
        '<p>There is a new version of Geonity. Install it to keep using the app.</p>'
        f'{_LINKS}'
        '<p>Do not uninstall this version: update it. If you uninstall it, you lose the '
        'observations that have not been sent yet.</p>'
    ),
    'it': (
        '<p>È disponibile una nuova versione di Geonity. Installala per continuare a usare l’app.</p>'
        f'{_LINKS}'
        '<p>Non disinstallare questa versione: aggiornala. Se la disinstalli, perdi le osservazioni '
        'non ancora inviate.</p>'
    ),
    'pt': (
        '<p>Há uma nova versão do Geonity. Instala-a para continuares a usar a aplicação.</p>'
        f'{_LINKS}'
        '<p>Não desinstales esta versão: atualiza-a. Se a desinstalares, perdes as observações '
        'que ainda não foram enviadas.</p>'
    ),
}

#: The two lists of the home screen that show projects.
PROJECT_LISTS = frozenset({'project_list_create', 'my_projects'})

#: What else the home screen asks for. It shows nothing for an empty list.
EMPTY_LISTS = frozenset({
    'draft_projects', 'project-topics-list', 'project-countries', 'organization-list', 'all-invitations',
})

SIGN_INS = frozenset({'rest_login', 'google_login'})

#: Not answered here. While the setting is on, `ibercivis_account_only.py` refuses the first two.
NOT_ANSWERED_HERE = frozenset({'rest_register', 'rest_password_reset', 'update-notice-cover'})


def is_older_build(request):
    return (
        request.headers.get('User-Agent', '').startswith(FLUTTER_USER_AGENT_PREFIX)
        and not request.headers.get(MOBILE_APP_HEADER)
    )


def the_notice(request):
    """The project that does not exist, as the list and the detail both answer it.

    It has ended, so the app offers no way to contribute. It has no `field_form`,
    without which the app cannot keep it for offline use.
    """
    language = get_language()
    if language not in NAME:
        language = 'en'
    cover = reverse('update-notice-cover', args=[language])
    return {
        'id': NOTICE_ID,
        'name': {**NAME, 'default': NAME[language]},
        'description': {**DESCRIPTION, 'default': DESCRIPTION[language]},
        'cover': [{'image': request.build_absolute_uri(cover)}],
        'creator': None,
        'organizations': [],
        'topic': [],
        'countries': [],
        'is_global': True,
        'is_private': False,
        'private_data': True,
        'draft': False,
        'ended': True,
    }


def _answer_while_closed(request, match):
    """What an older build gets while only an Ibercivis account is accepted."""
    name = match.view_name
    if request.method == 'POST' and name in SIGN_INS:
        return JsonResponse({'key': NOBODYS_TOKEN})
    if request.method == 'GET':
        if name in PROJECT_LISTS:
            return JsonResponse([the_notice(request)], safe=False)
        if name in EMPTY_LISTS:
            return JsonResponse([], safe=False)
        if name == 'rest_user_details':
            # Without a date here the app opens its consent screen, which it cannot leave.
            return JsonResponse({
                'pk': 0, 'username': '', 'email': '', 'terms_accepted_at': '2000-01-01T00:00:00Z',
            })
    return JsonResponse({'detail': NAME.get(get_language(), NAME['en'])}, status=403)


class OlderAppBuildsMiddleware:
    """Goes before `IbercivisAccountOnlyMiddleware`, which would refuse the sign-ins."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if not is_older_build(request) or not match.route.startswith('api/') or match.view_name in NOT_ANSWERED_HERE:
            return None
        closed = settings.IBERCIVIS_ACCOUNT_ONLY
        if (
            (closed or settings.OLDER_APP_BUILDS_NOTICE)
            and request.method == 'GET'
            and match.view_name == 'project_retrieve_update_destroy'
            and view_kwargs['pk'] == NOTICE_ID
        ):
            return JsonResponse(the_notice(request))
        return _answer_while_closed(request, match) if closed else None

    def process_template_response(self, request, response):
        """Adds the notice to the real projects, before the answer is written out."""
        match = request.resolver_match
        if (
            settings.OLDER_APP_BUILDS_NOTICE
            and request.method == 'GET'
            and response.status_code == 200
            and match is not None
            and match.view_name in PROJECT_LISTS
            and is_older_build(request)
        ):
            response.data = [the_notice(request), *response.data]
        return response


def update_notice_cover(request, language):
    """The notice's cover: the app shows it on the list, where the description is not."""
    if language not in NAME:
        raise Http404
    return FileResponse((COVERS / f'{language}.png').open('rb'), content_type='image/png')
