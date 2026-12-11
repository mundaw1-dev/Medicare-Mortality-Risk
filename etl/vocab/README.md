# Mapping tables

Small local lookups from the hospital's own codes and spellings to OMOP standard
concepts. A real ETL takes the concept IDs from the OHDSI vocabularies
(download from https://athena.ohdsi.org) and maps ICD-10, OPCS-4 and dm+d codes
through `CONCEPT_RELATIONSHIP` ("Maps to"). These files hold just what the made-up
export needs.

**The concept IDs here are for illustration. Check each one in Athena before
using this on real data.** Gender (8507, 8532) and visit (9201, 9202, 9203)
concepts are the ones the rest of this project relies on.
