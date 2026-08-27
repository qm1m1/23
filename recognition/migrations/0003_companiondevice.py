from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import uuid


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("recognition", "0002_history_sessions"),
    ]

    operations = [
        migrations.CreateModel(
            name="CompanionDevice",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("device_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("name", models.CharField(max_length=80)),
                ("controller_model", models.CharField(blank=True, default="", max_length=120)),
                ("platform", models.CharField(default="android", max_length=40)),
                ("token_hash", models.CharField(editable=False, max_length=64)),
                ("last_ip", models.GenericIPAddressField(blank=True, null=True)),
                ("last_seen", models.DateTimeField(blank=True, null=True)),
                ("is_enabled", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("paired_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="companion_devices", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-last_seen", "-created_at"]},
        ),
    ]
