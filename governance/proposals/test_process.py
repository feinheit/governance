import datetime as dt

import time_machine
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.proposals.instructions import ProposalError
from governance.proposals.models import Proposal, Response
from governance.proposals.process import (
    adopt_due_proposals,
    expire_waiting,
    publish,
    respond,
)
from governance.roles.models import Assignment, Role


NOW = dt.datetime(2026, 12, 1, 9, tzinfo=dt.UTC)


@time_machine.travel(NOW, tick=False)
class ProcessTest(TestCase):
    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user("bob@example.com", full_name="Bob")
        self.eve = User.objects.create_user("eve@example.com", full_name="Eve")
        self.kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, async_acceptance_days=2
        )
        self.kitchen.create_core_roles()
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        for user in [self.ada, self.bob]:
            Assignment.objects.create(role=self.cook, user=user)

    def proposal(self, **kwargs):
        kwargs.setdefault("role", self.cook)
        return Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Better name",
            created_at=timezone.now(),
            instructions=[
                {"op": "test", "path": f"/roles/{self.cook.pk}"},
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                },
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
            **kwargs,
        )

    def test_publish_a_draft_changed_meanwhile(self):
        """Publishing checks and records the draft as saved at that moment,
        e.g. in another tab, not as loaded before: the old version's roles
        stayed listed as changed by it"""
        from unittest import mock

        from governance import locking

        sales = Role.objects.create(name="Sales", circle=self.kitchen)
        proposal = self.proposal()
        lock_structure = locking.lock_structure

        def changed_meanwhile():
            lock_structure()
            draft = Proposal.objects.get(pk=proposal.pk)
            draft.instructions = [
                {
                    "op": "replace",
                    "path": f"/roles/{sales.pk}/name",
                    "original_value": "Sales",
                    "value": "Selling",
                }
            ]
            with mock.patch.object(locking, "lock_structure", lock_structure):
                draft.save()

        with mock.patch.object(locking, "lock_structure", changed_meanwhile):
            publish(proposal)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.PUBLISHED)
        self.assertEqual(proposal.instructions[0]["path"], f"/roles/{sales.pk}/name")
        self.assertEqual(list(proposal.roles.all()), [sales])

    def test_published_again_while_due(self):
        """The hourly task doesn't adopt a due proposal in the version it
        loaded when its proposer took it back, changed and published it
        again meanwhile: its new round decides"""
        from unittest import mock

        from governance.proposals import process

        proposal = publish(self.proposal())
        Proposal.objects.filter(pk=proposal.pk).update(
            deadline=timezone.now() - dt.timedelta(hours=1)
        )
        locked_status = process.locked_status

        def published_again(p, **kwargs):
            if not getattr(published_again, "done", False):
                published_again.done = True
                other = Proposal.objects.get(pk=p.pk)
                process.back_to_draft(other)
                other.instructions[1]["value"] = "Chef de cuisine"
                other.save()
                publish(other)
            return locked_status(p, **kwargs)

        with mock.patch.object(process, "locked_status", published_again):
            adopt_due_proposals()
        proposal.refresh_from_db()
        self.cook.refresh_from_db()
        self.assertEqual(
            (proposal.status, self.cook.name), (Proposal.PUBLISHED, "Cook")
        )

    def test_due_after_one_failing(self):
        """A proposal whose adoption fails unexpectedly doesn't keep the
        hourly task from adopting those after it; the task still fails"""
        from unittest import mock

        from governance.proposals import process

        failing = publish(self.proposal())
        proposal = self.proposal()
        proposal.instructions = [
            {"op": "replace", "path": f"/roles/{self.cook.pk}/aim", "value": "Food"}
        ]
        proposal.save()
        publish(proposal)
        adopt = process.adopt

        def fail(p):
            if p == failing:
                raise ValueError("Unexpected")
            return adopt(p)

        with (
            time_machine.travel(NOW + dt.timedelta(days=3), tick=False),
            mock.patch.object(process, "adopt", fail),
            self.assertLogs("governance.management.steps", "ERROR"),
            self.assertRaisesMessage(ValueError, "Unexpected"),
        ):
            adopt_due_proposals()
        failing.refresh_from_db()
        proposal.refresh_from_db()
        self.assertEqual(
            (failing.status, proposal.status), (Proposal.PUBLISHED, Proposal.ADOPTED)
        )

    def test_adopted_twice_at_once(self):
        """Two requests (or a click and the hourly task) adopting the same
        proposal: the second one changes nothing"""
        from governance.proposals.instructions import adopt
        from governance.proposals.process import try_adopting

        proposal = self.proposal(status=Proposal.PUBLISHED)
        proposal.instructions = [
            {"op": "add", "path": "/roles/n1"},
            {"op": "add", "path": "/roles/n1/name", "value": "Baker"},
        ]
        proposal.save()
        first = Proposal.objects.get(pk=proposal.pk)
        second = Proposal.objects.get(pk=proposal.pk)  # Loaded before
        adopt(first)
        with self.assertRaises(ProposalError):
            adopt(second)
        self.assertFalse(try_adopting(Proposal.objects.get(pk=proposal.pk)))
        stale = Proposal.objects.get(pk=proposal.pk)
        stale.status = Proposal.PUBLISHED
        self.assertFalse(try_adopting(stale))
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.ADOPTED)
        self.assertEqual(Role.objects.filter(name="Baker").count(), 1)

    def test_back_to_draft_or_withdrawn_after_adoption(self):
        """The proposer taking a proposal back or withdrawing it while the
        last consent adopts it (the page loaded it before): it stays
        adopted"""
        from governance.proposals.process import back_to_draft, retract

        for action in [back_to_draft, retract]:
            proposal = publish(self.proposal())
            stale = Proposal.objects.get(pk=proposal.pk)
            respond(Proposal.objects.get(pk=proposal.pk), self.bob, Response.CONSENT)
            with self.assertRaises(ProposalError):
                action(stale)
            proposal.refresh_from_db()
            self.assertEqual(proposal.status, Proposal.ADOPTED)
            self.cook.refresh_from_db()
            self.cook.name = "Cook"
            self.cook.save()

    def test_meeting_request_taken_back(self):
        """Others request a meeting too while the proposal waits; who
        requested one changes their mind while it isn't on an agenda: once no
        request remains, it's published again, the time it waited doesn't
        count against its deadline, everybody who got it learns it (decided
        2026-11-29); not once on an agenda (test_no_take_back_after_an_agenda).
        How many requested a meeting isn't shown: nobody relies on others'
        requests."""
        from django.core import mail

        from governance.proposals.process import response_summary

        zoe = User.objects.create_user("zoe@example.com", full_name="Zoe")
        for user in [self.eve, zoe]:  # Zoe doesn't respond
            Assignment.objects.create(role=self.cook, user=user)
        proposal = publish(self.proposal())  # Deadline in two days
        with time_machine.travel(NOW + dt.timedelta(days=1), tick=False):
            respond(proposal, self.bob, Response.MEETING, "Too short")
        self.assertEqual(proposal.status, Proposal.IN_MEETING)
        # Eve requests one too, and can't consent while it waits
        self.client.force_login(self.eve)
        page = self.client.get(proposal.get_absolute_url())
        self.assertContains(page, 'value="meeting"')
        self.assertContains(page, "A meeting has already been requested.")
        self.assertNotContains(page, 'value="consent"')
        self.assertNotContains(page, "meeting requested")
        with time_machine.travel(NOW + dt.timedelta(days=2), tick=False):
            respond(proposal, self.eve, Response.MEETING)
        with self.assertRaises(ProposalError):  # Once
            respond(proposal, self.eve, Response.MEETING)
        # Bob changes his mind, Eve's request remains
        self.client.force_login(self.bob)
        page = self.client.get(proposal.get_absolute_url())
        self.assertContains(page, 'value="consent"')
        self.assertContains(page, "You requested a meeting.")
        with time_machine.travel(NOW + dt.timedelta(days=3), tick=False):
            respond(proposal, self.bob, Response.CONSENT)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.IN_MEETING)
        # Bob's concern isn't one anymore
        self.assertFalse(response_summary(proposal)["responses"].exists())
        # Eve too: async again, the three days it waited added to the
        # deadline
        mail.outbox = []
        with (
            time_machine.travel(NOW + dt.timedelta(days=4), tick=False),
            self.captureOnCommitCallbacks(execute=True),
        ):
            respond(proposal, self.eve, Response.CONSENT)
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.status, proposal.deadline),
            (Proposal.PUBLISHED, NOW + dt.timedelta(days=5)),
        )
        self.assertEqual(
            sorted(m.to[0] for m in mail.outbox),
            [self.ada.email, self.bob.email, self.eve.email, zoe.email],
        )
        with time_machine.travel(NOW + dt.timedelta(days=5, minutes=1), tick=False):
            self.assertEqual(adopt_due_proposals(), [proposal])

    def test_meeting_request_taken_back_by_the_last(self):
        """Taking back the only request for a meeting, with everybody else
        having consented before: adopted at once, not at the deadline"""
        Assignment.objects.create(role=self.cook, user=self.eve)
        proposal = publish(self.proposal())
        respond(proposal, self.eve, Response.CONSENT)
        respond(proposal, self.bob, Response.MEETING)
        self.assertEqual(proposal.status, Proposal.IN_MEETING)
        respond(proposal, self.bob, Response.CONSENT)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.ADOPTED)
        self.cook.refresh_from_db()
        self.assertEqual(self.cook.name, "Chef")

    def test_no_take_back_after_an_agenda(self):
        """Requests and taking them back only until the proposal was on an
        agenda (a meeting may have processed and amended it, consents were
        to another version), and only when a request stopped the async
        period, not a failed adoption; who requested it isn't shown"""
        from governance.meetings.activity import end_meeting
        from governance.meetings.models import Meeting
        from governance.proposals.process import response_kinds

        zoe = User.objects.create_user("zoe@example.com", full_name="Zoe")
        for user in [self.eve, zoe]:
            Assignment.objects.create(role=self.cook, user=user)
        proposal = publish(self.proposal())
        respond(proposal, self.bob, Response.MEETING)
        self.client.force_login(zoe)
        self.assertNotContains(self.client.get(proposal.get_absolute_url()), "Bob")
        meeting = Meeting.objects.create(
            circle=self.kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        self.client.force_login(self.ada)
        self.client.post(
            f"/meetings/{meeting.pk}/agenda/add/", {"proposal": proposal.pk}
        )
        end_meeting(meeting)
        proposal.refresh_from_db()
        self.assertEqual(response_kinds(proposal, self.bob), [Response.COMMENT])
        # Also added to another one and removed
        other = Meeting.objects.create(
            circle=self.kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        self.client.post(f"/meetings/{other.pk}/agenda/add/", {"proposal": proposal.pk})
        self.client.post(f"/agenda/{other.agenda_items.get().pk}/remove/")
        proposal.refresh_from_db()
        self.assertEqual(response_kinds(proposal, self.bob), [Response.COMMENT])
        self.assertEqual(response_kinds(proposal, zoe), [Response.COMMENT])

        # Waiting because it couldn't be adopted async: nothing to take back
        failed = publish(self.proposal())
        Assignment.objects.filter(user=self.ada).delete()
        with time_machine.travel(NOW + dt.timedelta(days=2, minutes=1), tick=False):
            adopt_due_proposals()
        failed.refresh_from_db()
        self.assertEqual(failed.status, Proposal.IN_MEETING)
        self.assertEqual(response_kinds(failed, self.bob), [Response.COMMENT])

    def test_request_taken_back_after_a_conflict(self):
        """A change adopted while the proposal waited conflicts with it:
        taking the request back makes it its proposer's draft with the
        conflict mail, like a published one at the adoption, not async"""
        from django.core import mail

        from governance.proposals.instructions import adopt

        Assignment.objects.create(role=self.cook, user=self.eve)
        proposal = publish(self.proposal())
        respond(proposal, self.bob, Response.MEETING)
        other = self.proposal()
        other.instructions[1]["value"] = "Head cook"
        other.save()
        adopt(other)
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            respond(Proposal.objects.get(pk=proposal.pk), self.bob, Response.CONSENT)
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.status, proposal.conflicting), (Proposal.DRAFT, True)
        )
        self.assertEqual(
            {m.subject for m in mail.outbox}, {"Conflict in Kitchen: Better name"}
        )

    def test_conflict_without_proposer(self):
        """A published proposal without a proposer signing in (from
        GlassFrog, or who left) which conflicts is withdrawn: nobody would
        see its draft"""
        from governance.proposals.instructions import adopt

        imported = publish(self.proposal())
        Proposal.objects.filter(pk=imported.pk).update(proposer=None)
        left = publish(self.proposal())
        Proposal.objects.filter(pk=left.pk).update(proposer=self.bob)
        User.objects.filter(pk=self.bob.pk).update(is_active=False)
        other = self.proposal()
        other.instructions[1]["value"] = "Head cook"
        other.save()
        adopt(other)
        for proposal in [imported, left]:
            proposal.refresh_from_db()
            self.assertEqual(
                (proposal.status, proposal.conflicting), (Proposal.WITHDRAWN, True)
            )

    def test_comment_after_adoption(self):
        """A comment sent while the last consent adopts the proposal (the
        view checked before): refused, not on the adopted proposal"""
        proposal = publish(self.proposal())
        stale = Proposal.objects.get(pk=proposal.pk)
        respond(Proposal.objects.get(pk=proposal.pk), self.bob, Response.CONSENT)
        with self.assertRaises(ProposalError):
            respond(stale, self.bob, Response.COMMENT, "Why Chef?")
        self.assertFalse(proposal.responses.filter(kind=Response.COMMENT).exists())

    def test_back_to_draft_and_into_a_meeting(self):
        """The responses of a round taken back don't count when the draft is
        brought into a meeting either, the circle starts over"""
        from governance.meetings.models import Meeting
        from governance.proposals.process import back_to_draft, current_responses

        Assignment.objects.create(role=self.cook, user=self.eve)
        proposal = publish(self.proposal())
        respond(proposal, self.bob, Response.COMMENT, "Why Chef?")
        respond(proposal, self.bob, Response.CONSENT)
        with time_machine.travel(NOW + dt.timedelta(hours=1), tick=False):
            back_to_draft(proposal)
        meeting = Meeting.objects.create(
            circle=self.kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        self.client.force_login(self.ada)
        self.client.post(
            f"/meetings/{meeting.pk}/agenda/add/", {"proposal": proposal.pk}
        )
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.IN_MEETING)
        self.assertFalse(current_responses(proposal).exists())
        self.assertNotContains(
            self.client.get(proposal.get_absolute_url()), "Why Chef?"
        )

    def test_publish_and_consent(self):
        proposal = self.proposal()
        self.client.force_login(self.ada)
        self.assertContains(
            self.client.get(proposal.get_absolute_url()), "Publish (async)"
        )
        self.client.post(f"/proposals/{proposal.pk}/publish/")
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.PUBLISHED)
        self.assertEqual(proposal.deadline, NOW + dt.timedelta(days=2))
        self.assertEqual(list(proposal.roles.all()), [self.cook])

        self.client.force_login(self.bob)
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "0 of 1")
        self.assertContains(response, "Respond")
        # A question doesn't decide anything
        self.client.post(
            f"/proposals/{proposal.pk}/respond/", {"kind": "comment", "text": "Why?"}
        )
        self.client.post(f"/proposals/{proposal.pk}/respond/", {"kind": "comment"})
        self.assertEqual(Response.objects.count(), 1)  # Without text: an error
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.PUBLISHED)

        # Bob is the only other member, his consent adopts it
        self.client.post(f"/proposals/{proposal.pk}/respond/", {"kind": "consent"})
        proposal.refresh_from_db()
        self.cook.refresh_from_db()
        self.assertEqual((proposal.status, self.cook.name), (Proposal.ADOPTED, "Chef"))

        # Eve isn't a member
        self.client.force_login(self.eve)
        self.assertNotContains(self.client.get(proposal.get_absolute_url()), "Respond")
        self.assertEqual(
            self.client.post(
                f"/proposals/{proposal.pk}/respond/", {"kind": "consent"}
            ).status_code,
            403,
        )

    def test_own_proposal_and_anonymous_responses(self):
        Assignment.objects.create(role=self.cook, user=self.eve)
        proposal = publish(self.proposal())
        # The proposer doesn't respond, only answers questions
        for kind in [Response.CONSENT, Response.MEETING, Response.OBJECTION]:
            with self.assertRaises(ProposalError):
                respond(proposal, self.ada, kind, "Mine")
        self.client.force_login(self.ada)
        response = self.client.get(proposal.get_absolute_url())
        self.assertNotContains(response, 'value="consent"')
        self.assertContains(response, 'value="comment"')
        self.client.post(f"/proposals/{proposal.pk}/respond/", {"kind": "consent"})
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.PUBLISHED)

        # Who consented isn't shown, who asked is
        respond(proposal, self.bob, Response.CONSENT)
        respond(proposal, self.bob, Response.COMMENT, "Why Chef?")
        respond(proposal, self.ada, Response.COMMENT, "Shorter")
        self.client.force_login(self.eve)
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "1 of 2")
        self.assertContains(response, "Why Chef?")
        self.assertContains(response, "Shorter")
        self.assertEqual(response.content.decode().count("Bob"), 1)  # The question
        self.assertNotContains(response, "Eve</span>")  # No list of members

    def test_counts_current_members(self):
        """Only the responses of current members count, not those of people
        who left the circle since ("2 of 1")"""
        from governance.proposals.process import response_summary

        carl = User.objects.create_user("carl@example.com", full_name="Carl")
        for user in [self.eve, carl]:
            Assignment.objects.create(role=self.cook, user=user)
        proposal = publish(self.proposal())
        respond(proposal, self.bob, Response.CONSENT)
        respond(proposal, self.eve, Response.CONSENT)
        Assignment.objects.filter(user__in=[self.bob, self.eve]).delete()
        summary = response_summary(proposal)
        self.assertEqual((summary["consents"], summary["others"]), (0, 1))

    def test_objection_and_meeting(self):
        proposal = publish(self.proposal())
        self.client.force_login(self.bob)
        # No objections async: they're raised and tested in the meeting
        with self.assertRaises(ProposalError):
            respond(proposal, self.bob, Response.OBJECTION, "Causes harm")
        self.assertNotContains(
            self.client.get(proposal.get_absolute_url()), 'value="objection"'
        )
        self.client.post(
            f"/proposals/{proposal.pk}/respond/",
            {"kind": "meeting", "text": "Causes harm"},
        )
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.IN_MEETING)
        self.assertContains(self.client.get(proposal.get_absolute_url()), "Causes harm")
        # Waiting, questions and comments remain (and taking the request
        # back, test_meeting_request_taken_back())
        respond(proposal, self.bob, Response.COMMENT, "Let's talk")

        other = publish(self.proposal())
        respond(other, self.bob, Response.MEETING)
        other.refresh_from_db()
        self.assertEqual(other.status, Proposal.IN_MEETING)

        self.client.force_login(self.ada)
        self.client.post(f"/proposals/{other.pk}/withdraw/")
        other.refresh_from_db()
        self.assertEqual(other.status, Proposal.WITHDRAWN)

    def test_proposer_without_role_answers(self):
        """The proposer answers questions on their own proposal also after
        leaving the circle's roles, on the page and through the API"""
        proposal = publish(self.proposal())
        respond(proposal, self.bob, Response.COMMENT, "Why Chef?")
        Assignment.objects.filter(user=self.ada).update(
            ends_on=timezone.localdate() - dt.timedelta(days=1)
        )
        self.client.force_login(self.ada)
        self.assertContains(
            self.client.get(proposal.get_absolute_url()), 'value="comment"'
        )
        self.client.post(
            f"/proposals/{proposal.pk}/respond/",
            {"kind": "comment", "text": "Shorter."},
        )
        response = self.client.post(
            f"/api/proposals/{proposal.pk}/responses/",
            {"kind": "comment", "text": "And clearer."},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(
                proposal.responses.filter(user=self.ada).values_list("text", flat=True)
            ),
            ["Shorter.", "And clearer."],
        )

    def test_only_members_respond(self):
        """Only circle members request a meeting or consent (5.3), admins
        who aren't members neither"""
        proposal = publish(self.proposal())
        admin = User.objects.create_user("max@example.com", is_admin=True)
        self.client.force_login(admin)
        self.assertNotContains(
            self.client.get(proposal.get_absolute_url()), 'value="meeting"'
        )
        response = self.client.post(
            f"/proposals/{proposal.pk}/respond/", {"kind": "meeting"}
        )
        self.assertEqual(response.status_code, 403)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.PUBLISHED)

    def test_deadline(self):
        from django.core import mail

        proposal = publish(self.proposal())
        conflicting = self.proposal()
        conflicting.tension = "Another name"
        conflicting.save()
        conflicting = publish(conflicting)
        self.assertEqual(adopt_due_proposals(), [])
        with time_machine.travel(NOW + dt.timedelta(days=2, minutes=1), tick=False):
            mail.outbox = []
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(adopt_due_proposals(), [proposal])
            # The other one conflicts now: back to its proposer's draft
            # right away, those who got it learn why
            conflicting.refresh_from_db()
            self.assertEqual(conflicting.status, Proposal.DRAFT)
            self.assertTrue(conflicting.is_conflicting)
            self.assertEqual(
                (conflicting.published_at, conflicting.deadline), (None, None)
            )
            messages = [m for m in mail.outbox if "Another name" in m.subject]
            self.assertIn("Conflict", messages[0].subject)
            self.assertIn('conflicts with "Better name"', messages[0].body)
            self.assertIn("has been changed", messages[0].body)
            self.assertEqual(
                {m.to[0] for m in messages}, {"ada@example.com", "bob@example.com"}
            )
            # Only its proposer sees the draft: a link for nobody else
            url = conflicting.get_absolute_url()
            bodies = {m.to[0]: m.body for m in messages}
            self.assertIn(url, bodies["ada@example.com"])
            self.assertNotIn(url, bodies["bob@example.com"])
            call_command("hourly_tasks")

    def test_cannot_be_adopted_when_due(self):
        """A change outside proposals (e.g. a role's policies for its domains,
        rechecked only daily) makes a published proposal fail at its last
        consent or its deadline: it waits for a meeting, those who got it
        learn why"""
        from django.core import mail

        for decide in ["consent", "deadline"]:
            with self.subTest(decide=decide):
                Role.objects.filter(pk=self.cook.pk).update(name="Cook")
                proposal = publish(self.proposal())
                Role.objects.filter(pk=self.cook.pk).update(name="Cuisinier")
                mail.outbox = []
                with self.captureOnCommitCallbacks(execute=True):
                    if decide == "consent":
                        respond(proposal, self.bob, Response.CONSENT)
                    else:
                        with time_machine.travel(
                            NOW + dt.timedelta(days=2, minutes=1), tick=False
                        ):
                            self.assertEqual(adopt_due_proposals(), [])
                proposal.refresh_from_db()
                self.assertEqual(proposal.status, Proposal.IN_MEETING)
                self.assertIsNotNone(proposal.waiting_since)
                self.cook.refresh_from_db()
                self.assertEqual(self.cook.name, "Cuisinier")
                messages = [
                    m for m in mail.outbox if "Waiting for a meeting" in m.subject
                ]
                self.assertEqual(
                    {m.to[0] for m in messages}, {"ada@example.com", "bob@example.com"}
                )
                self.assertIn("goes to the next governance meeting", messages[0].body)
                self.assertIn("has been changed", messages[0].body)

    def test_without_a_deadline(self):
        """Without a period set by policy (the circle's or a super-circle's),
        a proposal is only adopted once everybody consented (5.3)"""
        from django.core import mail

        self.kitchen.async_acceptance_days = None
        self.kitchen.save()
        with self.captureOnCommitCallbacks(execute=True):
            proposal = publish(self.proposal())
        self.assertEqual((proposal.deadline, proposal.adopted_on), (None, None))
        self.assertIn("only adopted once everybody consented", mail.outbox[0].body)
        self.assertNotIn("nothing to do", mail.outbox[0].body)
        with time_machine.travel(NOW + dt.timedelta(days=365), tick=False):
            self.assertEqual(adopt_due_proposals(), [])
            respond(proposal, self.bob, Response.CONSENT)
            proposal.refresh_from_db()
            self.assertEqual(proposal.status, Proposal.ADOPTED)

    def test_only_tests_are_no_changes(self):
        """A draft only checking that a role exists (``test``, e.g. one
        started in GlassFrog) changes nothing: not published"""
        draft = self.proposal()
        draft.instructions = draft.instructions[:1]
        draft.save()
        self.assertFalse(draft.has_changes)
        with self.assertRaises(ProposalError):
            publish(draft)

    def test_cannot_publish(self):
        tension = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Just a tension",
            created_at=timezone.now(),
        )
        with self.assertRaises(ProposalError):
            publish(tension)
        proposal = self.proposal()
        Role.objects.filter(pk=self.cook.pk).update(name="Cuisinier")
        self.client.force_login(self.ada)
        response = self.client.post(f"/proposals/{proposal.pk}/publish/", follow=True)
        self.assertContains(response, "has been changed since the proposal was drafted")
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.DRAFT)

    def test_not_adopted_async_after_leaving_the_process(self):
        """A due proposal brought into a meeting or taken back to its draft
        while the daily task runs isn't adopted async"""
        from governance.proposals.process import try_adopting

        for status in [Proposal.IN_MEETING, Proposal.DRAFT]:
            with self.subTest(status=status):
                proposal = self.proposal(status=Proposal.PUBLISHED)
                stale = Proposal.objects.get(pk=proposal.pk)  # Loaded before
                Proposal.objects.filter(pk=proposal.pk).update(status=status)
                self.assertFalse(try_adopting(stale))
                proposal.refresh_from_db()
                self.assertEqual(proposal.status, status)
                self.cook.refresh_from_db()
                self.assertEqual(self.cook.name, "Cook")

    def test_responding_too_late(self):
        """Responding to a proposal adopted or withdrawn meanwhile (an open
        page) tells so instead of failing"""
        proposal = self.proposal(status=Proposal.ADOPTED)
        self.client.force_login(self.bob)
        for kind in [Response.CONSENT, Response.COMMENT]:
            with self.subTest(kind=kind):
                response = self.client.post(
                    f"/proposals/{proposal.pk}/respond/",
                    {"kind": kind, "text": "Hm?"},
                    follow=True,
                )
                self.assertContains(
                    response, "The proposal isn&#x27;t open for responses anymore."
                )
        self.assertFalse(proposal.responses.exists())

    def test_response_form(self):
        """Nothing chosen beforehand; no objection takes no text, which is
        refused instead of dropped (the page shows the field only for the
        responses taking one)"""
        proposal = publish(self.proposal())
        self.client.force_login(self.bob)
        response = self.client.get(proposal.get_absolute_url())
        self.assertNotContains(response, "checked")
        self.assertContains(response, 'data-shown-for="kind=comment meeting"')
        url = f"/proposals/{proposal.pk}/respond/"
        response = self.client.post(url, {"text": "Hm"}, follow=True)
        self.assertContains(response, "This field is required.")
        response = self.client.post(
            url, {"kind": Response.CONSENT, "text": "Fine by me"}, follow=True
        )
        self.assertContains(
            response, "No objection takes no text: ask a question or request a meeting."
        )
        self.assertFalse(proposal.responses.exists())
        # The API too
        from governance.accounts.models import APIToken

        _token, secret = APIToken.create_for(user=self.bob, title="CLI", access="write")
        response = self.client.post(
            f"/api/proposals/{proposal.pk}/responses/",
            {"kind": Response.CONSENT, "text": "Fine by me"},
            content_type="application/json",
            headers={"authorization": f"Bearer {secret}"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(proposal.responses.exists())

    def test_proposer_without_the_role(self):
        """Publishing needs the proposer's role still (5.3.1), e.g. after
        their assignment ended since drafting"""
        proposal = self.proposal(role=self.cook)
        Assignment.objects.filter(user=self.ada).update(ends_on=timezone.localdate())
        with self.assertRaises(ProposalError) as raised:
            publish(proposal)
        self.assertEqual(
            raised.exception.problems,
            ["Ada doesn't hold Cook in Kitchen anymore: choose another role."],
        )
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.DRAFT)

        # Holding another role of the circle, the proposal comes from that one
        waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        Assignment.objects.create(role=waiter, user=self.ada)
        proposal.role = waiter
        proposal.save()
        publish(proposal)
        self.assertEqual(proposal.status, Proposal.PUBLISHED)

    def test_proposer_left_the_role_before_the_deadline(self):
        """Adopting async needs the proposer's role still too (5.3.1): it
        waits for a meeting, the circle learns why"""
        from django.core import mail

        proposal = publish(self.proposal())
        Assignment.objects.filter(user=self.ada).update(ends_on=timezone.localdate())
        with (
            time_machine.travel(NOW + dt.timedelta(days=2, minutes=1), tick=False),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertEqual(adopt_due_proposals(), [])
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.IN_MEETING)
        self.cook.refresh_from_db()
        self.assertEqual(self.cook.name, "Cook")
        self.assertIn("doesn't hold Cook in Kitchen anymore", mail.outbox[-1].body)

    def test_everybody_remaining_consented_without_deadline(self):
        """Without a deadline, somebody leaving after everybody else
        consented: the hourly task adopts it, not before everybody did"""
        self.kitchen.async_acceptance_days = None
        self.kitchen.save()
        Assignment.objects.create(role=self.cook, user=self.eve)
        proposal = publish(self.proposal())
        self.assertIsNone(proposal.deadline)
        respond(proposal, self.bob, Response.CONSENT)
        self.assertEqual(adopt_due_proposals(), [])
        Assignment.objects.filter(user=self.eve).update(
            ends_on=timezone.localdate() - dt.timedelta(days=1)
        )
        self.assertEqual(adopt_due_proposals(), [proposal])
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.ADOPTED)

    def test_names_at_adoption(self):
        """The adopted proposal and its mail name what it changed as it was
        named then, not when drafting: renamed meanwhile, it would be a
        name nobody knows anymore"""
        from django.core import mail

        from governance.roles.models import Accountability

        soup = Accountability.objects.create(role=self.cook, text="Soup")
        proposal = self.proposal()
        proposal.instructions = [
            {"op": "test", "path": f"/roles/{self.cook.pk}"},
            {
                "op": "replace",
                "path": f"/roles/{self.cook.pk}/accountabilities/{soup.pk}/description",
                "original_value": "Soup",
                "value": "Soup and stew",
            },
        ]
        proposal.save()
        publish(proposal)
        Role.objects.filter(pk=self.cook.pk).update(name="Chef")
        with (
            time_machine.travel(NOW + dt.timedelta(days=2, minutes=1), tick=False),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertEqual(adopt_due_proposals(), [proposal])
        proposal.refresh_from_db()
        self.assertEqual(proposal.names[f"roles/{self.cook.pk}"], "Chef")
        body = mail.outbox[-1].body
        self.assertIn("Chef", body)
        self.assertNotIn("Cook", body)

    def test_proposer_without_a_role(self):
        """A draft without a role (e.g. a guest's item of a meeting drafted
        again, a draft imported from GlassFrog) needs one to be published"""
        proposal = self.proposal(role=None)
        with self.assertRaises(ProposalError) as raised:
            publish(proposal)
        self.assertEqual(
            raised.exception.problems,
            ["Choose the role of the proposer the tension comes from."],
        )
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.DRAFT)

    def test_pending_and_person(self):
        draft = self.proposal()
        proposal = publish(self.proposal())
        self.client.force_login(self.bob)
        response = self.client.get(f"/roles/{self.cook.pk}/")
        self.assertContains(response, "Proposed")
        self.assertContains(response, proposal.get_absolute_url())
        self.assertContains(self.client.get(f"/roles/{self.kitchen.pk}/"), "Proposed")
        response = self.client.get(f"/people/{self.bob.pk}/")
        self.assertContains(response, "Waiting for your response")
        respond(proposal, self.bob, Response.COMMENT, "Hm?")
        self.assertContains(
            self.client.get(f"/people/{self.bob.pk}/"), "Waiting for your response"
        )
        respond(proposal, self.bob, Response.MEETING)
        self.assertNotContains(
            self.client.get(f"/people/{self.bob.pk}/"), "Waiting for your response"
        )
        # Drafts only on the own page
        self.assertNotContains(
            self.client.get(f"/people/{self.ada.pk}/"), draft.get_absolute_url()
        )
        self.client.force_login(self.ada)
        self.assertContains(
            self.client.get(f"/people/{self.ada.pk}/"), draft.get_absolute_url()
        )

    def test_waiting_for_the_response(self):
        """The person page lists the proposals waiting for one's response:
        responses since publishing again count, and those of all circles
        one is a member of, also inside a role one holds"""
        from governance.proposals.process import back_to_draft

        Assignment.objects.create(role=self.cook, user=self.eve)
        proposal = publish(self.proposal())
        respond(proposal, self.bob, Response.CONSENT)
        back_to_draft(proposal)
        with time_machine.travel(NOW + dt.timedelta(hours=1), tick=False):
            publish(proposal)
        inside = publish(
            Proposal.objects.create(
                circle=self.cook,
                role=self.cook,
                proposer=self.ada,
                tension="Too much to do",
                created_at=timezone.now(),
                instructions=[
                    {"op": "add", "path": "/roles/n1"},
                    {"op": "add", "path": "/roles/n1/name", "value": "Dishes"},
                ],
            )
        )
        self.client.force_login(self.bob)
        response = self.client.get(f"/people/{self.bob.pk}/")
        self.assertEqual(list(response.context["waiting"]), [inside, proposal])

    def test_waiting_for_without_published_at(self):
        """A published proposal from GlassFrog without the moment it was
        published: a consent takes it off the list like any other"""
        from governance.proposals.process import waiting_for

        Assignment.objects.create(role=self.cook, user=self.eve)  # Silent
        proposal = self.proposal(status=Proposal.PUBLISHED, glassfrog_id=7)
        self.assertEqual(waiting_for(self.bob), [proposal])
        respond(proposal, self.bob, Response.CONSENT)
        self.assertEqual(waiting_for(self.bob), [])

    def test_consequences_for_everybody(self):
        """Those responding see what adopting does automatically, not only
        the proposer"""
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        for user in [self.ada, self.bob]:
            Assignment.objects.create(role=baker, user=user)
        proposal = publish(
            Proposal.objects.create(
                circle=bakery,
                role=baker,
                proposer=self.ada,
                tension="No more bread",
                created_at=timezone.now(),
                instructions=[{"op": "remove", "path": f"/roles/{baker.pk}"}],
            )
        )
        self.client.force_login(self.bob)
        self.assertContains(
            self.client.get(proposal.get_absolute_url()),
            "Bakery loses its last roles",
        )

    def test_back_to_draft(self):
        """A published proposal is changed by taking it back to its draft"""
        proposal = publish(self.proposal())
        respond(proposal, self.bob, Response.COMMENT, "Why Chef?")
        self.client.force_login(self.ada)
        url = f"/proposals/{proposal.pk}/roles/{self.cook.pk}/"
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertContains(
            self.client.get(proposal.get_absolute_url()), "Back to the draft"
        )
        self.client.post(f"/proposals/{proposal.pk}/draft/")
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.status, proposal.published_at, proposal.deadline),
            (Proposal.DRAFT, None, None),
        )
        self.assertEqual(self.client.get(url).status_code, 200)
        # Others don't see it anymore, and it can't go back twice
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(proposal.get_absolute_url()).status_code, 404)

        # Published again: the earlier round doesn't count, Bob's consent does
        with time_machine.travel(NOW + dt.timedelta(hours=1), tick=False):
            publish(proposal)
            self.assertFalse(
                self.client
                .get(proposal.get_absolute_url())
                .content.decode()
                .count("Why Chef?")
            )
            respond(proposal, self.bob, Response.CONSENT)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.ADOPTED)


class ConcurrentAdoptionTest(TransactionTestCase):
    def test_one_after_the_other(self):
        """Two proposals adopted at once see each other's changes: the
        bakery's last role removed while the kitchen moves a role into it
        leaves a circle, not a role with roles inside"""
        import threading

        from django.db import connection, transaction

        from governance.proposals.instructions import adopt

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        cook = Role.objects.create(name="Cook", circle=kitchen)

        def proposal(circle, instruction):
            return Proposal.objects.create(
                circle=circle,
                proposer=ada,
                tension="Bread",
                created_at=timezone.now(),
                instructions=[instruction],
            )

        remove = proposal(bakery, {"op": "remove", "path": f"/roles/{baker.pk}"})
        move = proposal(
            kitchen,
            {
                "op": "move",
                "path": f"/roles/{bakery.pk}/supporting_circle/roles/{cook.pk}",
                "from": f"/roles/{cook.pk}",
            },
        )
        adopted, done = threading.Event(), threading.Event()

        def first():
            with transaction.atomic():
                adopt(remove)
                adopted.set()
                done.wait(1)  # The other adopts meanwhile, or waits
            connection.close()

        def second():
            adopt(move)
            done.set()
            connection.close()

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        threads[0].start()
        adopted.wait(5)
        threads[1].start()
        for thread in threads:
            thread.join()
        bakery.refresh_from_db()
        cook.refresh_from_db()
        self.assertEqual((cook.circle, bakery.is_circle), (bakery, True))

    def test_saving_while_adopting(self):
        """A draft saved through the API while an adoption moves its role
        into a sub-circle: the save waits for the adoption (the structure
        first, then the proposal), the draft follows, nothing deadlocks"""
        import threading
        import time

        from django.db import connection, transaction

        from governance.accounts.models import APIToken
        from governance.locking import lock_structure
        from governance.proposals.instructions import adopt

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        for role in [baker, cook]:
            Assignment.objects.create(role=role, user=ada)

        def rename(name):
            return [
                {
                    "op": "replace",
                    "path": f"/roles/{cook.pk}/name",
                    "original_value": "Cook",
                    "value": name,
                }
            ]

        draft = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            role=cook,
            tension="Better name",
            created_at=timezone.now(),
            instructions=rename("Chef"),
        )
        move = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Bread",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "move",
                    "path": f"/roles/{bakery.pk}/supporting_circle/roles/{cook.pk}",
                    "from": f"/roles/{cook.pk}",
                }
            ],
        )
        _token, secret = APIToken.create_for(user=ada, title="Script", access="write")
        started, errors = threading.Event(), []

        def adopting():
            try:
                with transaction.atomic():
                    lock_structure()
                    started.set()
                    time.sleep(1)  # The draft is saved meanwhile
                    adopt(move)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            connection.close()

        thread = threading.Thread(target=adopting)
        thread.start()
        started.wait(5)
        response = self.client.patch(
            f"/api/proposals/{draft.pk}/",
            data={"instructions": rename("Head chef")},
            content_type="application/json",
            headers={"authorization": f"Bearer {secret}"},
        )
        thread.join()
        self.assertEqual((errors, response.status_code), ([], 200))
        draft.refresh_from_db()
        self.assertEqual(
            (draft.circle, draft.instructions[0]["value"]), (bakery, "Head chef")
        )

    def test_adopting_while_adopting(self):
        """Two adoptions at once (a meeting and the hourly task), the first
        making the second conflict: the second fails because of it, not
        deadlocked"""
        import threading
        import time

        from django.db import connection, transaction

        from governance.locking import lock_structure
        from governance.proposals.instructions import adopt

        ada, bob = (
            User.objects.create_user(f"{name.lower()}@example.com", full_name=name)
            for name in ["Ada", "Bob"]
        )
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        for user in [ada, bob]:
            Assignment.objects.create(role=cook, user=user)

        def rename(name):
            return publish(
                Proposal.objects.create(
                    circle=kitchen,
                    proposer=ada,
                    role=cook,
                    tension="Better name",
                    created_at=timezone.now(),
                    instructions=[
                        {
                            "op": "replace",
                            "path": f"/roles/{cook.pk}/name",
                            "original_value": "Cook",
                            "value": name,
                        }
                    ],
                )
            )

        chef, baker = rename("Chef"), rename("Baker")
        started, errors = threading.Event(), []

        def adopting():
            try:
                with transaction.atomic():
                    lock_structure()
                    started.set()
                    time.sleep(1)  # The other adoption starts meanwhile
                    adopt(baker)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            connection.close()

        thread = threading.Thread(target=adopting)
        thread.start()
        started.wait(5)
        with self.assertRaises(ProposalError):
            adopt(Proposal.objects.get(pk=chef.pk))
        thread.join()
        self.assertEqual(errors, [])
        cook.refresh_from_db()
        self.assertEqual(cook.name, "Baker")

    def test_expiring_while_added(self):
        """A proposal waiting three months added to a running meeting's
        agenda while the daily task expires it: it stays on the agenda"""
        import threading
        import time

        from django.db import connection, transaction

        from governance.locking import lock_structure
        from governance.meetings.models import Meeting

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Assignment.objects.create(role=cook, user=ada)
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            role=cook,
            tension="Better name",
            status=Proposal.IN_MEETING,
            waiting_since=timezone.now() - dt.timedelta(days=91),
            created_at=timezone.now(),
        )
        meeting = Meeting.objects.create(
            circle=kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        started = threading.Event()

        def adding():
            # Like agenda_add(), its transaction still open
            with transaction.atomic():
                lock_structure()
                Proposal.objects.filter(pk=proposal.pk).update(meeting=meeting)
                started.set()
                time.sleep(1)  # The daily task expires it meanwhile
            connection.close()

        thread = threading.Thread(target=adding)
        thread.start()
        started.wait(5)
        expire_waiting()
        thread.join()
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.status, proposal.meeting), (Proposal.IN_MEETING, meeting)
        )

    def test_following_while_taken_back(self):
        """A request for a meeting taken back while an adoption moves the
        proposal's role into a sub-circle: published again, it follows as
        its proposer's draft, not published in the new circle with the old
        one's round"""
        import threading
        import time

        from django.db import connection, transaction

        from governance.proposals.instructions import adopt

        ada, bob, eve = (
            User.objects.create_user(f"{name.lower()}@example.com", full_name=name)
            for name in ["Ada", "Bob", "Eve"]
        )
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Assignment.objects.create(role=baker, user=ada)
        for user in [ada, bob, eve]:
            Assignment.objects.create(role=cook, user=user)
        proposal = publish(
            Proposal.objects.create(
                circle=kitchen,
                proposer=ada,
                role=cook,
                tension="Better name",
                created_at=timezone.now(),
                instructions=[
                    {
                        "op": "replace",
                        "path": f"/roles/{cook.pk}/name",
                        "original_value": "Cook",
                        "value": "Chef",
                    }
                ],
            )
        )
        respond(proposal, bob, Response.MEETING)
        move = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Bread",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "move",
                    "path": f"/roles/{bakery.pk}/supporting_circle/roles/{cook.pk}",
                    "from": f"/roles/{cook.pk}",
                }
            ],
        )
        taken_back = threading.Event()

        def adopting():
            taken_back.wait(5)
            adopt(move)
            connection.close()

        thread = threading.Thread(target=adopting)
        thread.start()
        with transaction.atomic():
            respond(Proposal.objects.get(pk=proposal.pk), bob, Response.CONSENT)
            taken_back.set()
            time.sleep(1)  # The adoption starts meanwhile
        thread.join()
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.status, proposal.circle, proposal.published_at),
            (Proposal.DRAFT, bakery, None),
        )


@time_machine.travel(NOW, tick=False)
class WaitingTest(TestCase):
    """Proposals waiting for a meeting go back to their proposer's draft
    after three months (decided 2026-11-13)"""

    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user("bob@example.com", full_name="Bob")
        self.kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, async_acceptance_days=2
        )
        self.kitchen.create_core_roles()
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        for user in [self.ada, self.bob]:
            Assignment.objects.create(role=self.cook, user=user)

    def waiting(self):
        proposal = publish(
            Proposal.objects.create(
                circle=self.kitchen,
                proposer=self.ada,
                role=self.cook,
                tension="Better name",
                created_at=timezone.now(),
                instructions=[
                    {
                        "op": "replace",
                        "path": f"/roles/{self.cook.pk}/name",
                        "original_value": "Cook",
                        "value": "Chef",
                    }
                ],
            )
        )
        respond(proposal, self.bob, Response.MEETING)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.IN_MEETING)
        self.assertEqual(proposal.waiting_since, NOW)
        return proposal

    def test_back_to_the_draft(self):
        from django.core import mail

        proposal = self.waiting()
        with time_machine.travel(NOW + dt.timedelta(days=89), tick=False):
            self.assertEqual(expire_waiting(), [])
        with time_machine.travel(NOW + dt.timedelta(days=91), tick=False):
            mail.outbox = []
            with self.captureOnCommitCallbacks(execute=True):
                call_command("fairy_tasks")
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.DRAFT)
        self.assertEqual((proposal.published_at, proposal.waiting_since), (None, None))
        # Only the proposer, whose draft it is
        self.assertEqual([m.to for m in mail.outbox], [["ada@example.com"]])
        self.assertIn("waited three months", mail.outbox[0].body)

    def test_meetings(self):
        """Not while on a running meeting's agenda; the end of a meeting
        leaving it waiting restarts the period"""
        from governance.meetings.activity import end_meeting
        from governance.meetings.models import Meeting

        proposal = self.waiting()
        meeting = Meeting.objects.create(
            circle=self.kitchen, kind=Meeting.GOVERNANCE, started_at=NOW
        )
        Proposal.objects.filter(pk=proposal.pk).update(meeting=meeting)
        later = NOW + dt.timedelta(days=91)
        self.assertEqual(expire_waiting(now=later), [])
        end_meeting(meeting, at=NOW + dt.timedelta(days=30))
        self.assertEqual(expire_waiting(now=later), [])
        self.assertEqual(expire_waiting(now=later + dt.timedelta(days=30)), [proposal])

    def test_without_proposer(self):
        """Nobody would see the draft of somebody who left: withdrawn"""
        proposal = self.waiting()
        User.objects.filter(pk=self.ada.pk).update(is_active=False)
        self.assertEqual(expire_waiting(now=NOW + dt.timedelta(days=91)), [])
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.WITHDRAWN)

    def test_tension_back_without_owner(self):
        """Withdrawn because nobody would see the draft: its tension goes
        back into the inbox without owner, the circle's members use it
        (decided 2026-12-10)"""
        from governance.meetings.models import Tension

        proposal = self.waiting()
        tension = Tension.objects.create(
            circle=self.kitchen,
            owner=self.ada,
            title="Knives dull",
            is_private=True,
            proposal=proposal,
        )
        User.objects.filter(pk=self.ada.pk).update(is_active=False)
        expire_waiting(now=NOW + dt.timedelta(days=91))
        tension.refresh_from_db()
        self.assertEqual(
            (tension.proposal, tension.owner, tension.is_private), (None, None, False)
        )


@time_machine.travel(NOW, tick=False)
class ConflictTest(TestCase):
    """Open proposals a change adopted meanwhile conflicts with show it at
    once (decided 2026-11-13)"""

    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user("bob@example.com", full_name="Bob")
        self.kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, async_acceptance_days=2
        )
        self.kitchen.create_core_roles()
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        for user in [self.ada, self.bob]:
            Assignment.objects.create(role=self.cook, user=user)

    def rename(self, name, original="Cook", **kwargs):
        return Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            role=self.cook,
            tension=f"Call it {name}",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": original,
                    "value": name,
                },
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
            **kwargs,
        )

    def test_waiting_and_drafts(self):
        """Those waiting for a meeting and drafts stay where they are,
        marked; merged with the current structure, the mark goes"""
        from governance.proposals.instructions import adopt

        waiting = self.rename("Baker", status=Proposal.IN_MEETING)
        draft = self.rename("Butcher")
        unrelated = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            role=self.cook,
            tension="Another role",
            created_at=timezone.now(),
            instructions=[
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Waiter"},
            ],
            status=Proposal.IN_MEETING,
        )
        adopt(self.rename("Chef"))
        for proposal in [waiting, draft, unrelated]:
            proposal.refresh_from_db()
        self.assertEqual(waiting.status, Proposal.IN_MEETING)
        self.assertEqual(draft.status, Proposal.DRAFT)
        self.assertTrue(waiting.is_conflicting)
        self.assertTrue(draft.is_conflicting)
        self.assertFalse(unrelated.conflicting)
        # Everybody sees it in the lists and on its page, with why
        self.client.force_login(self.bob)
        self.assertContains(self.client.get("/proposals/"), ">conflict<", 1)
        response = self.client.get(waiting.get_absolute_url())
        self.assertContains(response, ">conflict<")
        self.assertContains(response, "can't be adopted like this")
        api = self.client.get(f"/api/proposals/{waiting.pk}/").json()
        self.assertTrue(api["conflicting"])
        self.assertTrue(api["problems"])
        # Amended against the current name
        waiting.instructions[0]["original_value"] = "Chef"
        waiting.save(update_fields=["instructions"])
        waiting.refresh_from_db()
        self.assertFalse(waiting.conflicting)

    def test_problems_from_the_start(self):
        """A draft which had problems before isn't conflicting after an
        adoption (decided 2026-11-19): its problems are its own"""
        from governance.proposals.instructions import adopt

        draft = self.rename("Butcher", original="Kok")
        adopt(self.rename("Chef"))
        draft.refresh_from_db()
        self.assertFalse(draft.is_conflicting)

    def test_daily(self):
        """The daily task also finds conflicts with changes outside
        proposals"""
        from django.core import mail

        published = publish(self.rename("Baker"))
        Role.objects.filter(pk=self.cook.pk).update(name="Chef")
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            call_command("fairy_tasks")
        published.refresh_from_db()
        self.assertEqual(published.status, Proposal.DRAFT)
        self.assertTrue(published.conflicting)
        messages = [m for m in mail.outbox if "Conflict" in m.subject]
        self.assertIn("a change made meanwhile", messages[0].body)


class FailingMailTest(TransactionTestCase):
    """Mails run after the transaction (on_commit): one failing doesn't stop
    the others nor the rest of the hourly run"""

    def test_hourly_run_goes_on(self):
        from unittest import mock

        from django.core import mail

        from governance.meetings.models import Meeting

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, async_acceptance_days=2
        )
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        for user in [ada, bob]:
            Assignment.objects.create(role=cook, user=user)
        with time_machine.travel(NOW, tick=False):
            proposals = [
                publish(
                    Proposal.objects.create(
                        circle=kitchen,
                        proposer=ada,
                        role=cook,
                        tension=name,
                        created_at=timezone.now(),
                        instructions=[
                            {"op": "add", "path": "/roles/n1"},
                            {"op": "add", "path": "/roles/n1/name", "value": name},
                        ],
                    )
                )
                for name in ["Chef", "Baker"]
            ]
            meeting = Meeting.objects.create(
                circle=kitchen, kind=Meeting.TACTICAL, started_at=timezone.now()
            )
        sent = []
        send = mail.EmailMessage.send

        def failing_once(message, *args, **kwargs):
            if not sent:
                sent.append(None)
                raise ConnectionError("SMTP down")
            sent.append(message.to)
            return send(message, *args, **kwargs)

        with (
            time_machine.travel(NOW + dt.timedelta(days=2, hours=1), tick=False),
            mock.patch.object(mail.EmailMessage, "send", failing_once),
            self.assertLogs("governance.notifications", "ERROR"),
        ):
            call_command("hourly_tasks")
        self.assertEqual(
            [Proposal.objects.get(pk=p.pk).status for p in proposals],
            [Proposal.ADOPTED, Proposal.ADOPTED],
        )
        self.assertFalse(Meeting.objects.get(pk=meeting.pk).is_running)
        self.assertGreater(len(sent), 2)  # The others went out
