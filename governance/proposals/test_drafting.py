import datetime as dt

import time_machine
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.proposals.instructions import ProposalError, adopt, problems
from governance.proposals.models import Proposal
from governance.roles.models import Accountability, Assignment, Domain, Policy, Role


@time_machine.travel(dt.datetime(2026, 12, 1, 12), tick=False)
class DraftingTest(TestCase):
    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user("bob@example.com", full_name="Bob")
        self.kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        self.kitchen.create_core_roles()
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        self.cooking = Accountability.objects.create(role=self.cook, text="Cooking")
        self.frying = Accountability.objects.create(
            role=self.cook, text="Frying", position=1
        )
        self.tea = Policy.objects.create(role=self.kitchen, title="Tea", body="Always")
        Assignment.objects.create(
            role=self.cook, user=self.ada, starts_on=dt.date(2026, 1, 1)
        )
        self.client.force_login(self.ada)

    def draft(self):
        response = self.client.post(
            f"/roles/{self.kitchen.pk}/proposals/new/",
            {"role": self.cook.pk, "tension": "No bread"},
        )
        proposal = Proposal.objects.latest("pk")
        self.assertRedirects(response, proposal.get_absolute_url())
        return proposal

    def test_create_and_permissions(self):
        self.assertContains(
            self.client.get(f"/roles/{self.kitchen.pk}/"), "New proposal"
        )
        response = self.client.get(f"/roles/{self.kitchen.pk}/proposals/new/")
        self.assertContains(response, "Continue")
        self.assertContains(response, "## An example of a past or current situation")
        # Core roles apart from the others, also the unfilled Secretary
        # filled as Facilitator (5.3.6)
        facilitator = self.kitchen.roles.get(core_role="facilitator")
        secretary = self.kitchen.roles.get(core_role="secretary")
        Assignment.objects.create(role=facilitator, user=self.ada)
        response = self.client.get(f"/roles/{self.kitchen.pk}/proposals/new/")
        self.assertContains(
            response,
            f'<optgroup label="Roles"><option value="{self.cook.pk}">Cook</option>'
            f'</optgroup><optgroup label="Core roles"><option value="{facilitator.pk}">'
            f'Facilitator</option><option value="{secretary.pk}">Secretary</option>'
            "</optgroup>",
            html=True,
        )
        Assignment.objects.filter(role=facilitator).delete()
        # The proposer chooses the role, none is preselected
        self.assertContains(response, '<option value="" selected>', html=False)
        self.assertNotContains(response, f'<option value="{self.cook.pk}" selected>')
        proposal = self.draft()
        self.assertEqual(
            (proposal.circle, proposal.proposer, proposal.status, proposal.tension),
            (self.kitchen, self.ada, Proposal.DRAFT, "No bread"),
        )
        self.assertContains(self.client.get(proposal.get_absolute_url()), "Add a role")
        self.client.post(
            f"/proposals/{proposal.pk}/tension/",
            {"role": self.cook.pk, "tension": "No tea"},
        )
        proposal.refresh_from_db()
        self.assertEqual(proposal.tension, "No tea")

        # Bob isn't a member of the kitchen, and the draft isn't his
        self.client.force_login(self.bob)
        self.assertEqual(
            self.client.get(f"/roles/{self.kitchen.pk}/proposals/new/").status_code,
            403,
        )
        self.assertEqual(
            self.client.get(f"/proposals/{proposal.pk}/roles/new/").status_code, 404
        )  # Drafts are private
        Proposal.objects.update(status=Proposal.PUBLISHED)
        self.assertEqual(
            self.client.get(f"/proposals/{proposal.pk}/roles/new/").status_code, 403
        )

        self.client.force_login(self.ada)
        Proposal.objects.update(status=Proposal.DRAFT)
        # Asked first, e.g. in a modal
        self.assertContains(
            self.client.get(f"/proposals/{proposal.pk}/delete/"), "Delete the draft"
        )
        self.assertTrue(Proposal.objects.exists())
        response = self.client.post(f"/proposals/{proposal.pk}/delete/")
        self.assertRedirects(response, f"/roles/{self.kitchen.pk}/")
        self.assertFalse(Proposal.objects.exists())

    def test_move_in_the_meeting(self):
        """Opened in the meeting's panel, moving roles leads back into the
        meeting, not to the proposal's page"""
        proposal = self.draft()
        url = f"/proposals/{proposal.pk}/move/"
        response = self.client.get(url)
        self.assertContains(response, f'href="{proposal.get_absolute_url()}"')
        response = self.client.get(f"{url}?next=/meetings/1/")
        self.assertNotContains(response, f'href="{proposal.get_absolute_url()}"')
        self.assertRegex(
            response.content.decode(), r'href="/meetings/1/"\s+data-in-meeting'
        )

    def test_proposer_roles(self):
        from governance.roles.permissions import proposer_roles

        baker = Role.objects.create(name="Baker", circle=self.kitchen)
        waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        Assignment.objects.create(role=waiter, user=self.bob)
        # Ada proposes from her own role only
        self.assertEqual(list(proposer_roles(self.ada, self.kitchen)), [self.cook])
        response = self.client.post(
            f"/roles/{self.kitchen.pk}/proposals/new/",
            {"role": waiter.pk, "tension": "Not mine"},
        )
        self.assertEqual(response.status_code, 200)  # Not a valid choice
        self.assertFalse(Proposal.objects.exists())
        # The Circle Lead also from the roles nobody holds (and their own)
        lead = self.kitchen.roles.get(core_role="lead")
        Assignment.objects.create(role=lead, user=self.bob)
        self.assertEqual(
            set(proposer_roles(self.bob, self.kitchen)),
            {lead, waiter, baker}
            | set(
                self.kitchen.roles.filter(core_role__in=["facilitator", "secretary"])
            ),
        )
        proposal = self.draft()
        self.assertEqual(proposal.role, self.cook)
        self.assertContains(
            self.client.get(proposal.get_absolute_url()), "from the role"
        )

    def test_add_role(self):
        proposal = self.draft()
        response = self.client.post(
            f"/proposals/{proposal.pk}/roles/new/",
            {
                "name": "Baker",
                "purpose": "Bread",
                # One field per text, which may have several lines; an empty
                # one and gaps don't matter
                "new_accountabilities-0": "Baking",
                "new_accountabilities-1": "",
                "new_accountabilities-3": "Selling bread\r\nand rolls",
                "new_domains-0": "The oven",
            },
        )
        self.assertRedirects(response, proposal.get_absolute_url())
        proposal.refresh_from_db()
        self.assertEqual(
            [i["path"] for i in proposal.instructions],
            [
                "/roles/n1",
                "/roles/n1/name",
                "/roles/n1/aim",
                # Domains first, like on the role's page
                "/roles/n1/domains/n2/description",
                "/roles/n1/accountabilities/n3/description",
                "/roles/n1/accountabilities/n4/description",
            ],
        )
        self.assertEqual(proposal.instructions[-1]["value"], "Selling bread\nand rolls")
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "Baker")
        self.assertContains(response, "Selling bread")
        self.assertContains(response, f"/proposals/{proposal.pk}/roles/n1/")

        # Editing it again
        response = self.client.get(f"/proposals/{proposal.pk}/roles/n1/")
        self.assertContains(response, "Selling bread")
        self.client.post(
            f"/proposals/{proposal.pk}/roles/n1/",
            {"name": "Baker", "purpose": "", "new_accountabilities-0": "Baking"},
        )
        proposal.refresh_from_db()
        self.assertEqual(len(proposal.instructions), 3)
        self.assertEqual(problems(proposal), [])

        adopt(proposal)
        baker = Role.objects.get(name="Baker")
        self.assertEqual(baker.circle, self.kitchen)
        self.assertEqual(
            list(baker.accountabilities.values_list("text", flat=True)), ["Baking"]
        )
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.ADOPTED)
        self.assertEqual(proposal.instructions[0]["path"], f"/roles/{baker.pk}")
        self.assertEqual(proposal.names, {f"roles/{baker.pk}": "Baker"})
        self.assertEqual(list(proposal.roles.all()), [baker])
        self.assertContains(
            self.client.get(proposal.get_absolute_url()), f'href="/roles/{baker.pk}/"'
        )
        with self.assertRaises(ProposalError):
            adopt(proposal)

    def test_anchor_circle_changes_its_own_purpose(self):
        """The kitchen is the anchor circle here (constitution 1.3.3)"""
        proposal = self.draft()
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(
            response, f"/proposals/{proposal.pk}/roles/{self.kitchen.pk}/"
        )
        self.client.post(
            f"/proposals/{proposal.pk}/roles/{self.kitchen.pk}/",
            {
                "name": "Kitchen",
                "purpose": "Food for all",
                "new_accountabilities-0": "Feeding",
            },
        )
        proposal.refresh_from_db()
        adopt(proposal)
        self.kitchen.refresh_from_db()
        self.assertEqual(self.kitchen.purpose, "Food for all")
        self.assertEqual(
            list(self.kitchen.accountabilities.values_list("text", flat=True)),
            ["Feeding"],
        )

        # It isn't removed, turned into a role or moved
        sub = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        for instructions in [
            [{"op": "remove", "path": f"/roles/{self.kitchen.pk}"}],
            [{"op": "remove", "path": f"/roles/{self.kitchen.pk}/supporting_circle"}],
            [
                {
                    "op": "move",
                    "from": f"/roles/{self.kitchen.pk}",
                    "path": f"/roles/{sub.pk}/supporting_circle/roles/{self.kitchen.pk}",
                }
            ],
        ]:
            other = Proposal.objects.create(
                circle=self.kitchen,
                proposer=self.ada,
                tension="x",
                created_at=proposal.created_at,
                instructions=instructions,
            )
            self.assertTrue(problems(other), instructions)
        # A sub-circle's purpose is still governed by its super-circle
        other = Proposal.objects.create(
            circle=sub,
            proposer=self.ada,
            tension="x",
            created_at=proposal.created_at,
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{sub.pk}/aim",
                    "original_value": "",
                    "value": "Bread",
                }
            ],
        )
        self.assertTrue(problems(other))

    def test_change_role(self):
        proposal = self.draft()
        url = f"/proposals/{proposal.pk}/roles/{self.cook.pk}/"
        self.client.post(
            url,
            {
                "name": "Chef",
                "purpose": "",
                f"accountabilities-{self.cooking.pk}": "Cooking food",
                f"accountabilities-{self.frying.pk}": "",
                "new_accountabilities-0": "Tasting",
            },
        )
        proposal.refresh_from_db()
        self.assertEqual(
            [(i["op"], i["path"]) for i in proposal.instructions],
            [
                ("test", f"/roles/{self.cook.pk}"),
                ("replace", f"/roles/{self.cook.pk}/name"),
                (
                    "replace",
                    (
                        f"/roles/{self.cook.pk}/accountabilities/"
                        f"{self.cooking.pk}/description"
                    ),
                ),
                ("remove", f"/roles/{self.cook.pk}/accountabilities/{self.frying.pk}"),
                ("add", f"/roles/{self.cook.pk}/accountabilities/n1/description"),
            ],
        )
        self.assertEqual(proposal.names, {f"roles/{self.cook.pk}": "Cook"})
        # The form shows the proposed values
        response = self.client.get(url)
        self.assertContains(response, 'value="Chef"')
        self.assertContains(response, "Tasting")
        self.assertContains(
            response, "Emptying an accountability or domain removes it."
        )
        # A removed text stays to read, with the checkbox removing it checked
        form = response.context["form"]
        self.assertEqual(form[f"accountabilities-{self.frying.pk}"].initial, "Frying")
        self.assertTrue(form[f"accountabilities-{self.frying.pk}-remove"].initial)
        data = {
            field.name: field.initial for field in form if field.initial is not False
        }
        self.client.post(url, data)
        proposal.refresh_from_db()
        self.assertIn(
            ("remove", f"/roles/{self.cook.pk}/accountabilities/{self.frying.pk}"),
            [(i["op"], i["path"]) for i in proposal.instructions],
        )

        # Somebody changed the role in the meantime
        Accountability.objects.filter(pk=self.cooking.pk).update(text="Cooking!")
        self.assertContains(
            self.client.get(proposal.get_absolute_url()),
            "has been changed since the proposal was drafted",
        )
        with self.assertRaises(ProposalError):
            adopt(proposal)
        self.cook.refresh_from_db()
        self.assertEqual(self.cook.name, "Cook")  # Nothing applied
        self.assertEqual(Accountability.objects.filter(role=self.cook).count(), 2)

        Accountability.objects.filter(pk=self.cooking.pk).update(text="Cooking")
        adopt(proposal)
        self.cook.refresh_from_db()
        self.assertEqual(self.cook.name, "Chef")
        self.assertEqual(
            list(self.cook.accountabilities.values_list("text", flat=True)),
            ["Cooking food", "Tasting"],
        )

    def test_removed_meanwhile(self):
        """The proposal changes an accountability removed in the meantime:
        the form offers its text as a new one between conflict markers, the
        secretary keeps it or drops it, it doesn't disappear unnoticed"""
        proposal = self.draft()
        url = f"/proposals/{proposal.pk}/roles/{self.cook.pk}/"
        self.client.post(
            url,
            {
                "name": "Chef",
                f"accountabilities-{self.cooking.pk}": "Cooking meals",
                f"accountabilities-{self.frying.pk}": "Frying",
                "new_accountabilities-0": "Tasting",
            },
        )
        self.cooking.delete()  # E.g. by a proposal adopted in the meeting

        form = self.client.get(url).context["form"]
        self.assertEqual(form["new_accountabilities-0"].initial, "Tasting")
        self.assertEqual(
            form["new_accountabilities-1"].initial,
            "<<<<<<< removed in the meantime\n=======\nCooking meals\n>>>>>>> proposal",
        )
        self.assertIn(
            "Changed in the meantime", form["new_accountabilities-1"].help_text
        )
        self.assertEqual(form["new_accountabilities-2"].initial, "")
        data = {field.name: field.initial for field in form}
        form = self.client.post(url, data).context["form"]
        self.assertEqual(set(form.errors), {"new_accountabilities-1"})

        data["new_accountabilities-1"] = "Cooking meals"  # Kept
        self.client.post(url, data)
        proposal.refresh_from_db()
        self.assertEqual(problems(proposal), [])
        adopt(proposal)
        self.assertEqual(
            list(self.cook.accountabilities.values_list("text", flat=True)),
            ["Frying", "Tasting", "Cooking meals"],
        )

    def form_data(self, url):
        form = self.client.get(url).context["form"]
        return {
            field.name: field.initial
            for field in form
            if field.initial not in {False, None}
        }

    def test_stale_form(self):
        """A form opened before a change was adopted doesn't undo it: what
        it showed unchanged stays as changed meanwhile, texts added
        meanwhile stay, changed differently it's merged like amendments"""
        proposal = self.draft()
        url = f"/proposals/{proposal.pk}/roles/{self.cook.pk}/"
        data = self.form_data(url)
        # Adopted meanwhile
        Role.objects.filter(pk=self.cook.pk).update(name="Chef")
        Accountability.objects.filter(pk=self.cooking.pk).update(text="Cooking!")
        Accountability.objects.create(role=self.cook, text="Stewing", position=2)
        self.client.post(url, data | {"new_accountabilities-0": "Tasting"})
        proposal.refresh_from_db()
        self.assertEqual(
            [(i["op"], i.get("value")) for i in proposal.instructions],
            [("test", None), ("add", "Tasting")],
        )

        # Changed differently: merged before saving
        proposal.instructions = []
        proposal.save()
        data = self.form_data(url)
        Accountability.objects.filter(pk=self.cooking.pk).update(text="Cooking?")
        Role.objects.filter(pk=self.cook.pk).update(name="Baker")
        response = self.client.post(
            url,
            data
            | {
                "name": "Cook",
                f"accountabilities-{self.cooking.pk}": "Cooking food",
            },
        )
        form = response.context["form"]
        self.assertEqual(
            set(form.errors), {"name_merged", f"accountabilities-{self.cooking.pk}"}
        )
        self.assertEqual(
            form[f"accountabilities-{self.cooking.pk}"].value(),
            "<<<<<<< currently\nCooking?\n=======\nCooking food\n>>>>>>> proposal",
        )
        self.assertIn("currently: Baker", form["name"].help_text)
        proposal.refresh_from_db()
        self.assertEqual(proposal.instructions, [])
        data = {field.name: field.value() for field in form} | {
            "name_merged": "on",
            f"accountabilities-{self.cooking.pk}": "Cooking food",
        }
        self.client.post(url, data)
        proposal.refresh_from_db()
        self.assertEqual(problems(proposal), [])
        self.assertEqual(
            [i.get("original_value") for i in proposal.instructions],
            [None, "Baker", "Cooking?"],
        )

    def test_stale_policy_form(self):
        proposal = self.draft()
        url = f"/proposals/{proposal.pk}/policies/{self.tea.pk}/"
        data = self.form_data(url)
        Policy.objects.filter(pk=self.tea.pk).update(body="Never")
        self.client.post(url, data | {"title": "Green tea"})
        proposal.refresh_from_db()
        self.assertEqual(
            [(i["op"], i["path"].rsplit("/", 1)[1]) for i in proposal.instructions],
            [("test", str(self.tea.pk)), ("replace", "title")],
        )
        data = self.form_data(url)
        Policy.objects.filter(pk=self.tea.pk).update(body="Rarely")
        form = self.client.post(url, data | {"body": "Often"}).context["form"]
        self.assertEqual(set(form.errors), {"body"})

    def test_undo_and_remove(self):
        proposal = self.draft()
        self.client.post(
            f"/proposals/{proposal.pk}/roles/{self.cook.pk}/",
            {
                "name": "Chef",
                f"accountabilities-{self.cooking.pk}": "Cooking meals",
                f"accountabilities-{self.frying.pk}": "Frying",
            },
        )
        # The role's changes in one group, edited and discarded together;
        # discarding is confirmed first
        undo = f"/proposals/{proposal.pk}/roles/{self.cook.pk}/undo/"
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, undo, count=1)
        self.assertContains(
            response, '<span class="visually-hidden">Edit</span>', count=1
        )
        response = self.client.get(undo)
        self.assertContains(response, "Discard the changes to Cook?")
        self.assertContains(
            response, "The proposal loses its 2 changes: Name, Accountability."
        )
        proposal.refresh_from_db()
        self.assertEqual(len(proposal.names), 1)
        self.client.post(undo)
        proposal.refresh_from_db()
        self.assertEqual((proposal.instructions, proposal.names), ([], {}))
        self.assertEqual(self.client.get(undo).status_code, 404)

        self.client.post(f"/proposals/{proposal.pk}/roles/{self.cook.pk}/remove/")
        self.client.post(f"/proposals/{proposal.pk}/policies/{self.tea.pk}/remove/")
        proposal.refresh_from_db()
        self.assertEqual(
            [i["op"] for i in proposal.instructions], ["test", "remove"] * 2
        )
        # The removed policy's title and text struck through
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "Tea")
        self.assertContains(response, "<p>Always</p>")
        adopt(proposal)
        self.cook.refresh_from_db()
        self.tea.refresh_from_db()
        self.assertEqual(self.cook.archived_on, dt.date(2026, 12, 1))
        self.assertEqual(self.tea.archived_on, dt.date(2026, 12, 1))
        self.assertEqual(Assignment.objects.get().ends_on, dt.date(2026, 12, 1))

    def test_policies(self):
        proposal = self.draft()
        self.client.post(
            f"/proposals/{proposal.pk}/policies/new/",
            {"title": "Bread", "body": "Daily"},
        )
        self.client.post(
            f"/proposals/{proposal.pk}/policies/{self.tea.pk}/",
            {"title": "Tea", "body": "Often"},
        )
        proposal.refresh_from_db()
        # The new policy's title and text without labels, the changed ones
        # as a diff without badges
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "<p>Bread</p>")
        self.assertNotContains(response, "Policy text")
        self.assertContains(response, '<del class="wb-diff-del">Always</del>')
        self.assertNotContains(response, '<span class="badge wb-tone-info">Text</span>')
        url = f"/proposals/{proposal.pk}/policies/{self.tea.pk}/"
        self.assertContains(self.client.get(url), "Often")
        self.assertNotContains(self.client.get(url), "Changed in the meantime")
        # Changed in the meantime: both versions, the title needs no merging
        Policy.objects.filter(pk=self.tea.pk).update(body="<b>Never</b>")
        response = self.client.get(url)
        self.assertContains(response, "&lt;b&gt;Never&lt;/b&gt;\n=======\nOften")
        self.assertNotIn("title_merged", response.context["form"].fields)
        Policy.objects.filter(pk=self.tea.pk).update(body=self.tea.body)
        adopt(proposal)
        self.tea.refresh_from_db()
        self.assertEqual(self.tea.body, "Often")
        bread = Policy.objects.get(title="Bread")
        self.assertEqual((bread.role, bread.body), (self.kitchen, "Daily"))

    def test_new_keys_only_of_the_proposal(self):
        """A new role or policy is edited only once the proposal adds it,
        not under any key in the address"""
        proposal = self.draft()
        for kind in ["roles", "policies"]:
            with self.subTest(kind=kind):
                url = f"/proposals/{proposal.pk}/{kind}/n1/"
                self.assertEqual(self.client.get(url).status_code, 403)
                proposal.instructions = [{"op": "add", "path": f"/{kind}/n1"}]
                proposal.save()
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_core_roles_stay_as_defined(self):
        """No accountabilities or domains besides the constitution's, not
        only for the Circle Lead (decided 2026-11-07)"""
        proposal = self.draft()
        for core_role in ["facilitator", "secretary"]:  # No Rep in the anchor
            with self.subTest(core_role=core_role):
                role = self.kitchen.roles.get(core_role=core_role)
                url = f"/proposals/{proposal.pk}/roles/{role.pk}/"
                self.assertNotContains(
                    self.client.get(proposal.get_absolute_url()), url
                )
                self.assertEqual(self.client.get(url).status_code, 403)
                proposal.instructions = [
                    {
                        "op": "add",
                        "path": f"/roles/{role.pk}/domains/n1/description",
                        "value": "The minutes",
                    },
                ]
                self.assertEqual(
                    problems(proposal),
                    [
                        (
                            "Core roles get no accountabilities or domains besides"
                            " the constitution's."
                        )
                    ],
                )

    def test_circle_lead_stays_as_defined(self):
        lead = self.kitchen.roles.get(core_role="lead")
        proposal = self.draft()
        self.assertNotContains(
            self.client.get(proposal.get_absolute_url()),
            f"/proposals/{proposal.pk}/roles/{lead.pk}/",
        )
        self.assertEqual(
            self.client.get(f"/proposals/{proposal.pk}/roles/{lead.pk}/").status_code,
            403,
        )
        proposal.instructions = [
            {
                "op": "add",
                "path": f"/roles/{lead.pk}/accountabilities/n1/description",
                "value": "Hiring",
            },
        ]
        self.assertEqual(
            problems(proposal),
            [
                (
                    "Core roles get no accountabilities or domains besides the"
                    " constitution's."
                )
            ],
        )

    def test_constitution(self):
        lead = self.kitchen.roles.get(core_role="lead")
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Rules",
            created_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
            instructions=[
                {"op": "replace", "path": f"/roles/{lead.pk}/name", "value": "Boss"},
                {"op": "remove", "path": f"/roles/{lead.pk}"},
                {"op": "test", "path": f"/roles/{self.kitchen.pk}"},
                {"op": "add", "path": "/roles/n1"},
                {"op": "move", "path": f"/roles/{self.cook.pk}"},
            ],
        )
        self.assertEqual(
            problems(proposal),
            [
                # Once, although two instructions change the Circle Lead
                "The constitution defines Circle Lead.",
                f"The app can't apply /roles/{self.cook.pk} yet.",
                "A new role or policy needs a name.",
            ],
        )

    def test_remove_circle(self):
        """Selected roles and policies move to the super-circle, the rest goes"""
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        cleaner = Role.objects.create(name="Cleaner", circle=bakery)
        oven = Role.objects.create(name="Oven", is_circle=True, circle=bakery)
        heater = Role.objects.create(name="Heater", circle=oven)
        flour = Policy.objects.create(role=bakery, title="Flour")
        noise = Policy.objects.create(role=bakery, title="Noise")
        Assignment.objects.create(role=cleaner, user=self.bob)
        proposal = self.draft()
        self.assertContains(
            self.client.get(proposal.get_absolute_url()),
            f"/proposals/{proposal.pk}/roles/{bakery.pk}/remove-circle/",
        )
        url = f"/proposals/{proposal.pk}/roles/{bakery.pk}/remove-circle/"
        self.assertContains(self.client.get(url), "Baker")
        self.client.post(url, {"roles": [baker.pk], "policies": [flour.pk]})
        self.client.post(
            url, {"roles": [baker.pk], "policies": [flour.pk]}
        )  # Not twice
        proposal.refresh_from_db()
        self.assertEqual(sum(1 for i in proposal.instructions if i["op"] == "move"), 2)
        self.assertContains(self.client.get(proposal.get_absolute_url()), "Bakery")
        adopt(proposal)
        for obj in [baker, cleaner, oven, heater, bakery, flour, noise]:
            obj.refresh_from_db()
        self.assertEqual((baker.circle, baker.archived_on), (self.kitchen, None))
        self.assertEqual((flour.role, flour.archived_on), (self.kitchen, None))
        self.assertTrue(
            all(o.archived_on for o in [cleaner, oven, heater, bakery, noise])
        )
        self.assertFalse(Assignment.objects.current().filter(role=cleaner).exists())
        # Only circles, not the anchor
        other = self.draft()
        for role in [self.cook, self.kitchen]:
            self.assertEqual(
                self.client.get(
                    f"/proposals/{other.pk}/roles/{role.pk}/remove-circle/"
                ).status_code,
                403,
            )

    def test_archived_with_it_list_the_proposal(self):
        """Roles and policies archived inside a removed circle and the core
        roles of a circle turned back list the proposal (their history)"""
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        flour = Policy.objects.create(role=bakery, title="Flour")
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="No bread",
            instructions=[{"op": "remove", "path": f"/roles/{bakery.pk}"}],
            created_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
        )
        adopt(proposal)
        self.assertIn(baker, proposal.roles.all())
        self.assertIn(bakery.roles.get(core_role="secretary"), proposal.roles.all())
        self.assertIn(flour, proposal.policies.all())

        pastry = Role.objects.create(name="Pastry", is_circle=True, circle=self.kitchen)
        pastry.create_core_roles()
        icing = Role.objects.create(name="Icing", circle=pastry)
        proposal = Proposal.objects.create(
            circle=pastry,
            proposer=self.ada,
            tension="No icing",
            created_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
            instructions=[{"op": "remove", "path": f"/roles/{icing.pk}"}],
        )
        adopt(proposal)
        pastry.refresh_from_db()
        self.assertFalse(pastry.is_circle)
        self.assertIn(pastry.roles.get(core_role="secretary"), proposal.roles.all())

    def test_domain_policies_stay(self):
        """A circle's policy regulating one of its domains stays with the
        domain: it isn't moved into a sub-circle or out of one"""
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        pantry = Domain.objects.create(role=self.kitchen, text="Pantry")
        keys = Policy.objects.create(role=self.kitchen, title="Keys", domain=pantry)
        oven = Domain.objects.create(role=bakery, text="Oven")
        heat = Policy.objects.create(role=bakery, title="Heat", domain=oven)
        for instruction in [
            {
                "op": "move",
                "path": f"/roles/{bakery.pk}/supporting_circle/policies/{keys.pk}",
                "from": f"/policies/{keys.pk}",
            },
            {
                "op": "move",
                "path": f"/policies/{heat.pk}",
                "from": f"/circles/{bakery.pk}/policies/{heat.pk}",
            },
        ]:
            proposal = Proposal.objects.create(
                circle=self.kitchen,
                proposer=self.ada,
                tension="Keys",
                created_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
                instructions=[instruction],
            )
            self.assertEqual(len(problems(proposal)), 1)
        # Not offered either
        proposal = self.draft()
        response = self.client.get(f"/proposals/{proposal.pk}/move/")
        self.assertNotContains(response, "Keys")
        self.assertNotContains(response, "Heat")
        response = self.client.get(
            f"/proposals/{proposal.pk}/roles/{bakery.pk}/remove-circle/"
        )
        self.assertNotContains(response, "Heat")

    def test_remove_circle_without_policies(self):
        """The form says when the circle has nothing of a kind to move"""
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        proposal = self.draft()
        response = self.client.get(
            f"/proposals/{proposal.pk}/roles/{bakery.pk}/remove-circle/"
        )
        self.assertContains(response, "Bakery has no policies.")
        self.assertNotContains(response, "Bakery has no roles")

    def test_remove_circle_escapes_name(self):
        """The circle's name in the form's help texts is text, not HTML"""
        bakery = Role.objects.create(
            name="<b>Bakery</b>", is_circle=True, circle=self.kitchen
        )
        bakery.create_core_roles()
        proposal = self.draft()
        response = self.client.get(
            f"/proposals/{proposal.pk}/roles/{bakery.pk}/remove-circle/"
        )
        self.assertNotContains(response, "<b>Bakery</b>")
        self.assertContains(response, "&lt;b&gt;Bakery&lt;/b&gt; has no policies.")

    def test_remove_circle_keeps_moves(self):
        """The form starts with what the proposal moves out of the circle
        already: saving it again doesn't drop those moves"""
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        noise = Policy.objects.create(role=bakery, title="Noise")
        proposal = self.draft()
        self.client.post(
            f"/proposals/{proposal.pk}/move/", {"kind": "policies", "key": noise.pk}
        )
        url = f"/proposals/{proposal.pk}/roles/{bakery.pk}/remove-circle/"
        form = self.client.get(url).context["form"]
        self.assertEqual(
            (form["roles"].initial, form["policies"].initial), ([], [noise.pk])
        )
        self.client.post(url, {"roles": [baker.pk], "policies": [noise.pk]})
        form = self.client.get(url).context["form"]
        self.assertEqual(
            (form["roles"].initial, form["policies"].initial), ([baker.pk], [noise.pk])
        )

    def test_removed_circles_business(self):
        """Removing a circle, or turning it back into a role, withdraws its
        open proposals and ends its running meeting"""
        from governance.meetings.models import Meeting

        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        pastry = Role.objects.create(name="Pastry", is_circle=True, circle=self.kitchen)
        pastry.create_core_roles()
        icing = Role.objects.create(name="Icing", circle=pastry)

        def open_proposal(circle, status):
            return Proposal.objects.create(
                circle=circle,
                proposer=self.bob,
                tension=status,
                status=status,
                created_at=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
            )

        opened = [
            open_proposal(bakery, status)
            for status in [Proposal.DRAFT, Proposal.PUBLISHED, Proposal.IN_MEETING]
        ] + [open_proposal(pastry, Proposal.PUBLISHED)]
        adopted = open_proposal(bakery, Proposal.ADOPTED)
        meeting = Meeting.objects.create(
            circle=bakery,
            kind=Meeting.GOVERNANCE,
            started_at=dt.datetime(2026, 12, 1, 11, tzinfo=dt.UTC),
        )
        meeting.attendees.add(self.bob)
        other = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.TACTICAL,
            started_at=dt.datetime(2026, 12, 1, 11, tzinfo=dt.UTC),
        )

        proposal = self.draft()
        proposal.instructions = [
            {"op": "remove", "path": f"/roles/{bakery.pk}"},
            {
                "op": "move",
                "path": f"/roles/{icing.pk}",
                "from": f"/circles/{pastry.pk}/roles/{icing.pk}",
            },
        ]
        proposal.save()
        with self.captureOnCommitCallbacks(execute=True):
            adopt(proposal)

        for obj in [*opened, adopted, meeting, other, proposal]:
            obj.refresh_from_db()
        self.assertEqual(
            {p.status for p in opened},
            {Proposal.WITHDRAWN},
            [p.tension for p in opened],
        )
        self.assertEqual(adopted.status, Proposal.ADOPTED)
        self.assertEqual(proposal.status, Proposal.ADOPTED)
        self.assertIsNotNone(meeting.ended_at)
        self.assertIsNone(other.ended_at)
        # Its outputs say why it ended
        from django.core import mail

        [outputs] = [m for m in mail.outbox if m.subject.startswith("Outputs")]
        reason = "It ended with Bakery, removed by the proposal No bread."
        self.assertIn(reason, outputs.body)
        self.assertIn(reason, outputs.alternatives[0][0])

    def test_removed_role_inside(self):
        """Proposals for inside a role (its Role Leads' own governance) close
        with the role; one left over isn't adopted into the archived role"""
        inside = Proposal.objects.create(
            circle=self.cook,
            proposer=self.ada,
            tension="Help",
            status=Proposal.PUBLISHED,
            created_at=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
            instructions=[
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Sous"},
            ],
        )
        leftover = Proposal.objects.create(
            circle=self.cook,
            proposer=self.ada,
            tension="Help",
            status=Proposal.ADOPTED,
            created_at=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
            instructions=inside.instructions,
        )
        proposal = self.draft()
        proposal.instructions = [{"op": "remove", "path": f"/roles/{self.cook.pk}"}]
        proposal.save()
        adopt(proposal)
        inside.refresh_from_db()
        self.assertEqual(inside.status, Proposal.WITHDRAWN)

        leftover.status = Proposal.PUBLISHED  # E.g. from before the fix
        self.assertEqual(problems(leftover), ["Cook doesn't exist anymore."])
        with self.assertRaises(ProposalError):
            adopt(leftover)
        self.assertFalse(Role.objects.filter(name="Sous").exists())

    def test_removing_lists_the_roles_inside(self):
        """Removing a role or circle archives everything inside, also what
        was added since the proposal was drafted (no conflict: the circle
        doesn't govern the inside); the proposal lists it"""
        proposal = self.draft()
        proposal.instructions = [{"op": "remove", "path": f"/roles/{self.cook.pk}"}]
        proposal.save()
        # The Role Leads' own governance meanwhile
        sous = Role.objects.create(name="Sous-chef", circle=self.cook)
        Role.objects.filter(pk=self.cook.pk).update(is_circle=True)
        self.cook.refresh_from_db()
        self.cook.create_core_roles()
        Role.objects.create(name="Pastry", circle=sous)
        Role.objects.filter(pk=sous.pk).update(is_circle=True)
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(
            response,
            "Adopting the proposal archives these roles inside the roles or"
            " circles it removes: Pastry, Sous-chef.",
        )
        self.assertEqual(problems(proposal), [])

    def test_turns_back_when_the_meeting_ends(self):
        """A circle losing its last roles in its own meeting turns back when
        the meeting ends: the draft says which policies are archived then"""
        from governance.meetings.models import Meeting
        from governance.proposals.instructions import consequences

        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        Policy.objects.create(role=bakery, title="Noise")
        Meeting.objects.create(
            circle=bakery, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        proposal = Proposal.objects.create(
            circle=bakery,
            proposer=self.ada,
            tension="No more bread",
            created_at=timezone.now(),
            instructions=[{"op": "remove", "path": f"/roles/{baker.pk}"}],
        )
        [circle] = consequences(proposal)["reverting"]
        self.assertEqual(
            (
                circle,
                circle.at_meeting_end,
                [p.title for p in circle.archived_policies],
            ),
            (bakery, True, ["Noise"]),
        )

    def test_circle_without_roles_turns_back(self):
        """Moving or removing a circle's last role turns it back into a role"""
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        Assignment.objects.create(
            role=bakery.roles.get(core_role="secretary"), user=self.bob
        )
        baker = Role.objects.create(name="Baker", circle=bakery)
        noise = Policy.objects.create(role=bakery, title="Noise")
        proposal = self.draft()
        proposal.instructions = [
            {
                "op": "move",
                "path": f"/roles/{baker.pk}",
                "from": f"/circles/{bakery.pk}/roles/{baker.pk}",
            }
        ]
        proposal.names = {
            f"roles/{baker.pk}": "Baker",
            f"circles/{bakery.pk}": "Bakery",
        }
        proposal.save()
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "Bakery loses its last roles")
        # Decided in the same proposal: move them up, or they're archived
        self.assertContains(response, "Its policies are archived: Noise")
        adopt(proposal)
        bakery.refresh_from_db()
        baker.refresh_from_db()
        noise.refresh_from_db()
        self.assertEqual((bakery.is_circle, baker.circle), (False, self.kitchen))
        self.assertIsNotNone(noise.archived_on)
        self.assertIn(noise, proposal.policies.all())
        self.assertFalse(bakery.roles.active().exists())
        self.assertFalse(Assignment.objects.current().filter(user=self.bob).exists())
        proposal.refresh_from_db()
        # Recorded, with the policies archived then
        self.assertEqual(
            proposal.instructions[-2:],
            [
                {"op": "remove", "path": f"/roles/{bakery.pk}/supporting_circle"},
                {"op": "remove", "path": f"/policies/{noise.pk}"},
            ],
        )
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "Turned back into a role")
        self.assertContains(response, "Noise")
        # Its page and its history list the proposal
        self.assertIn(proposal, bakery.changed_by_proposals.all())

        # A circle keeping roles stays a circle
        other = Role.objects.create(name="Pastry", is_circle=True, circle=self.kitchen)
        other.create_core_roles()
        first = Role.objects.create(name="Icing", circle=other)
        Role.objects.create(name="Dough", circle=other)
        proposal = Proposal.objects.create(
            circle=other,
            proposer=self.ada,
            tension="Less icing",
            created_at=proposal.created_at,
            instructions=[{"op": "remove", "path": f"/roles/{first.pk}"}],
        )
        adopt(proposal)
        other.refresh_from_db()
        self.assertTrue(other.is_circle)

    def test_drafted_again_after_restructuring(self):
        """Drafted again, a withdrawn proposal follows the roles it changes
        into the circle they moved to, like open drafts, and leaves the
        proposer's role to choose when they don't hold it anymore"""
        from governance.proposals.process import draft_again, withdraw

        def withdrawn(**kwargs):
            proposal = Proposal.objects.create(
                circle=self.kitchen,
                proposer=self.ada,
                role=self.cook,
                tension="Less frying",
                created_at=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
                **kwargs,
            )
            withdraw(proposal)
            return proposal

        frying = withdrawn(
            instructions=[
                {"op": "test", "path": f"/roles/{self.cook.pk}"},
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/accountabilities/{self.frying.pk}/description",
                    "original_value": "Frying",
                    "value": "Frying less",
                },
            ]
        )
        tea = withdrawn(
            instructions=[
                {
                    "op": "replace",
                    "path": f"/policies/{self.tea.pk}/body",
                    "original_value": "Always",
                    "value": "Mornings",
                },
            ]
        )
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        Role.objects.filter(pk=self.cook.pk).update(circle=bakery)
        draft = draft_again(frying)
        self.assertEqual((draft.circle, draft.role), (bakery, self.cook))

        # Ada left the Cook, holds the Waiter now
        waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        Assignment.objects.filter(user=self.ada).delete()
        Assignment.objects.create(role=waiter, user=self.ada)
        draft = draft_again(tea)
        self.assertEqual((draft.circle, draft.role), (self.kitchen, None))

    def test_not_drafted_again_after_the_circle(self):
        """A proposal withdrawn because its circle turned back into a role
        isn't drafted again there (its changes were about the circle's
        inside, decided 2026-11-29)"""
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        Assignment.objects.create(role=baker, user=self.ada)
        inside = Proposal.objects.create(
            circle=bakery,
            proposer=self.ada,
            role=baker,
            tension="Ovens",
            created_at=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
            instructions=[
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Oven"},
            ],
        )
        proposal = self.draft()
        proposal.instructions = [
            {
                "op": "move",
                "path": f"/roles/{baker.pk}",
                "from": f"/circles/{bakery.pk}/roles/{baker.pk}",
            }
        ]
        proposal.save()
        adopt(proposal)
        inside.refresh_from_db()
        self.assertEqual(inside.status, Proposal.WITHDRAWN)
        response = self.client.get(inside.get_absolute_url())
        self.assertNotContains(response, "Draft again")
        self.client.post(f"/proposals/{inside.pk}/draft-again/")
        self.assertFalse(Proposal.objects.filter(tension="Ovens", status="draft"))

    def test_drafts_withdrawn_with_the_circle_stay_private(self):
        """Drafts withdrawn because their circle was removed stay their
        proposer's, published ones stay visible (decided 2026-11-29)"""
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        Assignment.objects.create(role=baker, user=self.bob)
        draft, _published = (
            Proposal.objects.create(
                circle=bakery,
                proposer=self.bob,
                role=baker,
                tension=tension,
                status=status,
                published_at=timezone.now() if status == Proposal.PUBLISHED else None,
                created_at=timezone.now(),
            )
            for tension, status in [
                ("Secret ovens", Proposal.DRAFT),
                ("Public ovens", Proposal.PUBLISHED),
            ]
        )
        proposal = self.draft()
        proposal.instructions = [{"op": "remove", "path": f"/roles/{bakery.pk}"}]
        proposal.save()
        adopt(proposal)
        draft.refresh_from_db()
        self.assertEqual(draft.status, Proposal.WITHDRAWN)

        # Ada
        self.assertEqual(self.client.get(draft.get_absolute_url()).status_code, 404)
        self.assertEqual(
            self.client.get(f"/api/proposals/{draft.pk}/").status_code, 404
        )
        response = self.client.get("/proposals/?status=withdrawn")
        self.assertNotContains(response, "Secret ovens")
        self.assertContains(response, "Public ovens")
        self.client.force_login(self.bob)
        self.assertContains(self.client.get(draft.get_absolute_url()), "Secret ovens")

    def test_turned_back_circles_items(self):
        """A circle turning back into a role reports the whole circle's items
        itself, in its circle"""
        from governance.roles.models import ChecklistItem

        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        item = ChecklistItem.objects.create(
            role=bakery, description="Ovens off", whole_circle=True
        )
        proposal = self.draft()
        proposal.instructions = [
            {"op": "remove", "path": f"/roles/{bakery.pk}/supporting_circle"}
        ]
        proposal.save()
        adopt(proposal)
        item.refresh_from_db()
        self.assertEqual(item.reported_in, self.kitchen)

    def test_turned_back_circles_strategy(self):
        """A circle turning back into a role loses its strategy: roles have
        none, it doesn't come back with the circle"""
        bakery = Role.objects.create(
            name="Bakery",
            is_circle=True,
            circle=self.kitchen,
            strategy="Sourdough over speed",
        )
        bakery.create_core_roles()
        proposal = self.draft()
        proposal.instructions = [
            {"op": "remove", "path": f"/roles/{bakery.pk}/supporting_circle"}
        ]
        proposal.save()
        adopt(proposal)
        bakery.refresh_from_db()
        self.assertEqual((bakery.is_circle, bakery.strategy), (False, ""))

    def test_circle_turned_back_explicitly(self):
        """Turning a circle back into a role on purpose closes it like
        losing its last roles does: its proposals are withdrawn, its meeting
        ends"""
        from governance.meetings.models import Meeting

        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        other = Proposal.objects.create(
            circle=bakery,
            proposer=self.ada,
            tension="Ovens",
            status=Proposal.PUBLISHED,
            created_at=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        )
        meeting = Meeting.objects.create(
            circle=bakery,
            kind=Meeting.GOVERNANCE,
            started_at=dt.datetime(2026, 12, 1, 11, tzinfo=dt.UTC),
        )
        proposal = self.draft()
        proposal.instructions = [
            {
                "op": "move",
                "path": f"/roles/{baker.pk}",
                "from": f"/circles/{bakery.pk}/roles/{baker.pk}",
            },
            {"op": "remove", "path": f"/roles/{bakery.pk}/supporting_circle"},
        ]
        proposal.save()
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "adopting the proposal turns it back into a role")

        adopt(proposal)
        for obj in [bakery, other, meeting, proposal]:
            obj.refresh_from_db()
        self.assertFalse(bakery.is_circle)
        self.assertEqual(other.status, Proposal.WITHDRAWN)
        self.assertIsNotNone(meeting.ended_at)
        # Recorded once
        self.assertEqual(
            proposal.instructions.count({
                "op": "remove",
                "path": f"/roles/{bakery.pk}/supporting_circle",
            }),
            1,
        )

    def test_no_policies_inside_a_role(self):
        """A role only has policies for its domains, which it sets itself
        (1.3.2): proposals inside it add roles, not policies"""
        proposal = Proposal.objects.create(
            circle=self.cook,
            role=self.cook,
            proposer=self.ada,
            tension="Knives",
            created_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
        )
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "Add a role")
        self.assertNotContains(response, "Add a policy")
        self.assertEqual(
            self.client.post(
                f"/proposals/{proposal.pk}/policies/new/", {"title": "Knife rule"}
            ).status_code,
            403,
        )
        proposal.instructions = [
            {"op": "add", "path": "/policies/n1"},
            {"op": "add", "path": "/policies/n1/title", "value": "Knife rule"},
        ]
        self.assertEqual(
            problems(proposal), ["Cook only has policies for its domains."]
        )
        # Nor changing those, the role does
        knives = Domain.objects.create(role=self.cook, text="Knives")
        sharp = Policy.objects.create(role=self.cook, domain=knives, title="Sharp")
        proposal.instructions = []
        proposal.save()
        self.assertNotContains(self.client.get(proposal.get_absolute_url()), "Sharp")
        self.assertEqual(
            self.client.get(
                f"/proposals/{proposal.pk}/policies/{sharp.pk}/"
            ).status_code,
            404,
        )
        proposal.instructions = [
            {"op": "add", "path": "/policies/n1"},
            {"op": "add", "path": "/policies/n1/title", "value": "Knife rule"},
        ]
        # Once it's a circle, by adding roles first, it has policies
        proposal.instructions[:0] = [
            {"op": "add", "path": "/roles/n1"},
            {"op": "add", "path": "/roles/n1/name", "value": "Knife keeper"},
        ]
        self.assertEqual(problems(proposal), [])

    def test_domain_policies_stay_with_the_role(self):
        """Only the role changes its policies for its domains (1.3.2): the
        circle's proposals may remove the domain, which archives them"""
        knives = Domain.objects.create(role=self.cook, text="Knives")
        sharp = Policy.objects.create(role=self.cook, domain=knives, title="Sharp")
        proposal = self.draft()
        response = self.client.get(proposal.get_absolute_url())
        self.assertNotContains(response, "Sharp")
        self.assertEqual(
            self.client.get(
                f"/proposals/{proposal.pk}/policies/{sharp.pk}/"
            ).status_code,
            404,
        )
        for instruction in [
            {"op": "replace", "path": f"/policies/{sharp.pk}/title", "value": "Dull"},
            {"op": "remove", "path": f"/policies/{sharp.pk}"},
        ]:
            with self.subTest(instruction=instruction):
                proposal.instructions = [instruction]
                self.assertEqual(
                    problems(proposal),
                    ["Sharp is a policy of Cook for its domains, the role changes it."],
                )
        proposal.instructions = [
            {
                "op": "remove",
                "path": f"/roles/{self.cook.pk}/domains/{knives.pk}",
                "original_value": "Knives",
            }
        ]
        self.assertEqual(problems(proposal), [])

    def test_roles_inside_a_role(self):
        """The role's Role Leads add roles inside it, which makes it a circle"""
        self.assertContains(
            self.client.get(self.cook.get_absolute_url()), "New proposal"
        )
        self.client.post(
            f"/roles/{self.cook.pk}/proposals/new/",
            {"role": self.cook.pk, "tension": "Too much to do"},
        )
        proposal = Proposal.objects.latest("pk")
        self.assertEqual((proposal.circle, proposal.role), (self.cook, self.cook))
        self.client.post(
            f"/proposals/{proposal.pk}/roles/new/", {"name": "Sous-chef", "purpose": ""}
        )
        # Ada is the role's only Role Lead: adopted when publishing
        self.client.post(f"/proposals/{proposal.pk}/publish/")
        proposal.refresh_from_db()
        self.cook.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.ADOPTED)
        self.assertTrue(self.cook.is_circle)
        self.assertTrue(self.cook.roles.filter(name="Sous-chef").exists())
        lead = self.cook.roles.get(core_role="lead")
        self.assertEqual(Assignment.objects.current().get(role=lead).user, self.ada)
        self.assertEqual(
            proposal.instructions[0],
            {"op": "add", "path": f"/roles/{self.cook.pk}/supporting_circle"},
        )
        self.assertIn(proposal, self.cook.changed_by_proposals.all())

        # Others don't
        self.client.force_login(self.bob)
        waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        self.assertEqual(
            self.client.get(f"/roles/{waiter.pk}/proposals/new/").status_code, 403
        )

    def test_move_into_a_role(self):
        """The circle moves roles into one of its roles, which becomes a circle"""
        waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        proposal = self.draft()
        self.assertContains(
            self.client.get(f"/proposals/{proposal.pk}/move/"),
            "Roles moved into a role make it a circle.",
        )
        self.client.post(
            f"/proposals/{proposal.pk}/move/",
            {"kind": "roles", "key": waiter.pk, "target": self.cook.pk},
        )
        adopt(Proposal.objects.get(pk=proposal.pk))
        self.cook.refresh_from_db()
        waiter.refresh_from_db()
        self.assertEqual((self.cook.is_circle, waiter.circle), (True, self.cook))

    def test_turn_back_then_move_out(self):
        """A circle turned back into a role and then emptied: its roles and
        policies move out before it turns back, whatever the order of the
        clicks"""
        pantry = Role.objects.create(name="Pantry", circle=self.kitchen, is_circle=True)
        pantry.create_core_roles()
        shelves = Role.objects.create(name="Shelves", circle=pantry)
        labels = Policy.objects.create(role=pantry, title="Labels")
        proposal = self.draft()
        self.client.post(f"/proposals/{proposal.pk}/roles/{pantry.pk}/convert/")
        for data in [
            {"kind": "roles", "key": shelves.pk},
            {"kind": "policies", "key": labels.pk},
        ]:
            self.client.post(f"/proposals/{proposal.pk}/move/", data)
        proposal.refresh_from_db()
        self.assertEqual(problems(proposal), [])
        adopt(proposal)
        for obj in [pantry, shelves, labels]:
            obj.refresh_from_db()
        self.assertEqual(
            (pantry.is_circle, shelves.circle, labels.role, labels.archived_on),
            (False, self.kitchen, self.kitchen, None),
        )

    def test_elected_role_into_a_circle(self):
        """Circles aren't elected: a role elected by policy turned into a
        circle doesn't show its Role Leads "elected until" anymore"""
        self.cook.is_elected_by_policy = True
        self.cook.save()
        Assignment.objects.filter(role=self.cook).update(
            elected_until=dt.date(2027, 6, 30)
        )
        waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        proposal = self.draft()
        self.client.post(
            f"/proposals/{proposal.pk}/move/",
            {"kind": "roles", "key": waiter.pk, "target": self.cook.pk},
        )
        adopt(Proposal.objects.get(pk=proposal.pk))
        assignment = Assignment.objects.current().get(role=self.cook)
        self.assertEqual((assignment.user, assignment.elected_until), (self.ada, None))

    def test_move_deep(self):
        """The circle moves roles and policies into any sub-circle thereof and
        out of it in one step (5.2), not into a role's own inside"""
        bakery = Role.objects.create(name="Bakery", circle=self.kitchen, is_circle=True)
        bakery.create_core_roles()
        ovens = Role.objects.create(name="Ovens", circle=bakery, is_circle=True)
        ovens.create_core_roles()
        stoker = Role.objects.create(name="Stoker", circle=ovens)
        heat = Policy.objects.create(role=ovens, title="Heat")
        proposal = self.draft()
        response = self.client.get(f"/proposals/{proposal.pk}/move/")
        self.assertContains(response, "Bakery › Ovens")
        for data in [
            {"kind": "roles", "key": self.cook.pk, "target": ovens.pk},
            {"kind": "policies", "key": self.tea.pk, "target": ovens.pk},
            {"kind": "roles", "key": stoker.pk},
            {"kind": "policies", "key": heat.pk},
        ]:
            self.client.post(f"/proposals/{proposal.pk}/move/", data)
        proposal.refresh_from_db()
        self.assertEqual(problems(proposal), [])
        adopt(proposal)
        for obj in [self.cook, self.tea, stoker, heat]:
            obj.refresh_from_db()
        self.assertEqual(
            (self.cook.circle, self.tea.role, stoker.circle, heat.role),
            (ovens, ovens, self.kitchen, self.kitchen),
        )

        # Not into its own inside
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Loop",
            created_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
            instructions=[
                {
                    "op": "move",
                    "path": f"/roles/{ovens.pk}/supporting_circle/roles/{bakery.pk}",
                    "from": f"/roles/{bakery.pk}",
                }
            ],
        )
        self.assertEqual(problems(proposal), ["Bakery can't be moved."])

    def test_edit_then_move(self):
        """A role and a policy changed and then moved into a sub-circle: the
        changes apply before the move, in either order"""
        bakery = Role.objects.create(name="Bakery", circle=self.kitchen, is_circle=True)
        bakery.create_core_roles()
        proposal = self.draft()
        self.client.post(
            f"/proposals/{proposal.pk}/roles/{self.cook.pk}/",
            {
                "name": "Chef",
                f"accountabilities-{self.cooking.pk}": "Cooking",
                f"accountabilities-{self.frying.pk}": "Frying",
            },
        )
        self.client.post(
            f"/proposals/{proposal.pk}/policies/{self.tea.pk}/",
            {"title": "Coffee", "body": "Always"},
        )
        for kind, key in [("roles", self.cook.pk), ("policies", self.tea.pk)]:
            self.client.post(
                f"/proposals/{proposal.pk}/move/",
                {"kind": kind, "key": key, "target": bakery.pk},
            )
        proposal.refresh_from_db()
        self.assertEqual(problems(proposal), [])
        adopt(proposal)
        self.cook.refresh_from_db()
        self.tea.refresh_from_db()
        self.assertEqual(
            (self.cook.name, self.cook.circle, self.tea.title, self.tea.role),
            ("Chef", bakery, "Coffee", bakery),
        )

        # Moved first, changed afterwards
        waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        Assignment.objects.create(role=waiter, user=self.ada)
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            role=waiter,
            tension="Tables",
            created_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
        )
        self.client.post(
            f"/proposals/{proposal.pk}/move/",
            {"kind": "roles", "key": waiter.pk, "target": bakery.pk},
        )
        self.client.post(
            f"/proposals/{proposal.pk}/roles/{waiter.pk}/", {"name": "Server"}
        )
        proposal.refresh_from_db()
        self.assertEqual(problems(proposal), [])

    def test_convert(self):
        proposal = self.draft()
        url = f"/proposals/{proposal.pk}/roles/{self.cook.pk}/convert/"
        self.client.post(url)
        self.client.post(url)  # Undone
        proposal.refresh_from_db()
        self.assertEqual(proposal.instructions, [])
        self.client.post(url)
        self.assertContains(
            self.client.get(proposal.get_absolute_url()), "Turned into a circle"
        )
        adopt(Proposal.objects.get())
        self.cook.refresh_from_db()
        self.assertTrue(self.cook.is_circle)
        lead = self.cook.roles.get(core_role="lead")
        self.assertEqual(Assignment.objects.current().get(role=lead).user, self.ada)
        self.assertEqual(
            Assignment.objects.current().get(role=self.cook).user, self.ada
        )

        # And back: the circle's core roles go
        proposal = self.draft()
        self.client.post(f"/proposals/{proposal.pk}/roles/{self.cook.pk}/convert/")
        adopt(Proposal.objects.get(pk=proposal.pk))
        self.cook.refresh_from_db()
        self.assertFalse(self.cook.is_circle)
        self.assertFalse(self.cook.roles.active().exists())

    def test_gone(self):
        """Objects removed since the proposal was drafted"""
        sub = Role.objects.create(name="Bakery", circle=self.kitchen, is_circle=True)
        sub.create_core_roles()
        Role.objects.create(name="Baker", circle=sub)
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Gone",
            created_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
            names={"roles/999": "Waiter"},
            instructions=[
                {"op": "test", "path": "/roles/999"},
                {
                    "op": "remove",
                    "path": f"/roles/{self.cook.pk}/accountabilities/999",
                    "original_value": "Dancing",
                },
                {"op": "remove", "path": f"/roles/{sub.pk}/supporting_circle"},
                {"op": "add", "path": "/roles/n5/name", "value": "Ghost"},
            ],
        )
        self.assertEqual(
            problems(proposal),
            [
                "Waiter doesn't exist anymore.",
                "Dancing doesn't exist anymore.",
                "Bakery still has roles, they have to go first.",
                "The proposal refers to n5 before adding it.",
            ],
        )

    def test_move(self):
        bakery = Role.objects.create(name="Bakery", circle=self.kitchen, is_circle=True)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        flour = Policy.objects.create(role=bakery, title="Flour")
        proposal = self.draft()
        url = f"/proposals/{proposal.pk}/move/"
        response = self.client.get(url)
        self.assertContains(response, "Baker")
        self.assertContains(response, "Move into Kitchen")

        self.client.post(
            url, {"kind": "roles", "key": self.cook.pk, "target": bakery.pk}
        )
        self.client.post(
            url, {"kind": "policies", "key": self.tea.pk, "target": bakery.pk}
        )
        self.client.post(url, {"kind": "roles", "key": baker.pk})
        self.client.post(url, {"kind": "policies", "key": flour.pk})
        # Moving the bakery into itself
        self.assertEqual(
            self.client.post(
                url, {"kind": "roles", "key": bakery.pk, "target": bakery.pk}
            ).status_code,
            403,
        )
        proposal.refresh_from_db()
        self.assertEqual(
            [(i["op"], i["path"]) for i in proposal.instructions][:2],
            [
                ("test", f"/roles/{self.cook.pk}"),
                ("move", f"/roles/{bakery.pk}/supporting_circle/roles/{self.cook.pk}"),
            ],
        )
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "into Bakery")
        self.assertContains(response, "from Bakery")
        self.assertNotContains(
            response, f'href="/proposals/{proposal.pk}/roles/{baker.pk}/"'
        )
        self.assertEqual(problems(proposal), [])

        adopt(proposal)
        for obj in [self.cook, self.tea, baker, flour]:
            obj.refresh_from_db()
        self.assertEqual(
            (self.cook.circle, self.tea.role, baker.circle, flour.role),
            (bakery, bakery, self.kitchen, self.kitchen),
        )

    def test_move_problems(self):
        lead = self.kitchen.roles.get(core_role="lead")
        domain_policy = Policy.objects.create(role=self.cook, title="Stove")
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Moves",
            created_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
            instructions=[
                {
                    "op": "move",
                    "path": f"/roles/{self.cook.pk}/supporting_circle/roles/{lead.pk}",
                    "from": f"/roles/{lead.pk}",
                },
                {
                    "op": "move",
                    "path": f"/roles/{self.cook.pk}",
                    "from": f"/circles/{self.cook.pk}/roles/{self.cook.pk}",
                },
                {"op": "move", "path": f"/policies/{domain_policy.pk}", "from": ""},
            ],
        )
        self.assertEqual(
            problems(proposal),
            [
                # Moving into Cook makes it a circle, but not the Circle Lead
                "Circle Lead can't be moved.",
                "Cook isn't governed by Cook.",
                f"The app can't apply /policies/{domain_policy.pk} yet.",
            ],
        )

    def test_archived_policies(self):
        """Removing a domain or a circle archives their policies: the
        proposal says which"""
        from governance.proposals.instructions import consequences
        from governance.roles.models import Domain

        fridge = Domain.objects.create(role=self.cook, text="The fridge")
        Policy.objects.create(role=self.cook, domain=fridge, title="Labels")
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=self.kitchen)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        Policy.objects.create(role=bakery, title="Noise")
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Less",
            created_at=timezone.now(),
            instructions=[
                {"op": "remove", "path": f"/roles/{self.cook.pk}/domains/{fridge.pk}"},
                {"op": "remove", "path": f"/roles/{bakery.pk}"},
            ],
        )
        self.assertEqual(
            [str(p) for p in consequences(proposal)["policies"]], ["Labels", "Noise"]
        )
        self.client.force_login(self.ada)
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, "Adopting the proposal archives these policies")

    def test_archived_policies_keep_their_domain(self):
        """Policies archived with their domain still say which it was"""
        fridge = Domain.objects.create(role=self.cook, text="The fridge")
        labels = Policy.objects.create(role=self.cook, domain=fridge, title="Labels")
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Less",
            created_at=timezone.now(),
            instructions=[
                {"op": "remove", "path": f"/roles/{self.cook.pk}/domains/{fridge.pk}"}
            ],
        )
        adopt(proposal)
        labels.refresh_from_db()
        self.assertTrue(labels.archived_on)
        self.client.force_login(self.ada)
        self.assertContains(self.client.get(labels.get_absolute_url()), "The fridge")
        response = self.client.get(f"/api/policies/{labels.pk}/")
        self.assertEqual(response.json()["domain"], "The fridge")


class ConcurrentEditTest(TransactionTestCase):
    def test_status_changed_meanwhile(self):
        """Saving a form of a proposal while another request changes its
        status (e.g. adopts it) waits for it and doesn't undo the change"""
        import threading

        from django.db import connection, transaction

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Assignment.objects.create(role=cook, user=ada)
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            role=cook,
            tension="No bread",
            created_at=timezone.now(),
        )
        locked, done = threading.Event(), threading.Event()

        def other():
            with transaction.atomic():
                Proposal.objects.select_for_update().filter(pk=proposal.pk).update(
                    status=Proposal.WITHDRAWN
                )
                locked.set()
                done.wait(1)  # The form is saved meanwhile, or waits
            connection.close()

        thread = threading.Thread(target=other)
        thread.start()
        locked.wait(5)
        self.client.force_login(ada)
        self.client.post(
            f"/proposals/{proposal.pk}/tension/",
            {"role": cook.pk, "tension": "No tea"},
        )
        done.set()
        thread.join()
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.status, proposal.tension), (Proposal.WITHDRAWN, "No bread")
        )

    def test_api_status_changed_meanwhile(self):
        """Changing a draft through the API while another request changes
        its status waits for it and doesn't undo the change, like the forms"""
        import threading

        from django.db import connection, transaction

        from governance.accounts.models import APIToken

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Assignment.objects.create(role=cook, user=ada)
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            role=cook,
            tension="No bread",
            created_at=timezone.now(),
        )
        _token, secret = APIToken.create_for(user=ada, title="Script", access="write")
        locked, done = threading.Event(), threading.Event()

        def other():
            with transaction.atomic():
                Proposal.objects.select_for_update().filter(pk=proposal.pk).update(
                    status=Proposal.WITHDRAWN
                )
                locked.set()
                done.wait(1)  # The request saves meanwhile, or waits
            connection.close()

        thread = threading.Thread(target=other)
        thread.start()
        locked.wait(5)
        self.client.patch(
            f"/api/proposals/{proposal.pk}/",
            {"tension": "No tea"},
            content_type="application/json",
            headers={"authorization": f"Bearer {secret}"},
        )
        done.set()
        thread.join()
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.status, proposal.tension), (Proposal.WITHDRAWN, "No bread")
        )
