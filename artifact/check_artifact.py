"""Inspect the authors' analysis.tar.gz (doi:10.17617/3.H5T0W4) without extracting all 5 GB:
  1. list every member (name, size) -> artifact_listing.tsv
  2. extract only small text artefacts (code, notebooks, results tables) -> extracted/
  3. compare every statistics_table.json with the numbers printed in the paper (Tables 1, 4, 5, 6)
Usage: python check_artifact.py path/to/analysis.tar.gz [outdir]
"""
import json, os, re, sys, tarfile

PAPER = {  # values transcribed from the PDF: interactions, advertisers, url_paths, interactions>=1path, stored_cookie
    "chrome_accept_stateless_germany":      (568, 76, 589, 568, 64),     # Table 1
    "chrome_reject_stateless_germany":      (947, 74, 1019, 947, 41),    # Table 4
    "edge_accept_stateless_germany":        (1025, 157, 873, 1025, 120), # Table 5
    "firefox_accept_stateless_germany":     (1101, 180, 1138, 1101, 143),
    "chrome_accept_stateful_gmail_germany": (238, 120, 257, 238, 87),    # Table 6
    "chrome_accept_stateful_australia":     (1010, 479, 867, 1010, 413),
    "chrome_accept_stateful_india":         (235, 117, 249, 235, 96),
    "chrome_accept_stateful_brazil":        (314, 168, 330, 314, 135),
    "chrome_accept_stateful_us_ca":         (552, 295, 589, 552, 256),
    "chrome_accept_stateful_us_ny":         (1168, 286, 583, 1168, 253),
}
LABELS = ["ad_interactions", "unique_advertisers", "unique_url_paths_gclid", "interactions_>=1_path", "advertisers_cookie"]
KEEP = re.compile(r"\.(py|ipynb|md|txt|json|csv|cfg|toml|yml|yaml|sh)$", re.I)
MAX_BYTES = 50 * 1024 * 1024


def numbers(obj):
    if isinstance(obj, bool):
        return []
    if isinstance(obj, (int, float)):
        return [obj]
    if isinstance(obj, dict):
        return [n for v in obj.values() for n in numbers(v)]
    if isinstance(obj, list):
        return [n for v in obj for n in numbers(v)]
    if isinstance(obj, str):
        return [int(x) for x in re.findall(r"\b\d+\b", obj)]
    return []


def main():
    tar_path = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else "artifact_out"
    os.makedirs(os.path.join(out, "extracted"), exist_ok=True)
    listing = []
    with tarfile.open(tar_path, "r:gz") as tf, open(os.path.join(out, "artifact_listing.tsv"), "w", encoding="utf-8") as lf:
        for m in tf:  # streaming: one pass over the archive
            lf.write(f"{m.size}\t{m.name}\n")
            listing.append((m.name, m.size))
            if m.isfile() and m.size <= MAX_BYTES and KEEP.search(m.name):
                safe = os.path.normpath(m.name).lstrip(os.sep)
                if safe.startswith(".."):
                    continue
                dst = os.path.join(out, "extracted", safe)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with tf.extractfile(m) as src, open(dst, "wb") as d:
                    d.write(src.read())
    print(f"{len(listing)} members, {sum(s for _, s in listing)/1e9:.2f} GB uncompressed")
    report = {}
    for root, _, files in os.walk(os.path.join(out, "extracted")):
        for f in files:
            if f == "statistics_table.json":
                cfg = os.path.basename(root)
                try:
                    data = json.load(open(os.path.join(root, f), encoding="utf-8"))
                except Exception as e:
                    report[cfg] = {"error": repr(e)}
                    continue
                nums = set(numbers(data))
                exp = PAPER.get(cfg)
                report[cfg] = {"artifact": data,
                               "paper": dict(zip(LABELS, exp)) if exp else None,
                               "paper_value_found_in_artifact": {l: (v in nums) for l, v in zip(LABELS, exp)} if exp else None}
    json.dump(report, open(os.path.join(out, "paper_vs_artifact.json"), "w"), indent=2)
    for cfg, r in sorted(report.items()):
        print(cfg, r.get("paper_value_found_in_artifact") or r.get("error"))


if __name__ == "__main__":
    main()
