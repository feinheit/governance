from django.test import TestCase

from governance.roles.mentions import (
    link_mentions,
    mentioned_names,
    plain_mentions,
    render_mentions,
)
from governance.roles.models import Role
from governance.templatetags.governance import mail_markdown, markdown, plain


class MentionsTest(TestCase):
    def test_render(self):
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        cook.name = "Chef"
        cook.save()
        self.assertEqual(
            render_mentions(f"Hi @[Cook](role:{cook.pk})"),
            f"Hi [@Chef](/roles/{cook.pk}/)",
        )
        self.assertEqual(render_mentions("@[Cook](role:999999)"), "@Cook")
        self.assertIn(
            f'<a href="/roles/{cook.pk}/">@Chef</a>',
            markdown(f"@[Cook](role:{cook.pk})"),
        )

    def test_archived(self):
        # Mentions of archived roles are marked: a new role may have the
        # name by now (decided 2026-12-17)
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(
            name="Cook", circle=kitchen, archived_on="2026-01-01"
        )
        waiter = Role.objects.create(name="Waiter", circle=kitchen)
        text = f"@[Cook](role:{cook.pk}) and @[Waiter](role:{waiter.pk})"
        with self.assertNumQueries(1):
            html = markdown(text)
        self.assertIn(
            f'<a href="/roles/{cook.pk}/">@Cook</a>'
            ' <span class="badge wb-tone-neutral">archived</span> and'
            f' <a href="/roles/{waiter.pk}/">@Waiter</a>',
            html,
        )
        self.assertIn(">archived</span>", mail_markdown(text))
        self.assertIn('style="background: #eceef2', mail_markdown(text))
        self.assertEqual(plain(text), "@Cook (archived) and @Waiter")
        self.assertEqual(plain_mentions(text), "@Cook (archived) and @Waiter")
        self.assertEqual(
            mentioned_names(text),
            {str(cook.pk): "Cook (archived)", str(waiter.pk): "Waiter"},
        )

    def test_link_plain_mentions(self):
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        head_cook = Role.objects.create(name="Head Cook", circle=kitchen)
        Role.objects.create(name="Facilitator", circle=kitchen)
        bar = Role.objects.create(name="Bar", is_circle=True)
        bar_facilitator = Role.objects.create(name="Facilitator", circle=bar)
        Role.objects.create(name="Waiter", circle=bar, archived_on="2026-01-01")
        self.assertEqual(
            link_mentions("Ask @cook, @Head Cook or @Cooks."),
            f"Ask @[Cook](role:{cook.pk}), @[Head Cook](role:{head_cook.pk})"
            " or @Cooks.",
        )
        # Names several roles have: the circle's
        self.assertEqual(
            link_mentions("@Facilitator", bar.pk),
            f"@[Facilitator](role:{bar_facilitator.pk})",
        )
        # Ambiguous or archived, mail addresses and existing mentions
        for text in [
            "@Facilitator",
            "@Waiter",
            "cook@Kitchen.example",
            f"@[Cook](role:{cook.pk})",
            "[@Cook](https://example.com/)",
            "",
        ]:
            with self.subTest(text=text):
                self.assertEqual(link_mentions(text), text)

    def test_ambiguous_longer_name_wins(self):
        org = Role.objects.create(name="Org", is_circle=True)
        sales = Role.objects.create(name="Sales", circle=org, is_circle=True)
        web = Role.objects.create(name="Web", circle=org, is_circle=True)
        Role.objects.create(name="Marketing", circle=org)
        Role.objects.create(name="Marketing Lead", circle=sales)
        Role.objects.create(name="Marketing Lead", circle=web)
        self.assertEqual(
            link_mentions("Ask @Marketing Lead", org.pk), "Ask @Marketing Lead"
        )

    def test_not_in_urls_links_or_code(self):
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        for text in [
            "See https://social.example/@Cook for news",
            "[ask @Cook](https://example.com/)",
            "Type `@Cook` to mention",
            "```\n@Cook\n```",
        ]:
            with self.subTest(text=text):
                self.assertEqual(link_mentions(text), text)
        self.assertEqual(
            link_mentions("`code` and @Cook"),
            f"`code` and @[Cook](role:{cook.pk})",
        )

    def test_roles_added_by_the_proposal(self):
        """Mentions of roles the same proposal adds or renames are linked
        when adopting it, in the texts and in the proposal"""
        from governance.proposals.instructions import adopt
        from governance.proposals.models import Proposal
        from governance.roles.models import Accountability

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        proposal = Proposal.objects.create(
            circle=kitchen,
            status=Proposal.PUBLISHED,
            created_at="2026-11-28T10:00Z",
            instructions=[
                {
                    "op": "add",
                    "path": f"/roles/{cook.pk}/accountabilities/n2",
                    "value": "Dough for @Baker",
                },
                {
                    "op": "replace",
                    "path": f"/roles/{cook.pk}/aim",
                    "value": "Ask @baker",
                },
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Baker"},
            ],
        )
        adopt(proposal)
        baker = Role.objects.get(name="Baker")
        mention = f"@[Baker](role:{baker.pk})"
        self.assertEqual(
            Accountability.objects.get(role=cook).text, f"Dough for {mention}"
        )
        cook.refresh_from_db()
        self.assertEqual(cook.purpose, f"Ask {mention}")
        proposal.refresh_from_db()
        self.assertEqual(proposal.instructions[0]["value"], f"Dough for {mention}")

    def test_roles_the_proposal_removes(self):
        """A text the proposal sets mentioning a role it removes mentions the
        role of that name it adds in the circle instead, or it's a problem
        (decided 2026-12-17)"""
        from governance.proposals.instructions import adopt, problems
        from governance.proposals.models import Proposal
        from governance.roles.models import Accountability

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        waiter = Role.objects.create(name="Waiter", circle=kitchen)

        def proposal(*replacement):
            return Proposal.objects.create(
                circle=kitchen,
                status=Proposal.PUBLISHED,
                created_at="2026-12-17T10:00Z",
                instructions=[
                    {"op": "remove", "path": f"/roles/{cook.pk}"},
                    *replacement,
                    {
                        "op": "add",
                        "path": f"/roles/{waiter.pk}/accountabilities/n2",
                        "value": "Plates from @Cook",
                    },
                ],
            )

        removing = proposal()
        self.assertEqual(
            removing.instructions[-1]["value"], f"Plates from @[Cook](role:{cook.pk})"
        )
        self.assertEqual(
            problems(removing),
            ["Waiter: Plates from @Cook mentions Cook, which the proposal removes."],
        )
        replacing = proposal(
            {"op": "add", "path": "/roles/n1"},
            {"op": "add", "path": "/roles/n1/name", "value": "Cook"},
        )
        self.assertEqual(problems(replacing), [])
        adopt(replacing)
        new = Role.objects.active().get(name="Cook")
        mention = f"@[Cook](role:{new.pk})"
        self.assertEqual(
            Accountability.objects.get(role=waiter).text, f"Plates from {mention}"
        )
        replacing.refresh_from_db()
        self.assertEqual(replacing.instructions[-1]["value"], f"Plates from {mention}")


class MovedMentionsTest(TestCase):
    def test_core_roles_follow(self):
        """A role or policy moved into another circle mentions that circle's
        core roles where it mentioned the old circle's ("@Facilitator"
        meant the circle's, decided 2026-11-29); the history doesn't show
        its texts as changed"""
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.history.changes import diff_items, diff_roles
        from governance.proposals.instructions import adopt
        from governance.proposals.models import Proposal
        from governance.roles.models import (
            Accountability,
            ChecklistItem,
            Metric,
            Note,
            Policy,
        )

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        old, new = (
            circle.roles.get(core_role="facilitator") for circle in [kitchen, bakery]
        )
        text = f"Telling @[Facilitator](role:{old.pk}) and @[Cook](role:{cook.pk})"
        baker = Role.objects.create(name="Baker", circle=kitchen, purpose=text)
        accountability = Accountability.objects.create(role=baker, text=text)
        tea = Policy.objects.create(role=kitchen, title="Tea", body=text)
        # The operational texts too, autocompleted like the others
        operational = [
            (Note.objects.create(role=baker, title="Ovens", body=text), "body"),
            (Metric.objects.create(role=baker, description=text), "description"),
            (
                ChecklistItem.objects.create(role=baker, description=text),
                "description",
            ),
        ]
        adopt(
            Proposal.objects.create(
                circle=kitchen,
                proposer=User.objects.create_user("ada@example.com"),
                tension="Bread",
                created_at=timezone.now(),
                instructions=[
                    {
                        "op": "move",
                        "path": f"/roles/{bakery.pk}/supporting_circle/{kind}/{pk}",
                        "from": f"/{kind}/{pk}",
                    }
                    for kind, pk in [("roles", baker.pk), ("policies", tea.pk)]
                ],
            )
        )
        moved = f"Telling @[Facilitator](role:{new.pk}) and @[Cook](role:{cook.pk})"
        baker.refresh_from_db()
        accountability.refresh_from_db()
        tea.refresh_from_db()
        self.assertEqual(
            [baker.purpose, accountability.text, tea.body], [moved, moved, moved]
        )
        for obj, field in operational:
            obj.refresh_from_db()
            self.assertEqual(getattr(obj, field), moved)

        def snapshot(text):
            return {
                "roles": {
                    "1": {
                        "name": "Baker",
                        "circle": 1,
                        "is_circle": False,
                        "accountabilities": [text],
                        "domains": [],
                        "assignments": [],
                    }
                }
            }

        self.assertEqual(list(diff_roles(snapshot(text), snapshot(moved))), [])

        def items(text):
            return {"items": {"note:1": {"kind": "note", "role": 1, "text": text}}}

        self.assertEqual(list(diff_items(items(text), items(moved))), [])

    def test_texts_set_by_the_proposal_follow(self):
        """Texts the moving proposal sets follow too, also when they mention
        a role it adds, and whatever the order of its instructions"""
        from django.utils import timezone

        from governance.accounts.models import User
        from governance.proposals.instructions import adopt
        from governance.proposals.models import Proposal
        from governance.roles.models import Accountability

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        new = bakery.roles.get(core_role="facilitator")
        cook = Role.objects.create(name="Cook", circle=kitchen)
        accountability = Accountability.objects.create(role=cook, text="Soup")
        text = "Ask @Facilitator and @Pantry"
        adopt(
            Proposal.objects.create(
                circle=kitchen,
                proposer=User.objects.create_user("ada@example.com"),
                tension="Bread",
                created_at=timezone.now(),
                instructions=[
                    {"op": "add", "path": "/roles/n1"},
                    {"op": "add", "path": "/roles/n1/name", "value": "Pantry"},
                    {
                        "op": "replace",
                        "path": f"/roles/{cook.pk}/aim",
                        "original_value": "",
                        "value": text,
                    },
                    {
                        "op": "replace",
                        "path": f"/roles/{cook.pk}/accountabilities/{accountability.pk}",
                        "original_value": "Soup",
                        "value": text,
                    },
                    {
                        "op": "move",
                        "path": f"/roles/{bakery.pk}/supporting_circle/roles/{cook.pk}",
                        "from": f"/roles/{cook.pk}",
                    },
                    # A role added and moved, then given a purpose
                    {"op": "add", "path": "/roles/n2"},
                    {"op": "add", "path": "/roles/n2/name", "value": "Oven"},
                    {
                        "op": "move",
                        "path": f"/roles/{bakery.pk}/supporting_circle/roles/n2",
                        "from": "/roles/n2",
                    },
                    {"op": "add", "path": "/roles/n2/aim", "value": text},
                ],
            )
        )
        pantry = Role.objects.get(name="Pantry")
        moved = f"Ask @[Facilitator](role:{new.pk}) and @[Pantry](role:{pantry.pk})"
        cook.refresh_from_db()
        accountability.refresh_from_db()
        oven = Role.objects.get(name="Oven")
        self.assertEqual([cook.purpose, accountability.text, oven.purpose], [moved] * 3)


class AdHocMentionsTest(TestCase):
    def test_shared_names_via_invited_roles(self):
        """Ad hoc tactical meetings have no circle: names several roles
        share resolve to the invited role, else to the role of the invited
        roles' circle if they're all in one (decided 2026-11-29)"""
        from django.utils import timezone

        from governance.meetings.models import AgendaItem, Meeting

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Role.objects.create(name="Cook", circle=bakery)
        waiter = Role.objects.create(name="Waiter", circle=kitchen)
        meeting = Meeting.objects.create(
            kind=Meeting.TACTICAL, started_at=timezone.now()
        )
        meeting.invited_roles.set([cook, waiter])
        item = AgendaItem.objects.create(
            meeting=meeting, label="Knives", outcome="@Cook asks @Facilitator"
        )
        facilitator = kitchen.roles.get(core_role="facilitator")
        self.assertEqual(
            item.outcome,
            f"@[Cook](role:{cook.pk}) asks @[Facilitator](role:{facilitator.pk})",
        )


class OperationalMentionsTest(TestCase):
    def test_typed_names_linked(self):
        """ "@Name" typed in strategies, notes, metrics and checklist items
        becomes a mention like in the governance texts, "@Facilitator" the
        circle's (a circle's own texts its own)"""
        from governance.roles.models import ChecklistItem, Metric, Note

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        kitchen_facilitator, bakery_facilitator = (
            circle.roles.get(core_role="facilitator") for circle in [kitchen, bakery]
        )
        text = "Ask @Cook and @Facilitator"
        linked = (
            f"Ask @[Cook](role:{cook.pk})"
            f" and @[Facilitator](role:{kitchen_facilitator.pk})"
        )
        cook.strategy = text
        cook.save()
        cook.refresh_from_db()
        self.assertEqual(cook.strategy, linked)
        self.assertEqual(
            Note.objects.create(role=cook, title="Pots", body=text).body, linked
        )
        self.assertEqual(
            Metric.objects.create(role=cook, description=text).description, linked
        )
        self.assertEqual(
            ChecklistItem.objects.create(role=cook, description=text).description,
            linked,
        )
        # A sub-circle's items reported in its super-circle, the super-circle's
        self.assertEqual(
            Metric.objects.create(role=bakery, description=text).description, linked
        )
        # A circle's own texts: its own core roles
        own = (
            f"Ask @[Cook](role:{cook.pk})"
            f" and @[Facilitator](role:{bakery_facilitator.pk})"
        )
        self.assertEqual(
            Metric.objects.create(
                role=bakery, description=text, whole_circle=True
            ).description,
            own,
        )
        self.assertEqual(
            Note.objects.create(role=bakery, title="Ovens", body=text).body, own
        )
        bakery.strategy = text
        bakery.save()
        self.assertEqual(bakery.strategy, own)
