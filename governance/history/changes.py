"""Differences between the structures of two days, see ``history.audit``"""

from collections import Counter

from governance.roles.mentions import MENTION


def _key(text):
    """The text without the IDs of the roles it mentions"""
    return MENTION.sub(r"@[\1]", text or "")


def same(a, b):
    """Texts compare without the IDs of the roles they mention: a moved
    role's "@Facilitator" now mentions its new circle's (decided
    2026-11-29), its text didn't change"""
    return _key(a) == _key(b)


def _texts(texts):
    """Known texts by ``_key()`` with their texts, and the number of texts
    which weren't recorded"""
    known = Counter(_key(text) for text in texts if text is not None)
    originals = {_key(text): text for text in texts if text is not None}
    return known, originals, sum(1 for text in texts if text is None)


def diff_roles(old, new):
    """Yields ``(role, subject, action, old, new)`` for the differences of two
    snapshots, see ``Change``"""
    old_roles, new_roles = old.get("roles", {}), new.get("roles", {})
    for pk in new_roles.keys() - old_roles.keys():
        yield int(pk), "", "added", "", new_roles[pk]["name"]
        # Who got it that day (those of a removed role lose it with it,
        # decided 2026-12-04)
        for user in {x["user"] for x in new_roles[pk]["assignments"]}:
            yield int(pk), "", "assigned", "", user
    for pk in old_roles.keys() - new_roles.keys():
        yield int(pk), "", "removed", old_roles[pk]["name"], ""
    for pk in new_roles.keys() & old_roles.keys():
        a, b = old_roles[pk], new_roles[pk]
        for field in ["name", "purpose", "strategy"]:
            if not same(a.get(field), b.get(field)):
                yield int(pk), "", field, a.get(field) or "", b.get(field) or ""
        if a["circle"] != b["circle"]:
            yield int(pk), "", "moved", a["circle"], b["circle"]
        if a["is_circle"] != b["is_circle"]:
            yield int(pk), "", "circle" if b["is_circle"] else "role", "", ""
        for field in ["accountabilities", "domains"]:
            (a_known, a_texts, a_unknown), (b_known, b_texts, b_unknown) = (
                _texts(a[field]),
                _texts(b[field]),
            )
            for key in (a_known - b_known).elements():
                yield int(pk), field, "removed", a_texts[key], ""
            for key in (b_known - a_known).elements():
                yield int(pk), field, "added", "", b_texts[key]
            if a_unknown != b_unknown or (
                (a_unknown or b_unknown) and len(a[field]) != len(b[field])
            ):
                yield int(pk), field, "unrecorded", a_unknown, b_unknown
        a_users = {x["user"] for x in a["assignments"]}
        b_users = {x["user"] for x in b["assignments"]}
        for user in b_users - a_users:
            yield int(pk), "", "assigned", "", user
        for user in a_users - b_users:
            yield int(pk), "", "unassigned", user, ""


def diff_policies(old, new):
    """Yields ``(policy, role, action, old, new)``"""
    old_policies, new_policies = old.get("policies", {}), new.get("policies", {})
    for pk in new_policies.keys() - old_policies.keys():
        yield int(pk), new_policies[pk]["role"], "added", "", new_policies[pk]["title"]
    for pk in old_policies.keys() - new_policies.keys():
        yield (
            int(pk),
            old_policies[pk]["role"],
            "removed",
            old_policies[pk]["title"],
            "",
        )
    for pk in new_policies.keys() & old_policies.keys():
        a, b = old_policies[pk], new_policies[pk]
        for field in ["title", "body"]:
            if not same(a[field], b[field]):
                yield int(pk), b["role"], field, a[field], b[field]
        if a["role"] != b["role"]:
            yield int(pk), b["role"], "moved", a["role"], b["role"]
        elif a.get("domain") and b.get("domain") and a["domain"] != b["domain"]:
            # Another domain, not a domain renamed (days of GlassFrog
            # without the domain's ID in the app don't count)
            yield int(pk), b["role"], "domain", a["domain_text"], b["domain_text"]


def diff_items(old, new):
    """Yields ``(role, subject, action, old, new)`` for links, notes, metrics
    and checklist items added, changed and removed"""
    old_items, new_items = old.get("items", {}), new.get("items", {})
    for key in new_items.keys() - old_items.keys():
        item = new_items[key]
        yield item["role"], item["kind"], "added", "", item["text"]
    for key in old_items.keys() - new_items.keys():
        item = old_items[key]
        yield item["role"], item["kind"], "removed", item["text"], ""
    for key in new_items.keys() & old_items.keys():
        a, b = old_items[key], new_items[key]
        if not same(a["text"], b["text"]):
            yield b["role"], b["kind"], "changed", a["text"], b["text"]
        # Reported by another role or the whole circle (not recorded before
        # there were whole circles)
        whole = {a.get("whole_circle"), b.get("whole_circle")} - {None}
        if a["role"] != b["role"] or len(whole) > 1:
            yield (
                b["role"],
                b["kind"],
                "moved",
                {"role": a["role"], "whole_circle": a.get("whole_circle", False)},
                {
                    "role": b["role"],
                    "whole_circle": b.get("whole_circle", False),
                    "text": b["text"],
                },
            )
