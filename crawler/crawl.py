"""Crawler that re-implements the YT-AdTrack measurement workflow (Dao et al., PoPETs 2026, §4)
against the local testbed: open video -> banner action -> detect & click an ad with the paper's
CSS selectors -> banner action on the landing page -> reload -> collect cookies, storage and all
requests/responses (incl. redirect hops).

Differences from the paper (documented in README):
 * Playwright instead of Selenium-Wire + mitmproxy (headers incl. Referer/Set-Cookie/Location are
   captured from the browser's own network events),
 * a BannerClick-like text matcher instead of BannerClick,
 * the ad-detection selectors are the paper's, with googleadservices.com -> adservices.test.

Run types:
  baseline      accept banners (paper's baseline run)
  rejection     reject banners (paper's rejection run)
  strip         accept banners + Brave-style query stripping of gclid on top-level navigations
  reject_strip  reject banners + stripping
"""
import argparse, json, os, random, re, shutil, tempfile, time
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "config", "advertisers.json"), encoding="utf-8"))

AD_SELECTORS = [  # paper §4.1, googleadservices.com replaced by the testbed redirector
    "#player-ads",
    ".video-ads",
    'a[href^="https://adservices.test/pagead/aclk?"]',
    "div.ytp-visit-advertiser-link span.ytp-visit-advertiser-link__text",
]
ACCEPT_RE = re.compile(r"\b(accept|agree|allow all|got it)\b", re.I)
REJECT_RE = re.compile(r"\b(reject|decline|deny|refuse)\b", re.I)
STRIP_PARAMS = {"gclid", "fbclid", "msclkid"}


def strip_url(url):
    p = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k.lower() not in STRIP_PARAMS]
    return urlunparse(p._replace(query=urlencode(q)))


def banner_action(page, mode):
    """BannerClick-like: find a visible consent container, click the accept/reject button."""
    rx = ACCEPT_RE if mode == "accept" else REJECT_RE
    for b in page.query_selector_all("[id*=cookie i] button, [class*=cookie i] button, [id*=consent i] button, [id*=cmp i] button, [class*=banner i] button, [role=dialog] button"):
        try:
            if b.is_visible() and rx.search(b.inner_text() or ""):
                b.click()
                return "clicked"
        except Exception:
            pass
    return "no_banner"


def find_ads(page):
    cands = []
    for sel in AD_SELECTORS:
        for el in page.query_selector_all(sel):
            try:
                if not el.is_visible():
                    continue
                # interactive = the element is a link or contains/is inside one
                a = el.evaluate_handle("e => e.closest('a') || e.querySelector('a')").as_element()
                if a is not None and a.is_visible():
                    cands.append((sel, a, a.get_attribute("href")))
            except Exception:
                pass
    return cands


def serialize_request(r):
    try:
        h = r.all_headers()
    except Exception:
        h = r.headers
    resp = None
    try:
        rs = r.response()
        if rs is not None:
            try:
                rh = rs.headers_array()
            except Exception:
                rh = [{"name": k, "value": v} for k, v in rs.headers.items()]
            resp = {"status": rs.status, "headers": rh}
    except Exception:
        pass
    return {
        "url": r.url, "method": r.method, "type": r.resource_type,
        "nav": r.is_navigation_request(),
        "frame": (r.frame.url if r.frame else None) if not r.is_navigation_request() else None,
        "redirected_from": r.redirected_from.url if r.redirected_from else None,
        "headers": h, "response": resp,
    }


EXT = os.path.join(ROOT, "crawler", "strip_extension")


def new_context(p, browser, run, port, executable):
    """Stateless context per video. Strip runs load the query-stripping extension, which needs a
    persistent profile; a fresh temporary profile directory is used every time."""
    if run in ("strip", "reject_strip"):
        tmp = tempfile.mkdtemp(prefix="ytat_")
        kw = dict(headless=True, ignore_https_errors=True, args=[
            f"--host-resolver-rules=MAP *.test 127.0.0.1:{port}", "--no-proxy-server", "--ignore-certificate-errors",
            f"--disable-extensions-except={EXT}", f"--load-extension={EXT}"])
        if executable:
            kw["executable_path"] = executable
        else:
            kw["channel"] = "chromium"  # full Chromium in new headless mode (headless shell has no extensions)
        ctx = p.chromium.launch_persistent_context(tmp, **kw)
        time.sleep(0.5)  # let the extension register its rules
        return ctx, tmp
    return browser.new_context(ignore_https_errors=True), None


def one_interaction(p, browser, run, rep, vid, port, rng, executable=None):
    mode = "reject" if run in ("rejection", "reject_strip") else "accept"
    ctx, tmpdir = new_context(p, browser, run, port, executable)
    reqs = []
    ctx.on("request", lambda r: reqs.append(r))
    rec = {"run": run, "rep": rep, "vid": vid, "banner_mode": mode, "success": False}
    try:
        page = ctx.new_page()
        page.goto(f"https://video.test/watch?v={vid}", wait_until="load")
        rec["yt_banner"] = banner_action(page, mode)
        page.wait_for_timeout(300)
        ads = find_ads(page)
        rec["n_ad_candidates"] = len(ads)
        if not ads:
            rec["error"] = "no_ad"
            return rec
        sel, el, href = rng.choice(ads)  # random choice to avoid systematic bias (paper §4.1)
        rec["ad_selector"], rec["ad_href"] = sel, href
        with ctx.expect_page(timeout=10000) as pinfo:
            el.click()
        lp = pinfo.value
        lp.wait_for_load_state("load")
        lp.wait_for_timeout(500)
        rec["landing_url_first"] = lp.url
        rec["adv_banner"] = banner_action(lp, mode)
        lp.wait_for_timeout(700)
        lp.reload(wait_until="load")          # paper: reload once to capture delayed requests
        lp.wait_for_load_state("networkidle")
        lp.wait_for_timeout(500)
        rec["landing_url"] = lp.url
        rec["document_cookie"] = lp.evaluate("document.cookie")
        rec["local_storage"] = lp.evaluate("Object.fromEntries(Object.entries(localStorage))")
        rec["cookies"] = ctx.cookies()
        rec["success"] = True
    except Exception as e:
        rec["error"] = repr(e)[:300]
    finally:
        rec["requests"] = [serialize_request(r) for r in reqs]
        ctx.close()
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, choices=["baseline", "rejection", "strip", "reject_strip"])
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--reps", type=int, default=CFG["repetitions"])
    ap.add_argument("--browser", default="chromium", choices=["chromium", "firefox", "webkit"])
    ap.add_argument("--executable", default=None, help="optional browser binary (e.g. system Chrome)")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    out = args.out or os.path.join(ROOT, "results", "raw", f"{args.run}.jsonl")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    n_videos = len(CFG["advertisers"]) * CFG["videos_per_advertiser"]
    rng = random.Random(CFG["seed"])
    with sync_playwright() as p, open(out, "w", encoding="utf-8") as f:
        bt = getattr(p, args.browser)
        kw = {"headless": True}
        if args.browser == "chromium":
            kw["args"] = [f"--host-resolver-rules=MAP *.test 127.0.0.1:{args.port}", "--no-proxy-server", "--ignore-certificate-errors"]
        if args.executable:
            kw["executable_path"] = args.executable
        elif args.browser == "chromium":
            kw["channel"] = "chromium"  # same binary as the strip runs
        browser = bt.launch(**kw)
        for rep in range(1, args.reps + 1):
            for vid in range(n_videos):
                t0 = time.time()
                rec = one_interaction(p, browser, args.run, rep, vid, args.port, rng, args.executable)
                f.write(json.dumps(rec) + "\n")
                print(f"[{args.run}] rep {rep} video {vid:02d} success={rec['success']} "
                      f"reqs={len(rec['requests'])} {time.time()-t0:.1f}s {rec.get('error','')}", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
