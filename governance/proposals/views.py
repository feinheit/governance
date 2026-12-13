from types import SimpleNamespace

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.formats import date_format
from django.utils.translation import gettext, gettext_lazy as _
from django.views.decorators.http import require_POST

from governance.filters import FilterForm, RoleField
from governance.forms import Form
from governance.locking import lock_structure
from governance.proposals import process
from governance.proposals.describe import describe
from governance.proposals.drafting import can_edit
from governance.proposals.instructions import (
    ProposalError,
    consequences,
    dry_run,
    problems,
)
from governance.proposals.models import Proposal, Response
from governance.roles.models import Policy, Role
from governance.roles.permissions import is_member, members as circle_members


class ResponseForm(Form):
    kind = forms.ChoiceField(
        label=_("Response"),
        choices=[c for c in Response.KIND_CHOICES if c[0] != Response.OBJECTION],
        widget=forms.RadioSelect,
    )
    text = forms.CharField(
        label=_("Text"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_(
            "Required for questions. If you want to discuss the proposal in a"
            " meeting, you can give your reasons here, but you don't have to."
        ),
    )

    def __init__(self, *args, kinds, **kwargs):
        super().__init__(*args, **kwargs)
        # Those the user has (process.response_kinds()), e.g. only questions
        # and comments for the proposer
        self.fields["kind"].choices = [
            choice for choice in Response.KIND_CHOICES if choice[0] in kinds
        ]
        if kinds == [Response.COMMENT]:
            self.fields["kind"].initial = Response.COMMENT

    def clean(self):
        data = super().clean()
        data["text"] = data.get("text", "").strip()
        if data.get("kind") == Response.COMMENT and not data["text"]:
            self.add_error("text", _("Please explain."))
        if data.get("kind") == Response.CONSENT and data["text"]:
            # Consents are only counted: refused instead of dropped
            self.add_error(
                "text",
                _("No objection takes no text: ask a question or request a meeting."),
            )
        return data


def subjects(proposal, changes):
    """The roles and policies a proposal's changes belong to, by key"""
    # Objects added by a draft have keys like n1 instead of IDs
    keys = {
        change.subject_key
        for change in changes
        if change.subject_key and change.subject_key.split("/")[1].isdigit()
    }
    ids = {
        kind: {int(key.split("/")[1]) for key in keys if key.startswith(f"{kind}/")}
        for kind in ["roles", "policies"]
    }
    # Proposals adopted in GlassFrog refer to GlassFrog IDs, open ones were
    # converted to the app's IDs like the app's own when they were imported
    field = "glassfrog_id" if proposal.adopted_in_glassfrog else "pk"
    return {
        f"{kind}/{getattr(obj, field)}": obj
        for kind, model in [("roles", Role), ("policies", Policy)]
        for obj in model.objects.filter(**{f"{field}__in": ids[kind]})
    }


class ProposalFilters(FilterForm):
    status = forms.ChoiceField(
        label=_("Status"),
        choices=[("", _("All statuses")), *Proposal.STATUS_CHOICES],
        required=False,
    )
    # Where it's decided: a circle, or a role for its inside (1.3.1)
    circle = RoleField(label=_("Circle"), empty_label=_("All circles"))
    sub_circles = forms.BooleanField(label=_("With sub-circles"), required=False)
    role = RoleField(label=_("Changing"), empty_label=_("Changing any role"))


def proposal_list(request):
    filters = ProposalFilters(request.GET)
    proposals = Proposal.objects.visible_to(request.user).select_related(
        "circle", "proposer"
    )
    if circle_id := filters.get("circle"):
        circle = get_object_or_404(Role, pk=circle_id)
        circles = [
            circle,
            *(circle.sub_circles() if filters.get("sub_circles") else []),
        ]
        proposals = proposals.filter(circle__in=circles)
    if role_id := filters.get("role"):
        proposals = proposals.filter(roles=role_id)
    if status := filters.get("status"):
        proposals = proposals.filter(Proposal.shown_status_q(status))
    page = Paginator(proposals.distinct(), 50).get_page(request.GET.get("page"))
    return render(
        request,
        "proposals/proposal_list.html",
        {"page": page, "filters": filters},
    )


def annotate_changes(proposal):
    """The readable changes with what the draft's controls need"""
    changes = describe(proposal.instructions, proposal.names)
    objects = subjects(proposal, changes)
    removed = {
        i["path"].lstrip("/") for i in proposal.instructions if i["op"] == "remove"
    }
    for change in changes:
        # Removed or moved elsewhere: nothing to edit in this circle
        change.is_editable = (
            change.subject_key not in removed and change.action != "moved"
        )
        obj = objects.get(change.subject_key)
        change.url = obj.get_absolute_url() if obj else None
        if change.subject_key:
            change.kind, change.key = change.subject_key.split("/")
        if change.action == "removed" and isinstance(obj, Policy):
            # What's removed, struck through like in a diff
            change.details = [(_("Title"), obj.title), (_("Text"), obj.body)]
    return changes


def group_changes(changes):
    """The changes per role or policy, in the order of their first change:
    editing and discarding apply to all changes of a role or policy"""
    groups = {}
    for index, change in enumerate(changes):
        # Changes of nothing in particular stand alone
        if (key := change.subject_key or index) not in groups:
            groups[key] = SimpleNamespace(
                changes=[],
                subject=change.subject,
                subject_key=change.subject_key,
                kind=getattr(change, "kind", ""),
                key=getattr(change, "key", ""),
                kind_label=_("Role")
                if change.subject_key.startswith("roles/")
                else _("Policy"),
                url=change.url,
                is_editable=True,
            )
        group = groups[key]
        group.changes.append(change)
        group.is_editable = group.is_editable and change.is_editable
    return list(groups.values())


def drafting_context(proposal):
    """What the controls changing a draft (or amending it in a meeting) need"""
    circle = proposal.circle
    # E.g. circles losing their last roles turn back into roles
    found, effects = dry_run(proposal) if proposal.instructions else ([], {})
    return {
        "editable": True,
        "problems": found,
        "consequences": effects,
        # The anchor circle changes its own purpose and accountabilities
        "circle_roles": ([] if circle.circle_id else [circle])
        # The core roles stay as the constitution defines them
        + list(circle.roles.active().filter(core_role="").order_by("position", "name")),
        # Its roles change their policies for their domains themselves (1.3.2),
        # also a role adding roles inside it
        "circle_policies": Policy.objects.active().filter(
            role=circle, role__is_circle=True
        ),
    }


def proposal_detail(request, pk):
    proposal = get_object_or_404(
        Proposal.objects.visible_to(request.user).select_related(
            "circle", "proposer", "meeting"
        ),
        pk=pk,
    )
    changes = annotate_changes(proposal)
    context = {
        "proposal": proposal,
        "changes": changes,
        "change_groups": group_changes(changes),
    }
    meeting = proposal.meeting
    if proposal.status == Proposal.IN_MEETING and meeting and meeting.is_running:
        # The secretary amends it in the meeting, the others see it there
        context["amended_in"] = meeting
    elif can_edit(request.user, proposal):
        context |= drafting_context(proposal)
    elif proposal.status in {Proposal.PUBLISHED, Proposal.IN_MEETING}:
        # Those responding see what adopting it does automatically
        context["consequences"] = consequences(proposal)
    if proposal.conflicting and "problems" not in context:
        # Everybody sees why it can't be adopted like this
        context["problems"] = problems(proposal)
    if proposal.status in {Proposal.PUBLISHED, Proposal.IN_MEETING}:
        members = circle_members(proposal.circle)
        context |= {"show_responses": True} | process.response_summary(proposal)
        # Circle members only, also no admins outside it (5.3); the
        # proposer answers questions also after leaving its roles
        if (
            proposal.proposer_id == request.user.pk
            or members.filter(pk=request.user.pk).exists()
        ):
            kinds = process.response_kinds(proposal, request.user)
            context["response_form"] = ResponseForm(kinds=kinds)
            if proposal.status == Proposal.IN_MEETING:
                # Waiting: others request one too, who did takes it back
                context["also_request"] = Response.MEETING in kinds
                context["take_back"] = Response.CONSENT in kinds
        context["can_withdraw"] = (
            proposal.proposer_id == request.user.pk and "amended_in" not in context
        )
    # Somebody else brought a copy of it into a meeting (agenda_add())
    # (waiting for the next one once that meeting ended)
    context["copies_in_meetings"] = proposal.copies.filter(
        status=Proposal.IN_MEETING
    ).select_related("meeting")
    context["can_draft_again"] = process.may_draft_again(proposal, request.user)
    return render(request, "proposals/proposal_detail.html", context)


def own_proposal(request, pk, statuses):
    proposal = get_object_or_404(
        Proposal.objects.visible_to(request.user), pk=pk, status__in=statuses
    )
    if proposal.proposer != request.user:
        raise PermissionDenied
    return proposal


@require_POST
def proposal_publish(request, pk):
    proposal = own_proposal(request, pk, [Proposal.DRAFT])
    try:
        process.publish(proposal)
    except ProposalError as exc:
        for problem in exc.problems:
            messages.error(request, problem)
    else:
        messages.success(
            request,
            gettext(
                "The proposal has been published. It is adopted on %(date)s unless"
                " somebody requests a meeting to discuss it."
            )
            % {"date": date_format(proposal.adopted_on, "SHORT_DATE_FORMAT")}
            if proposal.adopted_on
            else gettext(
                "The proposal has been published. It is only adopted once"
                " everybody consented."
            ),
        )
    return redirect(proposal)


@require_POST
def proposal_back_to_draft(request, pk):
    proposal = own_proposal(request, pk, [Proposal.PUBLISHED])
    try:
        process.back_to_draft(proposal)
    except ProposalError as exc:  # Adopted by another request meanwhile
        for problem in exc.problems:
            messages.error(request, problem)
        return redirect(proposal)
    messages.success(
        request,
        gettext(
            "The proposal is a draft again. Publish it again when it's ready,"
            " the circle starts over then."
        ),
    )
    return redirect(proposal)


@require_POST
def proposal_draft_again(request, pk):
    proposal = get_object_or_404(
        Proposal.objects.visible_to(request.user), pk=pk, status=Proposal.WITHDRAWN
    )
    if request.user.pk not in {proposal.proposer_id, proposal.taken_on_from_id}:
        raise PermissionDenied
    try:
        draft = process.draft_again(proposal, request.user)
    except ProposalError as exc:
        for problem in exc.problems:
            messages.error(request, problem)
        return redirect(proposal)
    return redirect(draft)


def proposal_withdraw(request, pk):
    """Withdrawing a proposal, confirmed first (in a modal on its page)"""
    if request.method == "POST":
        # Checked under the structure's lock, which putting it on an agenda
        # holds: on a running one meanwhile, it's the secretary's there
        lock_structure()
    proposal = own_proposal(request, pk, [Proposal.PUBLISHED, Proposal.IN_MEETING])
    if proposal.meeting and proposal.meeting.is_running:
        # The secretary discards it there (5.3.1)
        raise PermissionDenied
    if request.method != "POST":
        return render(
            request,
            "generic/confirm.html",
            {
                "question": gettext("Withdraw %(proposal)s?") % {"proposal": proposal},
                "help": gettext(
                    "The circle doesn't decide it anymore. You can draft it again"
                    " afterwards."
                ),
                "submit_label": gettext("Withdraw"),
                "cancel_url": proposal.get_absolute_url(),
            },
        )
    try:
        process.retract(proposal)
    except ProposalError as exc:  # Adopted by another request meanwhile
        for problem in exc.problems:
            messages.error(request, problem)
        return redirect(proposal)
    messages.success(request, gettext("The proposal has been withdrawn."))
    return redirect(proposal)


@require_POST
def proposal_respond(request, pk):
    proposal = get_object_or_404(Proposal.objects.exclude(status=Proposal.DRAFT), pk=pk)
    if proposal.proposer_id != request.user.pk and not is_member(
        request.user, proposal.circle
    ):
        raise PermissionDenied
    if proposal.status not in {Proposal.PUBLISHED, Proposal.IN_MEETING}:
        # Adopted or withdrawn while the page was open
        messages.error(
            request, gettext("The proposal isn't open for responses anymore.")
        )
        return redirect(proposal)
    form = ResponseForm(
        request.POST,
        kinds=process.response_kinds(proposal, request.user),
    )
    if not form.is_valid():
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
        return redirect(proposal)
    try:
        process.respond(
            proposal, request.user, form.cleaned_data["kind"], form.cleaned_data["text"]
        )
    except ProposalError as exc:  # E.g. decided by another request meanwhile
        for problem in exc.problems:
            messages.error(request, problem)
        return redirect(proposal)
    was = proposal.status
    proposal.refresh_from_db()
    if proposal.status == Proposal.ADOPTED:
        messages.success(
            request, gettext("Everybody consented, the proposal is adopted.")
        )
    elif was == Proposal.IN_MEETING and proposal.status == Proposal.PUBLISHED:
        messages.success(
            request,
            gettext("No meeting needed anymore: the proposal is async again."),
        )
    elif proposal.status == Proposal.IN_MEETING:
        messages.info(
            request, gettext("The proposal goes to the next governance meeting.")
        )
    return redirect(proposal)
