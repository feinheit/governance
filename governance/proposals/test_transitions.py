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


def status_changes(code):
    """The lines changing a status: assigned, set, updated"""

    def names_status(node):
        return isinstance(node, ast.Constant) and node.value == "status"

    lines = []
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Assign):
            targets = [
                element
                for target in node.targets
                for element in getattr(target, "elts", [target])
            ]
            if any(
                isinstance(target, ast.Attribute) and target.attr == "status"
                for target in targets
            ):
                lines.append(node.lineno)
        elif isinstance(node, ast.Call) and isinstance(
            node.func, ast.Attribute | ast.Name
        ):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
            if (
                (
                    name == "setattr"
                    and len(node.args) > 1
                    and names_status(node.args[1])
                )
                or (
                    name == "update"
                    and (
                        any(keyword.arg == "status" for keyword in node.keywords)
                        or any(
                            isinstance(argument, ast.Dict)
                            and any(names_status(key) for key in argument.keys)
                            for argument in arguments
                        )
                    )
                )
                or (
                    name == "bulk_update"
                    and any(
                        isinstance(argument, ast.List | ast.Tuple | ast.Set)
                        and any(names_status(element) for element in argument.elts)
                        for argument in arguments
                    )
                )
            ):
                lines.append(node.lineno)
    return lines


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
            found += [
                f"{path.relative_to(base)}:{line}"
                for line in status_changes(path.read_text())
            ]
        self.assertEqual(found, [])
        # It finds them
        for code in [
            "p.status = 'draft'",
            "p.status, x = 'draft', 1",
            "setattr(p, 'status', 'draft')",
            "Proposal.objects.update(status='draft')",
            "Proposal.objects.update(**{'status': 'draft'})",
            "Proposal.objects.bulk_update(ps, ['status'])",
        ]:
            self.assertEqual(status_changes(code), [1], code)
        self.assertEqual(status_changes("Proposal.objects.create(status='x')"), [])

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
        # The invariants aren't the callers' to change
        with self.assertRaises(RuntimeError):
            transition(
                proposal,
                Proposal.IN_MEETING,
                from_={Proposal.PUBLISHED},
                waiting_since=None,
            )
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
