"""Remap an OMOP CDM v5.4 database to a current OHDSI vocabulary (Athena download).

Usage:
  python remap_vocab.py <cdm.duckdb> <athena_vocab_dir> <output_dir>
  e.g. python remap_vocab.py 2023-2025_omop54/omop_cdm54.duckdb vocabulary_download_v5_... 2023-2025_omop54_remapped

Output (<output_dir>): omop_cdm54.duckdb (CDM v5.4 + full vocabulary), <table>.csv.gz for every
clinical table, remap_report.txt. Requires: pip install duckdb. Builds in a temp folder and
copies finished files - never deletes anything in output_dir.

What it does (decisions agreed with the data owner):
1. Loads the Athena vocabulary (+ CPT4 placeholder rows from CONCEPT_CPT4.csv, names blank until
   cpt.bat is run with a UMLS key). drug_strength numerics widened to DOUBLE (DDL's DECIMAL(18,3)
   overflows on real values).
2. FULL REMAP of condition/drug/procedure/device/measurement/observation: every row's standard
   concept is re-derived from its *_source_concept_id via current 'Maps to'. One-to-many maps
   produce one row per target; rows go to the table of the target's domain. Unmapped -> concept 0
   in the original table - unless the source code has no mapping at all in this vocabulary bundle, in
   which case the row keeps its previous concept (updated to its current standard equivalent) and is
   counted as 'fallback' in the report. 'Episode'-domain targets (oncology episodes) are dropped when the source
   also maps elsewhere. 'Maps to value' fills value_as_concept_id for Observation/Measurement.
   Source values / source concept IDs (ICD-9 etc.) are kept unchanged.
3. Legacy type concepts -> current standard Type Concepts by rule (see TYPE_RULE_SQL), and the
   diagnosis position becomes condition_status_concept_id (1st position = Primary diagnosis 32902,
   other positions = Secondary diagnosis 32908).
4. death.cause_concept_id and care_site.place_of_service_concept_id remapped via 'Maps to';
   visit_concept_id = 0 filled from the care site's (mapped) place of service when it is a Visit.
5. condition_era and drug_era rebuilt (30-day persistence window; drug eras at ingredient level).
6. cdm_source: cdm_version_concept_id 756265 (OMOP CDM Version 5.4.0), vocabulary_version set.
"""

import datetime as dt
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import duckdb

VOCAB_TABLES = [
    "vocabulary",
    "domain",
    "concept_class",
    "relationship",
    "concept",
    "concept_synonym",
    "drug_strength",
    "concept_relationship",
    "concept_ancestor",
]
CLINICAL_KEEP = [
    "person",
    "observation_period",
    "visit_occurrence",
    "death",
    "location",
    "care_site",
    "provider",
    "cdm_source",
]
EVENT_TABLES = [
    "condition_occurrence",
    "drug_exposure",
    "procedure_occurrence",
    "device_exposure",
    "measurement",
    "observation",
]
DOMAIN_TABLE = {
    "Condition": "condition_occurrence",
    "Drug": "drug_exposure",
    "Procedure": "procedure_occurrence",
    "Device": "device_exposure",
    "Measurement": "measurement",
    "Observation": "observation",
}

# legacy type concept (by name/id) -> current standard Type Concept
TYPE_RULE_SQL = """CASE
  WHEN k.concept_name LIKE 'Carrier claim header%' THEN 32873   -- Professional claim header
  WHEN k.concept_name LIKE 'Carrier claim detail%' THEN 32872   -- Professional claim detail
  WHEN k.concept_name LIKE 'Outpatient header%'    THEN 32861   -- Outpatient claim header
  WHEN k.concept_name LIKE 'Outpatient detail%'    THEN 32860   -- Outpatient claim detail
  WHEN k.concept_name LIKE 'Inpatient header%'     THEN 32855   -- Inpatient claim header
  WHEN k.concept_name LIKE 'Inpatient detail%'     THEN 32854   -- Inpatient claim detail
  WHEN t.old_type = 38000175 THEN 32869                         -- Prescription dispensed -> Pharmacy claim
  WHEN t.old_type = 38000179 THEN 32872                         -- Physician administered drug -> Professional claim detail
  WHEN t.old_type IN (38003565, 44814722) THEN 32813            -- Payer enrolment 'Deceased' / enrolled period -> Claim enrolment record
  WHEN k.vocabulary_id = 'Type Concept' AND k.standard_concept = 'S' THEN t.old_type  -- already current
  ELSE 32810                                                    -- other claim-derived records -> Claim
END"""

# unified event columns <- source columns, per source table
EV = {
    "condition_occurrence": dict(
        orig_id="condition_occurrence_id",
        old_concept="condition_concept_id",
        start_date="condition_start_date",
        start_datetime="condition_start_datetime",
        end_date="condition_end_date",
        end_datetime="condition_end_datetime",
        old_type="condition_type_concept_id",
        stop_reason="stop_reason",
        source_value="condition_source_value",
        source_concept_id="condition_source_concept_id",
    ),
    "drug_exposure": dict(
        orig_id="drug_exposure_id",
        old_concept="drug_concept_id",
        start_date="drug_exposure_start_date",
        start_datetime="drug_exposure_start_datetime",
        end_date="drug_exposure_end_date",
        end_datetime="drug_exposure_end_datetime",
        verbatim_end_date="verbatim_end_date",
        old_type="drug_type_concept_id",
        stop_reason="stop_reason",
        refills="refills",
        quantity="quantity",
        days_supply="days_supply",
        sig="sig",
        route_concept_id="route_concept_id",
        lot_number="lot_number",
        source_value="drug_source_value",
        source_concept_id="drug_source_concept_id",
        route_source_value="route_source_value",
        dose_unit_source_value="dose_unit_source_value",
    ),
    "procedure_occurrence": dict(
        orig_id="procedure_occurrence_id",
        old_concept="procedure_concept_id",
        start_date="procedure_date",
        start_datetime="procedure_datetime",
        end_date="procedure_end_date",
        end_datetime="procedure_end_datetime",
        old_type="procedure_type_concept_id",
        modifier_concept_id="modifier_concept_id",
        quantity="quantity",
        source_value="procedure_source_value",
        source_concept_id="procedure_source_concept_id",
        modifier_source_value="modifier_source_value",
    ),
    "device_exposure": dict(
        orig_id="device_exposure_id",
        old_concept="device_concept_id",
        start_date="device_exposure_start_date",
        start_datetime="device_exposure_start_datetime",
        end_date="device_exposure_end_date",
        end_datetime="device_exposure_end_datetime",
        old_type="device_type_concept_id",
        unique_device_id="unique_device_id",
        production_id="production_id",
        quantity="quantity",
        source_value="device_source_value",
        source_concept_id="device_source_concept_id",
        unit_concept_id="unit_concept_id",
        unit_source_value="unit_source_value",
        unit_source_concept_id="unit_source_concept_id",
    ),
    "measurement": dict(
        orig_id="measurement_id",
        old_concept="measurement_concept_id",
        start_date="measurement_date",
        start_datetime="measurement_datetime",
        measurement_time="measurement_time",
        old_type="measurement_type_concept_id",
        operator_concept_id="operator_concept_id",
        value_as_number="value_as_number",
        value_as_concept_id="value_as_concept_id",
        unit_concept_id="unit_concept_id",
        range_low="range_low",
        range_high="range_high",
        source_value="measurement_source_value",
        source_concept_id="measurement_source_concept_id",
        unit_source_value="unit_source_value",
        unit_source_concept_id="unit_source_concept_id",
        value_source_value="value_source_value",
    ),
    "observation": dict(
        orig_id="observation_id",
        old_concept="observation_concept_id",
        start_date="observation_date",
        start_datetime="observation_datetime",
        old_type="observation_type_concept_id",
        value_as_number="value_as_number",
        value_as_string="value_as_string",
        value_as_concept_id="value_as_concept_id",
        qualifier_concept_id="qualifier_concept_id",
        unit_concept_id="unit_concept_id",
        source_value="observation_source_value",
        source_concept_id="observation_source_concept_id",
        unit_source_value="unit_source_value",
        qualifier_source_value="qualifier_source_value",
        value_source_value="value_source_value",
    ),
}
COMMON = dict(
    person_id="person_id",
    provider_id="provider_id",
    visit_occurrence_id="visit_occurrence_id",
    visit_detail_id="visit_detail_id",
)

# target table column <- expression over the mapped event rows (e)
OUT = {
    "condition_occurrence": dict(
        condition_occurrence_id="new_id",
        condition_concept_id="tgt",
        condition_start_date="start_date",
        condition_start_datetime="start_datetime",
        condition_end_date="end_date",
        condition_end_datetime="end_datetime",
        condition_type_concept_id="new_type",
        condition_status_concept_id="status",
        stop_reason="stop_reason",
        condition_source_value="source_value",
        condition_source_concept_id="source_concept_id",
    ),
    "drug_exposure": dict(
        drug_exposure_id="new_id",
        drug_concept_id="tgt",
        drug_exposure_start_date="start_date",
        drug_exposure_start_datetime="start_datetime",
        drug_exposure_end_date="coalesce(end_date, start_date)",
        drug_exposure_end_datetime="end_datetime",
        verbatim_end_date="verbatim_end_date",
        drug_type_concept_id="new_type",
        stop_reason="stop_reason",
        refills="refills",
        quantity="quantity",
        days_supply="days_supply",
        sig="sig",
        route_concept_id="route_concept_id",
        lot_number="lot_number",
        drug_source_value="source_value",
        drug_source_concept_id="source_concept_id",
        route_source_value="route_source_value",
        dose_unit_source_value="dose_unit_source_value",
    ),
    "procedure_occurrence": dict(
        procedure_occurrence_id="new_id",
        procedure_concept_id="tgt",
        procedure_date="start_date",
        procedure_datetime="start_datetime",
        procedure_end_date="CASE WHEN src_table='procedure_occurrence' THEN end_date END",
        procedure_end_datetime="CASE WHEN src_table='procedure_occurrence' THEN end_datetime END",
        procedure_type_concept_id="new_type",
        modifier_concept_id="modifier_concept_id",
        quantity="round(quantity)::INTEGER",
        procedure_source_value="source_value",
        procedure_source_concept_id="source_concept_id",
        modifier_source_value="modifier_source_value",
    ),
    "device_exposure": dict(
        device_exposure_id="new_id",
        device_concept_id="tgt",
        device_exposure_start_date="start_date",
        device_exposure_start_datetime="start_datetime",
        device_exposure_end_date="end_date",
        device_exposure_end_datetime="end_datetime",
        device_type_concept_id="new_type",
        unique_device_id="unique_device_id",
        production_id="production_id",
        quantity="round(quantity)::INTEGER",
        device_source_value="source_value",
        device_source_concept_id="source_concept_id",
        unit_concept_id="unit_concept_id",
        unit_source_value="unit_source_value",
        unit_source_concept_id="unit_source_concept_id",
    ),
    "measurement": dict(
        measurement_id="new_id",
        measurement_concept_id="tgt",
        measurement_date="start_date",
        measurement_datetime="start_datetime",
        measurement_time="measurement_time",
        measurement_type_concept_id="new_type",
        operator_concept_id="operator_concept_id",
        value_as_number="value_as_number",
        value_as_concept_id="coalesce(map_value, value_as_concept_id)",
        unit_concept_id="unit_concept_id",
        range_low="range_low",
        range_high="range_high",
        measurement_source_value="source_value",
        measurement_source_concept_id="source_concept_id",
        unit_source_value="unit_source_value",
        unit_source_concept_id="unit_source_concept_id",
        value_source_value="value_source_value",
    ),
    "observation": dict(
        observation_id="new_id",
        observation_concept_id="tgt",
        observation_date="start_date",
        observation_datetime="start_datetime",
        observation_type_concept_id="new_type",
        value_as_number="value_as_number",
        value_as_string="value_as_string",
        value_as_concept_id="coalesce(map_value, value_as_concept_id)",
        qualifier_concept_id="qualifier_concept_id",
        unit_concept_id="unit_concept_id",
        observation_source_value="source_value",
        observation_source_concept_id="source_concept_id",
        unit_source_value="unit_source_value",
        qualifier_source_value="qualifier_source_value",
        value_source_value="value_source_value",
    ),
}


def log(msg, report):
    print(msg, flush=True)
    report.append(msg)


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__.split("\n\n")[1])
    cdm_path, vocab_dir, out_dir = (
        Path(sys.argv[1]).resolve(),
        Path(sys.argv[2]).resolve(),
        Path(sys.argv[3]).resolve(),
    )
    ddl_path = Path(__file__).resolve().parent / "_cdm54_spec" / "ddl.sql"
    if not ddl_path.exists():
        sys.exit(
            f"Missing {ddl_path} - run upgrade_to_cdm54.py once first (it downloads the official DDL)."
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="remap_"))
    db = tmp / "omop_cdm54.duckdb"
    con = duckdb.connect(str(db))
    con.execute("SET preserve_insertion_order=false")
    con.execute(f"SET temp_directory='{(tmp / 'spill').as_posix()}'")
    con.execute(ddl_path.read_text().replace("@cdmDatabaseSchema.", ""))
    for c in ["amount_value", "numerator_value", "denominator_value"]:
        con.execute(f"ALTER TABLE drug_strength ALTER {c} TYPE DOUBLE")
    report = [
        f"Vocabulary remap  {dt.datetime.now():%Y-%m-%d %H:%M}",
        f"input  {cdm_path}",
        f"vocab  {vocab_dir}",
        "",
    ]
    q = lambda s, p=None: con.execute(s, p).fetchall()

    # 1. vocabulary -----------------------------------------------------------------------------
    vocab_db = os.environ.get(
        "VOCAB_DB"
    )  # optional: copy from an already-loaded vocabulary DuckDB (faster)
    if vocab_db:
        con.execute(f"ATTACH '{Path(vocab_db).as_posix()}' AS vdb (READ_ONLY)")
    for t in VOCAB_TABLES:
        t0 = time.time()
        if vocab_db:
            con.execute(f"INSERT INTO {t} SELECT * FROM vdb.{t}")
        else:
            con.execute(
                f"COPY {t} FROM '{(vocab_dir / (t.upper() + '.csv')).as_posix()}' "
                "(DELIMITER '\t', QUOTE '', ESCAPE '', HEADER, DATEFORMAT '%Y%m%d', NULLSTR '')"
            )
        log(
            f"vocab {t:22} {q(f'select count(*) from {t}')[0][0]:>12,} rows {time.time()-t0:5.0f}s",
            report,
        )
    cpt = (vocab_dir / "CONCEPT_CPT4.csv").as_posix()
    n_cpt = q(
        f"""INSERT INTO concept SELECT concept_id::INTEGER, coalesce(nullif(concept_name,''), 'CPT4 ' || concept_code),
        domain_id, vocabulary_id, concept_class_id, nullif(standard_concept,''), concept_code,
        strptime(valid_start_date,'%Y%m%d')::DATE, strptime(valid_end_date,'%Y%m%d')::DATE, nullif(invalid_reason,'')
        FROM read_csv('{cpt}', delim='\t', quote='', header=true, all_varchar=true) c
        WHERE NOT EXISTS (SELECT 1 FROM concept k WHERE k.concept_id = c.concept_id::INTEGER)"""
    )[0][0]
    vocab_version = q(
        "select vocabulary_version from vocabulary where vocabulary_id='None'"
    )[0][0]
    log(
        f"CPT4 placeholder concepts added: {n_cpt:,} (names need cpt.bat + UMLS key)   vocabulary: {vocab_version}",
        report,
    )

    # 2. carry over non-event clinical tables ---------------------------------------------------
    con.execute(f"ATTACH '{cdm_path.as_posix()}' AS src (READ_ONLY)")
    for t in CLINICAL_KEEP:
        con.execute(f"INSERT INTO {t} SELECT * FROM src.{t}")

    # 3. unified event staging ------------------------------------------------------------------
    parts = []
    for t, cols in EV.items():
        sel = [f"'{t}' AS src_table"] + [
            f"{v} AS {k}" for k, v in {**COMMON, **cols}.items()
        ]
        parts.append(f"SELECT {', '.join(sel)} FROM src.{t}")
    con.execute("CREATE TEMP TABLE ev AS " + " UNION ALL BY NAME ".join(parts))
    n_src = dict(q("select src_table, count(*) from ev group by 1"))

    # type rule + condition status
    con.execute(
        f"""CREATE TEMP TABLE type_map AS
        SELECT t.src_table, t.old_type, {TYPE_RULE_SQL} AS new_type,
               CASE WHEN t.src_table='condition_occurrence' THEN
                    CASE WHEN k.concept_name LIKE '%- 1st position' THEN 32902 ELSE 32908 END END AS status,
               k.concept_name AS old_name
        FROM (SELECT DISTINCT src_table, old_type FROM ev) t LEFT JOIN concept k ON k.concept_id = t.old_type"""
    )

    # 4. mapping ------------------------------------------------------------------------------------
    con.execute(
        """CREATE TEMP TABLE maps AS
        SELECT r.concept_id_1 AS src, r.concept_id_2 AS tgt, c.domain_id
        FROM (SELECT DISTINCT source_concept_id AS id FROM ev UNION SELECT DISTINCT old_concept FROM ev) s
        JOIN concept_relationship r ON r.concept_id_1 = s.id AND r.relationship_id='Maps to' AND r.invalid_reason IS NULL
        JOIN concept c ON c.concept_id = r.concept_id_2 AND c.standard_concept='S' AND c.invalid_reason IS NULL"""
    )
    con.execute(
        """CREATE TEMP TABLE ev2 AS SELECT ev.*,
        CASE WHEN EXISTS (SELECT 1 FROM maps m WHERE m.src = ev.source_concept_id) THEN ev.source_concept_id
             WHEN EXISTS (SELECT 1 FROM maps m WHERE m.src = ev.old_concept AND ev.old_concept <> 0) THEN ev.old_concept END AS map_key,
        NOT EXISTS (SELECT 1 FROM maps m WHERE m.src = ev.source_concept_id)
          AND EXISTS (SELECT 1 FROM maps m WHERE m.src = ev.old_concept AND ev.old_concept <> 0) AS fallback
        FROM ev"""
    )
    con.execute("DROP TABLE ev")
    con.execute("ALTER TABLE ev2 RENAME TO ev")
    n_episode = q(
        """select count(*) from ev join maps m on m.src=ev.map_key where m.domain_id not in
        ('Condition','Drug','Procedure','Device','Measurement','Observation')"""
    )[0][0]
    con.execute(
        """DELETE FROM maps WHERE domain_id NOT IN ('Condition','Drug','Procedure','Device','Measurement','Observation')"""
    )
    con.execute(
        """CREATE TEMP TABLE map_value AS
        SELECT r.concept_id_1 AS src, min(r.concept_id_2) AS val FROM concept_relationship r
        WHERE r.relationship_id='Maps to value' AND r.invalid_reason IS NULL
          AND r.concept_id_1 IN (SELECT DISTINCT map_key FROM ev) GROUP BY 1"""
    )
    case_dom = (
        "CASE m.domain_id "
        + " ".join(f"WHEN '{d}' THEN '{t}'" for d, t in DOMAIN_TABLE.items())
        + " END"
    )
    con.execute(
        f"""CREATE TEMP TABLE em AS
        SELECT ev.*, coalesce(m.tgt, 0) AS tgt, coalesce({case_dom}, ev.src_table) AS dst_table,
               tm.new_type, tm.status,
               CASE WHEN m.domain_id IN ('Observation','Measurement') THEN mv.val END AS map_value,
               row_number() OVER (PARTITION BY ev.src_table, ev.orig_id ORDER BY m.tgt) AS rn
        FROM ev LEFT JOIN maps m ON m.src = ev.map_key
        LEFT JOIN map_value mv ON mv.src = ev.map_key
        JOIN type_map tm ON tm.src_table = ev.src_table AND tm.old_type IS NOT DISTINCT FROM ev.old_type"""
    )
    # IDs: keep the original ID for the first target that stays in its own table, new IDs after max otherwise
    con.execute(
        """CREATE TEMP TABLE e AS
        SELECT em.*, CASE WHEN keep THEN orig_id
               ELSE mx.max_id + row_number() OVER (PARTITION BY dst_table, keep ORDER BY src_table, orig_id, tgt) END AS new_id
        FROM (SELECT *, (src_table = dst_table AND rn = 1) AS keep FROM em) em
        JOIN (SELECT src_table AS t, max(orig_id) AS max_id FROM ev GROUP BY 1) mx ON mx.t = em.dst_table"""
    )

    for t, cols in OUT.items():
        exprs = {**{k: k for k in COMMON}, **cols}
        con.execute(
            f"INSERT INTO {t} ({', '.join(exprs)}) SELECT {', '.join(exprs.values())} FROM e WHERE dst_table = '{t}'"
        )

    # 5. in-place remaps -----------------------------------------------------------------------------
    n_cause = q(
        """UPDATE death d SET cause_concept_id = m.tgt FROM maps m
        WHERE m.src = d.cause_source_concept_id AND d.cause_source_concept_id <> 0 AND d.cause_concept_id <> m.tgt"""
    )[0][0]
    n_pos = q(
        """UPDATE care_site c SET place_of_service_concept_id = r.concept_id_2
        FROM concept_relationship r JOIN concept k ON k.concept_id = r.concept_id_2 AND k.standard_concept='S'
        WHERE r.concept_id_1 = c.place_of_service_concept_id AND r.relationship_id='Maps to' AND r.invalid_reason IS NULL
          AND c.place_of_service_concept_id <> r.concept_id_2"""
    )[0][0]
    n_visit = q(
        """UPDATE visit_occurrence v SET visit_concept_id = cs.place_of_service_concept_id
        FROM care_site cs JOIN concept k ON k.concept_id = cs.place_of_service_concept_id AND k.domain_id='Visit' AND k.standard_concept='S'
        WHERE cs.care_site_id = v.care_site_id AND v.visit_concept_id = 0"""
    )[0][0]
    for t, col in [
        ("visit_occurrence", "visit_type_concept_id"),
        ("observation_period", "period_type_concept_id"),
        ("death", "death_type_concept_id"),
    ]:
        con.execute(
            f"""UPDATE {t} x SET {col} = tm.new_type FROM (
            SELECT t.old_type, {TYPE_RULE_SQL} AS new_type FROM (SELECT DISTINCT {col} AS old_type FROM {t}) t
            LEFT JOIN concept k ON k.concept_id = t.old_type) tm WHERE tm.old_type = x.{col}"""
        )
    con.execute(
        """UPDATE cdm_source SET cdm_version_concept_id = 756265, vocabulary_version = ?,
                   source_description = source_description || '; concepts remapped to vocabulary ' || ?""",
        [vocab_version, vocab_version],
    )

    # 6. rebuild eras --------------------------------------------------------------------------------
    con.execute(
        """INSERT INTO condition_era
        WITH c AS (SELECT person_id, condition_concept_id cid, condition_start_date s, coalesce(condition_end_date, condition_start_date) e
                   FROM condition_occurrence WHERE condition_concept_id <> 0),
        o AS (SELECT *, max(e) OVER (PARTITION BY person_id, cid ORDER BY s, e ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) pm FROM c),
        g AS (SELECT *, sum(CASE WHEN pm IS NULL OR s > pm + 30 THEN 1 ELSE 0 END)
                        OVER (PARTITION BY person_id, cid ORDER BY s, e ROWS UNBOUNDED PRECEDING) grp FROM o)
        SELECT row_number() OVER (ORDER BY person_id, cid, min(s)), person_id, cid, min(s), max(e), count(*)
        FROM g GROUP BY person_id, cid, grp"""
    )
    con.execute(
        """INSERT INTO drug_era
        WITH ing AS (SELECT ca.descendant_concept_id did, ca.ancestor_concept_id iid FROM concept_ancestor ca
                     JOIN concept a ON a.concept_id = ca.ancestor_concept_id AND a.concept_class_id='Ingredient'
                      AND a.vocabulary_id IN ('RxNorm','RxNorm Extension') AND a.standard_concept='S'
                     WHERE ca.descendant_concept_id IN (SELECT DISTINCT drug_concept_id FROM drug_exposure)),
        d AS (SELECT x.person_id, ing.iid, x.drug_exposure_start_date s, greatest(x.drug_exposure_end_date, x.drug_exposure_start_date) e
              FROM drug_exposure x JOIN ing ON ing.did = x.drug_concept_id),
        o AS (SELECT *, max(e) OVER (PARTITION BY person_id, iid ORDER BY s, e ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) pm FROM d),
        g AS (SELECT *, sum(CASE WHEN pm IS NULL OR s > pm + 30 THEN 1 ELSE 0 END)
                        OVER (PARTITION BY person_id, iid ORDER BY s, e ROWS UNBOUNDED PRECEDING) grp FROM o)
        SELECT row_number() OVER (ORDER BY person_id, iid, min(s)), person_id, iid, min(s), max(e), count(*),
               greatest(0, (max(e) - min(s)) - sum(e - s))
        FROM g GROUP BY person_id, iid, grp"""
    )

    # 7. report + validation --------------------------------------------------------------------------
    report += ["", "Row movement (source table -> destination table: rows)"]
    for r in q(
        "select src_table, dst_table, count(*) from e group by all order by 1, 3 desc"
    ):
        report.append(f"  {r[0]:22} -> {r[1]:22} {r[2]:>8,}")
    report += [
        "",
        "Per source table: rows in / out / unmapped (concept 0) / one-to-many extra rows / concept changed /",
        "  fallback (source code has no mapping in this vocabulary bundle -> previous concept, updated to current)",
    ]
    for r in q(
        """select src_table, count(distinct orig_id), count(*), count(*) filter (where tgt=0),
                  count(*) - count(distinct orig_id), count(*) filter (where tgt <> old_concept),
                  count(distinct orig_id) filter (where fallback) from e group by 1 order by 1"""
    ):
        report.append(
            f"  {r[0]:22} in={r[1]:>7,} out={r[2]:>7,} unmapped={r[3]:>6,} extra={r[4]:>6,} changed={r[5]:>7,} fallback={r[6]:>5,}"
        )
    report.append("  Fallback rows by source code (top 10):")
    for r in q(
        """select src_table, source_value, count(distinct orig_id) from e where fallback group by all order by 3 desc limit 10"""
    ):
        report.append(f"    {r[0]:22} {r[1]:>12} {r[2]:>5}")
    report.append(
        f"  Episode-domain targets dropped (source also/only maps elsewhere or to 0): {n_episode}"
    )
    report += ["", "Type concepts: old -> new (status for conditions)"]
    for r in q(
        """select tm.src_table, tm.old_type, tm.old_name, tm.new_type, k.concept_name, tm.status from type_map tm
                  left join concept k on k.concept_id = tm.new_type order by 1, 2"""
    ):
        report.append(
            f"  {r[0]:22} {r[1]} '{r[2]}' -> {r[3]} '{r[4]}'"
            + (f" status={r[5]}" if r[5] else "")
        )
    report += [
        "",
        f"death.cause_concept_id remapped: {n_cause}   care_site place_of_service remapped: {n_pos}   "
        f"visit_concept_id filled from care-site place of service: {n_visit}",
    ]

    report += ["", "Validation"]
    ok = True

    def check(label, bad):
        nonlocal ok
        ok &= bad == 0
        report.append(
            f"  {'OK ' if bad == 0 else 'FAIL'} {label}"
            + ("" if bad == 0 else f": {bad:,}")
        )

    total_out = sum(q(f"select count(*) from {t}")[0][0] for t in EVENT_TABLES)
    check(
        "every non-zero concept is a current Maps-to target of its source (or of the previous concept for fallback rows)",
        q(
            """select count(*) from e where tgt <> 0 and not exists (select 1 from concept_relationship r where r.concept_id_1 = e.map_key
               and r.concept_id_2 = e.tgt and r.relationship_id='Maps to' and r.invalid_reason is null)"""
        )[0][0],
    )
    check(
        "every staged row written to exactly one table",
        q("select count(*) from e")[0][0] - total_out,
    )
    check(
        "every source row produced >= 1 output row",
        sum(n_src.values())
        - q("select count(distinct (src_table, orig_id)) from e")[0][0],
    )
    for t in EVENT_TABLES:
        pk = OUT[t] and list(OUT[t])[0]
        check(
            f"{t}.{pk} unique",
            q(f"select count(*) - count(distinct {pk}) from {t}")[0][0],
        )
        cc = [
            k
            for k in OUT[t]
            if k.endswith("_concept_id") and not k.endswith("source_concept_id")
        ][0]
        check(
            f"{t}.{cc} standard or 0",
            q(
                f"""select count(*) from {t} x left join concept k on k.concept_id=x.{cc}
               where x.{cc} <> 0 and (k.standard_concept is distinct from 'S' or k.invalid_reason is not null)"""
            )[0][0],
        )
        dom = [d for d, tt in DOMAIN_TABLE.items() if tt == t][0]
        check(
            f"{t}.{cc} domain = {dom}",
            q(
                f"""select count(*) from {t} x join concept k on k.concept_id=x.{cc}
               where x.{cc} <> 0 and k.domain_id <> '{dom}'"""
            )[0][0],
        )
        tc = [k for k in OUT[t] if k.endswith("type_concept_id")][0]
        check(
            f"{t}.{tc} is a standard Type Concept",
            q(
                f"""select count(*) from {t} x left join concept k on k.concept_id=x.{tc}
               where k.vocabulary_id is distinct from 'Type Concept' or k.standard_concept is distinct from 'S'"""
            )[0][0],
        )
        check(
            f"{t}: person_id exists in person",
            q(
                f"select count(*) from {t} x where not exists (select 1 from person p where p.person_id=x.person_id)"
            )[0][0],
        )
    for t, s, en in [
        ("drug_exposure", "drug_exposure_start_date", "drug_exposure_end_date"),
        ("condition_occurrence", "condition_start_date", "condition_end_date"),
        ("condition_era", "condition_era_start_date", "condition_era_end_date"),
        ("drug_era", "drug_era_start_date", "drug_era_end_date"),
    ]:
        check(
            f"{t}: end >= start", q(f"select count(*) from {t} where {en} < {s}")[0][0]
        )
    for t in ["visit_occurrence", "observation_period", "death"]:
        col = {
            "visit_occurrence": "visit_type_concept_id",
            "observation_period": "period_type_concept_id",
            "death": "death_type_concept_id",
        }[t]
        check(
            f"{t}.{col} is a standard Type Concept",
            q(
                f"""select count(*) from {t} x left join concept k on k.concept_id=x.{col}
               where k.standard_concept is distinct from 'S'"""
            )[0][0],
        )
    report.append("")
    for t in EVENT_TABLES + ["condition_era", "drug_era", "visit_occurrence"]:
        report.append(f"  rows {t:22} {q(f'select count(*) from {t}')[0][0]:>9,}")
    report += ["", "RESULT: " + ("PASS" if ok else "FAIL")]

    # 8. export --------------------------------------------------------------------------------------
    for t in EVENT_TABLES + CLINICAL_KEEP + ["condition_era", "drug_era"]:
        con.execute(
            f"COPY {t} TO '{(tmp / (t + '.csv.gz')).as_posix()}' "
            "(HEADER, DATEFORMAT '%Y-%m-%d', TIMESTAMPFORMAT '%Y-%m-%d %H:%M:%S')"
        )
    con.execute("CHECKPOINT")
    con.close()
    (tmp / "remap_report.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
    for f in sorted(tmp.glob("*.csv.gz")) + [tmp / "remap_report.txt", db]:
        shutil.copyfile(f, out_dir / f.name)
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n".join(report[report.index("Validation") :]), flush=True)


if __name__ == "__main__":
    main()
