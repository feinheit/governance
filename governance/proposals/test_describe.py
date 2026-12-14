from django.test import SimpleTestCase
from django.utils import translation

from governance.proposals.describe import describe, summarize


class SummaryTest(SimpleTestCase):
    @translation.override("en")
    def test_summary(self):
        """One line per role or policy: added, changed, removed or moved"""
        instructions = [
            {"op": "add", "path": "/roles/n1"},
            {"op": "add", "path": "/roles/n1/name", "value": "Baker"},
            {"op": "add", "path": "/roles/n1/aim", "value": "Bread"},
            {
                "op": "replace",
                "path": "/roles/2/name",
                "original_value": "Cook",
                "value": "Chef",
            },
            {
                "op": "add",
                "path": "/roles/2/accountabilities/n2",
                "value": "Soups",
            },
            {"op": "remove", "path": "/policies/3"},
            {"op": "add", "path": "/roles/4/supporting_circle/roles/5"},
        ]
        names = {
            "roles/2": "Cook",
            "policies/3": "Tea",
            "roles/4": "Bakery",
            "roles/5": "Pastry",
        }
        self.assertEqual(
            [
                (s.action, s.kind, s.name, s.target)
                for s in summarize(describe(instructions, names))
            ],
            [
                ("added", "Role", "Baker", ""),
                ("changed", "Role", "Cook", ""),
                ("removed", "Policy", "Tea", ""),
                ("moved", "Role", "Pastry", "Bakery"),
            ],
        )

    @translation.override("en")
    def test_moving_a_new_role(self):
        """A role the proposal adds and moves reads as a move (the API's
        order; the forms only move existing roles)"""
        instructions = [
            {"op": "add", "path": "/roles/n1"},
            {"op": "add", "path": "/roles/n1/name", "value": "Oven"},
            {
                "op": "move",
                "path": "/roles/4/supporting_circle/roles/n1",
                "from": "/roles/n1",
            },
        ]
        names = {"roles/4": "Bakery", "roles/n1": "Oven"}
        self.assertEqual(
            [
                (c.action, c.label, c.subject, c.new)
                for c in describe(instructions, names)
            ],
            [("added", "Role", "Oven", ""), ("moved", "Role", "Oven", "Bakery")],
        )
