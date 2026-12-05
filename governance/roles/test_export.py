from django.test import TestCase

from governance.accounts.models import APIToken, User
from governance.roles.models import (
    Accountability,
    Assignment,
    ChecklistItem,
    Link,
    Metric,
    Note,
    Policy,
    Role,
)


class ExportTest(TestCase):
    def test_markdown(self):
        user = User.objects.create_user("ada@example.com", full_name="Ada Example")
        self.client.force_login(user)
        anchor = Role.objects.create(
            name="Example Ltd", is_circle=True, purpose="Tea\\n\\nfor all"
        )
        anchor.create_core_roles()
        kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, circle=anchor, strategy="Fresh first"
        )
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen, purpose="Food")
        Accountability.objects.create(
            role=cook, text=f"Asking @[Old](role:{kitchen.pk})"
        )
        Policy.objects.create(role=anchor, title="Tea", body="Always")
        Policy.objects.create(role=cook, title="Stove", body="Off at night")
        Assignment.objects.create(role=cook, user=user, focus="Soups")
        Metric.objects.create(role=cook, description="Soups sold", frequency="weekly")
        ChecklistItem.objects.create(role=cook, description="Fridge cleaned")
        Link.objects.create(
            role=cook, title="Recipes", url="https://example.com/", description="All"
        )
        Note.objects.create(role=cook, title="Pots", body="- In the cupboard")

        # No button, the URL (and later the CLI) offers it
        response = self.client.get(anchor.get_absolute_url())
        self.assertNotContains(response, "/export/governance.md")
        response = self.client.get("/export/governance.md?people=1")
        self.assertEqual(response["Content-Type"], "text/markdown; charset=utf-8")
        text = response.content.decode()
        self.assertIn("## Example Ltd", text)
        self.assertIn("### Kitchen", text)
        self.assertIn("#### Cook", text)
        self.assertIn("Fresh first", text)
        self.assertIn("- Asking @Kitchen", text)  # Mentions with the current name
        self.assertIn("*Ada Example (Soups)*", text.replace("Role Leads: ", ""))
        # Unfilled: not the Circle Rep (5.1.1), a circle's Circle Lead the
        # super-circle's (1.4.2)
        self.assertIn("#### Circle Rep\n\n*Nobody*", text)
        self.assertIn(
            "#### Circle Lead\n\n*Held by the super-circle's Circle Leads*", text
        )
        self.assertIn("#### Facilitator\n\n*Held by the Circle Leads*", text)
        self.assertIn("Off at night", text)
        self.assertIn("**Metrics**\n\n- Soups sold (weekly)", text)
        self.assertIn("**Checklist items**\n\n- Fridge cleaned", text)
        self.assertIn("- [Recipes](https://example.com/): All", text)
        self.assertIn("*Note: Pots*\n\n> - In the cupboard\n", text)
        self.assertIn("- All governance records of the Circle", text)
        self.assertLess(text.index("## Example Ltd"), text.index("### Kitchen"))

        # The Circle Leads filling roles without anybody assigned, by name
        Assignment.objects.create(role=anchor.roles.get(core_role="lead"), user=user)
        text = self.client.get("/export/governance.md?people=1").content.decode()
        self.assertIn(
            "#### Facilitator\n\n*Role Leads: Ada Example (As Circle Lead)*", text
        )
        self.assertIn(
            "#### Circle Lead\n\n*Role Leads: Ada Example (As Circle Lead)*", text
        )
        self.assertIn("#### Circle Rep\n\n*Nobody*", text)

        # Who holds the roles only when asked for: personal data
        text = self.client.get("/export/governance.md").content.decode()
        self.assertNotIn("Ada Example", text)

    def test_circle_led_from_above(self):
        """A sub-circle without Circle Lead or Rep lists the Circle Leads
        above, like its page (1.4.2)"""
        user = User.objects.create_user("ada@example.com", full_name="Ada Example")
        self.client.force_login(user)
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        anchor.create_core_roles()
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        Assignment.objects.create(role=anchor.roles.get(core_role="lead"), user=user)
        text = self.client.get("/export/governance.md?people=1").content.decode()
        self.assertIn(
            "### Kitchen\n\n*Role Leads: Ada Example (As Circle Lead)*\n", text
        )

    def test_core_roles_first(self):
        """The core roles before the others, like the circle's page"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Role.objects.create(name="Baker", circle=kitchen)
        text = self.client.get("/export/governance.md").content.decode()
        for core in ["Circle Lead", "Facilitator", "Secretary"]:
            self.assertLess(text.index(f"### {core}\n"), text.index("### Baker\n"))

    def test_policies_domains(self):
        """Policies for a domain say which"""
        from governance.roles.models import Domain

        self.client.force_login(User.objects.create_user("ada@example.com"))
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        stove = Domain.objects.create(role=cook, text="The stove")
        pantry = Domain.objects.create(role=kitchen, text="The pantry")
        Policy.objects.create(role=cook, title="Off", body="At night", domain=stove)
        Policy.objects.create(
            role=kitchen, title="Labels", body="Always", domain=pantry
        )
        text = self.client.get("/export/governance.md").content.decode()
        self.assertIn("*Policy: Off* (domain: The stove)\n", text)
        self.assertIn("*Labels* (domain: The pantry)\n", text)

    def test_texts_quoted(self):
        """Policies' and notes' texts are block quotes: their headings stay
        inside them, not among the export's"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Policy.objects.create(
            role=kitchen, title="Tea", body="# Rules\n\nAlways\n\n```\n# Code\n```"
        )
        Note.objects.create(role=cook, title="Ovens", body="## Hot\n- Careful")
        text = self.client.get("/export/governance.md").content.decode()
        self.assertIn(
            "*Tea*\n\n> # Rules\n>\n> Always\n>\n> ```\n> # Code\n> ```\n", text
        )
        self.assertIn("*Note: Ovens*\n\n> ## Hot\n> - Careful\n", text)

    def test_json(self):
        """The Markdown's content as data: a tree, the core roles first,
        each role like the API's (texts with their mentions and the current
        names), the Role Leads only when asked for, filled ones as what"""
        import datetime as dt

        from governance.roles.models import Domain

        ada = User.objects.create_user("ada@example.com", full_name="Ada Example")
        _token, secret = APIToken.create_for(user=ada, title="Script", access="read")
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        anchor.create_core_roles()
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        cook = Role.objects.create(
            name="Cook", circle=kitchen, purpose=f"Asks @[Old](role:{kitchen.pk})"
        )
        Role.objects.create(
            name="Gone", circle=kitchen, archived_on=dt.date(2026, 1, 1)
        )
        stove = Domain.objects.create(role=cook, text="The stove")
        Policy.objects.create(role=cook, title="Off", body="At night", domain=stove)
        Metric.objects.create(role=cook, description="Soups sold")
        Note.objects.create(role=cook, title="Pots", body="Cupboard")
        Assignment.objects.create(role=anchor.roles.get(core_role="lead"), user=ada)

        def export(**params):
            return self.client.get(
                "/api/export/json/",
                params,
                headers={"authorization": f"Bearer {secret}"},
            ).json()

        data = export()
        (root,) = data["roles"]
        self.assertEqual(root["name"], "Example Ltd")
        self.assertNotIn("role_leads", root)
        kitchen_data = root["roles"][-1]
        self.assertEqual(kitchen_data["name"], "Kitchen")
        names = [role["name"] for role in kitchen_data["roles"]]
        self.assertEqual(names[-1], "Cook")  # After the core roles
        self.assertNotIn("Gone", names)
        cook_data = kitchen_data["roles"][-1]
        self.assertEqual(cook_data["purpose"], f"Asks @[Old](role:{kitchen.pk})")
        self.assertEqual(data["mentions"], {str(kitchen.pk): "Kitchen"})
        self.assertEqual(cook_data["policies"][0]["domain_id"], stove.pk)
        self.assertEqual(cook_data["metrics"][0]["reported_in_id"], kitchen.pk)
        self.assertEqual(cook_data["notes"][0]["body"], "Cupboard")
        facilitator = next(
            role for role in kitchen_data["roles"] if role["core_role"] == "facilitator"
        )
        self.assertEqual(
            facilitator["accountabilities"][0]["id"], None
        )  # The constitution's

        data = export(people="true")
        cook_data = data["roles"][0]["roles"][-1]["roles"][-1]
        self.assertEqual(
            [(lead["name"], lead["filled_as"]) for lead in cook_data["role_leads"]],
            [("Ada Example", "lead")],
        )
