"""Client-side analysis of the testbed crawls, following Dao et al. (PoPETs 2026):
  §4.3  redirect-chain reconstruction (3xx + Location), gclid extraction, three exposure vectors
        (Referer header, third-party URL, third-party cookie), first-party persistence;
  App. B  UID-candidate filtering heuristics (uniqueness, length>=8, not timestamp/URL/word,
        drop utm_*), plus an optional cross-domain criterion;
  §5    paper-style summaries (Table 1/3/4, Table 2 domain paths, Fig. 4 expiry bins,
        Fig. 5 receivers, Fig. 6 per-video counts).
The detector output is then scored against the server-side ground truth in logs/ground_truth.jsonl,
which the client-side pipeline never reads while detecting.
"""
import base64, collections, csv, json, os, re, statistics
from urllib.parse import urlparse, parse_qsl, unquote, urljoin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "results", "raw")
OUT = os.path.join(ROOT, "results")
CFG = json.load(open(os.path.join(ROOT, "config", "advertisers.json"), encoding="utf-8"))
OWNER = {v["host"]: v["owner"] for v in CFG["vendors"].values()}
OWNER.update({"dclick.test": "GoogleSim", "adserver-x.test": "AdServerXSim"})
RUNS = ["baseline", "rejection", "strip", "reject_strip"]
REDIRECT_CODES = {301, 302, 307, 308}


def reg_domain(host):
    parts = (host or "").split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def host(url):
    return urlparse(url).hostname or ""


def hdr(resp, name):
    if not resp:
        return None
    for h in resp["headers"]:
        if h["name"].lower() == name:
            return h["value"]
    return None


def all_hdrs(resp, name):
    return [h["value"] for h in (resp or {}).get("headers", []) if h["name"].lower() == name]


def nested_params(url, depth=0):
    """Query parameters of a URL, recursing into parameters whose value is itself a URL."""
    out = []
    for k, v in parse_qsl(urlparse(url).query, keep_blank_values=True):
        out.append((k, v))
        if depth < 3 and v.startswith("http"):
            out.extend(nested_params(v, depth + 1))
    return out


def contains(text, g):
    if not text or not g:
        return False
    return g in text or g in unquote(text) or g in unquote(unquote(text))


# ---------------------------------------------------------------- chain reconstruction (§4.3)
def build_chains(rec):
    """Return the list of top-level navigation chains in the landing tab.
    A hop is accepted only if the response carries a redirect status AND a Location header."""
    nav = [r for r in rec["requests"] if r["nav"] and r["type"] == "document"]
    redirect_of = {}
    for r in nav:
        st = r["response"]["status"] if r["response"] else None
        loc = hdr(r["response"], "location")
        if st in REDIRECT_CODES and loc:
            internal = hdr(r["response"], "non-authoritative-reason") is not None
            redirect_of.setdefault(r["url"], (urljoin(r["url"], loc), st, internal))
    targets = {v[0] for v in redirect_of.values()}
    starts = [r["url"] for r in nav if host(r["url"]) != "video.test" and r["url"] not in targets]
    chains, seen = [], set()
    for s in starts:
        if s in seen:
            continue
        seen.add(s)
        chain, hops, u = [s], [], s
        while u in redirect_of and len(chain) < 10:
            nxt, st, internal = redirect_of[u]
            hops.append({"from": u, "to": nxt, "status": st, "internal": internal})
            chain.append(nxt)
            u = nxt
        chains.append({"urls": chain, "hops": hops})
    return chains


def gclid_of(rec, chains):
    """The click identifier as handed out by the first redirector (Location of the ad-click hop)."""
    for c in chains:
        for u in c["urls"]:
            for k, v in nested_params(u):
                if k == "gclid" and v:
                    return v
    return None


# ---------------------------------------------------------------- UID heuristics (App. B)
TS_RE = re.compile(r"^\d{10}(\d{3})?$")
WORD_RE = re.compile(r"^[A-Za-z]+([_\- ][A-Za-z]+)*$")
try:  # the authors' artifact uses (py)enchant dictionaries for the "plain-text word" test
    import enchant
    _DICTS = [enchant.Dict(l) for l in ("en_US", "de_DE") if enchant.dict_exists(l)]
except Exception:
    _DICTS = []


def is_word(val):
    """Plain-text word: every separator-delimited part is a dictionary word (or, without a
    dictionary, the cruder letters-only regex, which misclassifies digit-free random tokens)."""
    if not WORD_RE.match(val):
        return False
    if not _DICTS:
        return True
    parts = [x for x in re.split(r"[_\- ]", val) if x]
    return all(any(d.check(x) or d.check(x.lower()) for d in _DICTS) for x in parts)


def tokens(rec):
    """(source, key, value) tokens: query params of all request URLs (nested), cookie values and
    localStorage values, split on common delimiters as in prior UID-smuggling work."""
    out = []
    for r in rec["requests"]:
        for k, v in nested_params(r["url"]):
            if not v.startswith("http"):
                out.append(("query", k, v, reg_domain(host(r["url"]))))
    for c in rec.get("cookies", []):
        for part in re.split(r"[.|:,;&=]", c["value"]):
            out.append(("cookie", c["name"], part, reg_domain(c["domain"].lstrip("."))))
    for k, v in (rec.get("local_storage") or {}).items():
        try:
            j = json.loads(v)
            vals = [str(x) for x in j.values()] if isinstance(j, dict) else [str(j)]
        except Exception:
            vals = [v]
        for x in vals:
            out.append(("localStorage", k, x, "landing"))
    return out


def passes_basic(key, val):
    if key.lower().startswith("utm_"):
        return False, "utm"
    if len(val) < 8:
        return False, "short"
    if TS_RE.match(val):
        return False, "timestamp"
    if val.startswith("http") or "://" in val:
        return False, "url"
    if is_word(val):
        return False, "word"
    return True, "ok"


def uid_candidates(recs):
    occ = collections.defaultdict(set)  # value -> set(interaction idx)
    toks = []
    for i, rec in enumerate(recs):
        for t in tokens(rec):
            toks.append((i,) + t)
            occ[t[2]].add(i)
    reasons = collections.Counter()
    basic = collections.defaultdict(lambda: {"interactions": set(), "domains": collections.defaultdict(set)})
    for i, src, key, val, dom in toks:
        if len(occ[val]) > 1:
            reasons["not_unique"] += 1
            continue
        ok, why = passes_basic(key, val)
        if not ok:
            reasons[why] += 1
            continue
        b = basic[(src, key)]
        b["interactions"].add(i)
        b["domains"][(i, val)].add(dom)
    rows = []
    for (src, key), b in sorted(basic.items()):
        cross = sum(1 for doms in b["domains"].values() if len(doms) >= 2)
        rows.append({"source": src, "key": key, "interactions": len(b["interactions"]),
                     "values_seen_on_>=2_domains": cross})
    # value-level cross-domain view: which values appear in >=2 registrable domains
    val_domains = collections.defaultdict(set)
    for i, src, key, val, dom in toks:
        if len(occ[val]) == 1 and passes_basic(key, val)[0]:
            val_domains[val].add(dom)
    cross_vals = {v for v, d in val_domains.items() if len(d) >= 2}
    cross_keys = collections.Counter()
    for i, src, key, val, dom in toks:
        if val in cross_vals and src == "query":
            cross_keys[key] += 1
    return rows, dict(reasons), dict(cross_keys)


# ---------------------------------------------------------------- exposure detection (§4.3, §5.1.3)
def analyse_interaction(rec):
    chains = build_chains(rec)
    g = gclid_of(rec, chains)
    landing = rec.get("landing_url") or ""
    adv_dom = reg_domain(host(landing))
    res = {"run": rec["run"], "rep": rec["rep"], "vid": rec["vid"], "adv": adv_dom.split(".")[0],
           "gclid": g, "chains": chains}
    # URL paths w/ gclid: chains in which any URL carries the identifier (raw or nested)
    # URLs that actually left the browser: drop the source URL of browser-internal redirects
    # (e.g. an extension rewriting the navigation; Chrome marks them Non-Authoritative-Reason)
    for c in chains:
        internal_src = {h["from"] for h in c["hops"] if h["internal"]}
        c["sent_urls"] = [u for u in c["urls"] if u not in internal_src]
    res["paths_with_gclid"] = [c for c in chains if any(contains(u, g) for u in c["sent_urls"])]
    res["paths_with_gclid_incl_location_only"] = [c for c in chains if any(contains(u, g) for u in c["urls"])]
    first = chains[0] if chains else {"urls": [], "sent_urls": []}
    res["domain_path"] = " -> ".join(h if reg_domain(h) != adv_dom else "Advertiser"
                                    for h in [host(u) for u in first["sent_urls"]])
    # did the landing document that actually loaded carry the gclid?
    res["landing_has_gclid"] = contains(landing, g)
    path_hosts = {host(u) for c in chains for u in c["urls"]}
    leaks = collections.defaultdict(set)  # receiver host -> channels
    for r in rec["requests"]:
        if r["nav"]:
            continue
        h = host(r["url"])
        if reg_domain(h) == adv_dom:
            continue
        if contains(r["url"], g):
            leaks[h].add("url")
        if contains(r["headers"].get("referer", ""), g):
            leaks[h].add("referer")
    fp_cookie, ls = None, False
    google_cookie = False
    for c in rec.get("cookies", []):
        d = c["domain"].lstrip(".")
        if not contains(c["value"], g):
            continue
        if reg_domain(d) == adv_dom:
            days = round((c["expires"] - rec_time(c)) / 86400) if c.get("expires", -1) > 0 else 0
            fp_cookie = max(fp_cookie or 0, days)
        else:
            leaks[d].add("cookie")
            if d == "adservices.test":
                google_cookie = True
    for v in (rec.get("local_storage") or {}).values():
        if contains(v, g):
            ls = True
    res["leaks"] = {h: sorted(c) for h, c in leaks.items()}
    res["fp_cookie_days"] = fp_cookie
    res["fp_localstorage"] = ls
    res["google_cookie"] = google_cookie
    res["n_third_parties"] = len(leaks)
    return res


def rec_time(c):
    # crawl time is not stored per cookie; the gclid cookie embeds its creation time (GCL.<ts>.<id>)
    m = re.search(r"\.(\d{10})\.", c["value"])
    return int(m.group(1)) if m else 0


def expiry_bin(d):
    if d is None:
        return None
    if d <= 1:
        return "[0-1]"
    if d <= 10:
        return "(1-10]"
    if d < 90:
        return "(10-90)"
    if d < 365:
        return "[90-365)"
    return ">=365"


# ---------------------------------------------------------------- ground truth scoring
def load_ground_truth():
    gt = collections.defaultdict(lambda: collections.defaultdict(set))
    issued = {}
    p = os.path.join(ROOT, "logs", "ground_truth.jsonl")
    for line in open(p, encoding="utf-8"):
        e = json.loads(line)
        if e.get("event") == "issue":
            issued[e["gclid"]] = e
            continue
        ch = {"url": "url", "referer": "referer", "set_cookie": "cookie", "cookie_sent": "cookie_sent"}[e["channel"]]
        if ch == "url" and e.get("encoding") == "base64":
            ch = "url_b64"
        gt[e["gclid"]][e["host"]].add(ch)
    return gt, issued


def score(results, gt):
    """Compare client-side leak detection with what the servers actually received.
    Unit = (interaction, receiver host, channel). Hosts on the navigation path and the advertiser
    itself are excluded, as in the paper's third-party analysis."""
    tally = collections.defaultdict(lambda: collections.Counter())
    misses = collections.Counter()
    for r in results:
        g = r["gclid"]
        if not g:
            continue
        path_hosts = {host(u) for c in r["chains"] for u in c["urls"]}
        adv = r["adv"] + ".test"
        truth = set()
        for h, chs in gt.get(g, {}).items():
            if h in path_hosts and h != "adservices.test" or h == adv:
                continue
            for ch in chs:
                if ch == "cookie_sent":
                    continue
                truth.add((h, ch))
        det = {(h, ch) for h, chs in r["leaks"].items() for ch in chs}
        for ch in ["url", "referer", "cookie", "url_b64"]:
            t = {x for x in truth if x[1] == ch}
            d = {x for x in det if x[1] == ch}
            if ch == "url":
                # the client-side detector has no notion of encoding; a b64 leak can only be a miss
                pass
            tally[ch]["TP"] += len(t & d)
            tally[ch]["FN"] += len(t - d)
            tally[ch]["FP"] += len(d - t)
            for x in t - d:
                misses[(x[0], ch)] += 1
    out = {}
    for ch, c in tally.items():
        tp, fp, fn = c["TP"], c["FP"], c["FN"]
        out[ch] = {"TP": tp, "FP": fp, "FN": fn,
                   "precision": round(tp / (tp + fp), 3) if tp + fp else None,
                   "recall": round(tp / (tp + fn), 3) if tp + fn else None}
    return out, {f"{h}|{ch}": n for (h, ch), n in misses.items()}


# ---------------------------------------------------------------- main
def summarise(run, recs, results):
    ok = [r for r in results]
    n_vid = len(CFG["advertisers"]) * CFG["videos_per_advertiser"]
    advs = {r["adv"] for r in ok}
    paths = [p for r in ok for p in r["paths_with_gclid"]]
    fp_adv = {r["adv"]: max(x["fp_cookie_days"] for x in ok if x["adv"] == r["adv"] and x["fp_cookie_days"] is not None)
              for r in ok if r["fp_cookie_days"] is not None}
    bins = collections.Counter(expiry_bin(d) for d in fp_adv.values())
    dom_paths = collections.Counter(r["domain_path"] for r in ok if r["paths_with_gclid"])
    chan_adv, chan_recv = collections.defaultdict(set), collections.defaultdict(set)
    all_recv, recv_adv = set(), collections.defaultdict(set)
    for r in ok:
        for h, chs in r["leaks"].items():
            all_recv.add(h)
            recv_adv[h].add(r["adv"])
            for ch in chs:
                chan_adv[ch].add(r["adv"])
                chan_recv[ch].add(h)
    owner_adv = collections.defaultdict(set)
    for h, a in recv_adv.items():
        owner_adv[OWNER.get(h, h)] |= a
    per_video = collections.defaultdict(lambda: {"ads": 0, "paths": 0, "tp": 0})
    for r in ok:
        v = per_video[r["vid"]]
        v["ads"] += 1
        v["paths"] += len(r["paths_with_gclid"])
        v["tp"] += r["n_third_parties"]
    pv = list(per_video.values())
    return {
        "run": run,
        "table1": {
            "total_video_visits": f"{n_vid} x {CFG['repetitions']}",
            "ad_interactions_with_landing": len(ok),
            "failed_attempts": len(recs) - len(ok),
            "unique_advertisers": len(advs),
            "url_paths_with_gclid": len(paths),
            "url_paths_where_gclid_only_in_a_Location_header": sum(len(r["paths_with_gclid_incl_location_only"]) - len(r["paths_with_gclid"]) for r in ok),
            "interactions_with_>=1_path_with_gclid": sum(1 for r in ok if r["paths_with_gclid"]),
            "interactions_where_landing_url_carried_gclid": sum(1 for r in ok if r["landing_has_gclid"]),
            "unique_advertisers_storing_gclid_cookie": len(fp_adv),
            "unique_advertisers_storing_gclid_localStorage": len({r["adv"] for r in ok if r["fp_localstorage"]}),
            "unique_advertisers_with_google_gclid_cookie": len({r["adv"] for r in ok if r["google_cookie"]}),
        },
        "fig4_expiry_bins_per_advertiser": {b: bins.get(b, 0) for b in ["[0-1]", "(1-10]", "(10-90)", "[90-365)", ">=365"]},
        "table2_domain_paths": dict(dom_paths.most_common()),
        "table3_leakage": {ch: {"advertisers": len(chan_adv[ch]), "receivers": len(chan_recv[ch])}
                           for ch in ["cookie", "referer", "url"]} | {"total": {"advertisers": len({a for s in recv_adv.values() for a in s}), "receivers": len(all_recv)}},
        "fig5_receivers_pct_of_advertisers": {h: round(100 * len(a) / max(1, len(advs)), 1) for h, a in sorted(recv_adv.items(), key=lambda x: -len(x[1]))},
        "fig5_owners_pct_of_advertisers": {o: round(100 * len(a) / max(1, len(advs)), 1) for o, a in sorted(owner_adv.items(), key=lambda x: -len(x[1]))},
        "fig6_per_video_mean": {
            "ad_interactions": round(statistics.mean(v["ads"] for v in pv), 2) if pv else 0,
            "url_paths_with_gclid": round(statistics.mean(v["paths"] for v in pv), 2) if pv else 0,
            "embedded_third_parties_with_gclid": round(statistics.mean(v["tp"] for v in pv), 2) if pv else 0,
            "note": "sum over the 5 repetitions per video, then mean over videos (paper Fig. 6 definition: per-video totals aggregated across five runs)",
        },
    }


def main():
    gt, issued = load_ground_truth()
    summary, scoring, uid = {}, {}, {}
    per_adv_rows = []
    for run in RUNS:
        p = os.path.join(RAW, f"{run}.jsonl")
        if not os.path.exists(p):
            continue
        recs = [json.loads(l) for l in open(p, encoding="utf-8")]
        okrecs = [r for r in recs if r["success"]]
        results = [analyse_interaction(r) for r in okrecs]
        summary[run] = summarise(run, recs, results)
        scoring[run], misses = score(results, gt)
        scoring[run]["missed_examples"] = misses
        rows, reasons, cross = uid_candidates(okrecs)
        uid[run] = {"candidates_after_paper_heuristics": rows, "discard_reasons": reasons,
                    "query_keys_whose_value_is_seen_on_>=2_domains": cross}
        for r in results:
            per_adv_rows.append({"run": run, "rep": r["rep"], "adv": r["adv"],
                                 "landing_has_gclid": r["landing_has_gclid"],
                                 "fp_cookie_days": None if r["fp_cookie_days"] is None else round(r["fp_cookie_days"]),
                                 "fp_localstorage": r["fp_localstorage"], "google_cookie": r["google_cookie"],
                                 "receivers": ";".join(f"{h}:{'+'.join(c)}" for h, c in sorted(r["leaks"].items()))})
    json.dump(summary, open(os.path.join(OUT, "summary.json"), "w"), indent=2)
    json.dump(scoring, open(os.path.join(OUT, "detector_vs_ground_truth.json"), "w"), indent=2)
    json.dump(uid, open(os.path.join(OUT, "uid_heuristics.json"), "w"), indent=2)
    with open(os.path.join(OUT, "per_interaction.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(per_adv_rows[0].keys()))
        w.writeheader()
        w.writerows(per_adv_rows)
    for run, s in summary.items():
        print(f"\n=== {run} ===")
        print(json.dumps(s["table1"], indent=1))
        print("leakage:", s["table3_leakage"])
        print("scoring:", {k: v for k, v in scoring[run].items() if k != "missed_examples"})


if __name__ == "__main__":
    main()
