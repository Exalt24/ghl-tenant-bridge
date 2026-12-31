"""Move a legacy Access export into PostgreSQL, cleaned, with every source row accounted for.

A source row ends in exactly one place: loaded, merged into an earlier copy of the same person, or
rejected with its reason. The run stops if the three do not add up to the source count.

    python migrate.py export out                        clean, write the report and the CRM import file
    python migrate.py export out --database-url URL     the same, and load PostgreSQL
"""
import argparse
import csv
import datetime
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
STATUSES = {"complete": "Complete", "complted": "Complete", "quoted": "Quoted",
            "scheduled": "Scheduled", "cancelled": "Cancelled"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    legacy_id  integer PRIMARY KEY,
    full_name  text NOT NULL CHECK (full_name <> ''),
    phone      text UNIQUE,
    email      text UNIQUE,
    city       text,
    created_on date,
    CHECK (phone IS NOT NULL OR email IS NOT NULL)
);
CREATE TABLE IF NOT EXISTS jobs (
    legacy_id   integer PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES customers (legacy_id),
    service     text NOT NULL,
    status      text NOT NULL,
    amount      numeric(12,2) NOT NULL CHECK (amount >= 0),
    job_date    date NOT NULL
);
"""


def phone_key(raw, country="1"):
    """A North American number as +1XXXXXXXXXX, or None when it cannot be dialled as written."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits.startswith(country):
        digits = digits[1:]
    return f"+{country}{digits}" if len(digits) == 10 else None


def email_key(raw):
    value = (raw or "").strip().lower()
    return value if EMAIL.match(value) else None


def clean_name(raw):
    name = " ".join((raw or "").split())
    if name.count(",") == 1:
        last, first = (part.strip() for part in name.split(","))
        name = f"{first} {last}".strip()
    return name.title() if name.isupper() or name.islower() else name


def clean_customers(rows):
    """Returns (loaded, merged, rejected, id_map). The earliest copy of a person is kept and a later
    copy fills only what the kept one lacks. id_map sends every old customer id to the kept one."""
    loaded, merged, rejected, id_map = [], [], [], {}
    by_phone, by_email = {}, {}
    for row in sorted(rows, key=lambda r: (r.get("CreatedOn") or "9999", int(r["CustomerID"]))):
        legacy_id = int(row["CustomerID"])
        name = clean_name(row.get("FullName"))
        phone, email = phone_key(row.get("Phone")), email_key(row.get("Email"))
        matches = {id(found): found for found in (by_phone.get(phone), by_email.get(email)) if found}
        if len(matches) > 1:
            rejected.append(("Customers", legacy_id, "phone and email belong to two different customers"))
            continue
        if matches:
            kept = next(iter(matches.values()))
            for key, value, index in (("phone", phone, by_phone), ("email", email, by_email)):
                if value and not kept[key]:
                    kept[key] = value
                    index[value] = kept
            id_map[legacy_id] = kept["legacy_id"]
            reason = f"same person as customer {kept['legacy_id']}"
            for key, value in (("phone", phone), ("email", email)):
                if value and kept[key] != value:
                    reason += f"; its other {key} {value} is not carried over"
            merged.append(("Customers", legacy_id, reason))
            continue
        if not name:
            rejected.append(("Customers", legacy_id, "no name"))
            continue
        if not phone and not email:
            rejected.append(("Customers", legacy_id, "no usable phone or email"))
            continue
        customer = {"legacy_id": legacy_id, "full_name": name, "phone": phone, "email": email,
                    "city": (row.get("City") or "").strip() or None, "created_on": row.get("CreatedOn") or None}
        loaded.append(customer)
        id_map[legacy_id] = legacy_id
        if phone:
            by_phone[phone] = customer
        if email:
            by_email[email] = customer
    return loaded, merged, rejected, id_map


def clean_jobs(rows, id_map):
    loaded, rejected = [], []
    for row in rows:
        job_id, problems = int(row["JobID"]), []
        owner = id_map.get(int(row["CustomerID"])) if row.get("CustomerID") else None
        if owner is None:
            problems.append(f"customer {row.get('CustomerID') or '(blank)'} is not in the cleaned customers")
        status = STATUSES.get((row.get("Status") or "").strip().lower())
        if status is None:
            problems.append(f"unknown status {row.get('Status')!r}")
        try:
            amount = Decimal((row.get("Amount") or "").strip())
            if not amount.is_finite() or amount < 0:
                problems.append(f"amount {amount} is below zero or not a number")
        except InvalidOperation:
            amount = None
            problems.append(f"amount {row.get('Amount')!r} is not a number")
        try:
            job_date = datetime.date.fromisoformat(row.get("JobDate") or "")
        except ValueError:
            job_date = None
            problems.append("no job date")
        if problems:
            rejected.append(("Jobs", job_id, "; ".join(problems)))
        else:
            loaded.append({"legacy_id": job_id, "customer_id": owner, "service": (row.get("Service") or "").strip(),
                           "status": status, "amount": amount, "job_date": job_date})
    return loaded, rejected


def clean(customer_rows, job_rows):
    customers, merged, rejected, id_map = clean_customers(customer_rows)
    jobs, rejected_jobs = clean_jobs(job_rows, id_map)
    result = {"customers": customers, "jobs": jobs, "merged": merged, "rejected": rejected + rejected_jobs,
              "source": {"Customers": len(customer_rows), "Jobs": len(job_rows)}}
    reconcile(result)
    return result


def reconcile(result):
    """Every source row is loaded, merged or rejected, exactly once."""
    for table, key in (("Customers", "customers"), ("Jobs", "jobs")):
        ids = [row["legacy_id"] for row in result[key]]
        ids += [legacy_id for kind in ("merged", "rejected") for name, legacy_id, _ in result[kind] if name == table]
        if len(ids) != result["source"][table] or len(set(ids)) != len(ids):
            raise ValueError(f"{table}: {result['source'][table]} source rows but {len(ids)} accounted for "
                             f"({len(set(ids))} different)")


def load(result, database_url):
    """One transaction. A second run of the same export changes nothing."""
    import psycopg

    with psycopg.connect(database_url) as connection, connection.cursor() as cursor:
        cursor.execute(SCHEMA)
        cursor.executemany(
            "INSERT INTO customers (legacy_id, full_name, phone, email, city, created_on) "
            "VALUES (%(legacy_id)s, %(full_name)s, %(phone)s, %(email)s, %(city)s, %(created_on)s) "
            "ON CONFLICT (legacy_id) DO UPDATE SET full_name = excluded.full_name, phone = excluded.phone, "
            "email = excluded.email, city = excluded.city, created_on = excluded.created_on",
            result["customers"])
        cursor.executemany(
            "INSERT INTO jobs (legacy_id, customer_id, service, status, amount, job_date) "
            "VALUES (%(legacy_id)s, %(customer_id)s, %(service)s, %(status)s, %(amount)s, %(job_date)s) "
            "ON CONFLICT (legacy_id) DO UPDATE SET customer_id = excluded.customer_id, service = excluded.service, "
            "status = excluded.status, amount = excluded.amount, job_date = excluded.job_date",
            result["jobs"])


def crm_rows(result):
    """One row per cleaned customer, with the columns a CRM contact import asks for."""
    for customer in result["customers"]:
        first, _, last = customer["full_name"].partition(" ")
        yield {"First Name": first, "Last Name": last, "Phone": customer["phone"] or "",
               "Email": customer["email"] or "", "City": customer["city"] or "",
               "Tags": "legacy-import", "Legacy Id": customer["legacy_id"]}


def write_outputs(result, out_dir):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows = list(crm_rows(result))
    with open(out / "crm_contacts.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["First Name", "Last Name", "Phone", "Email", "City", "Tags", "Legacy Id"])
        writer.writeheader()
        writer.writerows(rows)

    book = Workbook()
    summary = book.active
    summary.title = "Summary"
    summary.append(["Table", "Source rows", "Loaded", "Merged", "Rejected"])
    for index, (table, key) in enumerate((("Customers", "customers"), ("Jobs", "jobs")), start=2):
        summary.append([table, result["source"][table], len(result[key]),
                        f'=COUNTIFS(Exceptions!A:A,A{index},Exceptions!C:C,"merged")',
                        f'=COUNTIFS(Exceptions!A:A,A{index},Exceptions!C:C,"rejected")'])
    exceptions = book.create_sheet("Exceptions")
    exceptions.append(["Table", "Legacy id", "Outcome", "Reason"])
    for outcome in ("merged", "rejected"):
        for table, legacy_id, reason in result[outcome]:
            exceptions.append([table, legacy_id, outcome, reason])
    for sheet in (summary, exceptions):
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = "A2"
    for column, width in zip("ABCD", (12, 12, 10, 60)):
        exceptions.column_dimensions[column].width = width
    exceptions.auto_filter.ref = exceptions.dimensions
    summary.column_dimensions["B"].width = 14
    book.save(out / "migration_report.xlsx")


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("export_dir")
    parser.add_argument("out_dir")
    parser.add_argument("--database-url", help="also load PostgreSQL")
    args = parser.parse_args(argv)
    export = Path(args.export_dir)
    result = clean(read_csv(export / "Customers.csv"), read_csv(export / "Jobs.csv"))
    write_outputs(result, args.out_dir)
    if args.database_url:
        load(result, args.database_url)
    for table, key in (("Customers", "customers"), ("Jobs", "jobs")):
        merged = sum(1 for name, _, _ in result["merged"] if name == table)
        rejected = sum(1 for name, _, _ in result["rejected"] if name == table)
        print(f"{table}: {result['source'][table]} source, {len(result[key])} loaded, {merged} merged, {rejected} rejected")
    return result


if __name__ == "__main__":
    main()
