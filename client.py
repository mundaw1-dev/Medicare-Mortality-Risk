# client.py
"""Example batch call to the scoring API. Reads API_KEY from .env.

Start the API first (app_api.bat), then: python client.py
"""

import os

import requests
from dotenv import load_dotenv

load_dotenv()

API_BASE_URL = os.getenv(
    "API_BASE_URL",
    f"http://{os.getenv('API_HOST', '127.0.0.1')}:{os.getenv('API_PORT', '8000')}",
)


def score_batch():
    api_key = os.getenv("API_KEY")
    if not api_key:
        print("[ERROR] API_KEY is not set in .env.")
        return None

    payload = {
        "patients": [
            {
                "total_visits": 14,
                "distinct_facilities_visited": 5,
                "observation_span_days": 730,
            },
            {
                "total_visits": 2,
                "distinct_facilities_visited": 1,
                "observation_span_days": 60,
            },
            {
                "total_visits": 22,
                "distinct_facilities_visited": 7,
                "observation_span_days": 1095,
            },
        ]
    }

    print("Sending batch scoring request...")
    try:
        response = requests.post(
            f"{API_BASE_URL}/predict/batch",
            json=payload,
            headers={"X-API-Key": api_key},
            timeout=10,
        )
    except requests.exceptions.RequestException as err:
        print(f"[ERROR] Could not reach the API at {API_BASE_URL}: {err}")
        return None

    if not response.ok:
        print(f"[ERROR] HTTP {response.status_code}: {response.text}")
        return None

    result = response.json()
    print(f"\n--- Batch scoring results (model run {result['model_run_id']}) ---")
    for idx, res in enumerate(result["results"], 1):
        print(
            f"  Patient {idx}: predicted={res['predicted_mortality']} | "
            f"probability={res['mortality_probability'] * 100:.2f}%"
        )
    return result


if __name__ == "__main__":
    score_batch()
