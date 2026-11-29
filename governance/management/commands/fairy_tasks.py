import datetime as dt
from functools import partial

from django.core.management import BaseCommand
from django.utils import timezone

from governance.accounts.middleware import set_user_name
from governance.accounts.models import prune_api_tokens
from governance.history.update import update_changes
from governance.management.steps import run_steps
from governance.notifications import mails
from governance.proposals.process import expire_waiting, recheck_conflicts


class Command(BaseCommand):
    help = (
        "Daily tasks: the history's changes, pruning API tokens, proposals"
        " waiting for a meeting too long back to their drafts, conflicts,"
        " reminders;"
        " adopting async proposals and ending meetings is hourly (hourly_tasks)"
    )

    def handle(self, **options):
        set_user_name("Fairy tasks")
        today = timezone.localdate()
        steps = [
            # Yesterday's late changes too
            partial(update_changes, since=today - dt.timedelta(days=1)),
            prune_api_tokens,
            expire_waiting,
            recheck_conflicts,
        ]
        if today.weekday() == 0:
            # Mondays: twice when run twice, nothing that week when the
            # run is missed (decided 2026-11-29)
            steps.append(mails.elections_due)
        run_steps(*steps)
