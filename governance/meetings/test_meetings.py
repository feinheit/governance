import datetime as dt

from django.core.management import call_command
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from governance.accounts.models import User
from governance.meetings.models import AgendaItem, Meeting
from governance.roles.models import Assignment, Role
from governance.roles.permissions import asks_before_starting


class MeetingsTest(TestCase):
    def setUp(self):
        self.ada = User.objects.create_user("ada@example.com", full_name="Ada")
        self.bob = User.objects.create_user("bob@example.com", full_name="Bob")
        self.eve = User.objects.create_user("eve@example.com", full_name="Eve")
        self.kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        self.kitchen.create_core_roles()
        self.cook = Role.objects.create(name="Cook", circle=self.kitchen)
        Assignment.objects.create(
            role=self.kitchen.roles.get(core_role="facilitator"), user=self.ada
        )
        Assignment.objects.create(
            role=self.kitchen.roles.get(core_role="secretary"), user=self.bob
        )
        Assignment.objects.create(role=self.cook, user=self.eve)

    def test_glassfrog_tactical_meetings_not_ad_hoc(self):
        """GlassFrog's tactical meetings without a circle (it wasn't
        exported) aren't ad hoc tactical meetings, they belong to no list"""
        long_ago = timezone.now() - dt.timedelta(days=2000)
        imported = Meeting.objects.create(
            kind=Meeting.TACTICAL,
            glassfrog_id=7,
            started_at=long_ago,
            ended_at=long_ago,
        )
        self.assertFalse(imported.is_ad_hoc)
        self.assertEqual(str(imported), "tactical meeting")
        self.client.force_login(self.ada)
        self.assertEqual(self.client.get("/api/meetings/?kind=ad_hoc").json(), [])

    def test_role_invited_to_ad_hoc_meetings(self):
        """A role's meetings include the ad hoc tactical meetings it was
        invited to, its menu links them"""
        self.client.force_login(self.eve)
        self.assertNotContains(
            self.client.get(self.cook.get_absolute_url()),
            f'href="/roles/{self.cook.pk}/meetings/"',
        )
        meeting = Meeting.objects.create(
            kind=Meeting.TACTICAL,
            started_at=timezone.now(),
            ended_at=timezone.now(),
            called_by=self.eve,
        )
        meeting.invited_roles.add(self.cook)
        self.assertContains(
            self.client.get(self.cook.get_absolute_url()),
            f'href="/roles/{self.cook.pk}/meetings/"',
        )
        self.assertContains(
            self.client.get(f"/roles/{self.cook.pk}/meetings/"),
            meeting.get_absolute_url(),
        )

    def test_role_in_its_circles_meetings(self):
        """A role's meetings include its circle's, e.g. tactical meetings
        imported from GlassFrog without invited roles; a circle's list has
        its own, not those of its super-circle"""
        self.client.force_login(self.eve)
        meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.TACTICAL,
            started_at=timezone.now(),
            ended_at=timezone.now(),
        )
        self.assertContains(
            self.client.get(f"/roles/{self.cook.pk}/meetings/"),
            meeting.get_absolute_url(),
        )
        # Regular tactical meetings apart from ad hoc ones
        ad_hoc = Meeting.objects.create(
            kind=Meeting.TACTICAL, started_at=timezone.now(), called_by=self.eve
        )
        ad_hoc.invited_roles.add(self.cook)
        url = f"/roles/{self.cook.pk}/meetings/"
        response = self.client.get(f"{url}?kind=tactical")
        self.assertContains(response, meeting.get_absolute_url())
        self.assertNotContains(response, ad_hoc.get_absolute_url())
        response = self.client.get(f"{url}?kind=ad_hoc")
        self.assertNotContains(response, meeting.get_absolute_url())
        self.assertContains(response, ad_hoc.get_absolute_url())
        # The API filters them the same way
        api = f"/api/meetings/?circle_id={self.cook.pk}"
        for kind, meetings in [("tactical", [meeting.pk]), ("ad_hoc", [ad_hoc.pk])]:
            self.assertEqual(
                [m["id"] for m in self.client.get(f"{api}&kind={kind}").json()],
                meetings,
            )
        # Core roles have no meetings of their own, like the page
        secretary = self.kitchen.roles.get(core_role="secretary")
        for url in [
            f"/roles/{secretary.pk}/meetings/",
            f"/api/meetings/?circle_id={secretary.pk}",
        ]:
            self.assertEqual(self.client.get(url).status_code, 404)
        # A badge of their own, the meeting's page says it too
        self.assertContains(
            response,
            '<span class="badge wb-tone-ad-hoc">Ad hoc Tactical Meeting</span>',
            html=True,
        )
        self.assertContains(
            self.client.get(ad_hoc.get_absolute_url()), "Ad hoc Tactical Meeting"
        )
        anchor = Role.objects.create(name="Company", is_circle=True)
        self.kitchen.circle = anchor
        self.kitchen.save()
        above = Meeting.objects.create(
            circle=anchor, kind=Meeting.TACTICAL, started_at=timezone.now()
        )
        # It invites all of the anchor's roles, the kitchen too
        above.invited_roles.set(anchor.roles.active())
        self.assertNotContains(
            self.client.get(f"/roles/{self.kitchen.pk}/meetings/"),
            above.get_absolute_url(),
        )

    def test_moved_role_meetings(self):
        """A role has the meetings of each circle it was in while it was
        there (decided 2026-11-29), also the meeting moving it"""
        import datetime as dt

        from governance.history.models import Change

        bakery = Role.objects.create(name="Bakery", is_circle=True)

        def meeting(circle, start, end=None):
            return Meeting.objects.create(
                circle=circle,
                kind=Meeting.TACTICAL,
                started_at=timezone.make_aware(start),
                ended_at=timezone.make_aware(end or start + dt.timedelta(hours=2)),
            )

        before = meeting(self.kitchen, dt.datetime(2025, 1, 1, 10))
        after = meeting(self.kitchen, dt.datetime(2025, 1, 3, 10))
        in_bakery = meeting(bakery, dt.datetime(2025, 1, 1, 10))
        Change.objects.create(
            date=dt.date(2025, 1, 2),
            role=self.cook,
            action="moved",
            old=bakery.pk,
            new=self.kitchen.pk,
        )
        self.assertEqual(set(Meeting.objects.of_role(self.cook)), {in_bakery, after})
        # Back in the bakery, then the kitchen again
        Change.objects.create(
            date=dt.date(2025, 1, 4),
            role=self.cook,
            action="moved",
            old=self.kitchen.pk,
            new=bakery.pk,
        )
        Change.objects.create(
            date=dt.date(2025, 1, 6),
            role=self.cook,
            action="moved",
            old=bakery.pk,
            new=self.kitchen.pk,
        )
        again = meeting(bakery, dt.datetime(2025, 1, 5, 10))
        meeting(bakery, dt.datetime(2025, 1, 7, 10))  # Gone by then
        # Moved in by a meeting which ran past midnight
        late = meeting(
            self.kitchen, dt.datetime(2025, 1, 5, 23), dt.datetime(2025, 1, 6, 1)
        )
        self.assertEqual(
            set(Meeting.objects.of_role(self.cook)), {in_bakery, after, again, late}
        )
        self.assertEqual(
            set(
                Meeting.objects.of_role(
                    Role.objects.create(name="Dishes", circle=self.kitchen)
                )
            ),
            {before, after, late},
        )

    def test_started_twice_at_once(self):
        """Somebody else starts the circle's meeting between the check for a
        running one and creating it: joining that one, not an error"""
        from unittest import mock

        from governance.meetings import views
        from governance.meetings.models import MeetingQuerySet

        end_inactive_meetings = views.end_inactive_meetings
        running = MeetingQuerySet.running
        other = []
        unseen = []

        def started_meanwhile(meetings):
            end_inactive_meetings(meetings)
            other.append(
                Meeting.objects.create(
                    circle=self.kitchen,
                    kind=Meeting.GOVERNANCE,
                    started_at=timezone.now(),
                )
            )
            unseen.append(True)

        def not_seen_yet(queryset):
            return queryset.none() if unseen and unseen.pop() else running(queryset)

        self.client.force_login(self.bob)
        with (
            mock.patch.object(views, "end_inactive_meetings", started_meanwhile),
            mock.patch.object(MeetingQuerySet, "running", not_seen_yet),
        ):
            response = self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        self.assertRedirects(response, other[0].get_absolute_url())
        self.assertEqual(Meeting.objects.count(), 1)

    def test_lifecycle(self):
        self.client.force_login(self.bob)
        response = self.client.get(f"/roles/{self.kitchen.pk}/")
        self.assertContains(response, "Start a governance meeting")
        response = self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        self.assertRedirects(response, meeting.get_absolute_url())
        self.assertEqual(
            (meeting.kind, meeting.secretary), (Meeting.GOVERNANCE, self.bob)
        )
        # Calling a meeting starts it
        self.assertTrue(meeting.is_running)
        # The rounds around the agenda (constitution 5.4.3)
        self.assertContains(
            self.client.get(meeting.get_absolute_url()), "Check-in round"
        )
        self.client.post(f"/meetings/{meeting.pk}/step/", {"step": "closing"})
        meeting.refresh_from_db()
        self.assertEqual(meeting.step, "closing")
        self.client.post(
            f"/meetings/{meeting.pk}/step/", {"step": "metrics"}
        )  # Tactical only
        meeting.refresh_from_db()
        self.assertEqual(meeting.step, "closing")
        self.assertContains(self.client.get(f"/roles/{self.kitchen.pk}/"), "running")

        self.client.post(f"/meetings/{meeting.pk}/edit/", {"minutes": "Tea"})
        meeting.refresh_from_db()
        self.assertEqual(meeting.minutes, "Tea")

        self.client.post(f"/meetings/{meeting.pk}/end/")
        meeting.refresh_from_db()
        self.assertFalse(meeting.is_running)
        self.assertIsNotNone(meeting.ended_at)

    def test_asked_before_starting(self):
        """Others than the Secretary are asked first, starting is the
        default there"""
        url = f"/roles/{self.kitchen.pk}/meetings/new/"
        # The Secretary starts right away
        self.client.force_login(self.bob)
        response = self.client.get(f"/roles/{self.kitchen.pk}/")
        self.assertContains(response, f'<form method="post" action="{url}"')
        self.assertNotContains(response, f'href="{url}"')

        self.client.force_login(self.eve)
        for page in [
            f"/roles/{self.kitchen.pk}/",
            f"/roles/{self.kitchen.pk}/meetings/",
        ]:
            content = self.client.get(page).content.decode()
            self.assertRegex(content, rf'href="{url}"\s+data-modal')
            self.assertRegex(content, rf'href="{url}\?kind=tactical"\s+data-modal')
            self.assertNotIn(f'<form method="post" action="{url}"', content)
        response = self.client.get(
            f"{url}?kind=tactical", headers={"hx-request": "true", "hx-modal": "true"}
        )
        self.assertContains(response, "Start a tactical meeting of Kitchen?")
        self.assertContains(
            response, "The Secretary schedules the circle's meetings: Bob."
        )
        self.assertContains(
            response, '<input type="hidden" name="kind" value="tactical">'
        )
        self.assertRegex(
            response.content.decode(), r'class="btn btn-primary"\s+autofocus'
        )
        self.assertFalse(Meeting.objects.exists())

        # Without a Secretary the Facilitator stands in, then the Circle
        # Leads (constitution 5.3.6)
        Assignment.objects.filter(role__core_role="secretary").delete()
        Assignment.objects.create(
            role=self.kitchen.roles.get(core_role="lead"), user=self.eve
        )
        self.assertFalse(asks_before_starting(self.ada, self.kitchen))
        self.assertTrue(asks_before_starting(self.eve, self.kitchen))
        self.assertContains(
            self.client.get(url), "The Secretary schedules the circle's meetings: Ada."
        )
        Assignment.objects.filter(role__core_role="facilitator").delete()
        response = self.client.get(f"/roles/{self.kitchen.pk}/")
        self.assertContains(response, f'<form method="post" action="{url}"')

    def test_no_start_in_archived_circles_or_while_one_runs(self):
        """The list of meetings offers starting one only when the circle is
        active and none runs, like the circle's page"""
        url = f"/roles/{self.kitchen.pk}/meetings/"
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        response = self.client.get(url)
        self.assertNotContains(response, "Start a governance meeting")
        self.assertContains(response, "Join the running meeting")

        Meeting.objects.update(ended_at=timezone.now())
        self.assertContains(self.client.get(url), "Start a governance meeting")
        Role.objects.filter(pk=self.kitchen.pk).update(archived_on=timezone.localdate())
        self.assertNotContains(self.client.get(url), "Start a governance meeting")

    def test_ended_meetings_stay(self):
        """After the end (and its mail) the minutes, the step, the attendees
        and the agenda's order don't change anymore"""
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        first = AgendaItem.objects.create(meeting=meeting, label="Tea", position=1)
        AgendaItem.objects.create(meeting=meeting, label="Cake", position=2)
        zoe = User.objects.create_user("zoe@example.com", full_name="Zoe")
        self.client.post(f"/meetings/{meeting.pk}/end/")
        for url, data in [
            (f"/meetings/{meeting.pk}/edit/", {"minutes": "Later"}),
            (f"/meetings/{meeting.pk}/step/", {"step": "closing"}),
            (f"/meetings/{meeting.pk}/attendees/", {"user": zoe.pk}),
            (f"/agenda/{first.pk}/move/", {"direction": "down"}),
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, data).status_code, 403)
        meeting.refresh_from_db()
        first.refresh_from_db()
        self.assertEqual((meeting.minutes, meeting.step, first.position), ("", "", 1))
        self.assertFalse(meeting.attendees.filter(pk=zoe.pk).exists())

    def test_agenda_order(self):
        """The secretary drags the agenda's items into an order (the IDs in
        their new order, unknown ones ignored, missing ones last)"""
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        meeting.agenda_items.all().delete()  # The due elections
        items = [
            AgendaItem.objects.create(meeting=meeting, label=label, position=n)
            for n, label in enumerate(["Tea", "Cake", "Soup"], 1)
        ]
        url = f"/meetings/{meeting.pk}/agenda/order/"
        self.client.post(url, {"ids": [items[2].pk, items[0].pk, 999999]})
        self.assertEqual(
            list(meeting.agenda_items.values_list("label", flat=True)),
            ["Soup", "Tea", "Cake"],
        )
        self.client.force_login(self.eve)  # Following
        self.assertEqual(self.client.post(url, {"ids": [items[1].pk]}).status_code, 403)

    def test_ending_with_open_items_asks(self):
        """Ending a meeting with unprocessed agenda items asks first"""
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        meeting.agenda_items.all().delete()  # The due elections
        url = f"/meetings/{meeting.pk}/end/"
        # Nothing open: right away
        self.assertContains(
            self.client.get(meeting.get_absolute_url()),
            f'<form method="post" action="{url}"',
        )
        AgendaItem.objects.create(meeting=meeting, label="Tea", position=1)
        response = self.client.get(meeting.get_absolute_url())
        self.assertRegex(response.content.decode(), rf'href="{url}"\s+data-modal')
        self.assertContains(self.client.get(url), "1 agenda item hasn")
        meeting.refresh_from_db()
        self.assertTrue(meeting.is_running)
        response = self.client.post(url, follow=True)
        meeting.refresh_from_db()
        self.assertFalse(meeting.is_running)
        # Celebrated
        self.assertEqual(response.request["QUERY_STRING"], "celebrate=1")
        self.assertContains(response, "wb-celebration")
        self.assertNotContains(
            self.client.get(meeting.get_absolute_url()), "wb-celebration"
        )

    def test_invite_preselects_nobody(self):
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        User.objects.create_user("zoe@example.com", full_name="Zoe")
        response = self.client.get(f"/meetings/{meeting.pk}/attendees/")
        self.assertContains(response, '<option value="" selected')

    def test_one_running_meeting_per_circle(self):
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        # Starting another one joins the running one
        response = self.client.post(
            f"/roles/{self.kitchen.pk}/meetings/new/", {"kind": "tactical"}
        )
        self.assertRedirects(response, meeting.get_absolute_url())
        self.assertEqual(Meeting.objects.count(), 1)
        response = self.client.get(f"/roles/{self.kitchen.pk}/")
        self.assertNotContains(response, "Start a tactical meeting")
        self.assertContains(response, "Join the running meeting")

        # Ad-hoc tactical meetings have no circle, they may run at any time
        response = self.client.post(
            "/meetings/tactical/new/",
            {
                "role": [self.kitchen.roles.get(core_role="secretary").pk],
                "attendee": [self.eve.pk],
            },
        )
        self.assertEqual(Meeting.objects.filter(ended_at=None).count(), 2)

        # After the end, the next one
        self.client.post(f"/meetings/{meeting.pk}/end/")
        self.client.post(
            f"/roles/{self.kitchen.pk}/meetings/new/", {"kind": "tactical"}
        )
        self.assertEqual(Meeting.objects.count(), 3)

    def test_inactive_meetings_end(self):
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        self.assertIsNotNone(meeting.active_at)
        # Changes in the meeting are activity
        Meeting.objects.update(active_at=timezone.now() - dt.timedelta(hours=1))
        self.client.post(f"/meetings/{meeting.pk}/agenda/add/", {"label": "Tea"})
        meeting.refresh_from_db()
        self.assertGreater(meeting.active_at, timezone.now() - dt.timedelta(minutes=1))

        call_command("hourly_tasks")
        meeting.refresh_from_db()
        self.assertTrue(meeting.is_running)

        # Inactive for hours: it ended with its last activity (hourly)
        last = timezone.now() - dt.timedelta(hours=4)
        Meeting.objects.update(active_at=last)
        call_command("hourly_tasks")
        meeting.refresh_from_db()
        self.assertEqual(meeting.ended_at, last)

    def test_starting_ends_an_inactive_meeting(self):
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        stale = Meeting.objects.get()
        Meeting.objects.update(active_at=timezone.now() - dt.timedelta(hours=4))
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        stale.refresh_from_db()
        self.assertFalse(stale.is_running)
        self.assertTrue(Meeting.objects.latest("pk").is_running)

    def test_running_meetings_banner(self):
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        banner = "Running now:"
        # Attendees see it on every page, except in the meeting itself
        self.assertContains(self.client.get("/people/"), banner)
        self.assertNotContains(self.client.get(meeting.get_absolute_url()), banner)
        meeting.attendees.remove(self.eve)
        self.client.force_login(self.eve)
        self.assertNotContains(self.client.get("/people/"), banner)
        # Not when it's inactive, it ends soon
        self.client.force_login(self.bob)
        Meeting.objects.update(active_at=timezone.now() - dt.timedelta(hours=4))
        self.assertNotContains(self.client.get("/people/"), banner)

    def test_starter_is_the_secretary(self):
        """Whoever starts the meeting is its secretary: those who aren't the
        circle's acting Secretary confirmed starting it (asks_before_starting),
        they don't have to take over afterwards"""
        self.client.force_login(self.eve)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        self.assertEqual(meeting.secretary, self.eve)
        self.assertNotContains(self.client.get(meeting.get_absolute_url()), "Take over")

    def test_take_over_as_secretary(self):
        """Anybody running the meeting takes over as its secretary, a warning
        asks those who aren't the circle's Secretary first"""
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        self.assertNotContains(self.client.get(meeting.get_absolute_url()), "Take over")
        self.client.force_login(self.eve)
        url = f"/meetings/{meeting.pk}/secretary/"
        response = self.client.get(meeting.get_absolute_url())
        self.assertRegex(response.content.decode(), rf'href="{url}"\s+data-modal')
        self.assertContains(self.client.get(url), "Take over as the meeting")
        self.assertEqual(Meeting.objects.get().secretary, self.bob)
        self.client.post(url)
        meeting.refresh_from_db()
        self.assertEqual(meeting.secretary, self.eve)
        # The circle's Secretary takes over again without a warning
        self.client.force_login(self.bob)
        response = self.client.get(meeting.get_absolute_url())
        self.assertContains(response, f'<form method="post" action="{url}"')
        self.assertNotContains(response, f'href="{url}"')
        self.client.post(f"/meetings/{meeting.pk}/secretary/")
        meeting.refresh_from_db()
        self.assertEqual(meeting.secretary, self.bob)
        # Without a Secretary, the Facilitator stands in without a warning
        Assignment.objects.filter(role__core_role="secretary").delete()
        self.client.force_login(self.ada)
        response = self.client.get(meeting.get_absolute_url())
        self.assertContains(response, f'<form method="post" action="{url}"')
        outsider = User.objects.create_user("max@example.com")
        self.client.force_login(outsider)
        self.assertEqual(
            self.client.post(f"/meetings/{meeting.pk}/secretary/").status_code, 403
        )

    def test_take_over_as_the_meeting_ends(self):
        """Taking over as secretary waits for the meeting's end running at the
        same moment and changes nothing then"""
        from unittest import mock

        from governance.meetings import views
        from governance.meetings.activity import end_meeting

        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        lock_structure = views.lock_structure

        def ended_meanwhile():
            end_meeting(Meeting.objects.get(pk=meeting.pk))
            lock_structure()

        self.client.force_login(self.eve)
        with mock.patch.object(views, "lock_structure", ended_meanwhile):
            self.client.post(f"/meetings/{meeting.pk}/secretary/")
        meeting.refresh_from_db()
        self.assertIsNotNone(meeting.ended_at)
        self.assertEqual(meeting.secretary, self.bob)

    def test_move_an_item_as_another_is_removed(self):
        """Moving an agenda item waits for another item's removal at the same
        moment and orders the items left (it failed saving the removed one)"""
        from unittest import mock

        from governance.meetings import views

        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        for label in ["Dishes", "Salt", "Pots"]:
            self.client.post(f"/meetings/{meeting.pk}/agenda/add/", {"label": label})
        meeting.agenda_items.exclude(label__in=["Dishes", "Salt", "Pots"]).delete()
        salt, pots = (
            meeting.agenda_items.get(label=label) for label in ["Salt", "Pots"]
        )
        lock_structure = views.lock_structure

        def removed_meanwhile():
            salt.delete()
            lock_structure()

        with mock.patch.object(views, "lock_structure", removed_meanwhile):
            response = self.client.post(f"/agenda/{pots.pk}/move/", {"direction": "up"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(meeting.agenda_items.values_list("label", "position")),
            [("Pots", 1), ("Dishes", 2)],
        )

    def test_permissions_and_list(self):
        # Members stand in for the Facilitator and Secretary (5.3.6), others
        # don't run the circle's meetings
        self.client.force_login(self.eve)
        self.assertContains(
            self.client.get(f"/roles/{self.kitchen.pk}/"), "Start a governance meeting"
        )
        outsider = User.objects.create_user("max@example.com", full_name="Max")
        self.client.force_login(outsider)  # Not a member of the circle
        self.assertNotContains(
            self.client.get(f"/roles/{self.kitchen.pk}/"), "Start a governance meeting"
        )
        self.assertEqual(
            self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/").status_code,
            403,
        )
        imported = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.TACTICAL,
            started_at=timezone.now(),
            glassfrog_id=1,
        )
        AgendaItem.objects.create(meeting=imported, label="Dishes", owner=self.ada)
        unknown = Meeting.objects.create(kind=Meeting.GOVERNANCE, glassfrog_id=2)
        response = self.client.get(f"/roles/{self.kitchen.pk}/meetings/?kind=tactical")
        self.assertContains(response, imported.get_absolute_url())
        self.assertContains(self.client.get(imported.get_absolute_url()), "Dishes")
        self.assertEqual(self.client.get(unknown.get_absolute_url()).status_code, 200)
        self.assertEqual(
            self.client.post(f"/meetings/{imported.pk}/end/").status_code, 403
        )
        self.assertEqual(
            self.client.post(f"/meetings/{unknown.pk}/end/").status_code, 403
        )

    def test_agenda_only_in_the_meeting(self):
        """The agenda is built in the meeting, not before or after (5.4.4)"""
        meeting = Meeting.objects.create(
            circle=self.kitchen, kind=Meeting.GOVERNANCE, ended_at=timezone.now()
        )
        self.client.force_login(self.eve)
        url = f"/meetings/{meeting.pk}/agenda/add/"
        self.assertEqual(self.client.post(url, {"label": "Dishes"}).status_code, 403)
        self.assertFalse(meeting.agenda_items.exists())

    def test_agenda_item_for_someone_else(self):
        """The secretary adds others' items with a trailer like the agenda
        shows them ("– Eve"), a unique name of the members, attendees or
        people filling the invited roles; else the text stays as typed"""
        brown = User.objects.create_user("eve.b@example.com", full_name="Eve Brown")
        Assignment.objects.create(role=self.cook, user=brown)
        self.eve.full_name = "Eve Adams"
        self.eve.save()
        outsider = User.objects.create_user("zoe@example.com", full_name="Zoe")
        meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.TACTICAL,
            started_at=timezone.now(),
            secretary=self.bob,
        )
        url = f"/meetings/{meeting.pk}/agenda/add/"
        self.client.force_login(self.bob)
        for label in [
            "Knives – Eve Adams",  # Full name
            "Pots - EVE.B",  # Short name (the email's), dash, case
            "Plates — ada",  # First name, em dash
            "Spoons – Eve",  # Two Eves by first name: as typed
            "Cups – Zoe",  # Not in the meeting: as typed
            "Pan-cakes",  # No trailer
        ]:
            self.client.post(url, {"label": label})
        self.assertEqual(
            [(item.label, item.owner) for item in meeting.agenda_items.all()],
            [
                ("Knives", self.eve),
                ("Pots", brown),
                ("Plates", self.ada),
                ("Spoons – Eve", self.bob),
                ("Cups – Zoe", self.bob),
                ("Pan-cakes", self.bob),
            ],
        )
        # Attendees count too
        meeting.attendees.add(outsider)
        self.client.post(url, {"label": "Cups – Zoe"})
        self.assertEqual(meeting.agenda_items.last().owner, outsider)

    def test_agenda(self):
        from governance.proposals.models import Proposal

        meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=self.bob,
        )
        draft = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.eve,
            tension="More salt",
            created_at=timezone.now(),
        )
        waiting = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Objected",
            status=Proposal.IN_MEETING,
            created_at=timezone.now(),
        )
        published = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Async",
            status=Proposal.PUBLISHED,
            created_at=timezone.now(),
            published_at=timezone.now(),
            deadline=timezone.now(),
        )
        # An empty draft has nothing to bring
        Proposal.objects.create(
            circle=self.kitchen, proposer=self.eve, created_at=timezone.now()
        )
        url = f"/meetings/{meeting.pk}/agenda/add/"
        self.client.force_login(self.eve)
        # Only her own proposals: others' wait for their proposers (5.3,
        # members request a meeting), Ada's draft is private anyway
        response = self.client.get(meeting.get_absolute_url())
        self.assertContains(response, "More salt")
        self.assertNotContains(response, "Async")
        self.assertNotContains(response, "Objected")
        self.assertNotContains(response, "<optgroup")
        self.assertNotContains(response, "(no tension)")
        # Nothing chosen at first
        self.assertContains(response, '<option value="">Proposal …</option>')
        self.assertEqual(
            self.client.post(url, {"proposal": published.pk}).status_code, 404
        )
        self.client.post(url, {"label": "Dishes"})
        self.client.post(url, {"proposal": draft.pk})
        draft.refresh_from_db()
        self.assertEqual((draft.status, draft.meeting), (Proposal.IN_MEETING, meeting))
        response = self.client.get(meeting.get_absolute_url())
        self.assertContains(response, "Dishes")
        # The secretary handles the meeting's buttons, not Eve
        self.assertNotContains(response, "Move up")

        # The secretary also brings others' proposals, set apart
        self.client.force_login(self.bob)
        response = self.client.get(meeting.get_absolute_url())
        self.assertNotContains(response, "Your proposals")  # Bob has none
        self.assertRegex(
            response.content.decode(),
            r'<optgroup label="Others\' proposals">\s*<option[^>]*>\s*Objected'
            r" \(waiting for a meeting, Ada\)\s*</option>\s*<option[^>]*>\s*Async",
        )
        self.client.post(url, {"proposal": published.pk})
        published.refresh_from_db()
        # Somebody else's async proposal: the meeting works on Bob's copy,
        # the async process goes on
        self.assertEqual(
            (published.status, published.meeting), (Proposal.PUBLISHED, None)
        )
        copy = meeting.agenda_items.get(proposal__tension__startswith="Async").proposal
        self.assertNotEqual(copy, published)
        self.assertEqual(
            (copy.proposer, copy.status, copy.meeting),
            (self.bob, Proposal.IN_MEETING, meeting),
        )
        self.client.post(url, {"proposal": waiting.pk})
        self.assertEqual(
            list(meeting.agenda_items.values_list("label", "position")),
            [("Dishes", 1), ("More salt", 2), ("Async", 3), ("Objected", 4)],
        )

        items = list(meeting.agenda_items.all())
        self.client.post(f"/agenda/{items[3].pk}/move/", {"direction": "up"})
        self.assertEqual(
            list(meeting.agenda_items.values_list("label", flat=True)),
            ["Dishes", "More salt", "Objected", "Async"],
        )
        self.client.post(f"/agenda/{items[0].pk}/remove/")
        self.assertEqual(meeting.agenda_items.count(), 3)

        # Not a member
        outsider = User.objects.create_user("zoe@example.com")
        self.client.force_login(outsider)
        self.assertEqual(self.client.post(url, {"label": "Hi"}).status_code, 403)
        self.assertEqual(
            self.client.post(f"/agenda/{items[1].pk}/remove/").status_code, 403
        )

    def test_proposal_adopted_while_added_to_the_agenda(self):
        """The last consent adopting an async proposal while the secretary
        brings it into the meeting: it stays adopted, not on the agenda"""
        from unittest import mock

        from governance.meetings import views
        from governance.proposals.models import Proposal

        meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=self.bob,
        )
        published = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Async",
            status=Proposal.PUBLISHED,
            created_at=timezone.now(),
            published_at=timezone.now(),
        )

        def adopted_after_loading(*args, **kwargs):
            obj = get_object_or_404(*args, **kwargs)
            if isinstance(obj, Proposal):
                Proposal.objects.filter(pk=obj.pk).update(status=Proposal.ADOPTED)
            return obj

        get_object_or_404 = views.get_object_or_404
        self.client.force_login(self.bob)
        with mock.patch.object(views, "get_object_or_404", adopted_after_loading):
            self.client.post(
                f"/meetings/{meeting.pk}/agenda/add/", {"proposal": published.pk}
            )
        published.refresh_from_db()
        self.assertEqual(
            (published.status, published.meeting), (Proposal.ADOPTED, None)
        )
        self.assertFalse(meeting.agenda_items.exists())

    def test_add_adopted_before(self):
        """A proposal the page offered, adopted before adding it: the
        meeting says so, not a 404 (which htmx drops silently)"""
        from governance.proposals.models import Proposal

        meeting = Meeting.objects.create(
            circle=self.kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=self.bob,
        )
        adopted = Proposal.objects.create(
            circle=self.kitchen,
            proposer=self.ada,
            tension="Async",
            status=Proposal.ADOPTED,
            created_at=timezone.now(),
        )
        self.client.force_login(self.bob)
        response = self.client.post(
            f"/meetings/{meeting.pk}/agenda/add/",
            {"proposal": adopted.pk},
            follow=True,
        )
        self.assertContains(response, "The proposal has changed meanwhile.")
        self.assertFalse(meeting.agenda_items.exists())

    def test_attendees(self):
        self.client.force_login(self.bob)
        self.client.post(f"/roles/{self.kitchen.pk}/meetings/new/")
        meeting = Meeting.objects.get()
        # The circle's members by default
        self.assertEqual(set(meeting.attendees.all()), {self.ada, self.bob, self.eve})
        guest = User.objects.create_user("zoe@example.com", full_name="Zoe")
        url = f"/meetings/{meeting.pk}/attendees/"
        self.client.post(url, {"user": guest.pk, "action": "add"})
        self.client.post(url, {"user": self.eve.pk, "action": "remove"})
        self.assertEqual(set(meeting.attendees.all()), {self.ada, self.bob, guest})
        # In a modal, opened from the sidebar
        response = self.client.get(meeting.get_absolute_url())
        self.assertRegex(response.content.decode(), rf'href="{url}"\s+data-modal')
        self.assertContains(response, "Attendees (3)")
        response = self.client.get(url, headers={"HX-Modal": "true"})
        self.assertContains(response, "Zoe")
        self.assertContains(response, "Invite")
        # The page's header only has the heading, the rest is in the sidebar
        response = self.client.get(meeting.get_absolute_url())
        self.assertNotContains(response, 'wb-meta-label">started')
        self.assertContains(response, "End the meeting")

        # Guests add agenda items too
        self.client.force_login(guest)
        self.client.post(f"/meetings/{meeting.pk}/agenda/add/", {"label": "Hello"})
        self.assertEqual(meeting.agenda_items.get(owner=guest).label, "Hello")
        self.assertEqual(
            self.client.post(url, {"user": guest.pk, "action": "remove"}).status_code,
            403,
        )


class TeaserTest(TestCase):
    def test_teasers(self):
        """Lists of meetings tease what they were about: the adopted
        proposals of governance meetings, else the agenda items"""
        from governance.proposals.models import Proposal

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        now = timezone.now()
        tactical = Meeting.objects.create(
            circle=kitchen, kind=Meeting.TACTICAL, started_at=now, ended_at=now
        )
        for position, label in enumerate(["Stove", "Fridge", "Knives", "Pots", "Salt"]):
            AgendaItem.objects.create(meeting=tactical, label=label, position=position)
        governance = Meeting.objects.create(
            circle=kitchen, kind=Meeting.GOVERNANCE, started_at=now, ended_at=now
        )
        AgendaItem.objects.create(meeting=governance, label="Names")
        Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="A role for the dishes",
            status=Proposal.ADOPTED,
            meeting=governance,
            created_at=now,
            decided_at=now,
        )
        self.client.force_login(ada)

        for url in [f"/roles/{kitchen.pk}/meetings/", kitchen.get_absolute_url()]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, "Stove · Fridge · Knives")
                self.assertContains(response, "+ 2 more")
                self.assertNotContains(response, "Pots")
                self.assertContains(response, "A role for the dishes")
                self.assertNotContains(response, "Names")


class EndTwiceTest(TestCase):
    def test_ended_once(self):
        """Two people ending the meeting at once, or somebody and the hourly
        task: its outputs go out once, its tensions go into the inbox once"""
        from django.core import mail

        from governance.meetings.activity import end_meeting
        from governance.meetings.models import Tension

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Assignment.objects.create(
            role=Role.objects.create(name="Cook", circle=kitchen), user=ada
        )
        meeting = Meeting.objects.create(
            circle=kitchen,
            kind=Meeting.TACTICAL,
            started_at=timezone.now(),
            minutes="Short",
        )
        meeting.attendees.add(ada)
        AgendaItem.objects.create(meeting=meeting, label="Tea", owner=ada)
        first, second = (
            Meeting.objects.get(pk=meeting.pk),
            Meeting.objects.get(pk=meeting.pk),
        )
        with self.captureOnCommitCallbacks(execute=True):
            end_meeting(first)
            end_meeting(second)
        self.assertEqual(Tension.objects.filter(title="Tea").count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_adopted_while_ending(self):
        """The hourly task ends the meeting while its secretary adopts a
        proposal in it: the proposal's mail goes out on its own then"""
        from django.core import mail

        from governance.meetings.activity import end_meeting
        from governance.proposals.instructions import adopt
        from governance.proposals.models import Proposal

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Assignment.objects.create(
            role=Role.objects.create(name="Cook", circle=kitchen), user=ada
        )
        meeting = Meeting.objects.create(
            circle=kitchen, kind=Meeting.GOVERNANCE, started_at=timezone.now()
        )
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            tension="Bread",
            status=Proposal.IN_MEETING,
            meeting=meeting,
            created_at=timezone.now(),
            instructions=[
                {"op": "add", "path": "/roles/n1"},
                {"op": "add", "path": "/roles/n1/name", "value": "Baker"},
            ],
        )
        stale = Proposal.objects.select_related("meeting").get(pk=proposal.pk)
        self.assertTrue(stale.meeting.is_running)
        end_meeting(Meeting.objects.get(pk=meeting.pk))
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            adopt(stale)
        self.assertTrue(any("Baker" in m.body for m in mail.outbox))


class ConcurrentCaptureTest(TransactionTestCase):
    def test_captured_once(self):
        """ "Capture a proposal" sent twice at the same moment captures one"""
        import threading

        from django.db import connection, transaction

        from governance.proposals.models import Proposal

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        Assignment.objects.create(
            role=kitchen.roles.get(core_role="secretary"), user=ada
        )
        meeting = Meeting.objects.create(
            circle=kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=ada,
        )
        item = AgendaItem.objects.create(meeting=meeting, owner=ada, label="Knives")
        captured, done = threading.Event(), threading.Event()

        def first():
            # Like the first request, its transaction still open
            with transaction.atomic():
                AgendaItem.objects.select_for_update().get(pk=item.pk)
                proposal = Proposal.objects.create(
                    circle=kitchen,
                    proposer=ada,
                    tension="Knives",
                    status=Proposal.IN_MEETING,
                    meeting=meeting,
                    created_at=timezone.now(),
                )
                AgendaItem.objects.filter(pk=item.pk).update(proposal=proposal)
                captured.set()
                done.wait(1)  # The second one captures meanwhile, or waits
            connection.close()

        def second():
            self.client.force_login(ada)
            self.client.post(f"/agenda/{item.pk}/proposal/")
            done.set()
            connection.close()

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        threads[0].start()
        captured.wait(5)
        threads[1].start()
        for thread in threads:
            thread.join()
        self.assertEqual(Proposal.objects.count(), 1)


class ConcurrentRemovalTest(TransactionTestCase):
    def test_removed_while_adopted(self):
        """A proposal removed from the agenda while the other person running
        the meeting adopts it: stays adopted in the meeting, on its agenda"""
        import threading
        import time

        from django.db import connection, transaction

        from governance.proposals.instructions import adopt
        from governance.proposals.models import Proposal

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        cook = Role.objects.create(name="Cook", circle=kitchen)
        Assignment.objects.create(role=cook, user=ada)
        Assignment.objects.create(
            role=kitchen.roles.get(core_role="secretary"), user=ada
        )
        meeting = Meeting.objects.create(
            circle=kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=ada,
        )
        proposal = Proposal.objects.create(
            circle=kitchen,
            proposer=ada,
            role=cook,
            tension="Better name",
            status=Proposal.IN_MEETING,
            meeting=meeting,
            created_at=timezone.now(),
            instructions=[
                {
                    "op": "replace",
                    "path": f"/roles/{cook.pk}/name",
                    "original_value": "Cook",
                    "value": "Chef",
                }
            ],
        )
        item = AgendaItem.objects.create(
            meeting=meeting,
            owner=ada,
            label="Better name",
            proposal=proposal,
            proposal_status=Proposal.IN_MEETING,
        )
        adopted = threading.Event()

        def adopting():
            with transaction.atomic():
                adopt(Proposal.objects.get(pk=proposal.pk))
                adopted.set()
                time.sleep(1)  # Removed meanwhile
            connection.close()

        thread = threading.Thread(target=adopting)
        thread.start()
        adopted.wait(5)
        self.client.force_login(ada)
        self.client.post(f"/agenda/{item.pk}/remove/")
        thread.join()
        proposal.refresh_from_db()
        self.assertEqual(
            (proposal.status, proposal.meeting, proposal.waiting_since),
            (Proposal.ADOPTED, meeting, None),
        )
        self.assertTrue(AgendaItem.objects.filter(pk=item.pk).exists())


class ConcurrentElectionTest(TransactionTestCase):
    def test_added_once(self):
        """ "Add election" sent twice at the same moment adds one item"""
        import threading

        from django.db import connection, transaction

        ada = User.objects.create_user("ada@example.com", full_name="Ada")
        kitchen = Role.objects.create(name="Kitchen", is_circle=True)
        kitchen.create_core_roles()
        secretary = kitchen.roles.get(core_role="secretary")
        Assignment.objects.create(role=secretary, user=ada)
        meeting = Meeting.objects.create(
            circle=kitchen,
            kind=Meeting.GOVERNANCE,
            started_at=timezone.now(),
            secretary=ada,
        )
        added, done = threading.Event(), threading.Event()

        def first():
            # Like the first request, its transaction still open
            with transaction.atomic():
                Meeting.objects.select_for_update(no_key=True).get(pk=meeting.pk)
                AgendaItem.objects.create(
                    meeting=meeting,
                    label="Election: Secretary",
                    is_election=True,
                    role=secretary,
                )
                added.set()
                done.wait(1)  # The second one adds it meanwhile, or waits
            connection.close()

        def second():
            self.client.force_login(ada)
            self.client.post(
                f"/meetings/{meeting.pk}/agenda/add/", {"election": secretary.pk}
            )
            done.set()
            connection.close()

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        threads[0].start()
        added.wait(5)
        threads[1].start()
        for thread in threads:
            thread.join()
        self.assertEqual(meeting.agenda_items.count(), 1)
