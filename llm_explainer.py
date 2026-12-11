# llm_explainer.py
"""A patient's risk score in plain English, written by a local language model.

The risk model makes every prediction; the language model only rewords the
numbers it is handed (the score, the average risk and the SHAP factors). It runs
in Ollama on this computer, so no patient data leaves it.

Two safeguards:
  * The prompt forbids estimating or recalculating anything.
  * Grounding check: every number in the reply must appear in the facts it was
    given. If one doesn't, or Ollama can't be reached, the reply is replaced by
    a fixed template built from the same facts, so a wrong number never shows.

Settings (config.py, or environment variables): OLLAMA_URL, OLLAMA_MODEL,
OLLAMA_TIMEOUT.
"""

import re
import time

import requests

import config

NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# "1. ", "2) " at the start of a line: list numbering, not a fact to check.
LIST_MARKER = re.compile(r"^\s*\d+[.)]\s+", re.MULTILINE)
# A reply that copies the facts back, or is a list, isn't an explanation.
NOT_PROSE = re.compile(
    r"^\s*(facts:|[-*•]\s|risk of death in the next [^:\n]*:)", re.I | re.M
)
MAX_WORDS = 120
THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)

SYSTEM_PROMPT = """You explain a patient's mortality risk score to a nurse or \
doctor, in plain English.

Rules:
- Use only the facts given. Never estimate, recalculate, round differently or \
compare numbers in ways that create new numbers (no "twice as likely").
- Copy every number exactly as written in the facts.
- Write 3 or 4 short sentences. No lists, no headings, no greeting.
- Start with the patient's risk of death in the stated period, then the factors \
that raise it most, then any that lower it.
- Say that these are the factors the model reacted to, not causes of illness.
- Give no treatment advice.
- If the facts contain no risk score, reply only: "I can't explain this patient \
without a risk score from the model."
"""


def _pct(p):
    return f"{p * 100:.1f}%"


def _points(x):
    return f"{x:+.1f} percentage points"


def build_facts(patient, horizon=None):
    """The facts block given to the language model, from a patient dict with
    risk, average_risk, reasons and reasons_lowering (as GET /patients/{id})."""
    horizon = horizon or config.horizon_text()
    lines = []
    if patient.get("risk") is not None:
        lines.append(f"Risk of death in the next {horizon}: {_pct(patient['risk'])}")
    if patient.get("average_risk") is not None:
        lines.append(
            f"Average risk across all patients: {_pct(patient['average_risk'])}"
        )
    raising = patient.get("reasons") or []
    lowering = patient.get("reasons_lowering") or []
    if raising:
        lines.append("Factors raising the risk, largest first:")
        lines += [f"- {r['reason']} ({_points(r['points'])})" for r in raising]
    if lowering:
        lines.append("Factors lowering the risk, largest first:")
        lines += [f"- {r['reason']} ({_points(r['points'])})" for r in lowering]
    return "\n".join(lines)


def template(patient, horizon=None):
    """The fixed wording used when the language model can't be used."""
    horizon = horizon or config.horizon_text()
    if patient.get("risk") is None:
        return "No risk score is available for this patient."
    text = f"Risk of death in the next {horizon}: {_pct(patient['risk'])}"
    if patient.get("average_risk") is not None:
        text += f" (average {_pct(patient['average_risk'])})"
    text += "."
    raising = (patient.get("reasons") or [])[:3]
    lowering = (patient.get("reasons_lowering") or [])[:2]
    if raising:
        text += (
            " Raised most by: "
            + "; ".join(
                f"{r['reason']} (+{abs(r['points']):.1f} points)" for r in raising
            )
            + "."
        )
    if lowering:
        text += (
            " Lowered by: "
            + "; ".join(
                f"{r['reason']} (-{abs(r['points']):.1f} points)" for r in lowering
            )
            + "."
        )
    return text + " These are the factors the model reacted to, not causes."


def _numbers(text):
    """Every number in a text, as floats: '1,234' -> 1234.0, '15.9%' -> 15.9."""
    out = set()
    for m in NUMBER.findall(text):
        try:
            out.add(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


def unsupported_numbers(reply, facts):
    """Numbers in the reply that don't appear in the facts, sorted."""
    return sorted(_numbers(LIST_MARKER.sub("", reply)) - _numbers(facts))


def _chat(facts, model, url, timeout):
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Facts:\n{facts}"},
        ],
        "stream": False,
        "think": False,  # Qwen3 / DeepSeek-R1: answer directly, no reasoning text
        "keep_alive": "30m",  # stay in memory between patients
        "options": {"temperature": 0, "seed": 42, "num_predict": 200},
    }
    res = requests.post(f"{url}/api/chat", json=body, timeout=timeout)
    if res.status_code == 400 and "think" in res.text.lower():
        # A model (or Ollama version) without thinking support: ask again without.
        body = {k: v for k, v in body.items() if k != "think"}
        res = requests.post(f"{url}/api/chat", json=body, timeout=timeout)
    res.raise_for_status()
    text = res.json().get("message", {}).get("content", "")
    return THINK_BLOCK.sub("", text).strip()


def explain(patient, model=None, url=None, timeout=None, horizon=None):
    """{"text", "source": "llm" or "template", "model", "grounded",
    "unsupported_numbers", "seconds", "error"} for one patient."""
    model = model or config.OLLAMA_MODEL
    url = (url or config.OLLAMA_URL).rstrip("/")
    timeout = timeout or config.OLLAMA_TIMEOUT
    facts = build_facts(patient, horizon)
    result = {
        "text": template(patient, horizon),
        "source": "template",
        "model": model,
        "grounded": None,
        "unsupported_numbers": [],
        "reply": "",  # what the language model wrote, used or not
        "seconds": 0.0,
        "error": None,
    }
    if patient.get("risk") is None:
        result["error"] = "No risk score, so nothing to explain."
        return result
    started = time.monotonic()
    try:
        reply = _chat(facts, model, url, timeout)
    except requests.Timeout:
        result["error"] = (
            f"{model} took longer than {timeout:g}s (still loading, or this "
            "computer is slow for it). Try again, or raise OLLAMA_TIMEOUT."
        )
        result["seconds"] = round(time.monotonic() - started, 2)
        return result
    except requests.RequestException as e:
        detail = getattr(getattr(e, "response", None), "text", "") or type(e).__name__
        result["error"] = f"Ollama not reachable at {url}, or refused: {detail[:200]}"
        result["seconds"] = round(time.monotonic() - started, 2)
        return result
    result["seconds"] = round(time.monotonic() - started, 2)
    result["reply"] = reply
    bad = unsupported_numbers(reply, facts)
    result["unsupported_numbers"] = bad
    result["grounded"] = not bad and bool(reply)
    problem = _problem(reply, bad)
    if problem:
        result["error"] = problem + " Standard wording is shown instead."
    else:
        result.update(text=reply, source="llm")
    return result


def _problem(reply, bad):
    """Why a reply can't be shown, or None if it can."""
    if not reply:
        return "The language model returned nothing."
    if bad:
        return (
            "The reply had numbers not in the facts ("
            + ", ".join(f"{n:g}" for n in bad)
            + ")."
        )
    if NOT_PROSE.search(reply):
        return "The reply copied the facts or used a list instead of sentences."
    if len(reply.split()) > MAX_WORDS:
        return f"The reply was longer than {MAX_WORDS} words."
    return None
