import copy
import datetime as dt

from django.conf import settings
from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.text import Truncator
from django.utils.translation import gettext_lazy as _


# The minute of the hour when ``hourly_tasks`` adopts due proposals, see the
# cron jobs in argocd's governance/values.yaml
HOURLY_RUN_MINUTE = 15


class ProposalQuerySet(models.QuerySet):
    def visible_to(self, user):
        """Drafts are private to their proposer, also those withdrawn with
        their circle (decided 2026-11-29)"""
        return self.filter(
            (~models.Q(status=Proposal.DRAFT) & models.Q(withdrawn_as_draft=False))
            | models.Q(proposer=user)
        )


def summarize(changes):
    """The changes in few words, each name once and many counted, by kind
    ('Election: Facilitator, Secretary; Role: Baker, Cook and 3 more'), or
    by subject when that's shorter ('Baker: Name, Purpose')"""

    def grouped(key, value):
        groups = {}
        for change in changes:
            groups.setdefault(str(key(change)), {})[str(value(change))] = None
        return groups

    by_kind = grouped(lambda c: c.label, lambda c: c.subject)
    by_subject = grouped(lambda c: c.subject, lambda c: c.label)
    groups = by_subject if len(by_subject) < len(by_kind) else by_kind
    parts = []
    for heading, group in groups.items():
        names = list(group)
        if len(names) > 3:
            text = _("%(subjects)s and %(count)s more") % {
                "subjects": ", ".join(names[:2]),
                "count": len(names) - 2,
            }
        else:
            text = ", ".join(names)
        parts.append(f"{heading}: {text}")
    return "; ".join(parts)


class Proposal(models.Model):
    """A proposed change of a circle's governance

    ``instructions`` use GlassFrog's JSON-patch-like format (``add``,
    ``replace``, ``remove``, ``move``, ``test`` with ``path``, ``value``,
    ``original_value`` and ``from``), see ``SPEC.md``. ``names`` maps the
    paths' objects (``roles/123``) to their names when drafting, updated
    when adopting (``adopt()``), so that proposals can be rendered after the
    objects are gone.
    Tensions are ``meetings.Tension``, also private ones. A role's policies for its
    domains (constitution 1.3.2) are recorded as adopted proposals too,
    without the process (``governance/roles/domain_policies.py``).
    """

    DRAFT = "draft"
    PUBLISHED = "published"
    IN_MEETING = "in_meeting"
    ADOPTED = "adopted"
    WITHDRAWN = "withdrawn"
    STATUS_CHOICES = [
        (DRAFT, _("draft")),
        (PUBLISHED, _("published")),
        (IN_MEETING, _("waiting for a meeting")),
        (ADOPTED, _("adopted")),
        (WITHDRAWN, _("withdrawn")),
    ]

    circle = models.ForeignKey(
        "roles.Role",
        on_delete=models.PROTECT,
        related_name="proposals",
        verbose_name=_("circle"),
    )
    proposer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="proposals",
        verbose_name=_("proposer"),
    )
    taken_on_from = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("taken on from"),
        help_text=_(
            "Who proposed it before somebody took it on in a meeting; removed"
            " from the agenda, it goes back to them."
        ),
    )
    closed_by_copy = models.BooleanField(
        _("closed by its copy"),
        default=False,
        help_text=_(
            "Its copy was adopted unchanged in a meeting: shown as adopted,"
            " withdrawn so that only the copy counts."
        ),
    )
    copied_from = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="copies",
        verbose_name=_("copied from"),
        help_text=_(
            "Somebody else's async proposal brought into a meeting: the"
            " meeting works on a copy, the published proposal goes on."
        ),
    )
    role = models.ForeignKey(
        "roles.Role",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="proposals_from_role",
        verbose_name=_("role of the proposer"),
        help_text=_(
            "The proposal addresses a tension of one of the proposer's roles."
            " Unknown for proposals imported from GlassFrog."
        ),
    )
    tension = models.TextField(_("tension"), blank=True)
    instructions = models.JSONField(_("instructions"), default=list, blank=True)
    names = models.JSONField(_("names"), default=dict, blank=True)
    status = models.CharField(
        _("status"), max_length=20, choices=STATUS_CHOICES, default=DRAFT
    )
    created_at = models.DateTimeField(_("created at"))
    published_at = models.DateTimeField(_("published at"), null=True, blank=True)
    # When a member's request for a meeting stopped the async period:
    # others request one too and requesters take theirs back while it's set
    # (until the proposal is on an agenda), the deadline moves by the time
    # since (process.back_to_async(), decided 2026-11-29); never shown, it
    # mustn't tell who requested it
    async_paused_at = models.DateTimeField(_("async paused at"), null=True, blank=True)
    # The responses since count (process.current_responses()): published,
    # or taken back to its draft, the circle starts over
    responses_since = models.DateTimeField(_("responses since"), null=True, blank=True)
    deadline = models.DateTimeField(_("deadline"), null=True, blank=True)
    conflicting = models.BooleanField(
        _("conflicting"),
        default=False,
        help_text=_(
            "A change adopted meanwhile conflicts with it: it can't be"
            " adopted like this."
        ),
    )
    closed_with_circle = models.BooleanField(
        _("closed with its circle"),
        default=False,
        help_text=_(
            "Withdrawn because its circle was removed or turned back into a"
            " role: it isn't drafted again."
        ),
    )
    withdrawn_as_draft = models.BooleanField(
        _("withdrawn as a draft"),
        default=False,
        help_text=_(
            "Withdrawn with its circle while it was a draft: it stays private"
            " to its proposer."
        ),
    )
    orphaned = models.BooleanField(
        _("orphaned"),
        default=False,
        help_text=_(
            "Withdrawn by the housekeeping because nobody would see its draft"
            " (its proposer can't sign in anymore): its copies carry it on."
        ),
    )
    had_problems = models.BooleanField(
        _("had problems"),
        default=False,
        help_text=_(
            "It couldn't be adopted when its changes were last saved: its"
            " problems aren't conflicts."
        ),
    )
    waiting_since = models.DateTimeField(
        _("waiting since"),
        null=True,
        blank=True,
        help_text=_(
            "When it started waiting for a meeting, or the end of the last"
            " meeting it was on: after three months it goes back to its"
            " proposer's draft."
        ),
    )
    decided_at = models.DateTimeField(_("decided at"), null=True, blank=True)
    meeting = models.ForeignKey(
        "meetings.Meeting",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposals",
        verbose_name=_("meeting"),
    )
    roles = models.ManyToManyField(
        "roles.Role",
        blank=True,
        related_name="changed_by_proposals",
        verbose_name=_("affected roles"),
    )
    reverting_circles = models.ManyToManyField(
        "roles.Role",
        blank=True,
        related_name="reverted_by_proposals",
        verbose_name=_("circles turning back when their meeting ends"),
        help_text=_(
            "Circles the proposal left without roles while their own meeting"
            " ran; they turn back into roles when it ends."
        ),
    )
    ended_role_leads = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="+",
        verbose_name=_("Role Leads losing roles"),
        help_text=_(
            "Whose assignments the adopted proposal ended, for the mails;"
            " assignments started the same day are deleted."
        ),
    )
    policies = models.ManyToManyField(
        "roles.Policy",
        blank=True,
        related_name="changed_by_proposals",
        verbose_name=_("affected policies"),
    )
    glassfrog_id = models.BigIntegerField(
        _("GlassFrog ID"), null=True, blank=True, unique=True
    )
    glassfrog_tension_id = models.BigIntegerField(
        _("GlassFrog tension ID"), null=True, blank=True, unique=True
    )
    adopted_in_glassfrog = models.BooleanField(
        _("adopted in GlassFrog"),
        default=False,
        help_text=_("Its instructions use GlassFrog's IDs."),
    )

    objects = ProposalQuerySet.as_manager()

    class Meta:
        ordering = ["-decided_at", "-created_at", "-pk"]
        verbose_name = _("proposal")
        verbose_name_plural = _("proposals")

    def __str__(self):
        # The first line which isn't a heading of the proposal's sections,
        # without Markdown and mention syntax (pages, subjects, mails)
        from governance.templatetags.governance import plain

        lines = [
            plain(line)
            for line in self.tension.splitlines()
            if not line.strip().startswith("#")
        ]
        first_line = next((line for line in lines if line), "")
        if not first_line:
            # Imported ones (GlassFrog's elections have no tension) and the
            # policies of domains by what they change
            from governance.proposals.describe import describe

            if changes := describe(self.instructions, self.names):
                return Truncator(summarize(changes)).chars(100)
            return str(_("(no tension)"))
        return Truncator(first_line).chars(100)

    def save(self, *args, **kwargs):
        # How long it waits for a meeting (expire_waiting()), from the
        # moment it starts; the end of a meeting it was on restarts it
        waiting, paused = self.waiting_since, self.async_paused_at
        if self.status != self.IN_MEETING:
            self.waiting_since = self.async_paused_at = None
        elif self.waiting_since is None:
            self.waiting_since = timezone.now()
        update_fields = kwargs.get("update_fields")
        if self.status in {self.DRAFT, self.PUBLISHED, self.IN_MEETING}:
            # "@Name" written without the autocomplete as a mention
            from governance.roles.mentions import (
                link_mentions_in_instructions,
                link_mentions_of,
            )

            link_mentions_of(self, ["tension"], kwargs, self.circle_id)
            if update_fields is None or "instructions" in update_fields:
                self.instructions = link_mentions_in_instructions(
                    self.instructions, self.circle_id
                )
        if self.waiting_since != waiting and update_fields:
            kwargs["update_fields"] = {*kwargs["update_fields"], "waiting_since"}
        if self.async_paused_at != paused and update_fields:
            kwargs["update_fields"] = {*kwargs["update_fields"], "async_paused_at"}
        changed = self._state.adding or self.instructions != getattr(
            self, "_saved_instructions", None
        )
        if (
            (changed or self.conflicting)
            and self.status in {self.DRAFT, self.PUBLISHED, self.IN_MEETING}
            and (update_fields is None or "instructions" in update_fields)
        ):
            # Changed, e.g. merged with the current structure: still? Its
            # own problems aren't conflicts (recheck_conflicts()); after
            # adoptions running at the same moment, so that their recheck
            # doesn't miss these changes nor this check their result
            from governance.proposals.instructions import problems

            self.lock()
            found = bool(self.instructions) and bool(problems(self))
            self.had_problems = found
            self.conflicting = self.conflicting and found
            if update_fields:
                kwargs["update_fields"] = {
                    *kwargs["update_fields"],
                    "conflicting",
                    "had_problems",
                }
        super().save(*args, **kwargs)
        self._saved_instructions = copy.deepcopy(self.instructions)
        if self.status in {self.DRAFT, self.PUBLISHED, self.IN_MEETING}:
            # Pending: the roles and policies it changes now (the pages of
            # roles and policies list it), also when brought into a meeting
            # or amended there; adopt() adds those it creates or defers.
            # Drafts too, for the proposals' filter (pages list pending ones)
            from governance.proposals.process import affected

            roles, policies = affected(self)
            self.roles.set(roles)
            self.policies.set(policies)

    def get_absolute_url(self):
        return reverse("proposal", kwargs={"pk": self.pk})

    def is_visible_to(self, user):
        """Like ``Proposal.objects.visible_to()``"""
        return (
            self.status != self.DRAFT and not self.withdrawn_as_draft
        ) or self.proposer_id == user.pk

    @classmethod
    def shown_status_q(cls, status):
        """Filters by the status shown (``shown_status``): adopted includes
        the originals adopted as their copy, withdrawn doesn't"""
        if status == cls.ADOPTED:
            return models.Q(status=cls.ADOPTED) | models.Q(closed_by_copy=True)
        if status == cls.WITHDRAWN:
            return models.Q(status=cls.WITHDRAWN, closed_by_copy=False)
        return models.Q(status=status)

    @property
    def shown_status(self):
        """Adopted when its copy was adopted unchanged (``closed_by_copy``),
        else its status: for the badges"""
        return self.ADOPTED if self.closed_by_copy else self.status

    def get_shown_status_display(self):
        return dict(self.STATUS_CHOICES)[self.shown_status]

    @property
    def adopted_as(self):
        """The copy adopted in a meeting instead of it"""
        if self.closed_by_copy:
            return self.copies.filter(status=self.ADOPTED).first()
        return None

    def lock(self):
        """The structure, then its row, like ``adopt()`` (the other order
        would deadlock with an adoption changing it at the same moment,
        ``lock_structure()``); only in a transaction, outside one the locks
        would end right away"""
        from governance import locking

        if not transaction.get_connection().in_atomic_block:
            return
        locking.lock_structure()
        if not self._state.adding:
            Proposal.objects.select_for_update().filter(pk=self.pk).exists()

    lock.alters_data = True

    @classmethod
    def from_db(cls, *args, **kwargs):
        instance = super().from_db(*args, **kwargs)
        # To recheck its problems when they change (save())
        instance._saved_instructions = copy.deepcopy(
            instance.__dict__.get("instructions")
        )
        return instance

    @property
    def adopted_on(self):
        """The day the hourly task adopts the published proposal, if nobody
        objects or requests a meeting before: the deadline's day, unless its
        last run is earlier; nothing once it's in a meeting or decided"""
        if self.deadline is None or self.status != self.PUBLISHED:
            return None
        run = self.deadline.replace(minute=HOURLY_RUN_MINUTE, second=0, microsecond=0)
        if self.deadline > run:
            run += dt.timedelta(hours=1)
        return timezone.localdate(run)

    @property
    def is_direct(self):
        """A role's policies for its domains, changed outside the process
        (``roles/domain_policies.py``): adopted without being published or
        brought into a meeting, not in GlassFrog"""
        return (
            self.status == self.ADOPTED
            and self.published_at is None
            and self.meeting_id is None
            and self.glassfrog_id is None
            and not self.adopted_in_glassfrog
        )

    @property
    def is_conflicting(self):
        """Open, and can't be adopted like this (``recheck_conflicts()``)"""
        return self.conflicting and self.status in {
            self.DRAFT,
            self.PUBLISHED,
            self.IN_MEETING,
        }

    @property
    def has_changes(self):
        """Not only ``test``s, which check that what it changes exists"""
        return any(i.get("op") != "test" for i in self.instructions)


class Response(models.Model):
    """A circle member's response to a published proposal

    Clarifying questions are comments. Requesting a meeting or objecting
    (with a reason) stops the automatic adoption and moves the proposal to
    the next governance meeting; when every member consented the proposal
    is adopted right away. A member's latest consent, request or objection
    counts.
    """

    COMMENT = "comment"
    CONSENT = "consent"
    MEETING = "meeting"
    # Earlier async objections; objections are raised in the meeting now,
    # where the facilitator tests them
    OBJECTION = "objection"
    KIND_CHOICES = [
        (COMMENT, _("question or comment")),
        (CONSENT, _("no objection")),
        (MEETING, _("discuss in a meeting")),
        (OBJECTION, _("objection")),
    ]

    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="responses",
        verbose_name=_("proposal"),
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name=_("user"),
    )
    kind = models.CharField(_("kind"), max_length=20, choices=KIND_CHOICES)
    text = models.TextField(_("text"), blank=True)
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        verbose_name = _("response")
        verbose_name_plural = _("responses")

    def __str__(self):
        return f"{self.get_kind_display()}: {self.user}"

    def save(self, *args, **kwargs):
        from governance.roles.mentions import link_mentions_of

        link_mentions_of(self, ["text"], kwargs, self.proposal.circle_id)
        super().save(*args, **kwargs)
