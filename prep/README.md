# Preparing the SynPUF data

The pipeline reads one folder of OMOP files (`SOURCE_DIR`). The default,
`data_1000\2023-2025_omop54_remapped`, is the public CMS SynPUF sample after
three changes made by the scripts in this folder:

| Step | Script | Output folder | What it does |
|---|---|---|---|
| 0 | you | `data_SIZE\2008-2010` | The download as it came |
| 1 | `roll_dates.py` | `data_SIZE\2023-2025` | Moves every patient date forward 15 years (2008-2010 becomes 2023-2025). Year of birth moves too, so ages don't change. Vocabulary tables are copied unchanged. |
| 2 | `upgrade_to_cdm54.py` | `data_SIZE\2023-2025_omop54` | Upgrades the old OMOP layout to OMOP CDM v5.4 (column names, ISO dates, new v5.4 columns) and checks the result. |
| 3 | `remap_vocab.py` | `data_SIZE\2023-2025_omop54_remapped` | Maps every code to the current OHDSI standard concepts from an Athena vocabulary download, rebuilds condition and drug eras, and writes `remap_report.txt`. |

`SIZE` is `1000` or `100000`. No step changes its input, so you can rerun any of
them.

## Run it

1. Download SynPUF in OMOP format (AWS bucket `synpuf-omop`, region `us-east-1`,
   no account needed) and put the files in `data_1000\2008-2010` (or
   `data_100000\2008-2010`).
2. Download a vocabulary from [Athena](https://athena.ohdsi.org) (free account;
   the default selection is enough) and unzip it into `data_1000\`. It makes a
   folder named `vocabulary_download_v5_...`. One download serves both sizes.
3. Double-click `prep\PREPARE.BAT` for 1,000 patients, or run
   `prep\PREPARE.BAT 100000` (or `data_100000.bat`) for 100,000.
4. For 100,000 patients, add to `.env`:
   `SOURCE_DIR=C:\Medicare-Mortality-Risk-streamlined-project\data_100000\2023-2025_omop54_remapped`.
   Then run **Update** in the app.

Time on a laptop for 1,000 patients: about 10 s for step 1, 30 s for step 2, and
several minutes for step 3 (most of it loading the 10-million-concept
vocabulary). Step 3 needs about 6 GB of free disk space for the vocabulary.

Optional: CPT-4 procedure names are not in the Athena download for licensing
reasons. `data_1000\update_vocabulary.bat` adds them with your UMLS API key and
reruns step 3.

## Why point SOURCE_DIR at one folder

Bronze reads the folder you give it and the folders inside it, and combines
tables of the same name. `data_1000` itself holds every version above, so
pointing at it would load the same patients four times. Bronze stops with an
error naming the folders if that happens.

## The scripts on their own

```
python prep\roll_dates.py <input_dir> <output_dir> [years]      # or <input_dir> --check
python prep\upgrade_to_cdm54.py <input_dir> <output_dir>
python prep\remap_vocab.py <cdm.duckdb> <athena_vocab_dir> <output_dir>
```

Each file's opening comment explains its rules in detail. `_cdm54_spec\` holds
the official OMOP CDM v5.4 DDL and field list from the OHDSI CommonDataModel
repository (Apache 2.0); the upgrade downloads them again if they are missing.

Do not commit the Athena vocabulary: its licence terms vary by vocabulary.
