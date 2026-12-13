"""Generate a sample lead list with known defects, so the cleaner's counts can be checked against what was put in.

    python tools/make_sample_list.py --out sample            writes sample/leads_2000.csv and sample/suppression.txt, prints the injected counts

Every row is invented: names and companies come from short word lists and every domain is on a reserved or made up name. The defect
counts are exact, each row has exactly one defect, so `python -m outbound clean` must report the same numbers (a test asserts it).
"""

from __future__ import annotations

import argparse
import csv
import random
from pathlib import Path

FIRST = ["Ana", "Ben", "Cara", "Dev", "Elena", "Femi", "Gus", "Hana", "Ivo", "Jun", "Kai", "Lena", "Milo", "Nia", "Omar", "Pia", "Quinn", "Rae", "Sol", "Tess"]
LAST = ["Alvarez", "Brooks", "Chen", "Diaz", "Evans", "Fischer", "Gomez", "Hughes", "Ito", "Jones", "Khan", "Lopez", "Moreau", "Novak", "Okafor", "Patel", "Reyes", "Silva", "Tran", "Walsh"]
COMPANY_WORDS = ["North", "Bright", "Clear", "Delta", "Ember", "Fable", "Grove", "Harbor", "Iris", "Juniper", "Kestrel", "Lumen", "Maple", "Nimbus", "Orbit", "Pine"]
COMPANY_KINDS = ["Labs", "Studio", "Works", "Group", "Partners", "Systems", "Logistics", "Health"]
ROLE_LOCALS = ["info", "sales", "support", "admin", "contact", "hello", "office", "billing", "hr", "marketing"]
DISPOSABLE = ["mailinator.com", "guerrillamail.com", "10minutemail.com", "yopmail.com", "tempmail.com"]
BAD_SYNTAX = ["no-at-sign.example", "two@@example.com", "spaces in@example.com", "trailing.dot.@example.com", "@example.com", "name@", "name@@@x", "a@b", "double..dot@example.com", "name@-bad.example.com"]
FIELDS = ["email", "first_name", "last_name", "company", "title"]
TITLES = ["Head of Growth", "Founder", "Operations Lead", "Marketing Manager", "Sales Director", "CEO"]


def build_sample(seed: int = 2026, rows: int = 2000) -> tuple[list[dict[str, str]], list[str], dict[str, int]]:
    """(rows, suppression addresses, expected count per reason). The sizes of each defect group scale with `rows`."""
    rng = random.Random(seed)
    n = {"empty": rows * 15 // 2000, "syntax": rows * 60 // 2000, "role_account": rows * 50 // 2000, "disposable_domain": rows * 40 // 2000, "suppressed": rows * 50 // 2000, "duplicate": rows * 70 // 2000}
    clean_count = rows - sum(n.values())
    domains: list[str] = []
    for i in range(max(40, rows // 25)):
        domains.append(f"{rng.choice(COMPANY_WORDS).lower()}{rng.choice(COMPANY_KINDS).lower()}{i}.example")
    counter = 0

    def person(domain: str | None = None) -> dict[str, str]:
        nonlocal counter
        counter += 1
        first, last = rng.choice(FIRST), rng.choice(LAST)
        d = domain or rng.choice(domains)
        return {"email": f"{first.lower()}.{last.lower()}{counter}@{d}", "first_name": first, "last_name": last, "company": d.split(".")[0].title(), "title": rng.choice(TITLES)}

    clean = [person() for _ in range(clean_count)]
    out: list[dict[str, str]] = list(clean)
    suppression: list[str] = []
    for _ in range(n["suppressed"]):
        row = person()
        suppression.append(row["email"] if rng.random() < 0.8 else row["email"].upper())
        out.append({**row, "email": row["email"].replace("@", "+tagged@", 1) if rng.random() < 0.3 else row["email"]})
    for _ in range(n["role_account"]):
        row = person()
        out.append({**row, "email": f"{rng.choice(ROLE_LOCALS)}@{row['email'].split('@')[1]}"})
    for _ in range(n["disposable_domain"]):
        out.append(person(rng.choice(DISPOSABLE)))
    for _ in range(n["syntax"]):
        out.append({**person(), "email": rng.choice(BAD_SYNTAX)})
    for _ in range(n["empty"]):
        out.append({**person(), "email": rng.choice(["", "   "])})
    rng.shuffle(out)
    # A duplicate is a case or plus tag variant of a clean row, placed after the row it repeats so the first one is the one kept.
    for _ in range(n["duplicate"]):
        original = rng.choice(clean)
        local, domain = original["email"].split("@")
        variant = rng.choice([f"{local.upper()}@{domain}", f"{local}+promo@{domain}", f"{local.title()}@{domain.upper()}"])
        after = next(i for i, r in enumerate(out) if r is original) + 1
        out.insert(rng.randint(after, len(out)), {**original, "email": variant})
    return out, suppression, n


def write_sample(directory: Path, seed: int = 2026, rows: int = 2000) -> dict[str, int]:
    data, suppression, expected = build_sample(seed, rows)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f"leads_{rows}.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(data)
    (directory / "suppression.txt").write_text("\n".join(suppression) + "\n", encoding="utf-8")
    return expected


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", default="sample")
    parser.add_argument("--rows", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    expected = write_sample(Path(args.out), args.seed, args.rows)
    print(f"wrote {args.rows} rows to {args.out}; injected defects: " + ", ".join(f"{k} {v}" for k, v in expected.items()))


if __name__ == "__main__":
    main()
