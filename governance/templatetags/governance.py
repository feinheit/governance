import datetime as dt
import html
import re

from django import template
from django.utils import formats
from django.utils.html import format_html, strip_tags
from django.utils.safestring import mark_safe
from django.utils.translation import gettext
from markdown_it import MarkdownIt

from governance.roles.mentions import ARCHIVED_TITLE, render_mentions


register = template.Library()

# Light Markdown like GlassFrog: no HTML, links are made clickable
_markdown = MarkdownIt("commonmark", {"html": False, "linkify": True, "breaks": True})
_markdown.enable(["linkify", "strikethrough"])


# Mentions of archived roles (``render_mentions()``)
_ARCHIVED_MENTION = re.compile(rf'(<a href="[^"]*") title="{ARCHIVED_TITLE}">(.*?)</a>')


def _render(text, archived):
    """The Markdown text as HTML, ``archived`` after mentions of archived
    roles"""
    return _ARCHIVED_MENTION.sub(
        lambda match: f"{match[1]}>{match[2]}</a> {archived}",
        _markdown.render(render_mentions(str(text or ""))),
    )


@register.filter
def markdown(text):
    return mark_safe(
        _render(
            text,
            format_html(
                '<span class="badge wb-tone-neutral">{}</span>', gettext("archived")
            ),
        )
    )


@register.filter(name="diff")
def diff_filter(old, new):
    """The changed Markdown text with the words removed and added marked"""
    from governance.diff import diff

    return diff(old, new)


@register.filter
def plain(text):
    """The text without Markdown and mention syntax, e.g. for snippets: not
    escaped, templates escape it (text mails don't)"""
    return " ".join(
        html.unescape(strip_tags(_render(text, f"({gettext('archived')})"))).split()
    )


@register.filter
def visible_to(proposal, user):
    """Whether ``user`` may open the proposal, e.g. a draft only its
    proposer"""
    return proposal.is_visible_to(user)


@register.filter
def change_action(change):
    """What a change of a proposal does, in a word after its label
    (``describe()``), with the space before it; nothing when the label says
    it ("Turned into a circle")"""
    if change.field == "supporting_circle":
        return ""
    return " " + {
        "added": gettext("added"),
        "removed": gettext("removed"),
        "moved": gettext("moved"),
        "elected": gettext("elected"),
    }.get(change.action, gettext("changed"))


# Mails: no stylesheet, links leading to the app (governance/notifications)
MAIL_STYLES = {
    'class="wb-diff-del"': (
        'style="background: #fde2e1; color: #a1271b; text-decoration: line-through"'
    ),
    'class="wb-diff-ins"': (
        'style="background: #dcf3e4; color: #146c43; text-decoration: none"'
    ),
    'class="badge wb-tone-neutral"': (
        'style="background: #eceef2; color: #4a525c; border-radius: 4px;'
        ' padding: 1px 5px; font-size: 12px"'
    ),
}
# Markdown's blocks the size of the mail's text, close together
MAIL_BLOCKS = {
    **{
        f"<h{level}>": f'<h{level} style="font-size: 15px; margin: 12px 0 4px">'
        for level in range(1, 7)
    },
    "<p>": '<p style="margin: 0 0 8px">',
    "<ul>": '<ul style="margin: 0 0 8px; padding-left: 20px">',
    "<ol>": '<ol style="margin: 0 0 8px; padding-left: 20px">',
}


# Markdown's images, escaped by markdown-it
MAIL_IMAGE = re.compile(r'<img src="([^"]*)" alt="([^"]*)"[^>]*>')


def for_mail(html):
    """HTML of the app for mails: absolute links, inline styles, images
    as links to them (nothing loads by itself, decided 2026-12-03)"""
    from django.conf import settings

    html = MAIL_IMAGE.sub(
        lambda match: f'<a href="{match[1]}">{match[2] or match[1]}</a>', str(html)
    )
    html = html.replace('href="/', f'href="{settings.BASE_URL}/')
    for attribute, style in (MAIL_STYLES | MAIL_BLOCKS).items():
        html = html.replace(attribute, style)
    return mark_safe(html)


@register.filter
def mail_markdown(text):
    """``markdown`` for mails"""
    return for_mail(markdown(text))


@register.filter
def mail_diff(old, new):
    """``diff`` for mails"""
    return for_mail(diff_filter(old, new))


@register.filter
def quote(text):
    """The Markdown text as a block quote, e.g. in the export: its headings
    stay inside it"""
    return "\n".join(
        f"> {line}" if line.strip() else ">"
        for line in str(text or "").strip().splitlines()
    )


@register.filter(name="plain_mentions")
def plain_mentions_filter(text):
    """The mentions as "@" and the roles' current names, keeping the lines,
    e.g. for plain text mails"""
    from governance.roles.mentions import plain_mentions

    return plain_mentions(str(text or ""))


@register.filter(name="by_frequency")
def by_frequency_filter(items):
    """Checklist items or metrics grouped by their frequency"""
    from governance.roles.models import by_frequency

    return by_frequency(items)


@register.simple_tag
def icon(name):
    """A Bootstrap Icon (frontend/styles/icons.css lists those in use),
    hidden from screen readers: the button's label or title says it"""
    return format_html('<i class="bi bi-{}" aria-hidden="true"></i>', name)


@register.filter
def elevated(right):
    """Why somebody may do what the constitution leaves to others, a right
    of roles.permissions: as admin, or as Secretary standing in for the
    Circle Leads; empty otherwise"""
    from governance.roles.permissions import AS_ADMIN, AS_SECRETARY

    if right == AS_ADMIN:
        return gettext("As admin")
    if right == AS_SECRETARY:
        return gettext("As Secretary, standing in for the Circle Leads")
    return ""


@register.simple_tag
def button_class(right, style="btn-quiet", size="btn-sm", title=""):
    """The attributes of a button needing ``right``: marked (btn-elevated,
    with the reason in its title) when the right is elevated(), else in
    ``style``, e.g. btn-destructive; ``title``, e.g. of icon-only buttons"""
    if reason := elevated(right):
        title = f"{title} – {reason}" if title else reason
        style = "btn-elevated"
    if title:
        return format_html('class="btn {} {}" title="{}"', size, style, title)
    return format_html('class="btn {} {}"', size, style)


# The colors of badges (main.css): states of proposals, kinds of responses,
# actions of changes (proposals/describe.py) and of history.Change;
# removing isn't bad (it may be a good cleanup), only objections are red
TONES = {
    "draft": "neutral",
    "published": "warning",
    "in_meeting": "info",
    "adopted": "success",
    "withdrawn": "neutral",
    "consent": "success",
    "objection": "danger",
    # Can't be adopted like this, like an objection (Proposal.conflicting)
    "conflicting": "danger",
    "meeting": "warning",
    "comment": "info",
    "added": "success",
    "assigned": "success",
    "removed": "neutral",
    "unassigned": "neutral",
    "reelected": "core",
    "elected": "core",
    # Meetings, and the special kinds of proposals
    "governance": "core",
    "tactical": "info",
    # Not a circle's: very different, an outline (main.css)
    "ad-hoc": "ad-hoc",
}


@register.filter
def tone(value):
    """The badge's class for a state or kind: ``badge {{ x.status|tone }}``"""
    return f"wb-tone-{TONES.get(str(value), 'info')}"


@register.filter(expects_localtime=True)
def timestamp(value, arg="SHORT_DATE_FORMAT"):
    """A moment shown as its day (or ``arg``), with the exact time when
    hovering it; days (no moment) only formatted"""
    if not value:
        return ""
    shown = formats.date_format(value, arg)
    if not isinstance(value, dt.datetime):
        return shown
    return format_html(
        '<time datetime="{}" title="{}">{}</time>',
        value.isoformat(),
        formats.date_format(value, "DATETIME_FORMAT"),
        shown,
    )
