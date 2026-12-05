from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('pokedata', '0007_type'),
    ]

    operations = [
        migrations.CreateModel(
            name='CommonSet',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=100, unique=True)),
                ('ability', models.CharField(max_length=100)),
                ('item', models.CharField(blank=True, max_length=100)),
                ('nature', models.CharField(max_length=20)),
                ('evs', models.JSONField()),
                ('moves', models.JSONField()),
            ],
        ),
    ]
