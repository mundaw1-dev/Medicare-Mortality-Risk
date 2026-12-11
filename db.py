# db.py
"""The one place the pipeline talks to its databases (DuckDB files).

Bronze, Silver and Gold are DuckDB files in data\\. DuckDB lets one program write
a file at a time, and nobody else may open it meanwhile, so every connection
retries for a while if the file is busy (for example, the app reading results
just as an update writes them).
"""

import os
import time

import duckdb
import pandas as pd

BUSY_WAIT_SECONDS = 60  # writers: the pipeline waits this long for a busy file
READ_WAIT_SECONDS = 3  # readers (the app): give up quickly, show what's cached


class Busy(RuntimeError):
    """The database file stayed locked by another program."""


def connect(path, read_only=False, wait=None):
    wait = (
        (READ_WAIT_SECONDS if read_only else BUSY_WAIT_SECONDS)
        if wait is None
        else wait
    )
    deadline = time.monotonic() + wait
    while True:
        try:
            conn = duckdb.connect(str(path), read_only=read_only)
            # The pipeline prints its own progress; DuckDB's bars would only
            # clutter the logs and the app's output box.
            run(conn, "SET enable_progress_bar = false")
            return conn
        except duckdb.IOException as e:
            if "lock" not in str(e).lower() or time.monotonic() >= deadline:
                if "lock" in str(e).lower():
                    raise Busy(f"{path} is in use by another program: {e}") from e
                raise
            time.sleep(0.25)


def remove(path, wait=BUSY_WAIT_SECONDS):
    """Delete a database file before a rebuild. On Windows a file can't be
    deleted while another program (the app, for a moment) has it open, so keep
    trying for a while, like connect()."""
    deadline = time.monotonic() + wait
    while True:
        try:
            os.remove(path)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise Busy(f"{path} is in use by another program; close it and retry.")
            time.sleep(0.25)


def run(conn, sql, params=None):
    """Run a statement that returns nothing useful. Its result is read to the end:
    DuckDB 2.0 won't run the next statement on a connection until it is."""
    conn.execute(sql, params or []).fetchall()


def read(conn, sql, params=None):
    """Run a query and return a DataFrame."""
    return conn.execute(sql, params or []).df()


def scalar(conn, sql, params=None):
    rows = conn.execute(sql, params or []).fetchall()  # read to the end (2.0)
    return rows[0] if rows else None


def quote(name):
    return '"' + str(name).replace('"', '""') + '"'


def literal(text):
    """A string as an SQL literal, e.g. a file path."""
    return "'" + str(text).replace("'", "''") + "'"


def _storable(df):
    """Columns DuckDB can type: an object column with no values becomes text."""
    out = df.copy()
    for col in out.columns:
        if out[col].dtype == object and out[col].isna().all():
            out[col] = out[col].astype("string")
        elif out[col].dtype == object:
            # Mixed Python values (e.g. str and None): store as text.
            if out[col].map(lambda v: v is None or isinstance(v, str)).all():
                out[col] = out[col].astype("string")
    return out


def write(conn, df, table, mode="replace"):
    """Write a DataFrame to a table. mode: 'replace' or 'append'."""
    view = "_incoming_frame"
    conn.register(view, _storable(df))
    try:
        if mode == "replace":
            run(conn, f"CREATE OR REPLACE TABLE {quote(table)} AS SELECT * FROM {view}")
        else:
            run(conn, f"INSERT INTO {quote(table)} BY NAME SELECT * FROM {view}")
    finally:
        conn.unregister(view)


def attach(conn, path, alias):
    """Make another database file readable on this connection as alias.table."""
    run(conn, f"ATTACH {literal(path)} AS {quote(alias)} (READ_ONLY)")


def _catalog(catalog):
    return literal(catalog) if catalog else "current_database()"


def tables(conn, prefix=None, catalog=None):
    """Tables in this database (or in an attached one), sorted by name."""
    names = [
        r[0]
        for r in conn.execute(
            "SELECT table_name FROM information_schema.tables "
            f"WHERE table_schema = 'main' AND table_catalog = {_catalog(catalog)} "
            "ORDER BY table_name"
        ).fetchall()
    ]
    return [n for n in names if prefix is None or n.startswith(prefix)]


def columns(conn, table, catalog=None):
    """Column names of a table, in order, or [] if it doesn't exist."""
    return [
        r[0]
        for r in conn.execute(
            "SELECT column_name FROM information_schema.columns "
            f"WHERE table_schema = 'main' AND table_catalog = {_catalog(catalog)} "
            "AND table_name = ? ORDER BY ordinal_position",
            [table],
        ).fetchall()
    ]


def query_file(path, sql, params=None):
    """Read-only query against a database file; None if it's missing, busy or the
    query fails (the app shows what it has instead)."""
    if not os.path.exists(path):
        return None
    try:
        conn = connect(path, read_only=True)
    except Exception:
        return None
    try:
        return read(conn, sql, params)
    except Exception:
        return None
    finally:
        conn.close()


def numeric_where_possible(df, keep_text=()):
    """Give columns their natural types after a text-only load: a column whose
    values are all numbers becomes numeric. Columns in keep_text, names ending
    in _source_value (codes like '0389' must keep their leading zero) and date
    columns stay text."""
    out = df.copy()
    for col in out.columns:
        if (
            col in keep_text
            or col.endswith("_source_value")
            or "date" in col
            or not (out[col].dtype == object or pd.api.types.is_string_dtype(out[col]))
        ):
            continue
        values = out[col].dropna()
        if values.empty:
            continue
        converted = pd.to_numeric(values.astype(str).str.strip(), errors="coerce")
        if converted.notna().all():
            out[col] = pd.to_numeric(
                out[col].astype("string").str.strip(), errors="coerce"
            )
            if (out[col].dropna() % 1 == 0).all() and out[col].notna().all():
                out[col] = out[col].astype("int64")
    return out
