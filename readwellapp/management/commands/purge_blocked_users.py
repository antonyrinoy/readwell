from django.core.management.base import BaseCommand
from readwellapp.views import purge_expired_blocked_users


class Command(BaseCommand):
    help = "Permanently deletes blocked user accounts past the retention period with no pending appeal."

    def handle(self, *args, **options):
        count = purge_expired_blocked_users(force=True)
        self.stdout.write(self.style.SUCCESS(f"Purged {count} expired blocked account(s)."))
