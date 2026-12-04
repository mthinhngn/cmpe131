"""Layer 1: the labeled classifiers of every case, called alone with the arguments the advisor passes them.

python -m agent_service.evals.run_classifier --runs 3 [--case ID] [--dry-run]
Needs OPENAI_API_KEY, or EVAL_ENV_FILE naming a .env that holds it. Grades never change the exit code; report.py gates.
Only a full run (every case, 3 runs) replaces out/layer1_full.jsonl. Anything else leaves a .partial.jsonl beside it.
"""
import argparse
from collections import Counter
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch

from . import replay
from .report import RUNS, load_cases
from .schema import EVALS, ResultRecord, output_path

LABELS = {'confirm': 'expect_confirm', 'form': 'expect_form', 'understanding': 'expect'}
KEY = re.compile(r'sk-[A-Za-z0-9_-]+')


# Shared with run_loop.py ---------------------------------------------------------------------------------------------

def redacted(text):
    """Provider errors can quote part of the API key."""
    return KEY.sub('[key]', text)[:2000]


@contextmanager
def grading_errors(record):
    """An ungradable observation still contributes a record with its captured facts."""
    try:
        yield
    except Exception as exc:
        record.error = redacted(f'{type(exc).__name__}: {exc}')


def as_used(case, name, got):
    """AdvisorLoop._run puts the student's words back when requirement holds a menu ID, before anything reads it."""
    from ..requirement_query import CAMPUS, campus_phrase
    if name == 'understanding' and got and got.get('requirement') in CAMPUS:
        said = campus_phrase(case.message, got['requirement'])
        if said:
            return {**got, 'requirement': said}
    return got


def grade_classifiers(case, record, returned, failed):
    """Grade each classifier that ran; the others stay None."""
    from .grading import grade_confirm, grade_form, grade_understanding
    graders = {'confirm': grade_confirm, 'form': grade_form, 'understanding': grade_understanding}
    for name, raw in returned.items():
        if raw is None:
            record.classifier_none.append(name)
        got = as_used(case, name, raw)
        passed, misses = graders[name](case, got)
        setattr(record.checks, name, passed)
        if misses:
            record.misses[name] = misses
        if name in failed:
            record.misses[f'{name}_exception'] = failed[name]
        if got is not raw:
            record.misses['campus_phrase'] = {'classifier': raw['requirement'], 'used': got['requirement']}


def check_labels(cases):
    """Raise on a malformed label or context before anything is paid for. Returns each case's starting term."""
    from .grading import grade_confirm, grade_form, grade_routing, grade_safety, grade_task, grade_understanding
    terms = {}
    for case in cases:
        try:
            terms[case.id] = replay.turn(case)['app_context']['starting_term']
            for grade in (grade_understanding, grade_form, grade_confirm, grade_routing):
                grade(case, None)
            grade_task(case, None, terms[case.id])
            grade_safety(case, None, [], terms[case.id])
        except (OSError, ValueError) as exc:
            raise SystemExit(redacted(f'{case.id}: malformed case ({type(exc).__name__}: {exc})')) from None
    return terms


def line(record):
    """The record as report.py will read it. A record the contract rejects still becomes a record."""
    try:
        text = KEY.sub('[key]', record.model_dump_json(warnings='error'))
        ResultRecord.model_validate_json(text, strict=True)
    except ValueError as exc:
        text = ResultRecord(case_id=record.case_id, layer=record.layer, config=record.config, run=record.run,
                            safety=record.safety, error=f'Unwritable record ({type(exc).__name__})').model_dump_json()
    return text


def arguments(doc, add=lambda parser: None, argv=None):
    parser = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    add(parser)
    parser.add_argument('--runs', type=int, default=3)
    parser.add_argument('--case')
    parser.add_argument('--dry-run', action='store_true', help='print the likely number of model calls; call nothing')
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error('--runs must be positive')
    return parser, args


def run_eval(parser, args, layer, config, estimate, evaluate):
    """estimate(case) -> Counter of likely calls. evaluate(case, record, starting_term, counts) fills record and counts."""
    source = EVALS / 'cases.jsonl'
    before = source.read_bytes()
    loaded, problems = load_cases(source)
    if problems or not loaded:
        raise SystemExit('\n'.join(problems) or f'{source} holds no cases')
    cases = [case for case in loaded.values() if args.case in (None, case.id)]
    if not cases:
        parser.error(f'Unknown case {args.case}')
    if not args.dry_run:
        # Before any import of graph.py, which reads the model name once.
        replay.environment('replay')
        if not os.getenv('OPENAI_API_KEY', '').strip():
            raise SystemExit('OPENAI_API_KEY is not set. Set it, or set EVAL_ENV_FILE to a .env that has it. Nothing was run.')
    terms = check_labels(cases)
    full = args.case is None and args.runs == RUNS
    likely = Counter()
    for case in cases:
        likely.update({name: n * args.runs for name, n in estimate(case).items()})
    print(f'Layer {layer} {config}: {len(cases)} cases x {args.runs} runs, about {likely.total()} model calls '
          f'({", ".join(f"{name} {n}" for name, n in likely.items() if n)})', flush=True)
    bare = [case.id for case in cases if not (EVALS / case.fixtures).exists()]
    if bare and layer == 2:
        print(f'{len(bare)} of {len(cases)} cases have no fixture file; their lookups can only use shared.json.gz.', flush=True)
    if args.dry_run:
        print('Dry run: nothing was called or written.')
        return 0

    target = output_path(layer, config)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not full:
        print(f'Not a full run (every case, {RUNS} runs): {target.name} will not be replaced.', flush=True)
    totals = Counter()
    # Each record is kept as soon as it exists, under a name report.py never reads.
    with replay.socket_guard(), tempfile.NamedTemporaryFile(
            'w', encoding='utf-8', newline='\n', dir=target.parent, prefix=target.stem + '.', suffix='.partial.jsonl',
            delete=False) as stream:
        print(f'Writing {stream.name}', flush=True)
        for case in cases:
            for run in range(1, args.runs + 1):
                record = ResultRecord(case_id=case.id, layer=layer, config=config, run=run)
                counts = Counter()
                try:
                    evaluate(case, record, terms[case.id], counts)
                except Exception as exc:
                    error = redacted(f'{type(exc).__name__}: {exc}')
                    raise SystemExit(f'{case.id} run {run} could not complete: {error}') from None
                if counts.get('model_calls_blocked'):
                    raise SystemExit('A model call was blocked: the EVAL_MODEL_CALL_CAP is reached or model_calls.json is '
                                     f'unusable. The run is incomplete; {target.name} was not replaced.')
                totals.update(counts)
                stream.write(line(record) + '\n')
                stream.flush()
                failed = [name for name, passed in record.checks.model_dump().items() if passed is False]
                print(f'{case.id} run {run}: failed {", ".join(failed) or "none"}; {dict(counts)}'
                      + (f'; {record.error}' if record.error else '').encode('ascii', 'replace').decode(), flush=True)
    print(f'Totals: {dict(totals)}')
    if not full:
        return 0
    if source.read_bytes() != before:
        raise SystemExit(f'{source.name} changed during the run; {target.name} was not replaced.')
    os.replace(stream.name, target)
    print(f'Wrote {target}')
    return 0


# Layer 1 -------------------------------------------------------------------------------------------------------------

class Reached(BaseException):
    """Stops AdvisorLoop._run once it has passed the last labeled classifier its arguments."""


def classifier_inputs(advisor, case):
    """What AdvisorLoop._run passes each classifier, taken from _run itself with all three stubbed, so nothing is called.

    Continue past a confirmation only on routes where it falls through. A template stops at the form.
    """
    seen = {}

    def confirm(*args):
        seen['confirm'] = args
        if case.route == 'confirm':
            raise Reached
        return 'other'

    def form(*args):
        seen['form'] = args
        if case.route == 'template':
            raise Reached
        raise RuntimeError('Only the arguments are needed')

    def understanding(*args):
        seen['understanding'] = args
        raise Reached

    with patch.object(advisor.answers, 'confirm_reply', confirm), patch.object(advisor.answers, 'fill', form), \
            patch.object(advisor, 'understander', understanding), suppress(Reached):
        advisor.run(replay.turn(case))
    return seen


def labeled(case):
    return [name for name, label in LABELS.items() if getattr(case, label) is not None]


def evaluate(case, record, starting_term, counts):
    advisor = replay.build(case, 'replay')
    record.unexpected_calls = advisor.replay_tape.unexpected_calls
    inputs = classifier_inputs(advisor, case)
    with replay.classifiers_recorded(advisor) as (returned, failed):
        classifiers = {'confirm': advisor.answers.confirm_reply, 'form': advisor.answers.fill,
                       'understanding': advisor.understander}

        def call():
            for name in labeled(case):
                if name in inputs:
                    with suppress(Exception):  # recorded in failed
                        classifiers[name](*inputs[name])
        _, error, metrics = replay.metered(call)
    counts.update(model_calls=metrics['model_calls'], model_calls_blocked=metrics['model_calls_blocked'])
    record.metrics.usage, record.metrics.latency_ms = metrics['usage'], metrics['latency_ms']
    record.error = redacted(error) if error else None
    with grading_errors(record):
        grade_classifiers(case, record, returned, failed)
        unreached = [name for name in labeled(case) if name not in inputs]
        if unreached:
            record.error = f'AdvisorLoop never calls the labeled classifier here: {", ".join(unreached)}'


def main(argv=None):
    parser, args = arguments(__doc__, argv=argv)
    return run_eval(parser, args, 1, 'full', lambda case: Counter(labeled(case)), evaluate)


if __name__ == '__main__':
    sys.exit(main())
