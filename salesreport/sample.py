"""A month of made-up sales for a made-up solar company, shaped like HighLevel's answers.

Every person, address and figure is invented. The random seed is fixed, so two runs give the same
report and a test can rely on it.
"""
import random
from datetime import datetime, timedelta, timezone

PERTH = timezone(timedelta(hours=8), "AWST")
SAMPLE_NOW = datetime(2026, 11, 18, 8, 0, tzinfo=PERTH)
STAGES = ["New lead", "Contacted", "Site visit booked", "Quote sent", "Closed"]
FIELDS = {"kw": "cf_kw", "kwh": "cf_kwh", "extras": "cf_extras", "lost": "cf_lost", "quoted": "cf_quoted"}
PEOPLE = [("u1", "Salesperson A"), ("u2", "Salesperson B"), ("u3", "Salesperson C")]
FIRST = ("Ava Noah Mia Liam Isla Jack Grace Leo Ruby Oscar Chloe Henry Zoe Max Ella Finn Lucy Archie "
         "Ivy Hugo Olive Theo Sienna Louis Freya Jasper").split()
LAST = ("Brown Nguyen Wilson Taylor Singh Kelly Martin Walker White Harris Lee Ryan Young King "
        "Wright Green Baker Hall Clarke Patel Moore Scott Adams Evans").split()
SOURCES = ["Website form", "Google Ads", "Meta lead form", "Referral", "Phone call"]
LOST = ["Price", "Chose another installer", "No longer interested", "Finance declined", ""]


def stamp(when):
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def build(seed=11, now=SAMPLE_NOW):
    rng = random.Random(seed)
    data = {"users": [{"id": i, "name": n} for i, n in PEOPLE],
            "pipelines": [{"id": "p1", "name": "Solar sales", "stages": [{"id": f"s{i}", "name": n} for i, n in enumerate(STAGES)]}],
            "contacts": [], "opportunities": [], "tasks": [], "messages": []}

    def business(days_back):
        day = now - timedelta(days=days_back)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        return day.replace(hour=rng.randint(9, 15), minute=rng.randint(0, 59), second=0)

    def message(cid, when, user, kind, direction="outbound"):
        data["messages"].append({"id": f"m{len(data['messages'])}", "contactId": cid, "dateAdded": stamp(when),
                                 "direction": direction, "messageType": kind, "userId": user, "status": "completed"})

    for n in range(180):
        cid = f"c{n}"
        user = PEOPLE[rng.choices([0, 1, 2], weights=[5, 4, 3])[0]][0]
        age = 0 if n < 9 else rng.choice([rng.randint(1, 30), rng.randint(1, 45), rng.randint(70, 200)])
        created = business(age if age else 1)
        assigned = None if rng.random() < 0.02 else user
        first, last = rng.choice(FIRST), rng.choice(LAST)
        contact = {"id": cid, "firstName": first, "lastName": last, "type": "lead", "assignedTo": assigned,
                   "phone": f"+614{rng.randint(10_000_000, 99_999_999)}", "email": f"{first}.{last}{n}@example.com".lower(),
                   "source": rng.choice(SOURCES), "dnd": False, "dateAdded": stamp(created)}
        if rng.random() < 0.04:
            contact["source"] = None
        data["contacts"].append(contact)

        fresh = age <= 3
        untouched = rng.random() < (0.35 if fresh else 0.04)
        stage = 0
        if not untouched:
            first_touch = min(created + timedelta(hours=rng.randint(1, 20)), now - timedelta(minutes=40))
            message(cid, first_touch, user, rng.choice(["TYPE_CALL", "TYPE_CALL", "TYPE_SMS"]))
            stage = rng.choices([1, 2, 3, 4], weights=[2, 2, 3, 3 if age > 7 else 0])[0]
            for _ in range(rng.randint(0, 3)):
                later = first_touch + timedelta(days=rng.randint(1, 12), hours=rng.randint(0, 5))
                if later < now - timedelta(hours=1):
                    message(cid, later, user, rng.choice(["TYPE_CALL", "TYPE_SMS", "TYPE_EMAIL"]))
            if age <= 45 and rng.random() < 0.3:
                message(cid, business(1), user, rng.choice(["TYPE_CALL", "TYPE_CALL", "TYPE_SMS"]))

        value = rng.randrange(6000, 24000, 250)
        moved = min(created + timedelta(days=rng.randint(0, 12)), now - timedelta(hours=18))
        status, fields = "open", []
        if stage == 3:
            if rng.random() < 0.08:
                moved = business(1)
            fields.append({"id": FIELDS["quoted"], "fieldValue": stamp(moved)})
        if stage == 4:
            status = "won" if rng.random() < 0.55 else "lost"
            if rng.random() < 0.15:
                moved = business(1)
            if status == "won":
                if rng.random() > 0.08:
                    fields.append({"id": FIELDS["kw"], "fieldValue": rng.choice([5, 6.6, 8.2, 10, 13.3])})
                    if rng.random() < 0.55:
                        fields.append({"id": FIELDS["kwh"], "fieldValue": rng.choice([10, 13.5, 16, 27])})
                if rng.random() < 0.25:
                    fields.append({"id": FIELDS["extras"], "fieldValue": "EV charger"})
            else:
                reason = rng.choice(LOST)
                if reason:
                    fields.append({"id": FIELDS["lost"], "fieldValue": reason})
        data["opportunities"].append({
            "id": f"o{n}", "contactId": cid, "assignedTo": assigned, "pipelineId": "p1",
            "pipelineStageId": f"s{stage}", "status": status, "monetaryValue": value,
            "createdAt": stamp(created), "lastStageChangeAt": stamp(moved), "lastStatusChangeAt": stamp(moved),
            "customFields": fields})

        if status == "open" and not untouched and rng.random() < 0.45:
            due = business(rng.randint(1, 6)) if rng.random() < 0.55 else now + timedelta(days=rng.randint(1, 6))
            data["tasks"].append({"id": f"t{n}", "contactId": cid, "assignedTo": assigned, "title": "Follow up on the quote" if stage == 3 else "Call back",
                                  "dueDate": stamp(due), "completed": rng.random() < 0.2})

    # two records that are the same household typed twice
    for original in (data["contacts"][20], data["contacts"][57]):
        twin = dict(original, id=original["id"] + "b", email=None, phone=original["phone"].replace("+614", "04"))
        data["contacts"].append(twin)
    return data


def rules():
    from metrics import Rules
    return Rules(kw_field=FIELDS["kw"], kwh_field=FIELDS["kwh"], extras_field=FIELDS["extras"],
                 lost_reason_field=FIELDS["lost"], quote_date_field=FIELDS["quoted"],
                 targets={"u1": 160000, "u2": 140000, "u3": 120000},
                 commission_percent={"u1": "2.5", "u2": "2.5", "u3": "2"})
