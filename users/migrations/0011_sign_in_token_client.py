import django.utils.timezone
from django.db import migrations, models


def existing_tokens_are_phones(apps, schema_editor):
    """Nothing says which client holds a token issued before this migration.

    Taking them for a browser's would sign every phone out at the deploy. Taken
    for a phone's, a browser's lasts until 30 days without use, once.
    """
    apps.get_model('users', 'SignInToken').objects.update(client='phone')


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0010_ibercivis_account_link'),
    ]

    operations = [
        migrations.AddField(
            model_name='signintoken',
            name='client',
            field=models.CharField(
                choices=[('browser', 'Browser'), ('phone', 'Phone')], default='browser',
                editable=False, max_length=7,
            ),
        ),
        # Every existing token gets the moment this runs.
        migrations.AddField(
            model_name='signintoken',
            name='last_used',
            field=models.DateTimeField(default=django.utils.timezone.now),
        ),
        migrations.RunPython(existing_tokens_are_phones, migrations.RunPython.noop),
    ]
