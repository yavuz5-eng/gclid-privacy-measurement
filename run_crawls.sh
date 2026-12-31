#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
rm -f logs/ground_truth.jsonl
python3 testbed/server.py --port 8443 > logs/server.out 2>&1 &
SRV=$!
trap "kill $SRV" EXIT
sleep 2
for RUN in baseline rejection strip reject_strip; do
  python3 crawler/crawl.py --run $RUN --port 8443
done
