from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("recognition", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="recognitionhistory",
            name="event_count",
            field=models.PositiveIntegerField(default=1, verbose_name="结果事件数"),
        ),
        migrations.AddField(
            model_name="recognitionhistory",
            name="session_key",
            field=models.CharField(blank=True, db_index=True, default="", max_length=64, verbose_name="会话标识"),
        ),
        migrations.AddField(
            model_name="recognitionhistory",
            name="status",
            field=models.CharField(choices=[("active", "进行中"), ("completed", "已完成"), ("error", "异常")], default="completed", max_length=20, verbose_name="状态"),
        ),
        migrations.AddField(
            model_name="recognitionhistory",
            name="title",
            field=models.CharField(blank=True, default="", max_length=200, verbose_name="会话名称"),
        ),
        migrations.AddField(
            model_name="recognitionhistory",
            name="updated_at",
            field=models.DateTimeField(auto_now=True, verbose_name="更新时间"),
        ),
        migrations.AlterField(
            model_name="recognitionhistory",
            name="source_type",
            field=models.CharField(choices=[("image", "图片"), ("video", "视频"), ("camera", "实时相机"), ("rtmp", "无人机直播"), ("realtime", "实时（旧版）")], max_length=20, verbose_name="来源类型"),
        ),
        migrations.AddConstraint(
            model_name="recognitionhistory",
            constraint=models.UniqueConstraint(condition=~models.Q(("session_key", "")), fields=("user", "session_key"), name="unique_user_history_session"),
        ),
    ]
