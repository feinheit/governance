"""Mentions of roles in texts: ``@[Name](role:123)``

Texts mention roles by their ID so that renaming a role updates them; they
are rendered as links with the current name (the GlassFrog import converted
GlassFrog's plain text mentions). Texts written without picking the role
from the autocomplete (``mentions.js``) mention it as "@Name": saving them
turns these into mentions (``link_mentions()``).
"""

import re
from collections import defaultdict

from django.urls import reverse
from django.utils.translation import gettext


MENTION = re.compile(r"@\[([^\]]*)\]\(role:(\d+)\)")
# An "@" which may start a role's name: not in an email address or a word,
# not a mention or a link's text already
PLAIN = re.compile(r"(?<![\w@\[])@(?!\[)")
# Where an "@" isn't a mention: code, links (also their text) and URLs
VERBATIM = re.compile(r"(`+).*?\1|\[[^\]]*\]\([^)]*\)|<[^>\s]+>|\w+://\S+", re.DOTALL)


def link_mentions(text, circle_id=None, preferred=()):
    """``@Name`` as ``@[Name](role:ID)`` where exactly one active role has
    the name, or else exactly one of the ``preferred`` roles (an ad hoc
    tactical meeting's invited roles), or else exactly one of the circle's
    roles (ignoring case, the longest name wins: "@Facilitator" is the
    circle's, other circles have one too)"""
    from governance.roles.models import Role

    if not text or not PLAIN.search(text):
        return text
    candidates = defaultdict(list)
    for pk, name, circle in Role.objects.active().values_list("pk", "name", "circle"):
        if key := name.strip().casefold():
            candidates[key].append((pk, name.strip(), circle))
    names = []
    for key, roles in candidates.items():
        found = roles
        if len(found) > 1:
            found = [role for role in roles if role[0] in preferred]
        if len(found) != 1:
            found = [role for role in roles if circle_id and role[2] == circle_id]
        # Ambiguous names match too, and stay plain: "@Marketing Lead" isn't
        # "@Marketing" followed by "Lead"
        names.append((key, len(roles[0][1]), found[0][:2] if len(found) == 1 else None))
    names.sort(key=lambda item: -len(item[0]))

    verbatim = [match.span() for match in VERBATIM.finditer(text)]
    result, position = [], 0
    for match in PLAIN.finditer(text):
        start = match.end()
        if start < position or any(a < start <= b for a, b in verbatim):
            continue
        for key, length, role in names:
            end = start + length
            if text[start:end].casefold() == key and not (
                end < len(text) and (text[end].isalnum() or text[end] == "_")
            ):
                if role:
                    pk, name = role
                    result.append(
                        f"{text[position : match.start()]}@[{name}](role:{pk})"
                    )
                    position = end
                break
    return "".join(result) + text[position:]


def _names(ids, *, archived=True):
    """The roles' current names by ID, "(archived)" after those of archived
    roles: readers would land on them without noticing, a new role may have
    the name by now (decided 2026-12-17)"""
    from governance.roles.models import Role

    return {
        pk: f"{name} ({gettext('archived')})" if archived and archived_on else name
        for pk, name, archived_on in Role.objects.filter(pk__in=ids).values_list(
            "pk", "name", "archived_on"
        )
    }


def plain_mentions(text, *, archived=True):
    """The mentions as "@" and the roles' current names, e.g. for titles and
    the subjects of mails (``archived``: "(archived)" after archived roles'
    names)"""
    ids = {int(match[2]) for match in MENTION.finditer(text)}
    if not ids:
        return text
    names = _names(ids, archived=archived)
    return MENTION.sub(lambda match: f"@{names.get(int(match[2]), match[1])}", text)


def mentioned_names(*texts):
    """The current names of the roles the texts mention, by ID (strings,
    like keys in JSON): the API's texts keep their mentions, clients show
    them as "@" and the name"""
    ids = {int(match[2]) for text in texts for match in MENTION.finditer(text)}
    return {str(pk): name for pk, name in _names(ids).items()} if ids else {}


# The title marking links to archived roles, which the ``markdown`` filter
# turns into a badge after the link
ARCHIVED_TITLE = "archived"


def render_mentions(text):
    """Markdown links with the roles' current names, those to archived roles
    with the title ``ARCHIVED_TITLE``"""
    from governance.roles.models import Role

    ids = {int(match[2]) for match in MENTION.finditer(text)}
    if not ids:
        return text
    roles = Role.objects.in_bulk(ids)

    def link(match):
        role = roles.get(int(match[2]))
        if role is None:
            return f"@{match[1]}"
        url = reverse("role", kwargs={"pk": role.pk})
        if role.archived_on:
            return f'[@{role.name}]({url} "{ARCHIVED_TITLE}")'
        return f"[@{role.name}]({url})"

    return MENTION.sub(link, text)


def link_mentions_of(instance, fields, kwargs, circle_id, preferred=()):
    """``link_mentions()`` in the instance's fields which ``save()`` writes"""
    update_fields = kwargs.get("update_fields")
    for field in fields:
        if update_fields is None or field in update_fields:
            text = link_mentions(getattr(instance, field), circle_id, preferred)
            setattr(instance, field, text)


# Texts of proposals' instructions, not names and titles
TEXT_PATH = re.compile(
    r".*/(?:aim|description|body|(?:accountabilities|domains)/[^/]+)"
)


def link_mentions_in_instructions(instructions, circle_id):
    return [
        {**instruction, "value": link_mentions(instruction["value"], circle_id)}
        if isinstance(instruction.get("value"), str)
        and TEXT_PATH.fullmatch(instruction["path"])
        else instruction
        for instruction in instructions
    ]
