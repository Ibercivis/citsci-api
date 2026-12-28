from django.urls import path
from django.conf.urls import include
from dj_rest_auth.views import PasswordResetConfirmView, PasswordResetView
from dj_rest_auth.registration.views import VerifyEmailView, ConfirmEmailView
from django.conf import settings
from django.conf.urls.static import static
from users.api.views import (
    EmailRecoveryView, UserDeleteView, UserViewSet, UserViewSetDetail,
    UserProfileView, VisibleUsersListView, ActivateAccountView,
    CustomConfirmEmailView, RecoverySuccess, AllInvitationsView,
    AcceptInvitationUnifiedView, RejectInvitationUnifiedView, DebugLoginView,
    GoogleLoginView, ConsentView, NewsletterView, NewsletterUnsubscribeView,
)
from users.ibercivis_account import (
    AcceptIbercivisAccountLinkView, IbercivisAccountLoginView, IbercivisAccountLogoutView,
)
from users.ibercivis_account_only import SignInOptionsView
from users.minimum_app_build import MinimumAppBuildView
from users.older_app_builds import update_notice_cover

urlpatterns = [
    path('users/activate-account/<str:key>/', ActivateAccountView.as_view(), name='activate-account'),
    path('users/registration/account-confirm-email/<str:key>/', CustomConfirmEmailView.as_view(), name='account_confirm_email'),
    # Open until IBERCIVIS_ACCOUNT_ONLY closes it: see users/test_registration_stays_open.py.
    path('users/registration/', include('dj_rest_auth.registration.urls')),
    path('users/account-confirm-email/', ConfirmEmailView.as_view(), name='account_email_verification_sent'),
    path('users/authentication/login/', DebugLoginView.as_view(), name='rest_login'),
    path('users/auth/google/', GoogleLoginView.as_view(), name='google_login'),
    path('users/auth/ibercivis/', IbercivisAccountLoginView.as_view(), name='ibercivis_account_login'),
    # The answer to the offer that sign-in makes when an account here already holds the address.
    # See users/account_link.py.
    path('users/auth/ibercivis/link/', AcceptIbercivisAccountLinkView.as_view(), name='ibercivis_account_link'),
    path('users/authentication/logout/', IbercivisAccountLogoutView.as_view(), name='rest_logout'),
    # Which ways in are open. See users/ibercivis_account_only.py.
    path('users/authentication/sign-in-options/', SignInOptionsView.as_view(), name='sign-in-options'),
    # The oldest build of the mobile app accepted. See users/minimum_app_build.py.
    path('minimum-app-build/', MinimumAppBuildView.as_view(), name='minimum-app-build'),
    # The picture that tells the builds which never ask to update. See users/older_app_builds.py.
    path('update-notice/<str:language>.png', update_notice_cover, name='update-notice-cover'),
    path('users/authentication/', include('dj_rest_auth.urls')),
    path('users/authentication/password/reset/', include('django.contrib.auth.urls')),
    path('users/authentication/password/reset/confirm/<str:uidb64>/<str:token>', PasswordResetConfirmView.as_view(), name='password_reset_confirm'),
    path('users/profile/', UserProfileView.as_view(), name='user-profile'),
    path('users/invitations/', AllInvitationsView.as_view(), name='all-invitations'),
    path('users/invitations/<str:invitation_type>/<int:invitation_id>/accept/', AcceptInvitationUnifiedView.as_view(), name='accept-invitation-unified'),
    path('users/invitations/<str:invitation_type>/<int:invitation_id>/reject/', RejectInvitationUnifiedView.as_view(), name='reject-invitation-unified'),
    path('users/list/', VisibleUsersListView.as_view(), name='user-list-visible'),
    path('users/email_recovery/', EmailRecoveryView.as_view(), name='email_recovery'),
    path('users/recovery_success/', RecoverySuccess.as_view(), name='recovery_success'),
    path('users/consent/', ConsentView.as_view(), name='user-consent'),
    path('users/newsletter/', NewsletterView.as_view(), name='user-newsletter'),
    path('users/newsletter/unsubscribe/<str:token>/', NewsletterUnsubscribeView.as_view(), name='newsletter-unsubscribe'),
    path('users/delete/', UserDeleteView.as_view(), name='user-delete'),
    path('users/', UserViewSet.as_view(), name='users'),
    path('users/<int:pk>/', UserViewSetDetail.as_view(), name='users-detail'),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)