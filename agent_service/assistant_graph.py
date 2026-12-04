"""One advisor loop with shared action preparation and verified browser acknowledgements."""
import copy
from langchain_core.messages import AIMessage
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import interrupt
from .agent import AgentState
from .kimi_contracts import KimiDecision
from .course_action_agent import create_course_action_agent, partial_failure_reply, valid_slot
from .degree_progress import Progress
from .interpretation import ActionIntent
from .kimi_budget import BudgetExhausted, ensure_time
from .plan_builder import planner_start
from .plan_changes import prepare_group, verify_group
from .section_actions import prepare_sections
from .web_contracts import parse_term, semester_slot


def create_assistant_graph(repository, advisor, web_agent, *, action_model, sections=None, today=None):
    from .schedule_data import read_sections
    sections = sections or read_sections
    child = create_course_action_agent(repository, action_model, web_agent, **({'today': today} if today else {}))

    def route(state):
        decision = state['kimi_decision']
        if state.get('error') or decision['kind'] != 'course_action':
            return 'respond'
        if decision.get('group', 'none') != 'none' or decision.get('section_numbers'):
            return 'prepare'
        return 'course_action' if state.get('steps') else 'respond'

    def prepare_impl(state):
        d, ctx = KimiDecision.model_validate(state['kimi_decision']), state['app_context']
        if d.group != 'none':
            action = prepare_group(repository, action_model, web_agent, d, ctx, today)
        else:
            matches = repository.find(ctx['program_id'], d.query)
            if len(matches) != 1 or not d.section_term:
                raise ValueError('Specify one course and section term')
            course = matches[0]
            if course['course_id'] in ctx.get('completed_course_ids', []):
                raise ValueError(f"{course['code']} is already marked completed, so I won't add it or select a section.")
            action = prepare_sections(course, d, ctx, sections(d.section_term))
            planned = next((p for p in ctx.get('plan', []) if p['course_id'] == course['course_id']), None)
            label = d.section_term.replace('-', ' ').title()
            where = Progress.term_label(planned['semester_slot'], ctx) if planned else None
            elsewhere = where and where != label
            moves = [s for s in state.get('steps', []) if s['kind'] == 'move_course_in_plan' and s.get('move_from')]
            if moves and not state.get('outcomes'):
                expected = {'slot': planned['semester_slot'], 'label': where} if planned else None
                if len(moves) != 1 or moves[0]['move_from'] != expected:
                    raise ValueError('The planned course or its semester changed. Ask again to confirm the updated change.')
            # The loop adds a move step only when the student named this term. Never move twice in one request.
            if elsewhere and (state.get('outcomes') or not any(
                    s['course_query'] == course['code'] and s['term'] == label for s in moves)):
                raise ValueError('The course is planned in another term. Ask to move it before selecting these sections.')
            if not planned or elsewhere:
                start = planner_start(ctx)
                if not start:
                    raise ValueError('Set your starting term in the Planner before selecting sections.')
                slot = semester_slot(start, parse_term(d.section_term))
                if ctx.get('term_to_slot', {}).get(d.section_term, slot) != slot:
                    raise ValueError('Refresh your Planner: the term mapping disagrees with the starting term.')
                if not valid_slot(slot, ctx):
                    raise ValueError('Extend your Planner to include that term before selecting sections.')
                # Course Action turns an add of a course planned elsewhere into a verified move.
                step = ActionIntent(kind='add_course_to_plan', course_query=course['code'],
                                    destination={'kind': 'numbered_semester', 'number': slot})
                return {'pending_action': None, 'steps': [{**step.execution_step(), 'code_built_plan': True}],
                        'action_index': 0}
        ensure_time()
        return {'pending_action': action}

    def prepare(state):
        try:
            return prepare_impl(state)
        except BudgetExhausted:
            raise
        except ValueError as exc:
            return {'error': str(exc), 'reply': str(exc), 'pending_action': None}

    def acknowledge(state):
        action = state['pending_action']
        result = interrupt({'action': action})
        if result.get('action_id') != action['action_id'] or result.get('tool_call_id') != action['tool_call_id']:
            raise ValueError('Mismatched action acknowledgement')
        from .contracts import BrowserContext
        after = BrowserContext.model_validate(result['context']).model_dump()
        before = state['app_context']
        if result.get('status') != 'succeeded':
            reason = result.get('message') or 'The browser rejected the change.'
            return {'error': reason, 'reply': reason, 'pending_action': None}
        if action['kind'] == 'apply_plan_changes':
            valid = verify_group(before, after, action)
        else:
            expected = copy.deepcopy(before)
            expected.setdefault('selected_sections', {})[action['term']] = action['class_numbers']
            expected.pop('revision', None)
            actual = copy.deepcopy(after); actual.pop('revision', None)
            valid = expected == actual
        if not valid:
            return {'error': 'Browser postconditions did not match; outcome is unconfirmed.', 'reply': 'The reported change could not be verified. Refresh your plan before continuing.', 'pending_action': None}
        text = 'The course swap/replacement was applied and verified.' if action['kind'] == 'apply_plan_changes' else 'The weekly section selection was applied and verified.'
        moved = next((o for o in state.get('outcomes', []) if o.get('kind') == 'move_course_in_plan' and o['status'] == 'succeeded'), None)
        if moved:
            text = (f"Moved {moved['course_code']} from {Progress.term_label(moved['previous_semester_slot'], after)} "
                    f"to {Progress.term_label(moved['semester_slot'], after)}. {text}")
        return {'reply': text, 'app_context': after, 'pending_action': None,
                'outcomes': [*state.get('outcomes', []), {'action_id': action['action_id'], 'status': 'succeeded'}]}

    def respond(state):
        text = state.get('reply') or state.get('error') or 'Please specify the course, semester, or section you want to work with.'
        if state.get('error') and state['kimi_decision'].get('section_numbers'):
            text = partial_failure_reply(state, state['error']) or text
        return {'reply': text, 'messages': [AIMessage(content=text)]}

    def after_course_action(state):
        if state['kimi_decision'].get('section_numbers') and any(
            outcome.get('kind') in ('add_course_to_plan', 'move_course_in_plan') and outcome['status'] == 'succeeded'
            for outcome in state.get('outcomes', [])
        ) and not state.get('error'):
            return 'prepare'
        return END

    g = StateGraph(AgentState)
    for name, node in [('advise', advisor.run), ('prepare', prepare), ('acknowledge', acknowledge), ('respond', respond), ('course_action', child)]:
        g.add_node(name, node)
    g.add_edge(START, 'advise'); g.add_conditional_edges('advise', route)
    g.add_conditional_edges('prepare', lambda s: 'respond' if s.get('error') else 'acknowledge' if s.get('pending_action') else 'course_action')
    g.add_edge('acknowledge', 'respond')
    g.add_conditional_edges('course_action', after_course_action); g.add_edge('respond', END)
    return g.compile(checkpointer=InMemorySaver())
