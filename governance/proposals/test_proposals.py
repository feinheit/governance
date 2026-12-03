import datetime as dt

from django.test import TestCase
from django.utils import timezone
from django.utils.formats import date_format

from governance.accounts.models import User
from governance.proposals.describe import describe
from governance.proposals.models import Proposal
from governance.roles.models import Policy, Role


INSTRUCTIONS = [
    {"op": "test", "path": "/roles/1"},
    {"op": "add", "path": "/roles/2"},
    {"op": "add", "path": "/roles/2/name", "value": "Baker"},
    {"op": "add", "path": "/roles/2/aim", "value": "Bread"},
    {"op": "add", "path": "/roles/2/accountabilities/9/description", "value": "Baking"},
    {"op": "add", "path": "/roles/2/supporting_circle"},
    {
        "op": "replace",
        "path": "/roles/1/name",
        "original_value": "Kok",
        "value": "Cook",
    },
    {"op": "remove", "path": "/roles/1/accountabilities/8", "original_value": "Frying"},
    {"op": "add", "path": "/roles/1/domains/7/description", "value": "The stove"},
    {
        "op": "replace",
        "path": "/roles/1/accountabilities/6/description",
        "original_value": "A",
        "value": "B",
    },
    {"op": "remove", "path": "/roles/3"},
    {"op": "move", "from": "/circles/5/roles/4", "path": "/roles/4"},
    {"op": "move", "from": "/roles/4", "path": "/roles/2/supporting_circle/roles/4"},
    {"op": "remove", "path": "/roles/1/supporting_circle"},
    {
        "op": "replace",
        "path": "/roles/10/assignment/links/person",
        "original_value": "",
        "value": "Ada",
    },
    {
        "op": "replace",
        "path": "/roles/10/assignment/until",
        "original_value": "",
        "value": "2027-01-31T00:00:00.000Z",
    },
    {"op": "add", "path": "/policies/11"},
    {"op": "add", "path": "/policies/11/title", "value": "Tea"},
    {
        "op": "replace",
        "path": "/policies/12/body",
        "original_value": "Old",
        "value": "New",
    },
    {"op": "add", "path": "/policies/12/links/domain", "value": "7"},
    {"op": "add", "path": "/something/else", "value": "x"},
]
NAMES = {
    "roles/1": "Cook",
    "roles/3": "Dishwasher",
    "roles/4": "Waiter",
    "circles/5": "Hall",
    "roles/10": "Secretary",
    "policies/12": "Fridge",
    "domains/7": "The stove",
}


class ProposalsTest(TestCase):
    def test_describe(self):
        changes = [
            (c.action, c.label, c.subject, c.old, c.new, c.details)
            for c in describe(INSTRUCTIONS, NAMES)
        ]
        self.assertEqual(
            changes,
            [
                (
                    "added",
                    "Role",
                    "unknown",
                    "",
                    "",
                    [
                        ("Name", "Baker"),
                        ("Purpose", "Bread"),
                        ("Accountability", "Baking"),
                        ("Circle", "yes"),
                    ],
                ),
                ("changed", "Name", "Cook", "Kok", "Cook", []),
                ("removed", "Accountability", "Cook", "Frying", "", []),
                ("added", "Domain", "Cook", "", "The stove", []),
                ("changed", "Accountability", "Cook", "A", "B", []),
                ("removed", "Role", "Dishwasher", "", "", []),
                ("moved", "Role", "Waiter", "Hall", "", []),
                ("moved", "Role", "Waiter", "", "unknown", []),
                ("changed", "Turned back into a role", "Cook", "", "", []),
                (
                    "elected",
                    "Election",
                    "Secretary",
                    "",
                    "Ada",
                    [("until", "31.01.2027")],
                ),
                ("added", "Policy", "unknown", "", "", [("Title", "Tea")]),
                ("changed", "Text", "Fridge", "Old", "New", []),
                ("changed", "Domain", "Fridge", "", "The stove", []),
                ("changed", "/something/else", "", "", "x", []),
            ],
        )

    def test_views_and_private_drafts(self):
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        circle = Role.objects.create(name="Kitchen", is_circle=True, glassfrog_id=100)
        cook = Role.objects.create(name="Cook", circle=circle, glassfrog_id=1)
        Policy.objects.create(role=circle, title="Fridge", glassfrog_id=12)
        now = timezone.now()
        adopted = Proposal.objects.create(
            circle=circle,
            proposer=ada,
            tension="Unclear names",
            instructions=INSTRUCTIONS,
            names=NAMES,
            status=Proposal.ADOPTED,
            created_at=now - dt.timedelta(days=2),
            decided_at=now,
            glassfrog_id=1,
            adopted_in_glassfrog=True,
        )
        adopted.roles.set([cook])
        draft = Proposal.objects.create(
            circle=circle, proposer=ada, tension="Secret idea", created_at=now
        )
        self.assertFalse(draft.has_changes)
        draft.tension = "x" * 120 + "\nSecond line"
        self.assertEqual(str(draft), "x" * 99 + "…")
        draft.tension = "## The tension\n\nNo bread\n\n## An example\n\nToday"
        self.assertEqual(str(draft), "No bread")

        self.client.force_login(bob)
        response = self.client.get("/proposals/")
        self.assertContains(response, "Unclear names")
        self.assertNotContains(response, "Secret idea")
        self.assertEqual(self.client.get(draft.get_absolute_url()).status_code, 404)

        response = self.client.get(adopted.get_absolute_url())
        self.assertContains(response, "Frying")
        self.assertContains(response, cook.get_absolute_url())  # Linked by GlassFrog ID
        self.assertContains(response, "/policies/")

        self.assertContains(
            self.client.get(f"/proposals/?role={cook.pk}"), "Unclear names"
        )
        self.assertContains(
            self.client.get(f"/proposals/?circle={circle.pk}&status=adopted"),
            "Unclear names",
        )
        self.assertContains(self.client.get(cook.get_absolute_url()), "Unclear names")

        self.client.force_login(ada)
        self.assertContains(self.client.get("/proposals/?status=draft"), "Secret idea")
        response = self.client.get(draft.get_absolute_url())
        self.assertContains(response, "created")
        self.assertContains(
            response, date_format(timezone.localtime(now), "SHORT_DATE_FORMAT")
        )


class ImportedOpenProposalTest(TestCase):
    def test_links(self):
        """Open proposals imported from GlassFrog refer to the app's IDs"""
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        baker = Role.objects.create(name="Baker", circle=kitchen, glassfrog_id=cook.pk)
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Names",
            status=Proposal.PUBLISHED,
            created_at=timezone.now(),
            glassfrog_id=2,
            instructions=[
                {"op": "replace", "path": f"/roles/{cook.pk}/name", "value": "Chef"}
            ],
            names={f"roles/{cook.pk}": "Cook"},
        )
        self.client.force_login(ada)
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, cook.get_absolute_url())
        self.assertNotContains(response, baker.get_absolute_url())

    def test_policy_diff(self):
        """A changed text shows the words removed and added"""
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        noise = Policy.objects.create(
            role=kitchen, title="Noise", body="Quiet after ten.\n\n- Music\n- Pots"
        )
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Noise",
            status=Proposal.PUBLISHED,
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/policies/{noise.pk}/body",
                    "value": "Quiet after eleven.\n\n- Music\n- Pots",
                    "original_value": noise.body,
                }
            ],
            names={f"policies/{noise.pk}": "Noise"},
        )
        self.client.force_login(ada)
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(response, '<del class="wb-diff-del">ten</del>', html=True)
        self.assertContains(
            response, '<ins class="wb-diff-ins">eleven</ins>', html=True
        )
        self.assertContains(response, "<li>Pots</li>", html=True)


class DatesTest(TestCase):
    def test_dates_in_order(self):
        """The latest that happened: created, published, adopted or withdrawn"""
        import re

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        now = timezone.now()
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Bread",
            status=Proposal.PUBLISHED,
            created_at=now - dt.timedelta(days=3),
            published_at=now - dt.timedelta(days=2),
            deadline=now + dt.timedelta(days=5),
        )
        self.client.force_login(ada)

        def labels():
            html = self.client.get(proposal.get_absolute_url()).content.decode()
            return re.findall(r'class="wb-meta-label"\s*>([^<]+)<', html)[1:]

        self.assertEqual(
            labels(), ["proposer", "status", "published (async)", "to be adopted on"]
        )
        # The deadline when hovering the day
        deadline = timezone.localtime(proposal.deadline)
        self.assertContains(
            self.client.get(proposal.get_absolute_url()),
            f'title="{deadline:%-d %B %Y %H:%M}"',
        )
        proposal.status, proposal.decided_at = Proposal.ADOPTED, now
        proposal.save()
        self.assertEqual(labels(), ["proposer", "status", "adopted"])
        proposal.status = Proposal.WITHDRAWN
        proposal.save()
        self.assertEqual(labels(), ["proposer", "status", "withdrawn"])
        proposal.status, proposal.published_at, proposal.decided_at = (
            Proposal.DRAFT,
            None,
            None,
        )
        proposal.save()
        self.assertEqual(labels(), ["proposer", "status", "created"])


class ProposalTitleTest(TestCase):
    def test_without_tension(self):
        """Imported elections have no tension, the title can't be empty"""
        proposal = Proposal(tension="")
        self.assertEqual(str(proposal), "(no tension)")
        # Named after what they change, e.g. three elections of a meeting
        proposal.instructions = [
            {"op": "replace", "path": "/roles/5/assignment/links/person", "value": "7"},
            {
                "op": "replace",
                "path": "/roles/5/assignment/until",
                "value": "2027-11-05",
            },
        ]
        proposal.names = {"roles/5": "Circle Rep"}
        self.assertEqual(str(proposal), "Election: Circle Rep")
        proposal.instructions.append({
            "op": "replace",
            "path": "/roles/6/aim",
            "value": "Bread",
        })
        proposal.names["roles/6"] = "Baker"
        self.assertEqual(str(proposal), "Election: Circle Rep; Purpose: Baker")
        # One role changed in several ways
        proposal.instructions[:2] = [
            {"op": "replace", "path": "/roles/6/name", "value": "Bakery"}
        ]
        self.assertEqual(str(proposal), "Baker: Name, Purpose")
        # All of them, the roles of each kind once, many counted
        proposal.instructions = [
            {"op": "replace", "path": f"/roles/{pk}/assignment/links/person"}
            for pk in [5, 8, 5]
        ]
        proposal.names["roles/8"] = "Secretary"
        self.assertEqual(str(proposal), "Election: Circle Rep, Secretary")
        proposal.instructions = [{"op": "remove", "path": "/roles/6"}] * 5
        for pk in range(10, 15):
            proposal.instructions.append({"op": "remove", "path": f"/roles/{pk}"})
            proposal.names[f"roles/{pk}"] = f"Role {pk}"
        self.assertEqual(str(proposal), "Role: Baker, Role 10 and 4 more")

    def test_without_markdown(self):
        """The title is the tension's first line without Markdown, the same
        in the subject of mails, their text and their HTML"""
        proposal = Proposal(tension="## Why\n\n1. **Fix** the `oven`\n2. Bake")
        self.assertEqual(str(proposal), "Fix the oven")
        proposal.tension = "-\n\nBake"
        self.assertEqual(str(proposal), "Bake")


class AdoptedOnTest(TestCase):
    def test_adopted_on(self):
        """The hourly task runs at a quarter past: the deadline's day, unless
        the last run of the day is earlier (Zurich, UTC+1 in December)"""
        proposal = Proposal(deadline=None, status=Proposal.PUBLISHED)
        self.assertIsNone(proposal.adopted_on)
        for deadline, day in [
            (dt.datetime(2026, 12, 3, 14, tzinfo=dt.UTC), dt.date(2026, 12, 3)),
            (dt.datetime(2026, 12, 3, 2, tzinfo=dt.UTC), dt.date(2026, 12, 3)),
            (dt.datetime(2026, 12, 3, 22, 15, tzinfo=dt.UTC), dt.date(2026, 12, 3)),
            (dt.datetime(2026, 12, 3, 22, 16, tzinfo=dt.UTC), dt.date(2026, 12, 4)),
        ]:
            proposal.deadline = deadline
            self.assertEqual(proposal.adopted_on, day, deadline)


class ProposalFiltersTest(TestCase):
    def test_filters(self):
        """Filters like Workbench's: status, the circle (with its
        sub-circles on request) and the role changed"""
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        now = timezone.now()
        for circle, tension in [(kitchen, "Hot stove"), (bakery, "Cold oven")]:
            Proposal.objects.create(
                circle=circle,
                proposer=ada,
                tension=tension,
                status=Proposal.ADOPTED,
                created_at=now,
                decided_at=now,
            )
        Proposal.objects.get(tension="Hot stove").roles.set([cook])
        self.client.force_login(ada)

        def tensions(query):
            text = self.client.get(f"/proposals/?{query}").content.decode()
            return {t for t in ["Hot stove", "Cold oven"] if t in text}

        self.assertEqual(tensions(""), {"Hot stove", "Cold oven"})
        # Mentioned roles by their name, without the mention syntax
        Proposal.objects.filter(tension="Hot stove").update(
            tension=f"Hot stove of @[Cooks](role:{cook.pk})"
        )
        response = self.client.get("/proposals/")
        self.assertContains(response, "Hot stove of @Cook")
        self.assertNotContains(response, "](role:")
        self.assertEqual(tensions(f"circle={kitchen.pk}"), {"Hot stove"})
        self.assertEqual(
            tensions(f"circle={kitchen.pk}&sub_circles=on"), {"Hot stove", "Cold oven"}
        )
        self.assertEqual(tensions(f"role={cook.pk}"), {"Hot stove"})
        self.assertEqual(tensions("status=draft"), set())
        # Also one's drafts, never published
        Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Better name",
            created_at=now,
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                }
            ],
            names={f"roles/{cook.pk}": "Cook"},
        )
        self.assertIn(
            "Better name",
            self.client.get(f"/proposals/?role={cook.pk}").content.decode(),
        )
        response = self.client.get(f"/proposals/?role={cook.pk}&page=1")
        self.assertContains(response, "data-autosubmit")
        # The role chosen, though the select lists circles
        self.assertContains(
            response, f'<option value="{cook.pk}" selected>Cook</option>', html=True
        )


class ResponsesSinceTest(TestCase):
    def test_taken_back_and_into_a_meeting_before(self):
        """Taken back to the draft and brought into a meeting before
        responses_since existed: the earlier round's consents and requests
        don't count, comments made since do"""
        import datetime as dt
        from importlib import import_module

        from django.apps import apps

        from governance.meetings.models import Meeting
        from governance.proposals.models import Response
        from governance.proposals.process import current_responses

        migration = import_module(
            "governance.proposals.migrations.0021_responses_since_waiting"
        )
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        bob = User.objects.create_user("bob@example.com", full_name="Bob")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        meeting = Meeting.objects.create(
            circle=kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Soup",
            created_at=timezone.now(),
            status=Proposal.IN_MEETING,
            meeting=meeting,
        )
        before = timezone.now() - dt.timedelta(days=2)
        for kind, text, at in [
            (Response.CONSENT, "", before),
            (Response.MEETING, "Too hot", before + dt.timedelta(hours=1)),
            (Response.COMMENT, "And now?", timezone.now()),
        ]:
            Response.objects.filter(
                pk=Response.objects.create(
                    proposal=proposal, user=bob, kind=kind, text=text
                ).pk
            ).update(created_at=at)
        migration.forwards(apps, None)
        proposal.refresh_from_db()
        self.assertEqual(
            list(current_responses(proposal).values_list("text", flat=True)),
            ["And now?"],
        )


class DeleteEmptyTest(TestCase):
    def test_migration_deletes_empty_proposals(self):
        """Proposals without a tension and without changes are deleted, not
        those with either, a response or an agenda item"""
        from importlib import import_module

        from django.apps import apps

        from governance.meetings.models import AgendaItem, Meeting
        from governance.proposals.models import Response

        migration = import_module(
            "governance.proposals.migrations.0008_delete_empty_proposals"
        )
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)

        def proposal(**kwargs):
            return Proposal.objects.create(
                circle=kitchen, proposer=ada, created_at=timezone.now(), **kwargs
            )

        empty = proposal()
        blank = proposal(tension=" \n")
        tension = proposal(tension="Soup")
        changes = proposal(instructions=[{"op": "test", "path": "/roles/1"}])
        responded = proposal(status=Proposal.PUBLISHED)
        Response.objects.create(proposal=responded, user=ada, kind="comment")
        on_agenda = proposal()
        meeting = Meeting.objects.create(circle=kitchen, kind=Meeting.GOVERNANCE)
        AgendaItem.objects.create(meeting=meeting, position=1, proposal=on_agenda)
        migration.delete_empty(apps, None)
        self.assertEqual(
            set(Proposal.objects.values_list("pk", flat=True)),
            {tension.pk, changes.pk, responded.pk, on_agenda.pk},
        )
        self.assertFalse(Proposal.objects.filter(pk__in=[empty.pk, blank.pk]))


class DeleteEmptyDraftsTest(TestCase):
    def test_migration_deletes_empty_drafts_on_ended_agendas(self):
        """Empty drafts on the agenda of an ended meeting go, the item stays;
        not those on a meeting's agenda not ended yet, nor adopted ones"""
        from importlib import import_module

        from django.apps import apps

        from governance.meetings.models import AgendaItem, Meeting

        migration = import_module(
            "governance.proposals.migrations.0011_delete_empty_drafts"
        )
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        now = timezone.now()
        ended = Meeting.objects.create(
            circle=kitchen, kind=Meeting.GOVERNANCE, started_at=now, ended_at=now
        )
        running = Meeting.objects.create(
            circle=kitchen, kind=Meeting.GOVERNANCE, started_at=now
        )

        def on_agenda(meeting, **kwargs):
            proposal = Proposal.objects.create(
                circle=kitchen, proposer=ada, created_at=now, **kwargs
            )
            AgendaItem.objects.create(
                meeting=meeting, position=1, proposal=proposal, label="Election"
            )
            return proposal

        gone = on_agenda(ended)
        adopted = on_agenda(ended, status=Proposal.ADOPTED)
        current = on_agenda(running)
        migration.delete_empty_drafts(apps, None)
        self.assertEqual(
            set(Proposal.objects.values_list("pk", flat=True)),
            {adopted.pk, current.pk},
        )
        self.assertFalse(Proposal.objects.filter(pk=gone.pk))
        self.assertEqual(AgendaItem.objects.filter(label="Election").count(), 3)


class DeleteDraftsOnlyTestingTest(TestCase):
    def test_migration(self):
        """Drafts without a tension only checking a role exists go; not with
        a tension or a change"""
        from importlib import import_module

        from django.apps import apps

        migration = import_module(
            "governance.proposals.migrations.0012_delete_drafts_only_testing"
        )
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        test = {"op": "test", "path": f"/roles/{kitchen.pk}"}
        change = {"op": "add", "path": "/roles/n1"}

        def draft(tension, *instructions):
            return Proposal.objects.create(
                circle=kitchen,
                proposer=ada,
                created_at=timezone.now(),
                tension=tension,
                instructions=list(instructions),
            )

        gone = draft("", test)
        kept = [draft("Soup", test), draft("", test, change)]
        migration.delete_drafts_only_testing(apps, None)
        self.assertFalse(Proposal.objects.filter(pk=gone.pk))
        self.assertEqual(Proposal.objects.count(), len(kept))
