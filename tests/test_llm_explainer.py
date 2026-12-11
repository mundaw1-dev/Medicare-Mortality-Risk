# test_llm_explainer.py
import pytest
import requests

import llm_explainer

PATIENT = {
    "risk": 0.159,
    "average_risk": 0.008,
    "reasons": [
        {"reason": "Hospital admissions: 3", "points": 4.0},
        {"reason": "Heart failure", "points": 2.5},
    ],
    "reasons_lowering": [{"reason": "Age: 68", "points": -1.5}],
}
GOOD = (
    "This patient's risk of death in the next 12 months is 15.9%, against an "
    "average of 0.8%. It is raised most by 3 hospital admissions (+4.0 "
    "percentage points) and heart failure (+2.5). Being 68 lowers it by 1.5 "
    "points. These are the factors the model reacted to, not causes."
)


class Reply:
    def __init__(self, text, status=200):
        self.status_code, self.text = status, text

    def json(self):
        return {"message": {"content": self.text}}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(self.text)


@pytest.fixture
def ollama(monkeypatch):
    """Ollama replies with whatever the test puts in ollama.replies, in order."""
    calls = []

    def post(url, json, timeout):
        calls.append(json)
        return calls_replies.pop(0)

    calls_replies = []
    monkeypatch.setattr(llm_explainer.requests, "post", post)
    post.replies, post.calls = calls_replies, calls
    return post


def test_facts_hold_every_number_the_reply_may_use():
    facts = llm_explainer.build_facts(PATIENT, horizon="12 months")
    assert "Risk of death in the next 12 months: 15.9%" in facts
    assert "Average risk across all patients: 0.8%" in facts
    assert "- Hospital admissions: 3 (+4.0 percentage points)" in facts
    assert "- Age: 68 (-1.5 percentage points)" in facts
    assert llm_explainer.unsupported_numbers(GOOD, facts) == []


def test_numbers_not_in_the_facts_are_caught():
    facts = llm_explainer.build_facts(PATIENT, horizon="12 months")
    reply = "Risk is 16%, about 20 times the average of 0.8%."
    assert llm_explainer.unsupported_numbers(reply, facts) == [16.0, 20.0]


def test_grounded_reply_is_used(ollama):
    ollama.replies.append(Reply(GOOD))
    r = llm_explainer.explain(PATIENT, model="m", horizon="12 months")
    assert r["source"] == "llm" and r["grounded"] is True and r["text"] == GOOD
    sent = ollama.calls[0]
    assert sent["model"] == "m" and sent["think"] is False
    assert "15.9%" in sent["messages"][1]["content"]


def test_reply_with_an_invented_number_falls_back_to_the_template(ollama):
    ollama.replies.append(Reply("Risk is 16%, twice the usual."))
    r = llm_explainer.explain(PATIENT, horizon="12 months")
    assert r["source"] == "template" and r["grounded"] is False
    assert r["unsupported_numbers"] == [16.0]
    assert r["text"].startswith("Risk of death in the next 12 months: 15.9%")
    assert "16" in r["error"]
    assert r["reply"] == "Risk is 16%, twice the usual."


def test_thinking_text_is_removed(ollama):
    ollama.replies.append(Reply("<think>work out 99 things</think>\n" + GOOD))
    r = llm_explainer.explain(PATIENT, horizon="12 months")
    assert r["source"] == "llm" and r["text"] == GOOD


def test_model_without_thinking_support_is_retried_without_it(ollama):
    ollama.replies += [Reply('"llama3.2" does not support thinking', 400), Reply(GOOD)]
    r = llm_explainer.explain(PATIENT, horizon="12 months")
    assert r["source"] == "llm"
    assert "think" in ollama.calls[0] and "think" not in ollama.calls[1]


def test_ollama_not_running_gives_the_template(monkeypatch):
    def down(*a, **k):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(llm_explainer.requests, "post", down)
    r = llm_explainer.explain(PATIENT, url="http://localhost:1", horizon="12 months")
    assert r["source"] == "template" and r["grounded"] is None
    assert "not reachable" in r["error"]
    assert "Raised most by: Hospital admissions: 3 (+4.0 points)" in r["text"]


def test_no_score_means_no_call(monkeypatch):
    monkeypatch.setattr(llm_explainer.requests, "post", pytest.fail)
    r = llm_explainer.explain({"risk": None})
    assert r["source"] == "template" and "No risk score" in r["text"]


def test_slow_model_says_so_rather_than_unreachable(monkeypatch):
    def slow(*a, **k):
        raise requests.ReadTimeout("read timed out")

    monkeypatch.setattr(llm_explainer.requests, "post", slow)
    r = llm_explainer.explain(PATIENT, model="qwen3:8b", timeout=5)
    assert r["source"] == "template"
    assert "took longer than 5s" in r["error"]


def test_list_numbering_is_not_treated_as_a_fact():
    facts = llm_explainer.build_facts(PATIENT, horizon="12 months")
    reply = "1. Risk is 15.9%.\n2. Admissions add 4.0 points.\n3) Age 68 lowers it."
    assert llm_explainer.unsupported_numbers(reply, facts) == []
    assert llm_explainer.unsupported_numbers("1. Risk is 17%.", facts) == [17.0]


@pytest.mark.parametrize(
    "reply",
    [
        "Facts:\nRisk of death in the next 12 months: 15.9%",
        "- Hospital admissions: 3\n- Heart failure",
        "Risk is 15.9%. " + "word " * 130,
    ],
)
def test_copied_facts_lists_and_long_replies_are_not_shown(ollama, reply):
    ollama.replies.append(Reply(reply))
    r = llm_explainer.explain(PATIENT, horizon="12 months")
    assert r["source"] == "template" and r["grounded"] is True
    assert r["reply"] == reply.strip()


def test_a_sentence_starting_like_the_facts_is_fine(ollama):
    reply = "Risk of death in the next 12 months is 15.9%, mostly from admissions."
    ollama.replies.append(Reply(reply))
    assert llm_explainer.explain(PATIENT, horizon="12 months")["source"] == "llm"
