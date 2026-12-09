"""Policies of a role for its domains, changed by the role, not governance

A role controlling a domain may issue policies regulating it within its own
governance (constitution 1.3.2), e.g. who may access a server. The role's
Role Leads add, change and remove them directly, and the Circle Lead while
nobody holds the role (1.4.2). Each change is recorded as an adopted
proposal of its own kind, so that the history shows it with its diff, and
mailed to everybody affected: the members of the role's circle and its
sub-circles, and everybody who wants to know everything.
"""

from functools import partial

from django import forms
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import capfirst
from django.utils.translation import gettext

from governance.forms import ModelForm
from governance.history.update import update_today
from governance.locking import locking_structure
from governance.notifications import mails
from governance.proposals.models import Proposal
from governance.roles.mentions import link_mentions
from governance.roles.models import Assignment, Domain, Policy, Role
from governance.roles.permissions import (
    ALLOWED,
    NOT_ALLOWED,
    as_admin,
    can_lead,
)


# Only those for the role's domains: others need governance (imported data
# may have them on roles which aren't circles)
DOMAIN_POLICIES = Policy.objects.active().filter(domain__isnull=False)


def can_change_domain_policies(user, role):
    """Its Role Leads, while nobody holds it its Circle Leads (1.4.2)"""
    if role.archived_on or role.is_circle or role.core_role:
        return NOT_ALLOWED
    if not role.domains.exists():
        return NOT_ALLOWED
    role_leads = Assignment.objects.current().filter(role=role)
    if role_leads.filter(user=user).exists():
        return ALLOWED
    return (not role_leads.exists() and can_lead(user, role.circle)) or as_admin(user)


class DomainPolicyForm(ModelForm):
    class Meta:
        model = Policy
        fields = ["title", "body", "domain"]
        widgets = {"body": forms.Textarea(attrs={"rows": 8, "data-mentions": True})}

    def __init__(self, *args, role, **kwargs):
        super().__init__(*args, **kwargs)
        self.role = role
        self.fields["domain"].queryset = Domain.objects.filter(role=role)
        self.fields["domain"].required = True
        self.fields["domain"].empty_label = None

    def clean_title(self):
        # Mails' subjects can't have line breaks, like in proposals
        # (``Applier.set_field``)
        title = self.cleaned_data["title"]
        if {"\n", "\r"} & set(title):
            raise forms.ValidationError(
                gettext("%(field)s can't contain line breaks.")
                % {"field": capfirst(Policy._meta.get_field("title").verbose_name)}
            )
        # Different titles, like in proposals (``Applier.check_duplicates``)
        same = (
            Policy.objects
            .active()
            .filter(role=self.role, title__iexact=title.strip())
            .exclude(pk=self.instance.pk)
            .first()
        )
        if same:
            raise forms.ValidationError(
                gettext("%(role)s already has %(text)s.")
                % {"role": self.role, "text": same.title}
            )
        return title

    def clean_body(self):
        # "@Facilitator" is the role's circle's
        return link_mentions(self.cleaned_data["body"], self.role.circle_id)


def record_as_proposal(user, role, policy, instructions):
    """The change as an adopted proposal, mailed when committed"""
    now = timezone.now()
    proposal = Proposal.objects.create(
        circle=role.circle,
        proposer=user,
        role=role,
        status=Proposal.ADOPTED,
        created_at=now,
        decided_at=now,
        instructions=instructions,
        names={
            f"policies/{policy.pk}": policy.title,
            f"roles/{role.pk}": role.name,
            **(
                {f"domains/{policy.domain_id}": str(policy.domain)}
                if policy.domain
                else {}
            ),
        },
    )
    proposal.roles.add(role)
    proposal.policies.add(policy)
    transaction.on_commit(partial(mails.domain_policy_changed, proposal))
    update_today()
    return proposal


def changes(policy, old, new):
    """``replace`` instructions with the old values, like in proposals"""
    path = f"/policies/{policy.pk}"
    result = [
        {
            "op": "replace",
            "path": f"{path}/{field}",
            "original_value": old[field],
            "value": new[field],
        }
        for field in ["title", "body"]
        if old[field] != new[field]
    ]
    if old["domain"] != new["domain"]:
        result.append({
            "op": "replace",
            "path": f"{path}/links/domain",
            "original_value": str(old["domain"] or ""),
            "value": str(new["domain"] or ""),
        })
    return result


@locking_structure
@transaction.atomic
def domain_policy_edit(request, pk, policy_pk=None):
    role = get_object_or_404(Role, pk=pk)
    if not (right := can_change_domain_policies(request.user, role)):
        raise PermissionDenied
    policy = (
        get_object_or_404(DOMAIN_POLICIES, pk=policy_pk, role=role)
        if policy_pk
        else None
    )
    old = {
        "title": policy.title if policy else "",
        "body": policy.body if policy else "",
        "domain": policy.domain_id if policy else None,
    }
    form = DomainPolicyForm(
        request.POST or None,
        instance=policy,
        role=role,
        # Added from the domain's line on the role's page
        initial=None if policy else {"domain": request.GET.get("domain")},
    )
    if form.is_valid():
        is_new = policy is None
        policy = form.save(commit=False)
        policy.role = role
        policy.save()
        new = {"title": policy.title, "body": policy.body, "domain": policy.domain_id}
        if is_new:
            path = f"/policies/{policy.pk}"
            instructions = [
                {"op": "add", "path": path},
                {"op": "add", "path": f"{path}/title", "value": policy.title},
                {"op": "add", "path": f"{path}/body", "value": policy.body},
                {
                    "op": "add",
                    "path": f"{path}/links/domain",
                    "value": str(policy.domain_id),
                },
            ]
        else:
            instructions = changes(policy, old, new)
        if instructions:
            record_as_proposal(request.user, role, policy, instructions)
        return redirect(role)
    return render(
        request,
        "generic/object_form.html",
        {
            "title": gettext("Change %(policy)s") % {"policy": policy}
            if policy
            else gettext("New policy of %(role)s") % {"role": role},
            "help": gettext(
                "The role regulates its domains with its own policies, without a"
                " governance process (constitution 1.3.2). Everybody in %(circle)s"
                " and its sub-circles is informed."
            )
            % {"circle": role.circle},
            "form": form,
            "right": right,
            "cancel_url": role.get_absolute_url(),
        },
    )


@locking_structure
@transaction.atomic
def domain_policy_remove(request, pk, policy_pk):
    """Removing a policy, confirmed first (in a modal on the role's page)"""
    role = get_object_or_404(Role, pk=pk)
    if not (right := can_change_domain_policies(request.user, role)):
        raise PermissionDenied
    policy = get_object_or_404(DOMAIN_POLICIES, pk=policy_pk, role=role)
    if request.method != "POST":
        return render(
            request,
            "generic/confirm.html",
            {
                "question": gettext("Remove the policy %(policy)s?")
                % {"policy": policy},
                "help": gettext(
                    "Everybody in %(circle)s and its sub-circles is informed."
                )
                % {"circle": role.circle},
                "submit_label": gettext("Remove"),
                "right": right,
                "cancel_url": role.get_absolute_url(),
            },
        )
    policy.archived_on = timezone.localdate()
    policy.save(update_fields=["archived_on"])
    record_as_proposal(
        request.user, role, policy, [{"op": "remove", "path": f"/policies/{policy.pk}"}]
    )
    return redirect(role)
