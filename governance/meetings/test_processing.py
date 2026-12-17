import datetime as dt

from django.core import mail
from django.test import TestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.meetings.models import AgendaItem, Meeting
from governance.proposals.instructions import adopt
from governance.proposals.models import Proposal
from governance.proposals.process import adopt_due_proposals
from governance.roles.models import Accountability, Assignment, Policy, Role


class ProcessingTest(TestCase):
    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user("bob@example.com", full_name="Bob")
        self.eve = User.objects.create_user("eve@example.com", full_name="Eve")
        self.kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, async_acceptance_days=4
        )
        self.kitchen.create_core_roles()
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        Assignment.objects.create(
            role=self.kitchen.roles.get(core_role="facilitator"), user=self.ada
        )
        Assignment.objects.create(
            role=self.kitchen.roles.get(core_role="secretary"), user=self.bob
        )
        Assignment.objects.create(role=self.cook, user=self.eve)
        self.meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=self.bob,
        )
        self.proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Better name",
            status=Proposal.IN_MEETING,
            meeting=self.meeting,
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                }
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
        )
        self.item = AgendaItem.objects.create(
            meeting=self.meeting, proposal=self.proposal, label="Better name"
        )

    def test_proposal(self):
        # The secretary handles the meeting's buttons, the others follow
        self.client.force_login(self.ada)  # The facilitator
        self.assertEqual(
            self.client.post(f"/agenda/{self.item.pk}/process/").status_code, 403
        )
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/process/")
        self.item.refresh_from_db()
        self.assertEqual(self.item.step, "present")
        self.client.force_login(self.ada)
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(response, "Now")
        self.assertContains(response, "Chef")
        self.assertContains(response, "Clarifying questions")
        self.assertNotContains(response, f"/agenda/{self.item.pk}/step/")
        self.assertNotContains(response, "Propose changes")
        # Where the meeting is, what the proposal does, the proposal to read
        self.assertContains(response, 'aria-current="step"')
        self.assertRegex(
            response.content.decode(),
            r'class="list-unstyled mb-3 wb-summary"[\s\S]*changed</span>\s*Role <strong>Cook</strong>',
        )
        self.assertContains(response, "Open the proposal")
        self.client.force_login(self.bob)

        # The facilitator asks for objections, the app doesn't record them
        self.client.post(f"/agenda/{self.item.pk}/step/", {"step": "objections"})
        self.item.refresh_from_db()
        self.assertEqual(self.item.step, "objections")
        # Adopting and discarding come last, after amending the proposal
        html = self.client.get(self.meeting.get_absolute_url()).content.decode()
        self.assertNotIn("Record objection", html)
        self.assertLess(html.index("Propose changes"), html.index("/adopt/"))
        self.assertLess(html.index("Propose changes"), html.index("/discard/"))

        # The secretary amends the proposal
        self.client.force_login(self.bob)
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(response, "Propose changes")
        next_query = f"?next=%2Fmeetings%2F{self.meeting.pk}%2F"
        self.assertContains(
            response, f"/proposals/{self.proposal.pk}/roles/{self.cook.pk}/{next_query}"
        )
        # The form opens in the meeting's panel, "Cancel" leads back there
        response = self.client.get(
            f"/proposals/{self.proposal.pk}/roles/{self.cook.pk}/{next_query}"
        )
        self.assertContains(response, f'href="/meetings/{self.meeting.pk}/"')
        # Saving reloads the meeting's region (htmx), or the meeting
        response = self.client.post(
            f"/proposals/{self.proposal.pk}/roles/{self.cook.pk}/{next_query}",
            {"name": "Head chef", "purpose": ""},
            headers={"HX-Request": "true"},
        )
        self.assertIn(
            f'"path": "/meetings/{self.meeting.pk}/"', response["HX-Location"]
        )
        response = self.client.post(
            f"/proposals/{self.proposal.pk}/roles/{self.cook.pk}/{next_query}",
            {"name": "Head cook", "purpose": ""},
        )
        self.assertRedirects(response, self.meeting.get_absolute_url())
        # Not elsewhere
        response = self.client.post(
            f"/proposals/{self.proposal.pk}/roles/{self.cook.pk}/?next=https://example.com/",
            {"name": "Head cook", "purpose": ""},
        )
        self.assertRedirects(
            response, self.proposal.get_absolute_url(), fetch_redirect_response=False
        )
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.instructions[-1]["value"], "Head cook")
        self.assertEqual(
            self.client.post(f"/proposals/{self.proposal.pk}/delete/").status_code,
            403,
        )
        self.client.post(f"/agenda/{self.item.pk}/adopt/")
        self.proposal.refresh_from_db()
        self.cook.refresh_from_db()
        self.meeting.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, self.cook.name, self.item.is_completed),
            (Proposal.ADOPTED, "Head cook", True),
        )
        self.assertIsNone(self.meeting.current_item)

        # Non-members can't run it
        outsider = User.objects.create_user("max@example.com", full_name="Max")
        self.client.force_login(outsider)  # Not a member of the circle
        self.assertEqual(
            self.client.post(f"/agenda/{self.item.pk}/process/").status_code, 403
        )

    def test_no_governance_in_tactical_meetings(self):
        """Tactical meetings don't process proposals (5.4), also not through
        requests the page doesn't offer"""
        Meeting.objects.filter(pk=self.meeting.pk).update(ended_at=timezone.now())
        called = Meeting.objects.create(
            kind=Meeting.TACTICAL, started_at=timezone.now(), called_by=self.bob
        )
        regular = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.TACTICAL,
            started_at=timezone.now(),
            secretary=self.bob,
        )
        self.client.force_login(self.bob)
        for meeting in [regular, called]:
            item = AgendaItem.objects.create(meeting=meeting, label="Soup")
            for action in ["proposal", "adopt", "discard", "step"]:
                with self.subTest(meeting=meeting, action=action):
                    response = self.client.post(f"/agenda/{item.pk}/{action}/")
                    self.assertEqual(response.status_code, 403)
        self.assertFalse(Proposal.objects.exclude(pk=self.proposal.pk).exists())

    def test_outputs_end_with_the_meeting(self):
        """A proposal still waiting after the meeting and withdrawn later isn't
        one of its outputs"""
        from governance.meetings.activity import end_meeting
        from governance.meetings.outputs import meeting_outputs

        end_meeting(self.meeting)
        self.client.force_login(self.eve)
        self.client.post(f"/proposals/{self.proposal.pk}/withdraw/")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.WITHDRAWN)
        self.assertEqual(meeting_outputs(self.meeting)["withdrawn"], [])

    def test_only_open_proposals_with_changes_are_adopted(self):
        """A proposal withdrawn meanwhile (e.g. a role it changes removed),
        or a tension without changes, isn't adopted in the meeting"""
        Proposal.objects.filter(pk=self.proposal.pk).update(status=Proposal.WITHDRAWN)
        self.client.force_login(self.bob)  # The secretary
        response = self.client.post(f"/agenda/{self.item.pk}/adopt/", follow=True)
        self.assertContains(response, "The proposal has been withdrawn.")
        self.proposal.refresh_from_db()
        self.cook.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, self.cook.name), (Proposal.WITHDRAWN, "Cook")
        )

        tension = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Noise",
            status=Proposal.IN_MEETING,
            meeting=self.meeting,
            created_at=timezone.now(),
        )
        item = AgendaItem.objects.create(meeting=self.meeting, proposal=tension)
        response = self.client.post(f"/agenda/{item.pk}/adopt/", follow=True)
        self.assertContains(response, "A proposal without changes isn&#x27;t adopted.")
        tension.refresh_from_db()
        self.assertEqual(tension.status, Proposal.IN_MEETING)

    def test_own_proposal_while_a_copy_waits(self):
        """The proposer brings their own proposal into a meeting also while
        somebody's copy of it waits, e.g. after taking it back to edit it
        (decided 2026-12-02); others are steered to the copy"""
        original = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Better name, edited",
            created_at=timezone.now(),
            instructions=self.proposal.instructions,
            names=self.proposal.names,
        )
        self.proposal.proposer = self.bob
        self.proposal.copied_from = original
        self.proposal.save()
        self.item.delete()
        add = f"/meetings/{self.meeting.pk}/agenda/add/"
        self.client.force_login(self.eve)
        self.client.post(add, {"proposal": original.pk})
        original.refresh_from_db()
        self.assertEqual(
            (original.status, original.meeting), (Proposal.IN_MEETING, self.meeting)
        )

    def test_amended_copy_adopted(self):
        """A copy amended in the meeting and adopted sends the original back
        to its proposer's draft, also when their changes don't overlap
        (decided 2026-12-02)"""
        self.item.delete()
        self.proposal.delete()
        accountability = {
            "op": "add",
            "path": f"/roles/{self.cook.pk}/accountabilities/n1",
            "value": "Cooking soups",
        }
        published = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Soups",
            status=Proposal.PUBLISHED,
            published_at=timezone.now(),
            responses_since=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=4),
            created_at=timezone.now(),
            instructions=[accountability],
            names={f"roles/{self.cook.pk}": "Cook"},
        )
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": published.pk}
        )
        item = self.meeting.agenda_items.get()
        copy = item.proposal
        copy.instructions = [accountability | {"value": "Cooking soups and stews"}]
        copy.save()
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/agenda/{item.pk}/adopt/")
        published.refresh_from_db()
        self.assertEqual(published.status, Proposal.DRAFT)
        self.assertIn(
            "Conflict in Kitchen: Soups",
            {m.subject for m in mail.outbox if self.eve.email in m.to},
        )

    def test_amended_copy_adopted_without_proposer(self):
        """A copy adopted while the original's proposer can't sign in
        anymore: the original is withdrawn instead of going back to a draft
        nobody sees"""
        self.item.delete()
        self.proposal.delete()
        published = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Soups",
            status=Proposal.PUBLISHED,
            published_at=timezone.now(),
            responses_since=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=4),
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "add",
                    "path": f"/roles/{self.cook.pk}/accountabilities/n1",
                    "value": "Cooking soups",
                }
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
        )
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": published.pk}
        )
        item = self.meeting.agenda_items.get()
        User.objects.filter(pk=self.eve.pk).update(is_active=False)
        self.client.post(f"/agenda/{item.pk}/adopt/")
        published.refresh_from_db()
        item.proposal.refresh_from_db()
        self.assertEqual(
            (published.status, item.proposal.status),
            (Proposal.WITHDRAWN, Proposal.ADOPTED),
        )

    def test_copy_drafted_again(self):
        """A copy discarded and drafted again stays a copy of its original
        (decided 2026-12-02): adopted unchanged later, it closes it"""
        from governance.proposals.process import draft_again, withdraw

        original = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Better name",
            status=Proposal.PUBLISHED,
            created_at=timezone.now(),
            instructions=self.proposal.instructions,
        )
        self.proposal.proposer = self.bob
        self.proposal.copied_from = original
        self.proposal.save()
        withdraw(self.proposal)
        self.assertEqual(draft_again(self.proposal).copied_from, original)

    def test_copy_and_original_not_on_one_agenda(self):
        """A copy taken off the agenda (its copier's draft) doesn't come back
        while its original is on the agenda itself"""
        self.item.delete()
        self.proposal.delete()
        original = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Better name",
            status=Proposal.IN_MEETING,
            created_at=timezone.now(),
            instructions=[{"op": "add", "path": "/roles/n1/name", "value": "Baker"}],
        )
        copy = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.bob,
            role=self.cook,
            tension="Better name",
            created_at=timezone.now(),
            instructions=original.instructions,
            copied_from=original,
        )
        add = f"/meetings/{self.meeting.pk}/agenda/add/"
        self.client.force_login(self.bob)
        self.client.post(add, {"proposal": original.pk})
        self.assertNotContains(
            self.client.get(self.meeting.get_absolute_url()),
            f'<option value="{copy.pk}"',
        )
        self.client.post(add, {"proposal": copy.pk})
        copy.refresh_from_db()
        self.assertEqual(copy.status, Proposal.DRAFT)

    def test_copy_withdrawn_with_its_original(self):
        """A copy waiting for a meeting is withdrawn when its original is
        adopted or withdrawn meanwhile, its copier learns it (decided
        2026-12-02)"""
        from governance.meetings.activity import end_meeting
        from governance.proposals.instructions import adopt

        self.item.delete()
        self.proposal.delete()
        original = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Better name",
            status=Proposal.PUBLISHED,
            published_at=timezone.now(),
            responses_since=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=4),
            created_at=timezone.now(),
            instructions=[
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Baker"},
            ],
        )
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": original.pk}
        )
        copy = Proposal.objects.get(copied_from=original)
        end_meeting(self.meeting)
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            adopt(original)
        copy.refresh_from_db()
        self.assertEqual(copy.status, Proposal.WITHDRAWN)
        self.assertIn(
            "Withdrawn in Kitchen: Better name",
            {m.subject for m in mail.outbox if self.bob.email in m.to},
        )
        response = self.client.get(original.get_absolute_url())
        self.assertNotContains(response, "A copy waits for a meeting")

    def test_copy_withdrawn_with_its_original_adopted_as_another(self):
        """The original adopted as another copy: the copier reads that it
        was adopted, like it's shown"""
        from governance.notifications import mails

        original = self.original()
        Proposal.objects.filter(pk=original.pk).update(
            status=Proposal.WITHDRAWN, closed_by_copy=True
        )
        original.refresh_from_db()
        self.proposal.copied_from = original
        self.proposal.proposer = self.bob
        self.proposal.save()
        mails.copy_withdrawn(self.proposal, original)
        [message] = mail.outbox
        self.assertIn("adopted meanwhile", message.body)
        self.assertIn("adopted meanwhile", message.alternatives[0][0])

    def test_copy_on_the_agenda_when_its_original_is_adopted(self):
        """On a running agenda the copy stays (the meeting sees the
        conflict); left there when the meeting ends, it's withdrawn like a
        waiting one"""
        from governance.meetings.activity import end_meeting

        self.item.delete()
        self.proposal.delete()
        original = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Better name",
            status=Proposal.PUBLISHED,
            published_at=timezone.now(),
            responses_since=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=4),
            created_at=timezone.now(),
            instructions=[
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Baker"},
            ],
        )
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": original.pk}
        )
        copy = Proposal.objects.get(copied_from=original)
        with self.captureOnCommitCallbacks(execute=True):
            adopt(original)
        copy.refresh_from_db()
        self.assertEqual(copy.status, Proposal.IN_MEETING)
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            end_meeting(self.meeting)
        copy.refresh_from_db()
        self.assertEqual(copy.status, Proposal.WITHDRAWN)
        self.assertIn(
            "Withdrawn in Kitchen: Better name",
            {m.subject for m in mail.outbox if self.bob.email in m.to},
        )

    def expiring_original_and_copy(self):
        """Eve's proposal waiting for three months, Bob's copy of it from a
        meeting since waiting too"""
        self.item.delete()
        long_ago = timezone.now() - dt.timedelta(days=100)
        Proposal.objects.filter(pk=self.proposal.pk).update(
            meeting=None, waiting_since=long_ago
        )
        return Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.bob,
            role=self.kitchen.roles.get(core_role="secretary"),
            copied_from=self.proposal,
            tension="Better name",
            status=Proposal.IN_MEETING,
            waiting_since=timezone.now(),
            created_at=timezone.now(),
            instructions=self.proposal.instructions,
            names=self.proposal.names,
        )

    def test_copy_stays_when_its_original_expires(self):
        """Withdrawn by the housekeeping because its proposer can't sign in
        anymore, the original leaves its copies to their copiers (decided
        2026-12-09)"""
        from governance.proposals.process import expire_waiting

        copy = self.expiring_original_and_copy()
        User.objects.filter(pk=self.eve.pk).update(is_active=False)
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            expire_waiting()
        self.proposal.refresh_from_db()
        copy.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, copy.status),
            (Proposal.WITHDRAWN, Proposal.IN_MEETING),
        )
        self.assertEqual(mail.outbox, [])

    def test_copy_adopted_after_its_original_expired(self):
        """The original went back to its draft (expired), its copy adopted
        unchanged in a meeting closes it too (decided 2026-12-09)"""
        from governance.proposals.process import expire_waiting

        copy = self.expiring_original_and_copy()
        expire_waiting()
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.DRAFT)
        Proposal.objects.filter(pk=copy.pk).update(meeting=self.meeting)
        copy.refresh_from_db()
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            adopt(copy)
        self.proposal.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, self.proposal.closed_by_copy),
            (Proposal.WITHDRAWN, True),
        )
        self.assertEqual(self.proposal.shown_status, Proposal.ADOPTED)
        self.assertTrue([m for m in mail.outbox if self.eve.email in m.to])

    def test_copy_adopted_after_its_original_was_orphaned(self):
        """The original withdrawn by the housekeeping (its proposer can't
        sign in anymore), its copy adopted unchanged: shown adopted as the
        copy like an open original (decided 2026-12-10)"""
        from governance.proposals.process import expire_waiting

        copy = self.expiring_original_and_copy()
        User.objects.filter(pk=self.eve.pk).update(is_active=False)
        expire_waiting()
        Proposal.objects.filter(pk=copy.pk).update(meeting=self.meeting)
        copy.refresh_from_db()
        adopt(copy)
        self.proposal.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, self.proposal.closed_by_copy),
            (Proposal.WITHDRAWN, True),
        )
        self.assertEqual(self.proposal.adopted_as, copy)

    def test_taken_on_given_back(self):
        """Taken on in a meeting, left unprocessed when it ends or expiring
        later, it goes back to who proposed it, like removed from the
        agenda (decided 2026-12-09)"""
        from governance.meetings.activity import end_meeting
        from governance.proposals.process import expire_waiting

        Proposal.objects.filter(pk=self.proposal.pk).update(
            proposer=self.ada,
            taken_on_from=self.eve,
            role=self.kitchen.roles.get(core_role="facilitator"),
        )
        end_meeting(self.meeting)
        self.proposal.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, self.proposal.proposer, self.proposal.taken_on_from),
            (Proposal.IN_MEETING, self.eve, None),
        )
        # Taken on again in a later meeting, then expiring
        long_ago = timezone.now() - dt.timedelta(days=100)
        Proposal.objects.filter(pk=self.proposal.pk).update(
            proposer=self.ada, taken_on_from=self.eve, waiting_since=long_ago
        )
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            expire_waiting()
        self.proposal.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, self.proposal.proposer, self.proposal.taken_on_from),
            (Proposal.DRAFT, self.eve, None),
        )
        self.assertEqual([m.to for m in mail.outbox], [[self.eve.email]])

    def test_async_taken_on_removed_unprocessed(self):
        """An async proposal somebody took on, removed unprocessed: back to
        who proposed it as their draft, they choose a role (decided
        2026-12-10), not published without one, which never passes"""
        Proposal.objects.filter(pk=self.proposal.pk).update(
            proposer=self.ada,
            taken_on_from=self.eve,
            role=self.kitchen.roles.get(core_role="facilitator"),
            published_at=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=2),
        )
        self.item.proposal_status = Proposal.PUBLISHED
        self.item.save()
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/remove/")
        self.proposal.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, self.proposal.proposer, self.proposal.role),
            (Proposal.DRAFT, self.eve, None),
        )

    def test_removed_unprocessed_everybody_consented(self):
        """An async proposal everybody else consented to while it was on the
        agenda, removed unprocessed: adopted at once, like when the requests
        for a meeting are taken back (decided 2026-12-10)"""
        from governance.proposals.models import Response

        Proposal.objects.filter(pk=self.proposal.pk).update(
            published_at=timezone.now() - dt.timedelta(days=1),
            responses_since=timezone.now() - dt.timedelta(days=1),
            deadline=timezone.now() + dt.timedelta(days=2),
        )
        self.item.proposal_status = Proposal.PUBLISHED
        self.item.save()
        for user in [self.ada, self.bob]:
            Response.objects.create(
                proposal=self.proposal, user=user, kind=Response.CONSENT
            )
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/remove/")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.ADOPTED)

    def test_waiting_again_after_removal(self):
        """Removed from a running agenda, a proposal waiting for a meeting
        waits three months again (decided 2026-12-09)"""
        Proposal.objects.filter(pk=self.proposal.pk).update(
            waiting_since=timezone.now() - dt.timedelta(days=89)
        )
        self.item.proposal_status = Proposal.IN_MEETING
        self.item.save()
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/remove/")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.IN_MEETING)
        self.assertGreater(
            self.proposal.waiting_since, timezone.now() - dt.timedelta(minutes=1)
        )

    def test_removed_without_proposer_signing_in(self):
        """Removed from the agenda, a proposal going back to the draft of
        somebody who can't sign in anymore is withdrawn: nobody would see
        it; one taken on in the meeting stays with whoever took it on"""
        self.item.proposal_status = Proposal.DRAFT
        self.item.save()
        User.objects.filter(pk=self.eve.pk).update(is_active=False)
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/remove/")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.WITHDRAWN)

        taken_on = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            taken_on_from=self.eve,
            role=self.kitchen.roles.get(core_role="facilitator"),
            tension="Taken on",
            status=Proposal.IN_MEETING,
            meeting=self.meeting,
            created_at=timezone.now(),
        )
        item = AgendaItem.objects.create(
            meeting=self.meeting,
            proposal=taken_on,
            label="Taken on",
            proposal_status=Proposal.DRAFT,
        )
        self.client.post(f"/agenda/{item.pk}/remove/")
        taken_on.refresh_from_db()
        self.assertEqual(
            (taken_on.status, taken_on.proposer, taken_on.taken_on_from),
            (Proposal.DRAFT, self.ada, None),
        )

    def test_others_async_proposal_copied(self):
        """The secretary bringing somebody else's async proposal into the
        meeting works on a copy of their own: the published proposal goes
        on, removed from the agenda the copy is the secretary's draft,
        adopted the published one conflicts and goes back to its proposer
        (decided 2026-11-29)"""
        self.item.delete()
        self.proposal.delete()
        deadline = timezone.now() + dt.timedelta(days=4)
        published = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Better name",
            status=Proposal.PUBLISHED,
            published_at=timezone.now(),
            responses_since=timezone.now(),
            deadline=deadline,
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                }
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
        )
        add = f"/meetings/{self.meeting.pk}/agenda/add/"
        self.client.force_login(self.bob)
        self.client.post(add, {"proposal": published.pk})
        published.refresh_from_db()
        self.assertEqual(
            (published.status, published.deadline, published.meeting),
            (Proposal.PUBLISHED, deadline, None),
        )
        copy = Proposal.objects.get(copied_from=published)
        self.assertEqual(
            (copy.proposer, copy.status, copy.meeting, copy.instructions),
            (self.bob, Proposal.IN_MEETING, self.meeting, published.instructions),
        )
        item = self.meeting.agenda_items.get()
        self.assertEqual(item.proposal, copy)
        # Not twice
        self.assertContains(
            self.client.post(add, {"proposal": published.pk}, follow=True),
            "The proposal has changed meanwhile.",
        )
        self.assertEqual(Proposal.objects.filter(copied_from=published).count(), 1)
        self.assertContains(
            self.client.get(copy.get_absolute_url()), published.get_absolute_url()
        )
        # The original's page tells about the copy and its meeting
        self.client.force_login(self.eve)
        response = self.client.get(published.get_absolute_url())
        self.assertContains(response, "A copy is on the agenda of")
        self.assertContains(response, copy.get_absolute_url())
        # So do the API and gov
        data = self.client.get(f"/api/proposals/{published.pk}/").json()
        self.assertEqual(data["copies"], [copy.pk])
        data = self.client.get(f"/api/proposals/{copy.pk}/").json()
        self.assertEqual(data["copied_from"], published.pk)
        self.client.force_login(self.bob)

        # Removed: the secretary's draft, the published one goes on
        self.client.post(f"/agenda/{item.pk}/remove/")
        copy.refresh_from_db()
        published.refresh_from_db()
        self.assertEqual(copy.status, Proposal.DRAFT)
        self.assertEqual(
            (published.status, published.deadline), (Proposal.PUBLISHED, deadline)
        )

        # Adopted unchanged: the published one is closed and shown as
        # adopted (as the copy, which changed the roles: withdrawn with a
        # flag, the history and role pages list the copy once), those who got
        # it learn it (decided 2026-11-29)
        self.client.post(add, {"proposal": published.pk})
        item = self.meeting.agenda_items.get()
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/agenda/{item.pk}/adopt/")
        item.proposal.refresh_from_db()
        published.refresh_from_db()
        self.cook.refresh_from_db()
        self.assertEqual(item.proposal.status, Proposal.ADOPTED)
        self.assertEqual(self.cook.name, "Chef")
        self.assertEqual(
            (published.status, published.closed_by_copy, published.conflicting),
            (Proposal.WITHDRAWN, True, False),
        )
        self.assertEqual(
            {m.subject for m in mail.outbox if self.eve.email in m.to},
            {"Adopted in Kitchen: Better name"},
        )
        response = self.client.get(published.get_absolute_url())
        self.assertContains(response, ">adopted</span>")
        self.assertContains(response, "the proposal adopted there")
        self.assertContains(response, item.proposal.get_absolute_url())
        self.assertNotContains(response, "Draft again")
        self.assertEqual(
            self.client.get(f"/api/proposals/{published.pk}/").json()["adopted_as"],
            item.proposal.pk,
        )
        # Filtered as adopted, not withdrawn, like it's shown; the copy is
        # marked in the lists
        url = published.get_absolute_url()
        self.assertContains(self.client.get("/proposals/?status=adopted"), url)
        self.assertNotContains(self.client.get("/proposals/?status=withdrawn"), url)
        api = self.client.get("/api/proposals/?status=adopted").json()
        self.assertIn(published.pk, [p["id"] for p in api])
        self.assertContains(self.client.get("/proposals/"), ">copy</span>")

    def original(self):
        """Eve's published proposal, the agenda empty"""
        self.item.delete()
        self.proposal.delete()
        return Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Better name",
            status=Proposal.PUBLISHED,
            published_at=timezone.now(),
            responses_since=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=4),
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                }
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
        )

    def test_copy_carries_on_original_withdrawn_by_housekeeping(self):
        """The original withdrawn while its copy is on the running agenda
        because its proposer can't sign in anymore (here conflicting): the
        copy carries it on when the meeting ends (decided 2026-12-09)"""
        from governance.meetings.activity import end_meeting

        original = self.original()
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": original.pk}
        )
        copy = original.copies.get()
        User.objects.filter(pk=self.eve.pk).update(is_active=False)
        adopt(
            Proposal.objects.create(
                circle=self.kitchen,
                proposer=self.ada,
                tension="Baking",
                created_at=timezone.now(),
                instructions=[
                    {
                        "op": "replace",
                        "path": f"/roles/{self.cook.pk}/name",
                        "original_value": "Cook",
                        "value": "Baker",
                    }
                ],
            )
        )
        original.refresh_from_db()
        self.assertEqual(original.status, Proposal.WITHDRAWN)
        end_meeting(self.meeting)
        copy.refresh_from_db()
        self.assertEqual(copy.status, Proposal.IN_MEETING)

    def test_original_closed_by_copy_in_the_outputs(self):
        """The original on the same agenda closed by its copy adopted
        unchanged: the outputs list the copy adopted, not the original
        withdrawn"""
        from governance.meetings.outputs import meeting_outputs

        original = self.original()
        add = f"/meetings/{self.meeting.pk}/agenda/add/"
        self.client.force_login(self.bob)
        self.client.post(add, {"proposal": original.pk})
        self.client.force_login(self.eve)
        self.client.post(add, {"proposal": original.pk})
        original.refresh_from_db()
        self.assertEqual(original.meeting, self.meeting)
        self.client.force_login(self.bob)
        item = self.meeting.agenda_items.get(proposal=original.copies.get())
        self.client.post(f"/agenda/{item.pk}/process/")
        self.client.post(f"/agenda/{item.pk}/adopt/")
        original.refresh_from_db()
        self.assertTrue(original.closed_by_copy)
        self.client.post(f"/meetings/{self.meeting.pk}/end/")
        outputs = meeting_outputs(self.meeting)
        self.assertEqual(outputs["withdrawn"], [])
        self.assertEqual(
            [entry["proposal"] for entry in outputs["proposals"]], [item.proposal]
        )

    def test_copy_adopted_async(self):
        """A copy removed from the agenda, published and adopted async: its
        original conflicts like with any change, only a meeting adopting
        the copy adopts the original"""
        from governance.proposals.models import Response
        from governance.proposals.process import publish, respond

        original = self.original()
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": original.pk}
        )
        copy = original.copies.get()
        self.client.post(f"/agenda/{self.meeting.agenda_items.get().pk}/remove/")
        copy.refresh_from_db()
        publish(copy)
        for user in [self.ada, self.eve]:
            respond(copy, user, Response.CONSENT)
        copy.refresh_from_db()
        original.refresh_from_db()
        self.assertEqual(copy.status, Proposal.ADOPTED)
        self.assertEqual(
            (original.status, original.closed_by_copy, original.conflicting),
            (Proposal.DRAFT, False, True),
        )

    def test_copy_left_waiting(self):
        """The meeting ended with the copy on its agenda: the copy waits,
        the original's page says so, the next meeting doesn't copy the
        original again; concerns raised on the original show when the
        meeting processes the copy"""
        from governance.meetings.activity import end_meeting
        from governance.proposals.models import Response
        from governance.proposals.process import respond

        original = self.original()
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": original.pk}
        )
        copy = original.copies.get()
        # Ada's concern about the original, the meeting processing the copy
        # shows it
        respond(original, self.ada, Response.MEETING, "Too fancy")
        item = self.meeting.agenda_items.get()
        self.client.post(f"/agenda/{item.pk}/process/")
        self.assertContains(
            self.client.get(self.meeting.get_absolute_url()), "Too fancy"
        )
        end_meeting(self.meeting)
        response = self.client.get(original.get_absolute_url())
        self.assertNotContains(response, "A copy is on the agenda")
        self.assertContains(response, "A copy waits for a meeting")
        self.assertContains(response, copy.get_absolute_url())
        later = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=self.bob,
        )
        self.client.post(f"/meetings/{later.pk}/agenda/add/", {"proposal": original.pk})
        self.assertEqual(original.copies.count(), 1)

    def test_amended_copy(self):
        """A copy the meeting amended: its original conflicts, its proposer
        gets it back to merge"""
        self.item.delete()
        published = self.proposal
        Proposal.objects.filter(pk=published.pk).update(
            status=Proposal.PUBLISHED,
            meeting=None,
            published_at=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=4),
        )
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": published.pk}
        )
        copy = Proposal.objects.get(copied_from=published)
        copy.instructions[0]["value"] = "Head chef"
        copy.save()
        item = self.meeting.agenda_items.get()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/agenda/{item.pk}/adopt/")
        published.refresh_from_db()
        self.assertEqual(
            (published.status, published.conflicting, published.closed_by_copy),
            (Proposal.DRAFT, True, False),
        )

    def test_copy_mentioning_a_role_added_since(self):
        """ "@Name" written before the role existed becomes a mention in the
        copy: adopted unchanged all the same"""
        self.item.delete()
        published = self.proposal
        published.status = Proposal.PUBLISHED
        published.meeting = None
        published.published_at = timezone.now()
        published.instructions = [
            {
                "op": "replace",
                "path": f"/roles/{self.cook.pk}/aim",
                "original_value": "",
                "value": "Cakes from @Pastry Chef",
            }
        ]
        published.save()
        Role.objects.create(name="Pastry Chef", circle=self.kitchen)
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": published.pk}
        )
        item = self.meeting.agenda_items.get()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/agenda/{item.pk}/adopt/")
        published.refresh_from_db()
        self.assertEqual(
            (published.status, published.closed_by_copy), (Proposal.WITHDRAWN, True)
        )

    def test_draft_removed_keeps_its_comments(self):
        """A draft brought into the meeting and removed again: comments made
        while it waited stay, a draft never had a round to start over"""
        from governance.proposals.models import Response
        from governance.proposals.process import respond, response_summary

        self.item.delete()
        draft = self.proposal
        Proposal.objects.filter(pk=draft.pk).update(status=Proposal.DRAFT, meeting=None)
        self.client.force_login(self.eve)
        add = f"/meetings/{self.meeting.pk}/agenda/add/"
        self.client.post(add, {"proposal": draft.pk})
        draft.refresh_from_db()
        respond(draft, self.ada, Response.COMMENT, "Why Chef?")
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.meeting.agenda_items.get().pk}/remove/")
        draft.refresh_from_db()
        self.assertEqual(draft.status, Proposal.DRAFT)
        self.client.force_login(self.eve)
        self.client.post(add, {"proposal": draft.pk})
        draft.refresh_from_db()
        self.assertEqual(len(response_summary(draft)["responses"]), 1)

    def test_copy_and_original_add_the_same(self):
        """A copy adopted in the meeting and its original adding the same
        accountability, domain and policy: the original conflicts instead
        of adding them twice (decided 2026-11-29)"""
        self.item.delete()
        self.proposal.delete()
        published = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Soups",
            status=Proposal.PUBLISHED,
            published_at=timezone.now(),
            responses_since=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=4),
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "add",
                    "path": f"/roles/{self.cook.pk}/accountabilities/n1",
                    "value": "Cooking soups",
                },
                {
                    "op": "add",
                    "path": f"/roles/{self.cook.pk}/domains/n2",
                    "value": "Soup pots",
                },
                {"op": "add", "path": "/policies/n3"},
                {"op": "add", "path": "/policies/n3/title", "value": "Soup"},
                {"op": "add", "path": "/policies/n3/body", "value": "Hot"},
            ],
        )
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": published.pk}
        )
        item = self.meeting.agenda_items.get()
        # Amended a little: else the original is adopted through the copy
        item.proposal.instructions[-1]["value"] = "Hot, always"
        item.proposal.save()
        self.client.post(f"/agenda/{item.pk}/adopt/")
        item.proposal.refresh_from_db()
        self.assertEqual(item.proposal.status, Proposal.ADOPTED)
        published.refresh_from_db()
        self.assertEqual(
            (published.status, published.conflicting), (Proposal.DRAFT, True)
        )
        self.assertEqual(self.cook.accountabilities.count(), 1)
        self.assertEqual(self.cook.domains.count(), 1)
        self.assertEqual(Policy.objects.filter(title="Soup").count(), 1)

    def test_imported_proposal(self):
        """Open proposals imported from GlassFrog are adopted at their
        deadline like the app's own: nobody resubmits them"""
        self.cook.glassfrog_id = 999  # Not the app's ID
        self.cook.save()
        published = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            tension="Async",
            status=Proposal.PUBLISHED,
            published_at=timezone.now() - dt.timedelta(days=9),
            deadline=timezone.now() - dt.timedelta(days=2),
            created_at=timezone.now() - dt.timedelta(days=9),
            instructions=self.proposal.instructions,
            names=self.proposal.names,
            glassfrog_id=124,
        )
        self.assertEqual(adopt_due_proposals(), [published])
        published.refresh_from_db()
        self.cook.refresh_from_db()
        self.assertEqual((published.status, self.cook.name), (Proposal.ADOPTED, "Chef"))
        self.client.force_login(self.ada)
        response = self.client.get(published.get_absolute_url())
        self.assertContains(response, self.cook.get_absolute_url())

    def test_policies_shown(self):
        """Policies show their title and text, without badges per field"""
        tea = Policy.objects.create(role=self.kitchen, title="Tea", body="Always")
        self.proposal.instructions = [
            {"op": "add", "path": "/policies/n1"},
            {"op": "add", "path": "/policies/n1/title", "value": "Bread"},
            {"op": "add", "path": "/policies/n1/body", "value": "Daily"},
            {"op": "test", "path": f"/policies/{tea.pk}"},
            {
                "op": "replace",
                "path": f"/policies/{tea.pk}/body",
                "original_value": "Always",
                "value": "Always hot",
            },
        ]
        self.proposal.names = {"policies/n1": "Bread", f"policies/{tea.pk}": "Tea"}
        self.proposal.save()
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/process/")
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(response, "<p>Daily</p>")
        self.assertNotContains(response, "Text:")
        self.assertContains(response, '<ins class="wb-diff-ins"> hot</ins>')
        self.assertNotContains(response, '<span class="badge wb-tone-info">Text</span>')

    def test_amended_in_the_meeting(self):
        """While the meeting runs, the secretary amends the proposal there,
        not on its page; the agenda doesn't lead out of the meeting either"""
        undo = f"/proposals/{self.proposal.pk}/roles/{self.cook.pk}/undo/"
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/process/")
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(response, undo)
        self.assertNotContains(response, f'href="{self.proposal.get_absolute_url()}"')
        response = self.client.get(self.proposal.get_absolute_url())
        self.assertNotContains(response, undo)
        self.assertContains(response, "The secretary amends it in the meeting.")
        # The attendees read it on its page
        self.client.force_login(self.eve)
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(response, f'href="{self.proposal.get_absolute_url()}"')

    def test_not_withdrawn_while_the_meeting_runs(self):
        """The proposer doesn't withdraw the proposal while its meeting runs,
        the secretary discards it there (5.3.1)"""
        url = f"/proposals/{self.proposal.pk}/withdraw/"
        self.client.force_login(self.eve)
        self.assertNotContains(self.client.get(self.proposal.get_absolute_url()), url)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.IN_MEETING)
        # Afterwards, waiting for the next meeting, it may, asked first
        self.meeting.ended_at = timezone.now()
        self.meeting.save()
        self.assertContains(self.client.get(self.proposal.get_absolute_url()), url)
        self.assertContains(self.client.get(url), "You can draft it again afterwards.")
        self.client.post(url)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.WITHDRAWN)

    def test_proposals_come_from_roles(self):
        """A guest's tension becomes a proposal without a role, which isn't
        adopted (5.3.1), like a proposal from a role its proposer left"""
        guest = User.objects.create_user("max@example.com", full_name="Max")
        self.meeting.attendees.add(guest)
        self.client.force_login(guest)
        self.client.post(f"/meetings/{self.meeting.pk}/agenda/add/", {"label": "Tea"})
        item = AgendaItem.objects.get(label="Tea")
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{item.pk}/proposal/")
        item.refresh_from_db()
        proposal = item.proposal
        self.assertIsNone(proposal.role)
        proposal.instructions = [{"op": "add", "path": "/roles/n1"}]
        proposal.save()
        self.client.post(f"/agenda/{item.pk}/adopt/")
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.IN_MEETING)

        # Eve's proposal from her role, which she left meanwhile
        self.proposal.role = self.cook
        self.proposal.save()
        Assignment.objects.filter(user=self.eve).delete()
        self.client.post(f"/agenda/{self.item.pk}/adopt/")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.IN_MEETING)

    def test_removed_from_the_agenda(self):
        """A proposal removed from the agenda goes back where it was: a draft
        stays private, an async proposal keeps its deadline"""
        deadline = timezone.now() + dt.timedelta(days=2)
        draft = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Draft",
            created_at=timezone.now(),
        )
        published = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Async",
            status=Proposal.PUBLISHED,
            created_at=timezone.now(),
            published_at=timezone.now(),
            deadline=deadline,
        )
        self.item.delete()
        self.client.force_login(self.eve)
        url = f"/meetings/{self.meeting.pk}/agenda/add/"
        for proposal in [draft, published, self.proposal]:
            self.client.post(url, {"proposal": proposal.pk})
            proposal.refresh_from_db()
            self.assertEqual(proposal.status, Proposal.IN_MEETING)
            item = self.meeting.agenda_items.get(proposal=proposal)
            self.client.post(f"/agenda/{item.pk}/remove/")
        for proposal, status in [
            (draft, Proposal.DRAFT),
            (published, Proposal.PUBLISHED),
            # Waiting for a meeting before, it waits for the next one
            (self.proposal, Proposal.IN_MEETING),
        ]:
            proposal.refresh_from_db()
            self.assertEqual(proposal.status, status)
        self.assertEqual(published.deadline, deadline)
        self.assertIsNone(draft.meeting)
        # Not amended in this meeting anymore, its page doesn't point there
        self.assertIsNone(self.proposal.meeting)
        response = self.client.get(self.proposal.get_absolute_url())
        self.assertNotIn("amended_in", response.context)

    def test_reopened_after_adopting(self):
        """An adopted or discarded proposal's item reopened to correct
        something stays on the agenda (decided 2026-12-04)"""
        self.item.owner = self.eve
        self.item.save()
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/adopt/")
        self.client.post(f"/agenda/{self.item.pk}/reopen/")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.ADOPTED)
        self.assertNotContains(
            self.client.get(self.meeting.get_absolute_url()),
            f"/agenda/{self.item.pk}/remove/",
        )
        for user in [self.bob, self.eve]:  # The secretary, the item's owner
            self.client.force_login(user)
            self.assertEqual(
                self.client.post(f"/agenda/{self.item.pk}/remove/").status_code,
                403,
            )
        self.assertTrue(AgendaItem.objects.filter(pk=self.item.pk).exists())

    def test_removed_after_processing(self):
        """An async proposal its proposer brought into the meeting, which
        processed (and maybe amended) it, isn't back in the async process
        when removed from the agenda: its proposer gets it as a draft,
        publishing it again starts a new round"""
        published = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Async",
            status=Proposal.PUBLISHED,
            created_at=timezone.now(),
            published_at=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=2),
            instructions=self.proposal.instructions,
            names=self.proposal.names,
        )
        # Its proposer brings it (others bring a copy)
        self.client.force_login(self.eve)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": published.pk}
        )
        self.client.force_login(self.bob)  # The secretary
        item = self.meeting.agenda_items.get(proposal=published)
        self.client.post(f"/agenda/{item.pk}/process/")
        self.client.post(f"/agenda/{item.pk}/remove/")
        published.refresh_from_db()
        self.assertEqual(
            (published.status, published.meeting, published.deadline),
            (Proposal.DRAFT, None, None),
        )
        self.client.force_login(self.eve)
        self.client.post(f"/proposals/{published.pk}/publish/")
        published.refresh_from_db()
        self.assertEqual(published.status, Proposal.PUBLISHED)
        self.assertGreater(published.deadline, timezone.now() + dt.timedelta(days=1))

    def test_proposer_left_the_role(self):
        """A proposal whose proposer holds no role in the circle anymore
        (e.g. waiting for the meeting since its deadline): somebody else in
        the circle takes it on from one of their roles, the secretary
        records it in the tension (5.3.1)"""
        Assignment.objects.filter(user=self.eve).update(ends_on=timezone.localdate())
        self.client.force_login(self.bob)  # The secretary
        self.client.post(f"/agenda/{self.item.pk}/process/")
        self.client.post(f"/agenda/{self.item.pk}/adopt/")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.IN_MEETING)

        url = f"/proposals/{self.proposal.pk}/tension/"
        facilitator = self.kitchen.roles.get(core_role="facilitator")
        form = self.client.get(url).context["form"]
        self.assertIn(
            (f"{facilitator.pk}-{self.ada.pk}", "Facilitator (Ada)"),
            list(form.fields["sponsor"].choices),
        )
        self.client.post(
            url,
            {"sponsor": f"{facilitator.pk}-{self.ada.pk}", "tension": "Better name"},
        )
        self.proposal.refresh_from_db()
        self.assertEqual(
            (self.proposal.proposer, self.proposal.role), (self.ada, facilitator)
        )
        self.client.post(f"/agenda/{self.item.pk}/adopt/")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.ADOPTED)

    def test_sponsor_removed_from_the_agenda(self):
        """A draft somebody took on in the meeting goes back to its proposer
        when removed from the agenda, without role: they choose one when
        publishing (decided 2026-11-29)"""
        AgendaItem.objects.filter(pk=self.item.pk).update(
            proposal_status=Proposal.DRAFT
        )
        Assignment.objects.filter(user=self.eve).update(ends_on=timezone.localdate())
        self.client.force_login(self.bob)  # The secretary
        facilitator = self.kitchen.roles.get(core_role="facilitator")
        self.client.post(
            f"/proposals/{self.proposal.pk}/tension/",
            {"sponsor": f"{facilitator.pk}-{self.ada.pk}", "tension": "Better name"},
        )
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.proposer, self.ada)
        self.client.post(f"/agenda/{self.item.pk}/remove/")
        self.proposal.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, self.proposal.proposer, self.proposal.role),
            (Proposal.DRAFT, self.eve, None),
        )

    def test_removed_conflicting(self):
        """An async proposal removed from the agenda after a conflicting
        change was adopted goes back to its proposer's draft, like a
        published one would have at the adoption"""
        published = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Async",
            status=Proposal.PUBLISHED,
            created_at=timezone.now(),
            published_at=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=2),
            instructions=self.proposal.instructions,
            names=self.proposal.names,
        )
        # Its proposer brings it (others bring a copy)
        self.client.force_login(self.eve)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": published.pk}
        )
        self.client.force_login(self.bob)  # The secretary
        adopt(self.proposal)
        mail.outbox.clear()
        item = self.meeting.agenda_items.get(proposal=published)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/agenda/{item.pk}/remove/")
        published.refresh_from_db()
        self.assertEqual(
            (published.status, published.deadline, published.conflicting),
            (Proposal.DRAFT, None, True),
        )
        self.assertEqual(
            {m.subject for m in mail.outbox}, {"Conflict in Kitchen: Async"}
        )

    def test_affected_roles_follow_the_amendments(self):
        """Proposals brought into or amended in a meeting show as pending on
        the pages of the roles they change now, and only of those"""
        dishes = Role.objects.create(name="Dishes", circle=self.kitchen)
        draft = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Draft",
            created_at=timezone.now(),
            instructions=self.proposal.instructions,
            names=self.proposal.names,
        )
        self.item.delete()
        self.client.force_login(self.eve)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": draft.pk}
        )
        response = self.client.get(self.cook.get_absolute_url())
        self.assertIn(draft, response.context["pending"])

        # Amended to change the Dishes instead
        draft.refresh_from_db()
        draft.instructions = [
            {
                "op": "replace",
                "path": f"/roles/{dishes.pk}/name",
                "original_value": "Dishes",
                "value": "Washing up",
            }
        ]
        draft.save()
        self.assertEqual(list(draft.roles.all()), [dishes])
        self.client.force_login(self.bob)  # The secretary adopts it
        item = self.meeting.agenda_items.get(proposal=draft)
        self.client.post(f"/agenda/{item.pk}/process/")
        self.client.post(f"/agenda/{item.pk}/adopt/")
        draft.refresh_from_db()
        self.assertEqual(draft.status, Proposal.ADOPTED)
        self.assertNotIn(draft, self.cook.changed_by_proposals.all())
        self.assertIn(draft, dishes.changed_by_proposals.all())

    def test_discard(self):
        """The meeting discards a proposal (5.3.1, 5.3.4): it's withdrawn and
        in the outputs, its proposer drafts it again"""
        self.client.force_login(self.bob)  # The secretary
        self.client.post(f"/agenda/{self.item.pk}/process/")
        self.assertContains(self.client.get(self.meeting.get_absolute_url()), "Discard")
        self.client.post(f"/agenda/{self.item.pk}/discard/")
        self.proposal.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, self.item.is_completed), (Proposal.WITHDRAWN, True)
        )
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/meetings/{self.meeting.pk}/end/")
        self.assertIn("Withdrawn: Better name", mail.outbox[0].body)

        self.client.force_login(self.eve)
        response = self.client.get(self.proposal.get_absolute_url())
        self.assertContains(response, "Draft again")
        response = self.client.post(f"/proposals/{self.proposal.pk}/draft-again/")
        draft = Proposal.objects.latest("pk")
        self.assertRedirects(response, draft.get_absolute_url())
        self.assertEqual(
            (draft.status, draft.tension, draft.instructions, draft.role),
            (
                Proposal.DRAFT,
                "Better name",
                self.proposal.instructions,
                self.cook,
            ),
        )
        self.client.force_login(self.ada)  # Only the proposer
        self.assertEqual(
            self.client.post(f"/proposals/{self.proposal.pk}/draft-again/").status_code,
            403,
        )

    def test_tension_stays_when_discarded(self):
        """Discarded while its proposer can't sign in anymore: the meeting
        dealt with its tension, it stays with the proposal (decided
        2026-12-10, only the housekeeping releases it)"""
        from governance.meetings.models import Tension

        tension = Tension.objects.create(
            circle=self.kitchen, owner=self.eve, title="Names", proposal=self.proposal
        )
        User.objects.filter(pk=self.eve.pk).update(is_active=False)
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/process/")
        self.client.post(f"/agenda/{self.item.pk}/discard/")
        tension.refresh_from_db()
        self.assertEqual(tension.proposal, self.proposal)

    def test_tension_stays_when_copy_adopted(self):
        """A copy adopted while the original's proposer can't sign in
        anymore: the original's tension stays with it, it's adopted"""
        from governance.meetings.models import Tension

        original = self.original()
        tension = Tension.objects.create(
            circle=self.kitchen, owner=self.eve, title="Names", proposal=original
        )
        self.client.force_login(self.bob)
        self.client.post(
            f"/meetings/{self.meeting.pk}/agenda/add/", {"proposal": original.pk}
        )
        User.objects.filter(pk=self.eve.pk).update(is_active=False)
        self.client.post(f"/agenda/{self.meeting.agenda_items.get().pk}/adopt/")
        tension.refresh_from_db()
        self.assertEqual(tension.proposal, original)

    def test_discarded_after_somebody_took_it_on(self):
        """Discarded after somebody took it on in the meeting: both draft it
        again, each a draft of their own (decided 2026-12-08); the earlier
        proposer without role, they choose one when publishing"""
        Assignment.objects.filter(user=self.eve).update(ends_on=timezone.localdate())
        self.client.force_login(self.bob)  # The secretary
        facilitator = self.kitchen.roles.get(core_role="facilitator")
        self.client.post(
            f"/proposals/{self.proposal.pk}/tension/",
            {"sponsor": f"{facilitator.pk}-{self.ada.pk}", "tension": "Better name"},
        )
        self.client.post(f"/agenda/{self.item.pk}/process/")
        self.client.post(f"/agenda/{self.item.pk}/discard/")
        self.proposal.refresh_from_db()
        self.assertEqual(
            (self.proposal.status, self.proposal.proposer, self.proposal.taken_on_from),
            (Proposal.WITHDRAWN, self.ada, self.eve),
        )
        for user, role in [(self.eve, None), (self.ada, facilitator)]:
            self.client.force_login(user)
            response = self.client.get(self.proposal.get_absolute_url())
            self.assertContains(response, "Draft again")
            self.client.post(f"/proposals/{self.proposal.pk}/draft-again/")
            draft = Proposal.objects.latest("pk")
            self.assertEqual(
                (draft.status, draft.proposer, draft.role, draft.taken_on_from),
                (Proposal.DRAFT, user, role, None),
            )
        self.client.force_login(self.bob)
        self.assertEqual(
            self.client.post(f"/proposals/{self.proposal.pk}/draft-again/").status_code,
            403,
        )

    def test_adopting_fails_with_every_problem(self):
        """Adopting fails: the message lists the proposal's conflicts too, not
        only the proposer's role (decided 2026-12-08)"""
        Assignment.objects.filter(user=self.eve).update(ends_on=timezone.localdate())
        Role.objects.filter(pk=self.cook.pk).update(name="Baker")
        self.client.force_login(self.bob)  # The secretary
        response = self.client.post(f"/agenda/{self.item.pk}/adopt/", follow=True)
        problems = [str(m) for m in response.context["messages"]]
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("doesn't hold Baker in Kitchen anymore", problems[1])

    def test_tension(self):
        item = AgendaItem.objects.create(
            meeting=self.meeting, label="Noise", owner=self.eve, position=2
        )
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{item.pk}/process/")
        self.assertContains(
            self.client.get(self.meeting.get_absolute_url()), "Capture a proposal"
        )
        response = self.client.post(f"/agenda/{item.pk}/proposal/")
        item.refresh_from_db()
        proposal = item.proposal
        # The secretary amends it right in the meeting
        self.assertRedirects(response, self.meeting.get_absolute_url())
        self.assertEqual(
            (proposal.proposer, proposal.status, proposal.meeting, proposal.tension),
            (self.eve, Proposal.IN_MEETING, self.meeting, "Noise"),
        )
        self.assertContains(
            self.client.get(self.meeting.get_absolute_url()), "Add a role"
        )

        self.client.post(f"/agenda/{item.pk}/complete/")
        item.refresh_from_db()
        self.assertTrue(item.is_completed)

        # A conflict found when adopting
        Role.objects.filter(pk=self.cook.pk).update(name="Cuisinier")
        self.client.post(f"/agenda/{self.item.pk}/process/")
        response = self.client.post(f"/agenda/{self.item.pk}/adopt/", follow=True)
        self.assertContains(response, "has been changed since")

    def test_same_role_twice(self):
        """A proposal adopted earlier in the meeting changed the role: the
        meeting shows the conflict before adopting, the role's form in the
        proposal shows the current texts, saving it once takes them over"""
        cooking = Accountability.objects.create(role=self.cook, text="Cooking")
        self.proposal.instructions.append({
            "op": "replace",
            "path": f"/roles/{self.cook.pk}/accountabilities/{cooking.pk}/description",
            "original_value": "Cooking",
            "value": "Cooking food",
        })
        self.proposal.save()
        second = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Clearer role",
            status=Proposal.IN_MEETING,
            meeting=self.meeting,
            created_at=timezone.now(),
            instructions=[
                {"op": "test", "path": f"/roles/{self.cook.pk}"},
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Head cook",
                },
                {
                    "op": "replace",
                    "path": (
                        f"/roles/{self.cook.pk}/accountabilities/{cooking.pk}"
                        "/description"
                    ),
                    "original_value": "Cooking",
                    "value": "Cooking meals",
                },
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
        )
        item = AgendaItem.objects.create(
            meeting=self.meeting, proposal=second, label="Clearer role", position=2
        )
        self.client.force_login(self.bob)  # The secretary
        self.client.post(f"/agenda/{self.item.pk}/process/")
        self.client.post(f"/agenda/{self.item.pk}/adopt/")
        self.cook.refresh_from_db()
        self.assertEqual(self.cook.name, "Chef")

        self.client.post(f"/agenda/{item.pk}/process/")
        self.client.force_login(self.ada)  # Following
        self.assertContains(
            self.client.get(self.meeting.get_absolute_url()),
            "Chef: name has been changed since the proposal was drafted.",
        )

        # The secretary merges both in the role's form and saves it
        self.client.force_login(self.bob)
        url = f"/proposals/{second.pk}/roles/{self.cook.pk}/"
        form = self.client.get(url).context["form"]
        self.assertEqual(form["name"].initial, "Head cook")
        self.assertIn("currently: Chef", form["name"].help_text)
        self.assertIn("name_merged", form.fields)
        name = f"accountabilities-{cooking.pk}"
        self.assertEqual(
            form[name].initial,
            "<<<<<<< currently\nCooking food\n=======\nCooking meals\n>>>>>>> proposal",
        )
        self.assertNotIn("purpose_merged", form.fields)
        data = {field.name: field.initial for field in form}
        del data["name_merged"]
        # Neither confirmed nor merged
        form = self.client.post(url, data).context["form"]
        self.assertEqual(set(form.errors), {"name_merged", name})
        data |= {"name_merged": "on", name: "Cooking food and meals"}
        self.client.post(url, data)
        self.assertNotContains(
            self.client.get(self.meeting.get_absolute_url()), "has been changed since"
        )
        self.client.post(f"/agenda/{item.pk}/adopt/")
        second.refresh_from_db()
        self.cook.refresh_from_db()
        self.assertEqual(second.status, Proposal.ADOPTED)
        self.assertEqual(self.cook.name, "Head cook")
        self.assertEqual(
            list(self.cook.accountabilities.values_list("text", flat=True)),
            ["Cooking food and meals"],
        )

    def test_outputs_mail(self):
        from django.core import mail

        from governance.meetings.elections import record_election

        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/process/")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/agenda/{self.item.pk}/adopt/")
        self.assertEqual(mail.outbox, [])  # Not during the meeting
        with self.captureOnCommitCallbacks(execute=True):
            record_election(
                self.meeting,
                self.kitchen.roles.get(core_role="facilitator"),
                self.eve,
                timezone.localdate(),
            )
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/meetings/{self.meeting.pk}/end/")
        # Ada isn't a member anymore, Eve replaced her as Facilitator, which
        # was mailed when recorded
        outputs = [m for m in mail.outbox if m.subject.startswith("Outputs")]
        self.assertEqual(
            sorted(m.to[0] for m in outputs), ["bob@example.com", "eve@example.com"]
        )
        self.assertIn(
            ("ada@example.com", "Your roles: no longer Facilitator (Kitchen)"),
            [(m.to[0], m.subject) for m in mail.outbox],
        )
        body = outputs[0].body
        self.assertIn("Adopted: Better name", body)
        self.assertIn("+ Chef", body)
        self.assertIn("Facilitator: Eve", body)

    def test_outputs_reach_role_leads_of_removed_roles(self):
        """Somebody absent whose role the meeting removes hears about it at
        once, like from assigning, not from the outputs (decided
        2026-12-17)"""
        max_ = User.objects.create_user("max@example.com", full_name="Max")
        waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        Assignment.objects.create(
            role=waiter,
            user=max_,
            starts_on=timezone.localdate() - dt.timedelta(days=9),
        )
        self.meeting.attendees.set([self.ada, self.bob, self.eve])
        self.proposal.instructions = [{"op": "remove", "path": f"/roles/{waiter.pk}"}]
        self.proposal.save()
        self.client.force_login(self.bob)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/agenda/{self.item.pk}/adopt/")
        self.assertEqual(
            [(m.to[0], m.subject) for m in mail.outbox],
            [
                ("max@example.com", "Your roles: no longer Waiter (Kitchen)"),
                ("bob@example.com", "Members of Kitchen: Max left"),
            ],
        )
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/meetings/{self.meeting.pk}/end/")
        self.assertNotIn(
            "max@example.com", [m.to[0] for m in mail.outbox if "Outputs" in m.subject]
        )

    def test_async_concerns(self):
        """Concerns from requesting a meeting are context"""
        from governance.proposals.models import Response

        self.proposal.status = Proposal.PUBLISHED
        self.proposal.published_at = timezone.now()
        self.proposal.save()
        Response.objects.create(
            proposal=self.proposal, user=self.eve, kind="meeting", text="Too bossy"
        )
        self.proposal.status = Proposal.IN_MEETING
        self.proposal.save()

        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{self.item.pk}/process/")
        response = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(response, "Concerns from the async process")
        self.assertContains(response, "Too bossy")


class ReopenTest(TestCase):
    setUp = ProcessingTest.setUp

    def test_not_in_governance_meetings(self):
        """Governance items aren't reopened, their decisions are applied and
        the next items start from them, elections are added again (decided
        2026-12-13)"""
        self.item.is_completed = True
        self.item.save()
        self.client.force_login(self.bob)
        response = self.client.post(f"/agenda/{self.item.pk}/reopen/")
        self.assertEqual(response.status_code, 403)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_completed)


class EndedMeanwhileTest(TestCase):
    """Actions in a meeting which ended while they waited for the structure's
    lock (``end_meeting()`` holds it) are refused"""

    setUp = ProcessingTest.setUp

    def ended_meanwhile(self, url, data=None, *, module=None):
        from unittest import mock

        from governance.meetings import processing
        from governance.meetings.activity import end_meeting

        module = module or processing
        lock_structure = module.lock_structure

        def concurrent():
            end_meeting(Meeting.objects.get(pk=self.meeting.pk))
            lock_structure()

        self.client.force_login(self.bob)
        with (
            self.captureOnCommitCallbacks(execute=True),
            mock.patch.object(module, "lock_structure", concurrent),
        ):
            return self.client.post(url, data or {})

    def test_discard(self):
        """Not withdrawn after its outputs went out: it waits for the next
        meeting (decided 2026-12-13)"""
        response = self.ended_meanwhile(f"/agenda/{self.item.pk}/discard/")
        self.assertEqual(response.status_code, 403)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.IN_MEETING)

    def test_capture(self):
        """No proposal on the ended meeting, missing from its outputs"""
        item = AgendaItem.objects.create(meeting=self.meeting, label="Knives")
        response = self.ended_meanwhile(f"/agenda/{item.pk}/proposal/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(list(Proposal.objects.all()), [self.proposal])

    def test_notes(self):
        """The notes stay as mailed"""
        from governance.meetings import views

        response = self.ended_meanwhile(
            f"/meetings/{self.meeting.pk}/edit/", {"minutes": "Late"}, module=views
        )
        self.assertEqual(response.status_code, 403)
        self.meeting.refresh_from_db()
        self.assertEqual(self.meeting.minutes, "")

    def test_remove(self):
        """An item stays in the outputs"""
        from governance.meetings import views

        item = AgendaItem.objects.create(meeting=self.meeting, label="Knives")
        response = self.ended_meanwhile(f"/agenda/{item.pk}/remove/", module=views)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(AgendaItem.objects.filter(pk=item.pk).exists())

    def test_withdrawn_while_added(self):
        """The proposer doesn't withdraw a waiting proposal put on the running
        agenda while the request waited: the secretary discards it there"""
        from unittest import mock

        from governance.proposals import views

        waiting = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.cook,
            tension="Knives",
            status=Proposal.IN_MEETING,
            created_at=timezone.now(),
        )
        lock_structure = getattr(views, "lock_structure", lambda: None)

        def added_meanwhile():
            Proposal.objects.filter(pk=waiting.pk).update(meeting=self.meeting)
            AgendaItem.objects.create(
                meeting=self.meeting, proposal=waiting, label="Knives"
            )
            lock_structure()

        self.client.force_login(self.eve)
        with mock.patch.object(views, "lock_structure", added_meanwhile, create=True):
            response = self.client.post(f"/proposals/{waiting.pk}/withdraw/")
        self.assertEqual(response.status_code, 403)
        waiting.refresh_from_db()
        self.assertEqual(waiting.status, Proposal.IN_MEETING)

    def test_started_while_removed(self):
        """No meeting starts in a circle removed while the request waited"""
        from unittest import mock

        from governance.meetings import views

        self.meeting.delete()
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        anchor.create_core_roles()
        self.kitchen.circle = anchor
        self.kitchen.save()
        lock_structure = getattr(views, "lock_structure", lambda: None)

        def removed_meanwhile():
            adopt(
                Proposal.objects.create(
                    circle=anchor,
                    proposer=self.ada,
                    tension="Kitchen",
                    created_at=timezone.now(),
                    instructions=[
                        {"op": "remove", "path": f"/roles/{self.kitchen.pk}"}
                    ],
                )
            )
            lock_structure()

        self.client.force_login(self.bob)
        with mock.patch.object(views, "lock_structure", removed_meanwhile):
            response = self.client.post(
                f"/roles/{self.kitchen.pk}/meetings/new/", {"kind": "tactical"}
            )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Meeting.objects.exists())

    def test_active_while_ending_inactive(self):
        """The hourly task doesn't end a meeting which became active while it
        waited for the lock: an adoption then was missing from the outputs,
        never mailed"""
        from unittest import mock

        from governance.meetings import activity

        Meeting.objects.filter(pk=self.meeting.pk).update(
            started_at=timezone.now() - dt.timedelta(hours=5),
            active_at=timezone.now() - dt.timedelta(hours=4),
        )
        lock_structure = activity.lock_structure
        adopted = []

        def active_meanwhile():
            if not adopted:
                adopted.append(True)
                self.client.force_login(self.bob)
                self.client.post(f"/agenda/{self.item.pk}/adopt/")
            lock_structure()

        with mock.patch.object(activity, "lock_structure", active_meanwhile):
            activity.end_inactive_meetings()
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, Proposal.ADOPTED)
        self.assertTrue(Meeting.objects.get(pk=self.meeting.pk).is_running)


class ProposalWithoutProposerTest(TestCase):
    def test_others_proposals_without_proposer(self):
        """Proposals imported from GlassFrog may have no proposer: the
        meeting's list of others' proposals doesn't say "None" """
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Assignment.objects.create(
            role=kitchen.roles.get(core_role="secretary"), user=bob
        )
        meeting = Meeting.objects.create(
            circle=kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=bob,
        )
        Proposal.objects.create(
            circle=kitchen,
            tension="Imported tension",
            status=Proposal.IN_MEETING,
            created_at=timezone.now(),
        )
        self.client.force_login(bob)
        response = self.client.get(meeting.get_absolute_url())
        self.assertContains(response, "Imported tension (waiting for a meeting)")


class DryRunsTest(TestCase):
    def test_once_per_update(self):
        """Every viewer's update of the meeting page tries the current
        proposal once, for its problems and consequences, for the secretary
        amending it and for the attendees"""
        from unittest import mock

        from governance.proposals.instructions import Applier

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Assignment.objects.create(
            role=kitchen.roles.get(core_role="secretary"), user=ada
        )
        Assignment.objects.create(
            role=Role.objects.create(name="Cook", circle=kitchen), user=bob
        )
        meeting = Meeting.objects.create(
            circle=kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=ada,
            step="agenda",
        )
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Bread",
            status=Proposal.IN_MEETING,
            meeting=meeting,
            instructions=[
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Baker"},
            ],
            created_at=timezone.now(),
        )
        meeting.current_item = AgendaItem.objects.create(
            meeting=meeting, proposal=proposal, label="Bread"
        )
        meeting.save()
        for user in [ada, bob]:
            self.client.force_login(user)
            with mock.patch.object(
                Applier, "apply", autospec=True, side_effect=Applier.apply
            ) as apply:
                self.client.get(
                    meeting.get_absolute_url(), headers={"HX-Request": "true"}
                )
            self.assertEqual(apply.call_count, 1, user)
