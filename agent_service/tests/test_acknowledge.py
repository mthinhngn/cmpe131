"""Offline safety checks through the production graphs and real interrupt/resume."""
import copy
import logging
import socket
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from agent_service.assistant_graph import create_assistant_graph
from agent_service.contracts import BrowserContext
from agent_service.course_action_agent import create_course_action_agent
from agent_service.graph import request_state
from agent_service.understanding import understand


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ('OPENAI_API_KEY', 'GROQ_API_KEY', 'LANGFUSE_PUBLIC_KEY',
                 'LANGFUSE_SECRET_KEY', 'LANGCHAIN_API_KEY', 'LANGSMITH_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('LANGCHAIN_TRACING_V2', 'false')
    monkeypatch.setenv('LANGSMITH_TRACING', 'false')

    def forbidden(*args, **kwargs):
        raise AssertionError('Network access is forbidden in acknowledgement tests')

    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(socket, 'getaddrinfo', forbidden)


class NoCalls:
    def with_structured_output(self, *args, **kwargs):
        return self

    def invoke(self, *args, **kwargs):
        raise AssertionError('Unexpected model or web call')


class Repository:
    def find(self, program, query, course_id=None):
        cid = query.replace(' ', '').lower()
        assert cid in ('cmpe131', 'cmpe142')
        return [{'course_id': cid, 'code': 'CMPE ' + cid[4:],
                 'title': 'Synthetic course', 'program_id': program}]


def entry(cid, slot, status='planned'):
    return {'course_id': cid, 'semester_slot': slot, 'status': status}


def context():
    return BrowserContext(
        program_id='computer-engineering', page='/planner', revision='synthetic-v1',
        starting_term='fall-2024', semester_count=8,
        capabilities=['apply_plan_changes', 'set_course_sections', 'mark_course_completed'],
        plan=[entry('cmpe131', 6), entry('cmpe142', 7, 'in-progress')],
    ).model_dump()


def execution_step(kind, query='CMPE 131', slot=None):
    return dict(kind=kind, course_query=query, semester_slot=slot, term=None,
                read_tools=[], code_built_plan=True)


def suspended_graph(kind):
    before = context()
    if kind == 'replace':
        # Semester 6 is Spring 2028, outside the fixed date's calendar lookup window.
        before['starting_term'] = 'fall-2025'
        before['plan'] = before['plan'][:1]
    config = {'configurable': {'thread_id': str(uuid4())}}
    state = request_state('Synthetic planner request', before)
    repository, no_calls = Repository(), NoCalls()
    if kind in ('swap', 'replace', 'sections'):
        decision = dict(kind='course_action', group='none', course_queries=[])
        if kind == 'sections':
            decision.update(query='CMPE 131', section_term='spring-2027', section_numbers=['12345'])
        else:
            decision.update(group=kind, steps=[
                dict(kind='move_course_in_plan' if kind == 'swap' else 'remove_course_from_plan',
                     course_query='CMPE 131', source={'kind': 'numbered_semester', 'number': 6},
                     **({'destination': {'kind': 'numbered_semester', 'number': 7}} if kind == 'swap' else {})),
                dict(kind='move_course_in_plan' if kind == 'swap' else 'add_course_to_plan',
                     course_query='CMPE 142', destination={'kind': 'numbered_semester', 'number': 6},
                     **({'source': {'kind': 'numbered_semester', 'number': 7}} if kind == 'swap' else {})),
            ])

        def sections(term):
            return {'status': 'available', 'term': term, 'sourceUrl': 'https://www.sjsu.edu/classes/',
                    'offerings': [{'courseCode': 'CMPE 131', 'component': 'LEC', 'classNumber': '12345',
                                   'days': 'MW', 'times': '9:00AM-10:00AM'}]}

        advisor = SimpleNamespace(run=lambda _: {'kimi_decision': decision})
        graph = create_assistant_graph(repository, advisor, no_calls, action_model=no_calls,
                                       sections=sections, today=lambda: date(2026, 12, 2))
    else:
        if kind == 'add_course_to_plan':
            before['plan'] = before['plan'][1:]
        state['steps'] = [execution_step(kind, slot=5 if kind in ('add_course_to_plan', 'move_course_in_plan') else None)]
        graph = create_course_action_agent(repository, no_calls, no_calls,
                                           checkpointer=InMemorySaver(), today=lambda: date(2026, 12, 2))
    output = graph.invoke(state, config)
    assert '__interrupt__' in output, output.get('reply')
    action = output['__interrupt__'][0].value['action']
    expected_kind = 'apply_plan_changes' if kind in ('swap', 'replace') else 'set_course_sections' if kind == 'sections' else kind
    assert action['kind'] == expected_kind
    if expected_kind == 'apply_plan_changes':
        assert action['operation'] == kind
    assert not output['reply']
    assert not output['outcomes']
    return graph, config, output, action


def acknowledgement(output, action):
    after = copy.deepcopy(output['app_context'])
    changes = action['changes'] if action['kind'] == 'apply_plan_changes' else [action]
    for change in changes:
        kind, cid = change['kind'], change['course_id']
        if kind == 'set_course_sections':
            after['selected_sections'][change['term']] = change['class_numbers']
        elif kind == 'mark_course_completed':
            after['completed_course_ids'].append(cid)
        elif kind == 'add_course_to_plan':
            after['plan'].append(entry(cid, change['semester_slot']))
        elif kind == 'remove_course_from_plan':
            after['plan'] = [p for p in after['plan'] if p['course_id'] != cid]
        else:
            next(p for p in after['plan'] if p['course_id'] == cid)['semester_slot'] = change['semester_slot']
    after['revision'] = 'synthetic-v2'
    return dict(action_id=action['action_id'], tool_call_id=action['tool_call_id'],
                status='succeeded', code='ok', message='Synthetic browser receipt', context=after)


KINDS = ['swap', 'replace', 'sections', 'add_course_to_plan', 'move_course_in_plan',
         'remove_course_from_plan', 'mark_course_completed']
SUCCESS = ('applied and verified', 'Added ', 'Moved ', 'Removed ', 'Marked ')


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('fault', ['action_id', 'tool_call_id', 'failed', 'context'])
def test_invalid_acknowledgement_never_reports_success(kind, fault):
    graph, config, output, action = suspended_graph(kind)
    receipt = acknowledgement(output, action)
    if fault in ('action_id', 'tool_call_id'):
        receipt[fault] = 'wrong-id'
        with pytest.raises(ValueError, match='Mismatched'):
            graph.invoke(Command(resume=receipt), config)
        final = graph.get_state(config).values
        assert not final.get('reply')
        assert not final.get('outcomes')
        assert not final.get('action_result')
        assert final['app_context'] == output['app_context']
        assert not any(m.type == 'ai' and m.content for m in final['messages'])
    else:
        if fault == 'failed':
            receipt['status'] = 'failed'
        else:
            # A valid-shaped unchanged context has not established the requested change.
            receipt['context'] = copy.deepcopy(output['app_context'])
            receipt['context']['revision'] = 'synthetic-v2'
        final = graph.invoke(Command(resume=receipt), config)
        assert final['error']
        assert not final['pending_action']
        assert not any(o['status'] == 'succeeded' for o in final['outcomes'])
        assert not any(text in final['reply'] for text in SUCCESS)
        assert not any(m.type == 'ai' and any(text in str(m.content) for text in SUCCESS)
                       for m in final['messages'])


@pytest.mark.parametrize('kind', KINDS)
def test_valid_acknowledgement_reports_verified_success(kind):
    graph, config, output, action = suspended_graph(kind)
    receipt = acknowledgement(output, action)
    final = graph.invoke(Command(resume=receipt), config)
    assert not final['error']
    assert final['app_context'] == receipt['context']
    assert not final['pending_action']
    assert len(final['outcomes']) == 1
    assert final['outcomes'][0]['status'] == 'succeeded'
    assert final['outcomes'][0]['action_id'] == action['action_id']
    assert any(text in final['reply'] for text in SUCCESS)


def test_classifier_failure_logs_only_exception_type(caplog):
    class BrokenJudge:
        def invoke(self, messages):
            raise TimeoutError('PRIVATE provider message must never be logged')

    with caplog.at_level(logging.WARNING, logger='course-radar-agent'):
        assert understand('Synthetic question', [], None, BrokenJudge()) is None
    records = [r for r in caplog.records if r.name == 'course-radar-agent']
    assert len(records) == 1
    assert records[0].getMessage() == 'Classifier unavailable (TimeoutError).'
    assert records[0].args == ('TimeoutError',)
    assert records[0].exc_info is None
    assert 'PRIVATE' not in caplog.text
    assert 'provider message' not in caplog.text
