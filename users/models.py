import secrets

from django.conf import settings
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from django_countries.fields import CountryField 

# Create your models here.

class Profile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    biography = models.TextField(blank=True, null=True)
    visibility = models.BooleanField(default=True)
    country = CountryField()  # Empleamos la librería `django-countries`.
    # Idioma preferido para los correos. Los avisos programados no tienen peticion de la que sacar
    # el Accept-Language, y los de evento usaban el idioma de QUIEN DISPARA la accion, que no tiene
    # nada que ver con el de quien lee. Vacio = se cae a LANGUAGE_CODE.
    # No se deduce de `country`: 738 de 783 perfiles lo tienen vacio, no sirve de nada.
    language = models.CharField(max_length=10, choices=settings.LANGUAGES, blank=True, default='')
    cover = models.ImageField(upload_to='users/covers/', null=True, blank=True)
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    terms_version = models.CharField(max_length=20, null=True, blank=True)
    privacy_accepted_at = models.DateTimeField(null=True, blank=True)
    privacy_version = models.CharField(max_length=20, null=True, blank=True)
    # Consentimiento para recibir novedades de Geonity (newsletter). Es opt-in: vacio = nunca lo ha
    # aceptado. Se guardan las dos fechas y no un booleano porque la fecha es la prueba del
    # consentimiento, y la baja no debe borrar cuando se dio. Esta suscrito quien tiene aceptacion y
    # ninguna baja posterior (ver `newsletter_subscribed`). No afecta a los correos transaccionales.
    newsletter_accepted_at = models.DateTimeField(null=True, blank=True)
    newsletter_revoked_at = models.DateTimeField(null=True, blank=True)

    @property
    def newsletter_subscribed(self):
        if self.newsletter_accepted_at is None:
            return False
        return self.newsletter_revoked_at is None or self.newsletter_revoked_at < self.newsletter_accepted_at

    def set_newsletter(self, subscribed):
        """Alta o baja. Idempotente: repetir el estado actual no mueve las fechas."""
        if subscribed == self.newsletter_subscribed:
            return
        campo = 'newsletter_accepted_at' if subscribed else 'newsletter_revoked_at'
        setattr(self, campo, timezone.now())
        # update_fields: hay un post_save de User que guarda el perfil entero desde una instancia
        # que puede estar vieja; aqui se toca solo la columna que cambia.
        self.save(update_fields=[campo])

    @staticmethod
    def newsletter_subscribed_q(prefix=''):
        """Q equivalente a `newsletter_subscribed`, para filtrar en base de datos."""
        accepted = f'{prefix}newsletter_accepted_at'
        revoked = f'{prefix}newsletter_revoked_at'
        return models.Q(**{f'{accepted}__isnull': False}) & (
            models.Q(**{f'{revoked}__isnull': True}) | models.Q(**{f'{revoked}__lt': models.F(accepted)})
        )

    def __str__(self):
        return self.user.username


class SignInToken(models.Model):
    """The API token a sign-in answers with, one per sign-in.

    DRF's own `Token` allows one per user, so the web app, the mobile app and
    the admin panel shared it, and signing out of one signed out the others.

    A token says which client it went to, because the two expire differently:
    `users/authentication.py` holds both rules.
    """

    class Client(models.TextChoices):
        BROWSER = 'browser', 'Navegador'
        PHONE = 'phone', 'Móvil'

    # Not editable, so that the admin puts the key in a hidden field and deletes by
    # key. Otherwise it deletes by the position of the row in the list.
    key = models.CharField(max_length=40, primary_key=True, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='sign_in_tokens')
    created = models.DateTimeField('creada', default=timezone.now, editable=False)
    # Set at sign-in and never changed.
    client = models.CharField(
        'cliente', max_length=7, choices=Client.choices, default=Client.BROWSER, editable=False,
    )
    # Renewed at most once a day, so a request does not cost a write.
    last_used = models.DateTimeField('último uso', default=timezone.now)

    class Meta:
        verbose_name = 'sesión iniciada'
        verbose_name_plural = 'sesiones iniciadas'

    def save(self, *args, **kwargs):
        if not self.key:
            self.key = secrets.token_hex(20)
        super().save(*args, **kwargs)

    def __str__(self):
        # Not the key: the admin prints this on the person's page and in its log.
        return f'Sesión de {self.user} ({self.get_client_display()})'


class IbercivisAccountSignOut(models.Model):
    """Where the web app sends somebody to end their Ibercivis account session.

    Kept for a web sign-in with an Ibercivis account, against the token that
    sign-in was answered with, and deleted with it. `users/ibercivis_account.py`
    says why it is kept.
    """
    token = models.OneToOneField(
        SignInToken, on_delete=models.CASCADE, primary_key=True, related_name='ibercivis_sign_out',
    )
    url = models.TextField()

    def __str__(self):
        # Not the key, which Django's default text shows: it is this row's primary key too.
        return f'Cierre en Ibercivis: {self.token}'


class IbercivisAccountLink(models.Model):
    """The acceptance that connected an Ibercivis account to an account that already existed.

    One row per account linked that way, never for an account the Ibercivis sign-in created.
    `wording` is the version of the text the person was shown, so what they agreed to can be
    read back after the text changes. `users/account_link.py` writes it.
    """
    account = models.OneToOneField(
        'socialaccount.SocialAccount', on_delete=models.CASCADE,
        primary_key=True, related_name='link_acceptance',
    )
    accepted_at = models.DateTimeField(auto_now_add=True)
    wording = models.CharField(max_length=64)
