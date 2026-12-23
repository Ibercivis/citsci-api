from django.conf import settings
from django.contrib import admin
from django.contrib.admin.utils import display_for_value
from django.core.exceptions import PermissionDenied
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User
from django.utils import timezone
from allauth.account.admin import EmailAddressAdmin
from allauth.account.models import EmailAddress
from rest_framework.authtoken.admin import TokenProxy
from .authentication import expired
from .models import Profile, SignInToken


# --- User admin ---

class SignInTokenInline(admin.TabularInline):
    """A person's sign-ins, one row each, on that person's page.

    Deleting one ends the API token of that client, such as a lost phone. It does
    not end the Django session that a browser also has, which opens this admin for
    staff: users/session_lifetime.py.

    `SignInToken` has no page of its own: a token's key is its primary key, so the
    key would be in the URL of that page, and the server's log and the browser's
    history keep it.
    """

    model = SignInToken
    fields = ('client', 'created', 'last_use')
    readonly_fields = fields
    extra = 0

    def get_queryset(self, request):
        return super().get_queryset(request).exclude(expired(timezone.now()))

    @admin.display(description='último uso')
    def last_use(self, token):
        # A browser's use is not recorded: users/authentication.py.
        return display_for_value(token.last_used if token.client == SignInToken.Client.PHONE else None, '-')

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        # The list is for signing a client out, so only for staff who can do that.
        return self.has_delete_permission(request, obj) and request.user.has_perm('auth.change_user')


class CustomUserAdmin(UserAdmin):
    list_display = ('username', 'email', 'first_name', 'last_name', 'is_staff', 'fecha_registro')
    list_filter = UserAdmin.list_filter + ('date_joined',)
    ordering = ('-date_joined',)

    def fecha_registro(self, obj):
        return obj.date_joined
    fecha_registro.short_description = 'Fecha de registro'
    fecha_registro.admin_order_field = 'date_joined'

    def get_inlines(self, request, obj):
        # Not on the form that adds an account, which has no sign-ins yet.
        return [SignInTokenInline] if obj else []

    def get_readonly_fields(self, request, obj=None):
        # Read-only with IBERCIVIS_ACCOUNT_ONLY on: users/ibercivis_account_only.py says why.
        readonly = super().get_readonly_fields(request, obj)
        if settings.IBERCIVIS_ACCOUNT_ONLY:
            readonly = (*readonly, 'email')
        return readonly

    def user_change_password(self, request, id, form_url=''):
        # Closed with IBERCIVIS_ACCOUNT_ONLY on, as the API's own password change is:
        # users/ibercivis_account_only.py says why.
        if settings.IBERCIVIS_ACCOUNT_ONLY:
            raise PermissionDenied
        return super().user_change_password(request, id, form_url)

    def has_add_permission(self, request):
        # Closed with IBERCIVIS_ACCOUNT_ONLY on: the form sets a password, as registering does.
        return not settings.IBERCIVIS_ACCOUNT_ONLY and super().has_add_permission(request)


admin.site.unregister(User)
admin.site.register(User, CustomUserAdmin)


# --- EmailAddress admin ---

class CustomEmailAddressAdmin(EmailAddressAdmin):
    list_display = ('email', 'user', 'primary', 'verified', 'date_joined')
    ordering = ('-user__date_joined',)

    def date_joined(self, obj):
        return obj.user.date_joined
    date_joined.short_description = 'Fecha de registro'
    date_joined.admin_order_field = 'user__date_joined'

    # Read-only, nothing added and nothing marked confirmed, with IBERCIVIS_ACCOUNT_ONLY on,
    # as on the user form above. The check before an existing account is offered reads
    # `verified`, so that field is read-only too.
    def get_readonly_fields(self, request, obj=None):
        readonly = super().get_readonly_fields(request, obj)
        if settings.IBERCIVIS_ACCOUNT_ONLY:
            readonly = (*readonly, 'email', 'user', 'verified', 'primary')
        return readonly

    def has_add_permission(self, request):
        return not settings.IBERCIVIS_ACCOUNT_ONLY and super().has_add_permission(request)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if settings.IBERCIVIS_ACCOUNT_ONLY:
            actions.pop('make_verified', None)
        return actions


admin.site.unregister(EmailAddress)
admin.site.register(EmailAddress, CustomEmailAddressAdmin)


# --- Profile admin ---

admin.site.register(Profile)


# --- DRF token admin ---

# DRF's tokens no longer sign anybody in, so DRF's page for them is always empty.
admin.site.unregister(TokenProxy)
