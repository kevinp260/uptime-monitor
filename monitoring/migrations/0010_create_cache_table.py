"""Create the table behind the database cache (settings.CACHES), which holds the
login-failure counters. A cache table isn't a model, so migrate wouldn't create
it otherwise; the web container runs migrate on start."""

from django.core.management import call_command
from django.db import migrations


def create_cache_table(apps, schema_editor):
    call_command("createcachetable", database=schema_editor.connection.alias, verbosity=0)


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0009_remove_old_notification_models"),
    ]

    operations = [
        migrations.RunPython(create_cache_table, migrations.RunPython.noop),
    ]
