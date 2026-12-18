"""`IBERCIVIS_ACCOUNT_ONLY`: an Ibercivis account becomes the only way in.

With the setting on, every route in `CLOSED`, and every route under one of
`CLOSED_UNDER`, answers 403 with the code `ibercivis_account_only`. With it off,
each one works as it did. The inventory in `test_ibercivis_account_only.py` fails
when a new route that needs no account is neither closed nor listed as no way in.

The routes in `NOTICE` answer 400 with `{"detail": <notice>}` and nothing else.
A build of the mobile app already installed shows every value of that answer
to its user, one per line, so a `code` would be a second line nobody can read.
The notice tells them to update the app (R8 in the migration record of
Geonity).

What stays open:

- `POST /api/users/auth/ibercivis/` and its link step, the way in that remains.
  Linking is on whenever the setting is (`users/account_link.py`).
- Everything that needs a signed-in account already.
- The admin's single-use links, in `admin_sign_in_link.py`, which is how staff
  reach the Django admin.
- Anonymous contribution by QR, which signs nobody in.

The clients ask `GET /api/users/authentication/sign-in-options/` which of their
forms to show.
"""
from django.conf import settings
from django.contrib import admin
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

#: Every way in that the setting closes, by URL name.
CLOSED = frozenset({
    # Signing in with a password: the web app, the admin panel and the mobile app.
    'rest_login',
    # Registering, and the confirmation mail that completes it. Confirming an address is closed
    # too: it decides whether an existing account can be linked, and that does not change while
    # the setting is on. The mail's link opens `activate-account`, which confirms through
    # `account_confirm_email`; the last of these is dj-rest-auth's placeholder for the same link.
    'rest_register',
    'rest_verify_email',
    'rest_resend_email',
    'activate-account',
    'account_confirm_email',
    'account_email_verification_sent',
    # The page a reset mail once opened. Its form posts the link to a route under CLOSED_UNDER.
    'email_recovery',
    # Geonity's own Google sign-in: the web app, the admin panel and the Android build.
    'google_login',
    # The admin's password form.
    'admin:login',
})

#: Whole groups of routes, by the start of their address.
CLOSED_UNDER = (
    # allauth's own pages: its sign-in, sign-up, password reset, provider buttons and the page
    # that changes the address. No client uses them, and each one signs somebody in.
    'accounts/',
    # Resetting a password, which is signing in by another name, and changing one. Changing needs
    # a token and no old password, so an account with none, such as one an Ibercivis account
    # created, could set one that works the moment the setting is off. Django's own
    # `django.contrib.auth.urls` is mounted here too: its sign-in opens a session, which the
    # Django admin accepts.
    'api/users/authentication/password/',
)

#: The routes whose refusal a mobile build already installed shows as it comes.
NOTICE = frozenset({'rest_register', 'rest_password_reset'})

CODE = 'ibercivis_account_only'


def _message(view_name):
    if view_name in NOTICE:
        return gettext(
            'Geonity ya no admite registro ni contraseñas propias. Para entrar, usa tu cuenta '
            'Ibercivis con el correo electrónico de tu cuenta de Geonity. Si usas la aplicación '
            'móvil, actualízala.'
        )
    if view_name == 'account_email':
        return gettext('La dirección de correo de tu cuenta de Geonity se cambia en tu cuenta de Ibercivis.')
    return gettext(
        'Geonity ya no admite contraseñas, registro ni Google propios. '
        'Inicia sesión con tu cuenta Ibercivis, con el correo electrónico de tu cuenta de Geonity.'
    )


def is_closed(view_name, route):
    return view_name in CLOSED or route.startswith(CLOSED_UNDER)


class IbercivisAccountOnlyMiddleware:
    """Answers every route the setting closes with a refusal while it is on."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        view_name = match.view_name
        if not settings.IBERCIVIS_ACCOUNT_ONLY or not is_closed(view_name, match.route):
            return None
        if view_name == 'admin:login':
            return render(request, 'admin/ibercivis_account_only.html', {
                **admin.site.each_context(request),
                'title': 'Iniciar sesión',
            }, status=403)
        if view_name in NOTICE:
            return JsonResponse({'detail': _message(view_name)}, status=400)
        return JsonResponse({'detail': _message(view_name), 'code': CODE}, status=403)


class SignInOptionsView(APIView):
    """
    GET /api/users/authentication/sign-in-options/

    Response: `{"ibercivis_account_only": true}` while the setting is on. A
    client reads it before anybody signs in, to decide whether to show the
    password form, registration, the password reset and the Google button.
    "Who am I" answers the same field, but only to a signed-in account.
    """
    permission_classes = [AllowAny]
    # A client signed in before the tokens were revoked still sends its token,
    # and would be answered 401 instead of being told which forms to show.
    authentication_classes = []

    def get(self, request):
        return Response({'ibercivis_account_only': settings.IBERCIVIS_ACCOUNT_ONLY})
