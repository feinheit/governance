import ast
import importlib.util
from pathlib import Path

from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.proposals.models import Proposal
from governance.proposals.transitions import DRAWN, TRANSITIONS, transition
from governance.roles.models import Role


class TransitionsTest(TestCase):
    def test_diagram(self):
        """The help's diagram shows the transitions of the table"""
        path = Path(settings.BASE_DIR) / "scripts" / "proposal_states.py"
        spec = importlib.util.spec_from_file_location("proposal_states", path)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        self.assertEqual(set(script.transitions(script.LABELS["en"])), DRAWN)
        self.assertLessEqual(DRAWN, set(TRANSITIONS))

    def test_only_in_transitions(self):
        """No code outside transitions.py sets a proposal's status: creating
        one with a status (keywords) is fine, assigning or updating isn't"""
        base = Path(settings.BASE_DIR) / "governance"
        found = []
        for path in base.rglob("*.py"):
            if (
                path.name.startswith("test_")
                or "migrations" in path.parts
                or path.name == "transitions.py"
            ):
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                assigned = isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Attribute) and target.attr == "status"
                    for target in node.targets
                )
                updated = (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "update"
                    and any(keyword.arg == "status" for keyword in node.keywords)
                )
                if assigned or updated:
                    found.append(f"{path.relative_to(base)}:{node.lineno}")
        self.assertEqual(found, [])

    def test_transition(self):
        """Only from the expected statuses, only edges of the table; the
        invariants, e.g. a new round back in the draft"""
        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        now = timezone.now()
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Soup",
            created_at=now,
            status=Proposal.PUBLISHED,
            published_at=now,
            deadline=now,
        )
        self.assertFalse(
            transition(proposal, Proposal.WITHDRAWN, from_={Proposal.IN_MEETING})
        )
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, Proposal.PUBLISHED)
        with self.assertRaises(RuntimeError):
            transition(proposal, Proposal.PUBLISHED, from_={Proposal.PUBLISHED})
        self.assertTrue(
            transition(proposal, Proposal.IN_MEETING, from_={Proposal.PUBLISHED})
        )
        proposal.refresh_from_db()
        self.assertIsNotNone(proposal.waiting_since)
        self.assertTrue(
            transition(proposal, Proposal.DRAFT, from_={Proposal.IN_MEETING})
        )
        proposal.refresh_from_db()
        self.assertEqual(
            (
                proposal.status,
                proposal.published_at,
                proposal.deadline,
                proposal.waiting_since,
                proposal.meeting,
            ),
            (Proposal.DRAFT, None, None, None, None),
        )
        self.assertIsNotNone(proposal.responses_since)
        self.assertTrue(
            transition(proposal, Proposal.WITHDRAWN, from_={Proposal.DRAFT})
        )
        proposal.refresh_from_db()
        self.assertTrue(proposal.withdrawn_as_draft)
        self.assertIsNotNone(proposal.decided_at)
