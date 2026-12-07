from django.test import TestCase

from governance.accounts.models import User
from governance.roles.models import Assignment, Role


class LeadingFromAboveTest(TestCase):
    """A sub-circle with a Circle Rep but no Circle Lead of its own is led
    by the super-circle's Circle Leads (1.4.2): the lists show them next to
    the Rep, like ``role_leads()`` (decided 2026-12-04)"""

    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user("bob@example.com", full_name="Bob")
        self.kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        self.kitchen.create_core_roles()
        Assignment.objects.create(
            role=self.kitchen.roles.get(core_role="lead"), user=self.ada
        )
        self.bakery = Role.objects.create(
            name="Bakery", is_circle=True, circle=self.kitchen
        )
        self.bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=self.bakery)
        Assignment.objects.create(
            role=self.bakery.roles.get(core_role="rep"), user=self.bob
        )
        # Synced like sync_circle_role_leads()
        Assignment.objects.create(role=self.bakery, user=self.bob)
        self.client.force_login(self.ada)

    def test_lists(self):
        response = self.client.get(self.kitchen.get_absolute_url())
        row = next(r for r in response.context["roles"] if r == self.bakery)
        self.assertEqual(list(row.filled_by), [self.ada])
        self.assertRegex(
            response.content.decode(),
            r"Bob</a>\s+<span[^>]*>\(Circle Rep\)</span>,\s+"
            rf'<a href="{self.ada.get_absolute_url()}">Ada</a>\s+'
            r"<span[^>]*>As Circle Lead",
        )

        response = self.client.get(f"/roles/{self.kitchen.pk}/members/")
        cells = next(c for r, c in response.context["rows"] if r == self.bakery)
        self.assertEqual(
            {c["person"]: (bool(c["assignment"]), c["stands_in"]) for c in cells},
            {self.ada: (False, True), self.bob: (True, False)},
        )

        leads = self.client.get(f"/api/roles/{self.bakery.pk}/").json()["role_leads"]
        self.assertEqual(
            [(lead["name"], lead.get("filled_as")) for lead in leads],
            [("Bob", None), ("Ada", "lead")],
        )

        text = self.client.get("/export/governance.md?people=1").content.decode()
        self.assertIn("### Bakery\n\n*Role Leads: Bob, Ada (As Circle Lead)*", text)

    def test_meetings_api(self):
        """The roles an outcome mentions list them too (gov meetings show)"""
        from django.utils import timezone

        from governance.meetings.models import AgendaItem, Meeting

        meeting = Meeting.objects.create(
            circle=self.kitchen, kind=Meeting.TACTICAL, started_at=timezone.now()
        )
        AgendaItem.objects.create(
            meeting=meeting,
            label="Bread",
            outcome=f"@[Bakery](role:{self.bakery.pk}): more bread",
        )
        data = self.client.get(f"/api/meetings/{meeting.pk}/").json()
        [mentioned] = data["items"][0]["roles"]
        self.assertEqual(
            [(lead["name"], lead.get("filled_as")) for lead in mentioned["role_leads"]],
            [("Bob", None), ("Ada", "lead")],
        )

    def test_circle_browser(self):
        from governance.roles.browser import circle_tree

        [bakery] = [
            c for c in circle_tree(self.ada)["children"] if c["name"] == "Bakery"
        ]
        self.assertEqual(
            (bakery["role_leads"], bakery["filled_by"], bakery["filled_as"]),
            (["Bob"], ["Ada"], "As Circle Lead"),
        )
        self.assertTrue(bakery["mine"])  # She leads it
        self.assertRegex(
            self.client.get("/circles/").content.decode(),
            r'>Bakery</a>\s+<span\s+class="text-body-secondary small"\s*>Bob,\s+Ada</span>\s+'
            r'<span class="badge wb-tone-neutral">As Circle Lead</span>',
        )
