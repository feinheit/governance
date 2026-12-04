import datetime as dt

import time_machine
from django.core import mail
from django.test import TestCase

from governance.accounts.models import User
from governance.roles.models import Assignment, Role
from governance.roles.permissions import can_assign


@time_machine.travel(dt.datetime(2026, 12, 1, 12), tick=False)
class AssignmentsTest(TestCase):
    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user("bob@example.com", full_name="Bob")
        self.eve = User.objects.create_user("eve@example.com", full_name="Eve")
        self.anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        self.anchor.create_core_roles()
        self.kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, circle=self.anchor
        )
        self.kitchen.create_core_roles()
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        self.anchor_lead = self.anchor.roles.get(core_role="lead")
        self.kitchen_lead = self.kitchen.roles.get(core_role="lead")
        # Ada leads the anchor circle, Bob the kitchen
        Assignment.objects.create(role=self.anchor_lead, user=self.ada)
        Assignment.objects.create(role=self.kitchen_lead, user=self.bob)
        Assignment.objects.create(role=self.kitchen, user=self.bob)

    def test_permissions(self):
        secretary = self.kitchen.roles.get(core_role="secretary")
        self.assertTrue(can_assign(self.bob, self.cook))
        self.assertFalse(can_assign(self.ada, self.cook))  # Not her circle
        self.assertFalse(can_assign(self.bob, secretary))  # Elected
        # The Secretary stands in for the Circle Lead
        Assignment.objects.create(role=secretary, user=self.eve)
        self.assertTrue(can_assign(self.eve, self.cook))
        self.assertFalse(can_assign(self.bob, self.kitchen))  # A circle
        # The super-circle's Circle Lead assigns the sub-circle's
        self.assertTrue(can_assign(self.ada, self.kitchen_lead))
        self.assertFalse(can_assign(self.bob, self.kitchen_lead))
        # Only admins assign the anchor circle's Circle Lead
        self.assertFalse(can_assign(self.ada, self.anchor_lead))
        self.eve.is_admin = True
        self.assertTrue(can_assign(self.eve, self.anchor_lead))
        self.assertTrue(can_assign(self.eve, self.cook))

        self.client.force_login(self.ada)
        self.assertNotContains(self.client.get(f"/roles/{self.cook.pk}/"), "Assign")
        self.assertEqual(
            self.client.get(f"/roles/{self.cook.pk}/assignments/").status_code, 403
        )

    def test_assign_and_remove(self):
        self.client.force_login(self.bob)
        url = f"/roles/{self.cook.pk}/assignments/"
        # Without anybody assigned, the Circle Leads fill it
        self.assertRegex(
            self.client.get(url).content.decode(),
            r">Bob</a>\s+<span[^>]*>As Circle Lead",
        )
        response = self.client.post(url, {"user": self.eve.pk, "focus": "Soup"})
        self.assertRedirects(response, url)
        assignment = Assignment.objects.get(role=self.cook)
        self.assertEqual(
            (assignment.user, assignment.focus, assignment.starts_on),
            (self.eve, "Soup", dt.date(2026, 12, 1)),
        )
        self.assertContains(self.client.get(url), "Soup")
        # Lists of current roles show the focus, not since when: the focus
        # may be younger than the assignment
        for page in [url, f"/roles/{self.cook.pk}/", f"/people/{self.eve.pk}/"]:
            response = self.client.get(page)
            self.assertContains(
                response, '<span class="text-body-secondary">Soup</span>', html=True
            )
            self.assertNotContains(response, "since 01.12.2026")

        # The same person again, also with another focus: one assignment
        # per person, the focus lists everything, so the form doesn't offer
        # those holding the role already
        choices = self.client.get(url).context["form"].fields["user"].queryset
        self.assertNotIn(self.eve, choices)
        self.assertIn(self.ada, choices)
        response = self.client.post(url, {"user": self.eve.pk, "focus": "Salad"})
        self.assertFormError(
            response.context["form"],
            "user",
            "Select a valid choice. That choice is not one of the available choices.",
        )
        from django.db import IntegrityError, transaction

        with self.assertRaises(IntegrityError), transaction.atomic():
            Assignment.objects.create(role=self.cook, user=self.eve, focus="Salad")

        # Only the focus changes, the title names the person
        response = self.client.get(f"/assignments/{assignment.pk}/")
        self.assertEqual(list(response.context["form"].fields), ["focus"])
        self.assertContains(response, "Edit the focus of Eve in Cook")
        response = self.client.post(
            f"/assignments/{assignment.pk}/", {"user": self.ada.pk, "focus": "Salad"}
        )
        self.assertRedirects(response, url)
        assignment.refresh_from_db()
        # The person stays, only the focus changes
        self.assertEqual((assignment.user, assignment.focus), (self.eve, "Salad"))

        # Removed on the day it started: a mistake, nothing to keep
        self.client.post(f"/assignments/{assignment.pk}/end/")
        self.assertFalse(Assignment.objects.filter(role=self.cook).exists())

        assignment = Assignment.objects.create(
            role=self.cook, user=self.eve, starts_on=dt.date(2026, 1, 1)
        )
        self.client.post(f"/assignments/{assignment.pk}/end/")
        assignment.refresh_from_db()
        self.assertEqual(assignment.ends_on, dt.date(2026, 12, 1))
        self.assertEqual(
            self.client.get(f"/assignments/{assignment.pk}/").status_code, 404
        )

    def test_role_leads_on_the_role_page(self):
        """The role's page lists its Role Leads; assigning, changing the focus
        and removing open in modals and go back to the page"""
        modal = {"HTTP_HX_REQUEST": "true", "HTTP_HX_MODAL": "true"}
        page = f"/roles/{self.cook.pk}/"
        back = f"?next={page}"
        assign = f"/roles/{self.cook.pk}/assignments/{back}"
        self.client.force_login(self.bob)
        self.assertContains(self.client.get(page), f'href="{assign}"')

        response = self.client.get(assign, **modal)
        self.assertContains(response, "Assign somebody to Cook")
        self.assertNotContains(response, "<html")
        self.assertNotContains(response, "Held by the Circle Leads")  # Only the form
        response = self.client.post(assign, {"user": self.eve.pk}, **modal)
        self.assertEqual(response["HX-Redirect"], page)
        assignment = Assignment.objects.get(role=self.cook, user=self.eve)

        response = self.client.get(page)
        update = f"/assignments/{assignment.pk}/{back}"
        end = f"/assignments/{assignment.pk}/end/{back}"
        self.assertContains(response, f'href="{update}"')
        self.assertContains(response, f'href="{end}"')
        response = self.client.post(update, {"focus": "Soup"}, **modal)
        self.assertEqual(response["HX-Redirect"], page)
        self.assertContains(self.client.get(page), "Soup")

        # Removing asks first
        self.assertContains(self.client.get(end, **modal), "Remove Eve from Cook?")
        response = self.client.post(end, **modal)
        self.assertEqual(response["HX-Redirect"], page)
        self.assertFalse(Assignment.objects.filter(role=self.cook).exists())

        # Others see the Role Leads without the buttons
        Assignment.objects.create(role=self.cook, user=self.eve)
        self.client.force_login(self.eve)
        response = self.client.get(page)
        self.assertContains(response, "Eve")
        self.assertNotContains(response, "/end/")
        self.assertNotContains(response, assign)

    def test_ending_reps_in_the_modal(self):
        """The Circle Rep's warning (5.1.1) stays in the modal"""
        modal = {"HTTP_HX_REQUEST": "true", "HTTP_HX_MODAL": "true"}
        Assignment.objects.create(
            role=self.kitchen.roles.get(core_role="rep"), user=self.eve
        )
        page = f"/roles/{self.kitchen_lead.pk}/"
        url = f"/roles/{self.kitchen_lead.pk}/assignments/?next={page}"
        self.client.force_login(self.ada)
        response = self.client.post(url, {"user": self.eve.pk}, **modal)
        self.assertContains(response, "A Circle Lead can't be the Circle Rep")
        self.assertContains(response, f'hx-post="{url}"')
        response = self.client.post(
            url, {"user": self.eve.pk, "end_reps": "1"}, **modal
        )
        self.assertEqual(response["HX-Redirect"], page)

    def test_circle_lead(self):
        """The circle's role follows its Circle Lead"""
        self.client.force_login(self.ada)
        old = Assignment.objects.get(role=self.kitchen_lead)
        Assignment.objects.filter(role__in=[self.kitchen_lead, self.kitchen]).update(
            starts_on=dt.date(2026, 1, 1)
        )
        self.client.post(
            f"/roles/{self.kitchen_lead.pk}/assignments/", {"user": self.eve.pk}
        )
        self.client.post(f"/assignments/{old.pk}/end/")
        self.assertEqual(
            list(
                Assignment.objects
                .current()
                .filter(role=self.kitchen)
                .values_list("user", flat=True)
            ),
            [self.eve.pk],
        )
        self.assertEqual(
            Assignment.objects.get(role=self.kitchen, user=self.bob).ends_on,
            dt.date(2026, 12, 1),
        )

    def test_circle_rep_assigned_circle_lead(self):
        """Assigning the Circle Rep as Circle Lead ends their Circle Rep
        assignment after a warning (5.1.1)"""
        rep = self.kitchen.roles.get(core_role="rep")
        representing = Assignment.objects.create(
            role=rep, user=self.eve, starts_on=dt.date(2026, 1, 1)
        )
        self.client.force_login(self.ada)
        url = f"/roles/{self.kitchen_lead.pk}/assignments/"
        response = self.client.post(url, {"user": self.eve.pk})
        self.assertContains(response, "A Circle Lead can't be the Circle Rep")
        self.assertContains(response, "Eve: Circle Rep (Kitchen)")
        self.assertFalse(
            Assignment.objects.filter(role=self.kitchen_lead, user=self.eve).exists()
        )

        self.client.post(url, {"user": self.eve.pk, "end_reps": "1"})
        representing.refresh_from_db()
        self.assertEqual(representing.ends_on, dt.date(2026, 12, 1))
        self.assertTrue(
            Assignment.objects
            .current()
            .filter(role=self.kitchen_lead, user=self.eve)
            .exists()
        )

    def test_circle_rep_of_a_sub_circle_led_from_above(self):
        """The Circle Lead also leads the sub-circles nobody leads (1.4.2):
        their Circle Rep too, also when the sub-circle's own Circle Lead
        ends"""
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        representing = Assignment.objects.create(
            role=bakery.roles.get(core_role="rep"), user=self.eve
        )
        self.client.force_login(self.ada)
        url = f"/roles/{self.kitchen_lead.pk}/assignments/"
        response = self.client.post(url, {"user": self.eve.pk})
        self.assertContains(response, "Eve: Circle Rep (Bakery)")

        # Not while the sub-circle has a Circle Lead of its own
        bakery_lead = Assignment.objects.create(
            role=bakery.roles.get(core_role="lead"),
            user=self.bob,
            starts_on=dt.date(2026, 1, 1),
        )
        self.client.post(url, {"user": self.eve.pk})
        self.assertTrue(
            Assignment.objects.filter(role=self.kitchen_lead, user=self.eve).exists()
        )

        # Until it ends
        self.client.force_login(self.bob)
        end = f"/assignments/{bakery_lead.pk}/end/"
        response = self.client.post(end)
        self.assertContains(response, "Eve: Circle Rep (Bakery)")
        self.assertContains(response, "Remove and end them")
        bakery_lead.refresh_from_db()
        self.assertIsNone(bakery_lead.ends_on)
        self.client.post(end, {"end_reps": "1"})
        bakery_lead.refresh_from_db()
        representing.refresh_from_db()
        self.assertEqual(
            (bakery_lead.ends_on, representing.ends_on),
            (dt.date(2026, 12, 1), dt.date(2026, 12, 1)),
        )

    def test_circle_rep_leading_after_a_deactivation(self):
        """Nobody to warn: the Circle Rep's assignment ends right away, also
        when deactivated in the admin (inactive people don't lead)"""
        from django.urls import reverse

        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        Assignment.objects.create(
            role=bakery.roles.get(core_role="lead"), user=self.ada
        )
        representing = Assignment.objects.create(
            role=bakery.roles.get(core_role="rep"),
            user=self.bob,  # The kitchen's Circle Lead
            starts_on=dt.date(2026, 1, 1),
        )
        self.client.force_login(User.objects.create_superuser("root@example.com"))
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("admin:accounts_user_change", args=[self.ada.pk]),
                {"email": self.ada.email, "full_name": self.ada.full_name},
            )
        self.assertEqual(response.status_code, 302)
        # Mails only to people still there
        self.assertNotIn(self.ada.email, [m.to[0] for m in mail.outbox])
        representing.refresh_from_db()
        self.assertEqual(representing.ends_on, dt.date(2026, 12, 1))

    def test_resigning_from_elected_roles(self):
        """Circle Leads end assignments of elected roles (resigning, 1.4.1),
        they don't assign them"""
        facilitator = self.kitchen.roles.get(core_role="facilitator")
        rep = self.kitchen.roles.get(core_role="rep")
        started = dt.date(2026, 1, 1)
        held = Assignment.objects.create(
            role=facilitator, user=self.eve, starts_on=started
        )
        representing = Assignment.objects.create(
            role=rep, user=self.ada, starts_on=started
        )
        Assignment.objects.create(role=self.kitchen, user=self.ada, starts_on=started)
        self.client.force_login(self.bob)  # The kitchen's Circle Lead
        response = self.client.get(f"/roles/{facilitator.pk}/assignments/")
        self.assertContains(response, f"/assignments/{held.pk}/end/")
        self.assertNotContains(response, "Assign somebody")
        self.assertEqual(
            self.client.post(
                f"/roles/{facilitator.pk}/assignments/", {"user": self.ada.pk}
            ).status_code,
            403,
        )
        self.client.post(f"/assignments/{held.pk}/end/")
        self.client.post(f"/assignments/{representing.pk}/end/")
        held.refresh_from_db()
        representing.refresh_from_db()
        self.assertEqual(
            (held.ends_on, representing.ends_on),
            (dt.date(2026, 12, 1), dt.date(2026, 12, 1)),
        )
        # The Rep leaves the kitchen's role in the super-circle too
        self.assertFalse(
            Assignment.objects
            .current()
            .filter(role=self.kitchen, user=self.ada)
            .exists()
        )
        self.client.force_login(self.eve)
        self.assertEqual(
            self.client.post(f"/assignments/{held.pk}/end/").status_code, 404
        )
