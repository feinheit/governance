from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from governance.accounts.models import User
from governance.meetings.access import can_take_over
from governance.meetings.models import Meeting
from governance.roles.domain_policies import can_change_domain_policies
from governance.roles.models import Assignment, Domain, Role
from governance.roles.permissions import (
    ALLOWED,
    AS_ADMIN,
    AS_SECRETARY,
    NOT_ALLOWED,
    can_assign,
    can_change_settings,
    can_end_assignment,
    can_lead,
    can_start_meeting,
    circle_leads,
    is_member,
    proposer_roles,
    role_leads,
)


class CircleLeadsTest(TestCase):
    def test_unfilled_circle_lead(self):
        """While nobody leads a circle, the super-circle's Circle Leads do,
        all of them (1.4.2: they lead the unfilled role, so its circle)"""
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        anchor.create_core_roles()
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        kitchen_lead = kitchen.roles.get(core_role="lead")
        Assignment.objects.create(role=kitchen_lead, user=ada)
        Assignment.objects.create(role=kitchen_lead, user=bob)

        # Two levels down, nobody leads the bakery: the kitchen's leads do
        self.assertEqual(set(circle_leads(bakery)), {ada, bob})
        self.assertTrue(can_lead(bob, bakery))
        self.assertTrue(can_assign(bob, baker))
        self.assertTrue(is_member(bob, bakery))
        self.assertIn(baker, proposer_roles(bob, bakery))
        self.assertFalse(can_lead(eve, bakery))
        # Pages show who covers unfilled roles
        self.client.force_login(eve)
        response = self.client.get(baker.get_absolute_url())
        self.assertContains(response, "As Circle Lead", count=2)
        self.assertContains(response, ada.get_absolute_url())
        self.assertContains(response, bob.get_absolute_url())
        response = self.client.get(
            bakery.roles.get(core_role="lead").get_absolute_url()
        )
        self.assertContains(response, "As Circle Lead", count=2)
        self.assertContains(response, bob.get_absolute_url())
        self.assertContains(
            self.client.get(bakery.get_absolute_url()), "As Circle Lead"
        )

        # Once somebody leads the bakery, they do
        Assignment.objects.create(role=bakery.roles.get(core_role="lead"), user=eve)
        self.assertEqual(set(circle_leads(bakery)), {eve})
        self.assertFalse(can_lead(bob, bakery))
        self.assertTrue(can_lead(eve, bakery))
        # The anchor circle has no Circle Leads unless assigned (1.4)
        self.assertEqual(list(circle_leads(anchor)), [])


class SubCircleWithoutLeadTest(TestCase):
    def test_rep_and_leads_from_above(self):
        """A sub-circle with a Circle Rep but without Circle Lead: its role
        in the super-circle is the Rep's and the Circle Leads' leading it
        from above (1.4.2), e.g. invited to an ad hoc tactical meeting"""
        from governance.meetings.views import invitees

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Assignment.objects.create(role=kitchen.roles.get(core_role="lead"), user=ada)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        self.assertEqual(set(role_leads(bakery)), {ada})
        Assignment.objects.create(role=bakery.roles.get(core_role="rep"), user=bob)
        Assignment.objects.create(role=bakery, user=bob)  # sync_circle_role_leads()
        self.assertEqual(set(role_leads(bakery)), {ada, bob})
        self.assertEqual({user for user, _roles in invitees([bakery])}, {ada, bob})


class UnfilledSecretaryTest(TestCase):
    def test_the_other_elected_role_first(self):
        """An unfilled Secretary or Facilitator: the other one fills it,
        else the Circle Leads (5.3.6), on the pages too; the circle's
        settings are theirs"""
        from governance.roles.permissions import held_as_circle_lead

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Assignment.objects.create(role=kitchen.roles.get(core_role="lead"), user=ada)
        secretary = kitchen.roles.get(core_role="secretary")
        facilitator = kitchen.roles.get(core_role="facilitator")
        cook = Role.objects.create(name="Cook", circle=kitchen)

        # Nobody elected: the Circle Lead
        self.assertEqual(list(role_leads(secretary)), [ada])
        self.assertTrue(can_change_settings(ada, cook))
        self.assertIn(secretary, held_as_circle_lead(ada))
        self.assertIn(secretary, proposer_roles(ada, kitchen))

        Assignment.objects.create(role=facilitator, user=bob)
        self.assertEqual(list(role_leads(secretary)), [bob])
        self.assertTrue(can_change_settings(bob, cook))
        self.assertFalse(can_change_settings(ada, cook))
        self.assertNotIn(secretary, held_as_circle_lead(ada))
        self.assertIn(secretary, held_as_circle_lead(bob))
        self.assertIn(cook, held_as_circle_lead(ada))
        # Proposing from it and its rights are the Facilitator's too
        self.assertEqual(list(proposer_roles(bob, kitchen)), [facilitator, secretary])
        self.assertNotIn(secretary, proposer_roles(ada, kitchen))
        self.assertIn(cook, proposer_roles(ada, kitchen))
        self.assertEqual(can_lead(bob, kitchen), AS_SECRETARY)
        self.client.force_login(ada)
        response = self.client.get(secretary.get_absolute_url())
        self.assertContains(response, "As Facilitator")
        self.assertNotContains(response, "As Circle Lead")
        response = self.client.get(bob.get_absolute_url())
        self.assertContains(response, "As Facilitator")


class ArchivedTest(TestCase):
    def test_nobody_leads_archived_circles_and_roles(self):
        """Archived circles and roles have no Role Leads (archiving ends their
        assignments), and nobody from above fills them in"""
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        anchor.create_core_roles()
        Assignment.objects.create(role=anchor.roles.get(core_role="lead"), user=ada)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        self.assertEqual(list(circle_leads(kitchen)), [ada])
        Role.objects.filter(pk__in=[kitchen.pk, cook.pk]).update(
            archived_on=timezone.localdate()
        )
        kitchen.refresh_from_db()
        cook.refresh_from_db()
        self.assertEqual(list(circle_leads(kitchen)), [])
        self.assertEqual(list(role_leads(cook)), [])
        self.assertFalse(is_member(ada, kitchen))
        self.client.force_login(ada)
        self.assertNotContains(
            self.client.get(cook.get_absolute_url()), "As Circle Lead"
        )


class ElevatedRightsTest(TestCase):
    """The checks say why somebody may do something; doing what the
    constitution leaves to others, as admin or as Secretary standing in
    for the Circle Leads, is marked on the buttons and explained in the
    forms"""

    def setUp(self):
        self.lead = User.objects.create_user("lead@example.com", full_name="Lea")
        self.secretary = User.objects.create_user("sec@example.com", full_name="Sec")
        self.admin = User.objects.create_user(
            "admin@example.com", full_name="Adi", is_admin=True
        )
        self.anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        self.anchor.create_core_roles()
        self.kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, circle=self.anchor
        )
        self.kitchen.create_core_roles()
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        Domain.objects.create(role=self.cook, text="The stove")
        Assignment.objects.create(
            role=self.kitchen.roles.get(core_role="lead"), user=self.lead
        )
        Assignment.objects.create(
            role=self.kitchen.roles.get(core_role="secretary"), user=self.secretary
        )
        self.assignment = Assignment.objects.create(role=self.cook, user=self.lead)

    def test_rights(self):
        self.assertEqual(can_lead(self.lead, self.kitchen), ALLOWED)
        self.assertEqual(can_lead(self.secretary, self.kitchen), AS_SECRETARY)
        self.assertEqual(can_lead(self.admin, self.kitchen), AS_ADMIN)
        self.assertEqual(can_assign(self.secretary, self.cook), AS_SECRETARY)
        self.assertEqual(can_change_settings(self.secretary, self.cook), ALLOWED)
        self.assertEqual(can_change_settings(self.admin, self.cook), AS_ADMIN)
        self.assertEqual(can_change_settings(self.lead, self.cook), NOT_ALLOWED)
        self.assertEqual(can_change_domain_policies(self.lead, self.cook), ALLOWED)
        self.assertEqual(can_change_domain_policies(self.admin, self.cook), AS_ADMIN)
        self.assertEqual(can_start_meeting(self.lead, self.kitchen), ALLOWED)
        self.assertEqual(can_start_meeting(self.admin, self.kitchen), AS_ADMIN)
        # Nobody leads the anchor circle: only admins (and its Secretary)
        # end its assignments
        facilitator = self.anchor.roles.get(core_role="facilitator")
        Assignment.objects.create(role=facilitator, user=self.admin)
        Assignment.objects.create(
            role=self.anchor.roles.get(core_role="secretary"), user=self.secretary
        )
        self.assertEqual(can_end_assignment(self.admin, facilitator), AS_ADMIN)
        self.assertEqual(can_end_assignment(self.lead, facilitator), NOT_ALLOWED)

    def test_pages(self):
        end_url = reverse("assignment_end", kwargs={"pk": self.assignment.pk})
        self.client.force_login(self.lead)
        response = self.client.get(self.cook.get_absolute_url())
        self.assertContains(response, "btn-destructive")  # Remove
        self.assertNotContains(response, "btn-elevated")
        self.assertNotContains(self.client.get(end_url), "alert-warning")

        self.client.force_login(self.secretary)
        response = self.client.get(self.cook.get_absolute_url())
        self.assertContains(
            response, 'title="As Secretary, standing in for the Circle Leads"'
        )
        self.assertContains(
            self.client.get(end_url),
            "You can do this as Secretary, standing in for the Circle Leads",
        )

        self.client.force_login(self.admin)
        response = self.client.get(self.cook.get_absolute_url())
        self.assertContains(response, 'btn-elevated" title="As admin"')
        self.assertContains(self.client.get(end_url), "You can do this as an admin")
        self.assertContains(
            self.client.get(reverse("role_strategy", kwargs={"pk": self.kitchen.pk})),
            "You can do this as an admin",
        )
        self.assertContains(
            self.client.get(reverse("meeting_create", kwargs={"pk": self.kitchen.pk})),
            "You can do this as an admin",
        )
        meeting = Meeting.objects.create(
            circle=self.kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        self.assertEqual(can_take_over(self.admin, meeting), AS_ADMIN)
        response = self.client.get(meeting.get_absolute_url())
        self.assertContains(response, "You take part in this meeting as an admin")
        self.assertContains(response, 'btn-elevated" title="As admin"')  # Take over


class NobodyLeadsTest(TestCase):
    def test_without_circle_leads(self):
        """Nobody holds the anchor circle's Circle Lead nor any other core
        role (e.g. right after setting up the tool): the pages, meetings,
        proposals, mails and tasks work without anybody to stand in"""
        from django.core import mail
        from django.core.management import call_command

        from governance.proposals.models import Proposal
        from governance.proposals.process import publish

        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        admin = User.objects.create_user("max@example.com", is_admin=True)
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        anchor.create_core_roles()
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        waiter = Role.objects.create(name="Waiter", circle=kitchen)
        Assignment.objects.create(role=cook, user=eve)
        self.assertEqual(list(circle_leads(anchor)), [])
        self.assertEqual(list(circle_leads(kitchen)), [])
        self.assertEqual(list(role_leads(waiter)), [])

        urls = [
            "/",
            "/organization/",
            "/circles/",
            "/people/",
            "/people/addresses/",
            "/history/",
            "/proposals/",
            "/export/governance.md",
            "/api/circles/",
            "/api/export/",
        ]
        for role in [anchor, kitchen, cook, waiter]:
            urls += [
                role.get_absolute_url(),
                f"/roles/{role.pk}/context/",
                f"/api/roles/{role.pk}/",
                f"/api/roles/{role.pk}/context/",
            ]
        urls += [f"/roles/{circle.pk}/members/" for circle in [anchor, kitchen]]
        urls += [f"/roles/{circle.pk}/meetings/" for circle in [anchor, kitchen]]
        for user in [eve, admin]:
            self.client.force_login(user)
            for url in urls:
                with self.subTest(user=user, url=url):
                    self.assertIn(self.client.get(url).status_code, {200, 302})

        # A meeting with its due elections, which nobody owns
        self.client.force_login(eve)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/roles/{kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        self.assertEqual(
            list(meeting.agenda_items.values_list("label", "owner")),
            [("Election: Facilitator", None), ("Election: Secretary", None)],
        )
        self.assertEqual(self.client.get(meeting.get_absolute_url()).status_code, 200)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/meetings/{meeting.pk}/end/")

        # An async proposal, and the tasks with their reminders
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=eve,
            role=cook,
            tension="Better name",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{waiter.pk}/name",
                    "original_value": "Waiter",
                    "value": "Server",
                }
            ],
            names={f"roles/{waiter.pk}": "Waiter"},
        )
        with self.captureOnCommitCallbacks(execute=True):
            publish(proposal)
        self.assertEqual(self.client.get(proposal.get_absolute_url()).status_code, 200)
        with self.captureOnCommitCallbacks(execute=True):
            call_command("fairy_tasks")
            call_command("hourly_tasks")
        # Mails only to people, none to nobody
        self.assertTrue(mail.outbox)
        self.assertTrue(all(message.to == [eve.email] for message in mail.outbox))
