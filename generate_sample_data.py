
# generate_sample_data.py
import gzip
import os
import config


def generate_sample_csvs():
    print("Generating synthetic sample dataset...")
    os.makedirs(config.DATA_DIR, exist_ok=True)

    op_data = (
        "person_id,observation_period_start_date,"
        "observation_period_end_date\n"
        "101,2023-01-01,2023-12-31\n"
        " ,2023-01-01,2023-06-30\n"
        "103,2023-01-01,2023-11-30\n"
    )
    with gzip.open(
        os.path.join(config.DATA_DIR, "observation_period.csv.gz"), "wt"
    ) as f:
        f.write(op_data)

    vo_data = (
        "visit_occurrence_id,person_id,care_site_id\n"
        "1,101,501\n"
        "2, ,502\n"
        "3,103,503\n"
    )
    with gzip.open(os.path.join(config.DATA_DIR, "visit_occurrence.csv.gz"), "wt") as f:
        f.write(vo_data)

    death_data = "person_id,death_date\n103,2023-10-15\n"
    with gzip.open(os.path.join(config.DATA_DIR, "death.csv.gz"), "wt") as f:
        f.write(death_data)

    print(f"Sample compressed datasets successfully created in {config.DATA_DIR}")


if __name__ == "__main__":
    generate_sample_csvs()


