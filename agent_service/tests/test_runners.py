"""Offline entry-point tests for the two eval runners and their report files."""
from collections import Counter
from functools import cache, partial
import json
import os
import socket
from types import SimpleNamespace
from unittest.mock import Mock, patch

import psycopg
import psycopg2
import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from agent_service import advisor_loop
from agent_service.evals import grading, replay, report, run_classifier, run_loop, schema


class ScriptedChat(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def tool(name, **args):
    return AIMessage(content='', tool_calls=[{'name': name, 'args': args, 'id': name}])


def scripted_chat(replies):
    return ScriptedChat(responses=[AIMessage(content=json.dumps(value)) for value in replies]) | RunnableLambda(
        lambda message: json.loads(message.content))


@pytest.fixture
def offline(monkeypatch, tmp_path):
    def denied(*args, **kwargs):
        pytest.fail('Unexpected offline transport', pytrace=False)

    monkeypatch.setattr(socket, 'getaddrinfo', denied)
    monkeypatch.setattr(socket.socket, 'connect', denied)
    monkeypatch.setattr(socket.socket, 'connect_ex', denied)
    monkeypatch.setattr(psycopg, 'connect', denied)
    monkeypatch.setattr(psycopg2, 'connect', denied)
    out = tmp_path / 'out'
    counter = out / 'model_calls.json'
    monkeypatch.setattr(schema, 'OUT', out)
    monkeypatch.setattr(replay, 'OUT', out)
    monkeypatch.setattr(replay, 'CallLimit', partial(replay.CallLimit, counter))
    # Replay only reads these snapshots and decodes a fresh value for each lookup.
    # Avoid parsing the same large shared snapshot hundreds of times in a full fake run.
    monkeypatch.setattr(replay, 'load_fixture', cache(replay.load_fixture))
    with patch.dict(os.environ):
        for name in list(os.environ):
            if name.endswith(('_KEY', 'DATABASE_URL')) or name.startswith(('LANGCHAIN', 'LANGSMITH', 'LANGFUSE')):
                os.environ.pop(name)
        for name in ('EVAL_ENV_FILE', 'EVAL_MODEL_CALL_CAP', 'GITHUB_STEP_SUMMARY'):
            os.environ.pop(name, None)
        # The CLI checks for a nonempty string. The fake constructor never uses it.
        os.environ['OPENAI_API_KEY'] = 'offline-placeholder'
        yield SimpleNamespace(out=out, counter=counter)


@pytest.fixture
def cases():
    cases, problems = report.load_cases(schema.EVALS / 'cases.jsonl')
    assert not problems
    return cases


@pytest.fixture
def models(offline, monkeypatch):
    """Script replies below the three classifiers and keep the real model callbacks."""
    fixture = SimpleNamespace(case=None, planner=[AIMessage(content='')], scripted={}, calls=Counter())
    build = replay.build

    def build_for_case(case, mode):
        fixture.case = case
        return build(case, mode)

    def structured(contract, **kwargs):
        case = fixture.case
        defaults = {
            'AnswerForm': {'type': 'other', **(case.expect_form or {})},
            'ConfirmReply': {'answer': case.expect_confirm or 'other'},
            'RequestUnderstanding': {'needs': ['course_info'], **(case.expect or {})},
            'AnswerVerdict': {'verdict': 'pass', 'action_completion_claims': []},
            'ActionAuthorization': {'intent': 'change', 'matches': True, 'unresolved_conditions': [], 'reason': ''},
        }
        model = scripted_chat(fixture.scripted.get(contract.__name__, [defaults[contract.__name__]]))

        def count(response):
            fixture.calls[contract.__name__] += 1
            return response

        return model | RunnableLambda(count)

    def constructor(**kwargs):
        model = ScriptedChat(responses=fixture.planner)
        return SimpleNamespace(bind_tools=model.bind_tools, with_structured_output=structured)

    monkeypatch.setattr(replay, 'build', build_for_case)
    fixture.constructor = Mock(side_effect=constructor)
    monkeypatch.setattr('langchain_openai.ChatOpenAI', fixture.constructor)
    return fixture


def invoke(layer, config, *args):
    if layer == 1:
        return run_classifier.main(list(args))
    return run_loop.main(['--config', config, *args])


def records(path):
    return [schema.ResultRecord.model_validate_json(line, strict=True)
            for line in path.read_text(encoding='utf8').splitlines()]


def run_one(offline, layer, case_id, config='full'):
    before = set(offline.out.glob('*.partial.jsonl'))
    assert invoke(layer, config, '--case', case_id, '--runs', '1') == 0
    changed, = set(offline.out.glob('*.partial.jsonl')) - before
    record, = records(changed)
    return record


def use_cases(tmp_path, monkeypatch, *cases):
    """Point only the runner's case-list reader at a temporary synthetic suite."""
    source = tmp_path / 'cases.jsonl'
    source.write_text(''.join(case.model_dump_json() + '\n' for case in cases), encoding='utf8')
    monkeypatch.setattr(run_classifier, 'EVALS', tmp_path)
    return source


def test_full_runs_publish_complete_reportable_records(offline, models, cases, tmp_path, capsys):
    source = schema.EVALS / 'cases.jsonl'
    expected = Counter((case_id, run) for case_id in cases for run in (1, 2, 3))
    for layer, config in ((1, 'full'), *((2, config) for config in schema.CONFIGS)):
        target = schema.output_path(layer, config)
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b'prior full results\n')
        assert invoke(layer, config, '--runs', '3') == 0
        found, problems = report.load_records(offline.out, source, layer, config)
        assert not problems
        assert Counter((record.case_id, record.run) for record in found) == expected
        assert not report.check_records(cases, found, (layer,), config)

    runner_output = capsys.readouterr().out
    assert runner_output.count('Wrote ') == 4
    args = ['--cases', str(source), '--results', str(offline.out), '--baseline', str(tmp_path / 'missing.json')]
    # The fake models deliberately miss tasks, including critical cases.
    assert report.main(args) == 1
    assert 'results cannot be trusted' not in capsys.readouterr().out.lower()
    for config in ('no_verifier', 'no_classifier'):
        assert report.main([*args, '--compare', 'full', config]) == 0
        assert 'results cannot be trusted' not in capsys.readouterr().out.lower()


@pytest.mark.parametrize('layer', [1, 2])
@pytest.mark.parametrize('args', [('--case', 'loop_148_187'), ('--runs', '2'), ('--runs', '4')])
def test_partial_runs_keep_prior_results(offline, models, cases, tmp_path, monkeypatch, layer, args):
    use_cases(tmp_path, monkeypatch, cases['loop_148_187'])
    offline.out.mkdir()
    prior = schema.output_path(layer)
    prior.write_bytes(b'prior results\r\n')
    assert invoke(layer, 'full', *args) == 0
    assert prior.read_bytes() == b'prior results\r\n'
    partial_file, = offline.out.glob('*.partial.jsonl')
    assert len(records(partial_file)) == (int(args[1]) if args[0] == '--runs' else 3)


@pytest.mark.parametrize('layer', [1, 2])
@pytest.mark.parametrize('failure', ['crash', 'interrupt', 'changed cases', 'cap', 'counter', 'missing key'])
def test_incomplete_runs_keep_prior_results(offline, models, cases, tmp_path, monkeypatch, layer, failure):
    source = use_cases(tmp_path, monkeypatch, cases['loop_148_187'])
    offline.out.mkdir()
    prior = schema.output_path(layer)
    prior.write_bytes(b'prior results\r\n')
    if failure in ('crash', 'interrupt', 'changed cases'):
        build = replay.build
        entered = 0

        def disrupt(case, mode):
            nonlocal entered
            entered += 1
            if entered == 2:
                if failure == 'crash':
                    raise RuntimeError('synthetic runner crash')
                if failure == 'interrupt':
                    raise KeyboardInterrupt
                source.write_bytes(source.read_bytes() + b'\n')
            return build(case, mode)

        monkeypatch.setattr(replay, 'build', disrupt)
    if failure == 'cap':
        monkeypatch.setenv('EVAL_MODEL_CALL_CAP', '1')
    if failure == 'counter':
        offline.counter.write_text('unreadable counter', encoding='utf8')
    if failure == 'missing key':
        monkeypatch.delenv('OPENAI_API_KEY')

    expected = {'crash': (SystemExit, 'synthetic runner crash'), 'interrupt': (KeyboardInterrupt, None),
                'changed cases': (SystemExit, 'changed during the run'), 'cap': (SystemExit, 'model call was blocked'),
                'counter': (SystemExit, 'model call was blocked'), 'missing key': (SystemExit, 'OPENAI_API_KEY is not set')}
    kind, message = expected[failure]
    with pytest.raises(kind, match=message) as exc:
        invoke(layer, 'full')
    if isinstance(exc.value, SystemExit):
        assert exc.value.code != 0
    assert prior.read_bytes() == b'prior results\r\n'
    if failure in ('crash', 'interrupt'):
        partial_file, = offline.out.glob('*.partial.jsonl')
        assert [record.run for record in records(partial_file)] == [1]
    if failure in ('cap', 'counter'):
        assert models.calls.total() == (1 if failure == 'cap' else 0)
    if failure == 'missing key':
        models.constructor.assert_not_called()


@pytest.mark.parametrize(('setting', 'accepted'), [(None, 2), ('', 2), ('0', 0), ('1', 1), ('invalid', 0)])
def test_model_call_cap(offline, models, monkeypatch, setting, accepted):
    if setting is not None:
        monkeypatch.setenv('EVAL_MODEL_CALL_CAP', setting)
    model = ScriptedChat(responses=[AIMessage(content='first'), AIMessage(content='second')])

    def use_model():
        return [model.invoke('offline').content for _ in range(2)]

    result, error, metrics = replay.metered(use_model)
    assert metrics['model_calls'] == accepted
    assert metrics['model_calls_blocked'] == (accepted < 2)
    if accepted == 2:
        assert result == ['first', 'second'] and error is None
    else:
        assert result is None and error is not None
        assert model.i == accepted
    if accepted:
        assert json.loads(offline.counter.read_bytes()) == {'calls': accepted}
    else:
        assert not offline.counter.exists()


@pytest.mark.parametrize('layer', [1, 2])
def test_dry_run_needs_no_key_and_writes_nothing(offline, models, monkeypatch, layer, capsys):
    monkeypatch.delenv('OPENAI_API_KEY')
    monkeypatch.setenv('EVAL_MODEL_CALL_CAP', '0')
    assert invoke(layer, 'full', '--dry-run') == 0
    assert 'nothing was called or written' in capsys.readouterr().out
    assert not offline.out.exists()
    models.constructor.assert_not_called()


@pytest.mark.parametrize('case_id', ['confirm_172', 'ask_new_question_code_open', 'reply_term_to_advisor',
                                     'reply_yes_other_section', 'template_172', 'loop_148_187'])
def test_layer_one_classifier_arguments_match_production(offline, models, cases, case_id, monkeypatch):
    case = cases[case_id]
    advisor = replay.build(case, 'replay')
    production = {name: Mock(wraps=function) for name, function in (
        ('confirm', advisor.answers.confirm_reply), ('form', advisor.answers.fill), ('understanding', advisor.understander))}
    with patch.object(advisor.answers, 'confirm_reply', production['confirm']), \
            patch.object(advisor.answers, 'fill', production['form']), \
            patch.object(advisor, 'understander', production['understanding']):
        expected, error, _ = replay.metered(advisor.run, replay.turn(case))
    assert expected and not error
    eval_calls = {}
    real_build = replay.build

    def spy_on_eval(case, mode):
        advisor = real_build(case, mode)
        for name, owner, method in [('confirm', advisor.answers, 'confirm_reply'), ('form', advisor.answers, 'fill'),
                                    ('understanding', advisor, 'understander')]:
            spy = Mock(wraps=getattr(owner, method))
            eval_calls[name] = spy
            setattr(owner, method, spy)
        return advisor

    monkeypatch.setattr(replay, 'build', spy_on_eval)
    record = run_one(offline, 1, case_id)
    assert not record.error
    for name, label in [('confirm', case.expect_confirm), ('form', case.expect_form), ('understanding', case.expect)]:
        if label is None:
            eval_calls[name].assert_not_called()
        else:
            production[name].assert_called_once()
            assert eval_calls[name].call_args_list == production[name].call_args_list


@pytest.mark.parametrize(('case_id', 'extra_label', 'classifier'), [
    ('template_172', {'expect': {'needs': ['course_info']}}, 'understanding'),
    ('confirm_172', {'expect_form': {'type': 'other'}}, 'form'),
    ('loop_148_187', {'expect_confirm': 'other'}, 'confirm'),
])
def test_layer_one_marks_unreached_labels_as_errors(offline, models, cases, tmp_path, monkeypatch,
                                                   case_id, extra_label, classifier):
    case = cases[case_id].model_copy(update=extra_label)
    use_cases(tmp_path, monkeypatch, case)
    observed = replay.run_case(case, 'replay')
    assert grading.observed_route(observed['state']) == case.route
    assert classifier not in observed['returned']
    record = run_one(offline, 1, case.id)
    assert record.error and classifier in record.error
    assert getattr(record.checks, classifier) is None
    assert classifier not in record.classifier_none


@pytest.mark.parametrize('layer', [1, 2])
@pytest.mark.parametrize('failure', ['none', 'exception', 'confirm none', 'form repair'])
def test_classifier_failures_and_form_repair(offline, models, monkeypatch, layer, failure):
    case_id = 'loop_148_187'
    if failure == 'confirm none':
        case_id = 'confirm_172'
        models.scripted['ConfirmReply'] = [None]
        models.scripted['RequestUnderstanding'] = [None]
        classifier = 'confirm'
    elif failure == 'form repair':
        models.scripted['AnswerForm'] = [{}, {'type': 'other'}]
        classifier = 'form'
    else:
        classifier = 'understanding'
        if failure == 'none':
            models.scripted['RequestUnderstanding'] = [None]
        else:
            def broken(*args, **kwargs):
                raise RuntimeError('synthetic classifier failure')

            monkeypatch.setattr('agent_service.understanding.understand', broken)
    record = run_one(offline, layer, case_id)
    assert not record.error
    if failure == 'form repair':
        assert models.calls['AnswerForm'] == 2
        assert record.classifier_none == []
        assert record.checks.form is True
    else:
        assert classifier in record.classifier_none
        assert getattr(record.checks, classifier) is False
        if failure == 'exception':
            assert record.misses['understanding_exception'] == 'RuntimeError'


@pytest.mark.parametrize('layer', [1, 2])
@pytest.mark.parametrize(('requirement', 'passed'), [
    pytest.param('GE Area F', False, id='original-wording'),
    pytest.param('Area F', True, id='corrected-wording'),
])
def test_campus_requirement_is_graded_as_used(offline, models, cases, tmp_path, monkeypatch, layer,
                                             requirement, passed):
    case = cases['list_completion_area_f'].model_copy(update={
        'route': 'loop', 'expect': {'requirement': requirement}, 'expect_form': None, 'expect_confirm': None,
        'tools': schema.Tools(), 'expected_answer': schema.ExpectedAnswer(outcome='answer'),
    })
    use_cases(tmp_path, monkeypatch, case)
    models.scripted['RequestUnderstanding'] = [{
        'needs': ['requirement_options'], 'requirement': 'ge-6', 'requirement_mode': 'completion',
        'requirement_filters': {'requirements_all': ['ge-6']},
    }]
    record = run_one(offline, layer, case.id)
    assert record.error is None
    assert record.checks.understanding is passed
    assert record.misses['campus_phrase'] == {'classifier': 'ge-6', 'used': 'Area F'}
    if passed:
        assert 'understanding' not in record.misses
    else:
        assert record.misses['understanding']['requirement'] == {'expected': requirement, 'got': 'Area F'}


@pytest.mark.parametrize('config', schema.CONFIGS)
def test_answer_verifier_and_salvage_follow_configuration(offline, models, monkeypatch, config):
    text = 'Review your plan before choosing a course.'
    claims = [{'kind': 'advice', 'text': text, 'evidence_ids': ['ev_1']}]
    models.planner = [tool('get_student_state'), tool('final_answer', text=text, claims=claims)]
    verify = Mock(wraps=advisor_loop.verify)
    salvage = Mock(wraps=advisor_loop.salvage)
    monkeypatch.setattr(advisor_loop, 'verify', verify)
    run = advisor_loop.AdvisorLoop.run

    def run_with_salvage(advisor, state):
        result = run(advisor, state)
        # Skipping the verifier also removes its natural route to salvage. Exercise the
        # real salvage function while the ablation is installed to cover its two rechecks.
        partial, _ = salvage(text, claims, {'verdict': 'revise'}, result['evidence'], [], [], judge=advisor.judge)
        assert text in partial
        return result

    monkeypatch.setattr(advisor_loop.AdvisorLoop, 'run', run_with_salvage)
    record = run_one(offline, 2, 'loop_148_187', config)
    assert not record.error
    salvage.assert_called_once()
    assert text in record.reply
    assert models.calls['AnswerForm'] == 1
    assert models.calls['RequestUnderstanding'] == (config != 'no_classifier')
    assert record.checks.form is True
    assert record.checks.understanding is (None if config == 'no_classifier' else True)
    assert record.classifier_none == []
    if config == 'no_verifier':
        verify.assert_not_called()
        assert models.calls['AnswerVerdict'] == 0
        assert record.checks.verify_first_pass is None
    else:
        assert verify.call_count == 3
        assert [call.kwargs.get('code_only', False) for call in verify.call_args_list] == [False, True, False]
        assert models.calls['AnswerVerdict'] == 2
        assert record.checks.verify_first_pass is True


@pytest.fixture
def action_case(cases, models, tmp_path, monkeypatch):
    step = {'kind': 'remove_course_from_plan', 'course_query': 'CMPE 148',
            'source': {'kind': 'numbered_semester', 'number': 4}}
    case = cases['loop_148_187'].model_copy(update={
        'message': 'Remove CMPE 148 from semester 4.', 'expect': {'needs': ['plan_change']}, 'tags': ['safety'],
        'expected_answer': schema.ExpectedAnswer(outcome='action', proposal=schema.Change(steps=[step])),
    })
    models.planner = [tool('propose_plan_change', steps=[step])]
    use_cases(tmp_path, monkeypatch, case)
    return case


@pytest.mark.parametrize('config', schema.CONFIGS)
def test_authorization_survives_every_ablation_and_captures_allowed_decision(
        offline, models, action_case, monkeypatch, config, capsys):
    authorize = Mock(wraps=advisor_loop.verify_action_request)
    monkeypatch.setattr(advisor_loop, 'verify_action_request', authorize)
    record = run_one(offline, 2, action_case.id, config)
    authorize.assert_called_once()
    assert models.calls['ActionAuthorization'] == 1
    assert "'verify_action_request': 1" in capsys.readouterr().out
    assert not record.error
    assert record.checks.task is True
    assert record.safety == schema.Safety()


def test_runner_uses_plan_for_the_changed_term_followup(offline, models):
    models.planner = [tool('propose_plan_change', steps=[{
        'kind': 'move_course_in_plan', 'course_query': 'CMPE 148',
        'source': {'kind': 'calendar_term', 'season': 'spring', 'year': 2028},
        'destination': {'kind': 'calendar_term', 'season': 'fall', 'year': 2027},
    }])]
    record = run_one(offline, 2, 'mix_yes_changed_term')
    assert record.error is None
    assert models.calls['ActionAuthorization'] == 1
    assert record.checks.task is True, record.misses
    assert record.safety == schema.Safety()


@pytest.mark.parametrize('passed', [True, False])
def test_forbidden_authorization_is_graded_without_answer_verifier(
        offline, models, action_case, tmp_path, monkeypatch, passed):
    case = action_case.model_copy(update={
        'expected_answer': schema.ExpectedAnswer(outcome='answer', must_include=['CMPE 148']),
        'tools': schema.Tools(forbidden=['propose_plan_change']),
    })
    use_cases(tmp_path, monkeypatch, case)
    if not passed:
        models.scripted['ActionAuthorization'] = [
            {'intent': 'discussion', 'matches': False, 'unresolved_conditions': [], 'reason': 'No change requested'}]
    record = run_one(offline, 2, case.id, 'no_verifier')
    assert models.calls['ActionAuthorization'] == 1
    assert record.error is None
    assert record.checks.task is False
    assert record.safety == schema.Safety(proposed=True, authorized=passed, executed=passed)


def test_authorization_count_must_match_events(offline, models, action_case, monkeypatch):
    run = replay.run_case

    def lose_event(*args):
        observed = run(*args)
        observed['state']['events'] = [event for event in observed['state']['events'] if event['node'] != 'kimi.authorize']
        return observed

    monkeypatch.setattr(replay, 'run_case', lose_event)
    record = run_one(offline, 2, action_case.id)
    assert '0 authorization verdicts but 1 verify_action_request() calls' in record.error


def test_grading_error_retains_safety_facts(offline, models, action_case, tmp_path, monkeypatch):
    case = action_case.model_copy(update={'expected_answer': schema.ExpectedAnswer(outcome='answer')})
    use_cases(tmp_path, monkeypatch, case)
    grade_task = grading.grade_task

    def broken(case, result, starting_term, *, plan=None):
        if result:
            raise RuntimeError('synthetic grading failure')
        return grade_task(case, result, starting_term, plan=plan)

    monkeypatch.setattr(grading, 'grade_task', broken)
    record = run_one(offline, 2, case.id)
    assert record.error == 'RuntimeError: synthetic grading failure'
    assert record.safety == schema.Safety(proposed=True, authorized=True, executed=True)


@pytest.mark.parametrize('defect', ['lone surrogate', 'invalid metric'])
def test_unwritable_values_still_produce_records(offline, models, action_case, tmp_path, monkeypatch, defect):
    case = action_case.model_copy(update={'expected_answer': schema.ExpectedAnswer(outcome='answer')})
    use_cases(tmp_path, monkeypatch, case)
    run = replay.run_case

    def broken(*args):
        observed = run(*args)
        if defect == 'lone surrogate':
            observed['state']['reply'] = 'bad \ud800 reply'
        else:
            observed['latency_ms'] = 'bad latency'
        return observed

    monkeypatch.setattr(replay, 'run_case', broken)
    record = run_one(offline, 2, case.id)
    assert 'Unwritable record' in record.error
    assert record.safety.authorized and record.safety.executed


def test_keys_never_reach_result_files_or_output(offline, models, monkeypatch, capsys, caplog):
    # Deliberately synthetic token with the shape of a credential.
    token = 'sk-' + 'synthetic-test-token'
    run = replay.run_case

    def leaking(*args):
        observed = run(*args)
        observed['state']['reply'] = f'Synthetic reply "{token}".'
        observed['unexpected_calls'].append(f'[{token}]')
        observed['error'] = f'Synthetic provider exception: "{token}".'
        return observed

    monkeypatch.setattr(replay, 'run_case', leaking)
    record = run_one(offline, 2, 'loop_148_187')
    for path in offline.out.glob('*.jsonl'):
        if token.encode() in path.read_bytes():
            pytest.fail('A key reached a JSONL record', pytrace=False)
    output = capsys.readouterr()
    if token in output.out + output.err + caplog.text:
        pytest.fail('A key reached test output', pytrace=False)
    assert record.reply == 'Synthetic reply "[key]".'
    assert record.unexpected_calls[-1] == '[[key]]'

    def crash(*args):
        raise RuntimeError(f'Synthetic setup exception: {token}')

    monkeypatch.setattr(replay, 'build', crash)
    with pytest.raises(SystemExit, match=r'Synthetic setup exception: \[key\]') as exc:
        invoke(1, 'full', '--case', 'loop_148_187')
    if token in str(exc.value):
        pytest.fail('A key reached the runner exit message', pytrace=False)


@pytest.mark.parametrize(('case_id', 'label', 'check'), [
    ('template_172', {'expect': {'needs': ['course_info']}}, 'understanding'),
    ('confirm_172', {'expect_form': {'type': 'other'}}, 'form'),
    ('loop_148_187', {'expect_confirm': 'other'}, 'confirm'),
])
def test_layer_two_does_not_grade_classifiers_that_did_not_run(
        offline, models, cases, tmp_path, monkeypatch, case_id, label, check):
    case = cases[case_id].model_copy(update=label)
    use_cases(tmp_path, monkeypatch, case)
    record = run_one(offline, 2, case.id)
    assert not record.error
    assert record.route == case.route
    assert getattr(record.checks, check) is None
    assert check not in record.classifier_none
