# demo_tool.py
"""Demo helper: shows the pipeline catching and fixing bad data.

Your SynPUF files are clean, so a normal update sets aside 0 rows. This adds a
small extra source file, a "new visits feed", with 3 deliberately bad patient
IDs, so the next update has something to catch. Your real files are never
changed, and the scores are not affected (the demo table isn't used by the model).

    python demo_tool.py add      add the demo feed (5 rows, 3 bad)
    python demo_tool.py fix      write the correction file and fill in the fixes
    python demo_tool.py clean    remove the demo feed and its corrections
    python demo_tool.py status   say what's in place

DEMO.BAT wraps these in a menu.
"""

import os
import sys

import pandas as pd

import config

DEMO_TABLE = "demo_new_visits"
COLUMNS = ["visit_occurrence_id", "person_id", "visit_start_date"]
ROWS = [
    ["9001", "101", "2026-11-02"],
    ["9002", "", "2026-11-03"],  # missing patient ID
    ["9003", "10O3", "2026-11-04"],  # letter O instead of zero
    ["9004", "101.7", "2026-11-05"],  # not a whole number
    ["9005", "103", "2026-11-06"],
]
# What a data steward would type in for each bad ID.
FIXES = {"": "102", "10O3": "103", "101.7": "101"}


def demo_file():
    return os.path.join(config.source_dir(), f"{DEMO_TABLE}.csv")


def corrections_file():
    return os.path.join(config.corrections_dir(), f"{DEMO_TABLE}.csv")


def add():
    os.makedirs(config.source_dir(), exist_ok=True)
    pd.DataFrame(ROWS, columns=COLUMNS).to_csv(demo_file(), index=False)
    print(
        f"Added {demo_file()}: {len(ROWS)} visits, {len(FIXES)} with bad patient IDs."
    )
    print("Next: run Update risk scores. The 3 bad rows will be set aside.")


def fix():
    if not os.path.exists(demo_file()):
        print("The demo feed isn't there. Run 'add' first.")
        return 1
    from reprocess_quarantine import reprocess_quarantine

    reprocess_quarantine()  # writes data/corrections/<table>.csv for every table
    path = corrections_file()
    if not os.path.exists(path):
        print("No rejected demo rows found. Run Update risk scores after 'add'.")
        return 1

    corrections = pd.read_csv(path, dtype=str, keep_default_na=False)
    before = corrections["person_id"].tolist()
    corrections["person_id"] = corrections["person_id"].map(lambda v: FIXES.get(v, v))
    corrections.to_csv(path, index=False)
    for old, new in zip(before, corrections["person_id"]):
        print(f"  person_id {old!r:>8} -> {new}")
    print(f"Fixes saved in {path}")
    print("Next: run Update risk scores. The fixed rows will be accepted.")
    return 0


def clean():
    removed = [p for p in (demo_file(), corrections_file()) if os.path.exists(p)]
    for path in removed:
        os.remove(path)
        print(f"Removed {path}")
    if not removed:
        print("Nothing to remove.")
    print("Next: run Update risk scores to rebuild without the demo feed.")


def status():
    print(f"Demo feed:   {'present' if os.path.exists(demo_file()) else 'not added'}")
    print(f"Corrections: {'present' if os.path.exists(corrections_file()) else 'none'}")


def main(argv):
    commands = {"add": add, "fix": fix, "clean": clean, "status": status}
    if len(argv) != 2 or argv[1] not in commands:
        print(__doc__)
        return 2
    return commands[argv[1]]() or 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
