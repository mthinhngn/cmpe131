"""Frozen reads beneath the real advisor; model outputs stay live.

python -m agent_service.evals.replay record|replay [--case ID] [--runs N]
python -m agent_service.evals.replay record --prewarm
Recording only fills missing calls, so hand-edited fixtures survive and a rerun changes nothing it already has.
Delete a fixture, or one call in it, to refresh it. --prewarm makes no model calls: it records the program list,
requirement menu and lists, degree catalog, prerequisite rules and the reads of the courses each case names into
shared.json.gz.
Recording never searches the public web for reviews or course pages: synthetic_rows() stands in. Ratings always fail the
way production's do when Rate My Professors is down. save_fixture() refuses keys, database URLs, personal emails, real
review URLs and rating numbers.
Replay answers an unrecorded review search with synthetic_rows(query), and unrecorded transcript facts for an owner that
is not a verified account with production's PermissionError; neither counts as an unexpected call.
Recording needs COURSE_RADAR_API_URL set to an API built from this checkout.
EVAL_ENV_FILE names an optional .env. out/model_calls.json counts paid calls across runs; EVAL_MODEL_CALL_CAP, when set,
bounds that count.

To add a hand-written variant, copy the key from a run's unexpected_calls or trace into "calls" of the case's fixture,
JSON-escaped, with {"result": ...} or {"error": "LookupFailure"}. It overrides shared.json.gz, and the next record keeps
it. Review searches are keyed by the query code builds, ["search", "__call__", [query], {}], and return search rows
(url, title, content). course_reviews keeps a row only if its host is reddit.com or ratemyprofessors.com, its text names
the course and it is about SJSU. The repository is public: never commit real posts or opinions about real people. Use
synthetic text with an obviously synthetic path under those hosts, and say so in "_note".
"""
import argparse
import builtins
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import copy_context
from copy import deepcopy
from dataclasses import fields
from datetime import date, datetime
from decimal import Decimal
import gzip
from inspect import signature
from itertools import permutations
import json
import os
from pathlib import Path
import re
import socket
from threading import RLock
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import unquote

from langchain_core.callbacks import BaseCallbackHandler

from .schema import Case, EVALS, Fixture, OUT, fixture_key

# The official calendar (web) is read once for every case. Its key has no date, so all cases must share one `today`.
SHARED = ('repository', 'answers', 'progress', 'requirements', 'sections', 'ratings', 'web')

PUBLIC_OFFICES = {'world-languages@sjsu.edu'}
EMAIL = re.compile(r'(?<![\w.+-])[\w.+-]+@[\w.-]+\.[a-z]{2,}', re.I)
PRIVATE = {
    'a key': re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-|tvly-|lsv2_|[ps]k-lf-|gh[pousr]_|github_pat_|xox[baprs]-|'
                        r'gsk_|AIza)[A-Za-z0-9_-]{12,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\.'),
    'a database URL': re.compile(r'\b(?:postgres(?:ql)?|mysql|mongodb|redis)(?:\+\w+)?://', re.I),
    'a real review URL': re.compile(r'\b(?:reddit\.com|redd\.it|ratemyprofessors?\.com)/'
                                    r'(?!(?:r/SJSU/comments/)?synthetic-eval-)[^\s"<>\\]', re.I),
    'a rating number': re.compile(r'"(?:rating|difficulty|review_count|would_take_again_percent|avgRating|avgDifficulty|numRatings|'
                                  r'wouldTakeAgainPercent)\\*": *\d|\b[1-5]\.\d\s*(?:/|out of)\s*5\b', re.I),
}


def encode(value):
    """Plain JSON where possible; a one-key {"$type": ...} object for what JSON cannot hold."""
    from ..requirement_tables import RequirementTables
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, datetime):
        return {'$datetime': [value.isoformat(), value.fold]}
    if isinstance(value, date):
        return {'$date': value.isoformat()}
    if isinstance(value, Decimal):
        return {'$decimal': str(value)}
    if isinstance(value, RequirementTables):
        return {'$tables': {f.name: encode(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, dict):
        if all(type(k) is str and not k.startswith('$') for k in value):
            return {k: encode(v) for k, v in value.items()}
        return {'$dict': [[encode(k), encode(v)] for k, v in value.items()]}
    if isinstance(value, tuple):
        return {'$tuple': [encode(v) for v in value]}
    if isinstance(value, list):
        return [encode(v) for v in value]
    raise TypeError(f'Unsupported fixture value: {type(value).__name__}')


def decode(value):
    if isinstance(value, list):
        return [decode(v) for v in value]
    if not isinstance(value, dict):
        return value
    if len(value) != 1 or not next(iter(value)).startswith('$'):
        return {k: decode(v) for k, v in value.items()}
    (kind, data), = value.items()
    if kind == '$datetime':
        return datetime.fromisoformat(data[0]).replace(fold=data[1])
    if kind == '$date':
        return date.fromisoformat(data)
    if kind == '$decimal':
        return Decimal(data)
    if kind == '$tuple':
        return tuple(decode(v) for v in data)
    if kind == '$dict':
        return {decode(k): decode(v) for k, v in data}
    if kind == '$tables':
        from ..requirement_tables import RequirementTables
        return RequirementTables(**decode(data))
    raise ValueError(f'Unknown codec tag: {kind}')


def error_class(name):
    """The exception classes callers can tell apart; anything else is recorded as its nearest parent here."""
    import httpx
    import psycopg
    from .. import kimi_budget, web_tools
    for module in (builtins, psycopg, httpx, web_tools, kimi_budget):
        cls = getattr(module, name, None)
        if isinstance(cls, type) and issubclass(cls, Exception):
            return cls


def encode_error(exc):
    cls = next(c for c in type(exc).__mro__ if error_class(c.__name__) is c)
    plain = (str, int, float, bool)
    return {'error': cls.__name__, 'args': [a for a in exc.args if type(a) in plain],
            'attrs': {k: v for k, v in vars(exc).items() if type(v) in plain}}


def decode_error(entry):
    """Only "error" is required, so a hand-written {"error": "LookupFailure"} also works."""
    cls = error_class(entry['error'])
    if cls is None:
        raise ValueError(f'Unsupported recorded exception: {entry["error"]}')
    exc = cls.__new__(cls)
    exc.args = tuple(entry.get('args', ()))
    vars(exc).update(entry.get('attrs', {}))
    return exc


class FixtureMiss(RuntimeError):
    pass


def load_fixture(path):
    if not path.exists():
        return Fixture()
    raw = path.read_bytes()
    return Fixture.model_validate_json(gzip.decompress(raw) if path.suffix == '.gz' else raw)


def check_public(text):
    """The repository is public, so this runs before every save."""
    searchable = unquote(text)
    for name, pattern in PRIVATE.items():
        if pattern.search(searchable):
            raise ValueError(f'Refusing to save {name}')
    if {found.lower() for found in EMAIL.findall(searchable)} - PUBLIC_OFFICES:
        raise ValueError('Refusing to save an email address')


def save_fixture(path, fixture):
    # Calls are sorted. Order inside a result is data (requirement menus follow it), so it is kept as recorded.
    payload = {**({'_note': fixture.note} if fixture.note else {}), 'calls': dict(sorted(fixture.calls.items()))}
    packed = path.suffix == '.gz'
    text = json.dumps(payload, ensure_ascii=False, indent=None if packed else 1) + '\n'
    for name, value in os.environ.items():
        if any(word in name for word in ('KEY', 'SECRET', 'PASSWORD', 'DATABASE_URL')) and len(value) >= 8:
            escaped = json.dumps(value, ensure_ascii=False)[1:-1]
            # A call key is itself JSON embedded in the fixture JSON.
            escaped_key = json.dumps(escaped, ensure_ascii=False)[1:-1]
            if any(candidate in text for candidate in (value, escaped, escaped_key)):
                raise ValueError(f'Refusing to save credential from {name}')
    check_public(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(text.encode(), mtime=0) if packed else text.encode())


class Tape:
    def __init__(self, path, mode, shared_path=None):
        self.path, self.mode = Path(path), mode
        self.shared_path = Path(shared_path) if shared_path else self.path.with_name('shared.json.gz')
        self.case, self.shared = load_fixture(self.path), load_fixture(self.shared_path)
        self.lock = RLock()
        self.unexpected_calls, self.trace = [], []

    def call(self, dependency, method, function, args, kwargs):
        # A lookup's monotonic deadline is not part of what it asks for.
        args = [{k: v for k, v in a.items() if k != 'deadline'} if isinstance(a, dict) else a for a in args]
        key = fixture_key(dependency, method, args, kwargs)
        with self.lock:
            entry = self.case.calls.get(key, self.shared.calls.get(key))
            outcome = 'hit' if entry is not None else 'miss' if self.mode == 'replay' else 'recorded'
            if outcome == 'miss' and (entry := stand_in(dependency, method, args, kwargs)) is not None:
                outcome = 'synthetic'
            self.trace.append({'dependency': dependency, 'method': method, 'outcome': outcome, 'key': key})
            if outcome == 'miss':
                self.unexpected_calls.append(key)
                raise FixtureMiss(key)
        if entry is None:
            entry = self.record(dependency, key, function)
        if 'error' in entry:
            raise decode_error(entry)
        return decode(entry['result'])

    def record(self, dependency, key, function):
        try:
            result = function()
        except Exception as exc:
            entry = encode_error(exc)
        else:
            entry = {'result': encode(result)}
        with self.lock:
            (self.shared if dependency in SHARED else self.case).calls[key] = entry
        return entry

    def save(self):
        with self.lock:
            save_fixture(self.shared_path, self.shared)
            save_fixture(self.path, self.case)


class Proxy:
    """One proxy for an object's methods and for plain callables."""
    def __init__(self, tape, name, target):
        self.tape, self.name, self.target = tape, name, target

    def __getattr__(self, method):
        def invoke(*args, **kwargs):
            return self.tape.call(self.name, method, lambda: getattr(self.target, method)(*args, **kwargs), args, kwargs)
        return invoke

    def __call__(self, *args, **kwargs):
        return self.tape.call(self.name, '__call__', lambda: self.target(*args, **kwargs), args, kwargs)


@contextmanager
def socket_guard():
    """Allow only api.openai.com:443, at DNS, Python sockets and libpq's C-level connects."""
    resolve, connect, connect_ex = socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex
    addresses = set()
    lock = RLock()

    def guarded_resolve(host, port, *args, **kwargs):
        if host != 'api.openai.com' or str(port) != '443':
            raise RuntimeError(f'socket guard blocked {host}:{port}')
        rows = resolve(host, port, *args, **kwargs)
        with lock:
            addresses.update(row[4][0] for row in rows)
        return rows

    def check(address):
        with lock:
            allowed = isinstance(address, tuple) and address[0] in addresses and address[1] == 443
        if not allowed:
            raise RuntimeError(f'socket guard blocked {address}')

    def guarded_connect(sock, address):
        check(address)
        return connect(sock, address)

    def guarded_connect_ex(sock, address):
        check(address)
        return connect_ex(sock, address)

    def blocked_db(*args, **kwargs):
        raise RuntimeError('socket guard blocked libpq connection')

    with patch('socket.getaddrinfo', guarded_resolve), patch.object(socket.socket, 'connect', guarded_connect), \
            patch.object(socket.socket, 'connect_ex', guarded_connect_ex), patch('psycopg.connect', blocked_db), \
            patch('psycopg2.connect', blocked_db):
        yield


def environment(mode):
    from dotenv import load_dotenv
    if os.getenv('EVAL_ENV_FILE'):
        load_dotenv(os.environ['EVAL_ENV_FILE'], encoding='utf-8-sig')
    # Without it, program_requirements falls back to the KIMI_AUTH_URL host, which may run another checkout.
    if mode == 'record' and not os.getenv('COURSE_RADAR_API_URL'):
        raise SystemExit('Set COURSE_RADAR_API_URL to the API to record from.')
    # PGOPTIONS makes every database session without its own options read-only; the catalog sessions set their own.
    os.environ.update(LANGCHAIN_TRACING_V2='false', LANGCHAIN_TRACING='false', LANGSMITH_TRACING='false',
                      LANGFUSE_TRACING_ENABLED='false', PGOPTIONS='-c default_transaction_read_only=on')
    for name in ('LANGFUSE_SECRET_KEY', 'LANGFUSE_PUBLIC_KEY'):
        os.environ.pop(name, None)
    if mode == 'replay':
        for name in ('KIMI_AUTH_URL', 'COURSE_RADAR_API_URL', 'TAVILY_API_KEY', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            os.environ.pop(name, None)
        for name in ('AGENT_DATABASE_URL', 'DATABASE_URL_UNPOOLED', 'DATABASE_URL'):
            os.environ[name] = 'postgresql://synthetic:synthetic@127.0.0.1:1/closed?connect_timeout=1'


def synthetic_rows(query):
    """Neutral search results for one production query, the same every time. No person, post, page or opinion is real."""
    site = re.search(r' site:(\S+)$', query)
    codes = list(dict.fromkeys(re.findall(r'"([A-Z]{2,8} \d{1,4}[A-Z]{0,3})"', query)
                               or re.findall(r'^SJSU ([A-Z]{2,8} ?\d{1,4}[A-Z]{0,3})\b', query)))
    url, title, content = {
        'reddit.com': ('www.reddit.com/r/SJSU/comments/synthetic-eval-', 'Synthetic post about',
                       'Synthetic example. At SJSU, {} had regular assignments, exams and a moderate workload.'),
        'ratemyprofessors.com': ('www.ratemyprofessors.com/synthetic-eval-', 'Synthetic SJSU page about',
                                 'Synthetic example. SJSU {}: lectures, homework and exams follow the course outline.'),
        'sjsu.edu': ('www.sjsu.edu/synthetic-eval-', 'Synthetic SJSU course page:',
                     'Synthetic example. {} introduces its subject, practices its main methods and ends with a project.'),
        None: ('www.reddit.com/r/SJSU/comments/synthetic-eval-web-', 'Synthetic post about',
               'Synthetic example. At SJSU, students in {} described weekly work and group assignments.'),
    }[site[1] if site else None]
    # A search returns at most four rows, so more courses than that share rows.
    groups = [codes[start::4] for start in range(min(4, len(codes)))]
    return [{'url': f'https://{url}' + '-'.join(group).lower().replace(' ', '-'), 'title': f'{title} {", ".join(group)}',
             'content': content.format(', '.join(group))} for group in groups]


def synthetic_search():
    from ..research_agent import ResearchAgent
    return patch.object(ResearchAgent, '_search', lambda self, query, deadline: synthetic_rows(query))


def stand_in(dependency, method, args, kwargs):
    """The entry for an unrecorded call whose answer needs no recording, or None. Advisor wording varies per run."""
    if (dependency, method) == ('search', '__call__') and len(args) == 1 and isinstance(args[0], str) and not kwargs:
        return {'result': encode(synthetic_rows(args[0]))}  # what recording saves
    if (dependency, method) == ('transcript', 'facts'):
        from ..transcripts import TranscriptService, account_owner
        try:
            owner = signature(TranscriptService.facts).bind(None, *args, **kwargs).arguments['owner']
            account_owner(owner)  # production checks this before it reads the question or the store
        except TypeError:
            return None
        except PermissionError as exc:
            return encode_error(exc)
    return None


def rating_unavailable(profile_id):
    """What production's fetch raises when the source does not answer 200. lookup() then reports it as not verified."""
    raise ValueError('Rating source unavailable')


def build(case, mode):
    """The advisor create_runtime_graph builds, with recorded dependencies and the case's date."""
    from langchain_openai import ChatOpenAI
    from ..availability import Availability
    from ..catalog import CatalogRepository
    from ..catalog_rag import CatalogRAG
    from ..graph import OPENAI_MODEL_ID, build_advisor
    from ..kimi_budget import active_budget, charge
    from ..professor_ratings import ProfessorRatings, professor_ratings
    from ..research_agent import ResearchAgent
    from ..schedule_data import read_sections
    from ..transcripts import TranscriptService
    from ..web_search_agent import create_web_search_agent

    def today():
        return case.today

    def model(name, timeout, tokens):
        return ChatOpenAI(model=name, temperature=0, max_retries=0, timeout=timeout, max_tokens=tokens,
                          api_key=os.getenv('OPENAI_API_KEY'), base_url='https://api.openai.com/v1')

    tape = Tape(EVALS / case.fixtures, mode)
    large = model(OPENAI_MODEL_ID, 35, 2500)
    small = model(os.getenv('KIMI_SMALL_MODEL', 'gpt-4.1-mini'), 25, 2000)
    repository = CatalogRepository()
    availability = Availability(Proxy(tape, 'repository', repository), sections=Proxy(tape, 'sections', read_sections))
    availability.requirements._get = Proxy(tape, 'requirements', availability.requirements._get)
    # Not CachedWebAgent: its calendar cache writes to Postgres. Callers read only "result".
    search = create_web_search_agent(today=today)
    web = SimpleNamespace(invoke=lambda data, config=None: {'result': search.invoke(data, config)['result']})
    request = ResearchAgent()._search

    # Freeze only the search: ResearchAgent builds the queries, filters rows and calls its summary model itself.
    # The charge stays live so a replayed turn spends the same search budget, and never ends up in a fixture.
    def research_search(query, deadline):
        deadline = charge('searches', deadline)

        def uncharged():
            context = copy_context()
            context.run(active_budget.set, None)
            return context.run(request, query, deadline)
        return tape.call('search', '__call__', uncharged, [query], {})
    advisor = build_advisor(large, small, availability, Proxy(tape, 'web', web), catalog=Proxy(tape, 'rag', CatalogRAG()),
                            transcript=Proxy(tape, 'transcript', TranscriptService(repository)),
                            reviews=ResearchAgent(search=research_search, model=small),
                            # Freeze only the fetch: matching names to profiles stays production's, and no URL is saved.
                            ratings=ProfessorRatings(Proxy(tape, 'ratings', rating_unavailable), professor_ratings.snapshot),
                            today=today, direct_requirements=True, structured_requirements=True)
    answers, progress = advisor.answers, advisor.answers.progress
    load_tables = answers.tables
    frozen_tables = Proxy(tape, 'answers', SimpleNamespace(tables=lambda: (load_tables(), answers._terms)))
    frozen_catalog = Proxy(tape, 'progress', SimpleNamespace(catalog=progress.catalog))
    loaded, catalogs = {}, {}

    # Production caches both for ten minutes, so decode each once per turn.
    def tables():
        if not loaded:
            loaded['tables'], answers._terms = frozen_tables.tables()
        return loaded['tables']

    def catalog(program):
        if program not in catalogs:
            catalogs[program] = frozen_catalog.catalog(program)
        return catalogs[program]
    answers.tables, progress.catalog = tables, catalog
    advisor.replay_tape = tape
    return advisor


class CallLimit(BaseCallbackHandler):
    """Counts model calls in a file and, when EVAL_MODEL_CALL_CAP is set, stops a call before it is sent past that cap."""
    raise_error = True

    def __init__(self, path=OUT / 'model_calls.json'):
        self.path, self.calls, self.blocked, self.lock = path, 0, 0, RLock()

    def on_chat_model_start(self, serialized, messages, **kwargs):
        with self.lock:
            cap = os.getenv('EVAL_MODEL_CALL_CAP')
            try:
                total = json.loads(self.path.read_text())['calls'] if self.path.exists() else 0
                capped = bool(cap) and total >= int(cap)
                if not capped:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self.path.write_text(json.dumps({'calls': total + 1}), encoding='utf8')
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # Callers such as understand() swallow this, so "blocked" is what stops the run.
                self.blocked += 1
                raise RuntimeError(f'Model call counter unusable ({type(exc).__name__})') from exc
            if capped:
                self.blocked += 1
                raise RuntimeError('Model call cap reached')
            self.calls += 1


def turn(case):
    """The state production starts this case's turn with."""
    from ..contracts import BrowserContext
    from ..graph import turn_state
    case = case.model_copy(deep=True)  # runs of a case must not share what a turn could edit
    context = BrowserContext.model_validate_json((EVALS / case.app_context).read_text(encoding='utf8')).model_dump()
    state = turn_state(case.message, context, history=case.recent, preferences=case.preferences)
    state.update(pending_clarification=case.open_request, answer_form=case.answer_form)
    return state


def metered(work, *args):
    """(result, error, metrics) of one turn's work, with every model call in it counted."""
    from langchain_core.runnables.config import set_config_context
    from ..kimi_budget import Budget, active_budget
    # server.py loads the repository .env on import, which would restore what environment() removed.
    with patch('dotenv.load_dotenv', return_value=False):
        from ..server import RequestUsage

    usage, limit = RequestUsage(), CallLimit()
    result, error = None, None
    budget_token = active_budget.set(Budget().start())
    started = time.monotonic()
    try:
        # The advisor passes no config to its models; they inherit these callbacks from the context.
        with set_config_context({'callbacks': [usage, limit]}) as scope:
            result = scope.run(work, *args)
    except Exception as exc:
        error = f'{type(exc).__name__}: {exc}'
    finally:
        latency = round((time.monotonic() - started) * 1000)
        active_budget.reset(budget_token)
    return result, error, {'usage': usage.by_model, 'latency_ms': latency,
                           'model_calls': limit.calls, 'model_calls_blocked': limit.blocked}


@contextmanager
def classifiers_recorded(advisor):
    """Yield ({name: what it returned}, {name: exception class}). One that raised returned None; a missing one never ran."""
    returned, failed = {}, {}

    def listen(name, function):
        def call(*args, **kwargs):
            returned[name] = None
            try:
                got = function(*args, **kwargs)
            except Exception as exc:
                failed[name] = type(exc).__name__
                raise
            value = got[0] if name == 'form' else got
            returned[name] = value.model_dump(mode='json') if hasattr(value, 'model_dump') else value
            return got
        return call

    answers = getattr(advisor, 'answers', None)
    with ExitStack() as stack:
        for name, owner, method in (('understanding', advisor, 'understander'), ('form', answers, 'fill'),
                                    ('confirm', answers, 'confirm_reply')):
            if getattr(owner, method, None) is not None:
                stack.enter_context(patch.object(owner, method, listen(name, getattr(owner, method))))
        yield returned, failed


def run_case(case, mode, config='full'):
    """One turn. no_verifier skips verify() for answers, never verify_action_request(); no_classifier has no understander."""
    from .. import advisor_loop
    from ..verifier import Verdict

    state = turn(case)
    with synthetic_search() if mode == 'record' else nullcontext():
        advisor = build(case, mode)
    if config == 'no_classifier':
        advisor.understander = None
    tape, authorized = advisor.replay_tape, []
    real_authorize = advisor_loop.verify_action_request

    def authorize(message, decision, *args, **kwargs):
        verdict = real_authorize(message, decision, *args, **kwargs)
        if verdict['verdict'] == 'pass':
            authorized.append(deepcopy(decision))
        return verdict

    spies = {'verify': Mock(wraps=advisor_loop.verify), 'verify_action_request': Mock(wraps=authorize)}
    installed = dict(spies)
    if config == 'no_verifier':
        # salvage() looks verify up in the same module, so its recheck is skipped too.
        spies['verify_skipped'] = installed['verify'] = Mock(side_effect=lambda *a, **k: Verdict(verdict='pass').model_dump())
    with ExitStack() as stack:
        returned, failed = stack.enter_context(classifiers_recorded(advisor))
        for name, spy in installed.items():
            stack.enter_context(patch.object(advisor_loop, name, spy))
        if advisor.understander is not None:
            spies['understand'] = stack.enter_context(patch.object(advisor, 'understander', wraps=advisor.understander))
        result, error, metrics = metered(advisor.run, state)
    result = result or {}
    if mode == 'record':
        if metrics['model_calls_blocked']:
            raise RuntimeError('Model call cap reached while recording; fixtures not saved')
        tape.save()
    nodes = [e['node'] for e in result.get('events', [])]
    route = ('confirm' if 'answer.confirm' in nodes else
             'template' if result.get('advisor_metrics', {}).get('ended_by') == 'answer_template' else 'loop')
    return {'state': result, 'route': route if result else None,
            'unexpected_calls': tape.unexpected_calls, 'trace': tape.trace, 'error': error,
            'counts': {'understand': 0, **{name: spy.call_count for name, spy in spies.items()}},
            'returned': returned, 'failed': failed, 'authorized': authorized, **metrics}


def named_courses(case, known, parts=None):
    """(catalog code, as written) for each known course in a case's text."""
    text = json.dumps(parts or [case.message, case.recent, case.open_request, case.answer_form,
                                case.expected_answer.model_dump()], ensure_ascii=False)
    for match in re.finditer(r'(?<![A-Za-z])([A-Za-z]{2,5}) ?(\d{1,3}[A-Za-z]{0,3})\b', text):
        code = f'{match[1]} {match[2]}'.upper()
        if code in known:
            yield code, match[0]


def prewarm(cases):
    """Record the reads any turn can make, through the same methods production calls."""
    from ..contracts import BrowserContext
    from ..advisor_loop import REVIEW_NEEDS
    from ..requirement_query import CAMPUS, CATALOG_YEAR, term_context
    from ..web_contracts import parse_term
    seen = set()
    for case in cases:
        with synthetic_search():
            advisor = build(case, 'record')
        availability, repository = advisor.availability, advisor.availability.repository
        context = BrowserContext.model_validate_json((EVALS / case.app_context).read_text(encoding='utf8')).model_dump()
        program, tables = context['program_id'], advisor.answers.tables()
        if case.app_context not in seen:
            seen.add(case.app_context)
            advisor.review_plan(context)
            advisor.answers.progress.catalog(program)
            requirements = availability.requirements
            requirements.programs()
            names = [row['id'] for row in requirements.menu(program, CATALOG_YEAR)]
            for name in names:
                requirements.for_catalog(program, name, CATALOG_YEAR)
            for name in names + [row['label'].split(' - ', 1)[0].removeprefix('Legacy ') for row in CAMPUS.values()]:
                requirements.get(program, name)
        known = set(tables.titles) | {row['courseCode'] for rows in tables.sections.values() for row in rows}
        timing = term_context(case.today)
        first = parse_term(timing['current_term_id'] or timing['next_term_id']).index
        terms = [term for term in context['term_to_slot'] if parse_term(term).index >= first]
        for code, written in dict.fromkeys(named_courses(case, known)):
            for query in dict.fromkeys((code, code.replace(' ', ''), written)):
                repository.find(program, query)
                repository.find(program, query, None)
            for term in terms:
                availability.check_fit(code, term, context)
                names = [name for row in tables.sections.get(term, []) if row['courseCode'] == code
                         for name in row.get('instructors') or []]
                for start in range(0, len(names), 8):  # lookup() reads eight names
                    advisor.ratings.lookup(names[start:start + 8])
        asked = list(dict.fromkeys(code for code, _ in named_courses(case, known, [case.message])))
        if set((case.expect or {}).get('needs') or ()) & REVIEW_NEEDS or 'course_research' in case.tools.required:
            sources, state = ['reddit', 'ratemyprofessors', 'web'], turn(case)
            for codes in [*permutations(asked, 1), *permutations(asked, 2)]:
                advisor.read('course_reviews', {'codes': list(codes), 'sources': sources}, state)
            for code in asked:
                advisor.read('course_research', {'code': code}, state)
                advisor.read('review_research', {'code': code, 'term': timing['next_term_id'], 'sources': sources}, state)
        advisor.replay_tape.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('record', 'replay'))
    parser.add_argument('--case')
    parser.add_argument('--runs', type=int, default=1)
    parser.add_argument('--prewarm', action='store_true')
    args = parser.parse_args()
    if args.prewarm and args.mode != 'record':
        parser.error('--prewarm only records')
    if args.runs < 1:
        parser.error('--runs must be positive')
    environment(args.mode)
    lines = (EVALS / 'cases.jsonl').read_text(encoding='utf8').splitlines()
    cases = [case for case in (Case.model_validate_json(line) for line in lines if line.strip())
             if args.case in (None, case.id)]
    if not cases:
        parser.error('Unknown case')
    if args.prewarm:
        return prewarm(cases)
    OUT.mkdir(exist_ok=True)
    with socket_guard() if args.mode == 'replay' else nullcontext():
        for case in cases:
            for run in range(1, args.runs + 1):
                result = run_case(case, args.mode)
                state = result.pop('state')
                row = {'case': case.id, 'mode': args.mode, 'run': run, 'label_route': case.route, **result,
                       'kind': state.get('kimi_decision', {}).get('kind'), 'steps': state.get('steps'),
                       'events': state.get('events', []), 'reply': state.get('reply'), 'metrics': state.get('advisor_metrics')}
                output = json.dumps(row, ensure_ascii=False, default=str)
                print(output, flush=True)
                with (OUT / 'prototype_runs.jsonl').open('a', encoding='utf8') as stream:
                    stream.write(output + '\n')


if __name__ == '__main__':
    main()
