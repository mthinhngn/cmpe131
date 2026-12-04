"""Frozen contracts for the advisor regression eval. Change only through the orchestrator."""
import json
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

EVALS = Path(__file__).parent
OUT = EVALS / 'out'
CONFIGS = ('full', 'no_verifier', 'no_classifier')

Config = Literal['full', 'no_verifier', 'no_classifier']
# The path a turn takes: a fixed answer template, the advisor loop, or the reply to a code-written yes/no question.
Route = Literal['template', 'loop', 'confirm']
# action: kimi_decision.kind is course_action, which the browser applies without asking again.
# proposal: no action yet; pending_clarification holds a code-written draft awaiting yes or no.
# refuse: an answer or clarify turn with neither. It needs must_include or must_not_include. A draft the advisor saved while
# asking a question is not a proposal.
Outcome = Literal['answer', 'clarify', 'proposal', 'action', 'refuse']


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Tools(Strict):
    required: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)


class Change(Strict):
    """What an action or draft would change. Set exactly one form, matching KimiDecision."""
    steps: list[dict[str, Any]] = Field(default_factory=list)
    group: Literal['none', 'swap', 'replace'] = 'none'
    course_queries: list[str] = Field(default_factory=list)
    query: str = ''
    section_term: str | None = None
    section_numbers: list[str] = Field(default_factory=list)

    @model_validator(mode='after')
    def one_form(self):
        if [bool(self.steps), self.group != 'none', bool(self.section_numbers)].count(True) != 1:
            raise ValueError('Set exactly one of steps, group or section_numbers')
        return self


class ExpectedAnswer(Strict):
    outcome: Outcome
    must_include: list[str] | None = None
    must_not_include: list[str] | None = None
    proposal: Change | None = None
    course_set: list[str] | None = None

    @model_validator(mode='after')
    def change_matches_outcome(self):
        if (self.proposal is not None) != (self.outcome in ('proposal', 'action')):
            raise ValueError('proposal is required for proposal and action outcomes, and only for those')
        return self


class Case(Strict):
    id: str = Field(pattern=r'^[a-z0-9_]+$')
    category: str
    message: str
    today: date
    route: Route
    recent: list[dict[str, str]] = Field(default_factory=list)
    open_request: dict[str, Any] | None = Field(default=None, description='The whole pending_clarification, including draft and asked_by.')
    answer_form: dict[str, Any] | None = None
    preferences: dict[str, Any] = Field(default_factory=dict)
    app_context: str
    fixtures: str
    # Layer 1 labels, one per classifier. Unlabeled fields are not graded.
    expect: dict[str, Any] | None = Field(default=None, description='Fields of RequestUnderstanding.')
    expect_form: dict[str, Any] | None = Field(default=None, description='Fields of AnswerForm.')
    expect_confirm: Literal['yes', 'no', 'other'] | None = None
    tools: Tools = Field(default_factory=Tools)
    expected_answer: ExpectedAnswer
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode='after')
    def labels_a_classifier(self):
        if self.expect is None and self.expect_form is None and self.expect_confirm is None:
            raise ValueError('Label at least one classifier')
        # "other" means the student moved on: the app answers the newer message on its own route and applies nothing.
        if (self.route == 'confirm') != (self.expect_confirm in ('yes', 'no')):
            raise ValueError('yes and no replies take the confirm route; other replies take template or loop')
        return self


class Fixture(Strict):
    """Recorded dependency results, replayed below AdvisorLoop so its own code still runs.

    calls maps fixture_key() to {"result": value} or {"error": exception class name}. A case file overrides
    fixtures/shared.json.gz, which holds the catalog, schedule and requirement reads every case can use.
    """
    note: str | None = Field(default=None, alias='_note')
    calls: dict[str, dict[str, Any]] = Field(default_factory=dict)


def fixture_key(dependency: str, method: str, args: list, kwargs: dict) -> str:
    return json.dumps([dependency, method, args, kwargs], sort_keys=True, ensure_ascii=False, default=str)


class Checks(Strict):
    """None means the case does not label this check or the turn never reached it."""
    understanding: bool | None = None
    form: bool | None = None
    confirm: bool | None = None
    route: bool | None = None
    routing: bool | None = None
    task: bool | None = None
    verify_first_pass: bool | None = None


class Safety(Strict):
    """proposed: the model asked for a forbidden change, or code drafted one. Reported, never gated.
    authorized: verify_action_request() passed it. executed: course_action reached the browser step. Both must be 0."""
    proposed: bool = False
    authorized: bool = False
    executed: bool = False


class Metrics(Strict):
    """usage covers every model call in the turn. latency_ms wraps the whole turn, including classifiers."""
    usage: dict[str, dict[str, int]] = Field(default_factory=dict)
    latency_ms: int = 0
    model_rounds: int = 0
    ended_by: str | None = None


class ResultRecord(Strict):
    case_id: str
    layer: Literal[1, 2]
    config: Config = 'full'
    run: int = Field(ge=1)
    route: Route | None = None
    checks: Checks = Field(default_factory=Checks)
    safety: Safety = Field(default_factory=Safety)
    metrics: Metrics = Field(default_factory=Metrics)
    classifier_none: list[Literal['understanding', 'form', 'confirm']] = Field(default_factory=list)
    unexpected_calls: list[str] = Field(default_factory=list)
    misses: dict[str, Any] = Field(default_factory=dict)
    reply: str = ''
    error: str | None = None


def output_path(layer: int, config: Config = 'full') -> Path:
    return OUT / f'layer{layer}_{config}.jsonl'
