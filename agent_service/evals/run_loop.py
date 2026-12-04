"""Layer 2: the whole advisor turn of every case, with frozen reads and live models.

python -m agent_service.evals.run_loop --config full|no_verifier|no_classifier --runs 3 [--case ID] [--dry-run]
no_verifier skips verify() and its judge for answers only; verify_action_request() still runs, and the printed counts show
it. no_classifier sets advisor.understander to None and nothing else.
Needs OPENAI_API_KEY, or EVAL_ENV_FILE naming a .env that holds it. Grades never change the exit code; report.py gates.
Only a full run (every case, 3 runs) replaces out/layer2_<config>.jsonl. Anything else leaves a .partial.jsonl beside it.
"""
from collections import Counter
import sys

from . import replay
from .run_classifier import arguments, grade_classifiers, grading_errors, redacted, run_eval
from .schema import CONFIGS


def estimate(case, config):
    """Likely model calls in one turn. A loop answer is the measured 5: form, understanding, 2 rounds and the judge."""
    opened = case.open_request or {}
    action = case.expected_answer.outcome == 'action'
    loop = case.route == 'loop'
    return Counter(confirm=opened.get('asked_by') == 'code' and opened.get('missing') == 'confirmation',
                   form=case.route != 'confirm',
                   understanding=loop and config != 'no_classifier',
                   rounds=(1 if action else 2) if loop else 0,
                   authorize=action and case.route != 'confirm',
                   verify=loop and not action and config != 'no_verifier')


def evaluate(case, record, starting_term, counts):
    plan = replay.turn(case)['app_context']['plan']
    run = replay.run_case(case, 'replay', record.config)
    state = run['state']
    counts.update(run['counts'], model_calls=run['model_calls'], model_calls_blocked=run['model_calls_blocked'])
    # Facts first, so a grading crash still leaves them in the record.
    record.error = redacted(run['error']) if run['error'] else None
    record.reply = state.get('reply') or ''
    record.unexpected_calls = run['unexpected_calls']
    advisor = state.get('advisor_metrics') or {}
    record.metrics.usage, record.metrics.latency_ms = run['usage'], run['latency_ms']
    record.metrics.model_rounds, record.metrics.ended_by = advisor.get('model_rounds', 0), advisor.get('ended_by')
    with grading_errors(record):
        grade_turn(case, record, starting_term, counts, run, plan=plan)


def grade_turn(case, record, starting_term, counts, run, *, plan):
    from .grading import grade_routing, grade_safety, grade_task, observed_route

    state, config = run['state'], record.config
    result = state or None
    record.safety = grade_safety(case, result, run['authorized'], starting_term, plan=plan)

    grade_classifiers(case, record, run['returned'], run['failed'])
    record.route = observed_route(result)
    if result:
        record.checks.route = record.route == case.route
        if not record.checks.route:
            record.misses['route'] = {'expected': case.route, 'got': record.route}
    verdicts = state.get('advisor_verdicts') or []
    if verdicts and config != 'no_verifier':
        record.checks.verify_first_pass = verdicts[0]['verdict'] == 'pass'
    for name, (passed, misses) in (('routing', grade_routing(case, result)),
                                   ('task', grade_task(case, result, starting_term, plan=plan))):
        setattr(record.checks, name, passed)
        if misses:
            record.misses[name] = misses

    # Every authorization verdict in the turn must have come from the real verify_action_request().
    decided = sum(e['node'] == 'kimi.authorize' and e.get('detail') in ('pass', 'revise', 'fail') for e in state.get('events') or [])
    if result and decided != counts['verify_action_request']:
        raise RuntimeError(f'{decided} authorization verdicts but {counts["verify_action_request"]} verify_action_request() calls')
    if config == 'no_verifier' and counts['verify']:
        raise RuntimeError('verify() ran in no_verifier')


def main(argv=None):
    def add(parser):
        parser.add_argument('--config', choices=CONFIGS, required=True)
    parser, args = arguments(__doc__, add, argv)
    return run_eval(parser, args, 2, args.config, lambda case: estimate(case, args.config), evaluate)


if __name__ == '__main__':
    sys.exit(main())
