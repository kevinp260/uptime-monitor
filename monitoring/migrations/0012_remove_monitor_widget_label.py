"""The phone widget and its public status address were removed again. 0011 stays,
because it already ran on the live database; this drops its column."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("monitoring", "0011_monitor_widget_label"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="monitor",
            name="widget_label",
        ),
    ]
