import datetime as dt

from django.core import mail
from django.test import TestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.meetings.activity import end_meeting
from governance.meetings.models import AgendaItem, Meeting, Tension
from governance.proposals.instructions import adopt, problems
from governance.proposals.models import Proposal
from governance.roles.models import Accountability, Assignment, Policy, Role


class FollowTest(TestCase):
    """Open proposals changing roles or policies moved into another circle
    follow them there when their proposer can propose there (decided
    2026-11-29)"""

    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user("bob@example.com", full_name="Bob")
        self.eve = User.objects.create_user("eve@example.com", full_name="Eve")
        self.kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, async_acceptance_days=2
        )
        self.kitchen.create_core_roles()
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        self.soup = Accountability.objects.create(role=self.cook, text="Soup")
        self.waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        self.bakery = Role.objects.create(
            name="Bakery", is_circle=True, circle=self.kitchen
        )
        self.bakery.create_core_roles()
        self.baker = Role.objects.create(name="Baker", circle=self.bakery)
        self.tea = Policy.objects.create(role=self.kitchen, title="Tea", body="Hot")
        Assignment.objects.create(role=self.waiter, user=self.ada)
        Assignment.objects.create(role=self.baker, user=self.ada)
        Assignment.objects.create(role=self.cook, user=self.bob)
        Assignment.objects.create(role=self.waiter, user=self.eve)

    def proposal(self, proposer=None, *, policy=False, **kwargs):
        instructions = [
            {"op": "test", "path": f"/roles/{self.cook.pk}"},
            {
                "op": "replace",
                "path": f"/roles/{self.cook.pk}/accountabilities/{self.soup.pk}/description",
                "original_value": "Soup",
                "value": "Soup and stew",
            },
        ]
        if policy:
            instructions += [
                {"op": "test", "path": f"/policies/{self.tea.pk}"},
                {
                    "op": "replace",
                    "path": f"/policies/{self.tea.pk}/body",
                    "original_value": "Hot",
                    "value": "Very hot",
                },
            ]
        proposer = proposer or self.ada
        return Proposal.objects.create(
            circle=self.kitchen,
            proposer=proposer,
            role=self.cook if proposer == self.bob else self.waiter,
            tension=kwargs.pop("tension", "Stew"),
            created_at=timezone.now(),
            instructions=instructions,
            names={f"roles/{self.cook.pk}": "Cook"},
            **kwargs,
        )

    def move_cook(self):
        with self.captureOnCommitCallbacks(execute=True):
            adopt(
                Proposal.objects.create(
                    circle=self.kitchen,
                    proposer=self.bob,
                    role=self.cook,
                    tension="Bread",
                    status=Proposal.PUBLISHED,
                    created_at=timezone.now(),
                    instructions=[
                        {
                            "op": "move",
                            "path": f"/roles/{self.bakery.pk}/supporting_circle/roles/{self.cook.pk}",
                            "from": f"/roles/{self.cook.pk}",
                        }
                    ],
                )
            )

    def test_request_taken_back_while_following(self):
        """A member of the old circle doesn't take back a request for a
        meeting once the proposal followed its roles meanwhile: refused like
        afterwards (decided 2026-12-14)"""
        from unittest import mock

        from governance.proposals import process
        from governance.proposals.models import Response

        proposal = process.publish(self.proposal(self.bob))
        process.respond(proposal, self.eve, Response.MEETING)
        respond = process.respond

        def moved_meanwhile(*args, **kwargs):
            # Adopted while the request waited for the lock
            self.move_cook()
            return respond(*args, **kwargs)

        self.client.force_login(self.eve)
        with mock.patch.object(process, "respond", moved_meanwhile):
            self.client.post(
                f"/proposals/{proposal.pk}/respond/", {"kind": Response.CONSENT}
            )
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.status, proposal.circle), (Proposal.IN_MEETING, self.bakery)
        )

    def test_drafted_while_circle_removed(self):
        """No draft is created in a circle removed while the request waited,
        from the page or the API"""
        from unittest import mock

        from governance.proposals import api, drafting

        self.client.force_login(self.ada)
        for module in [drafting, api]:
            bakery = Role.objects.create(
                name=f"Bakery {module.__name__}", is_circle=True, circle=self.kitchen
            )
            bakery.create_core_roles()
            baker = Role.objects.create(name="Baker", circle=bakery)
            Assignment.objects.create(role=baker, user=self.ada)
            lock_structure = module.lock_structure

            def removed_meanwhile(bakery=bakery, lock_structure=lock_structure):
                if Role.objects.get(pk=bakery.pk).archived_on is None:
                    adopt(
                        Proposal.objects.create(
                            circle=self.kitchen,
                            proposer=self.bob,
                            tension="Bakery",
                            created_at=timezone.now(),
                            instructions=[
                                {"op": "remove", "path": f"/roles/{bakery.pk}"}
                            ],
                        )
                    )
                lock_structure()

            with mock.patch.object(module, "lock_structure", removed_meanwhile):
                if module is api:
                    response = self.client.post(
                        "/api/proposals/",
                        {
                            "circle_id": bakery.pk,
                            "role_id": baker.pk,
                            "tension": "Bread",
                            "instructions": [],
                        },
                        content_type="application/json",
                    )
                else:
                    response = self.client.post(
                        f"/roles/{bakery.pk}/proposals/new/",
                        {"role": baker.pk, "tension": "Bread"},
                    )
            self.assertEqual(response.status_code, 404)
            self.assertFalse(Proposal.objects.filter(circle=bakery).exists())

    def test_follow(self):
        draft = self.proposal(tension="Draft")
        published = self.proposal(
            tension="Published",
            status=Proposal.PUBLISHED,
            published_at=timezone.now(),
            deadline=timezone.now() + dt.timedelta(days=2),
        )
        waiting = self.proposal(
            tension="Waiting",
            status=Proposal.IN_MEETING,
            waiting_since=timezone.now() - dt.timedelta(days=89),
        )
        mixed = self.proposal(tension="Mixed", policy=True)
        eves = self.proposal(self.eve, tension="Eve's")
        sam = User.objects.create_user("sam@example.com", full_name="Sam")
        Assignment.objects.create(
            role=self.bakery.roles.get(core_role="secretary"), user=sam
        )
        mail.outbox.clear()
        self.move_cook()
        for proposal in [draft, published, waiting, mixed, eves]:
            proposal.refresh_from_db()

        # Into Bakery, nothing to conflict with; Waiter stayed in Kitchen:
        # Ada chooses her role in Bakery when publishing, one waiting for
        # the meeting comes from her role there
        for proposal, status, role in [
            (draft, Proposal.DRAFT, None),
            (published, Proposal.DRAFT, None),  # Bakery's members start over
            (waiting, Proposal.IN_MEETING, self.baker),  # Bakery's next meeting
        ]:
            with self.subTest(proposal=proposal):
                self.assertEqual(
                    (proposal.circle, proposal.role, proposal.status),
                    (self.bakery, role, status),
                )
                self.assertFalse(proposal.conflicting)
                self.assertEqual(problems(proposal), [])
        self.assertIsNone(published.deadline)
        # The new circle gets three months for it (decided 2026-12-09)
        self.assertGreater(
            waiting.waiting_since, timezone.now() - dt.timedelta(minutes=1)
        )
        # Its own role moved along: it stays
        bobs = self.proposal(self.bob, tension="Bob's")
        Role.objects.filter(pk=self.cook.pk).update(circle=self.kitchen)
        self.move_cook()
        bobs.refresh_from_db()
        self.assertEqual((bobs.circle, bobs.role), (self.bakery, self.cook))
        # Kitchen's members learn where the ones they knew went, not drafts
        subjects = {m.subject for m in mail.outbox}
        self.assertIn("Moved to Bakery: Published", subjects)
        self.assertIn("Moved to Bakery: Waiting", subjects)
        self.assertFalse([s for s in subjects if "Draft" in s])
        # Bakery's Secretary learns that one waits for Bakery's meeting
        self.assertEqual(
            {
                m.subject
                for m in mail.outbox
                if m.to == ["sam@example.com"] and m.subject.startswith("Moved")
            },
            {"Moved to Bakery: Waiting"},
        )

        # Also changing what stays, or without a role in Bakery: a conflict
        # in Kitchen, the changes of Cook still open to drop them
        for proposal in [mixed, eves]:
            with self.subTest(proposal=proposal):
                self.assertEqual(proposal.circle, self.kitchen)
                self.assertTrue(proposal.conflicting)
        self.client.force_login(self.ada)
        url = f"/proposals/{mixed.pk}/roles/{self.cook.pk}/"
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(f"/proposals/{mixed.pk}/roles/{self.cook.pk}/undo/")
        mixed.refresh_from_db()
        self.assertEqual(problems(mixed), [])

    def test_on_a_running_agenda(self):
        """On the agenda of a running meeting it stays there (a conflict the
        secretary sees), removed from the agenda it follows"""
        meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=self.bob,
        )
        proposal = self.proposal(status=Proposal.IN_MEETING, meeting=meeting)
        item = AgendaItem.objects.create(
            meeting=meeting,
            proposal=proposal,
            label="Stew",
            proposal_status=Proposal.IN_MEETING,
        )
        self.move_cook()
        proposal.refresh_from_db()
        self.assertEqual((proposal.circle, proposal.conflicting), (self.kitchen, True))
        self.client.force_login(self.bob)
        self.client.post(f"/agenda/{item.pk}/remove/")
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.circle, proposal.status, proposal.conflicting),
            (self.bakery, Proposal.IN_MEETING, False),
        )

    def test_left_on_the_agenda(self):
        """Left unprocessed when its meeting ends, it follows like removed"""
        meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=self.bob,
        )
        proposal = self.proposal(status=Proposal.IN_MEETING, meeting=meeting)
        AgendaItem.objects.create(
            meeting=meeting,
            proposal=proposal,
            label="Stew",
            proposal_status=Proposal.IN_MEETING,
        )
        self.move_cook()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            end_meeting(meeting)
        proposal.refresh_from_db()
        # Waiting for the bakery's meeting, not pointing to the kitchen's
        self.assertEqual(
            (proposal.circle, proposal.status, proposal.conflicting, proposal.meeting),
            (self.bakery, Proposal.IN_MEETING, False, None),
        )
        self.assertIn("Stew", " ".join(m.subject for m in mail.outbox))

    def move_baker_out(self):
        with self.captureOnCommitCallbacks(execute=True):
            adopt(
                Proposal.objects.create(
                    circle=self.kitchen,
                    proposer=self.bob,
                    role=self.cook,
                    tension="Bread",
                    status=Proposal.PUBLISHED,
                    created_at=timezone.now(),
                    instructions=[
                        {
                            "op": "move",
                            "path": f"/roles/{self.baker.pk}",
                            "from": f"/circles/{self.bakery.pk}/roles/{self.baker.pk}",
                        }
                    ],
                )
            )

    def baker_proposal(self, proposer, role, **kwargs):
        return Proposal.objects.create(
            circle=self.bakery,
            proposer=proposer,
            role=role,
            tension=kwargs.pop("tension", "Bread"),
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{self.baker.pk}/purpose",
                    "original_value": "",
                    "value": "Bread",
                }
            ],
            **kwargs,
        )

    def test_last_role_moved_out_mail(self):
        """Those who knew a published proposal in a circle which turns back
        into a role learn where it went"""
        sam = User.objects.create_user("sam@example.com", full_name="Sam")
        Assignment.objects.create(
            role=self.bakery.roles.get(core_role="secretary"), user=sam
        )
        self.baker_proposal(
            self.ada,
            self.baker,
            status=Proposal.PUBLISHED,
            published_at=timezone.now(),
        )
        self.move_baker_out()
        self.assertEqual(
            {
                message.to[0]
                for message in mail.outbox
                if message.subject.startswith("Moved to Kitchen")
            },
            {"ada@example.com", "sam@example.com"},
        )

    def test_last_role_moved_out(self):
        """The circle's last role moved out: its proposals follow it before
        the circle turns back into a role, those whose proposer can't
        propose there are withdrawn with the circle"""
        sam = User.objects.create_user("sam@example.com", full_name="Sam")
        secretary = self.bakery.roles.get(core_role="secretary")
        Assignment.objects.create(role=secretary, user=sam)
        adas = self.baker_proposal(self.ada, self.baker, tension="Ada's")
        sams = self.baker_proposal(sam, secretary, tension="Sam's")
        self.move_baker_out()
        self.bakery.refresh_from_db()
        self.assertFalse(self.bakery.is_circle)
        adas.refresh_from_db()
        sams.refresh_from_db()
        self.assertEqual(
            (adas.circle, adas.status, adas.closed_with_circle),
            (self.kitchen, Proposal.DRAFT, False),
        )
        self.assertEqual(
            (sams.circle, sams.status, sams.closed_with_circle),
            (self.bakery, Proposal.WITHDRAWN, True),
        )

    def test_last_role_moved_out_while_its_meeting_runs(self):
        """Left on the agenda of the circle's meeting, which turns it back
        into a role when it ends, it follows the role first"""
        meeting = Meeting.objects.create(
            circle=self.bakery,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=self.ada,
        )
        proposal = self.baker_proposal(
            self.ada, self.baker, status=Proposal.IN_MEETING, meeting=meeting
        )
        AgendaItem.objects.create(
            meeting=meeting,
            proposal=proposal,
            label="Bread",
            proposal_status=Proposal.IN_MEETING,
        )
        self.move_baker_out()
        with self.captureOnCommitCallbacks(execute=True):
            end_meeting(meeting)
        self.bakery.refresh_from_db()
        self.assertFalse(self.bakery.is_circle)
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.circle, proposal.status, proposal.closed_with_circle),
            (self.kitchen, Proposal.IN_MEETING, False),
        )

    def test_tension_follows(self):
        """The tension a draft was made from follows it: deleted, the draft
        leaves it in the inbox of the circle it's in now"""
        draft = self.proposal()
        tension = Tension.objects.create(
            circle=self.kitchen, owner=self.ada, title="Stew", proposal=draft
        )
        self.move_cook()
        tension.refresh_from_db()
        self.assertEqual(tension.circle, self.bakery)
        self.client.force_login(self.ada)
        self.client.post(f"/proposals/{draft.pk}/delete/")
        self.assertEqual(list(Tension.objects.open()), [tension])
        tension.refresh_from_db()
        self.assertEqual(tension.circle, self.bakery)

    def test_mentions_follow(self):
        """A proposal following its role mentions the new circle's core roles
        where it mentioned the old one's, like the role's texts: else it
        conflicts with them"""
        old, new = (
            circle.roles.get(core_role="facilitator")
            for circle in [self.kitchen, self.bakery]
        )
        self.soup.text = f"Soup for @[Facilitator](role:{old.pk})"
        self.soup.save()
        proposal = self.proposal()
        proposal.instructions[1] |= {
            "original_value": self.soup.text,
            "value": f"Stew for @[Facilitator](role:{old.pk})",
        }
        proposal.save()
        self.move_cook()
        proposal.refresh_from_db()
        self.assertEqual(proposal.circle, self.bakery)
        self.assertEqual(problems(proposal), [])
        self.assertEqual(
            proposal.instructions[1]["value"], f"Stew for @[Facilitator](role:{new.pk})"
        )

    def test_mentions_follow_out_of_a_circle_turning_back(self):
        """Its last role moved out, the circle turns back into a role: a
        proposal following the role mentions the new circle's core roles like
        the role's texts, else it conflicts with them"""
        old, new = (
            circle.roles.get(core_role="facilitator")
            for circle in [self.bakery, self.kitchen]
        )
        bread = Accountability.objects.create(
            role=self.baker, text=f"Bread for @[Facilitator](role:{old.pk})"
        )
        proposal = self.baker_proposal(self.ada, self.baker)
        proposal.instructions[0] = {
            "op": "replace",
            "path": f"/roles/{self.baker.pk}/accountabilities/{bread.pk}/description",
            "original_value": bread.text,
            "value": f"Cake for @[Facilitator](role:{old.pk})",
        }
        proposal.save()
        self.move_baker_out()
        bread.refresh_from_db()
        proposal.refresh_from_db()
        self.assertEqual(bread.text, f"Bread for @[Facilitator](role:{new.pk})")
        self.assertEqual(proposal.circle, self.kitchen)
        self.assertEqual(problems(proposal), [])

    def test_mentions_follow_out_of_a_circle_removed(self):
        """Roles moved out of a circle the proposal removes (the form removing
        a circle) mention the new circle's core roles"""
        old, new = (
            circle.roles.get(core_role="facilitator")
            for circle in [self.bakery, self.kitchen]
        )
        self.baker.purpose = f"Bread for @[Facilitator](role:{old.pk})"
        self.baker.save()
        adopt(
            Proposal.objects.create(
                circle=self.kitchen,
                proposer=self.bob,
                role=self.cook,
                tension="Bread",
                status=Proposal.PUBLISHED,
                created_at=timezone.now(),
                instructions=[
                    {
                        "op": "move",
                        "path": f"/roles/{self.baker.pk}",
                        "from": f"/circles/{self.bakery.pk}/roles/{self.baker.pk}",
                    },
                    {"op": "remove", "path": f"/roles/{self.bakery.pk}"},
                ],
            )
        )
        self.baker.refresh_from_db()
        self.assertEqual(self.baker.circle, self.kitchen)
        self.assertEqual(self.baker.purpose, f"Bread for @[Facilitator](role:{new.pk})")
