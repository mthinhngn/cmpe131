"""Offline tests: importing this module never loads credentials or invokes a model."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from decimal import Decimal
import gzip
from inspect import signature
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import unquote, urlsplit

import httpx
import psycopg
import psycopg2
import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from agent_service import graph, research_agent
from agent_service.evals import replay
from agent_service.evals.replay import FixtureMiss, Proxy, Tape, decode, encode, socket_guard
from agent_service.evals.schema import Case, EVALS, Fixture, fixture_key
from agent_service.kimi_budget import Budget, BudgetExhausted, active_budget
from agent_service.requirement_tables import RequirementTables
from agent_service.web_tools import LookupFailure


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in list(os.environ):
        if any(token in name for token in ('_KEY', 'AUTH_URL', 'DATABASE_URL', 'LANGFUSE', 'LANGCHAIN', 'LANGSMITH')):
            monkeypatch.delenv(name, raising=False)
    for name in ('EVAL_ENV_FILE', 'COURSE_RADAR_API_URL', 'EVAL_MODEL_CALL_CAP'):
        monkeypatch.delenv(name, raising=False)

    def denied(*args, **kwargs):
        raise AssertionError('test attempted network')

    monkeypatch.setattr(socket.socket, 'connect', denied)
    monkeypatch.setattr(socket.socket, 'connect_ex', denied)
    monkeypatch.setattr(socket, 'getaddrinfo', denied)
    monkeypatch.setattr(psycopg, 'connect', denied)
    monkeypatch.setattr(psycopg2, 'connect', denied)


@pytest.fixture
def case():
    lines = (EVALS / 'cases.jsonl').read_text(encoding='utf8').splitlines()
    return next(case for case in map(Case.model_validate_json, lines) if case.id == 'loop_148_187')


@pytest.fixture
def chat_constructor(monkeypatch):
    constructor = Mock(side_effect=lambda **options: Mock(options=options))
    monkeypatch.setattr('langchain_openai.ChatOpenAI', constructor)
    monkeypatch.setattr(graph, 'ChatOpenAI', constructor)
    return constructor


def test_codec_round_trip():
    value = (
        RequirementTables({'a': {'id': 'a'}}, [('a', 'CMPE 172', None, ('01',), {}, False)],
                          {'fall-2026': [{'courseCode': 'CMPE 172', 'sectionNumber': '01'}]}, {'CMPE 172': 'Course'}),
        {'fall-2026': {'sourceUpdatedOn': date(2026, 12, 1), 'fetchedAt': datetime(2026, 12, 1, tzinfo=timezone.utc, fold=1)}},
        [None, False, 1, 1.25, 'text', {'units': Decimal('3.000')}],
        {(1, 2): 'tuple', 5: 'number', None: 'none', '$nested': {'$date': 'literal'}, '7': 'string'},
    )
    result = decode(json.loads(json.dumps(encode(value))))
    assert result == value
    tables, terms, courses, keyed = result
    assert isinstance(tables, RequirementTables)
    assert terms['fall-2026']['fetchedAt'].fold == 1
    assert courses[-1]['units'].as_tuple() == value[2][-1]['units'].as_tuple()
    assert list(keyed) == list(value[-1])


def test_unsupported_result_does_not_become_recorded_exception(tmp_path):
    tape = Tape(tmp_path / 'case.json', 'record')
    with pytest.raises(TypeError, match='Unsupported fixture value: object'):
        Proxy(tape, 'web', object)()
    tape.save()
    assert not replay.load_fixture(tape.path).calls
    assert not replay.load_fixture(tape.shared_path).calls


def test_case_overrides_shared(tmp_path):
    key = fixture_key('dependency', 'lookup', [1], {})
    for name, value in [('shared', 'shared'), ('case', 'override')]:
        with gzip.open(tmp_path / f'{name}.json.gz', 'wt') as stream:
            json.dump({'calls': {key: {'result': encode(value)}}}, stream)
    proxy = Proxy(Tape(tmp_path / 'case.json.gz', 'replay'), 'dependency', None)
    assert proxy.lookup(1) == 'override'


def test_swallowed_threaded_misses_are_recorded(tmp_path):
    tape = Tape(tmp_path / 'case.json.gz', 'replay')
    proxy = Proxy(tape, 'dependency', None)
    def swallowed(number):
        try:
            proxy.lookup(number)
        except FixtureMiss as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=4) as pool:
        raised = list(pool.map(swallowed, range(20)))
    expected = [fixture_key('dependency', 'lookup', [n], {}) for n in range(20)]
    assert raised == expected
    assert sorted(tape.unexpected_calls) == sorted(expected)
    assert sorted((row['key'], row['outcome']) for row in tape.trace) == sorted((key, 'miss') for key in expected)


def test_run_keeps_trace_when_advisor_raises(tmp_path, monkeypatch, case):
    tape = Tape(tmp_path / 'case.json', 'replay')
    key = fixture_key('dependency', '__call__', ['missing'], {})

    def run(state):
        assert active_budget.get() is not None
        Proxy(tape, 'dependency', None)('missing')

    advisor = SimpleNamespace(replay_tape=tape, run=run, understander=Mock())
    monkeypatch.setattr(replay, 'build', lambda *args: advisor)
    counter = tmp_path / 'calls.json'
    call_limit = replay.CallLimit
    monkeypatch.setattr(replay, 'CallLimit', lambda: call_limit(counter))
    result = replay.run_case(case, 'replay')
    assert result['route'] is None
    assert result['error'] == f'FixtureMiss: {key}'
    assert result['unexpected_calls'] == [key]
    assert result['trace'] == [{'dependency': 'dependency', 'method': '__call__', 'outcome': 'miss', 'key': key}]
    assert active_budget.get() is None


def test_handwritten_error_overrides_shared(tmp_path):
    key = fixture_key('web', '__call__', [], {})
    path = tmp_path / 'case.json'
    path.write_text(json.dumps({'calls': {key: {'error': 'LookupFailure'}}}), encoding='utf8')
    tape = Tape(path, 'replay')
    tape.shared.calls[key] = {'result': 'shared'}
    with pytest.raises(LookupFailure):
        Proxy(tape, 'web', None)()


def test_recorded_exception_has_same_handling(tmp_path):
    def fails():
        raise LookupFailure('missing_search_key', 'Public research is not configured.')
    tape = Tape(tmp_path / 'case.json.gz', 'record')
    with pytest.raises(LookupFailure) as recorded:
        Proxy(tape, 'web', fails)()
    tape.save()
    with pytest.raises(LookupFailure) as replayed:
        Proxy(Tape(tmp_path / 'case.json.gz', 'replay'), 'web', None)()
    assert replayed.value.code == recorded.value.code
    assert str(replayed.value) == str(recorded.value)


def test_calendar_handles_recorded_error_like_live_lookup(tmp_path, case, chat_constructor):
    advisor = replay.build(case, 'replay')
    backend = Mock()
    backend.invoke.side_effect = RuntimeError('Synthetic calendar downtime')
    advisor.web = backend
    assert advisor.calendar() is None

    tape = Tape(tmp_path / 'case.json', 'record')
    advisor.web = Proxy(tape, 'web', backend)
    assert advisor.calendar() is None
    tape.save()
    assert backend.invoke.call_count == 2

    frozen = Tape(tape.path, 'replay')
    advisor.web = Proxy(frozen, 'web', None)
    assert advisor.calendar() is None
    assert not frozen.unexpected_calls
    assert [row['outcome'] for row in frozen.trace] == ['hit']


@pytest.mark.parametrize('connect', ['connect', 'connect_ex'])
def test_guard_blocks_raw_postgres_socket(connect):
    with socket_guard():
        with socket.socket() as connection:
            with pytest.raises(RuntimeError, match='socket guard blocked'):
                getattr(connection, connect)(('127.0.0.1', 5432))


@pytest.mark.parametrize('driver', [psycopg, psycopg2])
def test_guard_blocks_libpq(driver):
    with socket_guard():
        with pytest.raises(RuntimeError, match='blocked libpq'):
            driver.connect('postgresql://synthetic:synthetic@127.0.0.1:5432/closed')


def test_guard_allows_only_openai_tls(monkeypatch):
    address = ('192.0.2.10', 443)
    rows = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', address)]
    resolver, connect = Mock(return_value=rows), Mock()
    monkeypatch.setattr(socket, 'getaddrinfo', resolver)
    monkeypatch.setattr(socket.socket, 'connect', connect)
    with socket_guard(), socket.socket() as connection:
        assert socket.getaddrinfo('api.openai.com', 443) == rows
        connection.connect(address)
        for host, port in [('api.openai.com', 80), ('other.example', 443), ('192.0.2.10', 443)]:
            with pytest.raises(RuntimeError, match='socket guard blocked'):
                socket.getaddrinfo(host, port)
        with pytest.raises(RuntimeError, match='socket guard blocked'):
            connection.connect((address[0], 80))
    resolver.assert_called_once_with('api.openai.com', 443)
    connect.assert_called_once_with(connection, address)


def test_guard_blocks_httpx():
    with socket_guard(), httpx.Client(trust_env=False) as client:
        with pytest.raises(RuntimeError, match=r'socket guard blocked replay\.example:443'):
            client.get('https://replay.example/')


def test_shared_fallback_and_independent_decode(tmp_path):
    tape = Tape(tmp_path / 'case.json.gz', 'record')
    proxy = Proxy(tape, 'repository', type('Reader', (), {'read': lambda self: {'rows': [1]}})())
    proxy.read()['rows'].append(2)
    tape.save()
    replay = Tape(tmp_path / 'case.json.gz', 'replay')
    assert not replay.case.calls
    assert Proxy(replay, 'repository', None).read() == {'rows': [1]}


def test_replay_environment_disables_live_dependency_access(monkeypatch):
    dependencies = ('KIMI_AUTH_URL', 'COURSE_RADAR_API_URL', 'TAVILY_API_KEY')
    databases = ('AGENT_DATABASE_URL', 'DATABASE_URL_UNPOOLED', 'DATABASE_URL')
    tracing = ('LANGCHAIN_TRACING_V2', 'LANGCHAIN_TRACING', 'LANGSMITH_TRACING', 'LANGFUSE_TRACING_ENABLED')
    for name in (*dependencies, *databases, *tracing, 'PGOPTIONS'):
        monkeypatch.setenv(name, 'synthetic-placeholder')
    replay.environment('replay')
    assert all(name not in os.environ for name in dependencies)
    for name in databases:
        url = urlsplit(os.environ[name])
        assert (url.hostname, url.port, url.path) == ('127.0.0.1', 1, '/closed')
    assert all(os.environ[name] == 'false' for name in tracing)
    assert 'default_transaction_read_only=on' in os.environ['PGOPTIONS']


def test_record_requires_explicit_api_url(monkeypatch):
    monkeypatch.setenv('KIMI_AUTH_URL', 'https://identity.example/')
    with pytest.raises(SystemExit, match='Set COURSE_RADAR_API_URL'):
        replay.environment('record')


@pytest.mark.parametrize('value', ['synthetic-test-value', 'synthetic-"quoted"-test-value'])
@pytest.mark.parametrize('location', ['result', 'argument'])
def test_save_refuses_credentials(tmp_path, monkeypatch, value, location):
    monkeypatch.setenv('TEST_SECRET', value)
    p = tmp_path / 'case.json.gz'
    original = gzip.compress(b'{"calls": {}}', mtime=0)
    p.write_bytes(original)
    tape = Tape(p, 'record')
    if location == 'result':
        Proxy(tape, 'web', lambda: {'detail': f'Value: {value}'})()
    else:
        Proxy(tape, 'web', lambda arg: 'ordinary result')(value)
    with pytest.raises(ValueError, match='Refusing to save credential from TEST_SECRET'):
        tape.save()
    assert p.read_bytes() == original


def test_record_fills_only_missing_and_saves_identical_bytes(tmp_path):
    case_path = tmp_path / 'case.json'
    tape = Tape(case_path, 'record')
    key = fixture_key('repository', '__call__', ['manual'], {})
    tape.case.calls[key] = {'result': {'z': 1, 'a': 2}}
    backend = Mock(side_effect=lambda arg: ['frozen', arg])
    repository = Proxy(tape, 'repository', backend)
    assert list(repository('manual')) == ['z', 'a']
    assert repository('shared') == ['frozen', 'shared']
    assert repository('shared') == ['frozen', 'shared']
    assert Proxy(tape, 'web', backend)('case') == ['frozen', 'case']
    assert [args.args for args in backend.call_args_list] == [('shared',), ('case',)]
    tape.save()
    first = [path.read_bytes() for path in (tape.path, tape.shared_path)]
    backend.reset_mock()

    rerun = Tape(case_path, 'record')
    repository = Proxy(rerun, 'repository', backend)
    assert list(repository('manual')) == ['z', 'a']
    assert repository('shared') == ['frozen', 'shared']
    assert Proxy(rerun, 'web', backend)('case') == ['frozen', 'case']
    rerun.save()
    backend.assert_not_called()
    assert first == [path.read_bytes() for path in (rerun.path, rerun.shared_path)]


def test_model_cap_blocks_before_transport_across_processes(tmp_path, monkeypatch):
    monkeypatch.setenv('EVAL_MODEL_CALL_CAP', '1')
    counter = tmp_path / 'model_calls.json'
    limit = replay.CallLimit(counter)
    model = FakeListChatModel(responses=['first', 'second'])
    assert model.invoke('synthetic', config={'callbacks': [limit]}).content == 'first'
    assert limit.calls == 1
    with pytest.raises(RuntimeError, match='Model call cap reached'):
        model.invoke('synthetic', config={'callbacks': [limit]})
    assert limit.blocked == 1
    assert model.i == 1

    code = """
import sys
from pathlib import Path
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from agent_service.evals.replay import CallLimit

model = FakeListChatModel(responses=['first', 'second'])
limit = CallLimit(Path(sys.argv[1]))
try:
    model.invoke('synthetic', config={'callbacks': [limit]})
except RuntimeError as exc:
    assert str(exc) == 'Model call cap reached'
else:
    raise AssertionError('cap did not survive restart')
assert model.i == limit.calls == 0
assert limit.blocked == 1
"""
    restarted = subprocess.run([sys.executable, '-B', '-c', code, str(counter)], text=True,
                               capture_output=True, timeout=30)
    assert restarted.returncode == 0, restarted.stderr
    assert json.loads(counter.read_bytes()) == {'calls': 1}


def test_build_matches_production_advisor_settings(monkeypatch, case, chat_constructor):
    from agent_service import assistant_graph

    real_build = graph.build_advisor
    build_spy = Mock(wraps=real_build)
    monkeypatch.setattr(graph, 'build_advisor', build_spy)
    monkeypatch.setattr(assistant_graph, 'create_assistant_graph', lambda repository, advisor, web, **kw: advisor)
    production = graph.create_runtime_graph(Mock())
    frozen = replay.build(case, 'replay')

    def settings(call):
        bound = signature(real_build).bind(*call.args, **call.kwargs)
        return {name: value for name, value in bound.arguments.items()
                if name not in {'model', 'small', 'availability', 'web', 'catalog', 'transcript', 'reviews', 'ratings', 'today'}}

    live_call, frozen_call = build_spy.call_args_list
    assert settings(frozen_call) == settings(live_call)
    assert all(getattr(frozen, name) == getattr(production, name) for name in ('direct_requirements', 'structured_requirements'))
    assert type(frozen) is type(production)
    assert type(frozen.answers) is type(production.answers)
    assert frozen.today() == case.today
    constructors = chat_constructor.call_args_list
    assert len(constructors) == 4
    assert constructors[:2] == constructors[2:]


def run_reviews(advisor, sources, *, searches=3):
    budget = Budget(searches=searches).start()
    token = active_budget.set(budget)
    try:
        return advisor.reviews.course_reviews(['CMPE 148', 'CMPE 187'], sources), budget.searches
    finally:
        active_budget.reset(token)


@pytest.mark.parametrize(('sources', 'expected_remaining'), [
    (None, 1), (['ratemyprofessors', 'reddit'], 1), (['reddit'], 2), (['ratemyprofessors'], 2),
])
def test_production_reviews_use_frozen_search_for_source_order_and_subsets(case, chat_constructor, sources, expected_remaining):
    advisor = replay.build(case, 'replay')
    result, remaining = run_reviews(advisor, sources)
    selected = sources or ['reddit', 'ratemyprofessors']
    assert result['searched_sources'] == selected
    assert result['status'] == 'ok'
    assert [item['code'] for item in result['courses']] == ['CMPE 148', 'CMPE 187']
    assert [urlsplit(item['url']).hostname.removeprefix('www.').split('.')[0]
            for item in result['courses'][0]['sources']] == selected
    assert bool(result['courses'][1]['sources']) == ('reddit' in selected)
    assert remaining == expected_remaining
    assert not advisor.replay_tape.unexpected_calls
    assert [row['outcome'] for row in advisor.replay_tape.trace] == ['hit'] * len(selected)


def test_record_and_replay_charge_searches_and_preserve_failure(tmp_path, monkeypatch, case, chat_constructor):
    # Keep the production search adapter, including its own budget charge and error handling.
    monkeypatch.setattr(replay, 'EVALS', tmp_path)
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic-test-placeholder')
    transport = Mock()
    monkeypatch.setattr(research_agent, 'https_bytes', transport)
    rows = [
        {'url': 'https://www.reddit.com/r/SJSU/comments/synthetic-eval-148/',
         'title': 'Synthetic SJSU CMPE 148 review', 'content': 'Synthetic workload example.'},
        {'url': 'https://irrelevant.example/synthetic-eval-148',
         'title': 'Synthetic SJSU CMPE 148 review', 'content': 'Filtered by source host.'},
    ]
    transport.side_effect = [(200, {}, json.dumps({'results': rows}).encode()), (503, {}, b'')]
    record = replay.build(case, 'record')
    success, remaining = run_reviews(record, ['reddit'], searches=1)
    assert remaining == 0
    assert [row['url'] for row in success['courses'][0]['sources']] == [rows[0]['url']]

    def handle_failure(advisor):
        budget = Budget(searches=1).start()
        token = active_budget.set(budget)
        try:
            advisor.reviews.course_reviews(['CMPE 148', 'CMPE 187'], ['ratemyprofessors'])
        except LookupFailure as exc:
            return 'failed', exc.code, str(exc), budget.searches
        finally:
            active_budget.reset(token)

    failure = handle_failure(record)
    assert failure == ('failed', 'search_failed', 'Public research failed. No automatic retry was made.', 0)
    record.replay_tape.save()
    assert transport.call_count == 2

    frozen = replay.build(case, 'replay')
    assert run_reviews(frozen, ['reddit'], searches=1) == (success, remaining)
    assert handle_failure(frozen) == failure
    with pytest.raises(BudgetExhausted, match='Request budget exhausted'):
        run_reviews(frozen, ['reddit'], searches=0)
    assert not frozen.replay_tape.unexpected_calls
    assert [row['outcome'] for row in frozen.replay_tape.trace] == ['hit', 'hit']
    assert transport.call_count == 2


KEY_LIKE = re.compile(
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-(?:proj-|svcacct-)?|tvly-|lsv2_|[ps]k-lf-|gh[pousr]_|'
    r'github_pat_|xox[baprs]-|gsk_|AIza)[A-Za-z0-9_-]{12,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|'
    r'\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{10,}',
)
EMAIL = re.compile(r'(?<![\w.+-])[\w.+-]+@[\w.-]+\.[a-z]{2,}', re.I)
REVIEW_URL = re.compile(
    r'\b(?:reddit\.com|ratemyprofessors\.com|redd\.it|ratemyprofessor\.com)/[^\s"<>\\]+', re.I,
)
PUBLIC_OFFICES = {'world-languages@sjsu.edu'}


@pytest.mark.parametrize('path', sorted(p for p in (EVALS / 'fixtures').rglob('*') if p.is_file()), ids=lambda p: p.name)
def test_fixture_contract_and_public_content(path: Path):
    raw = path.read_bytes()
    if path.suffix == '.gz':
        raw = gzip.decompress(raw)
    fixture = Fixture.model_validate_json(raw)
    for key, entry in fixture.calls.items():
        assert ('error' in entry) != ('result' in entry)
        if 'error' in entry:
            assert replay.error_class(entry['error']) is not None
        else:
            decode(entry['result'])
        assert len(json.loads(key)) == 4

    searchable = unquote(json.dumps(json.loads(raw), ensure_ascii=False))
    if KEY_LIKE.search(searchable):
        pytest.fail('Fixture contains a key-like string', pytrace=False)
    assert {m.lower() for m in EMAIL.findall(searchable)} <= PUBLIC_OFFICES, 'Fixture contains a non-office email'
    for url in REVIEW_URL.findall(searchable):
        if not re.fullmatch(r'/(?:r/SJSU/comments/)?synthetic-eval-[a-z0-9-]+/?', urlsplit('https://' + url).path, re.I):
            pytest.fail('Fixture contains a review URL outside the synthetic paths', pytrace=False)


def recorded_facts_refusal():
    fixture = replay.load_fixture(EVALS / 'fixtures' / 'ask_take_together.json')
    entry = next(entry for key, entry in fixture.calls.items() if json.loads(key)[:2] == ['transcript', 'facts'])
    return replay.decode_error(entry)


@pytest.mark.parametrize('question', ['Have I completed CMPE 126?', 'Has the student completed CMPE 70 with a C- or better?',
                                      'Any other wording at all', '', 'x' * 5000],
                         ids=['code', 'grade', 'other', 'empty', 'too-long'])
def test_unrecorded_transcript_facts_without_account_replays_production_refusal(tmp_path, case, chat_constructor, question):
    from agent_service.transcripts import TranscriptService
    store, index = Mock(), Mock()
    with pytest.raises(PermissionError) as production:
        TranscriptService(None, store=store, index=index).facts('', question)
    store.get.assert_not_called()
    index.search.assert_not_called()
    recorded = recorded_facts_refusal()
    assert (type(production.value), production.value.args) == (type(recorded), recorded.args)

    advisor = replay.build(case, 'replay')
    tape = advisor.replay_tape
    assert fixture_key('transcript', 'facts', ['', question], {}) not in {**tape.shared.calls, **tape.case.calls}
    with pytest.raises(PermissionError) as replayed:
        advisor.transcript.facts('', question)
    assert (type(replayed.value), replayed.value.args) == (type(recorded), recorded.args)
    assert not tape.unexpected_calls
    assert [row['outcome'] for row in tape.trace] == ['synthetic']


def test_unrecorded_transcript_facts_for_an_account_is_still_unexpected(tmp_path):
    tape = Tape(tmp_path / 'case.json', 'replay')
    key = fixture_key('transcript', 'facts', ['account:synthetic-student', 'Have I completed CMPE 126?'], {})
    with pytest.raises(FixtureMiss):
        Proxy(tape, 'transcript', None).facts('account:synthetic-student', 'Have I completed CMPE 126?')
    assert tape.unexpected_calls == [key]


@pytest.mark.parametrize('query', ['SJSU ("CMPE 195A" OR "CMPE195A") reviews site:reddit.com',
                                   'SJSU CMPE 195A Carlos Rojas teaching workload reviews site:reddit.com',
                                   'SJSU ("CMPE 148" OR "CMPE148") OR ("CMPE 187" OR "CMPE187") site:ratemyprofessors.com',
                                   'no course code here'])
def test_unrecorded_review_search_replays_what_recording_saves(tmp_path, monkeypatch, case, chat_constructor, query):
    monkeypatch.setattr(replay, 'EVALS', tmp_path)
    case = case.model_copy(update={'fixtures': 'case.json'})
    with replay.synthetic_search():
        recorder = replay.build(case, 'record')
    recorder.reviews.search(query, None)
    recorder.replay_tape.save()
    saved = replay.load_fixture(tmp_path / 'case.json').calls[fixture_key('search', '__call__', [query], {})]

    tape = Tape(tmp_path / 'empty.json', 'replay')
    first, second = Proxy(tape, 'search', None)(query), Proxy(tape, 'search', None)(query)
    assert first == second == decode(saved['result']) == replay.synthetic_rows(query)
    assert not tape.unexpected_calls
    assert [row['outcome'] for row in tape.trace] == ['synthetic', 'synthetic']


def test_unrecorded_review_search_charges_budget_through_production_reviews(case, chat_constructor):
    advisor = replay.build(case, 'replay')
    budget = Budget(searches=3).start()
    token = active_budget.set(budget)
    try:
        result = advisor.reviews.course_reviews(['CMPE 195A'], ['reddit'])
    finally:
        active_budget.reset(token)
    assert budget.searches == 2
    assert result['status'] == 'ok'
    assert [urlsplit(row['url']).path for row in result['courses'][0]['sources']] == ['/r/SJSU/comments/synthetic-eval-cmpe-195a']
    assert not advisor.replay_tape.unexpected_calls


def test_unrecorded_catalog_search_is_still_unexpected(tmp_path):
    tape = Tape(tmp_path / 'case.json', 'replay')
    key = fixture_key('rag', 'search', ['CMPE 148 workload', {}], {})
    with pytest.raises(FixtureMiss):
        Proxy(tape, 'rag', None).search('CMPE 148 workload', {})
    assert tape.unexpected_calls == [key]


@pytest.mark.parametrize(('case_id', 'method', 'argument'), [
    ('ask_prereqs_and_fit', 'course_details', 'CS 146'),
    ('ask_swap_feasible', 'schedule_snapshot', 'fall-2024'),
    ('ask_swap_feasible', 'schedule_snapshot', 'fall-2025'),
    ('recommend_instructor', 'course_details', 'Balaji Venkatraman'),
    ('retrieved_review_172', 'course_details', 'Gopinath Vinodh'),
])
def test_reads_missing_from_baseline_runs_now_replay(case_id, method, argument):
    lines = (EVALS / 'cases.jsonl').read_text(encoding='utf8').splitlines()
    owner = next(case for case in map(Case.model_validate_json, lines) if case.id == case_id)
    tape = Tape(EVALS / owner.fixtures, 'replay')
    getattr(Proxy(tape, 'repository', None), method)(argument)
    assert not tape.unexpected_calls
    assert [row['outcome'] for row in tape.trace] == ['hit']
