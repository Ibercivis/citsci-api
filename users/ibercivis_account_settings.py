"""The Ibercivis account provider, built from the four variables that declare it.

This is a function rather than a block of `settings.py` so a test can read it
without a second interpreter: the settings module runs once, at import, and
changing the environment afterwards changes nothing at all. Here the whole
decision -- which variables are needed, what is refused, and the provider that
comes out -- is called directly.

`citsci-api/settings.py` calls it with those four variables and puts the answer
in SOCIALACCOUNT_PROVIDERS. It sits beside `users/ibercivis_account.py`, which
holds the rest of this way in, and not in the settings package: that directory
is named `citsci-api`, and a hyphen is not a name an `import` statement can
write.
"""
from django.core.exceptions import ImproperlyConfigured

ISSUER = 'IBERCIVIS_ACCOUNT_ISSUER'

# Needed as soon as there is an issuer, because half-configured this way in cannot be diagnosed
# from the outside: an empty client id, secret or callback reaches the service, which refuses the
# token request with nothing said here about which of the three was missing.
NEEDED_WITH_AN_ISSUER = (
    'IBERCIVIS_ACCOUNT_CLIENT_ID',
    'IBERCIVIS_ACCOUNT_CLIENT_SECRET',
    'IBERCIVIS_ACCOUNT_REDIRECT_URI',
)


def ibercivis_account_provider(configuration, provider_id):
    """The `openid_connect` entry for SOCIALACCOUNT_PROVIDERS, or None.

    `configuration` maps each of the four setting names to its value, so a
    refusal can name the ones left unset. The callback is not part of the
    provider -- `users/ibercivis_account.py` reads it from settings when it
    redeems a code -- and is required here because this is where the omission
    can still be caught.

    No issuer means no service to reach, so nothing is declared and the
    deployment is exactly what it was: the endpoint answers 404.
    """
    if not configuration[ISSUER]:
        return None

    unset = [name for name in NEEDED_WITH_AN_ISSUER if not configuration[name]]
    if unset:
        raise ImproperlyConfigured(
            f'{ISSUER} is set, so these are needed too: ' + ', '.join(unset)
        )

    return {
        # Not allauth's default `openid profile email`: the service grants this client only the
        # scopes it was registered with, and refuses the whole request over one it did not. No
        # role or entitlement scope is asked for, so nothing the service sends can decide what
        # somebody may do here.
        'SCOPE': ['openid', 'email'],
        'APPS': [
            {
                'provider_id': provider_id,
                'name': 'Ibercivis',
                'client_id': configuration['IBERCIVIS_ACCOUNT_CLIENT_ID'],
                'secret': configuration['IBERCIVIS_ACCOUNT_CLIENT_SECRET'],
                'settings': {
                    'server_url': configuration[ISSUER],
                    # The account's details come from the ID token, whose signature, issuer,
                    # audience and expiry allauth checks, not from a second request to userinfo.
                    'fetch_userinfo': False,
                },
            },
        ],
    }


def checked_ibercivis_account_only(only, issuer):
    """`IBERCIVIS_ACCOUNT_ONLY`, refused when there is no service to sign in with.

    The setting closes every way in but an Ibercivis account
    (`users/ibercivis_account_only.py`), so on with no issuer nobody could sign
    in at all, and nothing on the outside would say why.
    """
    if only and not issuer:
        raise ImproperlyConfigured(
            f'IBERCIVIS_ACCOUNT_ONLY closes every way in but an Ibercivis account, '
            f'and {ISSUER} is empty, so nobody could sign in.'
        )
    return only
