from django.contrib import admin
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from governance.accounts.models import APIToken, User
from governance.meetings.models import AgendaItem, Election, Meeting, Tension
from governance.proposals.models import Proposal, Response
from governance.roles.models import (
    Accountability,
    Assignment,
    ChecklistItem,
    Domain,
    Link,
    Metric,
    Policy,
    Role,
)


class AdminTest(TestCase):
    def test_all_models(self):
        """Every model is in the admin, its pages work"""
        ada = User.objects.create_superuser("ada@example.com", full_name="Ada")
        self.client.force_login(ada)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Accountability.objects.create(role=cook, text="Cooking")
        Domain.objects.create(role=cook, text="The fridge")
        Assignment.objects.create(role=cook, user=ada)
        Policy.objects.create(role=kitchen, title="Clean up")
        Metric.objects.create(role=cook, description="Soups")
        ChecklistItem.objects.create(role=cook, description="Stove off")
        Link.objects.create(role=cook, title="Tasks", url="https://example.com")
        APIToken.create_for(user=ada, title="gov", access="read")
        proposal = Proposal.objects.create(
            circle=kitchen, proposer=ada, tension="Soup", created_at=timezone.now()
        )
        Response.objects.create(proposal=proposal, user=ada, kind="comment")
        meeting = Meeting.objects.create(circle=kitchen, kind=Meeting.GOVERNANCE)
        AgendaItem.objects.create(meeting=meeting, position=1, label="Bread")
        Election.objects.create(
            meeting=meeting, role=cook, user=ada, term_ends_on=timezone.localdate()
        )

        for model, model_admin in admin.site._registry.items():
            opts = model._meta
            with self.subTest(model=opts.label):
                url = reverse(f"admin:{opts.app_label}_{opts.model_name}_changelist")
                self.assertEqual(self.client.get(url).status_code, 200)
                if model_admin.search_fields:
                    response = self.client.get(url, {"q": "a"})
                    self.assertEqual(response.status_code, 200)
                if model_admin.has_add_permission(self.client.request().wsgi_request):
                    add = reverse(f"admin:{opts.app_label}_{opts.model_name}_add")
                    self.assertEqual(self.client.get(add).status_code, 200)
                obj = model.objects.first()
                if obj is not None:
                    change = reverse(
                        f"admin:{opts.app_label}_{opts.model_name}_change",
                        args=[obj.pk],
                    )
                    self.assertEqual(self.client.get(change).status_code, 200)

        # All models of the project are registered
        from django.apps import apps

        ours = {m for m in apps.get_models() if m.__module__.startswith("governance.")}
        self.assertEqual(ours - set(admin.site._registry), set())

    def test_private(self):
        """Admins don't read others' private tensions and drafts in the
        admin either, like on the pages (decided 2026-11-28)"""
        ada = User.objects.create_superuser("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        tension = Tension.objects.create(
            circle=kitchen, owner=bob, title="Secret title", is_private=True
        )
        draft = Proposal.objects.create(
            circle=kitchen,
            proposer=bob,
            tension="Secret draft",
            created_at=timezone.now(),
        )
        response = Response.objects.create(
            proposal=draft, user=bob, kind="comment", text="Secret comment"
        )
        self.client.force_login(ada)
        for obj, text in [
            (tension, "Secret title"),
            (draft, "Secret draft"),
            (response, "Secret comment"),
        ]:
            opts = obj._meta
            with self.subTest(model=opts.label):
                url = reverse(f"admin:{opts.app_label}_{opts.model_name}_changelist")
                self.assertNotContains(self.client.get(url), text)
                change = reverse(
                    f"admin:{opts.app_label}_{opts.model_name}_change", args=[obj.pk]
                )
                self.assertEqual(self.client.get(change).status_code, 302)

    def test_read_only_unless_opted_in(self):
        """Only people are added and changed in the admin, API tokens deleted;
        the rest changes through the app's pages"""
        ada = User.objects.create_superuser("ada@example.com", full_name="Ada")
        request = self.client.request().wsgi_request
        request.user = ada
        rights = {
            model._meta.label: {
                right
                for right in ["add", "change", "delete"]
                if getattr(model_admin, f"has_{right}_permission")(request)
            }
            | {
                f"inline:{inline.model._meta.label}"
                for inline in model_admin.get_inline_instances(request)
                if inline.has_change_permission(request)
            }
            for model, model_admin in admin.site._registry.items()
        }
        self.assertEqual(
            {label: r for label, r in rights.items() if r},
            {
                "accounts.User": {"add", "change"},
                "accounts.APIToken": {"delete"},
            },
        )

        token, _key = APIToken.create_for(user=ada, title="gov", access="read")
        self.client.force_login(ada)
        role = Role.objects.create(name="Kitchen", is_circle=True)
        response = self.client.post(
            reverse("admin:roles_role_change", args=[role.pk]), {"name": "Pantry"}
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            reverse("admin:accounts_apitoken_delete", args=[token.pk]),
            {"post": "yes"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(APIToken.objects.exists())


class DeactivateTest(TestCase):
    def test_deactivating_ends_the_assignments(self):
        """People leaving don't keep their roles nor their API tokens; their
        proposals stay"""
        import datetime as dt

        from governance.roles.assignments import sync_circle_role_leads

        admin_user = User.objects.create_superuser("root@example.com")
        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        since = dt.date(2026, 1, 1)
        Assignment.objects.create(role=cook, user=eve, starts_on=since)
        Assignment.objects.create(
            role=bakery.roles.get(core_role="lead"), user=eve, starts_on=since
        )
        sync_circle_role_leads(bakery, since)
        self.assertTrue(Assignment.objects.current().filter(role=bakery).exists())
        published = Proposal.objects.create(
            circle=kitchen,
            proposer=eve,
            tension="Soup",
            status=Proposal.PUBLISHED,
            created_at=timezone.now(),
        )
        APIToken.create_for(user=eve, title="gov", access="write")

        self.client.force_login(admin_user)
        response = self.client.post(
            reverse("admin:accounts_user_change", args=[eve.pk]),
            {
                "email": eve.email,
                "full_name": eve.full_name,
                "short_name": "",
                "language": "",
                "notify_all": "",
                "is_admin": "",
                "glassfrog_id": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        eve.refresh_from_db()
        self.assertFalse(eve.is_active)
        self.assertFalse(Assignment.objects.current().filter(user=eve).exists())
        # Leading the bakery made her hold the bakery's role in the kitchen
        self.assertFalse(Assignment.objects.current().filter(role=bakery).exists())
        published.refresh_from_db()
        self.assertEqual(published.status, Proposal.PUBLISHED)
        # Nor their API tokens: reactivated, old scripts don't work again
        self.assertFalse(APIToken.objects.filter(user=eve).exists())


class AdminLinkTest(TestCase):
    def test_menu_links_the_admin_for_staff(self):
        """The menu of one's name leads admins to the Django admin"""
        url = reverse("admin:index")
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.client.force_login(ada)
        self.assertNotContains(self.client.get(reverse("help")), f'href="{url}"')
        ada.is_admin = True
        ada.save()
        self.assertContains(self.client.get(reverse("help")), f'href="{url}"')


class DeleteUserTest(TestCase):
    def test_only_without_traces(self):
        """Admins delete people added by mistake, nobody who did anything:
        roles, proposals, meetings, changes in the audit log"""
        from governance.accounts.middleware import set_user_name
        from governance.audit.models import LoggedAction

        LoggedAction.objects.all().delete()
        root = User.objects.create_superuser("root@example.com")
        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        APIToken.create_for(user=eve, title="gov", access="read")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        Assignment.objects.create(role=kitchen, user=bob).delete()  # Audited
        carl = User.objects.create_user("carl@example.com", full_name="Carl")
        set_user_name(carl)
        Link.objects.create(role=kitchen, title="Tasks", url="https://example.com")
        set_user_name("tests")
        dan = User.objects.create_user("dan@example.com", full_name="Dan")
        meeting = Meeting.objects.create(circle=kitchen, kind=Meeting.TACTICAL)
        meeting.attendees.add(dan)

        self.client.force_login(root)
        for user, status in [(bob, 403), (carl, 403), (dan, 403), (eve, 302)]:
            with self.subTest(user=user):
                url = reverse("admin:accounts_user_delete", args=[user.pk])
                response = self.client.post(url, {"post": "yes"})
                self.assertEqual(response.status_code, status)
        self.assertEqual(
            set(User.objects.values_list("email", flat=True)),
            {
                "root@example.com",
                "bob@example.com",
                "carl@example.com",
                "dan@example.com",
            },
        )
        self.assertFalse(APIToken.objects.exists())
        # Not in bulk
        response = self.client.get(reverse("admin:accounts_user_changelist"))
        self.assertNotContains(response, "delete_selected")


class DeactivateLockingTest(TestCase):
    def test_locks_and_ends_each_assignment_once(self):
        """Deactivating waits for adoptions running at the same moment, like
        the assignment views, and ends each assignment once"""
        import datetime as dt
        from unittest.mock import patch

        from governance.roles.assignments import (
            end_assignments_of,
            sync_circle_role_leads,
        )

        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        since = dt.date(2026, 1, 1)
        Assignment.objects.create(
            role=bakery.roles.get(core_role="lead"), user=eve, starts_on=since
        )
        sync_circle_role_leads(bakery, since)

        ended = []
        end = Assignment.end

        def counting(assignment, day):
            ended.append(assignment.pk)
            end(assignment, day)

        with (
            patch("governance.roles.assignments.lock_structure") as lock,
            patch.object(Assignment, "end", counting),
        ):
            end_assignments_of(eve, timezone.localdate())
        lock.assert_called_once()
        self.assertEqual(len(ended), len(set(ended)))
        self.assertFalse(Assignment.objects.current().filter(user=eve).exists())
