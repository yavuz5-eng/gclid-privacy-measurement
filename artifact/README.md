# Checking the authors' artifact

`check_artifact.py` streams `analysis.tar.gz` (doi:10.17617/3.H5T0W4) once, writes a member listing,
extracts only code and small result files (≤50 MB each), and compares every `statistics_table.json`
with the numbers printed in the paper (Tables 1, 4, 5, 6).

    python artifact/check_artifact.py path/to/analysis.tar.gz artifact_out

The full pipeline (`analysis/main.py --value 1..10`) additionally needs `raw_data.tar.gz`
(67.5 GB, ~150 GB extracted). That was not feasible here.
