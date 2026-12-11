"""Proposals: reading them, preparing drafts and publishing them, responding
to those open in one's circles

Drafts take GlassFrog's instructions (see SPEC.md), e.g. written by an LLM
from a tension; the server checks them and lists the problems."""

import click
from rich.markdown import Markdown

from gov.core import (
    cli,
    complete_circles,
    complete_my_roles,
    complete_proposals,
    complete_roles,
    console,
    echo_fields,
    echo_json,
    link,
    load,
    make_table,
    plain,
    request,
    text_or_stdin,
)


STATUSES = ["draft", "published", "in_meeting", "adopted", "withdrawn"]
# The labels of changes are in the user's language, the actions aren't
ACTIONS = {"added": "+", "removed": "-", "changed": "~", "moved": "→", "elected": "*"}


def _day(value):
    return value[:10] if value else ""


def _adopted_on(proposal):
    """The day the nightly task adopts it, like the pages (older servers
    only send the deadline)"""
    return proposal.get("adopted_on") or _day(proposal["deadline"])


def echo_proposal(proposal):
    echo_fields(
        proposal["title"],
        [
            ("ID", proposal["id"]),
            ("Circle", f"{proposal['circle']} ({proposal['circle_id']})"),
            ("Proposer", proposal["proposer"]),
            (
                "Status",
                # Its copy adopted unchanged in a meeting
                f"adopted (as #{proposal['adopted_as']})"
                if proposal.get("adopted_as")
                else proposal["status"],
            ),
            # Older servers don't say
            (
                "Meeting",
                f"{proposal['meeting_id']}"
                + (
                    ", on the agenda of a running meeting: the secretary amends it there"
                    if proposal["meeting_is_running"]
                    and proposal["status"] == "in_meeting"
                    else ""
                )
                if proposal.get("meeting_id")
                else "",
            ),
            # Older servers don't know copies
            ("Copy of", proposal.get("copied_from") or ""),
            (
                "Copies in meetings",
                ", ".join(str(pk) for pk in proposal.get("copies", [])),
            ),
            ("Published", _day(proposal["published_at"])),
            (
                "To be adopted on",
                _adopted_on(proposal) if proposal["status"] == "published" else "",
            ),
            ("Decided", _day(proposal["decided_at"])),
            # Its instructions use GlassFrog's IDs (older servers don't say)
            (
                "Adopted in GlassFrog",
                "yes, the instructions use GlassFrog's IDs"
                if proposal.get("adopted_in_glassfrog")
                else "",
            ),
            # A role's policy for its domains, outside the process
            (
                "Changed directly",
                "yes, by the role, not through the process"
                if proposal.get("is_direct")
                else "",
            ),
            ("URL", proposal["url"]),
        ],
        url=proposal["url"],
    )
    mentions = proposal.get("mentions", {})  # Older servers don't have them
    if proposal["tension"]:
        console.print("\nTension", style="bold")
        console.print(Markdown(plain(proposal["tension"], mentions)))
    if proposal["changes"]:
        console.print("\nChanges", style="bold")
        for change in proposal["changes"]:
            symbol = ACTIONS.get(change["action"], "·")
            console.print(
                f"{symbol} {change['label']}: {change['subject']}".rstrip(": ")
            )
            if change["old"]:
                console.print(f"    - {plain(change['old'], mentions)}", style="red")
            if change["new"]:
                console.print(f"    + {plain(change['new'], mentions)}", style="green")
            for label, text in change["details"]:
                console.print(f"    {label}: {text}")
    if responses := proposal.get("responses"):
        console.print("\nResponses", style="bold")
        # How many requested a meeting isn't shown: nobody relies on others'
        console.print(f"no objection: {responses['consents']} of {responses['others']}")
        for response in responses["entries"]:
            console.print(
                f"\n{response['user']} ({response['label']},"
                f" {_day(response['created_at'])})",
                style="bold",
            )
            if response["text"]:
                console.print(
                    Markdown(plain(response["text"], proposal.get("mentions", {})))
                )
    if proposal["problems"]:
        console.print("\nProblems", style="bold yellow")
        for problem in proposal["problems"]:
            console.print(f"- {problem}", style="yellow")


@cli.group(invoke_without_command=True)
@click.option(
    "--circle", type=int, help="ID of the circle.", shell_complete=complete_circles
)
@click.option(
    "--role",
    type=int,
    help="ID of a role: the proposals changing it, also its direct changes.",
    shell_complete=complete_roles,
)
@click.option("--status", type=click.Choice(STATUSES))
@click.option("--json", "as_json", is_flag=True)
@click.pass_context
def proposals(ctx, circle, role, status, as_json):
    """Proposals; without a command the newest 100, without others' drafts"""
    if ctx.invoked_subcommand is not None:
        return
    params = {"circle_id": circle, "role_id": role, "status": status}
    data = request("GET", "proposals/", params={k: v for k, v in params.items() if v})
    if as_json:
        echo_json(data)
        return
    if not data:
        console.print("No proposals.")
        return
    table = make_table("ID>", "Proposal…", "Circle", "Proposer", "Status")
    for proposal in data:
        table.add_row(
            link(proposal["id"], proposal["url"]),
            link(proposal["title"], proposal["url"]),
            proposal["circle"],
            proposal["proposer"] or "",
            (
                "changed directly"
                if proposal.get("is_direct")
                else "adopted"
                if proposal.get("adopted_as")
                else proposal["status"]
            )
            + (" (copy)" if proposal.get("copied_from") else ""),
        )
    console.print(table)


@proposals.command("show")
@click.argument("id", type=int, shell_complete=complete_proposals)
@click.option("--json", "as_json", is_flag=True)
def show(id, as_json):
    """A proposal with its tension and changes (and its problems if it's
    your draft)"""
    proposal = request("GET", f"proposals/{id}/")
    echo_json(proposal) if as_json else echo_proposal(proposal)


def _instructions(path):
    """Instructions from a YAML or JSON file (- for stdin): a list, or a
    mapping with them in ``instructions``"""
    data = load(click.open_file(path))
    if isinstance(data, dict):
        data = data.get("instructions")
    if not isinstance(data, list):
        raise click.BadParameter(
            "expected a list of instructions", param_hint="--instructions"
        )
    return data


@proposals.command("create")
@click.option(
    "--circle",
    type=int,
    required=True,
    help="ID of the circle.",
    shell_complete=complete_circles,
)
@click.option(
    "--role",
    type=int,
    required=True,
    help="ID of your role with the tension, see `gov me`.",
    shell_complete=complete_my_roles,
)
@click.option("--tension", required=True, help="The tension, Markdown; - for stdin.")
@click.option(
    "--instructions",
    type=click.Path(allow_dash=True),
    help="YAML or JSON file with the instructions; - for stdin.",
)
@click.option(
    "--from-tension",
    type=int,
    help="ID of your tension in the circle's inbox the draft comes from"
    " (it leaves the inbox), see `gov tensions list`.",
)
@click.option("--json", "as_json", is_flag=True)
def create(circle, role, tension, instructions, from_tension, as_json):
    """Create a draft (its changes may follow with update)"""
    proposal = request(
        "POST",
        "proposals/",
        json={
            "circle_id": circle,
            "role_id": role,
            "tension": text_or_stdin(tension),
            "instructions": _instructions(instructions) if instructions else [],
            "tension_id": from_tension,
        },
    )
    echo_json(proposal) if as_json else echo_proposal(proposal)


@proposals.command("update")
@click.argument("id", type=int, shell_complete=complete_proposals)
@click.option(
    "--role",
    type=int,
    help="ID of your role in the circle with the tension, see `gov me`.",
    shell_complete=complete_my_roles,
)
@click.option("--tension", help="The tension, Markdown; - for stdin.")
@click.option(
    "--instructions",
    type=click.Path(allow_dash=True),
    help="YAML or JSON file with the instructions, replacing the draft's; - for stdin.",
)
@click.option("--json", "as_json", is_flag=True)
def update(id, role, tension, instructions, as_json):
    """Change your draft's role, tension or instructions"""
    data = {}
    if role is not None:
        data["role_id"] = role
    if tension is not None:
        data["tension"] = text_or_stdin(tension)
    if instructions:
        data["instructions"] = _instructions(instructions)
    if not data:
        raise click.UsageError(
            "Nothing to change, use --role, --tension or --instructions."
        )
    proposal = request("PATCH", f"proposals/{id}/", json=data)
    echo_json(proposal) if as_json else echo_proposal(proposal)


@proposals.command("publish")
@click.argument("id", type=int, shell_complete=complete_proposals)
def publish(id):
    """Publish your draft for the async process; the circle's members get a
    mail"""
    proposal = request("POST", f"proposals/{id}/publish/")
    if proposal["status"] == "adopted":
        # Nobody else is in the circle
        console.print("Adopted:", link(proposal["url"], proposal["url"]))
    else:
        console.print("Published:", link(proposal["url"], proposal["url"]))


# The user's position on a published proposal (my_response)
POSITIONS = {"consent": "no objection", "meeting": "meeting requested"}


@proposals.command("open")
@click.option("--json", "as_json", is_flag=True)
def open_proposals(as_json):
    """Published proposals of your circles, open for your response; the
    nearest deadline first"""
    data = request("GET", "proposals/", params={"open": "true"})
    if as_json:
        echo_json(data)
        return
    if not data:
        console.print("No open proposals.")
        return
    table = make_table(
        "ID>", "Proposal…", "Circle", "Proposer", "To be adopted on", "You"
    )
    for proposal in data:
        table.add_row(
            link(proposal["id"], proposal["url"]),
            link(proposal["title"], proposal["url"]),
            proposal["circle"],
            proposal["proposer"] or "",
            _adopted_on(proposal),
            POSITIONS.get(proposal["my_response"], ""),
        )
    console.print(table)


def _respond(id, kind, text):
    # Consenting to a proposal waiting for one's request takes it back
    was = request("GET", f"proposals/{id}/")["status"] if kind == "consent" else None
    proposal = request(
        "POST", f"proposals/{id}/responses/", json={"kind": kind, "text": text}
    )
    url = link(proposal["url"], proposal["url"])
    status = proposal["status"]
    if was == "in_meeting" and status == "published":
        on = _adopted_on(proposal)
        console.print(
            "No meeting needed anymore, it's async again"
            + (f", to be adopted on {on}:" if on else ":"),
            url,
        )
    elif status == "adopted":
        console.print("Everybody consented, the proposal is adopted:", url)
    elif kind == "meeting":
        console.print("The proposal goes to the next governance meeting:", url)
    elif kind == "consent" and status == "in_meeting":
        # Taken back, others requested one too
        console.print("Others requested a meeting too, it still waits:", url)
    elif kind == "consent" and status == "draft":
        # Taken back, but a change adopted meanwhile conflicts with it
        console.print("It conflicts now and is its proposer's draft again:", url)
    else:
        console.print("Responded:", url)


@proposals.command("consent")
@click.argument("id", type=int, shell_complete=complete_proposals)
def consent(id):
    """No objection to the published proposal; adopted when everybody else
    consented. Also takes back one's request for a meeting while the
    proposal isn't on an agenda yet: it's async again"""
    _respond(id, "consent", "")


@proposals.command("request-meeting")
@click.argument("id", type=int, shell_complete=complete_proposals)
@click.option("--concern", default="", help="The concern to discuss; - for stdin.")
def request_meeting(id, concern):
    """Discuss the published proposal in the next governance meeting instead
    of adopting it async. Also when a meeting was requested already (until
    it's on an agenda): requests can be taken back, only your own is sure
    to remain, and the meeting hears your concern"""
    _respond(id, "meeting", text_or_stdin(concern) if concern else "")


@proposals.command("comment")
@click.argument("id", type=int, shell_complete=complete_proposals)
@click.argument("text")
def comment(id, text):
    """A question or comment on a published proposal (or one waiting for a
    meeting), for its proposer; - for stdin"""
    _respond(id, "comment", text_or_stdin(text))
