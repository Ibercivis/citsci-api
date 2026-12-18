"""Signing in with an Ibercivis account: redeeming the code the web app brings back.

allauth ships the OpenID Connect provider and dj-rest-auth ships the view that
redeems an authorization code, as it does for Google. What is here is the part
neither does on its own, and nothing more:

* dj-rest-auth builds the adapter as `adapter_class(request)`, while allauth's
  OpenID Connect adapter also needs the provider's id.
* dj-rest-auth redeems the code without a PKCE verifier. The Ibercivis service
  requires one, because the code was obtained in a browser: allauth's client
  accepts it, and `VerifierForwardingClient` passes it on.
* allauth stores the ID token's payload as it arrives, every claim in it.
  Here only the claims this API names are kept, so what is stored about a
  person does not depend on what the service decides to put in the token.
* dj-rest-auth also accepts a bare `access_token` instead of a code. Here only a
  code is accepted, so every sign-in goes through the token request this API
  makes itself, with its own secret, and the ID token it gets back has its
  signature checked against the service's published keys.
* dj-rest-auth takes the callback from the view. Two clients sign in here: the
  web app at a page of its own and the mobile app at a custom scheme, and the
  token request has to name the one the code was issued to. So the client says
  which, and `IBERCIVIS_ACCOUNT_REDIRECT_URIS` is the closed list it is held to.
* Signing out of the web app ends the session at the service as well, so the
  next Ibercivis sign-in on that browser asks for the password again. The
  service ends it without asking only when it is shown the ID token of that
  browser's own sign-in, and the browser never holds that token. So each web
  sign-in keeps the address to visit, ID token included, against the API token
  it answers with, and the sign-out with that token answers with the address.
* an arrival at an address an account here already holds is either refused or,
  with `IBERCIVIS_ACCOUNT_ONLY` on, offered the link to that account.
  dj-rest-auth refuses it outright, so the decision is taken here, before allauth
  signs anybody in. `users/account_link.py` has the rest.
* with `IBERCIVIS_ACCOUNT_ONLY` on, the address is changed in the Ibercivis
  account and nowhere here, so each sign-in copies it onto the account it signs
  in to. allauth copies it only when it creates the account.
"""
import functools
import logging
from urllib.parse import urlencode, urlsplit

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp
from allauth.socialaccount.providers.oauth2.client import OAuth2Client, OAuth2Error
from allauth.socialaccount.providers.openid_connect.views import OpenIDConnectOAuth2Adapter
from dj_rest_auth.registration.serializers import SocialLoginSerializer
from dj_rest_auth.registration.views import SocialLoginView
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from users.account_link import (
    ADDRESS_IN_USE, AcceptLinkSerializer, LinkOffered, account_to_link, address_in_use_message,
)
from users.api.views import LogoutView
from users.models import IbercivisAccountSignOut, SignInToken

logger = logging.getLogger('geonity')

# The ID token claims kept on the SocialAccount. `sub` is its uid, `email` and
# `email_verified` make its address; `voperson_id` is the same identifier,
# under the name the federation gives it. Nothing else is stored, and in
# particular nothing that says how the person signed in at the service.
KEPT_CLAIMS = ('sub', 'voperson_id', 'email', 'email_verified')


class IbercivisAccountAdapter(OpenIDConnectOAuth2Adapter):
    def __init__(self, request):
        super().__init__(request, settings.IBERCIVIS_ACCOUNT_PROVIDER)

    def complete_login(self, request, app, token, **kwargs):
        # The uid and the address have already been read from the full payload by now.
        login = super().complete_login(request, app, token, **kwargs)
        id_token = login.account.extra_data.get('id_token', {})
        login.account.extra_data = {
            'id_token': {claim: id_token[claim] for claim in KEPT_CLAIMS if claim in id_token},
        }
        return login


def build_sign_out_url(end_session_endpoint, id_token):
    """The service's sign-out, which comes back to the web app's home page.

    `id_token_hint` is what spares the person a page asking whether they want to
    sign out. The address to come back to is the one the service holds for this
    web app, exactly: the origin of its callback, with no trailing slash.
    """
    web_app = urlsplit(settings.IBERCIVIS_ACCOUNT_REDIRECT_URI)
    return end_session_endpoint + '?' + urlencode({
        'id_token_hint': id_token,
        'post_logout_redirect_uri': f'{web_app.scheme}://{web_app.netloc}',
    })


def copy_address(user, claims):
    """Gives `user` the address in `claims`, when the service confirmed it and no other
    account here has it in any letter case. Otherwise changes nothing and writes a log line.

    allauth's rows for the account follow: the old address's row goes, and the new one is the
    main one and confirmed, as on an account the sign-in creates. The local check before a link
    (`users/account_link.py`) reads those rows. If staff deleted the confirmed row in the admin,
    the next sign-in writes it again, even when the address has not changed.
    """
    email = claims.get('email')
    if not email or (
            email.lower() == user.email.lower()
            and EmailAddress.objects.filter(user=user, email__iexact=email, verified=True).exists()):
        return
    if claims.get('email_verified') is not True:
        logger.warning(
            'Ibercivis sign-in: the address of user %s was not changed, because the Ibercivis '
            'account did not say it was confirmed', user.pk,
        )
        return
    holder = (
        get_user_model().objects.filter(email__iexact=email).exclude(pk=user.pk)
        .values_list('pk', flat=True).first()
        or EmailAddress.objects.filter(email__iexact=email).exclude(user=user)
        .values_list('user_id', flat=True).first()
    )
    if holder:
        logger.warning(
            'Ibercivis sign-in: the address of user %s was not changed, because user %s already '
            'has it', user.pk, holder,
        )
        return
    try:
        with transaction.atomic():
            addresses = EmailAddress.objects.filter(user=user)
            addresses.filter(email__iexact=user.email).delete()
            addresses.filter(primary=True).update(primary=False)
            row = addresses.filter(email__iexact=email).first() or EmailAddress(user=user)
            row.email, row.verified, row.primary = email, True, True
            row.save()
            user.email = email
            user.save(update_fields=['email'])
    except IntegrityError:
        # Another account took the address at the same moment.
        logger.warning(
            'Ibercivis sign-in: the address of user %s was not changed, because another account '
            'took it during the sign-in', user.pk,
        )


class VerifierForwardingClient(OAuth2Client):
    def __init__(self, *args, code_verifier, **kwargs):
        super().__init__(*args, **kwargs)
        self.code_verifier = code_verifier

    def get_access_token(self, code, pkce_code_verifier=None, extra_data=None):
        return super().get_access_token(
            code, pkce_code_verifier=self.code_verifier, extra_data=extra_data,
        )


class IbercivisAccountLoginSerializer(SocialLoginSerializer):
    # Removed, so a token obtained anywhere else cannot be handed in instead of a code.
    access_token = None
    id_token = None
    code = serializers.CharField()
    code_verifier = serializers.CharField()
    # Which callback the code came back to; `IbercivisAccountLoginView.callback_url` says what
    # omitting it means. Untrimmed, so the string checked here is the one the view reads back out
    # of the request. Not a ChoiceField, whose choices would be the settings as they were at
    # import.
    redirect_uri = serializers.CharField(required=False, trim_whitespace=False)

    def validate_redirect_uri(self, redirect_uri):
        if redirect_uri not in settings.IBERCIVIS_ACCOUNT_REDIRECT_URIS:
            # Refused here rather than in the view, so that an unserved callback is turned away
            # before the code is redeemed against it. The message is the one every other refused
            # field gets: which addresses are allowed is not a caller's business.
            raise serializers.ValidationError(_('Incorrect value'))
        return redirect_uri

    # Set while the code is redeemed, when the service's discovery document is already in hand,
    # so that signing out needs nothing from the service.
    sign_out_url = None
    # The claims `IbercivisAccountAdapter` kept, set at the same moment. Read by
    # `IbercivisAccountLoginView.login`.
    claims = None

    def get_social_login(self, adapter, app, token, response):
        login = super().get_social_login(adapter, app, token, response)
        end_session_endpoint = adapter.openid_config.get('end_session_endpoint')
        if end_session_endpoint and response.get('id_token'):
            self.sign_out_url = build_sign_out_url(end_session_endpoint, response['id_token'])
        self.claims = login.account.extra_data['id_token']

        known = SocialAccount.objects.filter(
            provider=settings.IBERCIVIS_ACCOUNT_PROVIDER, uid=login.account.uid,
        ).exists()
        if not known:
            user = account_to_link(self.claims)
            if user:
                # The offer remembers which client this is, because the answer to it names no
                # callback. The sign-out is kept in it only for the web app, as
                # `IbercivisAccountLoginView.login` keeps it.
                client = self.context['view'].sign_in_client
                web = client == SignInToken.Client.BROWSER
                raise LinkOffered(user, self.claims, self.sign_out_url if web else None, client)
        return login

    def validate(self, attrs):
        try:
            return super().validate(attrs)
        except OAuth2Error as refused:
            # An ID token that fails its checks: signature, issuer, audience, expiry.
            # dj-rest-auth lets this one through as a server error.
            raise serializers.ValidationError(_('Incorrect value')) from refused
        except serializers.ValidationError as refused:
            # An address already held by an account here, and not offered the link
            # (`users/account_link.py`). Moved under `email` so the clients can tell it apart in
            # any language, and worded to say what to do next, which they show as it comes.
            if ADDRESS_IN_USE in [str(message) for message in refused.detail]:
                raise serializers.ValidationError({'email': [address_in_use_message()]}) from refused
            raise


class IbercivisAccountLoginView(SocialLoginView):
    adapter_class = IbercivisAccountAdapter
    serializer_class = IbercivisAccountLoginSerializer

    @property
    def callback_url(self):
        # Read when the serializer redeems the code, after `validate_redirect_uri` has held
        # whatever was posted to the closed list -- the same string, because that field does not
        # trim. A sign-in naming no callback is the web app's, which is the only client that was
        # here when this endpoint was written and still posts none.
        return self.request.data.get('redirect_uri') or settings.IBERCIVIS_ACCOUNT_REDIRECT_URI

    @property
    def sign_in_client(self):
        # Read by `create_sign_in_token`. The callback says which client this is, whatever the
        # request's headers say: the mobile app's callback is a phone's, any other a browser's.
        mobile = settings.IBERCIVIS_ACCOUNT_MOBILE_REDIRECT_URI
        if mobile and self.callback_url == mobile:
            return SignInToken.Client.PHONE
        return SignInToken.Client.BROWSER

    @property
    def client_class(self):
        # Read when the serializer redeems the code, after its fields have been validated.
        return functools.partial(
            VerifierForwardingClient, code_verifier=self.request.data['code_verifier'],
        )

    def login(self):
        super().login()
        # The web app's sign-in only: the mobile app does not sign out at the service.
        if self.sign_in_client == SignInToken.Client.BROWSER and self.serializer.sign_out_url:
            IbercivisAccountSignOut.objects.create(token=self.token, url=self.serializer.sign_out_url)
        # No claims after a link: the link needs the address the account already has.
        if settings.IBERCIVIS_ACCOUNT_ONLY and self.serializer.claims:
            copy_address(self.user, self.serializer.claims)

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except SocialApp.DoesNotExist as unconfigured:
            # No IBERCIVIS_ACCOUNT_ISSUER: the way in does not exist on this deployment.
            raise NotFound() from unconfigured
        except LinkOffered as offered:
            # Nothing written and no token: the person has not answered yet.
            return Response(offered.offer, status=202, headers={'Cache-Control': 'no-store'})


class AcceptIbercivisAccountLinkView(IbercivisAccountLoginView):
    """The answer to the offer: links the two accounts and signs in, as a sign-in would.

    Posted with the offer's `link_ticket` and the version of the `wording` it carried.
    Answers with the same `{key}`.
    """
    serializer_class = AcceptLinkSerializer

    @property
    def sign_in_client(self):
        # The client the offer was made to, which the answer does not name.
        return self.serializer.client

    def post(self, request, *args, **kwargs):
        try:
            with transaction.atomic():
                return super().post(request, *args, **kwargs)
        except IntegrityError as refused:
            # Another sign-in took this Ibercivis account while the step was open.
            raise serializers.ValidationError({'non_field_errors': [ADDRESS_IN_USE]}) from refused


class IbercivisAccountLogoutView(LogoutView):
    """The sign-out, which also says where to end the Ibercivis session.

    When the token was the answer to a web sign-in with an Ibercivis account,
    the answer carries `ibercivis_sign_out_url`. The token is deleted first, as
    it always was, and the address is only read back from what the sign-in
    kept: nothing here reaches the service, so a service that cannot be reached
    leaves no token valid. Any other token gets the answer it always got.
    """

    def logout(self, request):
        sign_out = IbercivisAccountSignOut.objects.filter(pk=getattr(request.auth, 'key', None)).first()
        response = super().logout(request)
        if sign_out and response.status_code == 200:
            response.data['ibercivis_sign_out_url'] = sign_out.url
        return response
