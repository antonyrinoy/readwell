from django.apps import AppConfig


class ReadwellappConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'readwellapp'

    def ready(self):
        import readwellapp.signals