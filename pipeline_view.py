# pipeline_view.py
"""The medallion pipeline diagram shown across the top of the app.

Source files -> Bronze -> Silver -> Gold -> Model -> Risk scores, each stage a
card with its real figures. During an update the running stage glows, finished
stages are ticked and a failed stage turns red.
"""

import html
import os

import pandas as pd

import config
import db

# (key, title, accent colour, what the layer is)
STAGES = [
    ("sources", "Sources", "#64748b", "Raw extracts"),
    ("bronze", "Bronze", "#c2773a", "As loaded"),
    ("silver", "Silver", "#a8b3c4", "Validated"),
    ("gold", "Gold", "#e3b341", "Per patient"),
    ("model", "Model", "#818cf8", "Tuned"),
    ("scores", "Risk scores", "#34d399", "Living patients"),
]
ORDER = [s[0] for s in STAGES]

# Which stage each MAIN.BAT / BUILD.BAT step header belongs to.
STEP_TO_STAGE = {
    "Generating sample dataset": "sources",
    "Source files found": "sources",
    "Building Bronze Layer": "bronze",
    "Building Silver Layer": "silver",
    "Exporting Quarantine Metrics": "silver",
    "Building Gold Layer": "gold",
    "Generating Pipeline Audit Report": "gold",
    "Training model with Optuna and MLflow": "model",
    "Scoring patients into Gold table patient_risk_scores": "scores",
}


def _scalar(path, sql):
    df = db.query_file(path, sql)
    if df is None or df.empty:
        return None
    return tuple(None if pd.isna(v) else v for v in df.iloc[0])


def _source_files():
    """Source files in data\\ and its subfolders (see ingest_bronze.py)."""
    from ingest_bronze import find_all_sources

    return find_all_sources(config.source_dir())


def _n(v):
    return "–" if v is None else f"{int(v):,}"


def _bronze_facts():
    """Rows and tables in Bronze itself (Silver's reconciliation may not exist yet)."""
    import os

    if not os.path.exists(config.BRONZE_DB):
        return None
    try:
        conn = db.connect(config.BRONZE_DB, read_only=True)
    except Exception:
        return None
    try:
        tables = db.tables(conn)
        rows = sum(
            db.scalar(conn, f"SELECT COUNT(*) FROM {db.quote(t)}")[0] for t in tables
        )
        return f"{_n(rows)} rows", f"{len(tables)} tables"
    except Exception:
        return None
    finally:
        conn.close()


def gather_stage(key, model_auc=None):
    """(headline, detail) for one card, from what has been built so far."""
    if key == "sources":
        files = _source_files()
        root = config.source_dir()
        size = sum(os.path.getsize(os.path.join(root, f)) for f in files)
        return f"{len(files)} files", f"{size / 1e6:.1f} MB compressed"
    if key == "bronze":
        return _bronze_facts() or ("–", "not built yet")
    if key == "silver":
        recon = _scalar(
            config.SILVER_DB,
            "SELECT COUNT(*), SUM(silver_rows), SUM(quarantined_rows), "
            "MIN(CAST(reconciled AS INTEGER)) FROM silver_reconciliation",
        )
        if not (recon and recon[0]):
            return "–", "not built yet"
        _, accepted, set_aside, balanced = recon
        return (
            f"{_n(accepted)} rows",
            f"{_n(set_aside)} set aside · "
            + ("all accounted for" if balanced else "counts don't add up"),
        )
    if key == "gold":
        gold = _scalar(
            config.GOLD_DB,
            "SELECT COUNT(*), SUM(has_recorded_death), "
            "SUM(CASE WHEN condition_count > 0 THEN 1 ELSE 0 END) "
            "FROM patient_summary",
        ) or _scalar(  # Gold built before condition flags were added
            config.GOLD_DB,
            "SELECT COUNT(*), SUM(has_recorded_death), NULL FROM patient_summary",
        )
        if not (gold and gold[0]):
            return "–", "not built yet"
        return (
            f"{_n(gold[0])} patients",
            f"{_n(gold[1])} deaths · {_n(gold[2])} with a chronic condition",
        )
    if key == "model":
        if model_auc is None:
            return "–", "not trained yet"
        return f"AUC {model_auc:.2f}", f"death within {config.horizon_text()}"
    if key == "scores":
        scores = _scalar(
            config.GOLD_DB,
            "SELECT COUNT(*), AVG(mortality_probability), "
            "SUM(CASE WHEN mortality_probability >= "
            f"{config.HIGH_RISK_THRESHOLD} THEN 1 ELSE 0 END) "
            "FROM patient_risk_scores",
        )
        if not (scores and scores[0]):
            return "–", "not scored yet"
        return (
            f"{_n(scores[0])} scored",
            f"{_n(scores[2])} at {config.HIGH_RISK_THRESHOLD:.0%}+ · "
            f"avg {scores[1]:.1%}",
        )
    raise KeyError(key)


def gather_facts(model_auc=None):
    """Headline figures for every card, from what the last update built."""
    return {key: gather_stage(key, model_auc) for key in ORDER}


def safe_to_read(states):
    """Cards whose layer has finished during a running update and whose file
    nothing is writing any more, so the app may read it. Gold is written again
    by the scoring step, so it's left alone while scoring runs."""
    ready = {k for k in ("bronze", "silver", "gold", "model") if states[k] == "done"}
    if states["scores"] == "running":
        ready.discard("gold")
    return ready


def stage_states(run):
    """'done' / 'running' / 'failed' / 'idle' for each stage, from a Run."""
    if run is None:
        return {k: "done" for k in ORDER}
    current = None
    for line in run.lines:
        text = line.strip()
        for step, stage in STEP_TO_STAGE.items():
            if step in text:
                current = stage
    if run.running:
        if current is None:
            return {k: "idle" for k in ORDER}
        i = ORDER.index(current)
        return {
            k: ("done" if j < i else "running" if j == i else "idle")
            for j, k in enumerate(ORDER)
        }
    if run.cancelled or run.proc.returncode != 0:
        i = ORDER.index(current) if current else 0
        bad = "failed" if not run.cancelled else "idle"
        return {
            k: ("done" if j < i else bad if j == i else "idle")
            for j, k in enumerate(ORDER)
        }
    return {k: "done" for k in ORDER}


CSS = """
<style>
.mp-wrap{display:flex;align-items:stretch;gap:0;margin:4px 0 8px;overflow-x:auto;
  font-family:Inter,'Segoe UI',system-ui,sans-serif}
.mp-card{flex:1 1 0;min-width:132px;background:#0f172a;border:1px solid #1e293b;
  border-radius:14px;padding:14px 14px 12px;position:relative;
  transition:border-color .3s,box-shadow .3s,opacity .3s}
.mp-card::before{content:"";position:absolute;left:0;top:0;right:0;height:3px;
  border-radius:14px 14px 0 0;background:var(--c)}
.mp-kicker{font-size:11px;letter-spacing:.08em;text-transform:uppercase;
  color:#64748b;margin-bottom:2px;white-space:nowrap}
.mp-title{font-size:15px;font-weight:650;color:#f1f5f9;display:flex;
  align-items:center;gap:6px}
.mp-dot{width:9px;height:9px;border-radius:50%;background:var(--c);flex:none}
.mp-big{font-size:19px;font-weight:650;color:#f8fafc;margin-top:10px;
  font-variant-numeric:tabular-nums;white-space:nowrap}
.mp-sub{font-size:12px;color:#94a3b8;margin-top:2px;line-height:1.35}
.mp-state{margin-left:auto;font-size:11px;font-weight:600;
  padding:1px 7px;border-radius:999px}
.mp-arrow{flex:0 0 22px;display:flex;align-items:center;justify-content:center;
  color:#334155;font-size:16px}
.mp-done .mp-state{color:#34d399;background:rgba(52,211,153,.12)}
.mp-idle{opacity:.45}
.mp-running{border-color:var(--c);animation:mp-pulse 1.4s ease-in-out infinite}
.mp-running .mp-state{color:#0f172a;background:var(--c)}
.mp-failed{border-color:#f43f5e;box-shadow:0 0 0 1px #f43f5e inset}
.mp-failed .mp-state{color:#fecdd3;background:rgba(244,63,94,.25)}
@keyframes mp-pulse{0%,100%{box-shadow:0 0 0 0 transparent}
  50%{box-shadow:0 0 18px 2px color-mix(in srgb,var(--c) 45%,transparent)}}
</style>
"""

STATE_LABEL = {"done": "✓", "running": "running", "failed": "failed", "idle": ""}


def render(facts, states):
    parts = [CSS, '<div class="mp-wrap">']
    for i, (key, title, colour, what) in enumerate(STAGES):
        big, sub = facts[key]
        state = states.get(key, "done")
        label = STATE_LABEL[state]
        badge = f'<span class="mp-state">{label}</span>' if label else ""
        parts.append(
            f'<div class="mp-card mp-{state}" style="--c:{colour}">'
            f'<div class="mp-kicker">{html.escape(what)}</div>'
            f'<div class="mp-title"><span class="mp-dot"></span>'
            f"{html.escape(title)}{badge}</div>"
            f'<div class="mp-big">{html.escape(big)}</div>'
            f'<div class="mp-sub">{html.escape(sub)}</div></div>'
        )
        if i < len(STAGES) - 1:
            parts.append('<div class="mp-arrow">›</div>')
    parts.append("</div>")
    return "".join(parts)
