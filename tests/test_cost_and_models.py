import json

import pytest

from d2c.cost import CostCapExceeded, CostTracker, Usage, cost_usd, ledger_total
from d2c.models import Completion, ModelClient, ModelError, Recorder, Refusal, Replayer, Request
from d2c.models.client import extract_block
from d2c.models.registry import MODELS, unavailable_reason

REQ = Request(model="claude-haiku-5-5", system="s", context="c", prompt="p")


class Fake:
    name = "fake"
    env_var = "NONE"

    def __init__(self, *texts, stop="end_turn"):
        self.texts = list(texts)
        self.stop = stop
        self.prompts = []

    def complete(self, request):
        self.prompts.append(request.prompt)
        text = self.texts.pop(0)
        return Completion(text, Usage(1000, 1000), request.model, self.stop)


def test_costs():
    assert cost_usd("claude-opus-5-6", Usage(1_000_000, 0)) == pytest.approx(4)
    assert cost_usd("claude-haiku-5-5", Usage(100_000, 0)) == pytest.approx(0.01)
    assert cost_usd("claude-haiku-5-5", Usage(100_001, 0)) == pytest.approx(0.05, rel=1e-3)
    with pytest.raises(KeyError):
        cost_usd("mystery", Usage())
    for model in MODELS:
        assert cost_usd(model, Usage(1, 1)) > 0


def test_cap_and_ledger(tmp_path):
    ledger = tmp_path / "l.jsonl"
    parent = CostTracker(cap_usd=1.0, ledger=ledger)
    child = parent.child(cap_usd=0.001)
    child.add("claude-opus-5-6", Usage(1000, 1000), "x")
    with pytest.raises(CostCapExceeded):
        child.check()
    parent.check()
    assert ledger_total(ledger) == pytest.approx(parent.spent) == pytest.approx(0.024)


def test_cache_means_the_second_call_is_free(tmp_path):
    tracker = CostTracker()
    fake = Fake("one", "two")
    client = ModelClient(tracker, tmp_path, provider=fake)
    assert client.complete("build", REQ).text == "one"
    again = client.complete("build", REQ)
    assert again.text == "one" and again.cached
    assert client.saved_seconds == again.seconds  # reported times include the skipped model time
    assert tracker.nominal == pytest.approx(2 * tracker.spent)
    other_run = ModelClient(tracker, tmp_path, salt=1, provider=fake)
    assert other_run.complete("build", REQ).text == "two"


def test_record_then_replay_without_a_provider(tmp_path):
    ModelClient(CostTracker(), provider=Fake("hello"), recorder=Recorder(tmp_path)).complete(
        "build", REQ
    )
    replayer = Replayer(tmp_path)
    client = ModelClient(CostTracker(), replayer=replayer)
    assert client.complete("build", REQ).text == "hello"
    with pytest.raises(ModelError, match="re-record"):
        client.complete("build", REQ)


def test_structured_feeds_the_error_back():
    fake = Fake("nope", '```json\n{"a": 1}\n```')
    client = ModelClient(CostTracker(), provider=fake)
    out = client.structured("x", REQ, lambda t: json.loads(extract_block(t, "json")))
    assert out == {"a": 1} and "rejected by validation" in fake.prompts[1]


def test_refusal_and_truncation_are_errors():
    with pytest.raises(Refusal):
        ModelClient(CostTracker(), provider=Fake("", stop="refusal")).complete("x", REQ)
    with pytest.raises(ModelError, match="cut off"):
        ModelClient(CostTracker(), provider=Fake("", stop="max_tokens")).complete("x", REQ)


def test_missing_provider_is_a_reason_not_a_crash(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert "not set" in unavailable_reason("claude-opus-5-6")
    assert "v2" in unavailable_reason("openai/gpt-x")
