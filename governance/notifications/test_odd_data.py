"""Every mail with odd data: special characters, empty texts, people
without names, archived roles, images, long texts, both languages"""

import datetime as dt
import re

from django.core import mail
from django.test import TestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.meetings.models import AgendaItem, Election, Meeting
from governance.notifications import mails
from governance.proposals.models import Proposal, Response
from governance.roles.models import Assignment, Role


ODD = 'R&D <b>bold</b> "quoted" & more'


class OddDataTest(TestCase):
    def setUp(self):
        # Ada has no name, Bob reads German, Zoe wants everything
        self.ada = User.objects.create_user("ada@example.com")
        self.bob = User.objects.create_user(
            "bob@example.com", full_name="Bob", language="de"
        )
        self.eve = User.objects.create_user("eve@example.com", full_name=ODD)
        User.objects.create_user("zoe@example.com", full_name="Zoe", notify_all=True)
        self.anchor = Role.objects.create(name=f"Anchor {ODD}", is_circle=True)
        self.kitchen = Role.objects.create(
            name=f"Kitchen {ODD}", is_circle=True, circle=self.anchor
        )
        self.kitchen.create_core_roles()
        self.cook = Role.objects.create(name=f"Cook {ODD}", circle=self.kitchen)
        self.old = Role.objects.create(
            name="Old", circle=self.kitchen, archived_on=dt.date(2026, 1, 1)
        )
        for role, user in [
            (self.cook, self.ada),
            (self.cook, self.bob),
            (self.kitchen.roles.get(core_role="secretary"), self.bob),
            (self.kitchen.roles.get(core_role="lead"), self.eve),
        ]:
            Assignment.objects.create(
                role=role, user=user, focus=ODD, starts_on=dt.date(2026, 1, 1)
            )
        self.text = (
            f"{ODD}\n\n@[Old](role:{self.old.pk}) ![An image](/media/a.png)"
            " ![](https://example.com/pixel.gif)\n\n" + "Long text. " * 500
        )

    def proposal(self, **kwargs):
        return Proposal.objects.create(**{
            "circle": self.kitchen,
            "proposer": self.eve,
            "tension": self.text,
            "created_at": timezone.now(),
            "instructions": [
                {
                    "op": "replace",
                    "path": f"/roles/{self.cook.pk}/name",
                    "original_value": self.cook.name,
                    "value": f"{ODD} " + "renamed " * 20,
                },
                {
                    "op": "add",
                    "path": f"/roles/{self.cook.pk}/accountabilities/-",
                    "value": self.text,
                },
            ],
            "names": {f"roles/{self.cook.pk}": self.cook.name},
            **kwargs,
        })

    def check(self, name):
        """The mails just sent have nothing left over in their text and
        HTML"""
        self.assertTrue(mail.outbox, name)
        for message in mail.outbox:
            user = User.objects.get(email=message.to[0])
            html = message.alternatives[0][0]
            with self.subTest(mail=name, to=user.email):
                for part in [message.subject, message.body, html]:
                    self.assertNotIn("None", part)
                    self.assertNotIn("](role:", part)
                    self.assertNotIn("{{", part)
                    self.assertNotIn("{%", part)
                for part in [message.subject, message.body]:
                    self.assertNotIn("&amp;", part)
                    self.assertNotIn("&lt;", part)
                    self.assertNotIn("&quot;", part)
                self.assertNotIn("<b>", html)
                self.assertNotIn("&amp;amp;", html)
                self.assertNotIn("&amp;lt;", html)
                self.assertNotIn("<img", html)
                self.assertIn(f'<html lang="{user.language or "en"}">', html)
                for href in re.findall(r'href="([^"]*)"', html):
                    self.assertTrue(href.startswith(("http://", "https://")), href)
                if user.full_name:
                    self.assertIn(user.full_name.split()[0], message.body)
        mail.outbox = []

    def test_proposals(self):
        published = self.proposal(status=Proposal.PUBLISHED)
        waiting = self.proposal(status=Proposal.IN_MEETING)
        draft = self.proposal()
        adopted = self.proposal(status=Proposal.ADOPTED, decided_at=timezone.now())
        withdrawn = self.proposal(
            status=Proposal.WITHDRAWN, decided_at=timezone.now(), tension=""
        )
        copy = self.proposal(
            status=Proposal.WITHDRAWN, copied_from=withdrawn, proposer=self.ada
        )
        empty = self.proposal(status=Proposal.ADOPTED, tension="", instructions=[])
        # A role's policy for its domains, recorded as adopted
        policy = self.proposal(status=Proposal.ADOPTED, role=self.cook)
        for name, send in [
            ("published", lambda: mails.proposal_published(published)),
            ("back to draft", lambda: mails.proposal_back_to_draft(draft)),
            ("followed", lambda: mails.proposal_followed(waiting, self.anchor, None)),
            (
                "followed draft",
                lambda: mails.proposal_followed(draft, self.anchor, adopted),
            ),
            ("to meeting", lambda: mails.proposal_to_meeting(waiting, [ODD])),
            ("back to async", lambda: mails.proposal_back_to_async(published)),
            ("adopted as", lambda: mails.proposal_adopted_as(withdrawn, adopted)),
            ("conflicting", lambda: mails.proposal_conflicting(draft, [ODD], adopted)),
            ("conflicting", lambda: mails.proposal_conflicting(draft, [], None)),
            ("expired", lambda: mails.proposal_expired(draft)),
            ("copy withdrawn", lambda: mails.copy_withdrawn(copy, withdrawn)),
            ("retracted", lambda: mails.proposal_retracted(withdrawn)),
            ("adopted", lambda: mails.proposal_adopted(adopted)),
            ("adopted without changes", lambda: mails.proposal_adopted(empty)),
            ("withdrawn", lambda: mails.proposal_withdrawn(withdrawn)),
            ("withdrawn", lambda: mails.proposal_withdrawn(withdrawn, adopted)),
            ("domain policy", lambda: mails.domain_policy_changed(policy)),
        ]:
            send()
            self.check(name)
        for kind, user in [
            (Response.COMMENT, self.ada),
            (Response.COMMENT, self.eve),
            (Response.MEETING, self.ada),
        ]:
            mails.response_given(
                Response.objects.create(
                    proposal=published, user=user, kind=kind, text=self.text
                )
            )
            self.check(f"response {kind}")

    def test_roles_and_circles(self):
        assignment = Assignment.objects.get(role=self.cook, user=self.bob)
        for name, send in [
            (
                "strategy",
                lambda: mails.strategy_changed(self.kitchen, "", ODD, self.eve),
            ),
            (
                "roles",
                lambda: mails.roles_changed(
                    {(self.ada.pk, self.cook.pk)},
                    {(self.bob.pk, self.old.pk)},
                    by=self.eve,
                ),
            ),
            ("focus", lambda: mails.focus_changed(assignment, ODD, by=self.eve)),
            (
                "members",
                lambda: mails.members_changed(
                    self.kitchen, [self.ada.pk], [self.eve.pk], by=self.eve
                ),
            ),
            ("elections due", mails.elections_due),
        ]:
            send()
            self.check(name)

    def test_meeting(self):
        meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now() - dt.timedelta(hours=1),
            minutes=self.text,
        )
        for status in [Proposal.ADOPTED, Proposal.WITHDRAWN]:
            self.proposal(status=status, meeting=meeting, decided_at=timezone.now())
        Election.objects.create(
            meeting=meeting,
            role=self.kitchen.roles.get(core_role="facilitator"),
            user=self.ada,
            term_ends_on=dt.date(2027, 12, 1),
        )
        Election.objects.create(meeting=meeting, role=self.old)
        AgendaItem.objects.create(
            meeting=meeting, label=ODD, owner=self.ada, outcome=self.text
        )
        AgendaItem.objects.create(
            meeting=meeting, label="", link="https://example.com/?a=1&b=2"
        )
        meeting.ended_at = timezone.now()
        meeting.save()
        mails.meeting_ended(meeting)
        self.check("meeting ended")
