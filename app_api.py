# app_api.py
"""Care team worklist and mortality-risk API.

Start:  app_api.bat   (or, from the project folder:  python app_api.py)
Page:   http://127.0.0.1:8000/         interactive docs: http://127.0.0.1:8000/docs

What it is for: each week a care team works down the list of living patients
most likely to die in the next 12 months, sees why each one is on the list,
and records what they did (contacted, referred, no action). Other systems can
use the same endpoints, e.g. to show a patient's risk in a records screen.

  GET  /worklist                   highest-risk patients, with reasons and status
  GET  /patients/{id}              one patient: risk, reasons, history, status
  GET  /patients/{id}/explain      the score in plain English (local LLM, Ollama)
  PUT  /patients/{id}/review       record the care team's decision and a note
  POST /predict, /predict/batch    score patients that aren't in the data

Everything except /health, /features and /conditions needs the X-API-Key
header, matching API_KEY in .env. After an Update, POST /reload (or restart)
to use the new model.
"""

import os
import secrets
import threading
from contextlib import asynccontextmanager
from typing import Dict, List, Optional

import pandas as pd
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Security
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security.api_key import APIKeyHeader
from pydantic import BaseModel, Field, create_model

import config
import db
import explain
import llm_explainer
import worklist
from conditions import CONDITIONS, FLAG_COLS, LABELS
from model_store import NUMERIC_FEATURES, load_latest_model, model_input

load_dotenv()

API_KEY_NAME = "X-API-Key"
MAX_BATCH = 10_000
UI_PAGE = os.path.join(config.BASE_DIR, "api_client.html")
STATIC_DIR = os.path.join(config.BASE_DIR, "static")  # the page's styling script
HOST = os.getenv("API_HOST", "127.0.0.1")
PORT = int(os.getenv("API_PORT", "8000"))

api_key_header = APIKeyHeader(name=API_KEY_NAME, auto_error=False)


class ModelState:
    """The loaded model, swapped atomically on reload."""

    def __init__(self):
        self.model = None
        self.run_id = None
        self.error = None
        self._lock = threading.Lock()

    def load(self):
        try:
            model, run_id = load_latest_model()
        except Exception as e:  # keep serving /health with the reason
            with self._lock:
                self.error = str(e)
            print(f"[API] Model not loaded: {e}")
            return False
        with self._lock:
            self.model, self.run_id, self.error = model, run_id, None
        print(f"[API] Loaded model from MLflow run {run_id}")
        return True

    def get(self):
        with self._lock:
            if self.model is None:
                raise HTTPException(
                    status_code=503,
                    detail=f"Model not loaded: {self.error or 'unknown reason'}",
                )
            return self.model, self.run_id


state = ModelState()


@asynccontextmanager
async def lifespan(app):
    if not os.getenv("API_KEY"):
        print("[API] WARNING: API_KEY is not set in .env - predict calls will fail.")
    state.load()
    yield


app = FastAPI(
    title="Medicare Patient Mortality Risk API",
    description=(
        "Estimates a patient's probability of death in the next "
        f"{config.horizon_text()} from "
        "their Medicare history, using the current trained model. Send the "
        "`X-API-Key` header with every predict call."
    ),
    version="3.0.0",
    lifespan=lifespan,
)
# The page's Tailwind script is served from here, so it works without internet.
app.mount("/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static")


# A patient's history up to today (see features.py). Every field is optional:
# a number left out is filled in by the model with a typical value, a condition
# left out means "no", and condition_count is worked out from the conditions.
EXAMPLES = {"age": 78, "inpatient_visits": 1, "total_visits": 20, "recent_visits": 5}
PatientFeatures = create_model(
    "PatientFeatures",
    **{
        col: (
            Optional[float],
            Field(None, ge=0, description=label, examples=[EXAMPLES.get(col, 0)]),
        )
        for col, label in NUMERIC_FEATURES.items()
        if col != "condition_count"
    },
    is_female=(Optional[bool], Field(None, description="Sex: true = female")),
    **{
        flag: (bool, Field(False, description=f"Diagnosed: {LABELS[flag]}"))
        for flag in FLAG_COLS
    },
)


class BatchPatientRequest(BaseModel):
    patients: List[PatientFeatures] = Field(..., min_length=1, max_length=MAX_BATCH)


class Reason(BaseModel):
    reason: str
    points: float = Field(..., description="Percentage points added to the risk")


class PredictionResponse(BaseModel):
    predicted_mortality: int = Field(
        ...,
        description="1 if the risk is at or above the high-risk threshold "
        f"({config.HIGH_RISK_THRESHOLD:.0%})",
    )
    mortality_probability: float
    reasons: List[Reason] = []


class BatchPredictionResponse(BaseModel):
    model_run_id: str
    results: List[PredictionResponse]


class HealthResponse(BaseModel):
    status: str
    horizon: str = config.horizon_text()
    model_loaded: bool
    model_run_id: Optional[str] = None
    detail: Optional[str] = None


def require_api_key(key: Optional[str] = Security(api_key_header)):
    expected = os.getenv("API_KEY")
    if not expected:
        raise HTTPException(
            status_code=503, detail="API_KEY is not configured on the server (.env)."
        )
    if not key or not secrets.compare_digest(key, expected):
        raise HTTPException(status_code=403, detail="Missing or invalid API key.")
    return key


def _reasons(model, run_id, frame, **kw):
    """Plain-word reasons, or none if this model can't be explained."""
    try:
        return explain.reasons(model, run_id, frame, **kw)
    except Exception as e:
        print(f"[API] Could not explain the score: {e}")
        return [[] for _ in range(len(frame))]


def _score(patients, with_reasons=False):
    model, run_id = state.get()
    frame = pd.DataFrame([p.model_dump() for p in patients])
    frame[FLAG_COLS] = frame[FLAG_COLS].astype(int)
    frame["condition_count"] = frame[FLAG_COLS].sum(axis=1)
    frame["is_female"] = frame["is_female"].astype("float")
    frame = model_input(model, frame.astype("float"))
    probs = model.predict_proba(frame)[:, 1]
    # model.predict would use 50%, which almost nobody reaches.
    preds = (probs >= config.HIGH_RISK_THRESHOLD).astype(int)
    why = _reasons(model, run_id, frame) if with_reasons else [[]] * len(frame)
    results = [
        {
            "predicted_mortality": int(y),
            "mortality_probability": round(float(p), 4),
            "reasons": r,
        }
        for y, p, r in zip(preds, probs, why)
    ]
    return results, run_id


# ---------------------------------------------------------------- worklist ----

SCORE_COLUMNS = [*NUMERIC_FEATURES, "is_female", *FLAG_COLS]


def _scores(where="", params=()):
    """Rows of the scores table, highest risk first."""
    if not os.path.exists(config.GOLD_DB):
        raise HTTPException(
            status_code=404,
            detail="No risk scores yet. Run 1. Update in the app first.",
        )
    df = db.query_file(
        config.GOLD_DB,
        "SELECT * FROM patient_risk_scores "
        + (f"WHERE {where} " if where else "")
        + "ORDER BY mortality_probability DESC, person_id",
        list(params),
    )
    if df is None:
        raise HTTPException(
            status_code=503,
            detail="The data is being rebuilt by an Update. Try again shortly.",
        )
    for col in SCORE_COLUMNS:
        if col not in df:  # scores built by an older version
            df[col] = 0 if col in FLAG_COLS else float("nan")
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def _num(v):
    return None if pd.isna(v) else float(v)


def _patient_summary(row, review):
    return {
        "person_id": int(row["person_id"]),
        "risk": round(float(row["mortality_probability"]), 4),
        "age": _num(row["age"]),
        "sex": {1.0: "F", 0.0: "M"}.get(_num(row["is_female"])),
        "admissions": _num(row["inpatient_visits"]),
        "ae_visits": _num(row["er_visits"]),
        "recent_visits": _num(row["recent_visits"]),
        "conditions": [LABELS[f] for f in FLAG_COLS if row[f] == 1],
        "status": review["status"],
        "note": review["note"],
        "updated_at": review["updated_at"],
    }


class Status(BaseModel):
    key: str
    label: str


class WorklistPatient(BaseModel):
    person_id: int
    risk: float
    age: Optional[float]
    sex: Optional[str]
    admissions: Optional[float]
    ae_visits: Optional[float]
    recent_visits: Optional[float]
    conditions: List[str]
    status: str
    note: str
    updated_at: Optional[str]
    reasons: List[Reason] = []


class WorklistResponse(BaseModel):
    as_of: Optional[str]
    horizon: str
    model_run_id: Optional[str]
    min_risk: float
    matching: int = Field(..., description="Patients matching the filters")
    by_status: Dict[str, int] = Field(..., description="Matching patients per status")
    statuses: List[Status]
    patients: List[WorklistPatient]


class Visit(BaseModel):
    period: str
    admissions: int
    ae_visits: int
    other_visits: int


class ConditionHistory(BaseModel):
    condition: str
    first_recorded: Optional[str]
    times_recorded: int


class PatientDetail(WorklistPatient):
    as_of: Optional[str]
    average_risk: Optional[float] = Field(
        None, description="Average risk the reasons start from"
    )
    reasons_lowering: List[Reason] = []
    total_visits: Optional[float]
    last_visit: Optional[str]
    visits_by_year: List[Visit]
    condition_history: List[ConditionHistory]


class ReviewRequest(BaseModel):
    status: str = Field(..., description="One of: " + ", ".join(worklist.STATUSES))
    note: str = Field("", max_length=2000)


class ReviewResponse(BaseModel):
    person_id: int
    status: str
    note: str
    updated_at: Optional[str]


def _history(pid):
    """Visits per year by type, last visit, and when each condition was first
    recorded, from the Silver database. Empty if it can't be read just now."""
    from features import _dates

    visits = db.query_file(
        config.SILVER_DB,
        "SELECT visit_start_date, visit_concept_id FROM visit_occurrence "
        "WHERE person_id = ?",
        [pid],
    )
    by_year, last = [], None
    if visits is not None and not visits.empty:
        visits["date"] = _dates(visits["visit_start_date"])
        visits = visits.dropna(subset=["date"])
        kind = pd.to_numeric(visits["visit_concept_id"], errors="coerce")
        visits["admissions"] = (kind == 9201).astype(int)
        visits["ae_visits"] = (kind == 9203).astype(int)
        visits["other_visits"] = 1 - visits["admissions"] - visits["ae_visits"]
        if len(visits):
            last = str(visits["date"].max().date())
            yearly = visits.groupby(visits["date"].dt.year)[
                ["admissions", "ae_visits", "other_visits"]
            ].sum()
            by_year = [
                {"period": str(year), **{k: int(v) for k, v in r.items()}}
                for year, r in yearly.iterrows()
            ]

    conds = db.query_file(
        config.SILVER_DB,
        "SELECT condition_start_date, condition_source_value FROM "
        "condition_occurrence WHERE person_id = ?",
        [pid],
    )
    history = []
    if conds is not None and not conds.empty:
        conds["date"] = _dates(conds["condition_start_date"])
        code = (
            conds["condition_source_value"]
            .astype("string")
            .str.replace(".", "", regex=False)
        )
        for _key, (label, prefixes) in CONDITIONS.items():
            hit = conds[code.str.startswith(prefixes).fillna(False)]
            if len(hit):
                first = hit["date"].min()
                history.append(
                    {
                        "condition": label,
                        "first_recorded": None if pd.isna(first) else str(first.date()),
                        "times_recorded": len(hit),
                    }
                )
        history.sort(key=lambda h: h["first_recorded"] or "9999")
    return by_year, last, history


@app.get("/", include_in_schema=False)
def ui_page():
    if not os.path.exists(UI_PAGE):
        raise HTTPException(status_code=404, detail="api_client.html not found.")
    return FileResponse(UI_PAGE, media_type="text/html")


@app.get("/conditions", summary="Chronic conditions the model knows about")
def list_conditions():
    return [{"field": flag, "label": LABELS[flag]} for flag in FLAG_COLS]


@app.get("/features", summary="Number fields a patient can have")
def list_features():
    return [
        {"field": col, "label": label}
        for col, label in NUMERIC_FEATURES.items()
        if col != "condition_count"
    ]


@app.get(
    "/worklist",
    response_model=WorklistResponse,
    summary="Highest-risk living patients, with reasons and review status",
    dependencies=[Depends(require_api_key)],
)
def get_worklist(
    min_risk: float = Query(
        0.0, ge=0, le=1, description="Default: everyone, highest risk first"
    ),
    condition: Optional[str] = Query(None, description="e.g. has_heart_failure"),
    min_age: Optional[float] = Query(None, ge=0),
    status: str = Query(
        worklist.OPEN, description="A status, or 'all'. Default: still to review."
    ),
    limit: int = Query(50, ge=1, le=500),
):
    if condition and condition not in FLAG_COLS:
        raise HTTPException(
            status_code=422, detail=f"Unknown condition; use one of {FLAG_COLS}"
        )
    if status != "all" and status not in worklist.STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown status; use 'all' or one of {list(worklist.STATUSES)}",
        )
    where, params = ["mortality_probability >= ?"], [min_risk]
    if condition:
        where.append(f"TRY_CAST({condition} AS DOUBLE) = 1")
    if min_age is not None:
        where.append("TRY_CAST(age AS DOUBLE) >= ?")
        params.append(min_age)
    df = _scores(" AND ".join(where), params)

    reviews = worklist.all_reviews()
    open_review = {"status": worklist.OPEN, "note": "", "updated_at": None}
    df["status"] = [reviews.get(int(p), open_review)["status"] for p in df["person_id"]]
    by_status = {k: int((df["status"] == k).sum()) for k in worklist.STATUSES}
    page = (df if status == "all" else df[df["status"] == status]).head(limit)

    patients = [
        _patient_summary(row, reviews.get(int(row["person_id"]), open_review))
        for _, row in page.iterrows()
    ]
    if patients and state.model is not None:
        model, run_id = state.get()
        for p, why in zip(
            patients, _reasons(model, run_id, page[SCORE_COLUMNS].astype(float))
        ):
            p["reasons"] = why

    as_of = None
    if "as_of" in df and len(df):
        as_of = str(df["as_of"].iloc[0])
    return {
        "as_of": as_of,
        "horizon": config.horizon_text(),
        "model_run_id": (
            str(df["model_run_id"].iloc[0])
            if "model_run_id" in df and len(df)
            else None
        ),
        "min_risk": min_risk,
        "matching": len(df),
        "by_status": by_status,
        "statuses": [{"key": k, "label": v} for k, v in worklist.STATUSES.items()],
        "patients": patients,
    }


@app.get(
    "/patients/{person_id}",
    response_model=PatientDetail,
    summary="One patient: risk, reasons, history and review status",
    dependencies=[Depends(require_api_key)],
)
def get_patient(person_id: int):
    df = _scores("person_id = ?", [person_id])
    if df.empty:
        raise HTTPException(
            status_code=404,
            detail=f"Patient {person_id} has no risk score (not in the data, "
            "or died before the data ends).",
        )
    row = df.iloc[0]
    out = _patient_summary(row, worklist.get(person_id))
    out["as_of"] = str(row["as_of"]) if "as_of" in df else None
    out["total_visits"] = _num(row["total_visits"])
    out["average_risk"] = None
    if state.model is not None:
        model, run_id = state.get()
        frame = df[SCORE_COLUMNS].astype(float)
        both = _reasons(model, run_id, frame, top=10, raising_only=False)[0]
        out["reasons"] = [r for r in both if r["points"] > 0][:6]
        out["reasons_lowering"] = [r for r in both if r["points"] < 0][:4]
        try:
            out["average_risk"] = round(
                explain.contributions_many(model, run_id, frame)[2], 4
            )
        except Exception:
            pass
    out["visits_by_year"], out["last_visit"], out["condition_history"] = _history(
        person_id
    )
    return out


class ExplainResponse(BaseModel):
    person_id: int
    text: str
    source: str = Field(
        ..., description="'llm', or 'template' when the language model wasn't used"
    )
    model: str
    grounded: Optional[bool] = Field(
        None, description="Every number in the reply appears in the model's output"
    )
    unsupported_numbers: List[float] = []
    seconds: float
    error: Optional[str]


@app.get(
    "/patients/{person_id}/explain",
    response_model=ExplainResponse,
    summary="The patient's score in plain English, from a local language model",
    dependencies=[Depends(require_api_key)],
)
def explain_patient(
    person_id: int,
    model: Optional[str] = Query(
        None, description="Ollama model to use. Default: OLLAMA_MODEL in config.py"
    ),
):
    patient = get_patient(person_id)
    return {"person_id": person_id, **llm_explainer.explain(patient, model=model)}


@app.put(
    "/patients/{person_id}/review",
    response_model=ReviewResponse,
    summary="Record the care team's decision about a patient",
    dependencies=[Depends(require_api_key)],
)
def review_patient(person_id: int, body: ReviewRequest):
    if body.status not in worklist.STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown status; use one of {list(worklist.STATUSES)}",
        )
    return {"person_id": person_id, **worklist.save(person_id, body.status, body.note)}


@app.get("/health", response_model=HealthResponse, summary="Health check")
def health_check():
    return {
        "status": "healthy",
        "model_loaded": state.model is not None,
        "model_run_id": state.run_id,
        "detail": state.error,
    }


@app.post(
    "/predict",
    response_model=PredictionResponse,
    summary="Score a patient who isn't in the data, with reasons",
    dependencies=[Depends(require_api_key)],
)
def predict_one(features: PatientFeatures):
    results, _ = _score([features], with_reasons=True)
    return results[0]


@app.post(
    "/predict/batch",
    response_model=BatchPredictionResponse,
    summary="Score a list of patients",
    dependencies=[Depends(require_api_key)],
)
def predict_batch(batch: BatchPatientRequest):
    results, run_id = _score(batch.patients)
    return {"model_run_id": run_id, "results": results}


@app.post(
    "/reload",
    response_model=HealthResponse,
    summary="Load the newest trained model",
    dependencies=[Depends(require_api_key)],
)
def reload_model():
    state.load()
    return health_check()


if __name__ == "__main__":
    import sys
    import webbrowser

    import uvicorn

    url = f"http://{HOST}:{PORT}/"
    print(f"[API] Page: {url}   Docs: {url}docs   (Ctrl+C to stop)")
    if "--open" in sys.argv:  # open the page once the server has had time to start
        threading.Timer(2.0, webbrowser.open, args=[url]).start()
    uvicorn.run(app, host=HOST, port=PORT)
