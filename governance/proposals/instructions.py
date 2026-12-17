"""Applying a proposal's instructions, see section 3 of SPEC.md

Instructions use GlassFrog's format (``add``, ``replace``, ``remove``,
``test`` with ``original_value``). The app's proposals refer to the app's
IDs; objects added by a proposal get keys like ``n1`` until the proposal is
adopted, then their IDs.

``adopt()`` applies everything in one transaction or nothing: conflicts
(the target changed since the proposal was drafted) and violations of the
constitution's rules raise ``ProposalError`` with all problems found.
``problems()`` runs the same code and rolls back, for drafts.
"""

import re
from contextlib import nullcontext
from functools import partial

from django.db import transaction
from django.db.models import F, Max
from django.utils import timezone
from django.utils.text import capfirst
from django.utils.translation import gettext as _

from governance.history.update import update_changes
from governance.locking import lock_structure
from governance.notifications import mails
from governance.notifications.role_leads import announce
from governance.proposals.models import Proposal
from governance.proposals.transitions import OPEN, locked_status, transition
from governance.roles.assignments import (
    new_reps_leading,
    reps_leading_their_circle,
    sync_circle_role_leads,
)
from governance.roles.constitution import CORE_ROLES, LEAD
from governance.roles.mentions import (
    MENTION,
    link_mentions,
    link_mentions_in_instructions,
    plain_mentions,
)
from governance.roles.models import (
    Accountability,
    Assignment,
    ChecklistItem,
    Domain,
    Metric,
    Policy,
    Role,
)
from governance.roles.permissions import members


KEY = r"(\d+|n\d+)"
# Left from merging texts changed in the meantime (``drafting.MergeMixin``)
MARKERS = re.compile(r"^(<{7}|>{7})( .*)?$|^={7}$", re.MULTILINE)
NEW_KEY = re.compile(r"n(\d+)")
ROLE_FIELDS = {"name": "name", "aim": "purpose"}
POLICY_FIELDS = {"title": "title", "body": "body"}
TEXTS = {"accountabilities": Accountability, "domains": Domain}
CORE = list(CORE_ROLES)


class ProposalError(Exception):
    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


class Rollback(Exception):
    pass


def new_key(instructions):
    """The next free key for an object added by the proposal"""
    numbers = [
        int(number)
        for instruction in instructions
        for number in re.findall(r"/n(\d+)", instruction["path"])
    ]
    return f"n{max(numbers, default=0) + 1}"


def subject_of(path):
    """``roles/123`` or ``policies/n1`` for a path

    Moving into a sub-circle (``/roles/SUB/supporting_circle/roles/123``)
    belongs to the moved role or policy.
    """
    match = re.fullmatch(
        rf"/roles/{KEY}/supporting_circle/(roles|policies)/{KEY}", path
    )
    if match:
        return f"{match[2]}/{match[3]}"
    match = re.match(rf"/(roles|policies)/{KEY}", path)
    return f"{match[1]}/{match[2]}" if match else None


class Applier:
    def __init__(self, proposal):
        self.proposal = proposal
        # A copy: dry runs (problems(), consequences()) change it in memory
        # and roll back only the database
        self.circle = Role.objects.get(pk=proposal.circle_id)
        self.day = timezone.localdate()
        self.created = {}  # "roles/n1" → object
        self.problems = []
        self.roles = set()
        self.policies = set()
        self.converted = []  # Roles turned into circles
        # Circles which lost roles: without roles of their own afterwards
        # they turn back into roles (finish())
        self.shrunk = set()
        self.reverted = []
        # Those with a meeting of their own running turn back when it ends
        # (revert_after_meeting()), after its closing round
        self.deferred = []
        # Circles getting policies: turning back when their meeting ends
        # (emptied before), they're archived then (``turning_back``)
        self.grown = set()
        self.turning_back = []
        # Roles and circles removed, also those inside removed circles
        self.removed = []
        self.removed_directly = []  # By the proposal's instructions
        # Circles roles or policies were moved out of: their proposals may
        # follow them (process.follow_moves())
        self.moved_from = set()
        self.made_circles = []  # Automatically, by adding roles inside
        self.ended_users = set()
        # Circle Reps leading their circle afterwards resign (5.1.1)
        self.ended_reps = []
        # Texts set, (object, field): mentions of roles added or renamed
        # later in the proposal are linked at the end (link_mentions())
        self.texts = []
        # Roles named or moved: their names are unique in their circle
        # (check_names())
        self.named = set()
        # Policies renamed or moved, whose title may be taken there, and
        # accountabilities and domains changed (check_duplicates())
        self.titled = {}  # In order, as keys
        # One instance of each role and policy (get()): the sets above hold
        # the first one, which later instructions change too
        self.loaded = {}
        # Roles and policies moved: (object, circle it left first, circle
        # it ends up in), their mentions follow at the end (follow_moves())
        self.moves = {}
        # Roles removed whose mentions in the texts set mention the role of
        # that name added in their circle (mentions_of_removed())
        self.repointed = {}  # ID → role

    def problem(self, message, **kwargs):
        # Texts as they read (pages, mails, the API), not their mentions'
        # syntax; the problems say which roles are removed
        kwargs = {
            key: plain_mentions(str(value), archived=False)
            for key, value in kwargs.items()
        }
        # Once, even if several instructions refer to the missing role
        if (problem := message % kwargs) not in self.problems:
            self.problems.append(problem)

    def get(self, kind, key, *, allow_archived=False, circle=None, deep=False):
        """The role or policy of a path, checked against the circle (``deep``:
        also a circle in any sub-circle thereof, 5.2)"""
        circle = circle or self.circle
        if NEW_KEY.fullmatch(key):
            if f"{kind}/{key}" not in self.created:
                self.problem(
                    _("The proposal refers to %(key)s before adding it."), key=key
                )
            # None if adding it was refused, which is the problem
            return self.created.get(f"{kind}/{key}")
        model = Role if kind == "roles" else Policy
        if (obj := self.loaded.get((kind, key))) is not None:
            # Changed since, also through querysets (archived)
            obj.refresh_from_db()
        else:
            obj = model.objects.filter(pk=key).first()
            self.loaded[kind, key] = obj
        if obj is None or (obj.archived_on and not allow_archived):
            self.problem(
                _("%(object)s doesn't exist anymore."),
                object=self.proposal.names.get(f"{kind}/{key}") or f"{kind}/{key}",
            )
            return None
        if kind == "policies" and not obj.role.is_circle:
            # Removing the domain archives them (apply_to_text())
            self.problem(
                _(
                    "%(policy)s is a policy of %(role)s for its domains, the role changes it."
                ),
                policy=obj,
                role=obj.role,
            )
            return None
        if kind == "roles":
            # The anchor circle governs its own purpose and accountabilities
            # (constitution 1.3.3), other roles are governed by their circle
            owner = obj.pk if obj.circle_id is None else obj.circle_id
        else:
            owner = obj.role.governing_circle_id
        if owner != circle.pk and not (
            deep
            and kind == "roles"
            and obj.is_circle
            and circle.pk in {c.pk for c in obj.ancestors()}
        ):
            self.problem(
                _("%(object)s isn't governed by %(circle)s."),
                object=obj,
                circle=circle,
            )
            return None
        (self.roles if kind == "roles" else self.policies).add(obj)
        return obj

    def new(self, kind, key):
        """Whether the key of something new is new: added twice (the API
        takes any instructions), the later one replaced the earlier
        unchecked"""
        if f"{kind}/{key}" in self.created:
            self.problem(_("The proposal adds %(key)s more than once."), key=key)
            return False
        return True

    def check_value(self, label, value):
        if isinstance(value, str) and MARKERS.search(value):
            self.problem(_("%(label)s still contains conflict markers."), label=label)
            return False
        return True

    def check_original(self, label, current, instruction):
        original = instruction.get("original_value")
        if original is not None and (current or "") != (original or ""):
            self.problem(
                _("%(label)s has been changed since the proposal was drafted."),
                label=label,
            )
            return False
        return True

    def apply(self, instructions):
        if self.circle.archived_on:
            # Removed since: its proposals are withdrawn with it
            self.problem(_("%(object)s doesn't exist anymore."), object=self.circle)
            raise ProposalError(self.problems)
        self.reps_before = reps_leading_their_circle()
        for instruction in instructions:
            self.apply_one(instruction)
        self.link_mentions()
        self.follow_moves()
        self.mentions_of_removed()
        for kind, obj in self.created.items():
            if (
                obj is not None
                and kind.startswith(("roles/", "policies/"))
                and not str(obj).strip()
            ):
                self.problem(_("A new role or policy needs a name."))
        self.check_names()
        self.check_duplicates()
        if self.problems:
            raise ProposalError(self.problems)

    def check_names(self):
        """Two roles of the same name in a circle are ambiguous, mentions of
        them stay plain (decided 2026-11-29); those which shared it before
        (e.g. from GlassFrog) aren't a problem until renamed or moved"""
        for role in self.named:
            if role.circle_id is None or not role.name.strip() or role.archived_on:
                continue
            if (
                Role.objects
                .active()
                .filter(circle=role.circle_id, name__iexact=role.name)
                .exclude(pk=role.pk)
                .exists()
            ):
                self.problem(
                    _("%(circle)s already has a role named %(name)s."),
                    circle=role.circle,
                    name=role.name,
                )

    def check_duplicates(self):
        """What the proposal adds doesn't exist already: e.g. a copy of the
        proposal adopted in a meeting while the original was published
        (decided 2026-11-29); nor do the titles of policies it renames or
        moves, like roles' names (decided 2026-12-09), nor the texts it
        changes accountabilities and domains to (decided 2026-12-14)"""
        for found in dict.fromkeys([*self.created.values(), *self.titled]):
            obj = found
            if isinstance(found, Accountability | Domain):
                # As they are now: changed again or removed since
                obj = type(found).objects.filter(pk=found.pk).first()
            if obj is None:
                continue
            if isinstance(obj, Accountability | Domain):
                same = type(obj).objects.filter(role=obj.role_id, text=obj.text)
            elif isinstance(obj, Policy) and obj.title.strip():
                same = Policy.objects.active().filter(
                    role=obj.role_id, title__iexact=obj.title.strip()
                )
            else:
                continue
            if same.exclude(pk=obj.pk).exists():
                self.problem(
                    _("%(role)s already has %(text)s."),
                    role=obj.role,
                    text=obj,
                )

    def apply_one(self, instruction):
        """Applies one instruction, according to what its path refers to"""
        op, path = instruction["op"], instruction["path"]
        if op == "move":
            self.move(instruction)
        elif match := re.fullmatch(rf"/(roles|policies)/{KEY}", path):
            self.apply_to_object(instruction, match[1], match[2])
        elif op not in {"add", "replace", "remove"}:
            # Tests check objects only, not fields (they'd set them unseen)
            self.unsupported(path)
        elif match := re.fullmatch(rf"/roles/{KEY}/(name|aim)", path):
            self.apply_to_role_field(instruction, match[1], ROLE_FIELDS[match[2]])
        elif match := re.fullmatch(rf"/policies/{KEY}/(title|body)", path):
            self.apply_to_policy_field(instruction, match[1], POLICY_FIELDS[match[2]])
        elif match := re.fullmatch(
            rf"/roles/{KEY}/(accountabilities|domains)/{KEY}(?:/description)?", path
        ):
            self.apply_to_text(instruction, match[1], match[2], match[3])
        elif (
            match := re.fullmatch(rf"/roles/{KEY}/supporting_circle", path)
        ) and op in {"add", "remove"}:
            self.apply_to_supporting_circle(instruction, match[1])
        else:
            self.unsupported(path)

    def apply_to_object(self, instruction, kind, key):
        """Adds, removes or checks a role or a policy (``/roles/123``)"""
        op = instruction["op"]
        if op == "test":
            self.get(kind, key)
        elif op == "add":
            if not self.new(kind, key):
                return
            # Empty until the following instructions set its name or title
            if kind == "roles":
                # Roles inside a role make it a circle (constitution
                # 1.3.1), recorded when adopting
                self.make_circle(self.circle)
                obj = Role.objects.create(circle=self.circle, name="")
                self.roles.add(obj)
            else:
                if not self.circle.is_circle:
                    # Set on its page, without governance (1.3.2)
                    self.problem(
                        _("%(role)s only has policies for its domains."),
                        role=self.circle,
                    )
                    self.created[f"{kind}/{key}"] = None
                    return
                obj = Policy.objects.create(role=self.circle, title="")
                self.policies.add(obj)
                self.grown.add(self.circle)
            self.created[f"{kind}/{key}"] = obj
        elif op == "remove":
            if (obj := self.get(kind, key)) is not None:
                self.remove(obj)
        else:
            self.unsupported(instruction["path"])

    def apply_to_role_field(self, instruction, key, field):
        """Sets a role's name or purpose (``/roles/123/aim``)"""
        role = self.get("roles", key)
        if role is None:
            return
        if role.core_role:
            self.problem(_("The constitution defines %(role)s."), role=role)
            return
        self.set_field(role, field, instruction)

    def apply_to_policy_field(self, instruction, key, field):
        """Sets a policy's title or body (``/policies/123/body``)"""
        policy = self.get("policies", key)
        if policy is not None:
            self.set_field(policy, field, instruction)

    def set_field(self, obj, field, instruction):
        value = instruction.get("value")
        if field in {"name", "title"} and value:
            # Like the forms: "Baker " would be another role than "Baker"
            value = value.strip()
        label = f"{obj}: {field}"
        if (
            field in {"name", "title"}
            and not (value or "").strip()
            # New ones without a name are reported by apply()
            and obj not in self.created.values()
        ):
            self.problem(_("%(label)s can't be empty."), label=label)
            return
        model_field = obj._meta.get_field(field)
        if model_field.max_length and len(value or "") > model_field.max_length:
            self.problem(
                _("%(field)s can't be longer than %(max_length)s characters."),
                field=capfirst(model_field.verbose_name),
                max_length=model_field.max_length,
            )
            return
        if field in {"name", "title"} and {"\n", "\r"} & set(value or ""):
            # Mails' subjects can't have line breaks (the API takes any
            # text)
            self.problem(
                _("%(field)s can't contain line breaks."),
                field=capfirst(model_field.verbose_name),
            )
            return
        if isinstance(obj, Role) and field == "name" and "]" in (value or ""):
            # Mentions (``@[Name](role:ID)``) wouldn't render; set anyway,
            # it's not a new role without a name
            self.problem(_('Names of roles can\'t contain "]".'))
        if self.check_value(label, value) and self.check_original(
            label, getattr(obj, field), instruction
        ):
            setattr(obj, field, value or "")
            obj.save(update_fields=[field])
            if isinstance(obj, Role) and field == "name":
                self.named.add(obj)
            if isinstance(obj, Policy) and field == "title":
                self.titled[obj] = None
            if field not in {"name", "title"}:
                self.texts.append((obj, field))

    def apply_to_text(self, instruction, role_key, kind, key):
        """Adds, changes or removes an accountability or a domain of a role
        (``/roles/123/domains/456``)"""
        op, value = instruction["op"], instruction.get("value")
        role = self.get("roles", role_key)
        if role is None:
            return
        if role.core_role:
            # The app leaves the core roles as the constitution defines them,
            # on purpose: additions to the Circle Lead would apply to all
            # sub-circles' Circle Leads (1.4.5), the circle's own core roles
            # (1.3.3, 5.1.1) don't need them (decided 2026-11-07)
            self.problem(
                _(
                    "Core roles get no accountabilities or domains besides the"
                    " constitution's."
                )
            )
            return
        model = TEXTS[kind]
        if not self.check_value(str(role), value):
            return
        if op in {"add", "replace"} and not (value or "").strip():
            self.problem(
                _("Accountabilities and domains of %(role)s can't be empty."),
                role=role,
            )
            return
        if op == "add":
            if not self.new(kind, key):
                return
            obj = model.objects.create(
                role=role,
                text=value or "",
                position=next_position(model, role),
            )
            self.created[f"{kind}/{key}"] = obj
            self.texts.append((obj, "text"))
            return
        if NEW_KEY.fullmatch(key):
            # Added by the proposal before
            obj = self.created.get(f"{kind}/{key}")
            if obj is not None and obj.role_id != role.pk:
                obj = None
        else:
            obj = model.objects.filter(pk=key, role=role).first()
        if obj is None:
            self.problem(
                _("%(text)s doesn't exist anymore."),
                text=instruction.get("original_value") or instruction["path"],
            )
            return
        if not self.check_original(f"{role}: {obj}", obj.text, instruction):
            return
        if op == "remove":
            if model is Domain:
                # The role's policies regulating it go with it, all keep
                # its text
                policies = obj.policies.active()
                self.policies.update(policies)
                policies.update(archived_on=self.day)
                obj.policies.update(domain_text=obj.text)
            obj.delete()
            if NEW_KEY.fullmatch(key):
                self.created[f"{kind}/{key}"] = None
        elif op == "replace":
            obj.text = value or ""
            obj.save(update_fields=["text"])
            self.texts.append((obj, "text"))
            self.titled[obj] = None
        else:
            self.unsupported(instruction["path"])

    def link_mentions(self):
        """ "@Name" of roles the proposal adds or renames as mentions, like
        the proposal's texts when saved (``link_mentions_in_instructions()``)"""
        for obj, field in self.texts:
            if obj.pk is None:  # Removed again
                continue
            text = link_mentions(getattr(obj, field), self.circle.pk)
            if text != getattr(obj, field):
                setattr(obj, field, text)
                obj.save(update_fields=[field])

    def mentions_of_removed(self):
        """Mentions of roles the proposal removes in the texts it sets: linked
        when saving the draft, before the proposal added a role of that name
        in their circle, which they mention instead, else it's a problem
        (decided 2026-12-17)"""
        removed = {role.pk: role for role in self.removed}
        if not removed:
            return
        added = {
            (role.circle_id, role.name.strip().casefold()): role
            for kind, role in self.created.items()
            if kind.startswith("roles/") and role is not None
        }
        for obj, field in self.texts:
            if obj.pk is None:  # Removed again
                continue
            obj.refresh_from_db(fields=[field])
            owner = obj if isinstance(obj, (Role, Policy)) else obj.role
            if type(owner).objects.filter(pk=owner.pk, archived_on=None).exists():
                text = getattr(obj, field)
                setattr(
                    obj,
                    field,
                    MENTION.sub(
                        partial(self.repoint, removed, added, owner, text), text
                    ),
                )
                if getattr(obj, field) != text:
                    obj.save(update_fields=[field])

    def repoint(self, removed, added, owner, text, match):
        if (role := removed.get(int(match[2]))) is None:
            return match[0]
        if (new := added.get((role.circle_id, role.name.strip().casefold()))) is None:
            self.problem(
                _("%(label)s mentions %(role)s, which the proposal removes."),
                label=f"{owner}: {text}",
                role=role,
            )
            return match[0]
        self.repointed[role.pk] = new
        return f"@[{new.name}](role:{new.pk})"

    def apply_to_supporting_circle(self, instruction, key):
        """Turns a role into a circle (``add``) or back (``remove``)"""
        role = self.get("roles", key)
        if role is None:
            return
        to_circle = instruction["op"] == "add"
        self.convert(role, to_circle=to_circle)
        if not to_circle and not role.is_circle:
            # Closes like a circle turning back automatically (finish())
            self.reverted.append(role)

    def move(self, instruction):
        """Moves a role or policy into a sub-circle, or out of one"""
        path, source = instruction["path"], instruction.get("from", "")
        if match := re.fullmatch(
            rf"/roles/{KEY}/supporting_circle/(roles|policies)/{KEY}", path
        ):
            # Into a sub-circle or any sub-circle thereof (5.2)
            if source and source != f"/{match[2]}/{match[3]}":
                # What it moves, the mails read it
                self.unsupported(path)
                return
            target = self.get("roles", match[1], deep=True)
            obj = self.get(match[2], match[3])
            kind = match[2]
        elif (match := re.fullmatch(rf"/(roles|policies)/{KEY}", path)) and (
            source_match := re.fullmatch(
                rf"/circles/{KEY}/(roles|policies)/{KEY}", source
            )
        ):
            kind = match[1]
            source_circle = self.get("roles", source_match[1], deep=True)
            if source_circle is None:
                return
            if not source_circle.is_circle:
                self.problem(_("%(role)s isn't a circle."), role=source_circle)
                return
            target = self.circle
            obj = self.get(kind, match[2], circle=source_circle)
        else:
            self.unsupported(path)
            return
        if target is None or obj is None:
            return
        if (
            not target.is_circle
            and kind == "roles"
            and not target.core_role
            and target.circle_id == self.circle.pk
        ):
            # Moving roles into a role makes it a circle
            self.make_circle(target)
        if not target.is_circle:
            self.problem(_("%(role)s isn't a circle."), role=target)
        elif kind == "roles":
            if (
                obj.core_role
                or obj.circle_id is None
                # Not into its own inside
                or obj.pk in {target.pk, *(c.pk for c in target.ancestors())}
            ):
                self.problem(_("%(role)s can't be moved."), role=obj)
                return
            self.shrunk.add(obj.circle)
            self.moved_from.add(obj.circle_id)
            self.moved(obj, obj.circle)
            obj.circle = target
            obj.save(update_fields=["circle"])
            self.named.add(obj)
        elif obj.domain_id:
            # Like the policies of roles for their domains, which get()
            # refuses: the policy stays with the role holding the domain
            self.problem(
                _("%(policy)s regulates a domain of %(role)s and stays with it."),
                policy=obj,
                role=obj.role,
            )
        else:
            self.moved_from.add(obj.role_id)
            self.moved(obj, obj.role)
            obj.role = target
            obj.save(update_fields=["role"])
            self.grown.add(target)
            self.titled[obj] = None

    def moved(self, obj, old):
        key = (type(obj), obj.pk)
        self.moves[key] = (obj, self.moves.get(key, (obj, old))[1])

    def follow_moves(self):
        """Mentions of the core roles of the circles roles and policies left
        as mentions of their new circle's, after the proposal set their
        texts (also after moving them) and linked them (link_mentions())"""
        for obj, old in self.moves.values():
            obj.refresh_from_db()
            if isinstance(obj, Policy):
                follow_mentions([(obj, "body")], old, obj.role)
                continue
            follow_mentions(
                [
                    (obj, "purpose"),
                    (obj, "strategy"),
                    *((text, "text") for text in obj.accountabilities.all()),
                    *((text, "text") for text in obj.domains.all()),
                    *((policy, "body") for policy in obj.policies.active()),
                    # The operational texts too, autocompleted like these
                    *((note, "body") for note in obj.notes.all()),
                    *((item, "description") for item in obj.metrics.all()),
                    *((item, "description") for item in obj.checklistitems.all()),
                ],
                old,
                obj.circle,
            )

    def unsupported(self, path):
        self.problem(_("The app can't apply %(path)s yet."), path=path)

    def remove(self, obj):
        if isinstance(obj, Policy):
            obj.archived_on = self.day
            obj.save(update_fields=["archived_on"])
            return
        if obj.core_role:
            self.problem(_("The constitution defines %(role)s."), role=obj)
            return
        if obj.circle_id is None:
            self.problem(_("The anchor circle can't be removed."))
            return
        self.shrunk.add(obj.circle)
        self.removed_directly.append(obj)
        self.archive(obj)

    def archive(self, role):
        """Archives the role, and everything a circle still contains: roles
        and policies to keep are moved out first (like in GlassFrog)"""
        for child in role.roles.active():
            self.archive(child)
        for assignment in Assignment.objects.current().filter(role=role):
            self.end_assignment(assignment)
        role.archived_on = self.day
        role.save(update_fields=["archived_on"])
        # Their history lists the proposal
        self.roles.add(role)
        policies = role.policies.active()
        self.policies.update(policies)
        policies.update(archived_on=self.day)
        self.removed.append(role)

    def end_assignment(self, assignment):
        # Those losing roles hear about the proposal, also deeper inside
        self.ended_users.add(assignment.user_id)
        assignment.end(self.day)

    def make_circle(self, role):
        """Turns the role into a circle if needed, once"""
        if not role.is_circle:
            self.convert(role, to_circle=True)
            if role.is_circle:
                self.made_circles.append(role)

    def convert(self, role, *, to_circle):
        if to_circle and role in self.converted:
            # Done before in this proposal; GlassFrog repeats it for new
            # circles after moving roles into them
            return
        if role.core_role or role.is_circle == to_circle or role.circle_id is None:
            self.problem(
                _("%(role)s can't be turned into a circle or back."), role=role
            )
            return
        if to_circle:
            role.is_circle = True
            role.save(update_fields=["is_circle"])
            role.create_core_roles()
            self.converted.append(role)
            # The role's Role Leads lead the new circle
            lead = role.roles.active().get(core_role=LEAD)
            assignments = Assignment.objects.current().filter(role=role)
            for assignment in assignments:
                Assignment.objects.create(
                    role=lead, user=assignment.user, starts_on=self.day
                )
            # Circles aren't elected (``Role.is_elected``)
            assignments.exclude(elected_until=None).update(elected_until=None)
            return
        if role.roles.active().exclude(core_role__in=CORE).exists():
            self.problem(
                _("%(circle)s still has roles, they have to go first."), circle=role
            )
            return
        # The role stays with its Circle Leads, not with its Circle Rep
        leads = set(
            Assignment.objects
            .current()
            .of_core_role(LEAD, role)
            .values_list("user", flat=True)
        )
        for assignment in Assignment.objects.current().filter(role=role):
            if assignment.user_id not in leads:
                self.end_assignment(assignment)
        for core_role in role.roles.active():
            for assignment in Assignment.objects.current().filter(role=core_role):
                self.end_assignment(assignment)
            core_role.archived_on = self.day
            core_role.save(update_fields=["archived_on"])
            self.roles.add(core_role)
        # The circle's policies go: a role only has policies for its domains
        # (1.3.2); the proposal may move them up first
        policies = role.policies.active().filter(domain=None)
        role.archived_policies = list(policies)
        self.policies.update(role.archived_policies)
        policies.update(archived_on=self.day)
        # Roles have no strategy, it doesn't come back with a circle again
        role.is_circle = False
        role.strategy = ""
        role.save(update_fields=["is_circle", "strategy"])
        # The whole circle's items are the role's, reported in its circle
        for model in [Metric, ChecklistItem]:
            model.objects.filter(role=role, whole_circle=True).update(
                whole_circle=False
            )

    def finish(self):
        # Circles left without roles of their own turn back into roles
        # automatically, like in GlassFrog 5: a circle of core roles only
        # makes no sense
        from governance.meetings.models import Meeting

        for circle in self.shrunk:
            circle.refresh_from_db()
            if not is_empty_circle(circle):
                continue
            if Meeting.objects.filter(circle=circle).running().exists():
                # Turns back when the meeting ends (revert_after_meeting()),
                # archiving the policies left there (for consequences())
                circle.at_meeting_end = True
                circle.archived_policies = list(
                    circle.policies.active().filter(domain=None)
                )
                self.deferred.append(circle)
                continue
            self.convert(circle, to_circle=False)
            self.reverted.append(circle)
        for circle in self.grown - self.shrunk:
            # Emptied by an earlier proposal while its meeting runs: the
            # policies are archived when it ends, unless it adds a role
            circle.refresh_from_db()
            if (
                is_empty_circle(circle)
                and Meeting.objects.filter(circle=circle).running().exists()
            ):
                circle.archived_policies = list(
                    circle.policies.active().filter(domain=None).order_by("title")
                )
                self.turning_back.append(circle)
        for role in self.converted:
            sync_circle_role_leads(role, self.day)
        # E.g. a circle without a Circle Lead of its own moved under one its
        # Circle Rep leads (1.4.2)
        for rep in new_reps_leading(self.reps_before):
            self.end_assignment(rep)
            sync_circle_role_leads(rep.role.circle, self.day)
            self.ended_reps.append(rep)


def is_empty_circle(circle):
    """A circle without roles of its own, which turns back into a role"""
    return (
        circle.is_circle
        and circle.circle_id is not None
        and not circle.archived_on
        and not circle.roles.active().exclude(core_role__in=CORE).exists()
    )


@transaction.atomic
def revert_after_meeting(meeting):
    """A circle which lost its last roles while its meeting ran turns back
    into a role when the meeting ends, recorded in the last adopted proposal
    which left it without roles (``Proposal.reverting_circles``)"""
    lock_structure()
    circle = meeting.circle
    if circle is None:
        return
    circle.refresh_from_db()
    if not is_empty_circle(circle):
        return
    proposal = (
        Proposal.objects
        .filter(
            status=Proposal.ADOPTED,
            glassfrog_id=None,
            decided_at__gte=meeting.started_at,
            reverting_circles=circle,
        )
        .order_by("-decided_at", "-pk")
        .first()
    )
    if proposal is None:
        # Not emptied meanwhile, e.g. a role made a circle on purpose
        # holding its first meeting before it has roles
        return
    applier = Applier(proposal)
    # The meeting's outputs tell those losing the core roles about its own
    # proposals; a super-circle's proposal was mailed before, so they hear
    # about it like from an assignment
    own = proposal.meeting_id == meeting.pk
    with nullcontext() if own else announce([circle, circle.circle]):
        applier.convert(circle, to_circle=False)
    proposal.instructions.append({
        "op": "remove",
        "path": f"/roles/{circle.pk}/supporting_circle",
    })
    proposal.names[f"roles/{circle.pk}"] = circle.name
    record_archived_policies(proposal, applier)
    proposal.save(update_fields=["instructions", "names"])
    proposal.roles.add(circle, *applier.roles)
    proposal.policies.add(*applier.policies)
    if own:
        # For the meeting's outputs; announced otherwise, not again in
        # the mail of a super-circle's meeting still running
        proposal.ended_role_leads.add(*applier.ended_users)
    close_circles([circle], proposal)
    update_changes(since=timezone.localdate())
    from governance.proposals.process import recheck_conflicts

    # Like adopting: open proposals may need the circle
    recheck_conflicts(proposal)


def follow_mentions(texts, old, new):
    """Mentions of ``old``'s core roles as mentions of ``new``'s in the
    texts of what moved there: "@Facilitator" meant the circle's (decided
    2026-11-29)"""
    follow = mentions_follower(old, new)
    for obj, field in texts:
        text = getattr(obj, field) or ""
        if (moved := follow(text)) != text:
            setattr(obj, field, moved)
            obj.save(update_fields=[field])


def mentions_follower(old, new):
    """A function rewriting mentions of ``old``'s core roles in a text as
    mentions of ``new``'s; those archived too: moving the roles out
    archived them when it removed the circle or turned it back"""
    core = dict(old.roles.exclude(core_role="").values_list("pk", "core_role"))
    targets = {
        core_role: (pk, name)
        for pk, name, core_role in new.roles
        .active()
        .exclude(core_role="")
        .values_list("pk", "name", "core_role")
    }

    def replace(match):
        if (core_role := core.get(int(match[2]))) and core_role in targets:
            pk, name = targets[core_role]
            return f"@[{name}](role:{pk})"
        return match[0]

    def follow(text):
        return MENTION.sub(replace, text) if core and text else text

    return follow


def next_position(model, role):
    """After the role's existing texts, also when earlier ones were removed
    (the count would put it between them)"""
    last = model.objects.filter(role=role).aggregate(last=Max("position"))["last"]
    return 0 if last is None else last + 1


def replace_keys(proposal, created):
    """Replaces the keys of added objects by their IDs"""
    mapping = {key: f"{key.split('/')[0]}/{obj.pk}" for key, obj in created.items()}

    def replace(path):
        return re.sub(
            r"(roles|policies|accountabilities|domains)/(n\d+)",
            lambda m: mapping.get(m[0], m[0]),
            path,
        )

    proposal.instructions = [
        instruction
        | {"path": replace(instruction["path"])}
        | ({"from": replace(instruction["from"])} if "from" in instruction else {})
        for instruction in proposal.instructions
    ]
    proposal.names = {replace(key): name for key, name in proposal.names.items()}
    for key, obj in created.items():
        if key.startswith(("roles/", "policies/")):
            proposal.names[mapping[key]] = str(obj)


@transaction.atomic
def adopt(proposal):
    """Applies the proposal and marks it as adopted"""
    # Locked, with its status in the database: two requests (or a click and
    # the hourly task) may adopt the same proposal loaded before. The
    # structure first, then the proposal, like everything locking
    # proposals (``lock_structure()``)
    lock_structure()
    locked_status(proposal)
    if proposal.meeting_id:
        # Ended meanwhile (end_meeting() takes the lock too): mailed on its own
        proposal.meeting.refresh_from_db(fields=["ended_at"])
    if proposal.status == Proposal.ADOPTED:
        raise ProposalError([_("The proposal has already been adopted.")])
    if proposal.status == Proposal.WITHDRAWN:
        raise ProposalError([_("The proposal has been withdrawn.")])
    if not proposal.has_changes:
        raise ProposalError([_("A proposal without changes isn't adopted.")])
    # A copy of somebody else's async proposal (agenda_add()) adopted with
    # the same changes: the original is adopted as it (whatever the author
    # and tension), not a conflict (decided 2026-11-29); amended, the
    # original goes back to its proposer (decided 2026-12-02)
    original = proposal.copied_from
    unchanged = (
        original is not None
        # In a meeting (item_adopt() sets it), not published and adopted
        # async after leaving the agenda: then it's a change like others
        and proposal.meeting_id is not None
        # "@Name" of a role added since the original was saved is a
        # mention in the copy: compared as they read today
        and link_mentions_in_instructions(original.instructions, original.circle_id)
        == link_mentions_in_instructions(proposal.instructions, proposal.circle_id)
    )
    # Who is affected, before roles are removed or moved away
    before = list(members(proposal.circle).values_list("pk", flat=True))
    # The names of what it changes as of now, not of when it was drafted:
    # renamed meanwhile, the proposal and its mail would name what nobody
    # knows anymore (decided 2026-11-29)
    proposal.names = {**proposal.names, **names_for(proposal.instructions)}
    applier = Applier(proposal)
    applier.apply(proposal.instructions)
    # Who knew the proposals following the roles moved out, before their
    # circles turn back into roles (finish())
    knew = {
        pk: list(mails.recipients(circle).values_list("pk", flat=True))
        for pk in applier.moved_from
        if (circle := Role.objects.filter(pk=pk).first())
    }
    applier.finish()
    replace_keys(proposal, applier.created)
    if applier.repointed:
        # Like its texts
        proposal.instructions = [
            {
                **instruction,
                "value": MENTION.sub(
                    lambda match: (
                        f"@[{new.name}](role:{new.pk})"
                        if (new := applier.repointed.get(int(match[2])))
                        else match[0]
                    ),
                    instruction["value"],
                ),
            }
            if isinstance(instruction.get("value"), str)
            else instruction
            for instruction in proposal.instructions
        ]
    # Like the texts (Applier.link_mentions()): the adopted proposal shows
    # what was adopted
    proposal.instructions = link_mentions_in_instructions(
        proposal.instructions, proposal.circle_id
    )
    for role in applier.made_circles:
        # After its own instructions if the proposal adds it: one addition,
        # a circle (describe())
        position = 0
        if {"op": "add", "path": f"/roles/{role.pk}"} in proposal.instructions:
            position = 1 + max(
                index
                for index, instruction in enumerate(proposal.instructions)
                if instruction["op"] != "move"
                and subject_of(instruction["path"]) == f"roles/{role.pk}"
            )
        proposal.instructions.insert(
            position, {"op": "add", "path": f"/roles/{role.pk}/supporting_circle"}
        )
        proposal.names[f"roles/{role.pk}"] = role.name
    for circle in applier.reverted:
        # Recorded, so that the proposal's diff and the history show it
        step = {"op": "remove", "path": f"/roles/{circle.pk}/supporting_circle"}
        if step not in proposal.instructions:  # Unless done on purpose
            proposal.instructions.append(step)
        proposal.names[f"roles/{circle.pk}"] = circle.name
    record_archived_policies(proposal, applier)
    transition(
        proposal,
        Proposal.ADOPTED,
        from_=OPEN,
        instructions=proposal.instructions,
        names=proposal.names,
        meeting=proposal.meeting,
    )
    # The circles turning back when their meeting ends, for
    # revert_after_meeting()
    # Also the roles becoming circles and the circles turning back on their
    # own: their pages and history list the proposal
    proposal.roles.add(
        *applier.roles, *applier.deferred, *applier.converted, *applier.reverted
    )
    proposal.reverting_circles.add(*applier.deferred)
    proposal.policies.add(*applier.policies)
    # For the mails (assignments started today are deleted)
    proposal.ended_role_leads.add(*applier.ended_users)
    from governance.proposals.process import follow_moves, recheck_conflicts

    # Before closing the circles: proposals about their last roles moved
    # out follow them, only the others are withdrawn with the circle
    follow_moves(applier.moved_from, proposal, knew)
    close_circles([*applier.removed, *applier.reverted], proposal)
    update_changes(since=timezone.localdate())
    if unchanged:
        from governance.proposals.process import close_original

        close_original(original, proposal)
    elif original is not None and proposal.meeting_id is not None:
        # Amended: the original goes back to its proposer
        from governance.proposals.process import return_original

        return_original(original, proposal)
    recheck_conflicts(proposal)
    if not (proposal.meeting and proposal.meeting.is_running):
        # The meeting mails its outputs together when it ends
        transaction.on_commit(partial(mails.proposal_adopted, proposal, before))
    return proposal


def record_archived_policies(proposal, applier):
    """The policies archived with the domains, roles and circles the
    proposal removes or turns back into roles, recorded as removed: the
    proposal's page, its mail, the API and ``gov`` list them (decided
    2026-12-09)"""
    removed = {
        instruction["path"]
        for instruction in proposal.instructions
        if instruction["op"] == "remove"
    }
    for policy in Policy.objects.filter(
        pk__in=[policy.pk for policy in applier.policies],
        archived_on__isnull=False,
    ).order_by("title"):
        path = f"/policies/{policy.pk}"
        if path not in removed:
            proposal.instructions.append({"op": "remove", "path": path})
        proposal.names[f"policies/{policy.pk}"] = policy.title


def close_circles(circles, adopted):
    """Circles and roles removed, circles turned back into roles: their open
    proposals (also those for inside a role) are withdrawn, their running
    meetings end, their open tensions (also those of the meetings and of
    the proposals) go into the inbox of the circle above"""
    from governance.meetings.activity import end_meeting
    from governance.meetings.models import Meeting, Tension
    from governance.proposals.process import withdraw

    if not circles:
        return
    proposals = Proposal.objects.filter(circle__in=circles).exclude(
        status__in=[Proposal.ADOPTED, Proposal.WITHDRAWN]
    )
    if adopted is not None:
        proposals = proposals.exclude(pk=adopted.pk)
    withdrawn = [
        proposal
        for proposal in proposals.select_related("circle", "proposer")
        # Copies first: withdrawn with the circle, not as copies of their
        # original withdrawn before them (withdraw_copies())
        .order_by(F("copied_from").asc(nulls_last=True), "pk")
        # Not one adopted or withdrawn by another request meanwhile
        if withdraw(proposal, with_circle=True)
    ]
    for proposal in withdrawn:
        # Their proposers learn why
        transaction.on_commit(partial(mails.proposal_withdrawn, proposal, adopted))
    # Tensions drafted into them go up with the open ones
    Tension.objects.filter(proposal__in=withdrawn).update(proposal=None)
    for meeting in Meeting.objects.filter(circle__in=circles).running():
        end_meeting(meeting, closed_by=adopted)
    closed = {circle.pk for circle in circles}
    for circle in circles:
        tensions = Tension.objects.open().filter(circle=circle)
        if not tensions.exists():
            continue
        # The first circle above still there, also when the proposal
        # removes several levels
        above = circle.circle
        while above and (
            above.archived_on or not above.is_circle or above.pk in closed
        ):
            above = above.circle
        if above:
            tensions.update(circle=above)


def consequences(proposal):
    """What adopting the proposal does automatically: the circles turning
    back into roles because they lose their last roles (``reverting``), the
    Circle Reps resigning because they'd lead their circle (``reps``), the
    policies archived with the domains and circles it removes
    (``policies``, without those of the circles turning back), the roles
    archived inside the roles and circles it removes (``roles``, also those
    added since drafting: the circle doesn't govern its sub-circles' inside,
    decided 2026-11-29)"""
    return dry_run(proposal)[1]


def dry_run(proposal):
    """``(problems(), consequences())`` in one try, for the pages updated
    every few seconds (the meeting's, decided 2026-12-08: the two cost
    three quarters of each update); no consequences with problems"""
    applier = Applier(proposal)
    try:
        with transaction.atomic():
            applier.apply(proposal.instructions)
            applier.finish()
            policies = archived_policies(applier)  # Before rolling back
            raise Rollback
    except ProposalError as exc:
        return exc.problems, {}
    except Rollback:
        return [], {
            "reverting": [*applier.reverted, *applier.deferred],
            "turning_back": applier.turning_back,
            "reps": applier.ended_reps,
            "policies": policies,
            "roles": sorted(
                (
                    role
                    for role in applier.removed
                    if not role.core_role and role not in applier.removed_directly
                ),
                key=lambda role: role.name.lower(),
            ),
        }


def archived_policies(applier):
    """The policies applying archived, without those of the circles turning
    back into roles (they list theirs)"""
    listed = {
        policy.pk
        for circle in [*applier.reverted, *applier.deferred]
        for policy in getattr(circle, "archived_policies", ())
    }
    return list(
        Policy.objects
        .filter(
            pk__in=[policy.pk for policy in applier.policies],
            archived_on__isnull=False,
        )
        .exclude(pk__in=listed)
        .order_by("title")
    )


def problems(proposal):
    """Conflicts and violations adopting the proposal now would find"""
    try:
        with transaction.atomic():
            Applier(proposal).apply(proposal.instructions)
            raise Rollback
    except ProposalError as exc:
        return exc.problems
    except Rollback:
        return []


OPS = {"add", "replace", "remove", "move", "test"}


def validate_format(instructions):
    """Problems with the format of instructions coming from outside"""
    if not isinstance(instructions, list):
        return [_("The instructions have to be a list.")]
    found = []
    for index, instruction in enumerate(instructions, 1):
        if (
            not isinstance(instruction, dict)
            or instruction.get("op") not in OPS
            or not isinstance(instruction.get("path"), str)
            or not instruction["path"].startswith("/")
            or not isinstance(instruction.get("from", ""), str)
        ):
            found.append(
                _("Instruction %(number)s needs an op (%(ops)s) and a path.")
                % {"number": index, "ops": ", ".join(sorted(OPS))}
            )
        elif any(
            not isinstance(instruction.get(key), str | None)
            for key in ["value", "original_value"]
        ):
            found.append(
                _("The values of instruction %(number)s have to be texts.")
                % {"number": index}
            )
        elif (
            (match := EXISTING_TEXT.fullmatch(instruction["path"]))
            # Adding an accountability or domain adds a new one, whatever
            # its key; adding to a field replaces it
            and instruction["op"]
            in ({"replace", "remove"} if match[2] else OPS - {"test"})
            and not isinstance(instruction.get("original_value"), str)
        ):
            # Else a change adopted meanwhile would be overwritten without
            # a conflict
            found.append(
                _(
                    "Instruction %(number)s changes what exists: it needs its"
                    " original_value."
                )
                % {"number": index}
            )
    return found


# Fields and texts of existing roles and policies
EXISTING_TEXT = re.compile(
    r"/roles/\d+/(name|aim|(accountabilities|domains)/\d+(/description)?)"
    r"|/policies/\d+/(title|body)"
)


def names_for(instructions):
    """The current names of the objects the instructions refer to, and the
    names of the objects they add"""
    names = {}
    models = {"roles": Role, "circles": Role, "policies": Policy}
    for instruction in instructions:
        for text in [instruction["path"], instruction.get("from", "")]:
            for kind, key in re.findall(
                r"(roles|circles|policies|accountabilities|domains)/(\d+)", text
            ):
                if f"{kind}/{key}" in names:
                    continue
                if kind in models:
                    obj = models[kind].objects.filter(pk=key).first()
                else:
                    obj = TEXTS[kind].objects.filter(pk=key).first()
                if obj is not None:
                    names[f"{kind}/{key}"] = str(obj)
        if match := re.fullmatch(
            r"/(roles|policies)/(n\d+)/(name|title)", instruction["path"]
        ):
            names[f"{match[1]}/{match[2]}"] = instruction.get("value") or ""
    return names
