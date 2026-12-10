from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Plan",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("state", models.CharField(choices=[("draft", "Draft"), ("published", "Published")],
                                           max_length=10, unique=True)),
                ("doc", models.JSONField()),
                ("schema_version", models.PositiveSmallIntegerField(default=1)),
                ("revision", models.BigIntegerField()),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("updated_by", models.CharField(blank=True, max_length=150)),
            ],
        ),
        migrations.CreateModel(
            name="PlanCounter",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("value", models.BigIntegerField(default=0)),
            ],
        ),
        migrations.CreateModel(
            name="PlanMedia",
            fields=[
                ("id", models.UUIDField(primary_key=True, serialize=False)),
                ("content_type", models.CharField(max_length=20)),
                ("size", models.PositiveIntegerField()),
                ("width", models.PositiveIntegerField()),
                ("height", models.PositiveIntegerField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name="PlanRevision",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("revision", models.BigIntegerField(unique=True)),
                ("doc", models.JSONField()),
                ("schema_version", models.PositiveSmallIntegerField(default=1)),
                ("published_at", models.DateTimeField()),
                ("published_by", models.CharField(blank=True, max_length=150)),
            ],
            options={"ordering": ("-revision",)},
        ),
    ]
