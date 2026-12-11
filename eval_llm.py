# eval_llm.py
"""Compare local language models at explaining risk scores.

For the highest-risk patients (and a few at random), asks each Ollama model to
explain the score, then reports how often every number in the reply matched the
risk model's output (grounded), how often the standard wording had to be shown
instead, and how long replies took. Needs a trained model and scores (run an
Update first) and Ollama running.

    python eval_llm.py                                   # OLLAMA_MODEL, 30 patients
    python eval_llm.py --models qwen3:4b qwen3:8b llama3.2 --patients 100

Ctrl+C stops early and still prints the results so far.

Every reply is saved to data/reports/llm_eval_<time>.csv for reading.
"""

import argparse
import os
import statistics
import time

import pandas as pd

import config
import db
import explain
import llm_explainer
from conditions import FLAG_COLS
from model_store import NUMERIC_FEATURES, load_latest_model

SCORE_COLUMNS = [*NUMERIC_FEATURES, "is_female", *FLAG_COLS]


def _patients(n):
    """The n patients to explain: mostly the highest risk (who the worklist
    shows), plus a quarter at random for low-risk wording."""
    scores = db.query_file(
        config.GOLD_DB,
        "SELECT * FROM patient_risk_scores ORDER BY mortality_probability DESC",
    )
    if scores is None or scores.empty:
        raise SystemExit("No risk scores yet. Run an Update first.")
    top = scores.head(n - n // 4)
    rest = scores.drop(top.index)
    picked = pd.concat([top, rest.sample(min(n // 4, len(rest)), random_state=42)])

    model, run_id = load_latest_model()
    frame = picked[SCORE_COLUMNS].apply(pd.to_numeric, errors="coerce")
    both = explain.reasons(model, run_id, frame, top=10, raising_only=False)
    base = explain.contributions_many(model, run_id, frame)[2]
    return [
        {
            "person_id": int(pid),
            "risk": float(risk),
            "average_risk": base,
            "reasons": [r for r in why if r["points"] > 0][:6],
            "reasons_lowering": [r for r in why if r["points"] < 0][:4],
        }
        for pid, risk, why in zip(
            picked["person_id"], picked["mortality_probability"], both
        )
    ]


def _summarise(name, results):
    secs = [r["seconds"] for r in results]
    grounded = sum(bool(r["grounded"]) for r in results)
    return {
        "model": name,
        "patients": len(results),
        "grounded_%": round(100 * grounded / len(results), 1),
        "usable_%": round(
            100 * sum(r["source"] == "llm" for r in results) / len(results), 1
        ),
        "median_s": round(statistics.median(secs), 1),
        "slowest_s": round(max(secs), 1),
        "avg_words": round(statistics.mean(len(r["text"].split()) for r in results)),
    }


def _why(r):
    """Why a reply wasn't used, in a few words."""
    if r["unsupported_numbers"]:
        return "numbers not in the facts: " + ", ".join(
            f"{n:g}" for n in r["unsupported_numbers"]
        )
    return (r["error"] or "unknown").replace(" Standard wording is shown instead.", "")[
        :90
    ]


def evaluate(models, n, timeout=None):
    patients = _patients(n)
    os.makedirs(config.reports_dir(), exist_ok=True)
    path = os.path.join(
        config.reports_dir(), f"llm_eval_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    )
    summary, results, name = [], [], None
    try:
        for name in models:
            results = []
            print(f"\n{name}: warming up (loads the model, can take minutes)...")
            warm = llm_explainer.explain(patients[0], model=name, timeout=600)
            if warm["error"] and "not reachable" in warm["error"]:
                print(f"  skipped: {warm['error']}")
                continue
            print(f"  ready ({warm['seconds']:.0f}s)", flush=True)
            for i, p in enumerate(patients, 1):
                r = llm_explainer.explain(p, model=name, timeout=timeout)
                results.append(r)
                row = {"model": name, "person_id": p["person_id"], **r}
                pd.DataFrame([row]).to_csv(  # saved as it goes: Ctrl+C keeps it
                    path, mode="a", header=not os.path.exists(path), index=False
                )
                mark = "ok" if r["source"] == "llm" else f"TEMPLATE ({_why(r)})"
                print(
                    f"  ({i}/{len(patients)}) patient {p['person_id']}: "
                    f"{r['seconds']:.1f}s {mark}",
                    flush=True,
                )
            summary.append(_summarise(name, results))
    except KeyboardInterrupt:
        print("\nStopped. Results so far:")
        if results:
            summary.append(_summarise(name, results))

    print(
        "\nResults (grounded = every number matched the model; usable = also "
        "written as a short explanation, so it would be shown):"
    )
    print(pd.DataFrame(summary).to_string(index=False) if summary else "  none")
    if os.path.exists(path):
        print(f"\nEvery reply saved to {path}")
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", nargs="+", default=[config.OLLAMA_MODEL])
    parser.add_argument("--patients", type=int, default=30)
    parser.add_argument("--timeout", type=float, default=None, help="seconds per reply")
    args = parser.parse_args(argv)
    evaluate(args.models, max(4, args.patients), args.timeout)


if __name__ == "__main__":
    main()
