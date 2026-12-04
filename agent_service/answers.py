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
from .program_requirements import _degree_name, _program_names
from .requirement_answer import COURSE, _code, _codes_in
from .requirement_query import question_terms, term_context
from collections import Counter

from .requirement_tables import RequirementTables, meetings, requirement_id
from .verifier import readable_date, source_chip
from .web_contracts import parse_term
from .interpretation import StudentActionIntent

AnswerType = Literal['requirement_list', 'recommend_from_list', 'course_counts', 'course_offered', 'section_pick',
                     'degree_progress', 'remaining_recommendations', 'next_courses', 'build_plan', 'course_navigation', 'other']
LIST_LIMIT = 30
# An external account operation must not become a Course Radar action.
SJSU_ACCOUNT = re.compile(
    r"\b(?:log|sign)(?:ging|ning)?[\s-]?(?:me\s+)?in(?:to)?\b[^.?!]*\b(?:sjsu|mysjsu|people\s?soft)\b"
    r"|\b(?:enroll?|register|drop|pay)\b(?:(?!\bplan)[^.?!])*\b(?:mysjsu|people\s?soft|"
    r"(?:with|through|via|at|on|in|to)\s+(?:my\s+)?sjsu\b(?!\s+(?:plan|schedule)))\b"
    r"|\bpay\b[^.?!]*\bsjsu(?:'s)?\s+(?:tuition|fees?)\b", re.I)
# Major names include ordinary words ("just", "history"), so a name alone does not show a major is meant.
MAJOR_WORD = re.compile(r'\b(?:majors?|majoring|degree|program|students|concentration|B\.?[SA]\b(?!\s*\d))', re.I)


class ConfirmReply(BaseModel):
    answer: Literal['yes', 'no', 'other'] = Field(description=(
        'yes: the student agrees to the proposed change as stated, including agreement referring to the same courses or terms. no: the student declines or cancels it. '
        'other: the student asks for something different, changes the proposal, or asks a question.'))


CONFIRM_PROMPT = ('A course assistant proposed a change to the student\'s plan and asked them to confirm. Classify the '
                  'student\'s reply to that question by its meaning. You never answer or carry out the reply. '
                  'Agreement such as "yes", "Yes in those term", "yes for those courses" and "ok do it" is yes. '
                  'Referring back to the same terms is agreement, including when the proposal explains that past terms '
                  'will be recorded as completed without semester placement. Do not treat that reference as a change. '
                  'A different course, different term, changed action or a question is other. Cancellation is no.')


class AnswerForm(BaseModel):
    course_changes: list[StudentActionIntent] = Field(default_factory=list, max_length=8, description=(
        'For named course actions (type other, action=true), preserve each course and its own typed destination. '
        'Only an explicit request to navigate the interface to a course page or details panel is kind open_course '
        'with no destination or term. Questions seeking course facts have no course_changes; answering them '
        'does not imply opening a page. '
        'Requests to record a course as taken/completed in a term are add_course_to_plan here; code decides whether '
        'that term has passed. Include every named course even in a mixed past/future request.'))
    type: AnswerType = Field(description=(
        'requirement_list: list courses that satisfy requirement(s). '
        'recommend_from_list: choose a course for named requirement(s), including find-and-add requests. '
        'course_counts: whether one named course counts toward requirement(s). '
        'course_offered: a question about whether one named course is offered or has sections in a term, not course page navigation. '
        'Explicit requests to open, show or view a course page or details panel are other with action=true '
        'and an open_course entry in course_changes; '
        'never course_offered or section_pick. course_navigation is a legacy type; use other for navigation. '
        'section_pick: recommend or select sections of one course, including add section commands and references. '
        'remaining_recommendations: suggest courses separately for the student\'s open requirements, with or without previous progress. '
        'degree_progress: what is left, remaining or still needed in the student\'s own major or degree. '
        'next_courses: what the student can or should take next semester or in a term, without naming a requirement. '
        'build_plan: the student asks Course Radar to create or fill in a concrete set of courses for one semester '
        'or the rest of their degree and add it to their Planner, with several courses and no single named requirement. '
        'Finding and adding a course for a named requirement is recommend_from_list with action=true, never build_plan. '
        'Adding, removing or moving one already named course is never build_plan, even right after a plan proposal; '
        'use other with action=true. '
        'other: course fact questions (prerequisites, description, units, topics covered, instructors) with action=false '
        'and empty course_changes; explicit course page navigation or individual course changes with action=true; '
        'also comparisons, greetings, policies and transcripts.'))
    remaining_scope: Literal['all', 'ge', 'selected'] = Field('all', description=(
        'For remaining_recommendations: all for suggestions in each/every remaining area, including references to '
        'the previous progress answer. ge for remaining GE areas only. selected only for an explicitly narrowed '
        'subset, with requirements containing its open_requirements ids (open-N), never requirement menu ids.'))
    horizon: Literal['next_term', 'graduation'] = Field('graduation', description='For build_plan: next_term for one semester, graduation for the remaining degree.')
    starting_term: str | None = Field(None, description='For build_plan: optional first term as an explicit season and year; null uses next semester.')
    unit_target: int = Field(15, gt=0, description='For build_plan: total units per term, including already planned courses; default 15.')
    requirements: list[str] = Field(default_factory=list, description=(
        'For remaining_recommendations with selected scope, copy ids from previous_form.open_requirements '
        '(open-N); all/ge scope needs no ids. For other types copy ids from the requirement menu.'))
    match: Literal['all', 'any'] = Field('all', description='all: one course must satisfy every listed requirement ("and", "both", "/"). any: "or", "either".')
    term: str | None = Field(None, description='Term as the student wrote it, e.g. "Spring 2027" or "next spring"; null if none.')
    count: int | None = Field(None, description='How many courses the student asked for, only when they state a number.')
    open_only: bool = Field(False, description='True only when the student limits results to seats available for enrollment. Opening a course detail is navigation, not an open-seat filter.')
    course: str | None = Field(None, description='The one course code named for course_counts, course_offered or section_pick. For course page navigation, also fill course_changes with kind open_course.')
    section_numbers: list[str] = Field(default_factory=list, max_length=4, description=(
        'For section_pick: requested published section numbers, preserving leading zeros (01), or explicit class numbers. '
        'Use the previous form for course/term references. Keep earlier choices when adding a missing component; '
        'replace the earlier choice when the student says instead. Empty for a section recommendation.'))
    days: str | None = Field(None, description='Preferred meeting days for section_pick, as letters MTWRF (R = Thursday); null if not stated.')
    time_of_day: Literal['morning', 'afternoon', 'evening'] | None = Field(None, description='Preferred time for section_pick; null if not stated.')
    mode: Literal['in_person', 'online', 'hybrid'] | None = Field(None, description='Preferred mode for section_pick; null if not stated.')
    action: bool = Field(False, description=(
        'True only when the requested outcome is explicit interface navigation to a course page or details panel '
        '(type other, course_changes kind open_course), '
        'or asks Course Radar to CHANGE their plan or schedule: add, put, remove, move, '
        'swap courses or sections, or build a plan. Choosing, picking, comparing or recommending a course or '
        'section is a question: action=false ("pick one for me", "which should I take", "what\'s the best class for X"). '
        'Asking about prerequisites, description, units, topics covered or instructors is also action=false with '
        'empty course_changes: the requested outcome is information, not navigation. '
        'A combined request to find and add a course is recommend_from_list with action=true '
        '("find a GE Area 6 class and add it to my next semester"). Selecting a specific section is section_pick '
        'with action=true and section_numbers filled.'))
    follow_up: bool = Field(False, description='True when the message changes or questions the previous answer; then return the whole updated form.')


PROMPT = """You classify one student message for a course assistant and fill a form. You never answer the question.
Copy requirement ids exactly from the menu. A requirement named by number or nickname (US2, GE 4, Area F, technical electives) maps to its menu id.
Use match=all when the student joins requirements with "and", "both" or "/" (one course must meet all of them), and match=any for "or"/"either".
Asking which course, or for one course, to take for requirement(s) is recommend_from_list. Finding and adding a course for a named requirement is recommend_from_list with action=true and that requirement id, never build_plan.
Asking which class, section or time of ONE named course to take or sign up for is section_pick (the course is already chosen). Selecting a specific section is also section_pick with action=true and section_numbers filled, including "add section 01 of CMPE 70 to Spring 2027". Adding, placing or moving a course WITHOUT naming a section ("add CMPE 148 to spring 2027", "add CMPE50 to Fall 2025") is type other with action=true, never section_pick.
Resolve references such as "add section 01 to my Spring 2027 schedule", "it", "that one", and "take section 02 instead" from the previous form: keep its course and term unless changed. Return the complete updated section_pick form. Preserve earlier section_numbers when answering a missing-component question; an instead request replaces the earlier choice.
Suggestions for each open area after degree_progress, or for remaining requirements/GE areas without a previous answer, are remaining_recommendations (action=false). These ask for separate options per open slot, not one course satisfying the entire program. For references to the previous progress answer, copy its open_requirements ids into requirements; never copy the entire program menu. Use remaining_scope=ge only when the student limits the request to GE. No term is required: null means catalog options.
Questions about the student's own progress ("what's left in my major", "what do I still need") are degree_progress.
"What can I take next semester" without a requirement is next_courses.
Use build_plan only when the student wants you to fill a semester or the rest of their degree with several courses, with no single named requirement, and put it in the Planner. This is about the meaning, regardless of whether they use the words plan or graduate. Set action=true. A question about possible next courses is next_courses; a progress question is degree_progress; adding one already chosen course is other. Set horizon=next_term for a single semester and graduation for the remaining degree. Copy any requested first term into starting_term and total units per semester into unit_target (default 15).
Adding, removing or moving one already named course is never build_plan, even right after a plan proposal. Use type=other with action=true for that request; do not carry forward the previous build_plan form as a follow-up.
Set count only when the student states a number. Set open_only only when they ask for open seats.
When a previous form is given and the message changes, narrows or questions that answer (for example "only open ones", "why only 4?", "what about Fall 2026?"), set follow_up=true and return the complete updated form, keeping every field the student did not change.
Use type=other for anything that is not one of the listed answer types.
Requests to navigate to a course's page or detail in the interface are type=other, action=true, with course_changes kind=open_course and no destination. Classify by the requested outcome: opening a page is navigation; asking whether a course is offered or has available seats is course_offered; asking which section to take is section_pick. Navigation must never become an offering or section answer.
Questions seeking facts about a course (prerequisites, description, units, topics covered or instructors) are type=other, action=false, with empty course_changes. Answering course facts does not request interface navigation. Use open_course only when the student explicitly wants the course page or details panel opened, including a direct command to open a named course.
Set action=true for course page navigation or when the student asks Course Radar to CHANGE their plan or schedule: add, put, remove, move, swap courses or sections, or build a plan. Choosing, picking, comparing or recommending a course or section is a question: action=false. This includes "pick one for me", "which should I take", "what's the best class for X", and "which section of CMPE 70 should I take?". A combined request to find and add a course is action=true: "find a GE Area 6 class and add it to my next semester". "Add section 01 of CMPE 70 to Spring 2027" is also action=true.
The input's timing gives today's date and the current and next semesters. Write term as an explicit season and year: "next semester", "next spring" or "this fall" become e.g. "Spring 2027" using that timing."""
PROMPT += ('\nFor named course changes, fill course_changes with every named course and its own destination, '
           'type=other and action=true. This includes recording courses taken in past terms ("I took CMPE 70 in Spring 2025"). '
           'Represent taken-in-term as add_course_to_plan; code handles past terms. Never ask whether a past term means completed.')
PROMPT += ('\nThe latest message defines the current request. Earlier finished course_changes are never a draft '
           'to extend: for a new named-course request, include only its courses and terms. Use history only to '
           'resolve actual references; do not repeat earlier actions or their destinations.')
PROMPT += ('\nA request to log in to, enroll, register, drop or pay in MySJSU or with SJSU is type=other with action=false '
           'and empty course_changes, because Course Radar cannot act in SJSU systems.')


class Answers:
    def __init__(self, judge, ratings=None, today=date.today, connect=None, ttl=600, progress=None, confirm_judge=None, requirements=None):
        self.judge, self.ratings, self.today, self.progress = judge, ratings, today, progress
        self.requirements = requirements
        self.confirm_judge = confirm_judge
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
        shown = {k: v for k, v in previous.items() if k != 'term_defaulted'} if previous else previous
        payload = {'message': message, 'recent': recent[-4:], 'previous_form': shown, 'timing': timing}
        messages = [SystemMessage(content=PROMPT + '\n\nRequirement menu:\n' + '\n'.join(lines)),
                    HumanMessage(content=json.dumps(payload, ensure_ascii=False))]
        try:
            form = AnswerForm.model_validate(self.judge.invoke(messages))
        except Exception as exc:
            # One repair round: a single malformed form (for example a missing "type") must not drop the request.
            problem = '; '.join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()) if hasattr(exc, 'errors') else str(exc)[:300]
            messages.append(SystemMessage(content=f'Your previous form was invalid ({problem}). Return the complete form, '
                                                  'always including "type".'))
            form = AnswerForm.model_validate(self.judge.invoke(messages))
        allowed = {r['id'] for r in (previous or {}).get('open_requirements', [])} if form.type == 'remaining_recommendations' else set(menu)
        known = [k for k in form.requirements if k in allowed]
        if form.type == 'remaining_recommendations' and form.remaining_scope == 'selected' and not known:
            # An invalid selection is not evidence that the student's open requirements are covered.
            form = form.model_copy(update={'remaining_scope': 'all'})
        if form.type == 'section_pick' and form.section_numbers:
            form = form.model_copy(update={'section_numbers': self.said_sections(form, message, previous)})
        return form.model_copy(update={'requirements': list(dict.fromkeys(known))}), menu

    def known_codes(self):
        tables = self.tables()
        return {_code(c) for c in tables.titles} | {_code(e['courseCode']) for rows in tables.sections.values() for e in rows}

    def said_sections(self, form, message, previous):
        """The form model can invent a section ("01"): keep only what the student typed or the previous form held."""
        def number(value):
            return str(value).strip().upper().lstrip('0')

        # "CMPE 1" and "Semester 1" are not section 01.
        known = self.known_codes()
        text = COURSE.sub(lambda m: ' ' if _code(m[0]) in known else m[0], message.upper())
        said = {number(t) for t in re.findall(r'[A-Z0-9]+', re.sub(r'\bSEMESTER\s+\d+', ' ', text))}
        if previous and previous.get('type') == 'section_pick' and (
                not form.course or self.course_code(form.course) == self.course_code(previous.get('course'))):
            said |= {number(n) for n in previous.get('section_numbers') or []}
        return [n for n in form.section_numbers if number(n) in said]

    def said_terms(self, message):
        """The terms the student's own words name; the form model can fill in one they never said."""
        return question_terms(message, self.today()) | ({self.term(AnswerForm(type='section_pick'), message)} - {None})

    def section_destination_terms(self, message):
        move = re.search(r'\bfrom\b(.+?)\bto\b(.+)', message, re.I | re.S)
        if move and self.said_terms(move[1]):
            if destinations := self.said_terms(move[2]):
                return destinations
        return self.said_terms(message)

    def term_named(self, term, course, message, previous):
        """Whether the student named this term now, or in the section request they are continuing."""
        said = self.section_destination_terms(message)
        if said or not (previous and previous.get('type') == 'section_pick' and previous.get('term')):
            return term in said
        code = self.course_code(course)
        mentioned = _codes_in(message) & self.known_codes()
        return (not previous.get('term_defaulted')
                and code and code == self.course_code(previous.get('course'))
                and (not mentioned or mentioned == {_code(code)})
                and self.term(AnswerForm(type='section_pick', term=previous['term']), '') == term)

    def confirm_reply(self, message, question):
        """'yes', 'no' or 'other' for a reply to a pending confirmation question; None when it cannot be classified."""
        if self.confirm_judge is None or not question:
            return None
        try:
            result = self.confirm_judge.invoke([SystemMessage(content=CONFIRM_PROMPT),
                                                HumanMessage(content=json.dumps({'question': question, 'reply': message}, ensure_ascii=False))])
            return ConfirmReply.model_validate(result).answer
        except Exception:
            return None

    # ---------- entry point ----------
    def respond(self, message, recent, previous, context, preferences=None):
        """Return {'reply', 'form', 'events'} for a supported answer type, or None to let the advisor answer."""
        program = context.get('program_id') or ''
        form, menu = self.fill(message, recent, previous, program)
        events = [{'node': 'answer.form', 'detail': json.dumps(form.model_dump(exclude_defaults=True))}]
        # Declined questions still report the form, so Run details show why the general advisor answered.
        declined = {'declined': True, 'events': events + [{'node': 'answer.route', 'detail': 'general advisor'}]}
        if form.type == 'other' and not form.action:
            return declined
        if form.action and SJSU_ACCOUNT.search(message):
            return declined
        if form.type == 'course_navigation':
            step = StudentActionIntent(kind='open_course', course_query=form.course or 'selected')
            form = form.model_copy(update={'type': 'other', 'action': True, 'course_changes': [step]})
        if form.action and form.course_changes and all(s.kind == 'open_course' and not s.conditions for s in form.course_changes):
            return {'reply': '', 'direct_steps': [s.execution_step() for s in form.course_changes],
                    'form': form.model_dump(), 'events': events}
        if form.action and form.course_changes:
            result = self.propose_courses(form.course_changes, context)
            if result is not None:
                return {**result, 'form': form.model_dump(), 'events': events}
        if not self.tables().requirements and form.type not in ('build_plan', 'section_pick'):
            # Plan construction needs the roadmap, even when requirement lists are not imported yet.
            return {'declined': True, 'events': events + [{'node': 'answer.route', 'detail': 'requirement tables empty; general advisor'}]}
        if not form.action and form.type in ('course_counts', 'course_offered', 'section_pick', 'recommend_from_list') and (
                len(_codes_in(message) & self.known_codes()) > 1):
            # These templates answer one course.
            return declined
        if not form.action and form.type in ('course_counts', 'requirement_list', 'recommend_from_list') and self.other_major(message, program):
            # The menu holds only the selected major's lists.
            return declined
        if form.type == 'other' or (form.action and form.type not in ('build_plan', 'section_pick', 'requirement_list', 'recommend_from_list')):
            # Plan and schedule changes go to the advisor, which proposes actions for the student to confirm.
            return declined
        if form.action and form.type in ('requirement_list', 'recommend_from_list') and not form.requirements:
            return declined
        if form.action and form.type == 'section_pick' and not form.section_numbers:
            # A plain add names no section: the normal add path handles it. Never pick a section the student did not name.
            return declined
        if form.type in ('requirement_list', 'recommend_from_list') and not form.requirements:
            if previous and previous.get('type') in ('requirement_list', 'recommend_from_list') and previous.get('requirements'):
                form = form.model_copy(update={'requirements': previous['requirements'],
                                               'match': previous.get('match', 'all'),
                                               'term': form.term or previous.get('term'), 'follow_up': True})
            else:
                # A list without a requirement or a previous requirement list is about next courses.
                form = form.model_copy(update={'type': 'next_courses'})
        if form.type in ('degree_progress', 'remaining_recommendations', 'next_courses', 'build_plan') and not (self.progress and program):
            return declined
        if form.type == 'build_plan':
            from .plan_builder import build_plan, planner_start
            from .web_contracts import slot_term
            result = build_plan(self.progress, self.tables().sections, context, form, self.today())
            opening = result.get('pending_clarification')
            if opening:
                start = planner_start(context)
                # Confirm the dates shown in the proposal, even if the planner's starting term changes.
                for step in opening['draft']['steps']:
                    term = slot_term(start, step['destination']['number'])
                    step['destination'] = {'kind': 'calendar_term', **term.model_dump()}
            events.append({'node': 'answer.lookup', 'detail': form.type})
            return {**result, 'form': form.model_dump(), 'events': events}
        if form.type == 'section_pick':
            if form.follow_up and previous and previous.get('type') == 'section_pick':
                form = form.model_copy(update={'course': form.course or previous.get('course'),
                                               'term': form.term or previous.get('term')})
            if not form.term and not form.action:
                terms = self.course_terms(self.course_code(form.course))
                terms = [t for t in terms if not t.startswith(('winter', 'summer'))] or terms
                if terms:
                    form = form.model_copy(update={'term': self.term_label(terms[-1])})
        saved_form, named = form.model_dump(), False
        if form.type == 'section_pick' and form.term:
            named = self.term_named(self.term(form, ''), form.course, message, previous)
            if not named:
                # A later "add section 01" must not treat a default term as one the student chose.
                saved_form['term_defaulted'] = True
        if form.action:
            if form.type == 'section_pick':
                if not named and self.section_destination_terms(message):
                    result = {'reply': 'Which destination term should I use to select the sections?'}
                else:
                    result = self.select_sections(form, context, named)
            else:
                result = self.find_and_add(form, menu, context)
            events.append({'node': 'answer.lookup', 'detail': form.type})
            return {**result, 'form': saved_form, 'events': events}
        handler = {'requirement_list': self.requirement_list, 'recommend_from_list': self.requirement_list,
                   'course_counts': self.course_counts, 'course_offered': self.course_offered,
                   'section_pick': self.section_pick, 'degree_progress': self.degree_progress,
                   'remaining_recommendations': self.remaining_recommendations,
                   'next_courses': self.next_courses}[form.type]
        reply = handler(form, menu, message, program, preferences or {}, context)
        events.append({'node': 'answer.lookup', 'detail': form.type})
        if form.type in ('degree_progress', 'remaining_recommendations'):
            saved_form['open_requirements'] = self.open_requirements(self.progress.summarize(context))
        return {'reply': reply, 'form': saved_form, 'events': events}

    def other_major(self, message, program):
        """Whether the message names a major besides the selected one, by the advisor's own (cached) name matching."""
        def title_pattern(title):
            return r'\b' + r'[\s-]+'.join(map(re.escape, title.split('-'))) + r'\b'

        try:
            programs = self.requirements.programs()
            own = next((p for p in programs if p['slug'] == program), None)
            own_name = _degree_name(own['title'])[0] if own else None
            full_title = any(p['slug'] != program and name != own_name and '-' in name
                             and re.search(title_pattern(name), message, re.I)
                             for p in programs if (name := _degree_name(p['title'])[0]))
            scoped = re.sub(r'\b(?:my|our|selected|current|this)\s+(?:major|degree|program)\b', '', message, flags=re.I)
            if not full_title and not MAJOR_WORD.search(scoped):
                return False
            if own:
                # Naming their own major too must not hide the other one.
                for alias in sorted(_program_names(own), key=len, reverse=True):
                    message = re.sub(title_pattern(alias), '-', message, flags=re.I)
            named, ambiguous = self.requirements.named_matches(message)
        except Exception:
            return False
        return full_title or bool(named and named != program) or bool(ambiguous and (not own or own['title'] not in ambiguous))

    def confirmation(self, context, question, draft, **flags):
        return {'reply': question, 'pending_clarification': {
            'kind': 'open_request', 'program_id': context['program_id'], 'asked_by': 'code',
            'missing': 'confirmation', 'question': question, 'draft': draft, **flags}}

    def propose_courses(self, changes, context):
        """Past-term adds become completion proposals before any numbered-slot validation."""
        from .degree_progress import Progress
        from .plan_builder import planner_start
        from .web_contracts import slot_term
        if not changes or any(s.kind != 'add_course_to_plan' or s.conditions for s in changes):
            return None
        repository = self.progress.repository if self.progress else None
        if not repository:
            return None
        now = self.today()
        current = parse_term(term_context(now)['current_term_id'] or f'summer-{now.year}')
        steps, completed, additions, already, past = [], [], [], [], []
        seen = set()
        for step in changes:
            matches = repository.find(context['program_id'], step.course_query, context.get('selected_course_id') if step.course_query == 'selected' else None)
            if len(matches) != 1:
                return {'reply': 'Which course do you mean? Please give a unique catalog course code.'}
            course = matches[0]
            cid, code = course['course_id'], course['code']
            if cid in seen:
                continue
            seen.add(cid)
            target = step.destination
            if target is None:
                return {'reply': 'Which planner semester or calendar term should I use?'}
            if target.kind == 'calendar_term':
                term = parse_term(f'{target.season}-{target.year}')
            elif target.kind == 'relative_term':
                term = parse_term(term_context(now)['next_term_id']) if target.relation == 'next' else current
            else:
                start = planner_start(context)
                if not start:
                    return {'reply': 'Set your starting term in the Planner first.'}
                term = slot_term(start, target.number)
            is_past = term.index < current.index
            if is_past:
                past.append(self.term_label(term.id))
            if cid in context['completed_course_ids']:
                already.append(f'{code} is already marked completed.' if is_past else
                               f"{code} is already marked completed, so I won't add it to a semester.")
            elif is_past:
                completed.append(code)
                steps.append(dict(kind='mark_course_completed', course_query=code))
            else:
                label = self.term_label(term.id)
                planned = next((p for p in context.get('plan') or [] if p['course_id'] == cid), None)
                where = Progress.term_label(planned['semester_slot'], context) if planned else label
                additions.append(f'Add {code} to {label}' if where == label else f'Move {code} from {where} to {label}')
                steps.append(step.model_copy(update={'course_query': code}).model_dump())
        if completed and 'mark_course_completed' not in context.get('capabilities', []):
            return {'reply': 'What-if Major is read-only. Exit What-if before making changes.'}
        lines = list(dict.fromkeys(already))
        if past:
            labels = list(dict.fromkeys(past))
            lines += [" and ".join(labels) + (" has" if len(labels) == 1 else " have") + " already passed, so I won't place courses there. "
                      'Past semesters are filled in when you upload your transcript PDF on the Account page.']
        if completed:
            pronoun = 'it' if len(completed) == 1 else 'these'
            lines += [f'I can mark {pronoun} as completed instead:', *[f'- {code}' for code in completed]]
        lines += [f'- {text}' for text in additions]
        if not steps:
            return {'reply': '\n'.join(lines)}
        if not completed:
            if len(steps) == 1 and not already:
                return {'reply': '', 'direct_steps': [StudentActionIntent.model_validate(steps[0]).execution_step()]}
            question = '\n'.join([*lines, '', 'Save these changes? Reply yes to save.'])
            return self.confirmation(context, question, {'steps': steps}, code_plan=True)
        question = (('Mark it completed?' if len(completed) == 1 else 'Mark them completed?') if not additions else 'Save these changes?') + ' Reply yes to save.'
        text = '\n'.join([*lines, '', question])
        result = self.confirmation(context, text, {'steps': steps}, code_plan=True)
        return result

    def find_and_add(self, form, menu, context):
        from .plan_builder import planner_start
        from .course_action_agent import valid_slot
        from .web_contracts import semester_slot

        term = self.term(form, '') or term_context(self.today())['next_term_id']
        published = term in self.tables().sections
        if not self.progress:
            return {'reply': 'I could not check your completed and planned courses. Please try again.'}
        summary = self.progress.summarize(context)
        excluded = summary['completed'] | summary['implied'] | set(summary['planned'])
        codes = {row['code'] for cid, row in summary['courses'].items() if cid in excluded}
        courses = [c for c in self.tables().courses_for(form.requirements, form.match, term if published else None)
                   if (not published or not c['full']) and c['code'] not in codes]
        label = self.label(form.requirements, menu, form.match)
        if not courses:
            return {'reply': f'No open course for {label} in {self.term_label(term)} remains after excluding completed, assumed-done and already-planned courses. Nothing was added.'}
        start = planner_start(context)
        if not start:
            return {'reply': 'Set your starting term in the Planner so I can place the course in the right semester.'}
        slot = semester_slot(start, parse_term(term))
        if context.get('term_to_slot', {}).get(term, slot) != slot:
            return {'reply': 'Your term mapping disagrees with the starting term. Refresh your Planner before adding this course.'}
        if not valid_slot(slot, context) or type(slot) is not int:
            return {'reply': 'That term is outside your existing numbered planner range. Extend the Planner first.'}
        best = max(courses, key=lambda c: (c['open_seats'], c['open_sections'])) if published else courses[0]
        question = f"Add {best['code']} to {self.term_label(term)}? Reply yes to save."
        result = self.confirmation(context, question, {'steps': [
            {'kind': 'add_course_to_plan', 'course_query': best['code'],
             'destination': {'kind': 'calendar_term', **parse_term(term).model_dump()}}]}, code_plan=True)
        pick = form.model_copy(update={'type': 'recommend_from_list'})
        options = (self.term_list(pick, form.requirements, label, term, courses) if published else
                   self.catalog_list(pick, [], menu, label, courses=courses[:4]) + '\n\n' +
                   f'Offerings for {self.term_label(term)} are not published yet, so I could not check seats.')
        result['reply'] = options + '\n\n' + question
        return result

    def section_placement(self, course_ids, context):
        from .degree_progress import Progress

        planned = next((p for p in context.get('plan', []) if len(course_ids) == 1 and p['course_id'] == course_ids[0]), None)
        return {'slot': planned['semester_slot'], 'label': Progress.term_label(planned['semester_slot'], context)} if planned else None

    def select_sections(self, form, context, named=False):
        if 'set_course_sections' not in context.get('capabilities', []):
            return {'reply': 'This browser cannot save section selections. No courses or sections were changed.'}
        code, term = self.course_code(form.course), self.term(form, '')
        if not code or not term:
            return {'reply': 'Which course and term should I select sections for?'}
        course_ids = self.matching_course_ids(code, context)
        if any(cid in context.get('completed_course_ids', []) for cid in course_ids):
            return {'reply': f"{code} is already marked completed, so I won't add it or select a section."}
        source = self.section_placement(course_ids, context)
        label = self.term_label(term)
        where = source['label'] if source else None
        moving = bool(where and where != label)
        if moving and not named:
            return {'reply': 'The course is planned in another term. Ask to move it before selecting these sections.'}
        if term not in self.tables().sections:
            return {'reply': self.term_missing(term)}
        rows = self.sections_of(code, term)
        if not rows:
            return {'reply': f'No {self.term_label(term)} sections of {code} are listed.'}
        chosen = []
        for number in dict.fromkeys(form.section_numbers):
            matches = [r for r in rows if number in (r.get('sectionNumber'), r.get('classNumber'))]
            if len(matches) != 1:
                return {'reply': f'Which published section of {code} do you mean? Section {number} is unknown or ambiguous.\n\n' + self.section_table(rows)}
            chosen.append(matches[0])
        components = {r['component'] for r in rows}
        if len({r['component'] for r in chosen}) != len(chosen):
            return {'reply': 'Choose exactly one section for each component.\n\n' + self.section_table(rows)}
        missing = components - {r['component'] for r in chosen}
        if missing:
            open_rows = [r for r in rows if r['component'] in missing and (r.get('openSeats') or 0) > 0]
            text = f"Which {' and '.join(sorted(missing))} section of {code} should I select?"
            return {'reply': text + (' Open sections:\n\n' + self.section_table(open_rows) if open_rows else ' No open sections are listed for those components.')}
        details = [f"section {r['sectionNumber']} (#{r['classNumber']}, {meetings(r.get('days'), r.get('times'))}, "
                   + (', '.join(r.get('instructors') or []) or r.get('instructorText') or 'Staff') + ')' for r in chosen]
        sections = ' and '.join(details)
        question = (f'Select {sections} for {code} in {label}?' if where == label
                    else f'Move {code} from {where} to {label} and select {sections}?' if moving
                    else f'Add {code} to {label} and select {sections}?')
        question += ' Reply yes to save.'
        return self.confirmation(context, question, {'query': code, 'section_term': term,
                                 'section_numbers': [r['classNumber'] for r in chosen]},
                                 code_sections=True, **({'move_from': source} if moving else {}))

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

    def catalog_list(self, form, keys, menu, label, courses=None):
        if courses is None:
            courses = self.tables().courses_for(keys, form.match)
        pick = ([f"**Best bet: {courses[0]['code']}**: a verified catalog option for {label}. "
                 'Check its prerequisites and sections for your term.', '']
                if form.type == 'recommend_from_list' and courses else [])
        if not keys:
            return '\n'.join([*pick, *[f"- **{c['code']}**: {c.get('title') or self.title(c['code']) or 'title not listed'}" for c in courses]])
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
            return '\n'.join([*pick, *lines])
        n = len(courses)
        if not n:
            if len(keys) > 1:
                return 'No single listed catalog course satisfies this combination. Options by requirement:\n\n' + '\n\n'.join(
                    self.catalog_list(form, [k], menu, self.label([k], menu, form.match)) for k in keys)
            return f"**{label}**: SJSU's catalog descriptions don't name any course for this requirement."
        lines = [f'{n} courses say in their SJSU catalog description that they satisfy {label}. '
                 'To see which have sections, ask with a term (for example Spring 2027).', '']
        lines += [f"- **{c['code']}**: {c['title'] or self.title(c['code']) or 'title not listed'}" for c in courses[:LIST_LIMIT]]
        if n > LIST_LIMIT:
            lines.append(f'- …and {n - LIST_LIMIT} more.')
        return '\n'.join([*pick, *lines])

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
        if context and self.is_completed(code, context):
            lines = [f'{code} is already marked completed.', '', *lines]
        rated = [r for r in ratings if r['status'] == 'ok']
        summary = rating_summary([{'status': 'ok', 'data': {'professor_ratings': rated}}]) if rated else None
        lines += ['', summary] if summary else ['', 'No instructor ratings are available for these sections.']
        return '\n'.join(lines + ['', self.schedule_footer(term)])

    def matching_course_ids(self, code, context):
        repository = self.progress.repository if self.progress else None
        return [c['course_id'] for c in repository.find(context['program_id'], code)] if repository else []

    def is_completed(self, code, context):
        return any(cid in context.get('completed_course_ids', []) for cid in self.matching_course_ids(code, context))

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

    @staticmethod
    def open_requirements(summary):
        return [{'id': f'open-{i}', 'label': slot['label']}
                for i, slot in enumerate(summary['slots']) if not slot['covered_by']]

    def remaining_recommendations(self, form, menu, message, program, preferences, context=None):
        from .degree_progress import slot_matches, slot_category

        summary = self.progress.summarize(context)
        catalog = self.progress.catalog(program)
        items = [item for group in catalog['requirementGroups'] for item in group['items'] if not item.get('courseId')]
        excluded = summary['completed'] | summary['implied'] | set(summary['planned'])
        required = {r['id'] for r in summary['required']}
        candidates = [c for cid, c in summary['courses'].items() if cid not in excluded]
        tags = {c['code']: self.designations_of(c['code']) for c in candidates}
        term = self.term(form, '')
        if term and term not in self.tables().sections:
            return self.term_missing(term)
        lines, seen, recommended = [], set(), set()
        for slot in self.open_requirements(summary):
            item = items[int(slot['id'].split('-')[1])]
            if form.remaining_scope == 'selected' and slot['id'] not in form.requirements:
                continue
            if form.remaining_scope == 'ge' and slot_category(item) != 'ge':
                continue
            label = slot['label']
            if label in seen:
                continue
            seen.add(label)
            courses = sorted((c for c in candidates if slot_matches(c, item, catalog, required, tags[c['code']])),
                             key=lambda c: c['code'])
            lines += [f'### {label}', '']
            if term:
                offered = {e['courseCode'] for e in self.tables().sections.get(term, [])
                           if not form.open_only or (e.get('openSeats') or 0) > 0}
                courses = [c for c in courses if c['code'] in offered]
            if courses:
                best = next((c for c in courses if c['code'] not in recommended), None)
                shown = courses[:4]
                if best:
                    recommended.add(best['code'])
                    shown = [best, *[c for c in courses if c['code'] != best['code']][:3]]
                pick = form.model_copy(update={'type': 'recommend_from_list' if best else 'requirement_list'})
                text = self.catalog_list(pick, [], menu, label, courses=shown)
                lines += [text, '']
            else:
                lines += [f"No {'offered' if term else 'listed catalog'} courses remain for this requirement after excluding completed, assumed-done and planned courses.", '']
        if not lines:
            lines = ['No open requirements remain in this selection.', '']
        if not term:
            lines += ['Add a term (for example Spring 2027) to see open sections.']
        return '\n'.join(lines).strip()

    def degree_progress(self, form, menu, message, program, preferences, context=None):
        summary = self.progress.summarize(context)
        required = summary['required']
        done = [r for r in required if r['status'] == 'completed']
        assumed = [r for r in required if r['status'] == 'assumed']
        planned = sorted((r for r in required if r['status'] == 'planned'), key=lambda r: self.term_order(r['term']))
        missing = [r for r in required if r['status'] == 'missing']
        lines = [f"**What’s left in your {summary['program']} degree**, based on your completed courses and your plan.", '',
                 f'**Required courses ({len(required)}):** {len(done)} completed, {len(assumed)} assumed done, {len(planned)} in your plan, {len(missing)} not in your plan yet.']
        if missing:
            lines += ['', '**Not in your plan yet:**'] + [f"- **{r['code']}**: {r['title'] or self.title(r['code']) or 'title not listed'}" for r in missing]
        if planned:
            lines += ['', '**In your plan:**'] + [f"- **{r['code']}**: {r['title'] or self.title(r['code'])} ({r['term']})" for r in planned]
        if done:
            lines += ['', '**Completed:** ' + ', '.join(r['code'] for r in done)]
        if assumed:
            lines += ['', '**Assumed done** (prerequisites of courses you completed):']
            lines += [f"- **{r['code']}** (needed for {r['because']})" for r in assumed]
            lines += ['', 'You can mark these completed in the Planner to keep your record exact.']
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
        missing = [r for r in summary['required'] if r['status'] == 'missing']
        imported = term in tables.sections
        ready, blocked, not_offered = [], [], []
        together = {}
        for r in missing:
            needs, corequisites = self.progress.prerequisites_missing(context, summary, r['id'], term, with_corequisites=True)
            together[r['id']] = ' (take together with ' + ', '.join(corequisites) + ')' if corequisites else ''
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
                lines.append(f"- **{r['code']}**: {r['title'] or self.title(r['code'])}{status}{together[r['id']]}")
        elif missing:
            lines.append(f'None of your remaining required courses are both offered in {label} and have their prerequisites met.')
        elif any(r['status'] == 'planned' for r in summary['required']):
            lines = ['All your remaining required courses are already in your plan.']
        else:
            lines = ['You have no remaining required courses to add.']
        if in_term:
            lines += ['', f'**Already in your plan for {label}:** ' + ', '.join(in_term)]
        if blocked:
            lines += ['', '**Prerequisites not met yet:**'] + [f"- **{r['code']}** (needs {', '.join(n)}){together[r['id']]}" for r, n in blocked[:8]]
        if not_offered:
            lines += ['', f'**Not offered in {label}:** ' + ', '.join(r['code'] for r in not_offered)]
        gaps = self.open_slots(summary['slots'])
        if gaps:
            lines += ['', '**Requirements you could also fill:** ' + ' · '.join(gaps)
                      + '. Ask me to suggest classes for these areas.']
        if missing:
            if imported:
                lines += ['', self.schedule_footer(term)]
            else:
                lines += ['', f'SJSU hasn’t published the {label} schedule in Course Radar yet, so offerings are not checked.']
        return '\n'.join(lines)

