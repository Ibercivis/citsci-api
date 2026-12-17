"""`IBERCIVIS_ACCOUNT_ONLY`: an Ibercivis account becomes the only way in.

With the setting on, every route in `CLOSED` answers 403 with the code
`ibercivis_account_only`. With it off, each one works as it did.

Today the setting closes the routes that change the email address of an
account. The address is then the one of the Ibercivis account: it is changed
there, and each sign-in copies it here (`users/ibercivis_account.py`). The API's
own forms already show the address read-only, and the Django admin shows it
read-only too (`users/admin.py`). The other ways in, such as the password
sign-in and registration, are not closed yet.
"""
from django.conf import settings
from django.http import JsonResponse
from django.utils.translation import gettext

#: Every route the setting closes, by URL name.
CLOSED = frozenset({
    # allauth's page to add an address, remove one, or make one the main one. No client uses it.
    'account_email',
})

CODE = 'ibercivis_account_only'


class IbercivisAccountOnlyMiddleware:
    """Answers every route the setting closes with a refusal while it is on."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not settings.IBERCIVIS_ACCOUNT_ONLY or request.resolver_match.view_name not in CLOSED:
            return None
        return JsonResponse({
            'detail': gettext(
                'La dirección de correo de tu cuenta de Geonity se cambia en tu cuenta de Ibercivis.'
            ),
            'code': CODE,
        }, status=403)
