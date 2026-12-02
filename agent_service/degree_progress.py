"""Degree progress from the student's own record: completed courses and the plan.

Requirement slots are matched the same way the Planner matches them (api/src/requirement-choices.ts and
api/src/graduation-requirements.ts), so the assistant and the Planner agree on what fills each slot.
"""
import re
import threading
import time
import unicodedata

import httpx

from .plan_changes import prerequisite_issues
from .program_requirements import api_base
from .web_contracts import parse_term, semester_slot, slot_term

AREA = r'(?:[1-6][A-C]?|[A-F][1-4]?)'
GE_AREAS = re.compile(rf'Satisfies\s+(UD\s+)?GE\s+Area\s*:?\s*({AREA}(?:\s*(?:,|and|&)\s*{AREA})*)', re.I)


# ---------- ports of the Planner's matching rules ----------
def requirement_name(value):
    value = unicodedata.normalize('NFKC', value or '').lower().replace('’', '').replace("'", '')
    return ' '.join(re.sub(r'[^\w]+|_', ' ', value).split())


def ge_areas(description):
    """Only explicit satisfaction statements count, never prerequisite text."""
    out = []
    for match in GE_AREAS.finditer(description or ''):
        out += [('UD ' if match.group(1) else '') + area.upper() for area in re.findall(rf'\b{AREA}\b', match.group(2), re.I)]
    return out


def designations(description):
    statements = re.findall(r'Satisfies\b[^.\n]*', description or '', re.I)
    tags = [t.upper() for s in statements for t in re.findall(r'\b(?:US[123]|WID|GWAR|PE)\b', s, re.I)]
    return [a if a.startswith('UD ') else f'GE {a}' for a in ge_areas(description)] + tags


def university_attributes(label):
    text = requirement_name(label)
    if re.fullmatch(r'(?:us|american institutions)', text):
        return None
    us = re.fullmatch(r'(?:us|american institutions(?: us)?)\s*([123])', text)
    ge = re.fullmatch(r'(?:ge(?: area)?|general education(?: area)?|area) ([1-6][abc]?|[a-f][1-4]?)', text)
    ud = re.fullmatch(r'(?:ud(?: ge)?|upper division ge(?: area)?|upper division general education(?: area)?)(?: (2 5|[2345]))?', text)
    if ge:
        return ['GE ' + ge.group(1).upper()]
    if us:
        return ['US' + us.group(1)]
    if re.fullmatch(r'us\s*1 (?:us\s*2 )?(?:us\s*)?3', text):
        return ['US1', 'US2', 'US3']
    if ud:
        return ['UD ' + ud.group(1).replace(' ', '/')] if ud.group(1) else ['UD 2', 'UD 2/5', 'UD 3', 'UD 4', 'UD 5']
    for pattern, tag in ((r'wid|writing in the disciplines', 'WID'), (r'gwar|graduation writing assessment requirement', 'GWAR'),
                         (r'pe|physed|physical education', 'PE')):
        if re.fullmatch(pattern, text):
            return [tag]
    return None


def slot_category(item):
    label = f"{item.get('label') or ''} {item.get('description') or ''}"
    if re.search(r'technical.*elective', label, re.I):
        return 'technical'
    if re.search(r'\bGE\b|general education', label, re.I):
        return 'ge'
    return 'university' if re.search(r'elective', label, re.I) else 'review'


def slot_matches(course, item, catalog, required_ids, extra=frozenset()):
    """extra: designations from Course Radar's requirement tables, which also read phrasings like 'Satisfies 1C.'"""
    tags = set(designations(course.get('description'))) | set(extra)
    label =re.sub(r'\s+\d+ unit.*$', '', requirement_name(item.get('label') or ''))
    choices = [s for s in catalog.get('requirementEvidence') or []
               if s.get('choice') and re.sub(r'\s+\d+ unit.*$', '', requirement_name(s.get('title'))) == label]
    if choices:
        return len(choices) == 1 and any(o.get('code') == course['code'] for o in choices[0].get('courses') or [])
    attributes = university_attributes(item.get('label') or '')
    if attributes:
        return any(tag in tags for tag in attributes) and course['id'] not in required_ids
    kind = slot_category(item)
    if kind == 'review':
        return False
    if kind in ('technical', 'university'):
        return course.get('plannerCategory') == kind
    area = re.search(r'\b(UD\s+)?(?:GE\s+)?Area\s*:?\s*([1-6][A-C]?)', item.get('label') or '', re.I)
    if not area:
        return any(t.startswith(('GE ', 'UD ')) for t in tags) and course['id'] not in required_ids
    target = ('UD ' if area.group(1) else 'GE ') + area.group(2).upper()
    institutions = (not re.search(r'\+\s*US\b', item.get('label') or '', re.I)
                    or re.search(r'\bUS\s*[123]\b', course.get('description') or '', re.I) or tags & {'US1', 'US2', 'US3'})
    return target in tags and bool(institutions) and course['id'] not in required_ids


# ---------- the student's record against the roadmap ----------
class Progress:
    def __init__(self, repository=None, ttl=600, designations_of=None):
        self.repository, self.ttl, self.designations_of = repository, ttl, designations_of
        self._catalogs, self._lock = {}, threading.Lock()

    def catalog(self, program):
        with self._lock:
            cached = self._catalogs.get(program)
            if cached and time.monotonic() - cached[0] < self.ttl:
                return cached[1]
        data = httpx.get(f'{api_base()}/bootstrap', params={'program': program}, timeout=60).json()['catalog']
        with self._lock:
            self._catalogs[program] = (time.monotonic(), data)
        return data

    @staticmethod
    def term_label(slot, context):
        if isinstance(slot, str):
            try:
                term = parse_term(slot)
                return f'{term.season.title()} {term.year}'
            except ValueError:
                return slot
        named = {v: k for k, v in (context.get('term_to_slot') or {}).items()}
        if slot in named:
            return Progress.term_label(named[slot], context)
        if context.get('starting_term'):
            term = slot_term(context['starting_term'], slot)
            return f'{term.season.title()} {term.year}'
        return f'Semester {slot}'

    def summarize(self, context):
        """Required courses by status, and requirement slots not covered by a completed or planned course."""
        catalog = self.catalog(context['program_id'])
        courses = {c['id']: c for c in catalog['courses']}
        completed = set(context.get('completed_course_ids') or [])
        planned = {p['course_id']: p['semester_slot'] for p in context.get('plan') or []}
        items = [it for group in catalog['requirementGroups'] for it in group['items']]
        required_ids = [it['courseId'] for it in items if it.get('courseId')]
        grouped = {}
        if self.repository and completed:
            for rule in self.repository.prerequisite_rules(context['program_id']):
                grouped.setdefault(rule['course_id'], {}).setdefault(rule['group_key'], []).append(rule)
        implied, seen = {}, set(completed)
        pending = [(cid, cid) for cid in sorted(completed)]
        required_set = set(required_ids)
        while pending:
            cid, because = pending.pop()
            for members in grouped.get(cid, {}).values():
                prerequisites = {r['required_id'] for r in members}
                if all(r['operator'] == 'OR' for r in members):
                    prerequisites &= required_set
                    if len(prerequisites) != 1:
                        continue
                for prerequisite in sorted(prerequisites):
                    if prerequisite not in seen:
                        seen.add(prerequisite)
                        implied[prerequisite] = because
                        pending.append((prerequisite, because))
        required = []
        for cid in dict.fromkeys(required_ids):
            course = courses.get(cid, {'id': cid, 'code': cid, 'title': ''})
            status = 'completed' if cid in completed else 'assumed' if cid in implied else 'planned' if cid in planned else 'missing'
            row = {**course, 'status': status, 'term': self.term_label(planned[cid], context) if status == 'planned' else None}
            if status == 'assumed':
                row['because'] = courses.get(implied[cid], {}).get('code', implied[cid])
            required.append(row)
        # Each completed or planned course outside the required list fills at most one slot. A maximum matching covers
        # as many slots as possible (AAS 1 goes to GE Area 6 rather than a University elective another course can fill),
        # and sorted inputs keep the result the same on every run.
        candidates = sorted(cid for cid in set(completed) | set(planned) if cid in courses and cid not in required_ids)
        choice_items = [it for it in items if not it.get('courseId')]
        extra = {cid: self.designations_of(courses[cid]['code']) if self.designations_of else () for cid in candidates}
        options = [[cid for cid in candidates if slot_matches(courses[cid], item, catalog, required_set, extra[cid])] for item in choice_items]
        owner = {}  # course id -> slot index

        def assign(index, seen):
            for cid in options[index]:
                if cid not in seen:
                    seen.add(cid)
                    if cid not in owner or assign(owner[cid], seen):
                        owner[cid] = index
                        return True
            return False
        for index in sorted(range(len(choice_items)), key=lambda i: len(options[i])):  # most specific slots first
            assign(index, set())
        filled = {index: cid for cid, index in owner.items()}
        slots = []
        for index, item in enumerate(choice_items):
            match = filled.get(index)
            slots.append({'label': item.get('label') or 'Requirement choice', 'covered_by': courses[match]['code'] if match else None,
                          'how': ('completed' if match in completed else self.term_label(planned[match], context)) if match else None})
        return {'program': catalog.get('name') or context['program_id'], 'required': required, 'slots': slots,
                'courses': courses, 'completed': completed, 'implied': set(implied), 'planned': planned}

    def prerequisites_missing(self, context, summary, course_id, term_id, *, with_corequisites=False):
        """Codes of unmet prerequisites if the course were taken in the term (completed or earlier planned courses count)."""
        empty = ([], []) if with_corequisites else []
        if not self.repository or not context.get('starting_term'):
            return empty  # without a first semester, numbered plan slots cannot be placed in time
        rules = [r for r in self.repository.prerequisite_rules(context['program_id']) if r['course_id'] == course_id]
        if not rules:
            return empty
        completed = summary['completed'] | summary['implied']
        slot = semester_slot(context['starting_term'], parse_term(term_id)) if context.get('starting_term') else term_id
        trial = {**context, 'completed_course_ids': list(completed),
                 'plan': [p for p in context.get('plan') or [] if p['course_id'] != course_id]
                 + [{'course_id': course_id, 'semester_slot': slot, 'status': 'planned'}]}
        issues = prerequisite_issues(trial, rules)
        if not issues:
            return empty
        groups = {group for _, group in issues}
        def codes(corequisite):
            missing = [r['required_id'] for r in rules if r['group_key'] in groups
                       and r['required_id'] not in completed and bool(r['corequisite']) == corequisite]
            return [summary['courses'].get(cid, {}).get('code', cid) for cid in dict.fromkeys(missing)]
        return (codes(False), codes(True)) if with_corequisites else codes(False)
