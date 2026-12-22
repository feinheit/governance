from django.test import TestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.meetings.models import Meeting
from governance.proposals.drafting import can_edit
from governance.proposals.models import Proposal
from governance.roles.models import Role


class CanEditTest(TestCase):
    def test_can_edit(self):
        """Proposers change their drafts; the secretary amends others'
        proposals only while the meeting processing them runs"""
        ada = User.objects.create_user("ada@example.com")
        bob = User.objects.create_user("bob@example.com")
        eve = User.objects.create_user("eve@example.com")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        draft = Proposal.objects.create(
            circle=kitchen, proposer=bob, tension="Soup", created_at=timezone.now()
        )
        self.assertTrue(can_edit(bob, draft))
        self.assertFalse(can_edit(ada, draft))

        meeting = Meeting.objects.create(
            circle=kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=ada,
        )
        draft.status, draft.meeting = Proposal.IN_MEETING, meeting
        self.assertTrue(can_edit(ada, draft))  # The secretary, in the meeting
        self.assertFalse(can_edit(bob, draft))  # The proposer only for drafts
        self.assertFalse(can_edit(eve, draft))

        draft.status = Proposal.PUBLISHED
        self.assertFalse(can_edit(ada, draft))
        draft.status = Proposal.IN_MEETING
        meeting.ended_at = timezone.now()
        self.assertFalse(can_edit(ada, draft))  # Not after the meeting


class ProblemsTest(TestCase):
    def test_each_problem_once(self):
        """Several instructions about a missing role report it once"""
        from governance.proposals.instructions import problems

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        proposal = Proposal(
            circle=kitchen,
            instructions=[
                {"op": "test", "path": "/roles/999999"},
                {"op": "remove", "path": "/roles/999999/domains/1"},
            ],
            names={"roles/999999": "Baker"},
        )
        self.assertEqual(problems(proposal), ["Baker doesn't exist anymore."])

    def test_problems_without_mention_syntax(self):
        """Problems quote texts as they read, not their mentions' syntax"""
        from governance.proposals.instructions import problems
        from governance.roles.models import Accountability

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        mention = f"Soup for @[Kitchen](role:{kitchen.pk})"
        soup = Accountability.objects.create(role=cook, text=mention)
        path = f"/roles/{cook.pk}/accountabilities"
        for instruction, problem in [
            (
                {
                    "op": "replace",
                    "path": f"{path}/{soup.pk}",
                    "original_value": "Soup",
                    "value": "Stew",
                },
                "Cook: Soup for @Kitchen has been changed since the proposal was drafted.",
            ),
            (
                {"op": "remove", "path": f"{path}/999999", "original_value": mention},
                "Soup for @Kitchen doesn't exist anymore.",
            ),
        ]:
            with self.subTest(instruction=instruction):
                self.assertEqual(
                    problems(Proposal(circle=kitchen, instructions=[instruction])),
                    [problem],
                )

    def test_new_keys_once(self):
        """A key of something new is added once (the API takes any
        instructions): else the later one replaced the earlier, unchecked"""
        from governance.proposals.instructions import problems
        from governance.roles.models import Accountability

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        baker = Role.objects.create(name="Baker", circle=kitchen)
        Accountability.objects.create(role=cook, text="Soup")
        for instructions, problem in [
            (
                [
                    {"op": "add", "path": "/roles/n1"},
                    {"op": "add", "path": "/roles/n1"},
                    {"op": "add", "path": "/roles/n1/name", "value": "Waiter"},
                ],
                "The proposal adds n1 more than once.",
            ),
            (
                [
                    {
                        "op": "add",
                        "path": f"/roles/{cook.pk}/accountabilities/n1",
                        "value": "Soup",
                    },
                    {
                        "op": "add",
                        "path": f"/roles/{baker.pk}/accountabilities/n1",
                        "value": "Bread",
                    },
                ],
                "The proposal adds n1 more than once.",
            ),
        ]:
            with self.subTest(instructions=instructions):
                self.assertIn(
                    problem,
                    problems(Proposal(circle=kitchen, instructions=instructions)),
                )

    def test_added_and_removed_again(self):
        """A text the proposal adds and removes again (the API takes any
        instructions) leaves nothing, the other changes are adopted: it
        had no problems, but adopting it failed"""
        from governance.proposals.instructions import adopt, problems

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        ada = User.objects.create_user("ada@example.com")
        for changed in [False, True]:
            with self.subTest(changed=changed):
                cook = Role.objects.create(name=f"Cook {changed}", circle=kitchen)
                path = f"/roles/{cook.pk}/domains/n1"
                change = {"op": "replace", "path": path, "value": "Forks"}
                proposal = Proposal.objects.create(
                    circle=kitchen,
                    proposer=ada,
                    tension="Food",
                    created_at=timezone.now(),
                    instructions=[
                        {"op": "add", "path": path, "value": "Knives"},
                        *([change] if changed else []),
                        {"op": "remove", "path": path},
                        {
                            "op": "replace",
                            "path": f"/roles/{cook.pk}/aim",
                            "value": "Food",
                        },
                    ],
                )
                self.assertEqual(problems(proposal), [])
                adopt(proposal)
                cook.refresh_from_db()
                self.assertEqual(cook.purpose, "Food")
                self.assertFalse(cook.domains.exists())

    def test_moves_from_where_they_say(self):
        """A move's ``from`` names what its path moves (the API takes any
        instructions; the mails read the circle it left from it); adopted,
        it refers to what the proposal added by its ID like the path"""
        from governance.proposals.instructions import adopt, problems

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        waiter = Role.objects.create(name="Waiter", circle=kitchen)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        baker = Role.objects.create(name="Baker", circle=bakery)
        pantry = Role.objects.create(name="Pantry", is_circle=True, circle=kitchen)
        pantry.create_core_roles()
        move = {
            "op": "move",
            "path": f"/roles/{bakery.pk}/supporting_circle/roles/{cook.pk}",
            "from": f"/roles/{waiter.pk}",
        }
        self.assertEqual(
            problems(Proposal(circle=kitchen, instructions=[move])),
            [f"The app can't apply {move['path']} yet."],
        )
        # Out of a sub-circle: checked against the circle it names
        move = {
            "op": "move",
            "path": f"/roles/{baker.pk}",
            "from": f"/circles/{pantry.pk}/roles/{baker.pk}",
        }
        self.assertEqual(
            problems(Proposal(circle=kitchen, instructions=[move])),
            ["Baker isn't governed by Pantry."],
        )
        proposal = adopt(
            Proposal.objects.create(
                circle=kitchen,
                proposer=User.objects.create_user("ada@example.com"),
                tension="Bread",
                created_at=timezone.now(),
                instructions=[
                    {"op": "add", "path": "/roles/n1"},
                    {"op": "add", "path": "/roles/n1/name", "value": "Oven"},
                    {
                        "op": "move",
                        "path": f"/roles/{bakery.pk}/supporting_circle/roles/n1",
                        "from": "/roles/n1",
                    },
                ],
            )
        )
        oven = Role.objects.get(name="Oven")
        self.assertEqual(proposal.instructions[-1]["from"], f"/roles/{oven.pk}")

    def test_names_stripped(self):
        """Names and titles don't keep spaces around them (the API takes
        them): "Baker " was another name than "Baker", mentions of both
        stayed plain"""
        from governance.proposals.instructions import adopt, problems

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Role.objects.create(name="Baker", circle=kitchen)
        rename = {
            "op": "replace",
            "path": f"/roles/{cook.pk}/name",
            "original_value": "Cook",
        }
        self.assertEqual(
            problems(
                Proposal(circle=kitchen, instructions=[rename | {"value": "Baker "}])
            ),
            ["Kitchen already has a role named Baker."],
        )
        adopt(
            Proposal.objects.create(
                circle=kitchen,
                proposer=User.objects.create_user("ada@example.com"),
                tension="Soup",
                created_at=timezone.now(),
                instructions=[rename | {"value": " Chef "}],
            )
        )
        cook.refresh_from_db()
        self.assertEqual(cook.name, "Chef")

    def test_no_empty_names(self):
        """Names, titles, accountabilities and domains aren't emptied, e.g.
        from the API; purposes and policies' bodies may be empty"""
        from governance.proposals.instructions import problems
        from governance.roles.models import Policy

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        tea = Policy.objects.create(role=kitchen, title="Tea")
        for instruction in [
            {"op": "replace", "path": f"/roles/{cook.pk}/name", "value": " "},
            {"op": "replace", "path": f"/policies/{tea.pk}/title"},
            {"op": "add", "path": f"/roles/{cook.pk}/accountabilities/n1"},
        ]:
            with self.subTest(instruction=instruction):
                proposal = Proposal(circle=kitchen, instructions=[instruction])
                self.assertEqual(len(problems(proposal)), 1)
        proposal = Proposal(
            circle=kitchen,
            instructions=[
                {"op": "replace", "path": f"/roles/{cook.pk}/aim", "value": ""},
                {"op": "replace", "path": f"/policies/{tea.pk}/body", "value": ""},
            ],
        )
        self.assertEqual(problems(proposal), [])

    def test_no_bracket_in_role_names(self):
        """Mentions (``@[Name](role:ID)``) of roles named with "]" wouldn't
        render"""
        from governance.proposals.instructions import problems

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        for instructions in [
            [{"op": "replace", "path": f"/roles/{cook.pk}/name", "value": "Cook [EU]"}],
            [
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Ops]"},
            ],
        ]:
            with self.subTest(instructions=instructions):
                proposal = Proposal(circle=kitchen, instructions=instructions)
                self.assertEqual(
                    problems(proposal), ['Names of roles can\'t contain "]".']
                )

    def test_names_on_one_line(self):
        """Names and titles are one line (mails' subjects can't have line
        breaks), also from the API"""
        from governance.proposals.instructions import problems
        from governance.roles.models import Policy

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        tea = Policy.objects.create(role=kitchen, title="Tea")
        for instructions in [
            [{"op": "replace", "path": f"/roles/{cook.pk}/name", "value": "Co\nok"}],
            [{"op": "replace", "path": f"/policies/{tea.pk}/title", "value": "T\rea"}],
            [
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Ba\nker"},
            ],
        ]:
            with self.subTest(instructions=instructions):
                proposal = Proposal(circle=kitchen, instructions=instructions)
                self.assertIn(
                    problems(proposal)[0],
                    {
                        "Name can't contain line breaks.",
                        "Title can't contain line breaks.",
                    },
                )

    def test_names_too_long(self):
        """Names and titles longer than their field are a problem, not a
        server error (e.g. from the API)"""
        from governance.proposals.instructions import problems
        from governance.roles.models import Policy

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        tea = Policy.objects.create(role=kitchen, title="Tea")
        for instructions in [
            [{"op": "replace", "path": f"/roles/{cook.pk}/name", "value": "x" * 201}],
            [
                {
                    "op": "replace",
                    "path": f"/policies/{tea.pk}/title",
                    "value": "x" * 201,
                }
            ],
            [
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "x" * 201},
            ],
        ]:
            with self.subTest(instructions=instructions):
                proposal = Proposal(circle=kitchen, instructions=instructions)
                self.assertIn(
                    problems(proposal)[0],
                    {
                        "Name can't be longer than 200 characters.",
                        "Title can't be longer than 200 characters.",
                    },
                )

    def test_unique_role_names(self):
        """Two roles of the same name in a circle are ambiguous (mentions of
        them stay plain): adding, renaming or moving a role into a circle
        with another one of its name is a problem, also adopted by two
        proposals in turn; other changes of roles sharing a name aren't"""
        from governance.proposals.instructions import adopt, problems

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        baker = Role.objects.create(name="Baker", circle=kitchen)

        def adding(name):
            return Proposal(
                circle=kitchen,
                instructions=[
                    {"op": "add", "path": "/roles/n1"},
                    {"op": "add", "path": "/roles/n1/name", "value": name},
                ],
            )

        for proposal in [
            adding("cook"),
            adding("Secretary"),
            Proposal(
                circle=kitchen,
                instructions=[
                    {
                        "op": "replace",
                        "path": f"/roles/{cook.pk}/name",
                        "original_value": "Cook",
                        "value": "Baker",
                    }
                ],
            ),
            Proposal(
                circle=kitchen,
                instructions=[
                    {
                        "op": "move",
                        "path": f"/roles/{bakery.pk}/supporting_circle/roles/{baker.pk}",
                        "from": f"/roles/{baker.pk}",
                    }
                ],
            ),
        ]:
            with self.subTest(instructions=proposal.instructions):
                self.assertEqual(len(problems(proposal)), 1, problems(proposal))
        # Swapping names is fine
        swap = Proposal(
            circle=kitchen,
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Baker",
                },
                {
                    "op": "replace",
                    "path": f"/roles/{baker.pk}/name",
                    "original_value": "Baker",
                    "value": "Cook",
                },
            ],
        )
        self.assertEqual(problems(swap), [])
        first = adding("Waiter")
        second = adding("Waiter")
        for proposal in [first, second]:
            proposal.proposer = User.objects.create_user(
                f"{len(User.objects.all())}@example.com"
            )
            proposal.tension = "Service"
            proposal.created_at = timezone.now()
            proposal.save()
        adopt(first)
        self.assertEqual(problems(second), ["Kitchen already has a role named Waiter."])

    def test_unique_policy_titles(self):
        """Like adding one, renaming a policy or moving it into a circle
        with another one of its title is a problem (decided 2026-12-09);
        swapping titles isn't, nor other changes of policies sharing one"""
        from governance.proposals.instructions import problems
        from governance.roles.models import Policy

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        tea = Policy.objects.create(role=kitchen, title="Tea")
        noise = Policy.objects.create(role=kitchen, title="Noise")
        bakery_tea = Policy.objects.create(role=bakery, title="Tea")

        def rename(policy, title):
            return {
                "op": "replace",
                "path": f"/policies/{policy.pk}/title",
                "original_value": policy.title,
                "value": title,
            }

        for title, instructions in [
            ("tea", [rename(noise, "tea")]),
            (
                "Tea",
                [
                    {
                        "op": "move",
                        "path": f"/policies/{bakery_tea.pk}",
                        "from": f"/circles/{bakery.pk}/policies/{bakery_tea.pk}",
                    }
                ],
            ),
        ]:
            with self.subTest(instructions=instructions):
                self.assertEqual(
                    problems(Proposal(circle=kitchen, instructions=instructions)),
                    [f"Kitchen already has {title}."],
                )
        self.assertEqual(
            problems(
                Proposal(
                    circle=kitchen,
                    instructions=[rename(tea, "Noise"), rename(noise, "Tea")],
                )
            ),
            [],
        )
        # Sharing it before (e.g. from GlassFrog) isn't a problem
        Policy.objects.create(role=kitchen, title="Noise")
        self.assertEqual(
            problems(
                Proposal(
                    circle=kitchen,
                    instructions=[
                        {
                            "op": "replace",
                            "path": f"/policies/{noise.pk}/body",
                            "original_value": "",
                            "value": "Quiet",
                        }
                    ],
                )
            ),
            [],
        )

    def test_unique_texts(self):
        """Replacing an accountability or domain with a text its role has
        already is a problem like adding it (decided 2026-12-14); swapping
        them isn't"""
        from governance.proposals.instructions import problems
        from governance.roles.models import Accountability, Domain

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        soup, stew = (
            Accountability.objects.create(role=cook, text=text, position=position)
            for position, text in enumerate(["Soup", "Stew"])
        )
        _pots, pans = (
            Domain.objects.create(role=cook, text=t) for t in ["Pots", "Pans"]
        )

        def replace(kind, obj, value):
            return {
                "op": "replace",
                "path": f"/roles/{cook.pk}/{kind}/{obj.pk}",
                "original_value": obj.text,
                "value": value,
            }

        for instruction, problem in [
            (replace("accountabilities", stew, "Soup"), "Cook already has Soup."),
            (replace("domains", pans, "Pots"), "Cook already has Pots."),
        ]:
            with self.subTest(instruction=instruction):
                self.assertEqual(
                    problems(Proposal(circle=kitchen, instructions=[instruction])),
                    [problem],
                )
        swap = [
            replace("accountabilities", soup, "Stew"),
            replace("accountabilities", stew, "Soup"),
        ]
        self.assertEqual(problems(Proposal(circle=kitchen, instructions=swap)), [])

    def test_unique_after_several_changes(self):
        """Renamed and moved in one proposal, a role's name and a policy's
        title are checked where they end up"""
        from governance.proposals.instructions import problems
        from governance.roles.models import Policy

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Role.objects.create(name="Waiter", circle=kitchen)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        oven = Role.objects.create(name="Oven", circle=bakery)
        Policy.objects.create(role=bakery, title="Tea")
        noise = Policy.objects.create(role=kitchen, title="Noise")
        for instructions, problem in [
            (
                [
                    {
                        "op": "replace",
                        "path": f"/roles/{cook.pk}/name",
                        "original_value": "Cook",
                        "value": "Baker",
                    },
                    {
                        "op": "move",
                        "path": f"/roles/{bakery.pk}/supporting_circle/roles/{cook.pk}",
                        "from": f"/roles/{cook.pk}",
                    },
                ],
                "Bakery already has a role named Baker.",
            ),
            (
                [
                    {
                        "op": "move",
                        "path": f"/roles/{oven.pk}",
                        "from": f"/circles/{bakery.pk}/roles/{oven.pk}",
                    },
                    {
                        "op": "replace",
                        "path": f"/roles/{oven.pk}/name",
                        "original_value": "Oven",
                        "value": "Waiter",
                    },
                ],
                "Kitchen already has a role named Waiter.",
            ),
            (
                [
                    {
                        "op": "replace",
                        "path": f"/policies/{noise.pk}/title",
                        "original_value": "Noise",
                        "value": "Tea",
                    },
                    {
                        "op": "move",
                        "path": f"/roles/{bakery.pk}/supporting_circle/policies/{noise.pk}",
                        "from": f"/policies/{noise.pk}",
                    },
                ],
                "Bakery already has Tea.",
            ),
        ]:
            with self.subTest(instructions=instructions):
                self.assertEqual(
                    problems(Proposal(circle=kitchen, instructions=instructions)),
                    [problem],
                )

    def test_added_texts_come_last(self):
        """New accountabilities come after the existing ones, also after
        earlier ones were removed"""
        from governance.proposals.instructions import adopt
        from governance.roles.models import Accountability

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        for position, text in enumerate(["Soup", "Stew", "Salad"]):
            Accountability.objects.create(role=cook, text=text, position=position)
        cook.accountabilities.filter(text__in=["Soup", "Stew"]).delete()
        adopt(
            Proposal.objects.create(
                circle=kitchen,
                proposer=User.objects.create_user("ada@example.com"),
                tension="Dessert",
                created_at=timezone.now(),
                instructions=[
                    {
                        "op": "add",
                        "path": f"/roles/{cook.pk}/accountabilities/n1/description",
                        "value": "Dessert",
                    }
                ],
            )
        )
        self.assertEqual(
            list(cook.accountabilities.values_list("text", flat=True)),
            ["Salad", "Dessert"],
        )

    def test_conflict_markers(self):
        """Texts with conflict markers aren't adopted, e.g. from the API"""
        from governance.proposals.instructions import problems

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        proposal = Proposal(
            circle=kitchen,
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{cook.pk}/aim",
                    "original_value": "",
                    "value": "<<<<<<< currently\nSoup\n=======\nStew\n>>>>>>> proposal",
                },
            ],
        )
        self.assertEqual(
            problems(proposal), ["Cook: purpose still contains conflict markers."]
        )
        # Equals signs elsewhere are fine
        proposal.instructions[0]["value"] = "a ======= b"
        self.assertEqual(problems(proposal), [])

    def test_supporting_circle_only_add_and_remove(self):
        """Other operations on a role's circle aren't conversions"""
        from governance.proposals.instructions import problems

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        Role.objects.create(name="Baker", circle=bakery)
        path = f"/roles/{bakery.pk}/supporting_circle"
        for op in ["test", "replace"]:
            proposal = Proposal(circle=kitchen, instructions=[{"op": op, "path": path}])
            with self.subTest(op=op):
                self.assertEqual(
                    problems(proposal), [f"The app can't apply {path} yet."]
                )

    def test_tests_only_check_objects(self):
        """A test of a field or a text (from the API) isn't a hidden change"""
        from governance.proposals.instructions import problems

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen, purpose="Food")
        for path in [
            f"/roles/{cook.pk}/aim",
            f"/roles/{cook.pk}/name",
            f"/roles/{cook.pk}/accountabilities/n1",
        ]:
            proposal = Proposal(
                circle=kitchen,
                instructions=[{"op": "test", "path": path, "value": "Hidden"}],
            )
            with self.subTest(path=path):
                self.assertEqual(
                    problems(proposal), [f"The app can't apply {path} yet."]
                )

    def test_moves_need_circles(self):
        """Moving into or out of a role which isn't a circle (anymore, e.g.
        turned back since drafting, or from the API) is a problem; only a
        role of the circle becomes one by moving roles into it"""
        from governance.proposals.instructions import problems
        from governance.roles.models import Policy

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        waiter = Role.objects.create(name="Waiter", circle=kitchen)
        bakery = Role.objects.create(name="Bakery", is_circle=True, circle=kitchen)
        baker = Role.objects.create(name="Baker", circle=bakery)
        tea = Policy.objects.create(role=kitchen, title="Tea")
        lead = kitchen.roles.get(core_role="lead")

        def into(target, kind, obj):
            return {
                "op": "move",
                "from": f"/{kind}/{obj.pk}",
                "path": f"/roles/{target.pk}/supporting_circle/{kind}/{obj.pk}",
            }

        for instruction, expected in [
            (into(cook, "policies", tea), "Cook isn't a circle."),
            (into(lead, "roles", waiter), "Circle Lead isn't a circle."),
            (into(baker, "roles", waiter), "Baker isn't governed by Kitchen."),
            (
                {
                    "op": "move",
                    "from": f"/circles/{cook.pk}/roles/{waiter.pk}",
                    "path": f"/roles/{waiter.pk}",
                },
                "Cook isn't a circle.",
            ),
        ]:
            with self.subTest(instruction=instruction):
                proposal = Proposal(circle=kitchen, instructions=[instruction])
                self.assertEqual(problems(proposal), [expected])
        # Moving a role into a role of the circle makes it one
        proposal = Proposal(circle=kitchen, instructions=[into(cook, "roles", waiter)])
        self.assertEqual(problems(proposal), [])

    def test_new_circle_like_glassfrog(self):
        """GlassFrog turns a new role into a circle twice, before and after
        moving roles into it"""
        from governance.proposals.instructions import problems

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        circle = {"op": "add", "path": "/roles/n1/supporting_circle"}
        proposal = Proposal(
            circle=kitchen,
            instructions=[
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Pantry"},
                circle,
                {
                    "op": "move",
                    "from": f"/roles/{cook.pk}",
                    "path": f"/roles/n1/supporting_circle/roles/{cook.pk}",
                },
                circle | {"context": {"related_instruction": {"op": "add"}}},
            ],
        )
        self.assertEqual(problems(proposal), [])


class DescribeTest(TestCase):
    def test_moving_into_a_new_circle(self):
        """Roles moved into a circle the proposal creates read like moves"""
        from governance.proposals.describe import describe

        changes = describe(
            [
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Pantry"},
                {"op": "add", "path": "/roles/n1/supporting_circle"},
                {
                    "op": "move",
                    "from": "/roles/5",
                    "path": "/roles/n1/supporting_circle/roles/5",
                },
            ],
            {"roles/5": "Cook", "roles/n1": "Pantry"},
        )
        moved = [c for c in changes if c.action == "moved"]
        self.assertEqual(
            [(c.label, c.subject, c.new) for c in moved], [("Role", "Cook", "Pantry")]
        )

    def test_new_role_becoming_a_circle(self):
        """A role added and made a circle by moving a role into it reads as
        one addition once adopted, like before"""
        from governance.accounts.models import User
        from governance.proposals.describe import describe
        from governance.proposals.instructions import adopt

        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        proposal = adopt(
            Proposal.objects.create(
                circle=kitchen,
                proposer=User.objects.create_user("ada@example.com"),
                tension="Stock",
                created_at=timezone.now(),
                instructions=[
                    {"op": "add", "path": "/roles/n1"},
                    {"op": "add", "path": "/roles/n1/name", "value": "Pantry"},
                    {
                        "op": "move",
                        "from": f"/roles/{cook.pk}",
                        "path": f"/roles/n1/supporting_circle/roles/{cook.pk}",
                    },
                ],
            )
        )
        self.assertEqual(
            [
                (c.action, c.subject, c.details)
                for c in describe(proposal.instructions, proposal.names)
            ],
            [
                ("added", "Pantry", [("Name", "Pantry"), ("Circle", "yes")]),
                ("moved", "Cook", []),
            ],
        )


class CircleRepMovedUnderOwnLeadTest(TestCase):
    def test_moved_under_its_circle_reps_lead(self):
        """A circle without a Circle Lead of its own is led from above
        (1.4.2): moved under a circle its Circle Rep leads, the Circle Rep
        resigns (5.1.1), after the draft warned"""
        from django.core import mail

        from governance.proposals.instructions import adopt
        from governance.roles.models import Assignment

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Assignment.objects.create(role=kitchen.roles.get(core_role="lead"), user=ada)
        Assignment.objects.create(role=kitchen, user=ada)
        pantry = Role.objects.create(name="Pantry", circle=kitchen, is_circle=True)
        pantry.create_core_roles()
        Role.objects.create(name="Shelves", circle=pantry)
        Assignment.objects.create(role=pantry.roles.get(core_role="lead"), user=eve)
        bakery = Role.objects.create(name="Bakery", circle=kitchen, is_circle=True)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        representing = Assignment.objects.create(
            role=bakery.roles.get(core_role="rep"),
            user=eve,
            starts_on=timezone.localdate() - timezone.timedelta(days=30),
        )
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Bread belongs to the pantry",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "move",
                    "path": f"/roles/{pantry.pk}/supporting_circle/roles/{bakery.pk}",
                }
            ],
        )
        self.client.force_login(ada)
        response = self.client.get(proposal.get_absolute_url())
        self.assertContains(
            response,
            "Eve would lead Bakery while being its Circle Rep: adopting the proposal"
            " ends that assignment",
        )

        with self.captureOnCommitCallbacks(execute=True):
            adopt(proposal)
        representing.refresh_from_db()
        self.assertEqual(representing.ends_on, timezone.localdate())
        self.assertIn("eve@example.com", [m.to[0] for m in mail.outbox])
