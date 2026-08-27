from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("recognition", "0003_companiondevice"),
    ]

    operations = [
        migrations.AddField(
            model_name="recognitionhistory",
            name="video_content_type",
            field=models.CharField(blank=True, default="", max_length=100, verbose_name="视频类型"),
        ),
        migrations.AddField(
            model_name="recognitionhistory",
            name="video_expires_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True, verbose_name="视频过期时间"),
        ),
        migrations.AddField(
            model_name="recognitionhistory",
            name="video_file",
            field=models.CharField(blank=True, default="", max_length=500, verbose_name="历史视频文件"),
        ),
        migrations.AddField(
            model_name="recognitionhistory",
            name="video_original_name",
            field=models.CharField(blank=True, default="", max_length=255, verbose_name="视频原始名称"),
        ),
        migrations.AddField(
            model_name="recognitionhistory",
            name="video_size",
            field=models.PositiveBigIntegerField(default=0, verbose_name="视频大小"),
        ),
        migrations.CreateModel(
            name="VideoRetentionPolicy",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("retention_days", models.PositiveIntegerField(default=30, verbose_name="视频保留天数")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="更新时间")),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="video_retention_policy", to=settings.AUTH_USER_MODEL, verbose_name="所属用户")),
            ],
            options={"verbose_name": "视频保留策略", "verbose_name_plural": "视频保留策略"},
        ),
    ]
