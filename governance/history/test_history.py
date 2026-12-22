import datetime as dt

from django.test import TestCase

from governance.history.changes import diff_items, diff_policies, diff_roles
from governance.history.models import Change
from governance.history.update import update_changes
from governance.roles.models import Policy, Role


def role(name, *, circle=None, accountabilities=(), assignments=(), **kwargs):
    return {
        "name": name,
        "purpose": kwargs.get("purpose", ""),
        "strategy": "",
        "circle": circle,
        "is_circle": kwargs.get("is_circle", False),
        "core_role": "",
        "short_name": "",
        "accountabilities": list(accountabilities),
        "domains": [],
        "assignments": [{"user": user, "elected_until": None} for user in assignments],
    }


class HistoryTest(TestCase):
    def test_diff(self):
        old = {
            "roles": {
                "1": role("Kok", accountabilities=["Cooking", None], assignments=[7]),
                # Its Role Leads: in "removed" (decided 2026-12-04)
                "2": role("Dishwasher", assignments=[5]),
            },
            "policies": {"5": {"title": "Tea", "body": "Always", "role": 1}},
        }
        new = {
            "roles": {
                "1": role(
                    "Cook",
                    circle=9,
                    accountabilities=["Cooking", "Baking"],
                    assignments=[8],
                    is_circle=True,
                    purpose="Food",
                ),
                # Assigned the day it's added
                "3": role("Waiter", assignments=[4]),
            },
            "policies": {"6": {"title": "Fridge", "body": "", "role": 1}},
        }
        self.assertEqual(
            sorted(diff_roles(old, new), key=str),
            sorted(
                [
                    (3, "", "added", "", "Waiter"),
                    (3, "", "assigned", "", 4),
                    (2, "", "removed", "Dishwasher", ""),
                    (1, "", "name", "Kok", "Cook"),
                    (1, "", "purpose", "", "Food"),
                    (1, "", "moved", None, 9),
                    (1, "", "circle", "", ""),
                    (1, "accountabilities", "added", "", "Baking"),
                    (1, "accountabilities", "unrecorded", 1, 0),
                    (1, "", "assigned", "", 8),
                    (1, "", "unassigned", 7, ""),
                ],
                key=str,
            ),
        )
        self.assertEqual(
            sorted(diff_policies(old, new)),
            [(5, 1, "removed", "Tea", ""), (6, 1, "added", "", "Fridge")],
        )
        changed = {"policies": {"5": {"title": "Tea!", "body": "Often", "role": 2}}}
        self.assertEqual(
            sorted(diff_policies(old, changed)),
            [
                (5, 2, "body", "Always", "Often"),
                (5, 2, "moved", 1, 2),
                (5, 2, "title", "Tea", "Tea!"),
            ],
        )


class ReelectedTest(TestCase):
    def test_reelected(self):
        """Electing the person holding the role for a new term is a change of
        its own, electing somebody else is an assignment"""
        import time_machine
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.history.audit import structure_from_database
        from governance.meetings.elections import record_election
        from governance.meetings.models import Meeting

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        secretary = kitchen.roles.get(core_role="secretary")
        start = dt.date(2026, 1, 1)
        history((start, structure_from_database(start)))

        def elect(day, term):
            with time_machine.travel(dt.datetime(*day, 12), tick=False):
                meeting = Meeting.objects.create(
                    circle=kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
                )
                record_election(meeting, secretary, ada, term)
                meeting.ended_at = timezone.now()
                meeting.save(update_fields=["ended_at"])

        elect((2026, 1, 5), dt.date(2026, 12, 31))
        elect((2026, 12, 20), dt.date(2027, 12, 31))
        with time_machine.travel(dt.datetime(2026, 12, 21, 12), tick=False):
            update_changes()
        self.assertEqual(
            list(
                Change.objects
                .filter(role=secretary, action__in=["assigned", "reelected"])
                .order_by("date")
                .values_list("date", "action", "old", "new")
            ),
            [
                (dt.date(2026, 1, 5), "assigned", "", ada.pk),
                (dt.date(2026, 12, 20), "reelected", ada.pk, "2027-12-31"),
            ],
        )
        # Recorded after midnight (Zurich) in a meeting started before it:
        # the day it was recorded, like the assignments, also for the update
        # of today right after recording it
        with time_machine.travel(
            dt.datetime(2027, 12, 1, 22, 30, tzinfo=dt.UTC), tick=False
        ):
            meeting = Meeting.objects.create(
                circle=kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
            )
        with (
            time_machine.travel(
                dt.datetime(2027, 12, 1, 23, 30, tzinfo=dt.UTC), tick=False
            ),
            self.captureOnCommitCallbacks(execute=True),
        ):
            record_election(meeting, secretary, ada, dt.date(2028, 12, 31))
        self.assertTrue(
            Change.objects.filter(
                role=secretary, action="reelected", date=dt.date(2027, 12, 2)
            ).exists()
        )

        self.client.force_login(ada)
        response = self.client.get(f"/history/?role={secretary.pk}&assignments=1")
        self.assertContains(response, "Re-elected")
        self.assertContains(response, "until 31 December 2027")

    def test_reelected_and_removed(self):
        """Re-elected and removed on the same day: the day's net change is
        the removal (the history shows net changes)"""
        import time_machine
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.history.audit import structure_from_database
        from governance.meetings.elections import record_election
        from governance.meetings.models import Meeting
        from governance.roles.models import Assignment

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        secretary = kitchen.roles.get(core_role="secretary")
        start = dt.date(2026, 1, 1)
        history((start, structure_from_database(start)))
        for day, term in [
            (dt.date(2026, 1, 5), dt.date(2026, 12, 31)),
            (dt.date(2026, 12, 20), dt.date(2027, 12, 31)),
        ]:
            with time_machine.travel(
                dt.datetime(day.year, day.month, day.day, 12), tick=False
            ):
                meeting = Meeting.objects.create(
                    circle=kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
                )
                record_election(meeting, secretary, ada, term)
                meeting.ended_at = timezone.now()
                meeting.save(update_fields=["ended_at"])
        with time_machine.travel(dt.datetime(2026, 12, 20, 14), tick=False):
            Assignment.objects.get(role=secretary).end(dt.date(2026, 12, 20))
        with time_machine.travel(dt.datetime(2026, 12, 21, 12), tick=False):
            update_changes()
        self.assertFalse(
            Change.objects.filter(role=secretary, action="reelected").exists()
        )
        self.assertTrue(
            Change.objects.filter(role=secretary, date=dt.date(2026, 12, 20)).exists()
        )


class FollowingTest(TestCase):
    def test_circles_role_follows_its_core_roles(self):
        """A circle's role follows its Circle Leads and Reps: their
        assignment is the change, the circle's role isn't one besides"""
        from governance.accounts.models import User
        from governance.history.views import present

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        rep = bakery.roles.get(core_role="rep")
        day = dt.date(2026, 3, 1)
        changes = [
            Change(date=day, role=rep, action="assigned", old="", new=ada.pk),
            Change(date=day, role=bakery, action="assigned", old="", new=ada.pk),
        ]
        self.assertEqual([c.role for c in present(changes)], [rep])
        # Alone, e.g. on the circle's own history, it stays
        self.assertEqual([c.role for c in present(changes[1:])], [bakery])


class FocusTest(TestCase):
    def test_focus_changed(self):
        """A Role Lead's focus changing is in the role's history: the day's
        first focus and its last, not on the day of assigning"""
        import time_machine
        from django.db import connection

        from governance.accounts.models import User
        from governance.history.audit import structure_from_database
        from governance.roles.models import Assignment

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        cook = Role.objects.create(name="Cook")
        history((dt.date(2026, 1, 1), structure_from_database(dt.date(2026, 1, 1))))

        def on(day):
            # The audit log has the database's time, not time_machine's
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE audit_logged_actions SET created_at = %s"
                    " WHERE created_at > %s",
                    [
                        dt.datetime(*day, 12, tzinfo=dt.UTC),
                        dt.datetime(2026, 6, 1, tzinfo=dt.UTC),
                    ],
                )

        assignment = Assignment.objects.create(
            role=cook, user=ada, focus="Soup", starts_on=dt.date(2026, 1, 1)
        )
        assignment.focus = "Soups"  # The same day: part of assigning
        assignment.save()
        on((2026, 1, 1))
        for focus in ["Salad", "Salads and soups"]:
            assignment.focus = focus
            assignment.save()
        on((2026, 3, 1))
        with time_machine.travel(dt.datetime(2026, 3, 1, 14), tick=False):
            update_changes()
        self.assertEqual(
            list(
                Change.objects.filter(role=cook, action="focus").values_list(
                    "date", "old", "new"
                )
            ),
            [
                (
                    dt.date(2026, 3, 1),
                    {"user": ada.pk, "focus": "Soups"},
                    {"user": ada.pk, "focus": "Salads and soups"},
                )
            ],
        )
        self.client.force_login(ada)
        response = self.client.get(f"/history/?role={cook.pk}&assignments=1")
        self.assertContains(response, "Focus changed")
        self.assertContains(response, "Salads and soups")

    def test_focus_changed_by_assigning_again(self):
        """Removed and assigned again the same day with another focus: the
        focus changed, nothing with the same one"""
        from governance.accounts.models import User
        from governance.history.audit import structure_from_database
        from governance.roles.models import Assignment

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        cook = Role.objects.create(name="Cook")
        start, day = dt.date(2026, 1, 1), dt.date(2026, 3, 1)
        history((start, structure_from_database(start)))
        for user, focus in [(ada, "Soup"), (bob, "Bread")]:
            Assignment.objects.create(
                role=cook, user=user, focus=focus, starts_on=start, ends_on=day
            )
        Assignment.objects.create(role=cook, user=ada, focus="Salad", starts_on=day)
        Assignment.objects.create(role=cook, user=bob, focus="Bread", starts_on=day)
        update_changes()
        self.assertEqual(
            list(
                Change.objects.filter(role=cook, action="focus").values_list(
                    "date", "old", "new"
                )
            ),
            [
                (
                    day,
                    {"user": ada.pk, "focus": "Soup"},
                    {"user": ada.pk, "focus": "Salad"},
                )
            ],
        )


def history(*days):
    """GlassFrog's history: audit rows instead of the tests' own rows"""
    from django.db import connection

    from governance.history.backfill import backfill

    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM audit_logged_actions")
    backfill(days)


class HistoryUpdateTest(TestCase):
    def test_update_changes(self):
        cook = Role.objects.create(name="Cook")
        other = Role.objects.create(name="Other")
        policy = Policy.objects.create(role=cook, title="Tea")
        day = dt.date(2026, 1, 1)
        # The first day of the history is where it starts, not a change
        history(
            (day, {"roles": {str(other.pk): role("Other")}, "policies": {}}),
            (
                day + dt.timedelta(days=1),
                {
                    "roles": {str(other.pk): role("Other"), str(cook.pk): role("Cook")},
                    "policies": {
                        str(policy.pk): {"title": "Tea", "body": "", "role": cook.pk}
                    },
                },
            ),
            (
                day + dt.timedelta(days=2),
                {
                    "roles": {str(other.pk): role("Other"), str(cook.pk): role("Chef")},
                    "policies": {},
                },
            ),
        )
        self.assertEqual(update_changes(), 4)
        self.assertEqual(
            list(
                Change.objects.order_by("date", "action", "subject").values_list(
                    "subject", "action", "role", "policy"
                )
            ),
            [
                ("", "added", cook.pk, None),
                ("policy", "added", cook.pk, policy.pk),
                ("", "name", cook.pk, None),
                ("policy", "removed", cook.pk, policy.pk),
            ],
        )
        self.assertEqual(update_changes(since=day + dt.timedelta(days=2)), 2)
        self.assertEqual(Change.objects.count(), 4)


class HistoryViewsTest(TestCase):
    def test_views(self):
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.proposals.models import Proposal
        from governance.roles.models import Assignment

        user = User.objects.create_user("ada@example.com", full_name="Ada")
        self.client.force_login(user)
        circle = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=circle)
        waiter = Role.objects.create(name="Waiter", circle=circle)
        policy = Policy.objects.create(role=circle, title="Tea")
        # Role Leads come from the assignments
        Assignment.objects.create(role=cook, user=user, ends_on=dt.date(2026, 1, 2))
        day = dt.date(2026, 1, 1)
        base = {
            str(circle.pk): role("Kitchen", is_circle=True),
            str(cook.pk): role(
                "Kok", circle=circle.pk, accountabilities=["Frying", None]
            ),
        }
        history(
            (day, {"roles": base, "policies": {}}),
            (
                day + dt.timedelta(days=1),
                {
                    "roles": base
                    | {
                        str(cook.pk): role("Cook", circle=circle.pk, purpose="Food"),
                        str(waiter.pk): role("Waiter", circle=circle.pk),
                    },
                    "policies": {
                        str(policy.pk): {
                            "title": "Tea",
                            "body": "Always",
                            "role": circle.pk,
                        }
                    },
                },
            ),
        )
        update_changes()
        proposal = Proposal.objects.create(
            circle=circle,
            tension="Better names",
            status=Proposal.ADOPTED,
            created_at=timezone.now(),
            decided_at=timezone.make_aware(dt.datetime(2026, 1, 2, 10)),
        )
        proposal.roles.add(cook)

        response = self.client.get(f"/history/?role={cook.pk}")
        self.assertContains(response, "Better names")
        self.assertContains(response, "Renamed")
        self.assertContains(response, "Purpose changed")
        self.assertNotContains(response, "No longer assigned")
        self.assertContains(
            self.client.get(f"/history/?role={cook.pk}&assignments=1"),
            "No longer assigned",
        )

        response = self.client.get("/history/")
        self.assertContains(response, "Policy added")
        self.assertContains(response, "Better names")
        self.assertEqual(self.client.get("/history/?page=2").status_code, 200)

        response = self.client.get(f"/roles/{cook.pk}/as-of/?date=2026-01-01")
        self.assertContains(response, "Kok")
        self.assertContains(response, "Frying")
        self.assertContains(response, "1 accountability (text not recorded)")
        self.assertContains(response, "Ada")
        response = self.client.get(f"/roles/{circle.pk}/as-of/?date=2026-01-05")
        self.assertContains(response, "Cook")
        self.assertContains(response, "Always")
        self.assertEqual(
            self.client.get(f"/roles/{cook.pk}/as-of/?date=2025-01-01").status_code, 404
        )
        self.assertEqual(
            self.client.get(f"/roles/{cook.pk}/as-of/?date=nonsense").status_code, 200
        )
        # Nothing is known of later days: today's
        response = self.client.get(f"/roles/{cook.pk}/as-of/?date=9999-12-31")
        self.assertEqual(response.context["day"], timezone.localdate())
        self.assertContains(
            self.client.get(f"/roles/{waiter.pk}/as-of/?date=2026-01-01"),
            "didn't exist",
        )
        # Without a date today's, the organization's day also when the
        # server's clock runs in UTC
        import zoneinfo

        import time_machine

        with time_machine.travel(
            dt.datetime(2026, 1, 1, 23, 30, tzinfo=zoneinfo.ZoneInfo("UTC")),
            tick=False,
        ):
            response = self.client.get(f"/roles/{cook.pk}/as-of/")
        self.assertEqual(response.context["day"], dt.date(2026, 1, 2))


class TimelineTest(TestCase):
    def test_local_days(self):
        """Proposals are on their local day like the changes, also when
        decided shortly after midnight"""
        from governance.history.views import timeline
        from governance.proposals.models import Proposal

        proposal = Proposal(
            tension="Night owls",
            decided_at=dt.datetime(2026, 11, 6, 23, 30, tzinfo=dt.UTC),
        )
        self.assertEqual(timeline([], [proposal])[0][0], dt.date(2026, 11, 7))


class OrganizationHistoryPagesTest(TestCase):
    def test_days_of_proposals(self):
        """Pages go by the days of changes and adopted proposals: one adopted
        on a day without (shown) changes is on its page, once"""
        from django.test import override_settings

        from governance.accounts.models import User
        from governance.proposals.models import Proposal

        self.client.force_login(User.objects.create_user("ada@example.com"))
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        for day in [dt.date(2026, 11, 1), dt.date(2026, 11, 3)]:
            Change.objects.create(date=day, role=kitchen, action="purpose")

        def adopted(tension, day):
            return Proposal.objects.create(
                circle=kitchen,
                tension=tension,
                status=Proposal.ADOPTED,
                created_at=dt.datetime(2026, 10, 1, tzinfo=dt.UTC),
                decided_at=dt.datetime.combine(day, dt.time(10), tzinfo=dt.UTC),
            )

        adopted("Elections only", dt.date(2026, 11, 5))  # Newer than any change
        adopted("Before the day", dt.date(2026, 11, 2))
        with override_settings(HISTORY_DAYS_PER_PAGE=2):
            first = self.client.get("/history/").content.decode()
            second = self.client.get("/history/?page=2").content.decode()
        self.assertIn("Elections only", first)
        self.assertEqual(
            ("Before the day" in first, "Before the day" in second), (False, True)
        )


class FairyTasksTest(TestCase):
    def test_changes_of_the_app(self):
        """Changes made in the app are audit rows: the daily task turns them
        into the history's changes"""
        from django.core.management import call_command
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.history.audit import structure_from_database
        from governance.roles.models import Accountability, Assignment

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        circle = Role.objects.create(name="Kitchen", is_circle=True)
        circle.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=circle)
        Accountability.objects.create(role=cook, text="Cooking")
        Assignment.objects.create(role=cook, user=ada, focus="Soup")
        Policy.objects.create(role=circle, title="Tea", body="Always")
        day = timezone.localdate() - dt.timedelta(days=5)

        data = structure_from_database(day)
        entry = data["roles"][str(cook.pk)]
        self.assertEqual(
            (entry["name"], entry["circle"], entry["accountabilities"]),
            ("Cook", circle.pk, ["Cooking"]),
        )
        secretary = circle.roles.get(core_role="secretary")
        # Constitutional texts like in GlassFrog's history, in English
        self.assertIn(
            "Scheduling Governance Meetings for the Circle",
            data["roles"][str(secretary.pk)]["accountabilities"],
        )
        history((day, data))

        cook.name = "Chef"
        cook.save()
        call_command("fairy_tasks")
        self.assertEqual(
            list(Change.objects.filter(role=cook).values_list("action", "old", "new")),
            [("name", "Cook", "Chef")],
        )
        self.assertEqual(Change.objects.get(role=cook).date, timezone.localdate())


class RolePageHistoryTest(TestCase):
    def test_renamed_without_a_proposal(self):
        """The role's page shows its changes and former names, not only the
        proposals (GlassFrog's history has changes without proposals)"""
        from governance.accounts.models import User

        self.client.force_login(User.objects.create_user("ada@example.com"))
        circle = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=circle)
        Change.objects.create(
            date=dt.date(2019, 3, 12), role=cook, action="name", old="Kok", new="Cook"
        )

        response = self.client.get(cook.get_absolute_url())
        self.assertContains(response, "Renamed")
        self.assertContains(response, "Kok")
        # Linked to the history, which shows what changed that day
        self.assertContains(
            response, f"/history/?role={cook.pk}&amp;day=2019-03-12#day-2019-03-12"
        )
        self.assertContains(
            self.client.get(f"/history/?role={cook.pk}"), 'id="day-2019-03-12"'
        )


class FormerNamesTest(TestCase):
    def test_once_each(self):
        """Names used twice are listed once, with the day they last ended"""
        from governance.roles.views import former_names

        cook = Role.objects.create(name="Chef")
        for day, old, new in [
            (1, "Cook", "Chef"),
            (2, "Chef", "Cook"),
            (3, "Cook", "Chef"),
        ]:
            Change.objects.create(
                date=dt.date(2025, 1, day), role=cook, action="name", old=old, new=new
            )
        self.assertEqual(former_names(cook), [("Cook", dt.date(2025, 1, 3))])


class MergedListsTest(TestCase):
    def test_accountabilities_of_a_day_are_one_change(self):
        """A day's added and removed accountabilities are one entry, texts
        replaced by similar ones as a diff"""
        from governance.accounts.models import User

        self.client.force_login(User.objects.create_user("ada@example.com"))
        circle = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=circle)
        day = dt.date(2026, 1, 2)
        for action, old, new in [
            ("removed", "Cooking the soup", ""),
            ("added", "", "Cooking the soup daily"),
            ("added", "", "Baking bread"),
            ("removed", "Washing dishes", ""),
        ]:
            Change.objects.create(
                date=day,
                role=cook,
                subject="accountabilities",
                action=action,
                old=old,
                new=new,
            )

        for url in [f"/history/?role={cook.pk}", "/history/"]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, "Accountabilities changed", count=1)
                self.assertNotContains(response, "Accountability added")
                self.assertNotContains(response, "Accountability removed")
                # The replaced text as a diff
                self.assertContains(
                    response, '<ins class="wb-diff-ins"> daily</ins>', html=False
                )
                self.assertContains(response, "Baking bread")
                self.assertContains(response, "Washing dishes")
        self.assertContains(
            self.client.get(cook.get_absolute_url()),
            "Accountabilities changed",
            count=1,
        )


class OperationalItemsTest(TestCase):
    def test_labels(self):
        """Each operational model's changes have labels"""
        from governance.history.views import LABELS
        from governance.roles.models import OPERATIONAL_MODELS

        for model in OPERATIONAL_MODELS:
            for action in ["added", "changed", "removed"]:
                self.assertIn((model.history_kind, action), LABELS)

    def test_diff(self):
        old = {
            "items": {
                "link:1": {"kind": "link", "role": 7, "text": "[Board](https://a)"},
                "metric:2": {"kind": "metric", "role": 7, "text": "Sales"},
            }
        }
        new = {
            "items": {
                "link:1": {"kind": "link", "role": 7, "text": "[Tasks](https://a)"},
                "checklist:3": {"kind": "checklist", "role": 8, "text": "Clean"},
            }
        }
        self.assertEqual(
            sorted(diff_items(old, new)),
            [
                (7, "link", "changed", "[Board](https://a)", "[Tasks](https://a)"),
                (7, "metric", "removed", "Sales", ""),
                (8, "checklist", "added", "", "Clean"),
            ],
        )

    def test_reported_by(self):
        """Another role reporting a metric or checklist item, or the whole
        circle: in the history of the role before and after"""
        import time_machine
        from django.db import connection

        from governance.accounts.models import User
        from governance.roles.models import ChecklistItem

        self.client.force_login(User.objects.create_user("ada@example.com"))
        history()

        def on(day):
            # The audit log has the database's time, not time_machine's
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE audit_logged_actions SET created_at = %s"
                    " WHERE created_at > %s",
                    [
                        dt.datetime(*day, 12, tzinfo=dt.UTC),
                        dt.datetime(2026, 6, 1, tzinfo=dt.UTC),
                    ],
                )

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        baker = Role.objects.create(name="Baker", circle=kitchen)
        item = ChecklistItem.objects.create(role=cook, description="Fridge cleaned")
        on((2026, 1, 1))
        item.role = baker
        item.save()
        on((2026, 1, 2))
        item.role, item.whole_circle = kitchen, True
        item.save()
        on((2026, 1, 3))
        with time_machine.travel(dt.datetime(2026, 1, 3, 14), tick=False):
            update_changes()
        self.assertEqual(
            list(
                Change.objects
                .filter(action="moved")
                .order_by("date")
                .values_list("subject", "role")
            ),
            [("checklist", baker.pk), ("checklist", kitchen.pk)],
        )
        for role in [cook, baker]:
            response = self.client.get(f"/history/?role={role.pk}&operational=1")
            self.assertContains(response, "Checklist item moved")
            self.assertContains(response, "Fridge cleaned")
        response = self.client.get(f"/history/?role={kitchen.pk}&operational=1")
        self.assertContains(response, "Kitchen (whole circle)")

    def test_shown_on_request(self):
        """Links, metrics and checklist items added in the app are changes,
        the history shows them when asked for"""
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.history.audit import structure_from_database
        from governance.roles.models import Link

        self.client.force_login(User.objects.create_user("ada@example.com"))
        circle = Role.objects.create(name="Kitchen", is_circle=True)
        day = timezone.localdate() - dt.timedelta(days=1)
        history((day, structure_from_database(day)))
        Link.objects.create(role=circle, title="Board", url="https://example.com/")
        update_changes(since=timezone.localdate())
        self.assertEqual(
            list(Change.objects.values_list("subject", "action", "role", "new")),
            [("link", "added", circle.pk, "[Board](https://example.com/)")],
        )

        url = f"/history/?role={circle.pk}"
        self.assertNotContains(self.client.get(url), "Link added")
        response = self.client.get(f"{url}&operational=1")
        self.assertContains(response, "Link added")
        self.assertContains(response, 'href="https://example.com/"')
        self.assertNotContains(self.client.get("/history/"), "Link added")
        self.assertContains(self.client.get("/history/?operational=1"), "Link added")
        # Not on the role's page
        self.assertNotContains(self.client.get(circle.get_absolute_url()), "Link added")

    def test_right_away(self):
        """Adding, changing and deleting links and notes on the page or
        through the API is in the history right away, not only at night"""
        from django.utils import timezone

        from governance.accounts.models import APIToken, User
        from governance.history.audit import structure_from_database

        ada = User.objects.create_user("ada@example.com")
        self.client.force_login(ada)
        circle = Role.objects.create(name="Kitchen", is_circle=True)
        day = timezone.localdate() - dt.timedelta(days=1)
        history((day, structure_from_database(day)))
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                f"/roles/{circle.pk}/notes/new/", {"title": "Pots", "body": ""}
            )
        self.assertEqual(
            list(Change.objects.values_list("subject", "action")),
            [("note", "added")],
        )
        _token, secret = APIToken.create_for(user=ada, title="Test", access="write")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                f"/api/roles/{circle.pk}/links/",
                {"title": "Board", "url": "https://example.com/"},
                content_type="application/json",
                headers={"authorization": f"Bearer {secret}"},
            )
        self.assertEqual(
            sorted(Change.objects.values_list("subject", "action")),
            [("link", "added"), ("note", "added")],
        )

    def test_notes(self):
        """Notes are changes like links: their title and body"""
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.history.audit import structure_from_database
        from governance.roles.models import Note

        self.client.force_login(User.objects.create_user("ada@example.com"))
        circle = Role.objects.create(name="Kitchen", is_circle=True)
        day = timezone.localdate() - dt.timedelta(days=1)
        history((day, structure_from_database(day)))
        Note.objects.create(role=circle, title="Ordering", body="By *mail*")
        update_changes(since=timezone.localdate())
        self.assertEqual(
            list(Change.objects.values_list("subject", "action", "role", "new")),
            [("note", "added", circle.pk, "**Ordering**\n\nBy *mail*")],
        )
        url = f"/history/?role={circle.pk}"
        self.assertNotContains(self.client.get(url), "Note added")
        response = self.client.get(f"{url}&operational=1")
        self.assertContains(response, "Note added")
        self.assertContains(response, "<em>mail</em>")
        self.assertNotContains(self.client.get(circle.get_absolute_url()), "Note added")


class OneHistoryTest(TestCase):
    def test_circle_role_and_sub_circles(self):
        """One history page: a circle with its roles (sub-circles on
        request), or one role"""
        from governance.accounts.models import User

        self.client.force_login(User.objects.create_user("ada@example.com"))
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        baker = Role.objects.create(name="Baker", circle=bakery)
        day = dt.date(2026, 1, 2)
        for role, old, new in [
            (kitchen, "Kichen", "Kitchen"),
            (cook, "Kok", "Cook"),
            (bakery, "Bakry", "Bakery"),
            (baker, "Becker", "Baker"),
        ]:
            Change.objects.create(date=day, role=role, action="name", old=old, new=new)

        def names(url):
            text = self.client.get(url).content.decode()
            return {
                name for name in ["Kichen", "Kok", "Bakry", "Becker"] if name in text
            }

        self.assertEqual(
            names(f"/history/?role={kitchen.pk}"), {"Kichen", "Kok", "Bakry"}
        )
        self.assertEqual(
            names(f"/history/?role={kitchen.pk}&sub_circles=on"),
            {"Kichen", "Kok", "Bakry", "Becker"},
        )
        self.assertEqual(names(f"/history/?role={cook.pk}"), {"Kok"})
        # The role chosen, though not a circle; its structure "as of"
        response = self.client.get(f"/history/?role={cook.pk}")
        self.assertContains(
            response, f'<option value="{cook.pk}" selected>Cook</option>', html=True
        )
        self.assertContains(response, f"/roles/{cook.pk}/as-of/")

        # The pages link it
        self.assertContains(
            self.client.get(cook.get_absolute_url()), f"/history/?role={cook.pk}"
        )
        self.assertContains(
            self.client.get(kitchen.get_absolute_url()), f"/history/?role={kitchen.pk}"
        )

    def test_former_sub_circles_and_moved_roles(self):
        """With sub-circles also those removed or turned back into roles
        since; a circle's history lists the proposals of other circles
        which changed its roles (e.g. before they moved in, their past moved
        along) (decided 2026-11-29)"""
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.proposals.models import Proposal

        ada = User.objects.create_user("ada@example.com")
        self.client.force_login(ada)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        bakery = Role.objects.create(
            name="Bakery",
            is_circle=True,
            circle=kitchen,
            archived_on=dt.date(2026, 2, 1),
        )
        baker = Role.objects.create(
            name="Baker", circle=bakery, archived_on=dt.date(2026, 2, 1)
        )
        pastry = Role.objects.create(name="Pastry", circle=kitchen)  # Turned back
        cake = Role.objects.create(
            name="Cake", circle=pastry, archived_on=dt.date(2026, 2, 1)
        )
        cook = Role.objects.create(name="Cook", circle=kitchen)
        day = dt.date(2026, 1, 2)
        for role, old, new in [(baker, "Becker", "Baker"), (cake, "Kake", "Cake")]:
            Change.objects.create(date=day, role=role, action="name", old=old, new=new)
        text = self.client.get(f"/history/?role={kitchen.pk}&sub_circles=on")
        self.assertContains(text, "Becker")
        self.assertContains(text, "Kake")

        # Cook came from elsewhere, renamed there before
        elsewhere = Role.objects.create(name="Elsewhere", is_circle=True)
        renamed = Proposal.objects.create(
            circle=elsewhere,
            proposer=ada,
            tension="Better name",
            status=Proposal.ADOPTED,
            created_at=timezone.now(),
            decided_at=timezone.make_aware(dt.datetime(2026, 1, 2, 10)),
        )
        renamed.roles.add(cook)
        self.assertContains(
            self.client.get(f"/history/?role={kitchen.pk}"), renamed.get_absolute_url()
        )

    def test_page_of_a_day(self):
        """A link to a day opens the page with that day"""
        from governance.accounts.models import User

        self.client.force_login(User.objects.create_user("ada@example.com"))
        cook = Role.objects.create(name="Cook")
        for days in range(3):
            Change.objects.create(
                date=dt.date(2026, 1, 1) + dt.timedelta(days=days),
                role=cook,
                action="purpose",
                old="",
                new=f"Purpose {days}",
            )
        with self.settings(HISTORY_DAYS_PER_PAGE=1):
            response = self.client.get("/history/?day=2026-01-02")
            self.assertContains(response, 'id="day-2026-01-02"')
            self.assertEqual(response.context["page"].number, 2)


class MovedAwayTest(TestCase):
    def test_circle_shows_roles_leaving(self):
        """A circle's history shows the roles which left it (their past
        moved along, their own history has it)"""
        from governance.accounts.models import User

        self.client.force_login(User.objects.create_user("ada@example.com"))
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        bakery = Role.objects.create(name="Bakery", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=bakery)
        Change.objects.create(
            date=dt.date(2025, 2, 2),
            role=cook,
            action="moved",
            old=kitchen.pk,
            new=bakery.pk,
        )
        response = self.client.get(f"/history/?role={kitchen.pk}")
        self.assertContains(response, "Moved to another circle")
        self.assertContains(response, cook.get_absolute_url())

        # Policies too, also out of a circle turned back into a role
        tea = Policy.objects.create(role=bakery, title="Tea")
        Change.objects.create(
            date=dt.date(2025, 2, 3),
            role=bakery,
            policy=tea,
            subject="policy",
            action="moved",
            old=kitchen.pk,
            new=bakery.pk,
        )
        response = self.client.get(f"/history/?role={kitchen.pk}")
        self.assertContains(response, "Tea")
        Role.objects.filter(pk=kitchen.pk).update(is_circle=False)
        response = self.client.get(f"/history/?role={kitchen.pk}")
        self.assertContains(response, "Tea")

    def test_policies_past_moved_along(self):
        """A policy's past moves along with it, like a role's: the circle it
        moved into shows its earlier changes and the proposal adding it,
        the circle it left only its move (decided 2026-12-11)"""
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.proposals.models import Proposal

        ada = User.objects.create_user("ada@example.com")
        self.client.force_login(ada)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        # Added in the bakery, moved up into the kitchen
        tea = Policy.objects.create(role=kitchen, title="Tea")
        Change.objects.create(
            date=dt.date(2025, 2, 2),
            role=bakery,
            policy=tea,
            subject="policy",
            action="added",
            old="",
            new="Tea",
        )
        Change.objects.create(
            date=dt.date(2025, 2, 3),
            role=kitchen,
            policy=tea,
            subject="policy",
            action="moved",
            old=bakery.pk,
            new=kitchen.pk,
        )
        added = Proposal.objects.create(
            circle=bakery,
            proposer=ada,
            tension="Tea",
            status=Proposal.ADOPTED,
            created_at=timezone.now(),
            decided_at=timezone.make_aware(dt.datetime(2025, 2, 2, 10)),
        )
        added.policies.add(tea)

        response = self.client.get(f"/history/?role={kitchen.pk}")
        self.assertContains(response, "Policy added")
        self.assertContains(response, added.get_absolute_url())
        response = self.client.get(f"/history/?role={bakery.pk}")
        self.assertNotContains(response, "Policy added")
        self.assertContains(response, "Policy moved")
        # The circles' own pages too
        self.assertContains(self.client.get(kitchen.get_absolute_url()), "Policy added")
        self.assertNotContains(
            self.client.get(bakery.get_absolute_url()), "Policy added"
        )
        # Moved out of a circle turned back into a role since: its move only
        Role.objects.filter(pk=bakery.pk).update(is_circle=False)
        response = self.client.get(f"/history/?role={bakery.pk}")
        self.assertNotContains(response, "Policy added")
        self.assertContains(response, "Policy moved")


class FormerCircleTest(TestCase):
    def test_roles_of_a_circle_turned_back(self):
        """A circle turned back into a role shows its roles leaving in its
        history, not their whole history"""
        from governance.accounts.models import User

        self.client.force_login(User.objects.create_user("ada@example.com"))
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        bakery = Role.objects.create(name="Bakery", circle=kitchen)  # Turned back
        baker = Role.objects.create(
            name="Baker", circle=bakery, archived_on=dt.date(2025, 3, 1)
        )
        oven = Role.objects.create(name="Oven", circle=kitchen)
        for action, role, old, new in [
            ("name", baker, "Becker", "Baker"),
            ("removed", baker, "Baker", ""),
            ("moved", oven, bakery.pk, kitchen.pk),
        ]:
            Change.objects.create(
                date=dt.date(2025, 3, 1), role=role, action=action, old=old, new=new
            )
        response = self.client.get(f"/history/?role={bakery.pk}")
        self.assertContains(response, baker.get_absolute_url())
        self.assertContains(response, oven.get_absolute_url())
        self.assertNotContains(response, "Becker")

    def test_proposals_of_its_governance(self):
        """A circle turned back into a role lists the proposals of its own
        governance, which made the roles coming and going it shows
        (decided 2026-12-11)"""
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.proposals.models import Proposal

        ada = User.objects.create_user("ada@example.com")
        self.client.force_login(ada)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        bakery = Role.objects.create(name="Bakery", circle=kitchen)  # Turned back
        confectioner = Role.objects.create(
            name="Confectioner", circle=bakery, archived_on=dt.date(2025, 4, 1)
        )
        for date, action in [
            (dt.date(2025, 3, 1), "added"),
            (dt.date(2025, 4, 1), "removed"),
        ]:
            Change.objects.create(date=date, role=confectioner, action=action)
        cakes = Proposal.objects.create(
            circle=bakery,
            proposer=ada,
            tension="Need cakes",
            status=Proposal.ADOPTED,
            created_at=timezone.now(),
            decided_at=timezone.make_aware(dt.datetime(2025, 3, 1, 10)),
        )
        cakes.roles.add(confectioner)
        response = self.client.get(f"/history/?role={bakery.pk}")
        self.assertContains(response, confectioner.get_absolute_url())
        self.assertContains(response, cakes.get_absolute_url())


class WithoutDecidedAtTest(TestCase):
    def test_adopted_without_decided_at(self):
        """Proposals adopted (in GlassFrog) without the moment, next to
        others: the history lists the others, no server error"""
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.proposals.models import Proposal

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        for tension, decided_at in [
            ("Old one", None),
            ("New one", dt.datetime(2026, 1, 2, 10, tzinfo=dt.UTC)),
        ]:
            Proposal.objects.create(
                circle=kitchen,
                tension=tension,
                status=Proposal.ADOPTED,
                created_at=timezone.now(),
                decided_at=decided_at,
            )
        self.client.force_login(ada)
        for url in ["/history/", f"/history/?role={kitchen.pk}"]:
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), "New one")
