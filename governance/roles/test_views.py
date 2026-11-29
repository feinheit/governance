import datetime as dt

from django.test import TestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.proposals.models import Proposal
from governance.roles.models import (
    Accountability,
    Assignment,
    ChecklistItem,
    Domain,
    Metric,
    Policy,
    Role,
)
from governance.roles.permissions import proposer_roles


class ViewsTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada@example.com", full_name="Ada Example")
        self.client.force_login(self.user)

    def test_start(self):
        """The start page is the own page, the organization a link away"""
        self.assertRedirects(self.client.get("/"), self.user.get_absolute_url())
        response = self.client.get("/organization/")
        self.assertContains(response, "There is no anchor circle yet.")
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        self.assertRedirects(
            self.client.get("/organization/"), anchor.get_absolute_url()
        )

    def test_person_shows_circles(self):
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        cook = Role.objects.create(name="Cook", circle=anchor)
        Assignment.objects.create(role=kitchen, user=self.user)
        Assignment.objects.create(role=cook, user=self.user)

        response = self.client.get(self.user.get_absolute_url())
        # The Kitchen, not the Cook
        self.assertContains(
            response,
            '<span class="badge wb-tone-circle">Circle</span>',
            count=1,
            html=True,
        )

    def test_person_shows_roles_held_as_circle_lead(self):
        """The Circle Leads fill the roles without anybody assigned (1.4.2),
        their pages list them too; not the Circle Rep, nor roles of others"""
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        Assignment.objects.create(
            role=kitchen.roles.get(core_role="lead"), user=self.user
        )
        Role.objects.create(name="Cook", circle=kitchen)
        dishes = Role.objects.create(name="Dishwasher", circle=kitchen)
        other = User.objects.create_user("bob@example.com", full_name="Bob Example")
        Assignment.objects.create(role=dishes, user=other)
        # A sub-circle without Circle Lead: its roles are the Kitchen's
        # Circle Leads' too
        pantry = Role.objects.create(name="Pantry", is_circle=True, circle=kitchen)
        pantry.create_core_roles()
        Role.objects.create(name="Shelf Keeper", circle=pantry)
        # Recursively
        cellar = Role.objects.create(name="Cellar", is_circle=True, circle=pantry)
        cellar.create_core_roles()
        Role.objects.create(name="Wine Keeper", circle=cellar)

        response = self.client.get(self.user.get_absolute_url())
        self.assertContains(response, "Cook")
        self.assertContains(response, "Shelf Keeper")
        self.assertContains(response, "Wine Keeper")
        self.assertNotContains(response, "Dishwasher")
        self.assertNotContains(response, "Circle Rep")
        self.assertContains(response, "As Circle Lead")
        self.assertNotContains(
            self.client.get(other.get_absolute_url()), "As Circle Lead"
        )

    def test_person_orders_roles_like_the_circle(self):
        """Roles held as Circle Lead aren't last, the circle's order counts"""
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        Assignment.objects.create(
            role=kitchen.roles.get(core_role="lead"), user=self.user
        )
        Role.objects.create(name="Baker", circle=kitchen, position=10)
        cook = Role.objects.create(name="Cook", circle=kitchen, position=20)
        Assignment.objects.create(role=cook, user=self.user)

        page = self.client.get(self.user.get_absolute_url()).content.decode()
        names = ["Circle Lead</a>", "Facilitator</a>", "Baker</a>", "Cook</a>"]
        indexes = [page.index(name) for name in names]
        self.assertEqual(indexes, sorted(indexes))

    def test_one_link_for_tactical_meetings(self):
        """Ad-hoc tactical meetings aren't tied to a circle or role: the
        user's menu calls them, once on every page"""
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        for role in [anchor, kitchen, cook]:
            with self.subTest(role=role):
                response = self.client.get(role.get_absolute_url())
                self.assertContains(response, 'href="/meetings/tactical/new/"', count=1)
                self.assertContains(response, "Call a tactical meeting", count=1)

    def test_proposals_inside_a_role(self):
        """A role links to the proposals inside it, e.g. from its time as a
        circle"""
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        bakery = Role.objects.create(name="Bakery", circle=anchor)
        url = f"/proposals/?circle={bakery.pk}"
        self.assertNotContains(self.client.get(bakery.get_absolute_url()), url)
        Proposal.objects.create(
            circle=bakery,
            proposer=self.user,
            tension="Bread",
            status=Proposal.ADOPTED,
            created_at=timezone.now(),
        )
        response = self.client.get(bakery.get_absolute_url())
        self.assertContains(response, url)
        self.assertContains(response, "All proposals inside this role")

    def test_person_earlier_roles_show_more(self):
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        for day in range(1, 9):
            Assignment.objects.create(
                role=Role.objects.create(name=f"Role {day}", circle=anchor),
                user=self.user,
                ends_on=dt.date(2026, 1, day),
            )

        response = self.client.get(self.user.get_absolute_url())
        # The latest five, the other three on request (in the page: only
        # the CSS hides them, and only with JavaScript)
        self.assertContains(response, "Show 3 more")
        self.assertContains(response, "wb-more", count=3)
        self.assertContains(response, "Role 1")

    def test_long_proposal_lists_show_more(self):
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        Assignment.objects.create(
            role=Role.objects.create(name="Cook", circle=anchor), user=self.user
        )
        for index in range(8):
            for status in [Proposal.DRAFT, Proposal.PUBLISHED]:
                Proposal.objects.create(
                    circle=anchor,
                    proposer=self.user,
                    status=status,
                    tension=f"Tension {index}",
                    created_at=timezone.now(),
                )

        # The circle's pending proposals, one's drafts
        for url in [anchor.get_absolute_url(), self.user.get_absolute_url()]:
            response = self.client.get(url)
            self.assertContains(response, "Show 3 more")
            self.assertContains(response, "wb-more", count=3)

        # A role's history: the latest ten, five on request
        cook = Role.objects.get(name="Cook")
        for proposal in Proposal.objects.filter(status=Proposal.PUBLISHED):
            proposal.status = Proposal.ADOPTED
            proposal.save()
            proposal.roles.add(cook)
        response = self.client.get(cook.get_absolute_url())
        self.assertContains(response, "Show 3 more")
        self.assertContains(response, "wb-more", count=3)

    def test_circle_lead_without_accountabilities(self):
        """The Circle Lead holds what no role covers (constitution 1.4)"""
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        lead = kitchen.roles.get(core_role="lead")
        response = self.client.get(lead.get_absolute_url())
        self.assertContains(response, "as far as no role or process")
        facilitator = kitchen.roles.get(core_role="facilitator")
        response = self.client.get(facilitator.get_absolute_url())
        self.assertNotContains(response, "as far as no role or process")

    def test_role_page_policies_and_proposals_inside(self):
        """A role's page shows the policies of its circles, which apply to
        it, and the pending proposals for its inside (1.3.1)"""
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Policy.objects.create(role=kitchen, title="Clean up", body="Always")
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Proposal.objects.create(
            circle=cook,
            proposer=self.user,
            role=cook,
            tension="Too much to do",
            status=Proposal.PUBLISHED,
            created_at=timezone.now(),
        )
        response = self.client.get(cook.get_absolute_url())
        self.assertNotContains(response, "Clean up")
        self.assertContains(response, f"/roles/{cook.pk}/context/")
        self.assertContains(response, "Too much to do")
        self.assertContains(self.client.get(f"/roles/{cook.pk}/context/"), "Clean up")

    def test_policy_history(self):
        """A policy's page shows its history: the changes and the adopted
        proposals changing it"""
        from governance.history.models import Change

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        policy = Policy.objects.create(role=kitchen, title="Clean up", body="Always")
        Change.objects.create(
            date=dt.date(2026, 3, 2),
            role=kitchen,
            policy=policy,
            subject="policy",
            action="body",
            old="Sometimes",
            new="Always",
        )
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=self.user,
            tension="Dirty dishes",
            status=Proposal.ADOPTED,
            created_at=timezone.now(),
            decided_at=timezone.now(),
        )
        proposal.policies.add(policy)
        response = self.client.get(policy.get_absolute_url())
        self.assertContains(response, "Policy text changed")
        self.assertContains(response, "Dirty dishes")
        self.assertContains(response, f"/history/?role={kitchen.pk}&amp;day=2026-03-02")

    def test_new_proposal_only_for_proposers(self):
        """Admins outside the circle don't get "New proposal", which would
        refuse them"""
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        self.user.is_admin = True
        self.user.save()
        self.assertNotContains(
            self.client.get(kitchen.get_absolute_url()), "New proposal"
        )

    def test_unassigned_role_held_by_the_circle_lead(self):
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        Assignment.objects.create(
            role=kitchen.roles.get(core_role="lead"), user=self.user
        )
        cook = Role.objects.create(name="Cook", circle=kitchen)
        response = self.client.get(cook.get_absolute_url())
        self.assertContains(response, "As Circle Lead", count=1)
        self.assertContains(response, self.user.get_absolute_url())
        self.assertNotContains(response, "Held by the Circle Leads")

        # The circle's page lists them too
        response = self.client.get(kitchen.get_absolute_url())
        self.assertContains(response, "As Circle Lead", count=3)  # Cook too
        self.assertNotContains(response, "Held by the Circle Leads")

        # The Circle Lead isn't eligible for the Circle Rep, an unfilled one
        # is nobody's (also not a role to propose from)
        rep = kitchen.roles.get(core_role="rep")
        response = self.client.get(rep.get_absolute_url())
        self.assertNotContains(response, "As Circle Lead")
        self.assertContains(response, "Nobody")
        self.assertNotIn(rep, proposer_roles(self.user, kitchen))
        self.assertIn(cook, proposer_roles(self.user, kitchen))

    def test_circle_lists_sub_circles_among_roles(self):
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        anchor.create_core_roles()
        Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        Role.objects.create(name="Cook", circle=anchor)

        response = self.client.get(anchor.get_absolute_url())
        self.assertNotContains(response, "Sub-circles")
        # The Kitchen, not the Cook
        self.assertContains(
            response,
            '<span class="badge wb-tone-circle">Circle</span>',
            count=1,
            html=True,
        )
        roles = response.context["roles"]
        self.assertEqual([role.name for role in roles], ["Cook", "Kitchen"])

    def test_circle_and_roles(self):
        anchor = Role.objects.create(
            name="Example Ltd",
            is_circle=True,
            purpose="Tea for all",
            strategy="**Tea** first",
        )
        anchor.create_core_roles()
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen, purpose="Food")
        Role.objects.create(name="Dishwasher", circle=kitchen)
        Accountability.objects.create(role=cook, text="Cooking *daily*")
        domain = Domain.objects.create(role=cook, text="The stove")
        policy = Policy.objects.create(
            role=cook, title="Stove", body="Off at night", domain=domain
        )
        Metric.objects.create(
            role=cook,
            description="Meals",
            frequency="Weekly",
            link="https://example.com/",
        )
        ChecklistItem.objects.create(role=cook, description="Stove off")
        Assignment.objects.create(
            role=cook, user=self.user, focus="Soups", starts_on=dt.date(2026, 1, 1)
        )
        lead = kitchen.roles.get(core_role="lead")
        Assignment.objects.create(role=lead, user=self.user)

        # Role Leads of the kitchen's role in the anchor circle: lead and rep
        bob = User.objects.create_user("bob@example.com", full_name="Bob Example")
        Assignment.objects.create(role=kitchen, user=self.user)
        Assignment.objects.create(role=kitchen, user=bob)
        Assignment.objects.create(role=kitchen.roles.get(core_role="rep"), user=bob)

        response = self.client.get(anchor.get_absolute_url())
        self.assertContains(response, "(Circle Rep)", count=1)  # Bob, not Ada
        # The circle's own page: its Role Leads are those of its core roles,
        # first in the sidebar
        kitchen_page = self.client.get(kitchen.get_absolute_url()).content.decode()
        self.assertNotIn("(Circle Rep)", kitchen_page)
        self.assertLess(
            kitchen_page.index("Core roles"), kitchen_page.index("Meetings")
        )
        self.assertContains(response, "<strong>Tea</strong> first")
        self.assertContains(response, "Kitchen")
        self.assertNotContains(response, ">Circle Rep</a>")  # Not in the anchor circle

        response = self.client.get(kitchen.get_absolute_url())
        self.assertContains(response, "Circle Rep")
        self.assertContains(response, "As Circle Lead")  # The dishwasher
        response = self.client.get(
            kitchen.roles.get(core_role="secretary").get_absolute_url()
        )
        self.assertContains(response, "Scheduling Governance Meetings for the Circle")
        self.assertContains(response, "All governance records of the Circle")

        response = self.client.get(
            anchor.roles.get(core_role="lead").get_absolute_url()
        )
        self.assertContains(response, "Nobody")
        self.assertContains(
            response, "Tea for all"
        )  # The Circle Lead holds the purpose
        response = self.client.get(lead.get_absolute_url())
        self.assertContains(response, "Ada Example")
        response = self.client.get(cook.get_absolute_url())
        self.assertContains(response, "Cooking <em>daily</em>")
        self.assertContains(response, "The stove")
        self.assertContains(response, "Soups")
        self.assertContains(response, "Meals")
        self.assertContains(response, "Stove off")
        self.assertContains(response, policy.get_absolute_url())

        # The super-circle's policies apply in the kitchen too, behind a
        # link (role_context)
        Policy.objects.create(role=anchor, title="Tea time", body="At four")
        self.assertNotContains(self.client.get(kitchen.get_absolute_url()), "Tea time")
        self.assertContains(
            self.client.get(f"/roles/{kitchen.pk}/context/"), "Tea time"
        )
        self.assertNotContains(self.client.get(anchor.get_absolute_url()), "/context/")

        response = self.client.get(policy.get_absolute_url())
        self.assertContains(response, "Off at night")

        response = self.client.get("/people/")
        self.assertContains(response, self.user.get_absolute_url())
        response = self.client.get(self.user.get_absolute_url())
        self.assertContains(response, "Soups")

        Assignment.objects.filter(role=cook).update(ends_on=dt.date(2026, 2, 1))
        response = self.client.get(self.user.get_absolute_url())
        self.assertContains(response, "Earlier roles")


class RoleContextTest(TestCase):
    def test_domains_and_policies_affecting_a_role(self):
        """Per circle containing it, outermost first, the circle's domains and
        policies and the domains of its roles with their policies"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        anchor = Role.objects.create(name="Company", is_circle=True)
        Domain.objects.create(role=anchor, text="The brand")
        Policy.objects.create(role=anchor, title="Tea time")
        # A role of the anchor circle regulates something for everybody
        it = Role.objects.create(name="IT", circle=anchor)
        Domain.objects.create(role=it, text="The laptops")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        stove = Domain.objects.create(role=kitchen, text="The stove")
        Policy.objects.create(role=kitchen, domain=stove, title="Gas off")
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Domain.objects.create(role=cook, text="The knives")
        baker = Role.objects.create(name="Baker", circle=kitchen)
        oven = Domain.objects.create(role=baker, text="The oven")
        Policy.objects.create(role=baker, domain=oven, title="Ask first")

        response = self.client.get(f"/roles/{cook.pk}/context/")
        text = response.content.decode()
        for expected in [
            "The brand",
            "Tea time",
            "The laptops",
            "The stove",
            "Gas off",
            "The oven",
            "Ask first",
            # The Secretary's constitutional domain
            "All governance records of the Circle",
        ]:
            self.assertIn(expected, text)
        self.assertLess(text.index("The laptops"), text.index("The stove"))
        # The kitchen once, as the circle on the way, not as a role
        self.assertEqual(text.count("The stove"), 1)
        # Not its own
        self.assertNotIn("The knives", text)
        # Only the form in a modal
        self.assertNotContains(
            self.client.get(f"/roles/{cook.pk}/context/", headers={"HX-Modal": "true"}),
            "<html",
        )

    def test_nothing_affects_the_anchor_circle(self):
        """Nothing contains the anchor circle (its page doesn't link the
        context, ``gov roles context`` may still ask)"""
        from governance.roles.context import affecting

        anchor = Role.objects.create(name="Company", is_circle=True)
        self.assertEqual(affecting(anchor), [])


class DuplicateNamesTest(TestCase):
    def test_shown_to_secretary_and_circle_leads(self):
        """Roles sharing a name from before names were unique (decided
        2026-11-29): the circle's Secretary and Circle Leads see a note"""
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Assignment.objects.create(
            role=kitchen.roles.get(core_role="secretary"), user=ada
        )
        Role.objects.create(name="Baker", circle=kitchen)
        Role.objects.create(name="baker", circle=kitchen)
        Role.objects.create(name="Cook", circle=kitchen)
        note = "Several roles of the circle are named Baker, baker"
        self.client.force_login(ada)
        self.assertContains(self.client.get(kitchen.get_absolute_url()), note)
        self.client.force_login(bob)
        self.assertNotContains(self.client.get(kitchen.get_absolute_url()), note)
