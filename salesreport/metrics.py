"""The numbers behind the 8:30 sales meeting.

Pure functions over records shaped the way HighLevel API v2 returns them. Nothing here reads a
clock or the network: the report time is passed in, so a test can pin any morning.

The definitions live in this file and in README.md, because a "leads contacted" figure means
nothing until someone says what counted.
"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import re

UTC = timezone.utc
CALL_TYPE = "TYPE_CALL"
# HighLevel writes its own timeline entries ("Opportunity created") into a conversation as outbound
# messages. They are not a salesperson touching anyone.
ACTIVITY_PREFIX = "TYPE_ACTIVITY"


@dataclass(frozen=True)
class Rules:
    quote_stage: str = "Quote sent"
    kw_field: str = ""
    kwh_field: str = ""
    extras_field: str = ""
    lost_reason_field: str = ""
    quote_date_field: str = ""
    quote_follow_up_days: int = 3
    stale_days: int = 14
    reactivate_after_days: int = 60
    targets: dict = field(default_factory=dict)
    commission_percent: dict = field(default_factory=dict)
    holidays: tuple = ()


def parse_time(value):
    """An ISO string or epoch milliseconds, as HighLevel sends both. None stays None."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, UTC)
    text = str(value).replace("Z", "+00:00")
    when = datetime.fromisoformat(text)
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def previous_business_day(day, holidays=()):
    day -= timedelta(days=1)
    while day.weekday() >= 5 or day.isoformat() in holidays:
        day -= timedelta(days=1)
    return day


def business_days(start, end, holidays=()):
    """Business days from start to end, both included."""
    count, day = 0, start
    while day <= end:
        if day.weekday() < 5 and day.isoformat() not in holidays:
            count += 1
        day += timedelta(days=1)
    return count


def custom_value(record, field_id):
    for item in record.get("customFields") or []:
        if field_id and item.get("id") == field_id:
            for key in ("fieldValue", "fieldValueString", "fieldValueNumber", "fieldValueDate", "value"):
                if item.get(key) not in (None, ""):
                    return item[key]
    return None


def number(value):
    """A CRM number typed by a person. None when it is missing or not a number, never a silent 0."""
    if value is None:
        return None
    try:
        found = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None
    return found if found.is_finite() and found >= 0 else None


def is_human_touch(message):
    return (message.get("direction") == "outbound"
            and not str(message.get("messageType", "")).startswith(ACTIVITY_PREFIX)
            and message.get("status") != "failed")


def phone_key(value):
    digits = re.sub(r"\D", "", value or "")
    return digits[-9:] if len(digits) >= 9 else ""


def duplicate_groups(contacts):
    """Contacts that share a phone number or an email, joined transitively."""
    parent = {c["id"]: c["id"] for c in contacts}

    def root(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    seen = {}
    for c in contacts:
        keys = []
        if phone_key(c.get("phone")):
            keys.append("p:" + phone_key(c.get("phone")))
        if (c.get("email") or "").strip():
            keys.append("e:" + c["email"].strip().lower())
        for key in keys:
            if key in seen:
                parent[root(c["id"])] = root(seen[key])
            else:
                seen[key] = c["id"]
    groups = {}
    for c in contacts:
        groups.setdefault(root(c["id"]), []).append(c)
    return [g for g in groups.values() if len(g) > 1]


def contact_name(contact):
    name = " ".join(x for x in (contact.get("firstNameRaw") or contact.get("firstName"),
                                contact.get("lastNameRaw") or contact.get("lastName")) if x)
    return name or contact.get("contactName") or contact.get("email") or contact.get("id")


def build(data, rules, now):
    """data: users, pipelines, opportunities, contacts, tasks, messages (flat lists).
    now: the aware datetime of the report, in the business's own time zone."""
    zone = now.tzinfo
    today = now.date()
    day = previous_business_day(today, rules.holidays)
    month_start = day.replace(day=1)

    def local_day(value):
        when = parse_time(value)
        return when.astimezone(zone).date() if when else None

    def within(value, first, last):
        d = local_day(value)
        return d is not None and first <= d <= last

    def since_last_meeting(value):
        # Weekend and holiday activity belongs to the next morning's meeting, not to nobody.
        d = local_day(value)
        return d is not None and day <= d < today

    stage_names = {s["id"]: s["name"] for p in data["pipelines"] for s in p.get("stages", [])}
    users = {u["id"]: (u.get("name") or u.get("email") or u["id"]) for u in data["users"] if not u.get("deleted")}
    contacts = {c["id"]: c for c in data["contacts"]}
    opportunities = data["opportunities"]
    open_by_contact = {}
    for o in opportunities:
        if o.get("status") == "open":
            open_by_contact.setdefault(o.get("contactId"), o)

    def owner(contact_id=None, assigned=None):
        uid = assigned or (contacts.get(contact_id) or {}).get("assignedTo")
        if not uid and contact_id in open_by_contact:
            uid = open_by_contact[contact_id].get("assignedTo")
        return uid if uid in users else None

    touches = {}
    for m in data["messages"]:
        if is_human_touch(m):
            when = parse_time(m.get("dateAdded"))
            if when and when <= now:
                touches.setdefault(m.get("contactId"), []).append((when, m))
    for items in touches.values():
        items.sort(key=lambda pair: pair[0])

    rows = {uid: Counter() for uid in users}
    money = {uid: Counter() for uid in users}
    lists = {name: [] for name in ("unassigned", "uncontacted", "overdue", "quotes_not_followed",
                                   "stale", "duplicates", "incomplete", "reactivate", "lost")}

    def add(uid, key, amount=1):
        if uid:
            rows[uid][key] += amount

    closed_contacts = {o.get("contactId") for o in opportunities if o.get("status") != "open"}

    for cid, c in contacts.items():
        uid = owner(cid)
        created = parse_time(c.get("dateAdded"))
        first_touch = touches.get(cid, [None])[0]
        is_lead = (c.get("type") or "lead") == "lead"
        if is_lead and since_last_meeting(c.get("dateAdded")):
            add(uid, "new_leads")
            if first_touch:
                add(uid, "new_contacted")
        # a deal already won or lost is not waiting for a first call, whatever the message log holds
        if is_lead and not first_touch and not c.get("dnd") and cid not in closed_contacts and created and created <= now:
            add(uid, "outstanding")
            lists["uncontacted"].append({"lead": contact_name(c), "salesperson": users.get(uid, "Nobody"),
                                         "days_waiting": (today - local_day(c.get("dateAdded"))).days,
                                         "source": c.get("source") or ""})
        if is_lead and not uid:
            lists["unassigned"].append({"lead": contact_name(c), "added": str(local_day(c.get("dateAdded"))),
                                        "source": c.get("source") or ""})
        missing = [label for label, ok in (("phone and email", c.get("phone") or c.get("email")),
                                           ("name", c.get("firstName") or c.get("lastName")),
                                           ("lead source", c.get("source"))) if not ok]
        if missing:
            lists["incomplete"].append({"record": contact_name(c), "salesperson": users.get(uid, "Nobody"),
                                        "missing": ", ".join(missing)})

    for cid, items in touches.items():
        first_at = items[0][0]
        for when, m in items:
            if not since_last_meeting(m.get("dateAdded")):
                continue
            uid = m.get("userId") if m.get("userId") in users else owner(cid)
            if m.get("messageType") == CALL_TYPE:
                add(uid, "calls")
            if when != first_at:
                add(uid, "follow_ups")

    for t in data["tasks"]:
        due = parse_time(t.get("dueDate"))
        if t.get("completed") or not due or due >= now:
            continue
        cid = t.get("contactId")
        uid = owner(cid, t.get("assignedTo"))
        add(uid, "overdue")
        lists["overdue"].append({"lead": contact_name(contacts.get(cid, {"id": cid})),
                                 "salesperson": users.get(uid, "Nobody"), "task": t.get("title") or "",
                                 "days_overdue": (today - due.astimezone(zone).date()).days})

    for o in opportunities:
        cid = o.get("contactId")
        uid = owner(cid, o.get("assignedTo"))
        lead = contact_name(contacts.get(cid, {"id": cid}))
        status = o.get("status")
        stage = stage_names.get(o.get("pipelineStageId"), "")
        value = number(o.get("monetaryValue"))
        quoted_on = custom_value(o, rules.quote_date_field)
        if quoted_on is None and stage == rules.quote_stage:
            quoted_on = o.get("lastStageChangeAt")
        if quoted_on is not None and since_last_meeting(quoted_on):
            add(uid, "quotes_sent")
        last = touches.get(cid)
        last_at = last[-1][0] if last else None

        if status == "open":
            if stage == rules.quote_stage and quoted_on is not None:
                age = (today - local_day(quoted_on)).days
                followed = last_at is not None and last_at > parse_time(quoted_on)
                if age >= rules.quote_follow_up_days and not followed:
                    add(uid, "quotes_not_followed")
                    lists["quotes_not_followed"].append({"lead": lead, "salesperson": users.get(uid, "Nobody"),
                                                         "value": value, "days_since_quote": age})
            moved = parse_time(o.get("lastStageChangeAt") or o.get("createdAt"))
            latest = max(x for x in (moved, last_at) if x) if (moved or last_at) else None
            if latest and (now - latest).days >= rules.stale_days:
                lists["stale"].append({"lead": lead, "salesperson": users.get(uid, "Nobody"), "stage": stage,
                                       "days_quiet": (now - latest).days, "value": value})

        closed_at = o.get("lastStatusChangeAt")
        if status == "won":
            kw, kwh = number(custom_value(o, rules.kw_field)), number(custom_value(o, rules.kwh_field))
            gaps = [label for label, ok in (("value", bool(value)), ("solar kW or battery kWh", kw is not None or kwh is not None))
                    if not ok]
            if gaps:
                lists["incomplete"].append({"record": "Won: " + lead, "salesperson": users.get(uid, "Nobody"),
                                            "missing": ", ".join(gaps)})
            if uid and since_last_meeting(closed_at):
                add(uid, "won")
            if uid and within(closed_at, month_start, day):
                money[uid]["won"] += 1
                money[uid]["value"] += value or 0
                money[uid]["kw"] += kw or 0
                money[uid]["kwh"] += kwh or 0
                if custom_value(o, rules.extras_field):
                    money[uid]["extras"] += 1
        elif status in ("lost", "abandoned"):
            reason = custom_value(o, rules.lost_reason_field) or "No reason recorded"
            if within(closed_at, month_start, day):
                if uid:
                    money[uid]["lost"] += 1
                lists["lost"].append({"lead": lead, "salesperson": users.get(uid, "Nobody"),
                                      "reason": str(reason), "value": value})

    for cid, c in contacts.items():
        created = parse_time(c.get("dateAdded"))
        items = touches.get(cid)
        quiet_since = items[-1][0] if items else created
        theirs = [o for o in opportunities if o.get("contactId") == cid]
        if (created and not c.get("dnd") and (now - created).days >= rules.reactivate_after_days
                and (now - quiet_since).days >= rules.reactivate_after_days
                and not any(o.get("status") == "won" for o in theirs)):
            lists["reactivate"].append({"lead": contact_name(c), "salesperson": users.get(owner(cid), "Nobody"),
                                        "phone": c.get("phone") or "", "email": c.get("email") or "",
                                        "days_quiet": (now - quiet_since).days})

    for group in duplicate_groups(list(contacts.values())):
        lists["duplicates"].append({"records": " / ".join(sorted(contact_name(c) for c in group)),
                                    "count": len(group),
                                    "salespeople": ", ".join(sorted({users.get(owner(c["id"]), "Nobody") for c in group}))})

    total_days = business_days(month_start, (month_start + timedelta(days=32)).replace(day=1) - timedelta(days=1), rules.holidays)
    gone_days = business_days(month_start, day, rules.holidays)
    people = []
    for uid, name in sorted(users.items(), key=lambda kv: kv[1]):
        r, m = rows[uid], money[uid]
        closed = m["won"] + m["lost"]
        target = number(rules.targets.get(uid))
        percent = number(rules.commission_percent.get(uid))
        row = {"salesperson": name, "new_leads": r["new_leads"], "contacted": r["new_contacted"],
               "outstanding": r["outstanding"], "calls": r["calls"], "follow_ups": r["follow_ups"],
               "overdue": r["overdue"], "quotes_sent": r["quotes_sent"], "won": r["won"],
               "conversion_percent": round(100 * m["won"] / closed) if closed else None,
               "kw_month": m["kw"], "kwh_month": m["kwh"], "won_month": m["won"], "value_month": m["value"],
               "extras_month": m["extras"],
               "target": target,
               "target_percent": round(100 * m["value"] / target) if target else None,
               "pace_percent": round(100 * gone_days / total_days),
               "commission": (Decimal(m["value"]) * percent / 100).quantize(Decimal("0.01")) if percent is not None else None,
               "quotes_not_followed": r["quotes_not_followed"]}
        people.append(row)

    return {"report_time": now, "activity_from": day, "people": people, "lists": lists,
            "problems": problems(people, lists)}


def plural(count, word, many=None):
    return f"{count} {word if count == 1 else (many or word + 's')}"


def problems(people, lists):
    """One sentence per salesperson who has something waiting, then what belongs to nobody."""
    out = []
    for p in people:
        parts = []
        if p["outstanding"]:
            parts.append(plural(p["outstanding"], "lead") + (" that hasn't" if p["outstanding"] == 1 else " that haven't") + " been contacted")
        if p["overdue"]:
            parts.append(plural(p["overdue"], "overdue follow-up"))
        if p["quotes_not_followed"]:
            parts.append(plural(p["quotes_not_followed"], "quote") + (" that hasn't" if p["quotes_not_followed"] == 1 else " that haven't") + " been followed up")
        if parts:
            sentence = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
            out.append(f"{p['salesperson']} has {sentence}.")
        if p["target_percent"] is not None and p["target_percent"] < p["pace_percent"]:
            out.append(f"{p['salesperson']} is at {p['target_percent']}% of the monthly target with {p['pace_percent']}% of the business days gone.")
    if lists["unassigned"]:
        out.append(plural(len(lists["unassigned"]), "lead") + (" has" if len(lists["unassigned"]) == 1 else " have") + " no salesperson.")
    if lists["duplicates"]:
        out.append(plural(len(lists["duplicates"]), "set") + " of duplicate contacts to merge.")
    missing_reason = sum(1 for x in lists["lost"] if x["reason"] == "No reason recorded")
    if missing_reason:
        out.append(plural(missing_reason, "lost opportunity", "lost opportunities") + " this month with no reason recorded.")
    return out


def week(data, rules, now):
    """The last five business days against the five before them."""
    zone = now.tzinfo
    days = []
    day = now.date()
    for _ in range(10):
        day = previous_business_day(day, rules.holidays)
        days.append(day)
    this_start, previous_start = days[4], days[9]
    stage_names = {s["id"]: s["name"] for p in data["pipelines"] for s in p.get("stages", [])}

    def bucket(value):
        when = parse_time(value)
        if not when:
            return None
        d = when.astimezone(zone).date()
        if this_start <= d < now.date():
            return "this"
        if previous_start <= d < this_start:
            return "previous"
        return None

    totals = {label: {"this": 0, "previous": 0} for label in ("New leads", "Calls", "Quotes sent", "Sales won")}
    for c in data["contacts"]:
        b = bucket(c.get("dateAdded"))
        if b and (c.get("type") or "lead") == "lead":
            totals["New leads"][b] += 1
    for m in data["messages"]:
        b = bucket(m.get("dateAdded"))
        if b and m.get("messageType") == CALL_TYPE and is_human_touch(m):
            totals["Calls"][b] += 1
    for o in data["opportunities"]:
        quoted = custom_value(o, rules.quote_date_field)
        if quoted is None and stage_names.get(o.get("pipelineStageId")) == rules.quote_stage:
            quoted = o.get("lastStageChangeAt")
        b = bucket(quoted)
        if b:
            totals["Quotes sent"][b] += 1
        b = bucket(o.get("lastStatusChangeAt"))
        if b and o.get("status") == "won":
            totals["Sales won"][b] += 1
    return totals
