.venv\Scripts\python -c "from dotenv import dotenv_values; print(repr(dotenv_values('.env').get('API_KEY')))"
pause