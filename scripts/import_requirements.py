"""Build the graduation requirement tables from the schedule, the catalog and the checked requirement records.

    python -B -m scripts.import_requirements                  # dry run: build rows and print the report
    python -B -m scripts.import_requirements --write          # replace the catalog year's rows in the database

Sources, read once at import time so lookups never parse text:
  * schedule section tags (UniversitySectionRecord.evidence.attributes), per term
  * catalog course descriptions ("Satisfies GE Area 4 ..."), catalog-wide
  * checked requirement records (checked.json, optional and not in the repository), for program requirements and
    requirement wording; without them only campus requirements (GE areas, US1-3, WID, GWAR, PE) are imported
  * the campus requirement menu (agent_service/data/sjsu-requirements.json)

Conditional memberships ("when taken with", "as part of the major sequence", a bare "US" tag) are dropped, and so is
any advisor-approval wording.
"""
import argparse
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import psycopg
from dotenv import load_dotenv
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[1]
YEAR = "2026-2027"
RECORDS = ROOT / "api/prisma/data/requirements" / YEAR / "checked.json"
MENU = ROOT / "agent_service/data/sjsu-requirements.json"

# Schedule tag tokens (after the "GE:", "AI:" or "PE:" prefix) to campus requirement ids.
TAG_TOKENS = {
    "1A": "ge-1a", "1B": "ge-1b", "1C": "ge-1c", "2": "ge-2", "3A": "ge-3a", "3B": "ge-3b", "4": "ge-4",
    "AREA 4": "ge-4", "5A": "ge-5a", "5B": "ge-5b", "5C": "ge-5c", "6": "ge-6", "E": "ge-e",
    "UD 2/5": "ud-2-5", "UD 3": "ud-3", "UD 4": "ud-4", "WID": "wid", "GWAR": "gwar", "PHYSED": "pe",
}
# Catalog record keys that name the same requirement as a menu id.
RECORD_IDS = {
    "ge-area-1": "ge-1", "ge-area-2": "ge-2", "ge-area-3": "ge-3", "ge-area-4": "ge-4", "ge-area-5": "ge-5",
    "ge-area-6": "ge-6", "ge-area-1a": "ge-1a", "ge-area-1b": "ge-1b", "ge-area-1c": "ge-1c", "ge-area-3a": "ge-3a",
    "ge-area-3b": "ge-3b", "ge-area-5a": "ge-5a", "ge-area-5b": "ge-5b", "ge-area-5c": "ge-5c",
    "ud-area-2-or-5": "ud-2-5", "ud-area-3": "ud-3", "ud-area-4": "ud-4", "upper-division-ge": "ud-ge",
    "us1": "us1", "us2": "us2", "us3": "us3", "american-institutions": "american-institutions",
    "writing-in-the-disciplines": "wid", "gwar": "gwar", "physical-education": "pe", "legacy-area-e": "ge-e",
}
LEGACY_LETTERS = {"D": "ge-4", "E": "ge-e"}
CONDITIONAL = re.compile(r"when taken|taken with|as part of|major sequence|intensive package|successful completion|without", re.I)
# Advisor-approval wording: a requirement's name ("Approved Upper Division Electives") is not advisor wording.
ADVISOR = re.compile(r"advis[eo]r|consult|program coordinator|(?:pre-?)?approv\w* by|(?:pre-?)?approval|must be approved", re.I)
ADVISOR_CLAUSE = re.compile(
    r",?\s*(?:with (?:the )?(?:\w+ )?(?:pre-?)?approval(?: (?:of|by|from) [^.,;]*)?"
    r"|(?:pre-?)?approved by (?:an? |the |your )?[^.,;]*advis[eo]r"
    r"|(?:selected )?in consultation with [^.;]*)", re.I)
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|\b(?:Dr|Prof)\.\s", re.I)
ABBREVIATION = re.compile(r"\b(?:Dr|Prof|Mr|Ms|Mrs|St|No|U\.S|e\.g|i\.e)\.$", re.I)
UPPER_DIVISION = 100


def is_upper_division(code):
    match = re.search(r"\s(\d+)", code)
    return bool(match) and int(match.group(1)) >= UPPER_DIVISION


def parse_tag(text, code):
    """One schedule attribute string to requirement ids, with notes for anything dropped or unknown."""
    ids, notes = set(), []
    for part in re.split(r"\s*\+\s*", text.strip().upper()):
        part = re.sub(r"^(?:GE|AI|PE)\s*:\s*", "", part.strip())
        for token in (t.strip() for t in re.split(r"OR", part) if t.strip()) if re.fullmatch(r"\w+OR\w+", part) else [part]:
            if token in TAG_TOKENS:
                ids.add(TAG_TOKENS[token])
            elif re.fullmatch(r"US[123]+", token):
                ids.update("us" + digit for digit in token[2:])
            elif token == "US":
                notes.append("dropped bare US tag (counts only in combination)")
            elif token == "3":
                if is_upper_division(code):
                    notes.append('ambiguous "3" on an upper-division course; area taken from the catalog')
                else:
                    ids.add("ge-3")
            else:
                notes.append(f"unknown tag token {token!r}")
    return ids, notes


def parse_description(description):
    """Catalog "Satisfies ..." statements to requirement ids; conditional or graduate statements are skipped."""
    ids, skipped = set(), []
    if not description:
        return ids, skipped
    if re.search(r"when taken with", description, re.I):
        return ids, ["course counts only when taken with another course"]
    # A statement continues across the short sentences that name an area ("... and US 2. US Constitution + US 3. ...").
    for match in re.finditer(r"Satisf\w*[^.]*(?:\.\s*[^.A-Z][^.]*)?(?:\.\s*(?:Social|Self|Cultures|Earth|Mathematical|Humanities|Arts|Physical|Life|Ethnic|Critical|Oral|Written|Laboratory|US\b|California|Constitution)[^.(]*(?:\([^)]*\))?[^.]*){0,3}", description):
        segment = re.sub(r"\s+", " ", match.group(0))
        if re.search(r"CGGWAR|Graduate", segment):
            continue
        if CONDITIONAL.search(segment):
            skipped.append(segment[:120])
            continue
        found = set()
        head = segment.split("(Formerly")[0]
        for ud in re.finditer(r"UD (?:GE )?Area:?\s*((?:2/5|[2345])(?:\s*(?:,|and)\s*(?:2/5|[2345]))*)", segment):
            for number in re.findall(r"2/5|[2345]", ud.group(1)):
                found.add({"2/5": "ud-2-5", "2": "ud-2-5", "5": "ud-2-5", "3": "ud-3", "4": "ud-4"}[number])
        lower = re.sub(r"UD (?:GE )?Area:?\s*((?:2/5|[2345])(?:\s*(?:,|and)\s*(?:2/5|[2345]))*)", " ", head)
        if not re.search(r"PE\s*:|Physical Education", segment):
            for area in re.findall(r"(?<![\w/])(1A|1B|1C|2|3A|3B|4|5A|5B|5C|6)(?=[.:,)]|\s+and\b|\s*$|\s+[A-Z])", lower):
                found.add("ge-" + area.lower())
            for letter in re.findall(r"GE Area:?\s*([DE])\b|Satisfies\s+([E]):", segment):
                found.update(LEGACY_LETTERS[x] for x in letter if x)
        for digits in re.findall(r"\bUS\s?([123]+)\b", segment):
            found.update("us" + digit for digit in digits)
        if re.search(r"Writing in the Disciplines|\bWID\b|upper division writing requirement", segment, re.I):
            found.add("wid")
        if re.search(r"PE\s*:|Physical Education", segment):
            found.add("pe")
        if not found and not re.search(r"culminating experience", segment, re.I):
            skipped.append("no requirement recognized: " + segment[:120])
        ids |= found
    return ids, skipped


def without_advisor(text, mark=""):
    """Cut advisor-approval clauses (replaced by `mark`), then drop any sentence that still needs an advisor."""
    text = re.sub(r"\s*\([^()]*(?:@|\b(?:Dr|Prof)\.)[^()]*\)", "", re.sub(r"\s+", " ", text or "")).strip()  # contact details
    pieces = re.split(r"(?<=[.)])\s+(?=[A-Z])|\s+(?=Selected in consultation)", text)
    sentences = []
    for piece in pieces:
        # "coordinator (Dr. Vimal ...)" is one sentence: rejoin pieces split after an abbreviation.
        if sentences and ABBREVIATION.search(sentences[-1]):
            sentences[-1] += " " + piece
        else:
            sentences.append(piece)
    kept = []
    for sentence in sentences:
        cut = re.sub(r"…\s*\.", "…", ADVISOR_CLAUSE.sub(mark, sentence)).strip()
        cut = re.sub(r"^With\s*…?\s*,\s*", "", cut)  # "With preapproval by the Major Advisor, students can ..." -> "students can ..."
        # Advisor wording and contact details are not part of what a student is told; grade minimums are real rules.
        if cut and re.search(r"\w", cut) and not (ADVISOR.search(cut) or CONTACT.search(cut)):
            kept.append(cut[0].upper() + cut[1:])
    return " ".join(kept).strip()


def plain_rule(text):
    """The official rule text without advisor-approval wording."""
    return without_advisor(text)


def short_quote(text, limit=320):
    """A verbatim excerpt: whole sentences up to the limit, advisor clauses replaced by an ellipsis."""
    quote = without_advisor(text, mark="…")
    if len(quote) <= limit:
        return quote
    cut = quote[:limit]
    end = max(cut.rfind(". "), cut.rfind("." ))
    return (cut[:end + 1] if end > 80 else cut.rsplit(" ", 1)[0]) + " …"


def record_quotes(record, nodes):
    """Short SJSU quotes for the answer: the rule's own sources first, then the source of any named course list."""
    rule_refs = {ref for node in nodes for ref in node.get("source_refs") or []}
    list_refs = {ref for node in nodes for item in node.get("includes") or [] for ref in item.get("source_refs") or []}
    quotes, seen = [], set()
    for kind, refs in (("rule", rule_refs - list_refs), ("list", list_refs)):
        for source in record.get("sources") or []:
            if source["key"] not in refs:
                continue
            text = short_quote(source.get("quote") or "")
            if text and text not in seen:
                seen.add(text)
                quotes.append({"kind": kind, "text": text, "url": source["url"]})
    return quotes


def rule_nodes(rule):
    yield rule
    for child in rule.get("children") or []:
        yield from rule_nodes(child)


def active_sections(connection):
    rows = connection.execute('''SELECT s."termId", s.evidence FROM "UniversitySectionRecord" s JOIN "Term" t ON t.id = s."termId"
        WHERE t."lastImportedAt" IS NULL OR s.evidence->>'sourceKind' = 'ischool' OR s."lastSeenAt" >= t."lastImportedAt"''').fetchall()
    return [(term, e) for term, e in rows
            if e.get("listed") is not False and not re.search(r"\bcancel(?:led|ed)\b", e.get("notes") or "", re.I)]


def build(connection, records_path):
    menu = json.loads(MENU.read_text(encoding="utf-8"))
    path = Path(records_path) if records_path else None
    records = json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else {"records": []}
    by_record = {RECORD_IDS[r["requirement_key"]]: r for r in records["records"]
                 if r["scope"] == "campus" and r["requirement_key"] in RECORD_IDS}
    report = Counter()
    notes = defaultdict(set)
    requirements = {}

    def requirement(key, **fields):
        requirements[key] = {"id": f"{YEAR}:{key}", "catalogYear": YEAR, "programSlug": "", "aliases": [], "parentId": "",
                             "chooseKind": "", "chooseCount": None, "rule": "", "coverage": "", "sourceUrl": "",
                             "quotes": [], **fields}

    # Campus requirements: the menu names them; the parent is the menu row whose designations contain the child's.
    rows = menu["requirements"]
    for row in rows:
        attrs = set(row["attributes"])
        parents = [p for p in rows if p["id"] != row["id"] and attrs < set(p["attributes"])]
        parent = min(parents, key=lambda p: len(p["attributes"]))["id"] if parents else ""
        record = by_record.get(row["id"])
        requirement(row["id"], scope="campus", name=row["label"],
                    aliases=sorted(set(row.get("aliases", []) + row.get("former_names", []))),
                    parentId=f"{YEAR}:{parent}" if parent else "",
                    rule=plain_rule(record["rule"]["text"]) if record else "",
                    quotes=record_quotes(record, list(rule_nodes(record["rule"]))) if record else [],
                    coverage=record.get("catalog_list_coverage", "") if record else "",
                    sourceUrl=row.get("source_url") or (record["sources"][0]["url"] if record else ""))
    ai = by_record.get("american-institutions")
    requirement("american-institutions", scope="campus", name="American Institutions (US1, US2, US3)",
                aliases=["American Institutions", "AI", "US1-3"], chooseKind="all_of",
                rule=plain_rule(ai["rule"]["text"]) if ai else "",
                quotes=record_quotes(ai, list(rule_nodes(ai["rule"]))) if ai else [],
                coverage=ai.get("catalog_list_coverage", "") if ai else "",
                sourceUrl=(ai["sources"][0]["url"] if ai and ai.get("sources") else requirements["us1"]["sourceUrl"]))
    for key in ("us1", "us2", "us3"):
        requirements[key]["parentId"] = f"{YEAR}:american-institutions"

    courses = set()  # (requirement key, course code, term, sections tuple, source)

    # Schedule tags, per term. A course row covers all its sections unless only some sections carry the tag.
    sections = active_sections(connection)
    by_course_term = defaultdict(list)
    for term, e in sections:
        by_course_term[(term, e["courseCode"])].append(e)
    for (term, code), rows_ in by_course_term.items():
        per_requirement = defaultdict(set)
        for e in rows_:
            attributes = (e.get("attributes") or "").strip()
            if not attributes:
                continue
            ids, tag_notes = parse_tag(attributes, code)
            for note in tag_notes:
                notes[note].add(code)
            for key in ids:
                per_requirement[key].add(e.get("sectionNumber") or "")
        numbers = {e.get("sectionNumber") or "" for e in rows_}
        for key, tagged in per_requirement.items():
            courses.add((key, code, term, () if tagged == numbers else tuple(sorted(tagged)), "section_tag"))
            report[f"section rows {term}"] += 1

    # Catalog descriptions, catalog-wide.
    for code, description in connection.execute('''SELECT c.code, r.description FROM "UniversityCourseRecord" r
            JOIN "Course" c ON c.id = r."courseId" WHERE r."catalogYear" = %s AND r.description ~* 'satisf' ''', (YEAR,)):
        ids, skipped = parse_description(description)
        for reason in skipped:
            notes["catalog: " + (reason if reason.startswith(("no requirement", "course counts")) else "conditional statement dropped")].add(code)
        for key in ids:
            courses.add((key, code, "", (), "catalog_description"))
            report["catalog rows"] += 1

    # Program requirements from the checked records.
    for record in records["records"]:
        if record["scope"] != "program":
            continue
        key = f"{record['program']}:{record['requirement_key']}"
        root = record["rule"]
        nodes = list(rule_nodes(root))
        texts = [plain_rule(n["text"]) for n in nodes if n.get("text")]
        requirement(key, scope="program", programSlug=record["program"], name=record["title"],
                    aliases=sorted({a["text"] for a in record.get("aliases", []) if not ADVISOR.search(a["text"])} - {record["title"]}),
                    chooseKind=root["kind"], chooseCount=root.get("count") or root.get("units"),
                    rule=" ".join(dict.fromkeys(t for t in texts if t)),
                    quotes=record_quotes(record, nodes),
                    coverage=record.get("catalog_list_coverage", ""),
                    sourceUrl=record["sources"][0]["url"] if record.get("sources") else "")
        for node in nodes:
            for item in node.get("includes") or []:
                courses.add((key, item["code"], item.get("term_id") or "", tuple(item.get("section_numbers") or ()), "program_record"))
                report["program rows"] += 1
            for item in node.get("exclusions") or []:
                code = item["code"] if isinstance(item, dict) else item
                courses.add((key, code, "", (), "program_exclusion"))
                report["program exclusion rows"] += 1

    unknown = {c[0] for c in courses} - set(requirements)
    if unknown:
        raise ValueError(f"course rows reference unknown requirements: {sorted(unknown)}")
    return requirements, sorted(courses), report, notes


def write(connection, requirements, courses):
    with connection.transaction():
        connection.execute('DELETE FROM "GraduationRequirementCourse" WHERE "requirementId" LIKE %s', (f"{YEAR}:%",))
        connection.execute('DELETE FROM "GraduationRequirement" WHERE "catalogYear" = %s', (YEAR,))
        # Parents first, so the self-reference holds.
        ordered = [{**r, "quotes": Jsonb(r["quotes"])} for r in sorted(requirements.values(), key=lambda r: bool(r["parentId"]))]
        with connection.cursor() as cursor:
            cursor.executemany('''INSERT INTO "GraduationRequirement" (id, "catalogYear", scope, "programSlug", name, aliases,
                "parentId", "chooseKind", "chooseCount", rule, quotes, coverage, "sourceUrl") VALUES
                (%(id)s, %(catalogYear)s, %(scope)s, %(programSlug)s, %(name)s, %(aliases)s, %(parentId)s, %(chooseKind)s,
                 %(chooseCount)s, %(rule)s, %(quotes)s, %(coverage)s, %(sourceUrl)s)''', ordered)
            cursor.executemany('''INSERT INTO "GraduationRequirementCourse" ("requirementId", "courseCode", "termId",
                "sectionNumbers", source, excluded) VALUES (%s, %s, %s, %s, %s, %s)''',
                [(f"{YEAR}:{key}", code, term, list(numbers), source, source == "program_exclusion")
                 for key, code, term, numbers, source in courses])


def database_url():
    """The API's DATABASE_URL (api/.env or the environment), as scripts/import_sjsu_programs.py reads it."""
    load_dotenv(ROOT / "api/.env")
    parts = urlsplit(os.environ["DATABASE_URL"])
    return parts._replace(query=urlencode({k: v[-1] for k, v in parse_qs(parts.query).items() if k != "schema"})).geturl()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--records", default=str(RECORDS))
    parser.add_argument("--database-url", help="defaults to DATABASE_URL")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    with psycopg.connect(args.database_url or database_url(), connect_timeout=5) as connection:
        if not Path(args.records).is_file():
            print(f"No checked requirement records at {args.records}; importing campus requirements only.")
        requirements, courses, report, notes = build(connection, args.records)
        print(json.dumps({"requirements": len(requirements),
                          "campus": sum(r["scope"] == "campus" for r in requirements.values()),
                          "program": sum(r["scope"] == "program" for r in requirements.values()),
                          "course_rows": len(courses), **dict(sorted(report.items()))}, indent=1))
        for note, codes in sorted(notes.items()):
            print(f"- {note}: {len(codes)} courses, e.g. {', '.join(sorted(codes)[:8])}")
        if args.write:
            write(connection, requirements, courses)
            print("written")


if __name__ == "__main__":
    main()
