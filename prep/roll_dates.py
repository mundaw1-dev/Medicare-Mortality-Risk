"""Roll OMOP CDM dates forward by N years (default 15: 2008-2010 -> 2023-2025).

Usage:
  python roll_dates.py <input_dir> <output_dir> [years] [--jobs N]
  python roll_dates.py <input_dir> --check          # report only, writes nothing

Handles both SynPUF exports seen so far:
  data_1000   CDM_PERSON.csv.bz2, comma, dates YYYYMMDD / "YYYYMMDD 00:00:00"
  data_100000 person.csv.gz, ... (any of: comma/tab/pipe, YYYYMMDD or YYYY-MM-DD, any time suffix)

Rules
* Patient-event tables: every column whose name contains "date" (incl. *_datetime) is shifted by
  calendar years. Only the year changes; month, day, separators and any time part are kept.
  29 Feb in a non-leap target year -> 28 Feb.
* person.year_of_birth is shifted too (birth_datetime is a date column), so ages are unchanged.
* Vocabulary tables (drug_strength, concept*, vocabulary, ...) are copied unchanged: their
  valid_start_date / valid_end_date describe the code system, not patient history.
* Everything else is byte-for-byte unchanged (line endings, empty fields, quoting where possible).
* Streams line by line, runs files in parallel, writes .tmp then renames, never overwrites input.
"""

import argparse
import bz2
import calendar
import csv
import gzip
import io
import os
import re
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path

PATTERNS = ("*.csv.bz2", "*.csv.gz", "*.csv", "*.tsv.gz", "*.tsv.bz2", "*.tsv")
DATE = re.compile(
    r"^(\d{4})(-?)(\d{2})\2(\d{2})(.*)$"
)  # 20080301 / 2008-03-01 [+ time]
NULLS = {"", "NA", "NULL", "null", "\\N"}
VOCAB_TABLES = {
    "drug_strength",
    "concept",
    "concept_relationship",
    "concept_ancestor",
    "concept_synonym",
    "concept_class",
    "vocabulary",
    "domain",
    "relationship",
    "source_to_concept_map",
    "cdm_source",
}
NEVER_SHIFT = {"valid_start_date", "valid_end_date"}


def table_name(p: Path) -> str:
    n = p.name.lower()
    for ext in (".gz", ".bz2", ".csv", ".tsv"):
        n = n.removesuffix(ext)
    return n.removeprefix("cdm_")


def opener(p: Path):
    return {".gz": gzip.open, ".bz2": bz2.open}.get(p.suffix.lower(), open)


@lru_cache(maxsize=None)
def shift_date(v: str, years: int) -> str:
    m = DATE.match(v)
    if not m:
        raise ValueError(f"unexpected date value {v!r}")
    y, sep, mo, d, tail = int(m[1]) + years, m[2], int(m[3]), int(m[4]), m[5]
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        raise ValueError(f"unexpected date value {v!r}")
    if mo == 2 and d == 29 and not calendar.isleap(y):
        d = 28
    return f"{y:04d}{sep}{mo:02d}{sep}{d:02d}{tail}"


def col(header, name):
    names = [h.lower().strip('"') for h in header]
    return names.index(name) if name in names else None


def plan(header: list[str], table: str):
    if table in VOCAB_TABLES:
        return [], [], "vocabulary table: copied unchanged"
    dates = [
        i
        for i, h in enumerate(header)
        if "date" in h.lower().strip('"') and h.lower().strip('"') not in NEVER_SHIFT
    ]
    years = (
        [i for i, h in enumerate(header) if h.lower().strip('"') == "year_of_birth"]
        if table == "person"
        else []
    )
    return dates, years, ""


def sniff(header_line: str) -> str:
    return max("\t,|", key=header_line.count)


def roll_file(src: Path, dst: Path, years: int) -> dict:
    table = table_name(src)
    tmp = dst.with_name(dst.name + ".tmp")
    rows = changed = 0
    op = opener(src)
    wkw = {"compresslevel": 6} if op is gzip.open else {}
    with (
        op(src, "rt", encoding="utf-8", newline="") as fin,
        op(tmp, "wt", encoding="utf-8", newline="", **wkw) as fout,
    ):
        header_line = fin.readline()
        delim = sniff(header_line)
        header = next(csv.reader([header_line.rstrip("\r\n")], delimiter=delim))
        date_cols, year_cols, note = plan(header, table)
        mob, dob = col(header, "month_of_birth"), col(header, "day_of_birth")
        fout.write(header_line)
        if not date_cols and not year_cols:
            for line in fin:
                fout.write(line)
                rows += 1
        else:
            n = len(header)
            for line in fin:
                rows += 1
                body = line.rstrip("\r\n")
                quoted = '"' in body
                fields = (
                    next(csv.reader([body], delimiter=delim))
                    if quoted
                    else body.split(delim)
                )
                if len(fields) != n:
                    raise ValueError(
                        f"{src.name} row {rows}: expected {n} fields, got {len(fields)}"
                    )
                for i in date_cols:
                    if fields[i] not in NULLS:
                        fields[i] = shift_date(fields[i], years)
                        changed += 1
                for i in year_cols:
                    if fields[i] not in NULLS:
                        fields[i] = str(int(fields[i]) + years)
                        changed += 1
                        # 29 Feb birthday in a non-leap shifted year -> 28 Feb (keep zero-padding)
                        if (
                            mob is not None
                            and dob is not None
                            and fields[mob].lstrip("0") == "2"
                            and fields[dob].lstrip("0") == "29"
                            and not calendar.isleap(int(fields[i]))
                        ):
                            fields[dob] = "28"
                if quoted:
                    buf = io.StringIO()
                    csv.writer(buf, delimiter=delim, lineterminator="").writerow(fields)
                    fout.write(buf.getvalue())
                else:
                    fout.write(delim.join(fields))
                fout.write(line[len(body) :])
    os.replace(tmp, dst)
    return {
        "file": src.name,
        "rows": rows,
        "values_changed": changed,
        "note": note,
        "cols": [header[i] or f"<col {i}>" for i in date_cols]
        + [header[i] for i in year_cols],
    }


def check_file(src: Path, years: int, sample_rows: int = 200_000) -> str:
    """Read up to sample_rows rows; report delimiter, columns to shift, value ranges, problems."""
    table = table_name(src)
    with opener(src)(src, "rt", encoding="utf-8", newline="") as fin:
        header_line = fin.readline()
        delim = sniff(header_line)
        header = next(csv.reader([header_line.rstrip("\r\n")], delimiter=delim))
        date_cols, year_cols, note = plan(header, table)
        lo, hi, bad, examples, n = {}, {}, {}, {}, 0
        for row in csv.reader(fin, delimiter=delim):
            n += 1
            for i in date_cols + year_cols:
                v = row[i] if i < len(row) else ""
                if v in NULLS:
                    continue
                examples.setdefault(i, v)
                lo[i] = min(lo.get(i, v), v)
                hi[i] = max(hi.get(i, v), v)
                if i in date_cols and not DATE.match(v):
                    bad.setdefault(i, v)
            if n >= sample_rows:
                break
    out = [
        f"== {src.name}  (table={table}, delimiter={delim!r}, {len(header)} cols, "
        f"{n}{'+' if n >= sample_rows else ''} rows read) {note}"
    ]
    for i in date_cols + year_cols:
        kind = "date" if i in date_cols else "year"
        if i in examples:
            new = (
                shift_date(examples[i], years)
                if kind == "date" and i not in bad
                else (str(int(examples[i]) + years) if kind == "year" else "?")
            )
            out.append(
                f"   {kind:4} {header[i] or f'<col {i}>':40} {lo[i]} .. {hi[i]}   e.g. {examples[i]} -> {new}"
                + (f"   !! UNRECOGNISED: {bad[i]!r}" if i in bad else "")
            )
        else:
            out.append(f"   {kind:4} {header[i] or f'<col {i}>':40} (all empty)")
    return "\n".join(out)


def find_files(d: Path) -> list[Path]:
    seen = {}
    for pat in PATTERNS:
        for p in d.glob(pat):
            seen[p.name] = p
    return sorted(seen.values())


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("input_dir", type=Path)
    ap.add_argument("output_dir", type=Path, nargs="?")
    ap.add_argument("years", type=int, nargs="?", default=15)
    ap.add_argument(
        "--check", action="store_true", help="report what would change; write nothing"
    )
    ap.add_argument("--jobs", type=int, default=min(os.cpu_count() or 1, 8))
    a = ap.parse_args()

    src_dir = a.input_dir.resolve()
    files = find_files(src_dir)
    if not files:
        sys.exit(f"No .csv/.csv.gz/.csv.bz2 files in {src_dir}")

    if a.check:
        for f in files:
            print(check_file(f, a.years), flush=True)
        print(
            "\nCheck only - nothing written. Look for '!! UNRECOGNISED' and wrong columns above."
        )
        return

    if a.output_dir is None:
        sys.exit("Give an output folder (or use --check).")
    dst_dir = a.output_dir.resolve()
    if src_dir == dst_dir:
        sys.exit(
            "Output folder must differ from the input folder (originals would be overwritten)."
        )
    dst_dir.mkdir(parents=True, exist_ok=True)

    files.sort(key=lambda p: p.stat().st_size, reverse=True)  # biggest first
    failed = 0
    with ProcessPoolExecutor(max_workers=a.jobs) as pool:
        futs = {pool.submit(roll_file, f, dst_dir / f.name, a.years): f for f in files}
        for fut in as_completed(futs):
            try:
                i = fut.result()
                print(
                    f"{i['file']:36} rows={i['rows']:10} changed={i['values_changed']:10} "
                    f"{i['note'] or i['cols']}",
                    flush=True,
                )
            except Exception as e:
                failed += 1
                print(f"{futs[fut].name:36} FAILED: {e}", flush=True)
    if failed:
        sys.exit(f"{failed} file(s) failed - their output was not written.")


if __name__ == "__main__":  # required on Windows for multiprocessing
    main()
