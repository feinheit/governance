import datetime as dt
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.meetings.models import Election, Meeting
from governance.roles.models import Assignment, Domain, Policy, Role


class LockingTest(TestCase):
    """Assignments, domain policies and elections wait for adoptions running
    at the same moment (``lock_structure()``) and check against their result:
    the fake lock archives the role like a proposal adopted meanwhile"""

    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        self.kitchen.create_core_roles()
        Assignment.objects.create(
            role=self.kitchen.roles.get(core_role="lead"), user=self.ada
        )
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        self.client.force_login(self.ada)

    def adopted_meanwhile(self, role):
        def archive():
            Role.objects.filter(pk=role.pk).update(archived_on=timezone.localdate())

        return mock.patch("governance.locking.lock_structure", side_effect=archive)

    def test_assignment(self):
        with self.adopted_meanwhile(self.cook):
            response = self.client.post(
                f"/roles/{self.cook.pk}/assignments/", {"user": self.ada.pk}
            )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Assignment.objects.filter(role=self.cook).exists())

    def test_domain_policy(self):
        domain = Domain.objects.create(role=self.cook, text="The stove")
        with self.adopted_meanwhile(self.cook):
            response = self.client.post(
                f"/roles/{self.cook.pk}/domain-policies/new/",
                {"title": "Off at night", "body": "", "domain": domain.pk},
            )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Policy.objects.exists())

    def test_election(self):
        facilitator = self.kitchen.roles.get(core_role="facilitator")
        meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.GOVERNANCE,
            secretary=self.ada,
            started_at=timezone.now(),
        )
        meeting.attendees.add(self.ada)
        with self.adopted_meanwhile(facilitator):
            response = self.client.post(
                f"/meetings/{meeting.pk}/elections/",
                {
                    "role": facilitator.pk,
                    "user": self.ada.pk,
                    "term_ends_on": timezone.localdate() + dt.timedelta(days=30),
                },
            )
        self.assertRedirects(response, meeting.get_absolute_url())
        self.assertFalse(Election.objects.exists())


class ProposalLockingTest(TestCase):
    """Publishing and saving proposals wait for adoptions running at the
    same moment too: their checks see the result (a conflict isn't missed
    between the two)"""

    setUp = LockingTest.setUp
    adopted_meanwhile = LockingTest.adopted_meanwhile

    def test_publish(self):
        from governance.proposals.instructions import ProposalError
        from governance.proposals.models import Proposal
        from governance.proposals.process import publish

        Assignment.objects.create(role=self.cook, user=self.ada)
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            role=self.cook,
            tension="Name",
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
        waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        Assignment.objects.create(role=waiter, user=self.ada)
        proposal.role = waiter
        proposal.save()
        with self.adopted_meanwhile(self.cook), self.assertRaises(ProposalError):
            publish(proposal)

    def test_save(self):
        from governance.proposals.models import Proposal

        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Name",
            created_at=timezone.now(),
        )
        proposal.instructions = [
            {
                "op": "replace",
                "path": f"/roles/{self.cook.pk}/name",
                "original_value": "Cook",
                "value": "Chef",
            }
        ]
        with self.adopted_meanwhile(self.cook):
            proposal.save()
        self.assertTrue(proposal.had_problems)


class OrderLockingTest(TestCase):
    """Ordering accountabilities waits for adoptions running at the same
    moment too: one removing an accountability isn't a server error"""

    setUp = LockingTest.setUp

    def test_order(self):
        from governance.roles.models import Accountability

        first, second = (
            Accountability.objects.create(role=self.cook, text=text, position=i)
            for i, text in enumerate(["Soup", "Bread"])
        )
        with mock.patch(
            "governance.locking.lock_structure",
            side_effect=lambda: Accountability.objects.filter(pk=first.pk).delete(),
        ):
            response = self.client.post(
                f"/roles/{self.cook.pk}/accountabilities/order/",
                {"ids": [second.order_key, first.order_key]},
            )
        self.assertRedirects(
            response, self.cook.get_absolute_url(), fetch_redirect_response=False
        )
        self.assertEqual(
            list(self.cook.accountabilities.values_list("text", flat=True)), ["Bread"]
        )
