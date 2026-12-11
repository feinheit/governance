import datetime as dt

from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.history.audit import (
    canonical,
    rows_on,
    structure_from_database,
    structure_on,
)
from governance.roles.models import Accountability, Assignment, Domain, Policy, Role


class AuditTestCase(TestCase):
    """Without the audit rows other tests committed (e.g. the end-to-end
    tests): the audit table isn't flushed between tests"""

    def setUp(self):
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM audit_logged_actions")


class StructureOnTest(AuditTestCase):
    def test_like_the_snapshot(self):
        """The structure from the audit log is the snapshot's"""
        ada = User.objects.create_user("ada@example.com")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, purpose="Food")
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen, purpose="Soup")
        Accountability.objects.create(role=cook, text="Cooking", position=1)
        Accountability.objects.create(role=cook, text="Tasting", position=0)
        fridge = Domain.objects.create(role=cook, text="The fridge")
        Assignment.objects.create(role=cook, user=ada, focus="Soup")
        Policy.objects.create(role=kitchen, title="Clean up", body="Always")
        Policy.objects.create(role=cook, title="Labels", domain=fridge)
        old = Role.objects.create(name="Old", circle=kitchen)
        # Changes and removals since
        cook.strategy = "Fresh first"
        cook.save()
        Accountability.objects.filter(text="Tasting").delete()
        old.archived_on = timezone.localdate()
        old.save()

        today = timezone.localdate()
        self.assertEqual(
            canonical(structure_on(today)), canonical(structure_from_database(today))
        )
        self.assertEqual(
            structure_on(today)["roles"][str(cook.pk)]["strategy"], "Fresh first"
        )
        self.assertEqual(
            structure_on(today - dt.timedelta(days=1)),
            {"roles": {}, "policies": {}, "items": {}},
        )


class BackfillTest(AuditTestCase):
    def test_backfill(self):
        """The history before the app as audit rows: every day's structure
        comes back from the audit log"""
        import copy

        from governance.history.backfill import backfill

        kitchen = Role.objects.create(name="Kitchen", is_circle=True, purpose="Food")
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen, purpose="Soup")
        cooking = Accountability.objects.create(role=cook, text="Cooking")
        policy = Policy.objects.create(role=kitchen, title="Clean up", body="Always")
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM audit_logged_actions")  # The import's rows

        day3 = dt.date(2026, 3, 1)
        final = structure_from_database(day3)
        day1, day2 = dt.date(2026, 1, 1), dt.date(2026, 2, 1)
        first = copy.deepcopy(final)
        first["roles"][str(cook.pk)] |= {
            "name": "Cook's helper",
            "accountabilities": ["Cooking", None],  # A text not recorded
        }
        first["roles"]["999999"] = first["roles"][str(cook.pk)] | {"name": "Gone"}
        first["policies"][str(policy.pk)]["title"] = "Tidying"
        second = copy.deepcopy(final)
        second["roles"][str(cook.pk)]["accountabilities"] = ["Boiling"]

        backfill([(day1, first), (day2, second), (day3, final)])

        for day, data in [(day1, first), (day2, second), (day3, final)]:
            with self.subTest(day=day):
                self.assertEqual(canonical(structure_on(day)), canonical(data))
        self.assertEqual(
            structure_on(dt.date(2025, 12, 31)),
            {"roles": {}, "policies": {}, "items": {}},
        )
        # The accountability at the end is the real row
        rows = rows_on(day3)["accountabilities"]
        self.assertEqual(rows[cooking.pk]["text"], "Cooking")


class BusyDayTest(AuditTestCase):
    def test_changes_undone_the_same_day(self):
        """Several proposals on one day: the history shows what the day
        changed, not the steps undone the same day"""
        from governance.history.backfill import backfill
        from governance.history.models import Change
        from governance.proposals.instructions import adopt
        from governance.proposals.models import Proposal

        ada = User.objects.create_user("ada@example.com")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        waiter = Role.objects.create(name="Waiter", circle=kitchen)
        dishwasher = Role.objects.create(name="Dishwasher", circle=kitchen)
        bakery = Role.objects.create(name="Bakery", circle=kitchen, is_circle=True)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        Assignment.objects.create(role=cook, user=ada)
        today = timezone.localdate()
        yesterday = today - dt.timedelta(days=1)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM audit_logged_actions")
        backfill([(yesterday, structure_from_database(yesterday))])

        def governance(*instructions):
            return adopt(
                Proposal.objects.create(
                    circle=kitchen,
                    proposer=ada,
                    tension="Busy",
                    created_at=timezone.now(),
                    instructions=list(instructions),
                )
            )

        def rename(role, old, new):
            governance({
                "op": "replace",
                "path": f"/roles/{role.pk}/name",
                "original_value": old,
                "value": new,
            })

        rename(cook, "Cook", "Chef")
        rename(cook, "Chef", "Cook")
        governance({
            "op": "move",
            "path": f"/roles/{bakery.pk}/supporting_circle/roles/{waiter.pk}",
            "from": f"/roles/{waiter.pk}",
        })
        governance({
            "op": "move",
            "path": f"/roles/{waiter.pk}",
            "from": f"/circles/{bakery.pk}/roles/{waiter.pk}",
        })
        governance(
            {"op": "add", "path": "/roles/n1"},
            {"op": "add", "path": "/roles/n1/name", "value": "Temp"},
        )
        temp = Role.objects.get(name="Temp")
        governance({"op": "remove", "path": f"/roles/{temp.pk}"})
        governance({"op": "add", "path": f"/roles/{dishwasher.pk}/supporting_circle"})
        governance({
            "op": "remove",
            "path": f"/roles/{dishwasher.pk}/supporting_circle",
        })
        rename(dishwasher, "Dishwasher", "Washer")  # The day's only change

        self.assertEqual(
            canonical(structure_on(today)), canonical(structure_from_database(today))
        )
        self.assertEqual(
            [
                (change.role, change.action, change.old, change.new)
                for change in Change.objects.filter(date=today)
            ],
            [(dishwasher, "name", "Dishwasher", "Washer")],
        )


class ChangesRightAwayTest(AuditTestCase):
    def test_outside_proposals(self):
        """Assignments, focus, strategies, domain policies, elections and deactivations show in
        the history right away, not only after the nightly job"""
        from django.urls import reverse

        from governance.history.backfill import backfill
        from governance.history.models import Change
        from governance.meetings.elections import record_election
        from governance.meetings.models import Meeting

        root = User.objects.create_superuser("root@example.com", full_name="Root")
        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        fridge = Domain.objects.create(role=cook, text="The fridge")
        today = timezone.localdate()
        yesterday = today - dt.timedelta(days=1)
        assignment = Assignment.objects.create(
            role=cook, user=root, starts_on=yesterday
        )
        pantry = Domain.objects.create(role=cook, text="The pantry")
        cold = Policy.objects.create(role=cook, domain=fridge, title="Cold")
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM audit_logged_actions")
        backfill([(yesterday, structure_from_database(yesterday))])

        def kinds():
            return {
                (change.policy or change.role, change.action)
                for change in Change.objects.filter(date=today)
            }

        self.client.force_login(root)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/roles/{cook.pk}/assignments/", {"user": eve.pk})
        self.assertIn((cook, "assigned"), kinds())

        # Focus and strategy too
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/assignments/{assignment.pk}/", {"focus": "Breakfast"})
        self.assertIn((cook, "focus"), kinds())
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/roles/{kitchen.pk}/strategy/", {"strategy": "Fresh"})
        self.assertIn((kitchen, "strategy"), kinds())

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                f"/roles/{cook.pk}/domain-policies/new/",
                {"title": "Labels", "body": "Always", "domain": fridge.pk},
            )
        self.assertIn((Policy.objects.get(title="Labels"), "added"), kinds())
        # Moved to another domain of the role
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                f"/roles/{cook.pk}/domain-policies/{cold.pk}/",
                {"title": "Cold", "body": "", "domain": pantry.pk},
            )
        self.assertEqual(
            list(
                Change.objects.filter(policy=cold).values_list(
                    "subject", "action", "old", "new"
                )
            ),
            [("policy", "domain", "The fridge", "The pantry")],
        )
        # A domain renamed isn't the policy moving
        with self.captureOnCommitCallbacks(execute=True):
            Domain.objects.filter(pk=pantry.pk).update(text="The larder")
            from governance.history.update import update_today

            update_today()
        self.assertEqual(Change.objects.filter(policy=cold).count(), 1)

        facilitator = kitchen.roles.get(core_role="facilitator")
        meeting = Meeting.objects.create(
            circle=kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_election(meeting, facilitator, eve, today + dt.timedelta(days=365))
        self.assertIn((facilitator, "assigned"), kinds())

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse("admin:accounts_user_change", args=[eve.pk]),
                {"email": eve.email, "full_name": eve.full_name},
            )
        eve.refresh_from_db()
        self.assertFalse(eve.is_active)
        # Assigned and unassigned the same day: neither shows
        self.assertNotIn((cook, "assigned"), kinds())
        self.assertNotIn((facilitator, "assigned"), kinds())


class MovedOutAndBackTest(AuditTestCase):
    def test_circle_turning_back_and_again(self):
        """A circle's last role moved out turns it back into a role, moved
        in again days later it's a circle again: the history of each day,
        its core roles removed and new ones added, the role's meetings of
        each circle while it was there"""
        import time_machine

        from governance.history.models import Change
        from governance.history.update import update_changes
        from governance.meetings.models import Meeting
        from governance.proposals.instructions import adopt
        from governance.proposals.models import Proposal

        days = [dt.date(2026, 10, day) for day in [1, 2, 3]]
        last = [0]

        def on(day):
            """Moves the audit rows written since to noon of ``day``"""
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE audit_logged_actions SET created_at = %s"
                    " WHERE event_id > %s",
                    [
                        timezone.make_aware(dt.datetime.combine(day, dt.time(12))),
                        last[0],
                    ],
                )
                cursor.execute(
                    "SELECT COALESCE(MAX(event_id), 0) FROM audit_logged_actions"
                )
                last[0] = cursor.fetchone()[0]

        def noon(day):
            return time_machine.travel(
                timezone.make_aware(dt.datetime.combine(day, dt.time(12))), tick=False
            )

        ada = User.objects.create_user("ada@example.com")
        with noon(days[0]):
            kitchen = Role.objects.create(name="Kitchen", is_circle=True)
            kitchen.create_core_roles()
            bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
            bakery.create_core_roles()
            first_core = set(bakery.roles.values_list("pk", flat=True))
            baker = Role.objects.create(name="Baker", circle=bakery)
            Assignment.objects.create(role=baker, user=ada, starts_on=days[0])
        on(days[0])

        def move(instruction):
            adopt(
                Proposal.objects.create(
                    circle=kitchen,
                    proposer=ada,
                    tension="Moving",
                    created_at=timezone.now(),
                    instructions=[instruction],
                )
            )

        with noon(days[1]):
            move({
                "op": "move",
                "path": f"/roles/{baker.pk}",
                "from": f"/circles/{bakery.pk}/roles/{baker.pk}",
            })
        on(days[1])
        with noon(days[2]):
            move({
                "op": "move",
                "path": f"/roles/{bakery.pk}/supporting_circle/roles/{baker.pk}",
                "from": f"/roles/{baker.pk}",
            })
        on(days[2])
        bakery.refresh_from_db()
        second_core = set(
            bakery.roles.active().exclude(pk=baker.pk).values_list("pk", flat=True)
        )
        self.assertTrue(bakery.is_circle)
        self.assertFalse(first_core & second_core)

        with noon(days[2]):
            update_changes()
        for day, is_circle, circle, core in [
            (days[0], True, bakery.pk, first_core),
            (days[1], False, kitchen.pk, set()),
            (days[2], True, bakery.pk, second_core),
        ]:
            with self.subTest(day=day):
                roles = structure_on(day)["roles"]
                self.assertEqual(roles[str(bakery.pk)]["is_circle"], is_circle)
                self.assertEqual(roles[str(baker.pk)]["circle"], circle)
                self.assertEqual(
                    {
                        int(pk)
                        for pk, r in roles.items()
                        if r["circle"] == bakery.pk and r["core_role"]
                    },
                    core,
                )
        changes = {
            (c.date, c.role_id, c.action, c.old, c.new)
            for c in Change.objects.filter(subject="")
        }
        for change in [
            (days[1], bakery.pk, "role", "", ""),
            (days[2], bakery.pk, "circle", "", ""),
            (days[1], baker.pk, "moved", bakery.pk, kitchen.pk),
            (days[2], baker.pk, "moved", kitchen.pk, bakery.pk),
            *(
                (days[1], pk, "removed", name, "")
                for pk, name in Role.objects.filter(pk__in=first_core).values_list(
                    "pk", "name"
                )
            ),
            *(
                (days[2], pk, "added", "", name)
                for pk, name in Role.objects.filter(pk__in=second_core).values_list(
                    "pk", "name"
                )
            ),
        ]:
            with self.subTest(change=change):
                self.assertIn(change, changes)

        meetings = [
            Meeting.objects.create(
                circle=circle,
                kind=Meeting.TACTICAL,
                started_at=timezone.make_aware(dt.datetime.combine(day, dt.time(9))),
                ended_at=timezone.make_aware(dt.datetime.combine(day, dt.time(10))),
            )
            for circle, day in [
                (kitchen, days[1]),
                (bakery, days[0]),
                (bakery, days[2]),
            ]
        ]
        self.assertEqual(set(Meeting.objects.of_role(baker)), set(meetings))


class AsOfCorePurposeTest(AuditTestCase):
    def test_core_roles_purpose(self):
        """The core roles' purpose as of a day like on their page: the
        constitution's, the Circle Lead's the circle's"""
        ada = User.objects.create_user("ada@example.com")
        self.client.force_login(ada)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, purpose="Food")
        kitchen.create_core_roles()
        response = self.client.get(
            f"/roles/{kitchen.roles.get(core_role='facilitator').pk}/as-of/"
        )
        self.assertContains(response, "Circle governance and operational practices")
        response = self.client.get(
            f"/roles/{kitchen.roles.get(core_role='lead').pk}/as-of/"
        )
        self.assertEqual(response.context["entry"]["purpose"], "Food")


class ImportedItemsTest(AuditTestCase):
    def test_imported_items_changed_and_removed(self):
        """Links, notes, metrics and checklist items imported from GlassFrog
        had no audit rows (the import deleted its own): seeded at the
        import, changing or deleting them is a change, not an addition"""
        from governance.history.backfill import backfill, seed_items
        from governance.history.models import Change
        from governance.history.update import update_changes
        from governance.roles.models import Metric

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        soups = Metric.objects.create(role=cook, description="Soups")
        salads = Metric.objects.create(role=cook, description="Salads")
        Metric.objects.create(role=cook, description="Desserts")
        yesterday = timezone.localdate() - dt.timedelta(days=1)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM audit_logged_actions")  # The import's rows
        backfill([(yesterday, structure_from_database(yesterday))])

        soups.description = "Soups per day"
        soups.save()
        salads.delete()
        self.assertEqual(seed_items(), yesterday)
        update_changes()
        # Not on GlassFrog's last day either, the import (the migration
        # recomputes from it)
        update_changes(since=yesterday)
        self.assertEqual(
            sorted(
                Change.objects.filter(subject="metric").values_list(
                    "action", "old", "new"
                )
            ),
            [("changed", "Soups", "Soups per day"), ("removed", "Salads", "")],
        )
        self.assertEqual(
            sorted(item["text"] for item in structure_on(yesterday)["items"].values()),
            ["Desserts", "Salads", "Soups"],
        )


class ConcurrentUpdateTest(TransactionTestCase):
    def test_one_after_the_other(self):
        """Two updates of today's changes at once (two requests' on_commit,
        an adoption): the second waits for the first, each change once"""
        import threading
        from unittest import mock

        from governance.history import update
        from governance.history.backfill import backfill
        from governance.history.models import Change

        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM audit_logged_actions")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        today = timezone.localdate()
        yesterday = today - dt.timedelta(days=1)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM audit_logged_actions")
        backfill([(yesterday, structure_from_database(yesterday))])
        cook.name = "Chef"
        cook.save()

        blocked, release = threading.Event(), threading.Event()
        reached = threading.Event()
        reelections = update.reelections

        def slow_reelections(*args):
            if threading.current_thread().name == "first":
                blocked.set()
                release.wait(2)  # The other updates meanwhile, or waits
            else:
                reached.set()
            return reelections(*args)

        def first():
            update.update_changes(since=today)
            connection.close()

        with mock.patch.object(update, "reelections", slow_reelections):
            thread = threading.Thread(target=first, name="first")
            thread.start()
            blocked.wait(5)
            second = threading.Thread(
                target=lambda: (update.update_changes(since=today), connection.close())
            )
            second.start()
            reached.wait(1)  # Doesn't come while it waits for the first
            release.set()
            thread.join()
            second.join()
        self.assertEqual(
            list(Change.objects.filter(date=today).values_list("action", "old", "new")),
            [("name", "Cook", "Chef")],
        )
