# Generated manually matching Django 5.0.14 schema changes

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('leagues', '0026_game_last_out_team1_game_last_out_team2_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='game',
            name='team1_over_fence_hrs',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='game',
            name='team2_over_fence_hrs',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='league',
            name='allow_hr_over_inning_run_limit',
            field=models.BooleanField(
                default=False,
                help_text='Allow over-the-fence home runs to exceed the per-inning run cap.',
            ),
        ),
        migrations.AddField(
            model_name='league',
            name='home_run_limit_per_game',
            field=models.PositiveIntegerField(
                blank=True,
                default=None,
                help_text='Max over-the-fence home runs per team per game; additional over-the-fence HRs are automatic outs. Leave blank for unlimited.',
                null=True,
            ),
        ),
    ]
