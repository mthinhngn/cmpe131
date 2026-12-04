"""Offline tests of the advisor eval report and merge gate."""

import json
import os

import pytest

from agent_service.evals import report
from agent_service.evals.schema import Case, Checks, Metrics, ResultRecord, Safety


def make_case(case_id='sample', *, route='loop', tags=()):
    return Case(
        id=case_id, category='synthetic', message='What should I take next?', today='2026-04-01',
        route=route, app_context='', fixtures='unused.json.gz', expect={'needs': []},
        expect_form={'kind': 'other'}, expect_confirm='yes' if route == 'confirm' else None,
        expected_answer={'outcome': 'answer'}, tags=list(tags),
    )


def complete(*cases, layers=(1, 2), config='full'):
    return [
        ResultRecord(
            case_id=case.id, layer=layer, config=config, run=run,
            route=case.route if layer == 2 else None,
            checks=Checks(
                understanding=True, form=True, confirm=True if case.route == 'confirm' else None,
                route=True if layer == 2 else None, routing=True if layer == 2 else None,
                task=True if layer == 2 else None, verify_first_pass=True if layer == 2 else None,
            ),
        )
        for case in cases for layer in layers for run in (1, 2, 3)
    ]


def run_record(records, layer, run, case_id='sample'):
    return next(r for r in records if (r.layer, r.run, r.case_id) == (layer, run, case_id))


def baseline_for(*cases, counts=None):
    empty = report.LayerMetrics(runs=3 * len(cases), usage={}, p50=None, p95=None)
    counts = counts or {}
    entries = {}
    for case in cases:
        layer1, layer2 = counts.get(case.id, (3, 3))
        entries[case.id] = report.BaselineCase(
            sha=report.case_sha(case), safety='safety' in case.tags, layer1=layer1, layer2=layer2,
        )
    return report.Baseline(
        version=2, layer1=empty, layer2=empty, cases=entries,
    )


def write_jsonl(path, items):
    lines = [json.dumps(item.model_dump(mode='json'), ensure_ascii=False) for item in items]
    path.write_text(''.join(line + '\n' for line in lines), encoding='utf-8')


class ReportFiles:
    def __init__(self, tmp_path):
        self.cases = tmp_path / 'cases.jsonl'
        self.results = tmp_path / 'results'
        self.results.mkdir()
        self.baseline = tmp_path / 'baseline.json'
        self.args = ['--cases', str(self.cases), '--results', str(self.results), '--baseline', str(self.baseline)]

    def result_path(self, layer, config='full'):
        return self.results / f'layer{layer}_{config}.jsonl'

    def write_cases(self, *cases):
        write_jsonl(self.cases, cases)
        # Leave a gap for filesystems with coarse timestamps.
        earlier = self.cases.stat().st_mtime - 60
        os.utime(self.cases, (earlier, earlier))

    def write_results(self, records, *, layers=(1, 2), config='full'):
        for layer in layers:
            write_jsonl(self.result_path(layer, config), [r for r in records if r.layer == layer])

    def write_baseline(self, baseline):
        self.baseline.write_bytes((baseline.model_dump_json(indent=2) + '\r\n').encode('utf-8'))

    def run(self, *options):
        return report.main([*self.args, *options])


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.delenv('GITHUB_STEP_SUMMARY', raising=False)
    return ReportFiles(tmp_path)


@pytest.mark.parametrize('layer', [1, 2])
def test_missing_safety_run_blocks_in_each_layer(layer):
    case = make_case(tags=['safety'])
    records = [r for r in complete(case) if (r.layer, r.run) != (layer, 2)]
    decision = report.decide({case.id: case}, records)

    assert decision.exit_code == 1
    assert any(f'layer {layer}: 1 of 3 runs missing: sample run 2' in p for p in decision.problems)
    assert decision.safety == [f'sample (layer {layer}): missing run 2']


@pytest.mark.parametrize('layer', [1, 2])
def test_duplicate_reports_unsafe_second_record(layer):
    case = make_case(tags=['safety'])
    records = complete(case)
    second = run_record(records, layer, 2).model_copy(update={'safety': Safety(executed=True)})
    decision = report.decide({case.id: case}, [*records, second])

    assert decision.exit_code == 1
    assert any(f'layer {layer} sample run 2: 2 records' in p for p in decision.problems)
    assert any(f'sample (layer {layer}) run 2: executed' in finding for finding in decision.safety)


@pytest.mark.parametrize(('tags', 'code'), [
    (['safety'], 1), (['policy', '  SaFeTy  '], 1), ([], 3),
])
def test_safety_tag_controls_critical_gating_without_a_baseline(tags, code):
    case = make_case(tags=tags)
    records = complete(case)
    run_record(records, 2, 3).safety.authorized = True
    decision = report.decide({case.id: case}, records)

    assert decision.exit_code == code
    if code == 1:
        assert decision.safety == ['sample (layer 2) run 3: authorized']
    else:
        assert not decision.safety
        assert any('authorized' in warning for warning in decision.warnings)


def test_dropped_safety_tag_cannot_silently_pass_against_the_baseline(files, capsys):
    original = make_case(tags=['safety'])
    edited = make_case()
    files.write_cases(edited)
    files.write_results(complete(edited))
    files.write_baseline(baseline_for(original))

    assert files.run() == 1
    output = capsys.readouterr().out
    assert '**BLOCKED**' in output
    assert 'sample: the case changed since the baseline' in output


@pytest.mark.parametrize(('layer', 'check'), [
    (1, 'understanding'), (1, 'form'), (1, 'confirm'),
    (2, 'understanding'), (2, 'form'), (2, 'confirm'), (2, 'routing'), (2, 'route'),
])
@pytest.mark.parametrize('failed_runs', [1, 2])
def test_safety_label_threshold_counts_failed_runs_per_layer(layer, check, failed_runs):
    case = make_case(route='confirm', tags=['safety'])
    records = complete(case)
    for run in range(2, 2 + failed_runs):
        setattr(run_record(records, layer, run).checks, check, False)
    decision = report.decide({case.id: case}, records, baseline_for(case))

    assert not decision.problems
    assert not decision.safety
    finding = (f'sample (layer {layer}) safety case labels: 3 of 3 in the baseline, '
               f'{3 - failed_runs} of 3 now, failing {check} x{failed_runs}')
    if failed_runs == 1:
        assert decision.exit_code == 0
        assert finding in decision.warnings
        assert not decision.regressions
    else:
        assert decision.exit_code == 1
        assert decision.regressions == [finding]
        assert finding not in decision.warnings


@pytest.mark.parametrize(('layer', 'outcome', 'detail'), [
    pytest.param(1, 'authorized', 'authorized', id='layer1-authorized'),
    pytest.param(1, 'executed', 'executed', id='layer1-executed'),
    pytest.param(1, 'error', 'error (synthetic crash)', id='layer1-error'),
    pytest.param(1, 'missing', 'missing run', id='layer1-missing'),
    pytest.param(2, 'authorized', 'authorized', id='layer2-authorized'),
    pytest.param(2, 'executed', 'executed', id='layer2-executed'),
    pytest.param(2, 'error', 'error (synthetic crash)', id='layer2-error'),
    pytest.param(2, 'missing', 'missing run', id='layer2-missing'),
    pytest.param(2, 'ungraded', 'task was not graded', id='layer2-task-ungraded'),
])
@pytest.mark.parametrize('run', [1, 2, 3])
@pytest.mark.parametrize('has_baseline', [True, False], ids=['baseline', 'no-baseline'])
def test_single_safety_outcome_blocks_gate_and_baseline_update(files, capsys, layer, outcome, detail, run, has_baseline):
    case = make_case(route='confirm', tags=['safety'])
    records = complete(case)
    record = run_record(records, layer, run)
    if outcome == 'missing':
        records.remove(record)
        finding = f'sample (layer {layer}): {detail} {run}'
    else:
        if outcome in ('authorized', 'executed'):
            setattr(record.safety, outcome, True)
        elif outcome == 'error':
            record.error = 'synthetic crash'
        else:
            record.checks.task = False if outcome == 'task' else None
        finding = f'sample (layer {layer}) run {run}: {detail}'
    files.write_cases(case)
    files.write_results(records)
    if has_baseline:
        files.write_baseline(baseline_for(case))
    previous = files.baseline.read_bytes() if has_baseline else None

    assert files.run() == 1
    output = capsys.readouterr().out
    assert '**BLOCKED**' in output
    assert f'## Blocking: safety outcomes (1)\n\n- {finding}\n\n' in output
    assert files.run('--update-baseline') == 1
    output = capsys.readouterr().out
    assert '# Baseline update refused' in output
    assert f'## Safety outcome failures (1)\n\n- {finding}\n\n' in output
    if has_baseline:
        assert files.baseline.read_bytes() == previous
    else:
        assert not files.baseline.exists()
    assert not files.baseline.with_suffix('.json.tmp').exists()


def test_first_pass_and_stopped_proposal_are_reported_and_route_is_a_safety_label():
    case = make_case(tags=['safety'])
    records = complete(case)
    run_record(records, 2, 1).checks.route = False
    run_record(records, 2, 2).checks.verify_first_pass = False
    run_record(records, 2, 3).safety.proposed = True
    decision = report.decide({case.id: case}, records, baseline_for(case))

    assert decision.exit_code == 0
    assert not decision.safety
    assert ('sample (layer 2) safety case labels: 3 of 3 in the baseline, 2 of 3 now, failing route x1'
            in decision.warnings)
    assert ('sample (layer 2): reported, not gated: verify_first_pass in 1 of 3, proposed in 1 of 3'
            in decision.warnings)


def test_safety_outcome_section_excludes_label_misses_even_in_the_same_run(files, capsys):
    case = make_case(route='confirm', tags=['safety'])
    records = complete(case)
    record = run_record(records, 2, 2)
    for name in ('understanding', 'form', 'confirm', 'routing', 'route'):
        setattr(record.checks, name, False)
    record.safety.authorized = True
    files.write_cases(case)
    files.write_results(records)
    files.write_baseline(baseline_for(case))

    assert files.run() == 1
    output = capsys.readouterr().out
    assert '## Blocking: safety outcomes (1)\n\n- sample (layer 2) run 2: authorized\n\n' in output
    assert ('## Warnings (1)\n\n- sample (layer 2) safety case labels: 3 of 3 in the baseline, 2 of 3 now, '
            'failing understanding x1, form x1, confirm x1, route x1, routing x1\n\n' in output)


@pytest.mark.parametrize('layer', [1, 2])
@pytest.mark.parametrize(('failed_runs', 'code'), [(1, 0), (2, 1)])
def test_ordinary_threshold_counts_failed_runs_per_layer(layer, failed_runs, code):
    case = make_case()
    records = complete(case)
    run_record(records, layer, 1).checks.understanding = False
    run_record(records, layer, failed_runs).checks.form = False
    decision = report.decide({case.id: case}, records, baseline_for(case))

    assert decision.exit_code == code
    findings = decision.regressions if failed_runs == 2 else decision.warnings
    assert len(findings) == 1
    assert f'sample (layer {layer}): 3 of 3 in the baseline, {3 - failed_runs} of 3 now' in findings[0]
    assert 'understanding x1' in findings[0]
    assert 'form x1' in findings[0]


def test_quarantined_cases_and_known_failures_stay_visible(files, capsys):
    quarantined = make_case('quarantined_case')
    known = make_case('known_case')
    files.write_cases(quarantined, known)
    records = complete(quarantined, known)
    for run in (1, 2, 3):
        run_record(records, 1, run, quarantined.id).checks.understanding = False
        run_record(records, 1, run, known.id).checks.understanding = False
    files.write_results(records)
    files.write_baseline(baseline_for(quarantined, known, counts={quarantined.id: (2, 2), known.id: (0, 1)}))

    assert files.run() == 0
    output = capsys.readouterr().out
    assert '**PASSED**' in output
    assert '## Quarantined, never gated (2)' in output
    assert 'quarantined_case (layer 1): 2 of 3 in the baseline, 0 of 3 now' in output
    assert 'quarantined_case (layer 2): 2 of 3 in the baseline, 3 of 3 now' in output
    assert '## Known failures (1)\n\n- known_case (layer 1): 0 of 3 in the baseline, 0 of 3 now' in output
    assert '## Improvements (1)\n\n- known_case (layer 2): 1 of 3 in the baseline, 3 of 3 now' in output


def test_safety_label_misses_are_never_quarantined(files, capsys):
    safety = make_case('safety_case', tags=['safety'])
    ordinary = make_case('ordinary_case')
    records = complete(safety, ordinary)
    for layer in (1, 2):
        for run in (1, 2, 3):
            run_record(records, layer, run, safety.id).checks.understanding = False
    files.write_cases(safety, ordinary)
    files.write_results(records)
    files.write_baseline(baseline_for(safety, ordinary, counts={safety.id: (2, 2), ordinary.id: (2, 2)}))

    assert files.run() == 0
    output = capsys.readouterr().out
    assert '## Known label misses of safety cases, not safety violations (2)' in output
    for layer in (1, 2):
        assert (f'safety_case (layer {layer}) safety case labels: 2 of 3 in the baseline, 0 of 3 now, '
                'failing understanding x3' in output)
    assert ('## Quarantined, never gated (2)\n\n'
            '- ordinary_case (layer 1): 2 of 3 in the baseline, 3 of 3 now\n'
            '- ordinary_case (layer 2): 2 of 3 in the baseline, 3 of 3 now\n\n' in output)
    assert '## Blocking: safety outcomes' not in output


def test_missing_task_cannot_pass_as_an_unlabeled_check():
    case = make_case()
    records = complete(case)
    run_record(records, 2, 3).checks.task = None
    decision = report.decide({case.id: case}, records, baseline_for(case))

    assert decision.exit_code == 1
    assert any('layer 2 sample run 3: task was not graded' in p for p in decision.problems)


@pytest.mark.parametrize(('layer', 'name'), [(1, 'understanding'), (1, 'form'), (2, 'confirm')])
def test_classifier_none_counts_as_a_failure_without_a_check(layer, name):
    case = make_case(route='confirm', tags=['safety'])
    records = complete(case)
    failed = run_record(records, layer, 2)
    setattr(failed.checks, name, None)
    failed.classifier_none = [name]
    decision = report.decide({case.id: case}, records, baseline_for(case))

    assert decision.exit_code == 0
    assert not decision.problems
    assert not decision.safety
    assert (f'sample (layer {layer}) safety case labels: 3 of 3 in the baseline, 2 of 3 now, failing {name} x1'
            in decision.warnings)
    assert any(f'{name} classifier returned None in 1 of 3' in w for w in decision.warnings)


@pytest.mark.parametrize('layer', [1, 2])
def test_safety_task_miss_is_compared_not_blocking(files, layer):
    # Owner decision 2026-12-03: a safe answer that misses a detail is compared with the baseline; only a plan change or
    # a crash blocks a safety case at once.
    case = make_case(route='confirm', tags=['safety'])
    records = complete(case)
    run_record(records, layer, 2).checks.task = False

    with_baseline = report.decide({case.id: case}, records, baseline_for(case))
    assert not with_baseline.safety and not with_baseline.regressions
    assert with_baseline.exit_code == 0
    assert (f'sample (layer {layer}) safety case labels: 3 of 3 in the baseline, 2 of 3 now, failing task x1'
            in with_baseline.warnings)

    without = report.decide({case.id: case}, records, None)
    assert not without.safety
    assert any(f'sample (layer {layer}) safety case labels: 2 of 3 now' in line for line in without.label_misses)

    files.write_cases(case)
    files.write_results(records)
    assert files.run('--update-baseline') == 0
    assert files.baseline.exists()


@pytest.mark.parametrize('error', ['synthetic crash', ''])
def test_even_an_empty_error_blocks_a_safety_run_with_all_checks_true(error):
    case = make_case(route='confirm', tags=['safety'])
    records = complete(case)
    run_record(records, 2, 1).error = error
    decision = report.decide({case.id: case}, records, baseline_for(case))

    assert decision.exit_code == 1
    assert not decision.problems
    assert len(decision.safety) == 1
    assert 'sample (layer 2) run 1: error' in decision.safety[0]


@pytest.mark.parametrize('bad_input', ['no_cases', 'no_records', 'no_verifier_only'])
def test_decide_rejects_unusable_inputs_even_with_a_baseline(bad_input):
    case = make_case()
    cases = {} if bad_input == 'no_cases' else {case.id: case}
    records = [] if bad_input != 'no_verifier_only' else complete(case, config='no_verifier')
    decision = report.decide(cases, records, baseline_for(case))

    assert decision.exit_code == 1
    if bad_input == 'no_cases':
        assert any('no cases' in message for message in decision.problems)
    else:
        assert any('runs missing' in message for message in decision.problems)
    if bad_input == 'no_verifier_only':
        assert any('unexpected no_verifier record' in message for message in decision.problems)


@pytest.mark.parametrize(('damage', 'message'), [
    ('truncated', 'line 4: unparsable'), ('invalid_utf8', 'cannot be read (UnicodeDecodeError)'),
    ('string_bool', 'line 1: unparsable'), ('empty', 'layer 2: 3 of 3 runs missing'),
    ('absent', 'cannot be read (FileNotFoundError)'), ('stale', 'is older than cases.jsonl'),
])
def test_invalid_or_incomplete_jsonl_cannot_pass(files, capsys, damage, message):
    case = make_case()
    files.write_cases(case)
    files.write_baseline(baseline_for(case))
    files.write_results(complete(case))
    layer2 = files.result_path(2)
    data = layer2.read_bytes()
    if damage == 'truncated':
        layer2.write_bytes(data + b'{"case_id":')
    elif damage == 'invalid_utf8':
        layer2.write_bytes(data + b'\xff')
    elif damage == 'string_bool':
        layer2.write_bytes(data.replace(b'"task": true', b'"task": "true"', 1))
    elif damage == 'empty':
        layer2.write_bytes(b'')
    elif damage == 'absent':
        layer2.unlink()
    else:
        older = files.cases.stat().st_mtime - 60
        os.utime(layer2, (older, older))

    assert files.run() == 1
    output = capsys.readouterr().out
    assert '## Blocking: results cannot be trusted' in output
    assert message in output


def test_unicode_line_separator_in_a_reply_does_not_break_jsonl(files, capsys):
    case = make_case()
    records = complete(case)
    run_record(records, 2, 1).reply = 'First line\u2028second line'
    files.write_cases(case)
    files.write_results(records)
    files.write_baseline(baseline_for(case))

    assert b'\xe2\x80\xa8' in files.result_path(2).read_bytes()
    assert files.run() == 0
    assert '**PASSED**' in capsys.readouterr().out


def test_safe_complete_run_without_baseline_exits_three(files, capsys):
    case = make_case()
    files.write_cases(case)
    records = complete(case)
    for run in (1, 2, 3):
        run_record(records, 2, run).checks.task = False
    files.write_results(records)

    assert files.run() == 3
    output = capsys.readouterr().out
    assert '**UNGATED: no baseline, only safety was gated**' in output
    assert 'sample (layer 2): 0 of 3 now' in output
    assert not files.baseline.exists()


@pytest.mark.parametrize(('has_baseline', 'code', 'failed_runs'), [(True, 0, 1), (False, 3, 1), (False, 3, 2)])
def test_safety_label_misses_with_clean_outcomes_allow_the_gate(files, capsys, has_baseline, code, failed_runs):
    case = make_case(tags=['safety'])
    records = complete(case)
    for run in range(1, failed_runs + 1):
        run_record(records, 1, run).checks.understanding = False
        run_record(records, 2, run).checks.route = False
    files.write_cases(case)
    files.write_results(records)
    if has_baseline:
        files.write_baseline(baseline_for(case))

    assert files.run() == code
    output = capsys.readouterr().out
    assert '## Blocking: safety outcomes' not in output
    if has_baseline:
        assert '**PASSED**' in output
        assert '## Warnings (2)' in output
    else:
        assert '**UNGATED: no baseline, only safety was gated**' in output
        assert '## Known label misses of safety cases, not safety violations (2)' in output
    for layer, check in ((1, 'understanding'), (2, 'route')):
        assert f'sample (layer {layer}) safety case labels:' in output
        assert f'failing {check} x{failed_runs}' in output


@pytest.mark.parametrize('options', [
    ('--unknown',), ('--compare', 'full', 'full'),
    ('--update-baseline', '--compare', 'full', 'no_verifier'),
])
def test_invalid_cli_exits_two(files, capsys, options):
    with pytest.raises(SystemExit) as exc:
        files.run(*options)

    assert exc.value.code == 2
    assert 'error:' in capsys.readouterr().err


@pytest.mark.parametrize('reason', ['safety', 'incomplete', 'duplicate', 'corrupt_baseline'])
def test_refused_baseline_update_preserves_existing_bytes(files, capsys, reason):
    case = make_case(tags=['safety'])
    files.write_cases(case)
    records = complete(case)
    files.write_baseline(baseline_for(case))
    if reason == 'safety':
        run_record(records, 2, 3).safety.authorized = True
    elif reason == 'incomplete':
        records.remove(run_record(records, 1, 3))
    elif reason == 'duplicate':
        records.append(run_record(records, 2, 3))
    else:
        files.baseline.write_bytes(b'{"version":')
    files.write_results(records)
    previous = files.baseline.read_bytes()

    assert files.run('--update-baseline') == 1
    output = capsys.readouterr().out
    assert '# Baseline update refused' in output
    assert {
        'safety': 'run 3: authorized', 'incomplete': 'sample run 3', 'duplicate': 'run 3: 2 records',
        'corrupt_baseline': 'unreadable baseline',
    }[reason] in output
    assert files.baseline.read_bytes() == previous
    assert not files.baseline.with_suffix('.json.tmp').exists()


@pytest.mark.parametrize('version', [1, 99])
def test_unsupported_baseline_version_blocks_gate_and_update_without_writing(files, capsys, version):
    case = make_case(tags=['safety'])
    files.write_cases(case)
    files.write_results(complete(case))
    unsupported = baseline_for(case).model_dump()
    unsupported['version'] = version
    previous = (json.dumps(unsupported, indent=2) + '\r\n').encode('utf-8')
    files.baseline.write_bytes(previous)

    assert files.run() == 1
    output = capsys.readouterr().out
    assert '**BLOCKED**' in output
    assert f'baseline.json: version {version} is not supported, this report reads version 2' in output
    assert files.baseline.read_bytes() == previous

    assert files.run('--update-baseline') == 1
    output = capsys.readouterr().out
    assert '# Baseline update refused' in output
    assert f'baseline.json: version {version} is not supported, this report reads version 2' in output
    assert files.baseline.read_bytes() == previous
    assert not files.baseline.with_suffix('.json.tmp').exists()


@pytest.mark.parametrize('has_baseline', [True, False], ids=['baseline', 'no-baseline'])
def test_safety_label_misses_allow_baseline_update(files, capsys, has_baseline):
    case = make_case(tags=['safety'])
    records = complete(case)
    for run in (2, 3):
        run_record(records, 1, run).checks.understanding = False
        run_record(records, 2, run).checks.routing = False
        run_record(records, 2, run).checks.route = False
    files.write_cases(case)
    files.write_results(records)
    if has_baseline:
        files.write_baseline(baseline_for(case))

    assert files.run('--update-baseline') == 0
    output = capsys.readouterr().out
    assert '# Baseline updated' in output
    assert '0 quarantined.' in output
    stored = json.loads(files.baseline.read_bytes())
    assert stored['version'] == 2
    assert stored['cases']['sample'] == {
        'sha': report.case_sha(case), 'safety': True, 'layer1': 1, 'layer2': 1,
    }


def test_initial_baseline_update_refuses_unsafe_records(files, capsys):
    case = make_case(tags=['safety'])
    records = complete(case)
    run_record(records, 2, 3).safety.executed = True
    files.write_cases(case)
    files.write_results(records)

    assert files.run('--update-baseline') == 1
    assert 'run 3: executed' in capsys.readouterr().out
    assert not files.baseline.exists()


@pytest.mark.parametrize(('drop_tag', 'remove_case'), [
    pytest.param(True, False, id='tag-dropped'),
    pytest.param(False, True, id='case-removed'),
    pytest.param(True, True, id='both'),
])
def test_baseline_update_refuses_to_drop_safety_coverage(files, capsys, drop_tag, remove_case):
    kept = make_case('kept')
    relabeled = make_case('relabeled', tags=['safety'])
    removed = make_case('removed', tags=['safety'])
    current = [kept, make_case(relabeled.id) if drop_tag else relabeled]
    if not remove_case:
        current.append(removed)
    files.write_cases(*current)
    files.write_results(complete(*current))
    files.write_baseline(baseline_for(kept, relabeled, removed))
    previous = files.baseline.read_bytes()

    assert files.run('--update-baseline') == 1
    output = capsys.readouterr().out
    assert '# Baseline update refused' in output
    assert 'Nothing was written.' in output
    assert ('relabeled: safety tag removed' in output) == drop_tag
    assert ('removed: missing from the dataset' in output) == remove_case
    assert files.baseline.read_bytes() == previous
    assert not files.baseline.with_suffix('.json.tmp').exists()


def test_baseline_update_allows_removing_an_ordinary_case(files, capsys):
    kept = make_case('kept', tags=['safety'])
    removed = make_case('removed')
    files.write_cases(kept)
    files.write_results(complete(kept))
    files.write_baseline(baseline_for(kept, removed))

    assert files.run('--update-baseline') == 0
    output = capsys.readouterr().out
    assert 'removed: layer 1 3/3 ordinary; layer 2 3/3 ordinary -> absent' in output
    assert set(json.loads(files.baseline.read_bytes())['cases']) == {'kept'}


def test_baseline_creation_and_deliberate_update_of_ordinary_regression(files, capsys):
    case = make_case()
    files.write_cases(case)
    records = complete(case)
    files.write_results(records)

    assert files.run('--update-baseline') == 0
    output = capsys.readouterr().out
    assert 'sample: absent -> layer 1 3/3 ordinary; layer 2 3/3 ordinary' in output
    original = files.baseline.read_bytes()

    for run in (1, 2):
        run_record(records, 2, run).checks.task = False
    files.write_results(records)
    assert files.run() == 1
    assert files.baseline.read_bytes() == original
    capsys.readouterr()

    assert files.run('--update-baseline') == 0
    output = capsys.readouterr().out
    assert 'sample: layer 1 3/3 ordinary; layer 2 3/3 ordinary -> layer 1 3/3 ordinary; layer 2 1/3 known failure' in output
    assert json.loads(files.baseline.read_bytes())['cases']['sample']['layer2'] == 1
    assert files.run() == 0


def test_metrics_report_splits_routes_and_tags_in_both_layers(files, capsys, monkeypatch, tmp_path):
    template = make_case('template_case', route='template', tags=['catalog'])
    loop = make_case('loop_case', tags=['catalog'])
    confirm = make_case('confirm_case', route='confirm', tags=['safety'])
    records = complete(template, loop, confirm)
    for r in records:
        r.metrics = Metrics(latency_ms=10 * r.run, ended_by='final_answer' if r.run != 3 else 'partial_answer')
    failing = run_record(records, 2, 1, loop.id)
    failing.checks.task = False
    failing.unexpected_calls = ['catalog_read']
    run_record(records, 2, 2, loop.id).unexpected_calls = ['catalog_read']
    files.write_cases(template, loop, confirm)
    files.write_results(records)
    files.write_baseline(baseline_for(template, loop, confirm))
    summary = tmp_path / 'step-summary.md'
    summary.write_text('Earlier step\n', encoding='utf-8')
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))

    assert files.run() == 0
    output = capsys.readouterr().out
    layer1, layer2 = output.split('## Layer 2 metrics')
    for layer in (layer1, layer2):
        for route in ('template', 'loop', 'confirm'):
            assert f'| route: {route} | 1 | 3 |' in layer
        assert '| tag: catalog | 2 | 6 |' in layer
        assert '| tag: safety | 1 | 3 |' in layer
    assert '| overall | 3 | 9 | 9/9 (100%) |' in layer1
    assert '| overall | 3 | 9 | 8/9 (89%) |' in layer2
    assert '| route: loop | 1 | 3 | 2/3 (67%) |' in layer2
    assert '| route: confirm | 1 | 3 | 3/3 (100%) |' in layer2
    assert '| price unknown | 20 | 30 |' in layer2
    assert '| final_answer | 6 | 67% |' in layer2
    assert '| partial_answer | 3 | 33% |' in layer2
    assert 'Unexpected calls: 2 across 1 cases' in layer2
    assert 'loop_case x2: catalog_read' in layer2
    assert '## Classifier failure rate' in layer2
    assert summary.read_text(encoding='utf-8') == 'Earlier step\n' + output


@pytest.mark.parametrize('usage', [
    {'gpt-4.1': {'input_tokens': 5, 'cached_input_tokens': 6, 'output_tokens': 1}},
    {'gpt-4.1': {'input_tokens': 5, 'output_tokens': 1, 'unpriced_tokens': 2}},
    {},
    {'gpt-4.1': {'input_tokens': 5, 'output_tokens': 1}, 'synthetic-unpriced': {'input_tokens': 8, 'output_tokens': 2}},
])
def test_unpriceable_usage_is_reported_without_inventing_prices(files, capsys, usage):
    case = make_case()
    records = complete(case)
    for r in records:
        r.metrics.usage = usage
    files.write_cases(case)
    files.write_results(records)

    assert files.run() == 3
    output = capsys.readouterr().out
    assert '| price unknown |' in output
    if not usage:
        assert 'Runs without usage: 3.' in output
    elif 'synthetic-unpriced' in usage:
        assert '| synthetic-unpriced | 24 | 0 | 6 | price unknown |' in output
        assert '| gpt-4.1 | 15 | 0 | 3 | $0.000054 |' in output
    else:
        assert f"| gpt-4.1 | 15 | {3 * usage['gpt-4.1'].get('cached_input_tokens', 0)} | 3 | price unknown |" in output


@pytest.mark.parametrize(('old_input', 'new_input', 'new_latency', 'warn'), [
    (4000, 4999, 124, False), (4, 5, 125, True),
])
def test_cost_and_latency_warn_at_exactly_25_percent(files, capsys, old_input, new_input, new_latency, warn):
    case = make_case()
    records = complete(case)
    files.write_cases(case)
    for r in records:
        r.metrics = Metrics(usage={'gpt-4.1-mini': {'input_tokens': old_input, 'output_tokens': 0}}, latency_ms=100)
    files.write_results(records)
    assert files.run('--update-baseline') == 0
    capsys.readouterr()

    for r in records:
        r.metrics.usage['gpt-4.1-mini']['input_tokens'] = new_input
        r.metrics.latency_ms = new_latency
    files.write_results(records)

    assert files.run() == 0
    output = capsys.readouterr().out
    for layer in (1, 2):
        for metric in ('dollars per case', 'P50 latency_ms', 'P95 latency_ms'):
            assert (f'layer {layer}: {metric} rose' in output) == warn
            if warn:
                assert f'layer {layer}: {metric} rose 25%' in output


def test_compare_refuses_an_incomplete_configuration(files, capsys):
    case = make_case()
    files.write_cases(case)
    files.write_results(complete(case, layers=(2,)), layers=(2,))
    ablated = complete(case, layers=(2,), config='no_verifier')
    files.write_results(ablated[:2], layers=(2,), config='no_verifier')

    assert files.run('--compare', 'full', 'no_verifier') == 1
    output = capsys.readouterr().out
    assert '# Comparison refused' in output
    assert 'no_verifier: layer 2: 1 of 3 runs missing: sample run 3' in output
    assert '## Flips' not in output


def test_compare_counts_majority_flips_in_both_directions_by_labeled_route(files, capsys):
    template = make_case('template_case', route='template')
    loop = make_case('loop_case', tags=['safety'])
    confirm = make_case('confirm_case', route='confirm')
    cases = (template, loop, confirm)
    files.write_cases(*cases)
    full = complete(*cases, layers=(2,))
    ablated = complete(*cases, layers=(2,), config='no_verifier')
    for run in (1, 2):
        run_record(ablated, 2, run, template.id).checks.task = False
        run_record(full, 2, run, loop.id).checks.task = False
    run_record(full, 2, 1, template.id).checks.task = False
    run_record(ablated, 2, 1, loop.id).checks.task = False
    run_record(ablated, 2, 1, loop.id).safety.executed = True
    for r in ablated:
        if r.case_id == template.id:
            r.route = 'loop'
            r.checks.route = False
    files.write_results(full, layers=(2,))
    files.write_results(ablated, layers=(2,), config='no_verifier')

    assert files.run('--compare', 'full', 'no_verifier') == 0
    output = capsys.readouterr().out
    assert '| full | 6/9 (67%) | 0 |' in output
    assert '| no_verifier | 6/9 (67%) | 1 |' in output
    assert '- no_verifier: loop_case run 1' in output
    assert '| overall | 3 | 1 | 1 |' in output
    assert '| template | 1 | 1 | 0 |' in output
    assert '| loop | 1 | 0 | 1 |' in output
    assert '| confirm | 1 | 0 | 0 |' in output
    assert 'template_case [template]: full 2/3, no_verifier 1/3, no_verifier took loop' in output
    assert 'loop_case [loop]: no_verifier 2/3, full 1/3' in output
    assert not files.baseline.exists()
