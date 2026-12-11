# Dockerfile - one image for the pipeline, the Streamlit app and the worklist API.
# docker-compose.yml runs it three ways; see docs/DOCKER.md.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # MLflow keeps its runs and model registry in the mlflow volume.
    MLFLOW_TRACKING_URI=sqlite:////app/mlflow/mlflow.db \
    # Listen on all interfaces inside the container; compose decides what the
    # host can reach (127.0.0.1 only, by default).
    API_HOST=0.0.0.0 \
    API_PORT=8000

WORKDIR /app

# libgomp1: OpenMP, used by scikit-learn and SHAP.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Packages first, so changing code doesn't reinstall them.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Run as an ordinary user. data/ and mlflow/ are volumes it can write to; MLflow
# saves model files under mlruns/ (also a volume).
RUN useradd --create-home --uid 1000 app \
    && mkdir -p data mlflow mlruns \
    && chown -R app:app /app
USER app

EXPOSE 8000 8501
CMD ["bash", "docker/pipeline.sh"]
