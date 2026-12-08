from django.conf import settings
from django.core import mail
from django.test import TestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.notifications.mails import recipients
from governance.proposals.models import Proposal, Response
from governance.proposals.process import (
    back_to_draft,
    draft_again,
    publish,
    respond,
    retract,
)
from governance.roles.models import Assignment, Role


class NotificationsTest(TestCase):
    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user(
            "bob@example.com", full_name="Bob", language="de"
        )
        self.eve = User.objects.create_user("eve@example.com", full_name="Eve")
        self.zoe = User.objects.create_user("zoe@example.com", full_name="Zoe")
        self.anchor = Role.objects.create(name="Example Ltd", is_circle=True)
        self.kitchen = Role.objects.create(
            name="Kitchen", is_circle=True, circle=self.anchor
        )
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        for user in [self.ada, self.bob]:
            Assignment.objects.create(role=self.cook, user=user)

    def test_recipients(self):
        """The members, and whoever wants to know everything"""
        self.assertEqual(set(recipients(self.kitchen)), {self.ada, self.bob})
        self.assertEqual(set(recipients(self.anchor)), set())
        self.zoe.notify_all = True
        self.zoe.save()
        self.assertEqual(set(recipients(self.kitchen)), {self.ada, self.bob, self.zoe})
        self.assertEqual(set(recipients(self.anchor)), {self.zoe})

    def waiter(self, user):
        waiter = Role.objects.create(name="Waiter", circle=self.kitchen)
        Assignment.objects.create(role=waiter, user=user)
        return waiter

    def test_mails(self):
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.waiter(self.eve),
            tension="Better name",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                }
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
        )
        with self.captureOnCommitCallbacks(execute=True):
            publish(proposal)
        self.assertEqual(
            sorted(m.to[0] for m in mail.outbox),
            ["ada@example.com", "bob@example.com", "eve@example.com"],
        )
        to_bob = next(m for m in mail.outbox if m.to == ["bob@example.com"])
        self.assertIn("Vorschlag in Kitchen: Better name", to_bob.subject)
        to_ada = next(m for m in mail.outbox if m.to == ["ada@example.com"])
        self.assertIn("- Cook\n  + Chef", to_ada.body)
        self.assertIn(f"/proposals/{proposal.pk}/", to_ada.body)
        # A little HTML too: the proposal linked, the changes marked, inline
        # styles (no stylesheet in mails)
        html, kind = to_ada.alternatives[0]
        self.assertEqual(kind, "text/html")
        self.assertIn("Hello Ada,", html)
        self.assertIn(f'href="{settings.BASE_URL}/proposals/{proposal.pk}/"', html)
        self.assertIn('<del style="', html)
        self.assertNotIn("class=", html)
        self.assertIn("changed: Cook", " ".join(html.split()))

        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            back_to_draft(proposal)
        self.assertEqual(len(mail.outbox), 3)
        self.assertIn("back to the draft", mail.outbox[0].body)

        # Withdrawn by its proposer: everybody learns where it went
        with self.captureOnCommitCallbacks(execute=True):
            publish(proposal)
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            retract(proposal)
        self.assertEqual(
            sorted(m.to[0] for m in mail.outbox),
            ["ada@example.com", "bob@example.com", "eve@example.com"],
        )
        self.assertIn("has withdrawn", mail.outbox[0].body)
        proposal = draft_again(proposal)

        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            publish(proposal)
            respond(proposal, self.ada, Response.CONSENT)
            respond(proposal, self.bob, Response.CONSENT)
        # Bob reads German
        adopted = [
            m for m in mail.outbox if m.subject.startswith(("Adopted", "Angenommen"))
        ]
        self.assertEqual(
            sorted(m.to[0] for m in adopted),
            ["ada@example.com", "bob@example.com", "eve@example.com"],
        )

    def test_turned_into_a_circle(self):
        """The label says what happened, without "changed" after it"""
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.waiter(self.eve),
            tension="Grows",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "add",
                    "path": f"/roles/{self.cook.pk}/supporting_circle",
                    "value": {},
                }
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
        )
        with self.captureOnCommitCallbacks(execute=True):
            publish(proposal)
        to_ada = next(m for m in mail.outbox if m.to == ["ada@example.com"])
        self.assertIn("* Turned into a circle: Cook", to_ada.body)
        self.assertRegex(
            to_ada.alternatives[0][0], r"Turned into a circle</strong>:\s+Cook"
        )
        to_bob = next(m for m in mail.outbox if m.to == ["bob@example.com"])
        self.assertIn("* Zum Kreis gemacht: Cook", to_bob.body)

    def test_drafts_linked_for_their_proposer_only(self):
        """Mails about a proposal which is a draft again link it only for
        its proposer, the others can't open it"""
        from governance.notifications import mails

        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.waiter(self.eve),
            tension="Better name",
            created_at=timezone.now(),
        )
        url = f"/proposals/{proposal.pk}/"
        for send in [
            lambda: mails.proposal_back_to_draft(proposal),
            lambda: mails.proposal_conflicting(proposal, ["Gone"], None),
            lambda: mails.proposal_followed(proposal, self.kitchen, None),
        ]:
            mail.outbox = []
            send()
            html = {m.to[0]: m.alternatives[0][0] for m in mail.outbox}
            self.assertNotIn(url, html["ada@example.com"])
            self.assertIn(url, html["eve@example.com"])

    def test_followed_without_adoption(self):
        """A proposal following its roles moved by something else than an
        adoption (e.g. a meeting) says where they went instead of "None"."""
        from governance.notifications import mails

        proposal = Proposal.objects.create(
            circle=self.anchor,
            proposer=self.eve,
            tension="Better name",
            status=Proposal.IN_MEETING,
            created_at=timezone.now(),
        )
        mails.proposal_followed(proposal, self.kitchen, None)
        to_ada = next(m for m in mail.outbox if m.to == ["ada@example.com"])
        self.assertNotIn("None", to_ada.body)
        self.assertIn("moved from Kitchen to Example Ltd", to_ada.body)
        self.assertNotIn("None", to_ada.alternatives[0][0])

    def test_html_language(self):
        """The HTML is in the recipient's language"""
        from governance.notifications import mails

        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            tension="Better name",
            created_at=timezone.now(),
        )
        mails.proposal_retracted(proposal)
        html = {m.to[0]: m.alternatives[0][0] for m in mail.outbox}
        self.assertIn('<html lang="en">', html["ada@example.com"])
        self.assertIn('<html lang="de">', html["bob@example.com"])

    def test_without_changes(self):
        """A proposal without changes to describe has no heading for them"""
        from governance.notifications import mails

        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            tension="Better name",
            created_at=timezone.now(),
        )
        mails.proposal_adopted(proposal)
        to_ada = next(m for m in mail.outbox if m.to == ["ada@example.com"])
        self.assertNotIn("Changes", to_ada.body)
        self.assertNotIn("Changes", to_ada.alternatives[0][0])

    def test_copy_of_a_withdrawn_draft(self):
        """An original withdrawn as its proposer's draft (e.g. with its role)
        withdraws its copies without showing their copiers the draft"""
        from governance.proposals.transitions import transition

        original = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            tension="Private draft",
            created_at=timezone.now(),
        )
        copy = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="The copy",
            status=Proposal.IN_MEETING,
            copied_from=original,
            created_at=timezone.now(),
        )
        with self.captureOnCommitCallbacks(execute=True):
            transition(original, Proposal.WITHDRAWN, from_={Proposal.DRAFT})
        copy.refresh_from_db()
        self.assertEqual(copy.status, Proposal.WITHDRAWN)
        (to_ada,) = mail.outbox
        for body in [to_ada.body, to_ada.alternatives[0][0]]:
            self.assertNotIn("Private draft", body)
            self.assertNotIn(f"/proposals/{original.pk}/", body)

    def test_html_for_every_mail(self):
        """Every mail has its HTML next to its text"""
        folder = settings.BASE_DIR / "governance" / "templates" / "notifications"
        for text in folder.glob("[!_]*.txt"):
            with self.subTest(mail=text.stem):
                self.assertTrue(text.with_suffix(".html").exists())

    def test_markdown_in_html(self):
        """Texts are Markdown in the HTML, mentions link the roles"""
        from governance.templatetags.governance import mail_markdown

        html = str(mail_markdown(f"## Why\n\n@[Cook](role:{self.cook.pk}) **now**"))
        self.assertIn(f'href="{settings.BASE_URL}/roles/{self.cook.pk}/"', html)
        self.assertIn("<strong>now</strong>", html)
        self.assertIn('<h2 style="', html)

    def test_special_characters(self):
        """Ampersands and angle brackets in texts are escaped once in the
        HTML and stay as they are in the text"""
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.waiter(self.eve),
            tension="R&D <needs> more",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                }
            ],
        )
        with self.captureOnCommitCallbacks(execute=True):
            publish(proposal)
        to_ada = next(m for m in mail.outbox if m.to == ["ada@example.com"])
        self.assertIn("R&D <needs> more", to_ada.body)
        html = to_ada.alternatives[0][0]
        self.assertIn("R&amp;D &lt;needs&gt; more", html)
        self.assertNotIn("&amp;amp;", html)

    def test_images_in_html(self):
        """Images in texts are links in mails, nothing loads by itself"""
        from governance.templatetags.governance import mail_diff, mail_markdown

        for html in [
            str(mail_markdown("See ![The chart](/media/chart.png)")),
            str(mail_diff("Old ![The chart](/media/chart.png)", "See ![](/a.png)")),
        ]:
            self.assertNotIn("<img", html)
            self.assertIn(f'href="{settings.BASE_URL}/media/', html)
        self.assertIn(">The chart</a>", str(mail_markdown("![The chart](/c.png)")))

    def test_mention_in_the_subject(self):
        """The subject names mentioned roles like the body, by their current
        name, without the mention syntax"""
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.waiter(self.eve),
            tension=f"@[Cooks](role:{self.cook.pk}) need a new name",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                }
            ],
        )
        with self.captureOnCommitCallbacks(execute=True):
            publish(proposal)
        self.assertIn("Kitchen: @Cook need a new name", mail.outbox[0].subject)

    def test_changes_in_the_recipients_language(self):
        """The changes are described in each recipient's language, not in
        the language of whoever caused the mail"""
        from django.utils.translation import override

        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            role=self.cook,
            tension="Bread",
            created_at=timezone.now(),
            instructions=[
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Baker"},
            ],
        )
        with override("en"), self.captureOnCommitCallbacks(execute=True):
            publish(proposal)
        to_bob = next(m for m in mail.outbox if m.to == ["bob@example.com"])
        self.assertIn("Rolle hinzugefügt", to_bob.body)

    def test_responses(self):
        """Questions go to the proposer, their answers to everybody who got
        the proposal (decided 2026-11-29);
        requests for a meeting to the proposer and the Secretary, who
        prepares it. Consents stay silent."""
        secretary = self.kitchen.roles.create(name="Secretary", core_role="secretary")
        Assignment.objects.create(role=secretary, user=self.zoe)
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            role=self.waiter(self.eve),
            tension="Better name",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                }
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
        )
        publish(proposal)

        def sent(user, kind, text=""):
            mail.outbox = []
            with self.captureOnCommitCallbacks(execute=True):
                respond(proposal, user, kind, text)
            return {m.to[0]: m for m in mail.outbox}

        to = sent(self.ada, Response.COMMENT, "Why Chef?")
        self.assertEqual(list(to), ["eve@example.com"])
        self.assertIn("Ada", to["eve@example.com"].body)
        self.assertIn("Why Chef?", to["eve@example.com"].body)
        self.assertIn(f"/proposals/{proposal.pk}/", to["eve@example.com"].body)

        # The proposer's answer goes to everybody who got the proposal, also
        # those who didn't ask (Zoe)
        sent(self.bob, Response.COMMENT, "And when?")
        to = sent(self.eve, Response.COMMENT, "Shorter, and now.")
        self.assertEqual(
            sorted(to), ["ada@example.com", "bob@example.com", "zoe@example.com"]
        )
        self.assertIn("Shorter, and now.", to["ada@example.com"].body)
        self.assertIn("Antwort", to["bob@example.com"].subject)  # German
        # Not to those who left the circle meanwhile
        Assignment.objects.filter(user=self.bob).update(ends_on=timezone.localdate())
        to = sent(self.eve, Response.COMMENT, "Tomorrow.")
        self.assertEqual(sorted(to), ["ada@example.com", "zoe@example.com"])
        Assignment.objects.filter(user=self.bob).update(ends_on=None)

        self.assertEqual(sent(self.ada, Response.CONSENT), {})

        to = sent(self.bob, Response.MEETING, "Too short")
        self.assertEqual(sorted(to), ["eve@example.com", "zoe@example.com"])
        self.assertIn("Too short", to["zoe@example.com"].body)
        # Why the Secretary gets it, not the proposer
        hint = "because you schedule the governance meetings of Kitchen"
        self.assertIn(hint, to["zoe@example.com"].body)
        self.assertNotIn(hint, to["eve@example.com"].body)

        # Without a Secretary the Facilitator stands in (constitution 5.3.6)
        Assignment.objects.filter(role=secretary).delete()
        facilitator = self.kitchen.roles.create(
            name="Facilitator", core_role="facilitator"
        )
        Assignment.objects.create(role=facilitator, user=self.zoe)
        proposal.pk = None
        proposal.status = Proposal.DRAFT
        proposal.save()
        publish(proposal)
        to = sent(self.bob, Response.MEETING, "Still too short")
        self.assertEqual(sorted(to), ["eve@example.com", "zoe@example.com"])

    def test_greeting(self):
        """Mails greet the recipient by their first name in their language
        and end with a link to the overview of the mails"""
        self.bob.full_name = "Bob Müller"
        self.bob.save()
        proposal = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            role=self.cook,
            tension="Better name",
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                }
            ],
            names={f"roles/{self.cook.pk}": "Cook"},
        )
        with self.captureOnCommitCallbacks(execute=True):
            publish(proposal)
        bodies = {m.to[0]: m.body for m in mail.outbox}
        self.assertTrue(bodies["ada@example.com"].startswith("Hello Ada,\n\n"))
        self.assertTrue(bodies["bob@example.com"].startswith("Hallo Bob,\n\n"))
        self.assertIn("/help/mails/", bodies["ada@example.com"])

    def test_setting(self):
        """Mails about everything, chosen in the settings"""
        self.client.force_login(self.zoe)
        response = self.client.get(f"/people/{self.zoe.pk}/")
        self.assertContains(response, "About the circles I'm a member of")
        self.client.post(
            "/accounts/settings/",
            {"full_name": "Zoe", "language": "en", "notify_all": "True"},
        )
        self.zoe.refresh_from_db()
        self.assertTrue(self.zoe.notify_all)
        self.assertContains(
            self.client.get(f"/people/{self.zoe.pk}/"),
            "About everything in all circles",
        )
        # Not on others' pages
        self.assertNotContains(self.client.get(f"/people/{self.ada.pk}/"), "Mails")


class AffectedTest(TestCase):
    def test_role_leads_of_removed_roles(self):
        """Who loses a role with the proposal is told, though not a member
        anymore when the mail goes out"""
        from governance.proposals.instructions import adopt

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        dishwasher = Role.objects.create(name="Dishwasher", circle=kitchen)
        Assignment.objects.create(role=cook, user=ada)
        Assignment.objects.create(role=dishwasher, user=eve)
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Machines",
            created_at=timezone.now(),
            instructions=[{"op": "remove", "path": f"/roles/{dishwasher.pk}"}],
        )
        with self.captureOnCommitCallbacks(execute=True):
            adopt(proposal)
        self.assertEqual(
            sorted(m.to[0] for m in mail.outbox), ["ada@example.com", "eve@example.com"]
        )

    def test_role_leads_since_today_of_roles_removed_in_a_meeting(self):
        """Who got the role today and loses it in a meeting gets its outputs
        too, like adopting async"""
        from governance.meetings.activity import end_meeting
        from governance.meetings.models import Meeting
        from governance.proposals.instructions import adopt

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        eve = User.objects.create_user("eve@example.com", full_name="Eve")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        cook = Role.objects.create(name="Cook", circle=kitchen)
        dishwasher = Role.objects.create(name="Dishwasher", circle=kitchen)
        Assignment.objects.create(role=cook, user=ada)
        Assignment.objects.create(
            role=dishwasher, user=eve, starts_on=timezone.localdate()
        )
        meeting = Meeting.objects.create(
            circle=kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        meeting.attendees.set([ada])
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Machines",
            created_at=timezone.now(),
            meeting=meeting,
            instructions=[{"op": "remove", "path": f"/roles/{dishwasher.pk}"}],
        )
        with self.captureOnCommitCallbacks(execute=True):
            adopt(proposal)
            end_meeting(meeting)
        self.assertEqual(
            sorted(m.to[0] for m in mail.outbox), ["ada@example.com", "eve@example.com"]
        )

    def test_moved_into_a_sub_circle(self):
        """The Secretary of the circle a role moves into invites it to its
        meetings, its Circle Leads want to know; not its other members"""
        from governance.meetings.activity import end_meeting
        from governance.meetings.models import Meeting
        from governance.proposals.instructions import adopt

        ada, eve, sam, lou, hal = (
            User.objects.create_user(f"{name}@example.com", full_name=name)
            for name in ["ada", "eve", "sam", "lou", "hal"]
        )
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Assignment.objects.create(role=cook, user=ada)
        bakery = Role.objects.create(name="Bakery", circle=kitchen, is_circle=True)
        bakery.create_core_roles()
        Role.objects.create(name="Baker", circle=bakery)
        oven = Role.objects.create(name="Oven", circle=bakery, is_circle=True)
        oven.create_core_roles()
        Assignment.objects.create(role=oven.roles.get(core_role="secretary"), user=sam)
        Assignment.objects.create(role=oven.roles.get(core_role="lead"), user=lou)
        Assignment.objects.create(
            role=Role.objects.create(name="Heater", circle=oven), user=hal
        )
        dishwasher = Role.objects.create(name="Dishwasher", circle=kitchen)
        Assignment.objects.create(role=dishwasher, user=eve)

        def move(role, meeting=None):
            return Proposal.objects.create(
                circle=kitchen,
                proposer=ada,
                tension="Ovens",
                created_at=timezone.now(),
                meeting=meeting,
                instructions=[
                    {
                        "op": "move",
                        "path": f"/roles/{oven.pk}/supporting_circle/roles/{role.pk}",
                    }
                ],
            )

        expected = [
            "ada@example.com",
            "eve@example.com",
            "lou@example.com",
            "sam@example.com",
        ]
        with self.captureOnCommitCallbacks(execute=True):
            adopt(move(cook))
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), expected)

        mail.outbox = []
        meeting = Meeting.objects.create(
            circle=kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        meeting.attendees.set([ada])
        with self.captureOnCommitCallbacks(execute=True):
            adopt(move(dishwasher, meeting))
            end_meeting(meeting)
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), expected)

        # Without Secretary, whoever fills the role hears it (5.3.6)
        Assignment.objects.filter(user=sam).delete()
        Assignment.objects.create(
            role=oven.roles.get(core_role="facilitator"), user=hal
        )
        mail.outbox = []
        porter = Role.objects.create(name="Porter", circle=kitchen)
        with self.captureOnCommitCallbacks(execute=True):
            adopt(move(porter))
        self.assertEqual(
            sorted(m.to[0] for m in mail.outbox),
            ["ada@example.com", "hal@example.com", "lou@example.com"],
        )

    def test_moved_out_of_a_sub_circle(self):
        """Like moving into it: the sub-circle's Secretary and Circle Leads
        hear about it"""
        from governance.proposals.instructions import adopt

        ada, sam, lou, hal = (
            User.objects.create_user(f"{name}@example.com", full_name=name)
            for name in ["ada", "sam", "lou", "hal"]
        )
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Assignment.objects.create(
            role=Role.objects.create(name="Cook", circle=kitchen), user=ada
        )
        bakery = Role.objects.create(name="Bakery", circle=kitchen, is_circle=True)
        bakery.create_core_roles()
        Assignment.objects.create(
            role=bakery.roles.get(core_role="secretary"), user=sam
        )
        Assignment.objects.create(role=bakery.roles.get(core_role="lead"), user=lou)
        Role.objects.create(name="Baker", circle=bakery)
        oven = Role.objects.create(name="Oven", circle=bakery)
        Assignment.objects.create(role=oven, user=hal)
        with self.captureOnCommitCallbacks(execute=True):
            adopt(
                Proposal.objects.create(
                    circle=kitchen,
                    proposer=ada,
                    tension="Ovens",
                    created_at=timezone.now(),
                    instructions=[
                        {
                            "op": "move",
                            "path": f"/roles/{oven.pk}",
                            "from": f"/circles/{bakery.pk}/roles/{oven.pk}",
                        }
                    ],
                )
            )
        self.assertEqual(
            sorted(m.to[0] for m in mail.outbox),
            [
                "ada@example.com",
                "hal@example.com",
                "lou@example.com",
                "sam@example.com",
            ],
        )

    def test_nothing_for_people_who_left(self):
        from governance.proposals.instructions import adopt

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        eve = User.objects.create_user(
            "eve@example.com", full_name="Eve", is_active=False
        )
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        Assignment.objects.create(
            role=Role.objects.create(name="Cook", circle=kitchen), user=ada
        )
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=eve,  # Published before she left
            tension="Soup",
            created_at=timezone.now(),
            instructions=[
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Baker"},
            ],
        )
        with self.captureOnCommitCallbacks(execute=True):
            adopt(proposal)
        self.assertEqual([m.to[0] for m in mail.outbox], ["ada@example.com"])
