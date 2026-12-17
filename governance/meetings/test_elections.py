import datetime as dt

import time_machine
from django.core import mail
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.meetings.elections import due_elections
from governance.meetings.models import Election, Meeting
from governance.roles.models import Assignment, Role


# A Monday
@time_machine.travel(dt.datetime(2026, 12, 7, 9, tzinfo=dt.UTC), tick=False)
class ElectionsTest(TestCase):
    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user("bob@example.com", full_name="Bob")
        self.anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        self.anchor.create_core_roles()
        self.kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, circle=self.anchor
        )
        self.kitchen.create_core_roles()
        self.secretary = self.kitchen.roles.get(core_role="secretary")
        self.facilitator = self.kitchen.roles.get(core_role="facilitator")
        self.rep = self.kitchen.roles.get(core_role="rep")
        Assignment.objects.create(
            role=self.secretary,
            user=self.ada,
            starts_on=dt.date(2026, 1, 1),
            elected_until=dt.date(2026, 12, 20),
        )
        Assignment.objects.create(
            role=self.facilitator,
            user=self.bob,
            starts_on=dt.date(2026, 1, 1),
            elected_until=dt.date(2027, 6, 1),
        )
        self.meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=self.ada,
        )

    def test_due_and_reminders(self):
        self.assertEqual(
            [(role, a and a.user) for role, a in due_elections([self.kitchen])],
            [(self.secretary, self.ada)],
        )
        self.client.force_login(self.ada)
        # A badge in the circle's core roles and on the Role Lead's page,
        # not for the Facilitator, whose term is long
        response = self.client.get(f"/roles/{self.kitchen.pk}/")
        self.assertContains(response, "election due", count=1)
        response = self.client.get(f"/people/{self.ada.pk}/")
        self.assertContains(response, "election due", count=1)
        response = self.client.get(f"/people/{self.bob.pk}/")
        self.assertNotContains(response, "election due")

        call_command("fairy_tasks")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["bob@example.com"])  # Facilitator
        self.assertIn("As Facilitator of Kitchen, you hold", mail.outbox[0].body)
        self.assertIn("* Secretary: Ada, term ends on", mail.outbox[0].body)

    def test_reminders_after_a_failing_step(self):
        """A step of the daily tasks failing doesn't skip the later ones;
        the job still fails, the cron shows it"""
        from unittest import mock

        with (
            mock.patch(
                "governance.management.commands.fairy_tasks.expire_waiting",
                side_effect=RuntimeError("Broken"),
            ),
            self.assertRaises(RuntimeError),
            self.assertLogs("governance.management", "ERROR"),
        ):
            call_command("fairy_tasks")
        self.assertEqual(len(mail.outbox), 1)  # Mondays' reminders

    def test_unfilled_rep_not_due(self):
        """The Circle Rep may stay unfilled, only its term ending is due"""
        self.assertNotIn(self.rep, [role for role, _a in due_elections([self.kitchen])])
        Assignment.objects.create(
            role=self.rep,
            user=self.bob,
            starts_on=dt.date(2026, 1, 1),
            elected_until=timezone.localdate() + dt.timedelta(days=10),
        )
        self.assertIn(self.rep, [role for role, _a in due_elections([self.kitchen])])

    def test_on_the_agenda(self):
        """Starting a governance meeting puts its due elections on the agenda"""
        self.meeting.ended_at = timezone.now()
        self.meeting.save()
        self.client.force_login(self.ada)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = self.kitchen.meetings.running().get()
        self.assertEqual(
            [(item.label, item.owner) for item in meeting.agenda_items.all()],
            [("Election: Secretary", self.bob)],  # The Facilitator
        )

    def test_on_the_agenda_in_the_readers_language(self):
        """The election's item is shown in the reader's language, with the
        role's current name, not as whoever started the meeting saw it"""
        self.meeting.ended_at = timezone.now()
        self.meeting.save()
        self.ada.language = "de"
        self.ada.save()
        self.client.force_login(self.ada)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = self.kitchen.meetings.running().get()
        self.client.force_login(self.bob)
        self.assertContains(
            self.client.get(meeting.get_absolute_url()), "Election: Secretary"
        )
        # The API says which items are elections, of which role
        data = self.client.get(f"/api/meetings/{meeting.pk}/").json()
        self.assertEqual(
            [
                (item["label"], item["is_election"], item["role_id"])
                for item in data["items"]
            ],
            [("Election: Secretary", True, self.secretary.pk)],
        )

    def test_no_proposal_from_an_election(self):
        """An election's item is completed by recording the election, it
        doesn't become a proposal (decided 2026-12-08)"""
        from governance.meetings.models import AgendaItem
        from governance.proposals.models import Proposal

        item = AgendaItem.objects.create(
            meeting=self.meeting,
            label="Election: Secretary",
            is_election=True,
            role=self.secretary,
        )
        self.client.force_login(self.ada)
        self.client.post(f"/agenda/{item.pk}/process/")
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertNotContains(response, "Capture a proposal")
        self.assertContains(response, "Record the election")
        self.client.post(f"/agenda/{item.pk}/proposal/")
        self.assertFalse(Proposal.objects.exists())

    def test_recording_completes_the_item(self):
        """Recording the election completes its item on the agenda"""
        from governance.meetings.models import AgendaItem

        item = AgendaItem.objects.create(
            meeting=self.meeting,
            label="Election: Secretary",
            is_election=True,
            role=self.secretary,
        )
        other = AgendaItem.objects.create(meeting=self.meeting, label="Noise")
        self.client.force_login(self.ada)
        self.client.post(f"/agenda/{item.pk}/process/")
        # The form beside the agenda, for the item's role
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(
            response,
            f'<input type="hidden" name="role" value="{self.secretary.pk}"',
        )
        self.assertContains(response, 'id="current_user"')
        # Recorded, not just done (skipped: removed from the agenda)
        self.assertNotContains(response, f"/agenda/{item.pk}/complete/")
        self.assertContains(response, f"/agenda/{item.pk}/remove/")
        self.client.post(f"/agenda/{item.pk}/complete/")
        item.refresh_from_db()
        self.assertFalse(item.is_completed)
        # Nor through the outcome of tactical meetings' tensions
        response = self.client.post(f"/agenda/{item.pk}/outcome/", {"outcome": "x"})
        self.assertEqual(response.status_code, 403)
        item.refresh_from_db()
        self.assertEqual((item.is_completed, item.outcome), (False, ""))
        self.client.post(
            f"/meetings/{self.meeting.pk}/elections/",
            {
                "role": self.secretary.pk,
                "user": self.ada.pk,
                "term_ends_on": "2027-12-31",
            },
        )
        item.refresh_from_db()
        other.refresh_from_db()
        self.meeting.refresh_from_db()
        self.assertEqual(
            (item.is_completed, other.is_completed, self.meeting.current_item),
            (True, False, None),
        )

    def test_election_item_of_a_role_not_elected_anymore(self):
        """An election item whose role was turned into a circle (or moved,
        removed) meanwhile, e.g. by a proposal adopted earlier in the
        meeting: no form, "Done" closes it"""
        from governance.meetings.models import AgendaItem

        cook = Role.objects.create(
            name="Cook", circle=self.kitchen, is_elected_by_policy=True
        )
        item = AgendaItem.objects.create(
            meeting=self.meeting, label="Election: Cook", is_election=True, role=cook
        )
        self.client.force_login(self.ada)
        self.client.post(f"/agenda/{item.pk}/process/")
        cook.is_circle = True
        cook.save()
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertNotContains(response, 'id="current_user"')
        self.assertNotContains(response, "Record the election")
        self.assertContains(response, "elected in this meeting anymore")
        self.client.post(f"/agenda/{item.pk}/complete/")
        item.refresh_from_db()
        self.assertTrue(item.is_completed)

    def test_election_added_to_the_agenda(self):
        """Those running the meeting put an election on the agenda which
        isn't due (yet), e.g. before the term ends; the Facilitator's"""
        self.client.force_login(self.ada)  # The secretary
        url = f"/meetings/{self.meeting.pk}/agenda/add/"
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(response, "Add election")
        # Recorded beside the agenda only, while its item is processed
        self.assertNotContains(response, "Record the election")
        self.client.post(url, {"election": self.facilitator.pk})
        item = self.meeting.agenda_items.get()
        self.assertEqual(
            (str(item), item.role, item.is_election, item.owner),
            ("Election: Facilitator", self.facilitator, True, self.bob),
        )
        # Not twice
        response = self.client.post(url, {"election": self.facilitator.pk}, follow=True)
        self.assertContains(response, "The election can&#x27;t be added anymore.")
        self.assertEqual(self.meeting.agenda_items.count(), 1)
        # Recorded, it's added again to correct it (decided 2026-12-08: an
        # election can always be held again)
        self.client.post(
            f"/meetings/{self.meeting.pk}/elections/",
            {
                "role": self.facilitator.pk,
                "user": self.bob.pk,
                "term_ends_on": "2027-12-31",
            },
        )
        self.client.post(url, {"election": self.facilitator.pk})
        self.assertEqual(
            [i.is_completed for i in self.meeting.agenda_items.order_by("pk")],
            [True, False],
        )
        # Its form starts from the result recorded in this meeting
        again = self.meeting.agenda_items.order_by("pk").last()
        self.client.post(f"/agenda/{again.pk}/process/")
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(response, f'<option value="{self.bob.pk}" selected>')
        self.assertContains(response, 'value="2027-12-31"')
        # Other members add tensions and their proposals, not elections
        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        Assignment.objects.create(
            role=Role.objects.create(name="Cook", circle=self.kitchen), user=eve
        )
        self.client.force_login(eve)
        self.assertNotContains(
            self.client.get(self.meeting.get_absolute_url()), "Add election"
        )
        self.assertEqual(
            self.client.post(url, {"election": self.secretary.pk}).status_code, 403
        )

    def test_nobody_as_circle_rep(self):
        """The circle decides to go without a Circle Rep: the Rep's assignment
        ends, nothing is due anymore; other elected roles need somebody"""
        Assignment.objects.create(
            role=self.rep,
            user=self.bob,
            starts_on=dt.date(2026, 1, 1),
            elected_until=timezone.localdate() + dt.timedelta(days=10),
        )
        self.client.force_login(self.ada)
        url = f"/meetings/{self.meeting.pk}/elections/"
        self.client.post(url, {"role": self.secretary.pk, "user": ""})
        self.assertFalse(Election.objects.exists())
        self.client.post(url, {"role": self.rep.pk, "user": ""})
        election = Election.objects.get()
        self.assertEqual((election.user, election.term_ends_on), (None, None))
        self.assertFalse(Assignment.objects.current().filter(role=self.rep).exists())
        self.assertNotIn(self.rep, [role for role, _a in due_elections([self.kitchen])])
        self.assertContains(
            self.client.get(self.meeting.get_absolute_url()),
            "nobody, the role stays unfilled",
        )
        # Corrected: Bob holds it again
        self.client.post(
            url,
            {"role": self.rep.pk, "user": self.bob.pk, "term_ends_on": "2027-12-31"},
        )
        self.assertEqual(
            Assignment.objects.current().get(role=self.rep).elected_until,
            dt.date(2027, 12, 31),
        )
        # Nobody after all; the outputs say so, Bob hears he lost the role
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, {"role": self.rep.pk, "user": ""})
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/meetings/{self.meeting.pk}/end/")
        outputs = next(m for m in mail.outbox if m.subject.startswith("Outputs"))
        self.assertIn("Circle Rep: nobody, the role stays unfilled", outputs.body)
        self.assertIn(
            (["bob@example.com"], "Your roles: no longer Circle Rep (Kitchen)"),
            [(m.to, m.subject) for m in mail.outbox],
        )

    def test_record(self):
        self.client.force_login(self.ada)
        url = f"/meetings/{self.meeting.pk}/elections/"
        # Re-elected: the term changes
        self.client.post(
            url,
            {
                "role": self.secretary.pk,
                "user": self.ada.pk,
                "term_ends_on": "2027-12-31",
            },
        )
        assignment = Assignment.objects.current().get(role=self.secretary)
        self.assertEqual(
            (assignment.user, assignment.elected_until),
            (self.ada, dt.date(2027, 12, 31)),
        )
        # Another person: the previous one's term ends
        self.client.post(
            url,
            {
                "role": self.facilitator.pk,
                "user": self.ada.pk,
                "term_ends_on": "2027-12-31",
            },
        )
        self.assertEqual(
            Assignment.objects.current().get(role=self.facilitator).user, self.ada
        )
        self.assertEqual(
            Assignment.objects.get(role=self.facilitator, user=self.bob).ends_on,
            dt.date(2026, 12, 7),
        )
        # Only members may be elected (Bob holds no role in the circle now)
        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        response = self.client.post(
            url,
            {"role": self.rep.pk, "user": eve.pk, "term_ends_on": "2027-12-31"},
            follow=True,
        )
        self.assertContains(response, "Select a valid choice")
        # The Circle Lead can't be the Circle Rep
        lead = self.kitchen.roles.get(core_role="lead")
        Assignment.objects.create(role=lead, user=eve)
        response = self.client.post(
            url,
            {"role": self.rep.pk, "user": eve.pk, "term_ends_on": "2027-12-31"},
            follow=True,
        )
        self.assertContains(response, "A Circle Lead can&#x27;t be the Circle Rep.")
        Assignment.objects.create(
            role=Role.objects.create(name="Cook", circle=self.kitchen), user=self.bob
        )
        # The Circle Rep also holds the circle's role in the super-circle
        self.client.post(
            url,
            {"role": self.rep.pk, "user": self.bob.pk, "term_ends_on": "2027-12-31"},
        )
        self.assertIn(
            self.bob,
            [a.user for a in Assignment.objects.current().filter(role=self.kitchen)],
        )
        self.assertEqual(Election.objects.count(), 3)
        self.assertContains(self.client.get(self.meeting.get_absolute_url()), "Bob")
        # Only elected roles
        response = self.client.post(
            url,
            {"role": lead.pk, "user": self.bob.pk, "term_ends_on": "2027-12-31"},
            follow=True,
        )
        self.assertContains(response, "Select a valid choice")

        outsider = User.objects.create_user("max@example.com", full_name="Max")
        self.client.force_login(outsider)  # Not a member of the circle
        self.assertEqual(self.client.post(url, {}).status_code, 403)

    def test_recorded_again(self):
        """Recording the same role again in the meeting (a correction, a
        second vote) keeps only the latest result"""
        cook = Role.objects.create(name="Cook", circle=self.kitchen)
        Assignment.objects.create(role=cook, user=self.ada)  # Stays a member
        self.client.force_login(self.ada)
        url = f"/meetings/{self.meeting.pk}/elections/"
        for user, term in [(self.bob, "2027-12-31"), (self.ada, "2027-06-30")]:
            self.client.post(
                url,
                {"role": self.secretary.pk, "user": user.pk, "term_ends_on": term},
            )
        self.assertEqual(
            list(self.meeting.elections.values_list("user", "term_ends_on")),
            [(self.ada.pk, dt.date(2027, 6, 30))],
        )
        # Bob's assignment of a moment was a mistake, Ada holds the role
        self.assertEqual(
            [
                (a.user, a.elected_until)
                for a in Assignment.objects.current().filter(role=self.secretary)
            ],
            [(self.ada, dt.date(2027, 6, 30))],
        )
        self.assertFalse(
            Assignment.objects.filter(role=self.secretary, user=self.bob).exists()
        )

    def test_corrected_back(self):
        """A result corrected back to the Role Lead in the meeting undoes it: Ada
        keeps her assignment with the new term; each recording mails what it
        changed (decided 2026-12-17)"""
        from governance.meetings.activity import end_meeting

        Assignment.objects.create(role=self.facilitator, user=self.ada)
        self.client.force_login(self.ada)
        url = f"/meetings/{self.meeting.pk}/elections/"
        for user in [self.bob, self.ada]:
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(
                    url,
                    {
                        "role": self.secretary.pk,
                        "user": user.pk,
                        "term_ends_on": "2027-12-31",
                    },
                )
        self.assertEqual(
            list(
                Assignment.objects.filter(role=self.secretary).values_list(
                    "user", "starts_on", "ends_on", "elected_until"
                )
            ),
            [(self.ada.pk, dt.date(2026, 1, 1), None, dt.date(2027, 12, 31))],
        )
        self.assertEqual(
            [(m.to[0], m.subject) for m in mail.outbox],
            [
                ("ada@example.com", "Your roles: no longer Secretary (Kitchen)"),
                ("bob@example.com", "Your roles: Secretary (Kitchen)"),
                ("ada@example.com", "Your roles: Secretary (Kitchen)"),
                ("bob@example.com", "Your roles: no longer Secretary (Kitchen)"),
            ],
        )
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            end_meeting(self.meeting)
        self.assertEqual(
            [m.subject for m in mail.outbox if m.subject.startswith("Your roles")], []
        )

    def test_corrected_back_to_somebody_assigned_today(self):
        """Ada was assigned today (before the meeting): the election of Bob
        removes her assignment (ending the day it started), correcting the
        result back to her brings it back as it was"""
        self.secretary.assignments.all().delete()
        cook = Role.objects.create(name="Cook", circle=self.kitchen)
        Assignment.objects.create(role=cook, user=self.ada)  # Stays a member
        today = timezone.localdate()
        Assignment.objects.create(
            role=self.secretary,
            user=self.ada,
            focus="Minutes",
            starts_on=today,
            elected_until=dt.date(2027, 3, 1),
        )
        self.client.force_login(self.ada)
        url = f"/meetings/{self.meeting.pk}/elections/"
        self.client.post(
            url,
            {
                "role": self.secretary.pk,
                "user": self.bob.pk,
                "term_ends_on": "2027-12-31",
            },
        )
        self.assertFalse(
            Assignment.objects.filter(role=self.secretary, user=self.ada).exists()
        )
        self.client.post(
            url,
            {
                "role": self.secretary.pk,
                "user": self.ada.pk,
                "term_ends_on": "2027-12-31",
            },
        )
        self.assertEqual(
            list(
                Assignment.objects.filter(role=self.secretary).values_list(
                    "user", "focus", "starts_on", "ends_on", "elected_until"
                )
            ),
            [(self.ada.pk, "Minutes", today, None, dt.date(2027, 12, 31))],
        )

    def test_elected_announced_when_recorded(self):
        """Elections are announced when recorded, a correction too, not
        again when the meeting ends (decided 2026-12-17)"""
        from governance.meetings.activity import end_meeting

        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        for user in [self.ada, eve]:
            Assignment.objects.create(role=self.facilitator, user=user)
        self.client.force_login(self.ada)
        url = f"/meetings/{self.meeting.pk}/elections/"
        for user in [self.bob, eve]:
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(
                    url,
                    {
                        "role": self.secretary.pk,
                        "user": user.pk,
                        "term_ends_on": "2027-12-31",
                    },
                )
        self.assertFalse(
            Assignment.objects.filter(role=self.secretary, user=self.bob).exists()
        )
        self.assertEqual(
            [(m.to[0], m.subject) for m in mail.outbox],
            [
                ("ada@example.com", "Your roles: no longer Secretary (Kitchen)"),
                ("bob@example.com", "Your roles: Secretary (Kitchen)"),
                ("bob@example.com", "Your roles: no longer Secretary (Kitchen)"),
                ("eve@example.com", "Your roles: Secretary (Kitchen)"),
            ],
        )
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            end_meeting(self.meeting)
        self.assertEqual(
            [m.subject for m in mail.outbox if m.subject.startswith("Your roles")], []
        )

    def test_circle_turning_back(self):
        """A circle which lost its last roles in its meeting turns back into
        a role when the meeting ends: those losing its core roles hear about
        it, the outputs mark the election"""
        from governance.meetings.activity import end_meeting
        from governance.proposals.instructions import adopt
        from governance.proposals.models import Proposal

        cook = Role.objects.create(name="Cook", circle=self.kitchen)
        Assignment.objects.create(role=cook, user=self.ada)
        self.client.force_login(self.ada)
        self.client.post(
            f"/meetings/{self.meeting.pk}/elections/",
            {
                "role": self.facilitator.pk,
                "user": self.ada.pk,
                "term_ends_on": "2027-12-31",
            },
        )
        adopt(
            Proposal.objects.create(
                circle=self.kitchen,
                proposer=self.ada,
                meeting=self.meeting,
                status=Proposal.IN_MEETING,
                tension="No more cooking",
                created_at=timezone.now(),
                instructions=[{"op": "remove", "path": f"/roles/{cook.pk}"}],
            )
        )
        # Those absent hear about their roles only (decided 2026-12-17)
        self.meeting.attendees.set([self.ada])
        with self.captureOnCommitCallbacks(execute=True):
            end_meeting(self.meeting)
        self.kitchen.refresh_from_db()
        self.assertFalse(self.kitchen.is_circle)
        # Ada loses the core roles like from assigning (decided 2026-12-17)
        self.assertEqual(
            [m.subject for m in mail.outbox if m.subject.startswith("Your roles")],
            [
                "Your roles: no longer Facilitator (Kitchen), no longer Secretary (Kitchen)"
            ],
        )
        # The outputs list the election, marked
        outputs = next(m for m in mail.outbox if m.subject.startswith("Outputs"))
        self.assertIn(
            "Facilitator: Ada (until 31.12.2027, the role doesn't exist anymore)",
            outputs.body,
        )
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(response, "the role doesn't exist anymore")

    def test_corrected_after_midnight(self):
        """A meeting running past midnight corrects an election: the result
        corrected away never held the role"""
        cook = Role.objects.create(name="Cook", circle=self.kitchen)
        for user in [self.ada, self.bob]:  # Stay members
            Assignment.objects.create(role=cook, user=user)
        self.client.force_login(self.ada)
        url = f"/meetings/{self.meeting.pk}/elections/"
        for user, at in [
            (self.ada, dt.datetime(2026, 12, 7, 22, 50, tzinfo=dt.UTC)),
            (self.bob, dt.datetime(2026, 12, 7, 23, 10, tzinfo=dt.UTC)),
        ]:
            with time_machine.travel(at, tick=False):
                self.client.post(
                    url,
                    {
                        "role": self.facilitator.pk,
                        "user": user.pk,
                        "term_ends_on": "2027-12-31",
                    },
                )
        self.assertEqual(
            list(
                Assignment.objects.filter(role=self.facilitator).values_list(
                    "user", "starts_on", "ends_on", "elected_until"
                )
            ),
            [(self.bob.pk, dt.date(2026, 1, 1), None, dt.date(2027, 12, 31))],
        )

    def test_rep_corrected_after_midnight(self):
        """Correcting a Circle Rep's election after midnight undoes the
        circle's role in the super-circle too: the person corrected away
        never held it, the previous Rep holds it without a gap"""
        from governance.roles.assignments import sync_circle_role_leads

        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        Assignment.objects.create(
            role=Role.objects.create(name="Cook", circle=self.kitchen), user=eve
        )
        since = dt.date(2026, 1, 1)
        Assignment.objects.create(role=self.rep, user=self.bob, starts_on=since)
        sync_circle_role_leads(self.kitchen, since)
        self.client.force_login(self.ada)
        url = f"/meetings/{self.meeting.pk}/elections/"
        for user, at in [
            (self.ada, dt.datetime(2026, 12, 7, 22, 50, tzinfo=dt.UTC)),
            (eve, dt.datetime(2026, 12, 7, 23, 10, tzinfo=dt.UTC)),  # Local 00:10
        ]:
            with time_machine.travel(at, tick=False):
                self.client.post(
                    url,
                    {
                        "role": self.rep.pk,
                        "user": user.pk,
                        "term_ends_on": "2027-12-31",
                    },
                )
        self.assertEqual(
            sorted(
                (a.user.full_name, a.starts_on, a.ends_on)
                for a in Assignment.objects.filter(role=self.kitchen)
            ),
            [
                ("Bob", since, dt.date(2026, 12, 8)),
                ("Eve", dt.date(2026, 12, 8), None),
            ],
        )

    def test_rep_corrected(self):
        """A Circle Rep corrected in the meeting: only the one recorded last
        holds the circle's role in the super-circle"""
        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        for user in [self.ada, eve]:
            Assignment.objects.create(role=self.facilitator, user=user)
        self.client.force_login(self.ada)
        url = f"/meetings/{self.meeting.pk}/elections/"
        for user in [self.ada, eve]:
            self.client.post(
                url,
                {"role": self.rep.pk, "user": user.pk, "term_ends_on": "2027-12-31"},
            )
        self.assertEqual(
            [a.user for a in Assignment.objects.current().filter(role=self.rep)], [eve]
        )
        self.assertEqual(
            [a.user for a in Assignment.objects.current().filter(role=self.kitchen)],
            [eve],
        )

    def test_due_two_weeks_ahead(self):
        """Terms are due 14 days before they end, not earlier"""
        self.facilitator.assignments.update(elected_until=dt.date(2026, 12, 22))
        self.assertNotIn(
            self.facilitator, [role for role, _a in due_elections([self.kitchen])]
        )
        self.facilitator.assignments.update(elected_until=dt.date(2026, 12, 21))
        self.assertIn(
            self.facilitator, [role for role, _a in due_elections([self.kitchen])]
        )

    def test_held_without_a_term(self):
        """A role becoming elected while somebody holds it: its Role Lead has no
        term, the role is due for an election"""
        cook = Role.objects.create(name="Cook", circle=self.kitchen)
        Assignment.objects.create(role=cook, user=self.bob)
        Role.objects.filter(pk=cook.pk).update(is_elected_by_policy=True)
        self.assertIn(
            (cook, self.bob),
            [(role, a and a.user) for role, a in due_elections([self.kitchen])],
        )
        self.client.force_login(self.ada)
        self.assertContains(
            self.client.get(self.kitchen.get_absolute_url()), "election due"
        )

    def test_term_in_the_future(self):
        self.client.force_login(self.ada)
        self.client.post(
            f"/meetings/{self.meeting.pk}/elections/",
            {
                "role": self.secretary.pk,
                "user": self.bob.pk,
                "term_ends_on": "2026-12-07",
            },
        )
        self.assertFalse(Election.objects.exists())
        self.assertEqual(
            Assignment.objects.current().get(role=self.secretary).user, self.ada
        )

    def test_elected_by_policy(self):
        cook = Role.objects.create(name="Cook", circle=self.kitchen)
        self.assertFalse(cook.is_elected)
        self.client.force_login(self.ada)  # The kitchen's Secretary
        self.assertContains(self.client.get(f"/roles/{cook.pk}/"), "Settings")
        self.client.post(f"/roles/{cook.pk}/settings/", {"is_elected_by_policy": "on"})
        cook.refresh_from_db()
        self.assertTrue(cook.is_elected)
        self.assertContains(self.client.get(f"/roles/{cook.pk}/"), "elected by policy")
        # Elected now: an election, not the Circle Leads assign it (they
        # only end assignments, resigning)
        self.assertNotContains(
            self.client.get(f"/roles/{cook.pk}/assignments/"), "Assign somebody"
        )
        self.assertIn(cook, [role for role, _a in due_elections([self.kitchen])])
        self.client.post(
            f"/meetings/{self.meeting.pk}/elections/",
            {"role": cook.pk, "user": self.bob.pk, "term_ends_on": "2027-12-31"},
        )
        self.assertEqual(Assignment.objects.current().get(role=cook).user, self.bob)

        # The circle's own setting, which sub-circles inherit (a decision,
        # 5.2.1 applies such policies only in the circle unless they say so)
        response = self.client.get(f"/roles/{self.kitchen.pk}/settings/")
        self.assertContains(response, "applies to all sub-circles")
        # Empty: what applies then
        self.assertContains(response, 'placeholder="no time limit"')
        self.anchor.async_acceptance_days = 4
        self.anchor.save()
        response = self.client.get(f"/roles/{self.kitchen.pk}/settings/")
        self.assertContains(response, 'placeholder="4 (set by Example Ltd)"')
        self.client.post(
            f"/roles/{self.kitchen.pk}/settings/", {"async_acceptance_days": "2"}
        )
        self.kitchen.refresh_from_db()
        self.assertEqual(self.kitchen.async_acceptance_days, 2)
        self.assertContains(self.client.get(f"/roles/{self.kitchen.pk}/"), "2 days")

        # Others don't, core roles have no settings
        self.assertEqual(
            self.client.get(f"/roles/{self.secretary.pk}/settings/").status_code, 403
        )
        self.client.force_login(self.bob)
        self.assertEqual(
            self.client.get(f"/roles/{cook.pk}/settings/").status_code, 403
        )

    def test_replaced_in_a_removed_role(self):
        """Somebody replaced by an election hears about it when it's
        recorded, also when the meeting removes the role afterwards; not the
        outputs (decided 2026-12-17)"""
        from governance.proposals.instructions import adopt
        from governance.proposals.models import Proposal

        yan = User.objects.create_user("yan@example.com", full_name="Yan")
        taster = Role.objects.create(
            name="Taster", circle=self.kitchen, is_elected_by_policy=True
        )
        Assignment.objects.create(role=taster, user=yan, starts_on=dt.date(2026, 1, 1))
        self.client.force_login(self.ada)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                f"/meetings/{self.meeting.pk}/elections/",
                {"role": taster.pk, "user": self.bob.pk, "term_ends_on": "2027-12-31"},
            )
        self.assertIn(
            ("yan@example.com", "Your roles: no longer Taster (Kitchen)"),
            [(m.to[0], m.subject) for m in mail.outbox],
        )
        adopt(
            Proposal.objects.create(
                circle=self.kitchen,
                proposer=self.ada,
                role=self.secretary,
                meeting=self.meeting,
                status=Proposal.IN_MEETING,
                tension="No tasting",
                created_at=timezone.now(),
                instructions=[{"op": "remove", "path": f"/roles/{taster.pk}"}],
            )
        )


class ElectionsAndRestructuringTest(TestCase):
    def test_removed_and_reverted_circles(self):
        """Elections of circles removed or turned back into roles aren't due
        anymore; a role elected by policy keeps being elected where it
        moves"""
        from governance.notifications.mails import elections_due
        from governance.proposals.instructions import adopt
        from governance.proposals.models import Proposal

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        today = timezone.localdate()
        for core_role in ["facilitator", "secretary"]:
            Assignment.objects.create(
                role=kitchen.roles.get(core_role=core_role),
                user=ada,
                elected_until=today + dt.timedelta(days=365),
            )
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        Assignment.objects.create(
            role=bakery.roles.get(core_role="secretary"),
            user=bob,
            elected_until=today + dt.timedelta(days=10),
        )
        pastry = Role.objects.create(name="Pastry", is_circle=True, circle=kitchen)
        pastry.create_core_roles()
        taster = Role.objects.create(
            name="Taster", circle=pastry, is_elected_by_policy=True
        )
        circles = list(Role.objects.active().circles())
        self.assertIn(bakery, {role.circle for role, _a in due_elections(circles)})

        adopt(
            Proposal.objects.create(
                circle=kitchen,
                proposer=ada,
                tension="Smaller kitchen",
                created_at=timezone.now(),
                instructions=[
                    {"op": "remove", "path": f"/roles/{bakery.pk}"},
                    {
                        "op": "move",
                        "path": f"/roles/{taster.pk}",
                        "from": f"/circles/{pastry.pk}/roles/{taster.pk}",
                    },
                ],
            )
        )
        pastry.refresh_from_db()
        self.assertFalse(pastry.is_circle)
        circles = list(Role.objects.active().circles())
        self.assertEqual(
            [(role, a) for role, a in due_elections(circles)], [(taster, None)]
        )
        self.client.force_login(ada)
        self.assertContains(self.client.get(kitchen.get_absolute_url()), "election due")

        elections_due()
        self.assertEqual([m.to for m in mail.outbox], [["ada@example.com"]])
        self.assertIn("* Taster: nobody elected", mail.outbox[0].body)


class ElectionsDueTest(TestCase):
    def test_reminder_to_the_facilitator(self):
        """The Facilitator triggers elections (5.3.5), the stand-ins of 5.3.6
        while there's none"""
        from governance.notifications.mails import elections_due

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Role.objects.create(name="Taster", circle=kitchen, is_elected_by_policy=True)
        facilitator = Assignment.objects.create(
            role=kitchen.roles.get(core_role="facilitator"), user=ada
        )
        secretary = Assignment.objects.create(
            role=kitchen.roles.get(core_role="secretary"), user=bob
        )
        Assignment.objects.create(role=kitchen.roles.get(core_role="lead"), user=ada)
        elections_due()
        self.assertEqual([m.to for m in mail.outbox], [["ada@example.com"]])
        facilitator.delete()
        mail.outbox = []
        elections_due()
        self.assertEqual([m.to for m in mail.outbox], [["bob@example.com"]])
        self.assertIn(
            "Kitchen has no Facilitator, so as Secretary you hold",
            mail.outbox[0].body,
        )
        secretary.delete()
        mail.outbox = []
        elections_due()
        self.assertEqual([m.to for m in mail.outbox], [["ada@example.com"]])
        self.assertIn(
            "Kitchen has neither Facilitator nor Secretary, so as Circle Lead",
            mail.outbox[0].body,
        )


class ElectionItemsRoleMigrationTest(TestCase):
    def test_migrations(self):
        """Election items stored before they knew their role get the role
        of the meeting's circle with their label's name which existed when
        the meeting started, not one archived before (0012 took those,
        0013 corrects them)"""
        from importlib import import_module

        from django.apps import apps

        from governance.meetings.models import AgendaItem

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        old = Role.objects.create(
            name="Cook",
            circle=kitchen,
            is_elected_by_policy=True,
            archived_on=dt.date(2025, 5, 1),
        )
        cook = Role.objects.create(
            name="Cook", circle=kitchen, is_elected_by_policy=True
        )
        meeting = Meeting.objects.create(
            circle=kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=dt.datetime(2026, 3, 1, 9, tzinfo=dt.UTC),
        )
        item = AgendaItem.objects.create(
            meeting=meeting, label="Election: Cook", is_election=True
        )
        import_module(
            "governance.meetings.migrations.0012_election_items_role"
        ).election_roles(apps, None)
        item.refresh_from_db()
        self.assertEqual(item.role, cook)
        # Corrected where 0012 took the archived one
        AgendaItem.objects.filter(pk=item.pk).update(role=old)
        import_module(
            "governance.meetings.migrations.0013_election_items_role_then"
        ).election_roles_then(apps, None)
        item.refresh_from_db()
        self.assertEqual(item.role, cook)
