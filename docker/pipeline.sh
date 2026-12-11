#!/usr/bin/env bash
# docker/pipeline.sh
# The Linux (and Docker) version of MAIN.BAT + BUILD.BAT: rebuild Bronze, Silver
# and Gold, retrain the model and rescore every living patient.
#
#   docker compose run --rm pipeline              (in Docker)
#   bash docker/pipeline.sh [--sample]            (on Linux or macOS)
#
# Step headers match MAIN.BAT's exactly, so the app's progress banner works the
# same way. Output is shown and also saved to data/logs/main_<time>.log.
set -uo pipefail
cd "$(dirname "$0")/.."

SAMPLE=""
for arg in "$@"; do
    case "$arg" in
        --sample) SAMPLE=1 ;;
        --reinstall) echo "[INFO] --reinstall does nothing here: in Docker the" \
            "packages are part of the image. Rebuild it with: docker compose build" ;;
        *) echo "[WARNING] Unknown option $arg - ignored." ;;
    esac
done

export PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
TS=$(date +%Y%m%d_%H%M%S)
mkdir -p data/logs
LOG="data/logs/main_${TS}.log"
exec > >(tee -a "$LOG") 2>&1

STEP=""
step() {  # step "2/6" "Building Bronze Layer" -> "[2/6] Building Bronze Layer..."
    STEP="$1 $2"
    echo
    echo "[$1] $2..."
}

finish() {  # record the run, alert on failure, tidy old logs, exit
    local rc=$1
    python run_history.py record --started "$TS" --exit-code "$rc" \
        --step "$STEP" --log "$LOG" || echo "[WARNING] Could not record run history."
    if [ "$rc" -ne 0 ]; then
        python notify_failure.py "$LOG" > "data/logs/main_${TS}_notify.log" 2>&1 || true
        echo
        echo "[ERROR] The update failed at: $STEP - see the error above."
    fi
    python cleanup_logs.py > /dev/null 2>&1 || echo "[WARNING] Log cleanup failed."
    exit "$rc"
}

run() { python "$@" || finish 1; }

echo "===== STAGE 1 of 4: Setup ====="
echo "Python packages are installed in the image - nothing to set up."

echo
echo "===== STAGE 2 of 4: Data build ====="
if [ -z "$SAMPLE" ] && python -c "import sys, ingest_bronze; \
sys.exit(0 if ingest_bronze.find_all_sources() else 1)" > /dev/null 2>&1; then
    echo
    echo "[1/6] Source files found in $(python -c 'import config; print(config.source_dir())') - skipping sample generation."
else
    step "1/6" "Generating sample dataset"
    run generate_sample_data.py
fi
step "2/6" "Building Bronze Layer";              run ingest_bronze.py
step "3/6" "Building Silver Layer";              run build_silver.py
step "4/6" "Exporting Quarantine Metrics";       run export_quarantine_metrics.py
step "5/6" "Building Gold Layer";                run build_gold.py
step "6/6" "Generating Pipeline Audit Report";   run report_audit.py

echo
echo "===== STAGE 3 of 4: Model training and scoring ====="
step "1/2" "Training model with Optuna and MLflow";                 run train_optuna_mlflow.py
step "2/2" "Scoring patients into Gold table patient_risk_scores";  run predict_to_db.py

echo
echo "===== STAGE 4 of 4: Results ====="
python query_scores.py || true
echo
echo "ALL STAGES COMPLETED SUCCESSFULLY."
finish 0
