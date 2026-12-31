# gclid tracking — controlled replication of the YT-AdTrack method

Yavuz Selim Işık (2311051062) — Data Privacy, Individual Project

Study reproduction for: H. Dao, A. Shinde, S. Athar, D. Gosain, *Clicking into Exposure: Uncovering
Privacy Risks of Google Click Identifier in YouTube Ads*, PoPETs 2026(2), 92–107,
doi:10.56553/popets-2026-0038.

The paper's crawler (YT-AdTrack) is not public, and the paper's raw data (67.5 GB, about 150 GB extracted)
does not fit on a student laptop. Clicking real YouTube ads would also bill advertisers and could count
as click fraud. This package therefore:

1. **Re-implements the measurement workflow** (§4.1–4.3 and Appendix B of the paper) against a
   **local, fully synthetic testbed** that emulates the ad-click → redirector → advertiser →
   third-party flow (`testbed/`, `crawler/`, `analysis/`).
2. Adds a **server-side ground truth**, which lets us measure the detector's precision and recall.
   The paper had no ground truth.
3. Runs four campaigns: banner *accept* (the paper's baseline), *reject* (the paper's rejection run), and
   both of those again with a Brave-style click-ID stripping extension.
4. `artifact/` contains the scripts used to check the authors' published `analysis.tar.gz`
   (see `artifact/README.md`).

No real ad network, website or user is contacted. All `*.test` hosts resolve to 127.0.0.1.

## Layout

```
config/advertisers.json      synthetic advertiser, vendor and redirector profiles (the experiment design)
testbed/server.py            HTTPS server for every *.test host + ground-truth log (logs/ground_truth.jsonl)
crawler/crawl.py             Playwright crawler: banner action, ad detection (the paper's CSS selectors), click,
                             landing banner action, reload, capture of requests/responses/cookies/storage
crawler/strip_extension/     MV3 extension (declarativeNetRequest queryTransform) that strips gclid/fbclid/msclkid
analysis/analyze.py          redirect chains, gclid exposure vectors, App. B UID heuristics, paper-style
                             tables, detector-vs-ground-truth scoring
analysis/plots.py            report figure
results/                     summary.json, detector_vs_ground_truth.json, uid_heuristics.json,
                             per_interaction.csv, fig_testbed_campaigns.png, raw/*.jsonl
certs/                       self-signed certificate for the testbed (testbed only)
```

## Requirements

* Python 3.11+ (tested with 3.13), `pip install -r requirements.txt`
* `python -m playwright install chromium`. The full Chromium build is needed because the headless
  shell cannot load extensions.
* Optional: regenerate the certificate with
  `openssl req -x509 -newkey rsa:2048 -nodes -keyout certs/key.pem -out certs/cert.pem -days 365 -subj "/CN=testbed.test" -addext "subjectAltName=DNS:*.test"`

## Running

Linux/macOS:
```bash
./run_crawls.sh                 # starts the server, runs baseline, rejection, strip, reject_strip
python analysis/analyze.py
python analysis/plots.py
```
Windows (PowerShell):
```powershell
Start-Process python -ArgumentList "testbed/server.py" ; Start-Sleep 2
foreach ($r in "baseline","rejection","strip","reject_strip") { python crawler/crawl.py --run $r }
python analysis/analyze.py ; python analysis/plots.py
```
If an HTTP(S) proxy is configured in the environment, unset it for the crawl. The crawler also passes
`--no-proxy-server` to Chromium. A full run (4 × 60 interactions) takes about 15 minutes.

## Deviations from the paper (by design)

| Paper | Here | Why |
|---|---|---|
| Real YouTube, 430 trending videos, 5 repetitions | 12 synthetic videos/advertisers, 5 repetitions | ethics (no billed clicks), ground truth, laptop budget |
| Selenium-Wire 5.1.0 + mitmproxy 11.0.2 | Playwright network events (all headers incl. Referer, Location, Set-Cookie) | equivalent capture; no TLS interception needed on our own server |
| BannerClick | text-matching clicker on consent containers | the testbed CMP is known |
| `googleadservices.com` selector | `adservices.test` | testbed host |
| Chrome, Edge, Firefox | Chromium 158 only (`--browser firefox` is supported if installed) | Firefox/Edge builds not available in the build environment |
| no ground truth | server logs every gclid it receives (raw, URL-encoded, base64) | allows precision/recall |

The advertiser profiles are **designed scenarios**. Their proportions say nothing about the real
ad ecosystem. Results from the testbed validate the *measurement method* and the *mechanisms*
(consent gating, referrer policy, parameter stripping). They are not prevalence estimates.
