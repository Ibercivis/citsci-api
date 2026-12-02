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
"""
import functools

from allauth.socialaccount.models import SocialApp
from allauth.socialaccount.providers.oauth2.client import OAuth2Client, OAuth2Error
from allauth.socialaccount.providers.openid_connect.views import OpenIDConnectOAuth2Adapter
from dj_rest_auth.registration.serializers import SocialLoginSerializer
from dj_rest_auth.registration.views import SocialLoginView
from django.conf import settings
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import NotFound


# dj-rest-auth's own message, so it translates the same way.
ADDRESS_IN_USE = _('User is already registered with this e-mail address.')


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

    def validate(self, attrs):
        try:
            return super().validate(attrs)
        except OAuth2Error as refused:
            # An ID token that fails its checks: signature, issuer, audience, expiry.
            # dj-rest-auth lets this one through as a server error.
            raise serializers.ValidationError(_('Incorrect value')) from refused
        except serializers.ValidationError as refused:
            # An address already held by an account here: no second account, and no
            # linking. dj-rest-auth says so in a translated sentence; moved under
            # `email` so the web app can tell it apart in any language.
            if ADDRESS_IN_USE in [str(message) for message in refused.detail]:
                raise serializers.ValidationError({'email': [ADDRESS_IN_USE]}) from refused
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
    def client_class(self):
        # Read when the serializer redeems the code, after its fields have been validated.
        return functools.partial(
            VerifierForwardingClient, code_verifier=self.request.data['code_verifier'],
        )

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except SocialApp.DoesNotExist as unconfigured:
            # No IBERCIVIS_ACCOUNT_ISSUER: the way in does not exist on this deployment.
            raise NotFound() from unconfigured
