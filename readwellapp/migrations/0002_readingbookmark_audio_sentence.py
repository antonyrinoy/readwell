from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('readwellapp', '0001_initial')]
    operations = [migrations.AddField(model_name='readingbookmark', name='audio_sentence',
                                      field=models.PositiveIntegerField(default=0))]
