import datetime as dt

from django.test import TestCase

from governance.accounts.models import User
from governance.roles.models import (
    Accountability,
    Assignment,
    ChecklistItem,
    Domain,
    Link,
    Metric,
    Note,
    Policy,
    Role,
)


class SearchTest(TestCase):
    def test_search(self):
        self.client.force_login(User.objects.create_user("ada@example.com"))
        circle = Role.objects.create(
            name="Küche", is_circle=True, purpose="Essen für alle"
        )
        cook = Role.objects.create(name="Cook", circle=circle)
        Accountability.objects.create(
            role=cook, text="Registering domains for customers"
        )
        Domain.objects.create(role=cook, text="The stove")
        Policy.objects.create(
            role=circle,
            title="Stove",
            body=f"**Off** at night, ask @[Kok](role:{cook.pk})",
        )
        Role.objects.create(
            name="Old cook", circle=circle, archived_on=dt.date(2026, 1, 1)
        )

        response = self.client.get("/search/", {"q": "domains registering"})
        self.assertContains(response, "Registering domains for customers")
        # No space before the colon
        self.assertContains(response, "Search: domains registering")
        response = self.client.get("/search/", {"q": "kuche"})  # Ignores accents
        self.assertContains(response, circle.get_absolute_url())
        self.assertContains(response, "badge wb-tone-circle")  # Circles are marked
        response = self.client.get("/search/", {"q": "stove"})
        self.assertContains(response, "The stove")
        self.assertContains(response, "Off at night, ask @Cook")  # Plain text
        response = self.client.get("/search/", {"q": "cook"})
        self.assertNotContains(response, "Old cook")
        self.assertContains(
            self.client.get("/search/", {"q": "nothing"}), "Nothing found"
        )
        self.assertNotContains(self.client.get("/search/"), "Nothing found")

    def test_core_roles_purpose(self):
        """Core roles found by their purpose show it, the constitution's or
        the circle's"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        circle = Role.objects.create(name="Kitchen", is_circle=True, purpose="Soups")
        circle.create_core_roles()
        self.assertContains(
            self.client.get("/search/", {"q": "operational practices"}),
            "Circle governance and operational practices",
        )
        self.assertContains(
            self.client.get("/search/", {"q": "soups"}), "Soups", count=2
        )

    def test_checklists_and_metrics(self):
        """By description, leading to the role's page; not those of archived
        roles"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        circle = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=circle)
        old = Role.objects.create(
            name="Old cook", circle=circle, archived_on=dt.date(2026, 1, 1)
        )
        ChecklistItem.objects.create(role=cook, description="Fridge cleaned")
        ChecklistItem.objects.create(role=old, description="Fridge defrosted")
        Metric.objects.create(
            role=circle, description="Fridge temperature", whole_circle=True
        )
        response = self.client.get("/search/", {"q": "fridge"})
        self.assertContains(response, "Fridge cleaned")
        self.assertContains(response, "Fridge temperature")
        self.assertContains(response, cook.get_absolute_url())
        self.assertNotContains(response, "Fridge defrosted")

    def test_links(self):
        """By title and description (keywords), leading to the page and to
        the role keeping it; not those of archived roles"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        circle = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=circle)
        Link.objects.create(
            role=cook,
            title="Cooking and eating",
            url="https://handbook.example.com/cooking/",
            description="Kitchen duty, hours, groceries",
        )
        old = Role.objects.create(
            name="Old cook", circle=circle, archived_on=dt.date(2026, 1, 1)
        )
        Link.objects.create(
            role=old, title="Old recipes", url="https://example.com/recipes/"
        )

        response = self.client.get("/search/", {"q": "hours kitchen"})
        self.assertContains(response, '<h2 class="h6 mb-0">Links</h2>', html=True)
        self.assertContains(response, 'href="https://handbook.example.com/cooking/"')
        self.assertContains(response, "Kitchen duty, hours, groceries")
        self.assertContains(response, cook.get_absolute_url())
        response = self.client.get("/search/", {"q": "recipes"})
        self.assertContains(response, "Nothing found")

    def test_notes(self):
        """By title and body, opened on the role's page; not those of
        archived roles"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        circle = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=circle)
        note = Note.objects.create(
            role=cook, title="Ordering", body="Call the **grocer** on Mondays"
        )
        old = Role.objects.create(
            name="Old cook", circle=circle, archived_on=dt.date(2026, 1, 1)
        )
        Note.objects.create(role=old, title="Old grocer", body="")

        response = self.client.get("/search/", {"q": "grocer monday"})
        self.assertContains(response, '<h2 class="h6 mb-0">Notes</h2>', html=True)
        self.assertContains(
            response, f'href="{cook.get_absolute_url()}#note-{note.pk}"'
        )
        self.assertContains(response, "Call the grocer on Mondays")
        self.assertNotContains(response, "Old grocer")

    def test_what_the_pages_show(self):
        """Mentions with the current names, not their markup; the core
        roles' constitutional texts"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        pastry = Role.objects.create(name="Pastry", circle=kitchen)
        Accountability.objects.create(
            role=cook, text=f"Asking @[Baker](role:{pastry.pk})"
        )
        response = self.client.get("/search/", {"q": "asking pastry"})
        self.assertContains(response, cook.get_absolute_url())
        self.assertContains(
            self.client.get("/search/", {"q": "(role:"}), "Nothing found"
        )
        secretary = kitchen.roles.get(core_role="secretary")
        response = self.client.get("/search/", {"q": "governance records"})
        self.assertContains(response, secretary.get_absolute_url())

    def test_people_filling_roles(self):
        """The circles of roles filled without being assigned too, e.g. as
        Circle Lead (1.4.2)"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True, circle=anchor)
        kitchen.create_core_roles()
        Role.objects.create(name="Cook", circle=kitchen)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        zoe = User.objects.create_user("zoe@example.com", full_name="Zoë")
        Assignment.objects.create(role=kitchen.roles.get(core_role="lead"), user=zoe)
        response = self.client.get("/search/", {"q": "zoe"})
        [person] = response.context["results"]["people"]
        self.assertEqual(person.circles, [kitchen, bakery])

    def test_people_queries(self):
        """Finding more people doesn't take more queries for the roles they
        fill without being assigned (one search finds everybody of a mail
        domain)"""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from governance.search import search_results

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        for name in ["Cook", "Waiter", "Dishwasher"]:
            Role.objects.create(name=name, circle=kitchen)

        def queries():
            with CaptureQueriesContext(connection) as context:
                search_results("example.com")
            return len(context)

        User.objects.create_user("p0@example.com")
        few = queries()
        for i in range(1, 10):
            Assignment.objects.create(
                role=Role.objects.get(name="Cook"),
                user=User.objects.create_user(f"p{i}@example.com"),
            )
        self.assertEqual(queries(), few)

    def test_people(self):
        """Active people by name, short name and mail address, first, with
        their circles"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        zoe = User.objects.create_user(
            "zoe@example.com", full_name="Zoë Cook", short_name="Zo"
        )
        Assignment.objects.create(role=cook, user=zoe)
        User.objects.create_user(
            "old@example.com", full_name="Old Cook", is_active=False
        )

        response = self.client.get("/search/", {"q": "zoe COOK"})
        self.assertEqual(response.context["results"]["people"], [zoe])
        self.assertContains(response, '<h2 class="h6 mb-0">People</h2>', html=True)
        self.assertContains(response, zoe.get_absolute_url())
        self.assertContains(response, "Kitchen")  # Her circle
        self.assertNotContains(response, "Nothing found")
        self.assertEqual(
            self.client.get("/search/", {"q": "zo"}).context["results"]["people"],
            [zoe],
        )
        # Also by mail address
        self.assertEqual(
            self.client.get("/search/", {"q": "zoe@example"}).context["results"][
                "people"
            ],
            [zoe],
        )
        # People first, inactive ones not at all
        response = self.client.get("/search/", {"q": "cook"})
        self.assertEqual(response.context["results"]["people"], [zoe])
        content = response.content.decode()
        self.assertLess(
            content.index(zoe.get_absolute_url()),
            content.index(cook.get_absolute_url()),
        )

    def test_archived(self):
        """On request also archived roles with their texts, links, notes,
        checklist items and metrics, archived policies and inactive people,
        after the current ones and marked"""
        self.client.force_login(User.objects.create_user("ada@example.com"))
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Soup cook", circle=kitchen)
        old = Role.objects.create(
            name="Old soup cook", circle=kitchen, archived_on=dt.date(2026, 1, 1)
        )
        Accountability.objects.create(role=old, text="Stirring the soup")
        Domain.objects.create(role=old, text="The soup pot")
        Link.objects.create(role=old, title="Soup recipes", url="https://example.com/")
        Note.objects.create(role=old, title="Soup", body="")
        ChecklistItem.objects.create(role=old, description="Soup tasted")
        Metric.objects.create(role=old, description="Soups cooked")
        Policy.objects.create(
            role=kitchen, title="Old soup policy", archived_on=dt.date(2026, 2, 1)
        )
        User.objects.create_user(
            "soup@example.com", full_name="Soupy Sam", is_active=False
        )

        response = self.client.get("/search/", {"q": "soup"})
        self.assertEqual(response.context["results"]["roles"], [cook])
        self.assertTrue(
            all(
                not value
                for key, value in response.context["results"].items()
                if key != "roles"
            )
        )
        self.assertContains(response, 'name="archived"')
        self.assertNotContains(response, "checked")

        response = self.client.get("/search/", {"q": "soup", "archived": "1"})
        results = response.context["results"]
        self.assertEqual(results["roles"], [cook, old])  # Current ones first
        for key in [
            "people",
            "accountabilities",
            "domains",
            "policies",
            "links",
            "notes",
            "checklist_items",
            "metrics",
        ]:
            self.assertEqual(len(results[key]), 1, key)
        self.assertContains(response, "checked")
        self.assertContains(response, "archived on 01.01.2026")
        self.assertContains(response, "archived on 01.02.2026")
        self.assertContains(response, "inactive")
        # The search field in the navigation keeps searching archived ones
        self.assertContains(
            response, '<input type="hidden" name="archived" value="1">', count=1
        )

        response = self.client.get("/api/search/", {"q": "soup", "archived": "true"})
        data = response.json()
        self.assertEqual(
            [role["archived_on"] for role in data["roles"]], [None, "2026-01-01"]
        )
        self.assertEqual(data["policies"][0]["archived_on"], "2026-02-01")
        self.assertFalse(data["people"][0]["is_active"])
        self.assertEqual(len(data["notes"]), 1)
