"""Plain lookups over the graduation requirement tables built by scripts/import_requirements.py.

No text is parsed here: the importer already turned schedule tags, catalog statements and program records into rows.
"""
import re
from collections import defaultdict
from dataclasses import dataclass, field

YEAR = '2026-2027'


def requirement_id(key, year=YEAR):
    return key if key.startswith(f'{year}:') else f'{year}:{key}'


def meetings(days, times):
    """Clean one section's meeting text. SJSU packs several meetings into one cell ("TR / TBA", "TR / 01:30PM-02:45PM / / TBA / TBA")."""
    found = []
    for match in re.finditer(r'\b([MTWRFSU]{1,7})\s*/?\s*(\d{1,2}:\d{2}\s*[AP]M\s*-\s*\d{1,2}:\d{2}\s*[AP]M)', times or ''):
        found.append(f'{match.group(1)} {re.sub(r"\s+", "", match.group(2))}')
    if not found and re.search(r'\d{1,2}:\d{2}\s*[AP]M', times or ''):
        day = (re.match(r'[MTWRFSU]{1,7}', (days or '').strip()) or [''])[0]
        found = [f'{day} {t}'.strip() for t in re.findall(r'\d{1,2}:\d{2}\s*[AP]M\s*-\s*\d{1,2}:\d{2}\s*[AP]M', times)]
    return '; '.join(dict.fromkeys(found)) or 'TBA'


@dataclass
class RequirementTables:
    requirements: dict                 # id -> requirement row
    rows: list                         # (requirement id, course code, term, section numbers tuple, source, excluded)
    sections: dict = field(default_factory=dict)  # term -> list of section evidence
    titles: dict = field(default_factory=dict)    # course code -> title

    @classmethod
    def from_database(cls, connection, year=YEAR):
        """connection must use psycopg's dict_row factory."""
        requirements = {r['id']: r for r in connection.execute(
            'SELECT * FROM "GraduationRequirement" WHERE "catalogYear" = %s', (year,)).fetchall()}
        rows = [(r['requirementId'], r['courseCode'], r['termId'], tuple(r['sectionNumbers']), r['source'], r['excluded'])
                for r in connection.execute('SELECT * FROM "GraduationRequirementCourse" WHERE "requirementId" LIKE %s',
                                            (f'{year}:%',)).fetchall()]
        sections = defaultdict(list)
        for row in connection.execute('''SELECT s."termId" AS term, s.evidence AS e FROM "UniversitySectionRecord" s
                JOIN "Term" t ON t.id = s."termId" WHERE t."lastImportedAt" IS NULL OR s.evidence->>'sourceKind' = 'ischool'
                OR s."lastSeenAt" >= t."lastImportedAt"''').fetchall():
            e = row['e']
            if e.get('listed') is not False and not re.search(r'\bcancel(?:led|ed)\b', e.get('notes') or '', re.I):
                sections[row['term']].append(e)
        titles = {row['code']: row['title'] for row in connection.execute('''SELECT c.code AS code, r.title AS title
                FROM "UniversityCourseRecord" r JOIN "Course" c ON c.id = r."courseId" WHERE r."catalogYear" = %s''', (year,)).fetchall()}
        return cls(requirements, rows, dict(sections), titles)

    def family(self, rid):
        """A requirement and every requirement under it (GE Area 1 includes 1A, 1B and 1C)."""
        out, todo = set(), [rid]
        while todo:
            current = todo.pop()
            out.add(current)
            todo += [r['id'] for r in self.requirements.values() if r['parentId'] == current and r['id'] not in out]
        return out

    def courses_for(self, keys, match='all', term=None, open_only=False):
        """Courses meeting all (or any) of the requirements, catalog-wide or with sections in a term."""
        ids = [requirement_id(k) for k in keys]
        missing = [i for i in ids if i not in self.requirements]
        if missing:
            raise KeyError(f'unknown requirements: {missing}')
        offered = defaultdict(list)
        for e in self.sections.get(term, []) if term else []:
            offered[e['courseCode']].append(e)
        families = {i: self.family(i) for i in ids}
        relevant = set().union(*families.values())
        by_code = defaultdict(list)
        for row in self.rows:
            if row[0] in relevant:
                by_code[row[1]].append(row)

        def sections_meeting(rid, code):
            """Section numbers of the course that meet the requirement in the term; None = catalog-wide yes."""
            family = families[rid]
            numbers = {e.get('sectionNumber') or '' for e in offered.get(code, [])}
            met = set()
            catalog = False
            for r_id, c, t, secs, source, excluded in by_code[code]:
                if r_id not in family or excluded:
                    continue
                program = self.requirements[r_id]['scope'] == 'program'
                if term and (t == term or (program and not t)):
                    met |= set(secs) if secs else numbers
                elif not term and not t:
                    catalog = True
            return None if not term and catalog else met

        result = []
        for code in sorted(by_code):
            per = [sections_meeting(i, code) for i in ids]
            if term:
                sets = [p or set() for p in per]
                qualifying = set.intersection(*sets) if match == 'all' else set.union(*sets)
                rows = [e for e in offered.get(code, []) if (e.get('sectionNumber') or '') in qualifying]
                if not rows:
                    continue
                seats = [e.get('openSeats') for e in rows]
                open_sections = sum(1 for s in seats if (s or 0) > 0)
                if open_only and not open_sections:
                    continue
                result.append({'code': code, 'title': self.titles.get(code) or rows[0].get('title') or '',
                               'sections': len(rows), 'open_sections': open_sections,
                               'open_seats': sum(s or 0 for s in seats), 'full': open_sections == 0})
            else:
                hits = [p is None for p in per]
                if all(hits) if match == 'all' else any(hits):
                    result.append({'code': code, 'title': self.titles.get(code) or ''})
        # Open courses first, then by code.
        return sorted(result, key=lambda c: (c.get('full', False), c['code']))
