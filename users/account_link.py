"""A first Ibercivis account sign-in at an address an account here already holds.

The person is asked before anything is written. `POST /api/users/auth/ibercivis/`
answers 202 with an offer instead of a token, and only
`POST /api/users/auth/ibercivis/link/`, carrying that offer back, connects the
Ibercivis account to the existing one and signs in. The account is not re-keyed:
its projects, observations, memberships and profile stay where they are.

Off unless `IBERCIVIS_ACCOUNT_ONLY` is on. Off, such an arrival is refused as
it always was. That setting is also meant to close this site's other ways in,
but that is not built yet: today it turns on only the link. LOCAL-DEV.md says
when it is meant to be turned on.

What the offer carries between the two requests -- which account, the claims the
service vouched for, where to sign out, the version of the text shown -- travels
inside it, encrypted, rather than being kept here: a person who walks away leaves
nothing behind.

The step's text is sent with the offer, in the request's language, and the
clients show it as it comes. A mobile app already installed cannot be updated,
so whatever it shows has to come from here.
"""
import base64
import json

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext, gettext_lazy as _
from rest_framework import serializers

from users.models import IbercivisAccountLink

# dj-rest-auth's own message, so it translates the same way. Every refusal here
# answers with it: an account here holds the address, and no second one is made.
ADDRESS_IN_USE = _('User is already registered with this e-mail address.')

# How long an offer can be answered, in seconds.
OFFER_LIFETIME = 300

# Names the text `link_wording` returns. The acceptance records it, so what somebody agreed to can
# be read back after the text changes: give it a new value with any change to that text, in any
# language. A placeholder until the wording shared by the Ibercivis sites is agreed.
WORDING_VERSION = '2026-12-placeholder'


def link_wording(email):
    """The step's text in the active language, and the version it is."""
    return {
        'version': WORDING_VERSION,
        'title': gettext('¿Vincular tu cuenta de Geonity?'),
        'body': gettext(
            'Ya hay una cuenta de Geonity con %(email)s. Vincúlala a tu cuenta de Ibercivis para '
            'entrar en ella así a partir de ahora, con todos sus proyectos y observaciones.'
        ) % {'email': email},
        # The clients put the links to both documents after it.
        'terms': gettext(
            'Al vincularla aceptas las condiciones de uso y la política de privacidad de Geonity:'
        ),
        'decline_note': gettext(
            'Si no aceptas, no cambia nada: no inicias sesión, esa cuenta queda como está y no se '
            'crea una segunda.'
        ),
        'accept': gettext('Vincular mi cuenta'),
        'decline': gettext('No, gracias'),
    }


def address_in_use_message():
    """What to tell somebody whose arrival an account here refuses, in the active language.

    `IBERCIVIS_ACCOUNT_ONLY` is turned on when the Ibercivis sites close their own sign-ins, so with
    it on there is no password to go back to: an account still refused needs a person to look at it.
    """
    if settings.IBERCIVIS_ACCOUNT_ONLY:
        return gettext(
            'Ya hay una cuenta de Geonity con esta dirección de correo, pero no se puede vincular a '
            'tu cuenta de Ibercivis sin revisarla antes, y no se ha creado otra. Escribe a '
            'info@ibercivis.es para que la revisen.'
        )
    return gettext(
        'Ya hay una cuenta de Geonity con esta dirección de correo, así que no se ha creado otra. '
        'Inicia sesión con esa dirección y su contraseña.'
    )


def account_to_link(claims):
    """The one account that may be linked at the address in `claims`, None if no
    account holds it.

    Raises the refusal when an account holds it but cannot be linked:
    `IBERCIVIS_ACCOUNT_ONLY` is off, the service did not say it confirmed the
    address, two accounts hold it in any letter case, it was never confirmed on
    that account, or that account already has an Ibercivis account. Both tables
    are read, Django's `auth_user` and allauth's `account_emailaddress`, because
    rows made outside allauth reach only `auth_user.email`.
    """
    email = claims['email']
    users = list(get_user_model().objects.filter(email__iexact=email)[:2])
    addresses = EmailAddress.objects.filter(email__iexact=email)
    if not users and not addresses.exists():
        return None
    if (not settings.IBERCIVIS_ACCOUNT_ONLY
            or claims.get('email_verified') is not True
            or len(users) != 1):
        raise serializers.ValidationError(ADDRESS_IN_USE)
    [user] = users
    if (not user.is_active
            or not addresses.filter(user=user, verified=True).exists()
            or addresses.exclude(user=user).exists()
            or SocialAccount.objects.filter(
                user=user, provider=settings.IBERCIVIS_ACCOUNT_PROVIDER,
            ).exists()):
        raise serializers.ValidationError(ADDRESS_IN_USE)
    return user


def _cipher():
    key = salted_hmac('users.account_link', 'offer', algorithm='sha256').digest()
    return Fernet(base64.urlsafe_b64encode(key))


class LinkOffered(Exception):
    """Raised before allauth signs anybody in or creates anything.

    `IbercivisAccountLoginView.post` answers with `offer`.
    """

    def __init__(self, user, claims, sign_out_url, client):
        super().__init__()
        pending = {
            'user': user.pk, 'claims': claims, 'sign_out_url': sign_out_url,
            'wording': WORDING_VERSION, 'client': client,
        }
        self.offer = {
            'link_ticket': _cipher().encrypt(json.dumps(pending).encode()).decode(),
            'email': claims['email'],
            'wording': link_wording(claims['email']),
        }


class AcceptLinkSerializer(serializers.Serializer):
    """The answer to an offer: the ticket, and the version of the wording it carried."""

    link_ticket = serializers.CharField(write_only=True)
    wording = serializers.CharField(write_only=True)

    # Read by `IbercivisAccountLoginView.login`, as on a sign-in.
    sign_out_url = None
    claims = None
    # Read by `AcceptIbercivisAccountLinkView.sign_in_client`.
    client = None

    def validate(self, attrs):
        if not settings.IBERCIVIS_ACCOUNT_ONLY:
            raise serializers.ValidationError(ADDRESS_IN_USE)
        try:
            pending = json.loads(
                _cipher().decrypt(attrs['link_ticket'].encode(), ttl=OFFER_LIFETIME),
            )
        except InvalidToken as refused:
            raise serializers.ValidationError({'link_ticket': [_('Incorrect value')]}) from refused
        if attrs['wording'] != pending['wording']:
            # Not the text this offer carried, so not what the person was shown.
            raise serializers.ValidationError({'wording': [_('Incorrect value')]})

        # Locked, then held to every condition again: the address may have
        # changed hands, or this Ibercivis account linked another account
        # through a second offer, while the step was open.
        claims = pending['claims']
        user = get_user_model().objects.select_for_update().filter(pk=pending['user']).first()
        known = SocialAccount.objects.filter(
            provider=settings.IBERCIVIS_ACCOUNT_PROVIDER, uid=claims['sub'],
        ).exists()
        if user is None or known or account_to_link(claims) != user:
            raise serializers.ValidationError(ADDRESS_IN_USE)

        # The same shape `IbercivisAccountAdapter` gives an account the sign-in creates.
        account = SocialAccount.objects.create(
            user=user, provider=settings.IBERCIVIS_ACCOUNT_PROVIDER,
            uid=claims['sub'], extra_data={'id_token': claims},
        )
        IbercivisAccountLink.objects.create(account=account, wording=pending['wording'])
        self.sign_out_url = pending['sign_out_url']
        self.client = pending['client']
        return {'user': user}
