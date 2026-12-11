
@echo off
call .venv\Scripts\activate.bat
python -m black .
python -c "import pandas as pd; df=pd.read_parquet('data/patient_summary.parquet'); print(len(df), 'patients'); print(df[['total_visits','has_recorded_death']].sum()); print(df.head())"

python check_scripts.py
pause

