"""Deterministic proposals only; the existing confirmation/executor saves each course."""
from collections import defaultdict

from .answers import Answers
from .plan_changes import prerequisite_issues
from .requirement_query import term_context
from .web_contracts import parse_term, slot_term


def planner_start(context):
    if context.get('starting_term'):
        return context['starting_term']
    for term, slot in sorted((context.get('term_to_slot') or {}).items()):
        if parse_term(term).season in ('spring', 'fall'):
            return slot_term(term, 2 - slot).id
    return None


def build_plan(progress, sections, context, form, today):
    summary = progress.summarize(context)
    remaining = {r['id']: r for r in summary['required'] if r['status'] == 'missing'}
    if not remaining:
        gaps = Answers.open_slots(summary['slots'])
        lines = ['All your remaining required courses are already in your plan.', '', '**Still to choose**']
        lines += [f'- {label}' for label in gaps] or ['None.']
        if gaps:
            lines += ['', 'Ask me to suggest classes for these areas.']
        return {'reply': '\n'.join(lines)}
    rules = progress.repository.prerequisite_rules(context['program_id']) if progress.repository else []
    first = parse_term(form.starting_term or form.term or term_context(today)['next_term_id'])
    if first.season not in ('spring', 'fall'):
        return {'reply': 'Choose a Spring or Fall starting term for these courses.'}
    start = planner_start(context)
    if not start:
        return {'reply': 'Set your starting term in the Planner so I can place courses in the right semesters.'}
    if any(parse_term(term).season in ('spring', 'fall') and slot_term(start, slot).id != parse_term(term).id
           for term, slot in (context.get('term_to_slot') or {}).items()):
        return {'reply': 'Your term mapping disagrees with the starting term. Refresh your Planner before building these courses.'}
    slots = context.get('semester_slots')
    if slots is None:
        slots = range(1, context.get('semester_count', 0) + 1)
    terms = sorted(((slot_term(start, slot), slot) for slot in slots), key=lambda pair: pair[0].index)
    terms = [(term, slot) for term, slot in terms if term.index >= first.index]
    if form.horizon == 'next_term':
        terms = [(term, slot) for term, slot in terms if term.id == first.id]
    trial = {**context, 'starting_term': start,
             'completed_course_ids': sorted(summary['completed'] | summary['implied']),
             'plan': [dict(p) for p in context.get('plan') or []]}
    unlocks, grouped = defaultdict(set), defaultdict(list)
    for rule in rules:
        if rule['course_id'] in remaining:
            unlocks[rule['required_id']].add(rule['course_id'])
            grouped[(rule['course_id'], rule['group_key'])].append(rule)

    def priority(cid):
        row = remaining[cid]
        return (row.get('recommendedSemester') or 1000, -len(unlocks[cid]), row['code'])

    def units(cid):
        return float(summary['courses'][cid].get('units') or 0)

    def offered(cid, term):
        return term not in sections or any(r['courseCode'] == summary['courses'][cid]['code'] for r in sections[term])

    def trial_with(ids, slot):
        return {**trial, 'plan': trial['plan'] + [
            {'course_id': cid, 'semester_slot': slot, 'status': 'planned'} for cid in ids]}

    def bundle_for(cid, slot):
        # Include mutually dependent corequisites together, then validate the entire bundle.
        bundle = {cid}
        while True:
            issues = prerequisite_issues(trial_with(bundle, slot), rules)
            added = set()
            for course, group in sorted(issues):
                if course not in bundle:
                    continue
                members = grouped[(course, group)]
                candidates = {r['required_id'] for r in members
                              if r['corequisite'] and not r['manual_review'] and r['required_id'] in remaining}
                if all(r['operator'] == 'OR' for r in members):
                    candidates = set(sorted(candidates, key=priority)[:1])
                added |= candidates - bundle
            if not added:
                return sorted(bundle, key=priority)
            bundle |= added

    placed, rows = [], []
    for term, slot in terms:
        existing = [p['course_id'] for p in trial['plan'] if p['semester_slot'] == slot]
        used = sum(units(cid) for cid in existing)
        term_courses = []
        for cid in sorted(list(remaining), key=priority):
            if cid not in remaining:
                continue
            bundle = bundle_for(cid, slot)
            if any(not offered(c, term.id) for c in bundle):
                continue
            if used + sum(units(c) for c in bundle) > form.unit_target:
                continue
            proposed = trial_with(bundle, slot)
            if any(course in bundle for course, _ in prerequisite_issues(proposed, rules)):
                continue
            trial = proposed
            for c in bundle:
                placed.append((remaining.pop(c), slot))
                term_courses.append(summary['courses'][c]['code'])
                used += units(c)
        if term_courses:
            rows.append((term, ', '.join(term_courses), used))

    lines = ['| Term | Courses | Units |', '| --- | --- | --- |'] if rows else []
    lines += [f'| {t.season.title()} {t.year} | {codes} | {n:g} |' for t, codes, n in rows]
    if remaining:
        lines += ['', '**Not placed**']
    for cid in sorted(remaining, key=priority):
        possible = [(term, slot) for term, slot in terms if offered(cid, term.id)]
        if terms and not possible:
            reason = 'not offered in the available semesters'
        elif possible and all(any(c in bundle_for(cid, slot) for c, _ in prerequisite_issues(
                trial_with(bundle_for(cid, slot), slot), rules)) for _, slot in possible):
            reason = 'prerequisite not reachable in time'
        else:
            reason = 'no room left in existing semesters; add a semester in the Planner'
        lines.append(f"- {remaining[cid]['code']}: {reason}.")
    lines += ['', '**Still to choose**']
    gaps = Answers.open_slots(summary['slots'])
    lines += [f'- {label}' for label in gaps] or ['None.']
    if gaps:
        lines += ['', 'Ask for one, for example "GE Area 6 classes in Spring 2027", to see options.']
    unpublished = [f'{t.season.title()} {t.year}' for t, _ in terms if t.id not in sections]
    if unpublished:
        lines += ['', 'Offerings are not published yet for ' + ', '.join(unpublished) + '; offerings are not checked for those terms.']
    if rows and context.get('plan'):
        lines += ['', 'Courses lists additions; Units includes courses already planned in each term.']
    if not placed:
        return {'reply': '\n'.join(lines)}
    selection = 'this course' if len(placed) == 1 else f'these {len(placed)} courses'
    question = f'Add {selection} to your plan? Reply yes to save, or tell me what to change.'
    lines += ['', question]
    return {'reply': '\n'.join(lines), 'pending_clarification': {
        'kind': 'open_request', 'program_id': context['program_id'], 'asked_by': 'code',
        'missing': 'confirmation', 'question': question, 'code_plan': True,
        'draft': {'steps': [{'kind': 'add_course_to_plan', 'course_query': row['code'],
                             'destination': {'kind': 'numbered_semester', 'number': slot}}
                            for row, slot in placed]}}}
