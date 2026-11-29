"""Fixed answer types for requirement and section questions.

One small model call fills a typed form; code looks the answer up in the graduation requirement tables and the
schedule, and renders it from a fixed template. The model never writes facts, so there is nothing to verify after.
Anything outside these types returns None and the general advisor handles it.
"""
import json
import re
import threading
import time
from datetime import date
from typing import Literal

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel, Field
from langchain_core.messages import HumanMessage, SystemMessage

from .catalog import database_url
from .professor_ratings import rating_summary
from .requirement_query import question_terms, term_context
from collections import Counter

from .requirement_tables import RequirementTables, meetings, requirement_id
from .verifier import readable_date, source_chip
from .web_contracts import parse_term

AnswerType = Literal['requirement_list', 'recommend_from_list', 'course_counts', 'course_offered', 'section_pick',
                     'degree_progress', 'next_courses', 'other']
LIST_LIMIT = 30


class AnswerForm(BaseModel):
    type: AnswerType = Field(description=(
        'requirement_list: list courses that satisfy requirement(s). '
        'recommend_from_list: the student asks which course to take for requirement(s). '
        'course_counts: whether one named course counts toward requirement(s). '
        'course_offered: whether one named course is offered or has sections in a term. '
        'section_pick: which section of one named course to take. '
        'degree_progress: what is left, remaining or still needed in the student\'s own major or degree. '
        'next_courses: what the student can or should take next semester or in a term, without naming a requirement. '
        'other: anything else (plan changes, prerequisites, comparisons, greetings, policies, transcripts).'))
    requirements: list[str] = Field(default_factory=list, description='Requirement ids copied from the menu; empty if none is named.')
    match: Literal['all', 'any'] = Field('all', description='all: one course must satisfy every listed requirement ("and", "both", "/"). any: "or", "either".')
    term: str | None = Field(None, description='Term as the student wrote it, e.g. "Spring 2027" or "next spring"; null if none.')
    count: int | None = Field(None, description='How many courses the student asked for, only when they state a number.')
    open_only: bool = Field(False, description='True only when the student limits results to open seats.')
    course: str | None = Field(None, description='The one course code named for course_counts, course_offered or section_pick.')
    days: str | None = Field(None, description='Preferred meeting days for section_pick, as letters MTWRF (R = Thursday); null if not stated.')
    time_of_day: Literal['morning', 'afternoon', 'evening'] | None = Field(None, description='Preferred time for section_pick; null if not stated.')
    mode: Literal['in_person', 'online', 'hybrid'] | None = Field(None, description='Preferred mode for section_pick; null if not stated.')
    action: bool = Field(False, description=(
        'True when the message asks Course Radar to change the student\'s plan or schedule: add, remove, move, swap, '
        'enroll in, put in or pick sections for a course, or build/make a plan or schedule. True even when the message '
        'also asks a question ("find a GE 6 class and add it", "let\'s take AFAM 22").'))
    follow_up: bool = Field(False, description='True when the message changes or questions the previous answer; then return the whole updated form.')


PROMPT = """You classify one student message for a course assistant and fill a form. You never answer the question.
Copy requirement ids exactly from the menu. A requirement named by number or nickname (US2, GE 4, Area F, technical electives) maps to its menu id.
Use match=all when the student joins requirements with "and", "both" or "/" (one course must meet all of them), and match=any for "or"/"either".
Asking which course, or for one course, to take for requirement(s) is recommend_from_list.
Asking which class, section or time of ONE named course to take or sign up for is section_pick (the course is already chosen).
Questions about the student's own progress ("what's left in my major", "what do I still need") are degree_progress.
"What can I take next semester" without a requirement is next_courses.
Set count only when the student states a number. Set open_only only when they ask for open seats.
When a previous form is given and the message changes, narrows or questions that answer (for example "only open ones", "why only 4?", "what about Fall 2026?"), set follow_up=true and return the complete updated form, keeping every field the student did not change.
Use type=other for anything that is not one of the listed answer types.
Set action=true whenever the student asks to add, remove, move, swap or schedule courses or sections, or to build or make a plan or schedule, even if the message also asks a question. Questions alone ("which section should I take?") are not actions.
The input's timing gives today's date and the current and next semesters. Write term as an explicit season and year: "next semester", "next spring" or "this fall" become e.g. "Spring 2027" using that timing."""


class Answers:
    def __init__(self, judge, ratings=None, today=date.today, connect=None, ttl=600, progress=None):
        self.judge, self.ratings, self.today, self.progress = judge, ratings, today, progress
        if progress is not None and progress.designations_of is None:
            progress.designations_of = self.designations_of
        self.connect = connect or (lambda: psycopg.connect(database_url(), connect_timeout=5, row_factory=dict_row))
        self.ttl, self._tables, self._loaded, self._lock = ttl, None, 0.0, threading.Lock()

    # ---------- data ----------
    def tables(self):
        with self._lock:
            if self._tables is None or time.monotonic() - self._loaded > self.ttl:
                with self.connect() as connection:
                    self._tables = RequirementTables.from_database(connection)
                    self._terms = {r['id']: r for r in connection.execute(
                        'SELECT id, name, "sourceUrl", "sourceUpdatedOn", "fetchedAt" FROM "Term"').fetchall()}
                self._loaded = time.monotonic()
            return self._tables

    def menu(self, program):
        rows = [r for r in self.tables().requirements.values()
                if r['scope'] == 'campus' or r['programSlug'] == program]
        return {r['id'].split(':', 1)[1]: r for r in rows}

    # ---------- form ----------
    def fill(self, message, recent, previous, program):
        menu = self.menu(program)
        lines = [f"{key}: {r['name']}" + (f" (also: {', '.join(r['aliases'][:6])})" if r['aliases'] else '')
                 for key, r in menu.items()]
        timing = {k: v for k, v in term_context(self.today()).items() if not k.endswith('_id')}
        payload = {'message': message, 'recent': recent[-4:], 'previous_form': previous, 'timing': timing}
        form = self.judge.invoke([SystemMessage(content=PROMPT + '\n\nRequirement menu:\n' + '\n'.join(lines)),
                                  HumanMessage(content=json.dumps(payload, ensure_ascii=False))])
        form = AnswerForm.model_validate(form)
        known = [k for k in form.requirements if k in menu]
        return form.model_copy(update={'requirements': list(dict.fromkeys(known))}), menu

    # ---------- entry point ----------
    def respond(self, message, recent, previous, context, preferences=None):
        """Return {'reply', 'form', 'events'} for a supported answer type, or None to let the advisor answer."""
        program = context.get('program_id') or ''
        if not self.tables().requirements:
            # Requirement tables not imported yet (for example a fresh deploy): the general advisor answers.
            return {'declined': True, 'events': [{'node': 'answer.route', 'detail': 'requirement tables empty; general advisor'}]}
        form, menu = self.fill(message, recent, previous, program)
        events = [{'node': 'answer.form', 'detail': json.dumps(form.model_dump(exclude_defaults=True))}]
        # Declined questions still report the form, so Run details show why the general advisor answered.
        declined = {'declined': True, 'events': events + [{'node': 'answer.route', 'detail': 'general advisor'}]}
        if form.type == 'other' or form.action:
            # Plan and schedule changes go to the advisor, which proposes actions for the student to confirm.
            return declined
        if form.type in ('requirement_list', 'recommend_from_list') and not form.requirements and not form.follow_up:
            # A list request that names no requirement is about the student's own next courses.
            form = form.model_copy(update={'type': 'next_courses'})
        if form.type in ('degree_progress', 'next_courses') and not (self.progress and program):
            return declined
        handler = {'requirement_list': self.requirement_list, 'recommend_from_list': self.requirement_list,
                   'course_counts': self.course_counts, 'course_offered': self.course_offered,
                   'section_pick': self.section_pick, 'degree_progress': self.degree_progress,
                   'next_courses': self.next_courses}[form.type]
        reply = handler(form, menu, message, program, preferences or {}, context)
        events.append({'node': 'answer.lookup', 'detail': form.type})
        return {'reply': reply, 'form': form.model_dump(), 'events': events}

    # ---------- helpers ----------
    def term(self, form, message):
        texts = [form.term] if form.term else [message]
        for text in texts:
            relative = re.search(r'\b(next|this|current|coming)\s+(semester|term)\b', text or '', re.I)
            if relative:
                timing = term_context(self.today())
                this = relative.group(1).lower() in ('this', 'current')
                return (timing['current_term_id'] if this and timing['current_term_id'] else timing['next_term_id'])
            try:
                return parse_term(text).id
            except (ValueError, TypeError):
                pass
            found = question_terms(text or '', self.today())
            if len(found) == 1:
                return next(iter(found))
        return None

    def term_label(self, term):
        season, year = term.split('-')
        return f'{season.title()} {year}'

    def schedule_footer(self, term, seats=True):
        row = getattr(self, '_terms', {}).get(term) or {}
        when = readable_date(row['sourceUpdatedOn']) if row.get('sourceUpdatedOn') else None
        note = (f"Open seats from SJSU’s public schedule (SJSU last updated {when}). Check MySJSU before you enroll."
                if seats and when else f'Based on SJSU’s {self.term_label(term)} class schedule.')
        url = row.get('sourceUrl') or f'https://www.sjsu.edu/classes/schedules/{term}.php'
        return f'*{note}* ' + source_chip([{'url': url, 'title': f'{self.term_label(term)} schedule'}])

    def quotes(self, requirement, kinds=('rule', 'list')):
        out = []
        for q in requirement.get('quotes') or []:
            if q['kind'] in kinds:
                # A blank line between quotes keeps each one its own block when rendered.
                out += [f"> “{q['text']}” {source_chip([{'url': q['url'], 'title': requirement['name']}])}", '']
        return out[:-1]

    def label(self, keys, menu, match):
        names = [re.sub(r'\s*-\s.*$', '', menu[k]['name']) if menu[k]['scope'] == 'campus' else menu[k]['name'] for k in keys]
        return (' and ' if match == 'all' else ' or ').join(names)

    def clarify_requirement(self, menu, program):
        program_rows = [r['name'] for r in menu.values() if r['scope'] == 'program']
        campus = ['GE areas (1A–6)', 'UD GE areas (2/5, 3, 4)', 'US1, US2, US3', 'WID', 'GWAR', 'PE']
        choices = (program_rows[:8] + campus) if program_rows else campus
        return 'Which requirement should I check? For example: ' + ' · '.join(choices) + '.'

    def course_code(self, text):
        """'cmpe148' -> 'CMPE 148', 'bus1 170' -> 'BUS1 170'; a subject digit is kept only when that code exists."""
        compact = re.sub(r'[\s-]+', '', text or '').upper()
        known = set(self.tables().titles) | {e['courseCode'] for rows in self.tables().sections.values() for e in rows}
        options = [f'{m.group(1)} {m.group(2)}' for pattern in (r'([A-Z]{2,5}\d)(\d{1,3}[A-Z]{0,3})', r'([A-Z]{2,5})(\d{1,3}[A-Z]{0,3})')
                   if (m := re.fullmatch(pattern, compact))]
        spaced = re.fullmatch(r'\s*([A-Za-z]{2,5}\d?)\s+(\d{1,3}[A-Za-z]{0,3})\s*', text or '')
        if spaced:
            options.insert(0, f'{spaced.group(1).upper()} {spaced.group(2).upper()}')
        return next((o for o in options if o in known), options[-1] if options else None)

    def title(self, code):
        tables = self.tables()
        return tables.titles.get(code) or next((e.get('title') for rows in tables.sections.values() for e in rows
                                               if e['courseCode'] == code and e.get('title')), '')

    # ---------- requirement lists ----------
    def requirement_list(self, form, menu, message, program, preferences, context=None):
        if not form.requirements:
            return self.clarify_requirement(menu, program)
        if form.count == 1:
            # "One class that covers both" asks for a pick: show the best one, then every option.
            form = form.model_copy(update={'type': 'recommend_from_list', 'count': None})
        tables, term = self.tables(), self.term(form, message)
        keys, label = form.requirements, self.label(form.requirements, menu, form.match)
        if term and term not in tables.sections:
            return self.term_missing(term)
        if term:
            courses = tables.courses_for(keys, form.match, term, form.open_only)
            text = self.term_list(form, keys, label, term, courses)
            partial = [menu[k] for k in keys if menu[k]['scope'] == 'program' and menu[k]['coverage'] != 'complete']
            for r in partial:
                # Option C: a partial list is never shown as the whole list.
                text += ('\n\nThese are only the courses SJSU names for ' + r['name'] + '; other courses can also count. '
                         'Here is what SJSU says:\n\n' + '\n'.join(self.quotes(r, ('rule',))))
            return text
        return self.catalog_list(form, keys, menu, label)

    def term_missing(self, term):
        terms = ', '.join(self.term_label(t) for t in sorted(self.tables().sections))
        return f'SJSU hasn’t published a {self.term_label(term)} class schedule in Course Radar yet. Schedules available now: {terms}.'

    def term_list(self, form, keys, label, term, courses):
        when = self.term_label(term)
        meets = f'carry both {label}' if form.match == 'all' and len(keys) > 1 else f'satisfy {label}'
        open_courses = [c for c in courses if not c['full']]
        n = len(courses)
        if not n:
            return (f'No {when} courses {meets} with open seats right now.' if form.open_only
                    else f'No {when} courses {meets}.') + '\n\n' + self.schedule_footer(term)
        noun = 'course' if n == 1 else 'courses'
        seats = f'{len(open_courses)} {"has" if len(open_courses) == 1 else "have"} open seats' if not form.open_only else ''
        if form.count and n < form.count:
            head = f'You asked for {form.count}, but only {n} {when} {noun} {meets}.' + (f' {seats}.' if seats else '')
            shown = courses
        elif form.count and n > form.count:
            head = f'Here are {form.count} of the {n} {when} courses that {meets}, open seats first.'
            shown = courses[:form.count]
        else:
            head = f'{n} {when} {noun} {meets}.' + (f' {seats[0].upper() + seats[1:]}.' if seats else '')
            shown = courses
        lines = [head, '']
        if form.type == 'recommend_from_list' and open_courses:
            best = max(open_courses, key=lambda c: (c['open_seats'], c['open_sections']))
            lines += [f"**Best bet: {best['code']}**: {best['open_sections']} of its {best['sections']} sections have open seats "
                      f"({best['open_seats']} seats).", '']
        lines += [f"- **{c['code']}**: {c['title'] or self.title(c['code']) or 'title not listed'}{', full' if c['full'] else ''}" for c in shown[:LIST_LIMIT]]
        if len(shown) > LIST_LIMIT:
            lines.append(f'- …and {len(shown) - LIST_LIMIT} more.')
        return '\n'.join(lines + ['', self.schedule_footer(term)])

    def catalog_list(self, form, keys, menu, label):
        tables = self.tables()
        courses = tables.courses_for(keys, form.match)
        if len(keys) == 1 and menu[keys[0]]['scope'] == 'program':
            r = menu[keys[0]]
            complete = r['coverage'] == 'complete'
            lines = [f"**{r['name']}**" + (f": {r['rule']}" if complete and r['rule'] and r['rule'] != r['name'] else '')]
            if not complete:
                lines += ['', 'SJSU doesn’t publish one complete list for this requirement. Here is what SJSU says:', '']
                lines += self.quotes(r, ('rule',))
            if courses:
                lines += ['', ('Approved courses:' if complete else 'Courses SJSU names for this requirement (others can also count):'), '']
                lines += [f"- **{c['code']}**: {c['title'] or self.title(c['code']) or 'title not listed'}" for c in courses]
                if not complete:
                    lines += [''] + self.quotes(r, ('list',))
            if complete:
                lines += [''] + self.quotes(r)
            return '\n'.join(lines)
        n = len(courses)
        if not n:
            return f'SJSU’s catalog descriptions don’t name any course for {label}. Ask with a term to see offered sections.'
        lines = [f'{n} courses say in their SJSU catalog description that they satisfy {label}. '
                 'To see which have sections, ask with a term (for example Spring 2027).', '']
        lines += [f"- **{c['code']}**: {c['title'] or self.title(c['code']) or 'title not listed'}" for c in courses[:LIST_LIMIT]]
        if n > LIST_LIMIT:
            lines.append(f'- …and {n - LIST_LIMIT} more.')
        return '\n'.join(lines)

    # ---------- one course ----------
    def course_counts(self, form, menu, message, program, preferences, context=None):
        code = self.course_code(form.course)
        if not code:
            return 'Which course should I check?'
        if not form.requirements:
            return self.clarify_requirement(menu, program)
        tables, term = self.tables(), self.term(form, message)
        out = []
        for key in form.requirements:
            r = menu[key]
            rid = requirement_id(key)
            family = tables.family(rid)
            rows = [row for row in tables.rows if row[1] == code and row[0] in family]
            if any(row[5] for row in rows):
                out.append(f'**No.** SJSU excludes {code} from {r["name"]}.')
            elif term and r['scope'] == 'campus':
                tagged = [row for row in rows if row[2] == term]
                out.append(f"**Yes.** {code}'s {self.term_label(term)} sections are tagged {r['name']}." if tagged else
                           f"**No.** {code}'s {self.term_label(term)} sections aren't tagged {r['name']}.")
            elif rows:
                out.append(f"**Yes.** {code} counts toward {r['name']}.")
            elif r['scope'] == 'program' and r['coverage'] != 'complete':
                out.append(f"{code} isn’t one of the courses SJSU names for {r['name']}, but other courses can also count." +
                           (f" The rule: {r['rule']}" if r['rule'] else ''))
            elif r['scope'] == 'program':
                out.append(f"**No.** {code} isn’t on the {r['name']} list.")
            else:
                out.append(f"**No.** SJSU’s catalog and schedule don’t list {code} for {r['name']}.")
            out += [''] + self.quotes(r, ('rule',))[:1] + ['']
        return '\n'.join(out).strip()

    def sections_of(self, code, term):
        return [e for e in self.tables().sections.get(term, []) if e['courseCode'] == code]

    def course_terms(self, code):
        return [t for t in sorted(self.tables().sections) if self.sections_of(code, t)]

    def course_offered(self, form, menu, message, program, preferences, context=None):
        code = self.course_code(form.course)
        if not code:
            return 'Which course should I check?'
        term = self.term(form, message)
        if not term:
            terms = self.course_terms(code)
            if not terms:
                return self.not_found(code)
            return f"{code} has sections in {', '.join(self.term_label(t) for t in terms)}. Which term should I show?"
        if term not in self.tables().sections:
            return self.term_missing(term)
        rows = self.sections_of(code, term)
        if not rows:
            return (f'No {self.term_label(term)} sections of {code} are listed in SJSU’s schedule.'
                    if code in self.tables().titles else self.not_found(code)) + '\n\n' + self.schedule_footer(term, seats=False)
        open_n = sum(1 for e in rows if (e.get('openSeats') or 0) > 0)
        head = f"**Yes.** {code} has {len(rows)} {self.term_label(term)} section{'s' if len(rows) != 1 else ''}, {open_n} with open seats."
        return '\n'.join([head, '', self.section_table(rows), '', self.schedule_footer(term)])

    def not_found(self, code):
        return f'Course Radar can’t find {code} in SJSU’s 2026-2027 catalog or the published schedules. Check the course code.'

    def section_table(self, rows):
        components = {e.get('component') for e in rows}
        head = (['Component'] if len(components) > 1 else []) + ['Section', 'Class #', 'Days & time', 'Mode', 'Open seats', 'Instructor']
        lines = ['| ' + ' | '.join(head) + ' |', '|' + ' --- |' * len(head)]
        for e in sorted(rows, key=lambda e: (e.get('component') or '', e.get('sectionNumber') or '')):
            seats = e.get('openSeats')
            cells = ([e.get('component') or ''] if len(components) > 1 else []) + [
                e.get('sectionNumber') or '—', e.get('classNumber') or '—', meetings(e.get('days'), e.get('times')),
                e.get('mode') or '—', 'Full' if seats == 0 else str(seats) if isinstance(seats, int) else 'Unknown',
                ', '.join(e.get('instructors') or []) or e.get('instructorText') or 'Staff']
            lines.append('| ' + ' | '.join(str(c).replace('|', '/') for c in cells) + ' |')
        return '\n'.join(lines)

    # ---------- which section ----------
    def section_pick(self, form, menu, message, program, preferences, context=None):
        code = self.course_code(form.course)
        if not code:
            return 'Which course should I check?'
        term = self.term(form, message)
        if not term:
            terms = [t for t in self.course_terms(code) if not t.startswith(('winter', 'summer'))] or self.course_terms(code)
            if not terms:
                return self.not_found(code)
            term = terms[-1]
        if term not in self.tables().sections:
            return self.term_missing(term)
        rows = self.sections_of(code, term)
        if not rows:
            return (f'No {self.term_label(term)} sections of {code} are listed in SJSU’s schedule.'
                    if code in self.tables().titles else self.not_found(code))
        # The ratings source is capped per request: open sections that match the student's preference come first.
        ranked = sorted(rows, key=lambda e: ((e.get('openSeats') or 0) <= 0, not self.fits(e, form), -(e.get('openSeats') or 0)))
        ratings = self.instructor_ratings(code, ranked, preferences)
        lines = [self.recommend_section(code, term, rows, form, ratings), '', self.section_table(rows)]
        rated = [r for r in ratings if r['status'] == 'ok']
        summary = rating_summary([{'status': 'ok', 'data': {'professor_ratings': rated}}]) if rated else None
        lines += ['', summary] if summary else ['', 'No instructor ratings are available for these sections.']
        return '\n'.join(lines + ['', self.schedule_footer(term)])

    def instructor_ratings(self, code, rows, preferences):
        names = [n for e in rows for n in (e.get('instructors') or [])]
        if not self.ratings or not names:
            return []
        source = (preferences or {}).get('source', {})
        enabled = not any(p.get('active') and p.get('polarity') == 'avoid' and p.get('value') == 'ratemyprofessors' for p in source.values())
        try:
            return self.ratings.lookup(names, enabled=enabled)
        except Exception:
            return []

    @staticmethod
    def fits(e, form):
        """Whether a section matches the student's stated days, time of day and mode (all optional)."""
        when = meetings(e.get('days'), e.get('times'))
        days = (re.match(r'[MTWRFSU]+', when) or [''])[0]
        match = re.search(r'(\d{1,2}):(\d{2})\s*([AP])M', when)
        hour = int(match.group(1)) % 12 + (12 if match.group(3) == 'P' else 0) if match else None
        mode = (e.get('mode') or '').lower()
        if form.days and not (days and set(days) <= set(form.days.upper())):
            return False
        if form.time_of_day and not (hour is not None and {'morning': hour < 12, 'afternoon': 12 <= hour < 17, 'evening': hour >= 17}[form.time_of_day]):
            return False
        if form.mode and form.mode.replace('_', ' ') not in mode and not (form.mode == 'online' and 'online' in mode):
            return False
        return True

    def recommend_section(self, code, term, rows, form, ratings):
        """Pick by open seats, then the student's stated days/time/mode, then instructor rating, then most seats."""
        main = max({e.get('component') for e in rows}, key=lambda c: (c == 'LEC', sum(e.get('component') == c for e in rows)))
        candidates = [e for e in rows if e.get('component') == main]
        open_rows = [e for e in candidates if (e.get('openSeats') or 0) > 0]
        if not open_rows:
            return f'All {self.term_label(term)} sections of {code} are full right now. Check MySJSU for waitlists or new sections.'
        score = {r['name']: r['rating'] for r in ratings if r['status'] == 'ok'}

        def rating(e):
            values = [score[n] for n in e.get('instructors') or [] if n in score]
            return max(values) if values else 0

        wanted = form.days or form.time_of_day or form.mode
        fitting = [e for e in open_rows if self.fits(e, form)] if wanted else open_rows
        pool = fitting or open_rows
        # A section with a seat or two left may be gone by registration: prefer ones with room when any exist.
        roomy = [e for e in pool if (e.get('openSeats') or 0) >= 5]
        pool = roomy or pool
        best = max(pool, key=lambda e: (rating(e), e.get('openSeats') or 0))
        ties = [e for e in pool if rating(e) == rating(best) and (e.get('openSeats') or 0) == (best.get('openSeats') or 0)]
        when = meetings(best.get('days'), best.get('times'))
        people = ', '.join(best.get('instructors') or []) or 'Staff'
        if len(ties) > 1:
            numbers = ', '.join(e.get('sectionNumber') for e in ties[:-1]) + f" or {ties[-1].get('sectionNumber')}"
            text = f"Sections {numbers} have the most open seats ({best.get('openSeats')} each)."
        else:
            seats = best.get('openSeats')
            reasons = [f"{seats} open seat{'s' if seats != 1 else ''}"]
            if when != 'TBA':
                reasons.append(f'meets {when}')
            if rating(best) and len(score) > 1:
                # "Highest" only when no rated instructor of any section scores higher.
                top = ', the highest of the rated instructors' if rating(best) >= max(score.values()) else ''
                reasons.append(f"its instructor ({people}) is rated {rating(best):.1f}/5{top}")
            elif people != 'Staff':
                reasons.append(f'taught by {people}')
            joined = reasons[0] if len(reasons) == 1 else ', '.join(reasons[:-1]) + ' and ' + reasons[-1]
            text = f"**Section {best.get('sectionNumber')}** looks best: {joined}."
        if wanted and not fitting:
            text = 'No open section matches your preference, so this is the best open option. ' + text
        others = sorted((e for e in open_rows if e is not best and e not in ties),
                        key=lambda e: (bool(wanted) and not self.fits(e, form), -(e.get('openSeats') or 0)))
        if others:
            text += ' Other open sections: ' + ', '.join(f"{e.get('sectionNumber')} ({e.get('openSeats')} seat{'s' if e.get('openSeats') != 1 else ''})" for e in others[:4]) + '.'
        full = [e.get('sectionNumber') for e in candidates if e.get('openSeats') == 0]
        if full:
            text += f" Full: {', '.join(full)}."
        return text

    # ---------- the student's own record ----------
    TAGS = {'ud-2-5': 'UD 2/5', 'ud-3': 'UD 3', 'ud-4': 'UD 4', 'us1': 'US1', 'us2': 'US2', 'us3': 'US3',
            'wid': 'WID', 'gwar': 'GWAR', 'pe': 'PE'}

    def designations_of(self, code):
        """Requirement tags a course carries in the requirement tables (catalog statements and schedule tags)."""
        keys = {row[0].split(':', 1)[1] for row in self.tables().rows
                if row[1] == code and not row[5] and row[4] in ('section_tag', 'catalog_description')}
        return {self.TAGS.get(k) or ('GE ' + k[3:].upper() if k.startswith('ge-') else k) for k in keys}
    @staticmethod
    def term_order(label):
        try:
            return parse_term(label).index
        except (ValueError, TypeError):
            return 10 ** 6

    @staticmethod
    def open_slots(slots):
        counts = Counter(s['label'] for s in slots if not s['covered_by'])
        return [f'{label} ({n} still open)' if n > 1 else label for label, n in counts.items()]

    def degree_progress(self, form, menu, message, program, preferences, context=None):
        summary = self.progress.summarize(context)
        required = summary['required']
        done = [r for r in required if r['status'] == 'completed']
        planned = sorted((r for r in required if r['status'] == 'planned'), key=lambda r: self.term_order(r['term']))
        missing = [r for r in required if r['status'] == 'missing']
        lines = [f"**What’s left in your {summary['program']} degree**, based on your completed courses and your plan.", '',
                 f'**Required courses ({len(required)}):** {len(done)} completed, {len(planned)} in your plan, {len(missing)} not in your plan yet.']
        if missing:
            lines += ['', '**Not in your plan yet:**'] + [f"- **{r['code']}**: {r['title'] or self.title(r['code']) or 'title not listed'}" for r in missing]
        if planned:
            lines += ['', '**In your plan:**'] + [f"- **{r['code']}**: {r['title'] or self.title(r['code'])} ({r['term']})" for r in planned]
        if done:
            lines += ['', '**Completed:** ' + ', '.join(r['code'] for r in done)]
        gaps = self.open_slots(summary['slots'])
        if gaps:
            lines += ['', '**Other requirements not covered yet** (no completed or planned course fills them):'] + [f'- {g}' for g in gaps]
        else:
            lines += ['', 'Every other requirement in the roadmap (GE areas, electives) is covered by a completed or planned course.']
        return '\n'.join(lines)

    def next_courses(self, form, menu, message, program, preferences, context=None):
        term = self.term(form, message) or term_context(self.today())['next_term_id']
        label, tables = self.term_label(term), self.tables()
        summary = self.progress.summarize(context)
        imported = term in tables.sections
        ready, blocked, not_offered = [], [], []
        for r in (r for r in summary['required'] if r['status'] == 'missing'):
            needs = self.progress.prerequisites_missing(context, summary, r['id'], term)
            rows = self.sections_of(r['code'], term) if imported else None
            if needs:
                blocked.append((r, needs))
            elif imported and not rows:
                not_offered.append(r)
            else:
                ready.append((r, rows))
        in_term = [r['code'] for r in summary['required'] if r['status'] == 'planned' and r['term'] == label]
        lines = [f'**{label}: required courses you can take**, based on your completed courses and your plan:', '']
        if ready:
            for r, rows in ready:
                status = ''
                if rows is not None:
                    open_n = sum(1 for e in rows if (e.get('openSeats') or 0) > 0)
                    status = ' (full)' if not open_n else f" ({open_n} of {len(rows)} section{'s' if len(rows) != 1 else ''} open)"
                lines.append(f"- **{r['code']}**: {r['title'] or self.title(r['code'])}{status}")
        else:
            lines.append(f'None of your remaining required courses are both offered in {label} and have their prerequisites met.')
        if in_term:
            lines += ['', f'**Already in your plan for {label}:** ' + ', '.join(in_term)]
        if blocked:
            lines += ['', '**Prerequisites not met yet:**'] + [f"- **{r['code']}** (needs {', '.join(n)})" for r, n in blocked[:8]]
        if not_offered:
            lines += ['', f'**Not offered in {label}:** ' + ', '.join(r['code'] for r in not_offered)]
        gaps = self.open_slots(summary['slots'])
        if gaps:
            lines += ['', '**Requirements you could also fill:** ' + ' · '.join(gaps)
                      + f'. Ask for one, for example "GE Area 6 classes in {label}", to see options.']
        if imported:
            lines += ['', self.schedule_footer(term)]
        else:
            lines += ['', f'SJSU hasn’t published the {label} schedule in Course Radar yet, so offerings are not checked.']
        return '\n'.join(lines)

