"""Controlled testbed that emulates the YouTube-ad -> redirector -> advertiser -> third-party
flow studied in Dao et al. (PoPETs 2026). Every *.test host is served by this single HTTPS
server; the browser maps *.test to 127.0.0.1 via --host-resolver-rules.

Nothing here contacts a real ad network. Behaviour of every host is defined in
config/advertisers.json. The server also writes a ground-truth log: for each request it records
which issued gclid values reached which host and through which channel, independently of the
client-side detector in analysis/.
"""
import argparse, base64, html, json, os, secrets, ssl, threading, time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote, unquote, urlencode

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "config", "advertisers.json"), encoding="utf-8"))
ADV = {a["id"]: a for a in CFG["advertisers"]}
VENDORS = CFG["vendors"]
VENDOR_BY_HOST = {v["host"]: k for k, v in VENDORS.items()}
REDIR = CFG["redirectors"]
PIXEL = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")

ISSUED = set()          # every gclid issued by adservices.test
LOCK = threading.Lock()
GT_LOG = None           # file handle for ground truth


def new_gclid():
    # opaque per-click token (format is arbitrary; it only needs to be unique and opaque)
    return "TB" + base64.urlsafe_b64encode(secrets.token_bytes(24)).decode().rstrip("=")


def find_gclids(text):
    """Return issued gclids present in text (raw, URL-encoded or base64-encoded)."""
    if not text:
        return {}
    hits = {}
    t = unquote(unquote(text))
    with LOCK:
        issued = list(ISSUED)
    for g in issued:
        if g in t:
            hits[g] = "raw"
        else:
            b = base64.b64encode(g.encode()).decode()
            if b in t or b.rstrip("=") in t or quote(b) in text:
                hits[g] = "base64"
    return hits


def gt(entry):
    with LOCK:
        GT_LOG.write(json.dumps(entry) + "\n")
        GT_LOG.flush()


BANNER_HTML = """
<div id="cmp-banner" class="cookie-banner" role="dialog" style="position:fixed;bottom:0;left:0;right:0;background:#eee;padding:12px;border-top:1px solid #999">
  <p>We use cookies to improve your experience and to measure advertising.</p>
  <button id="cmp-accept" onclick="cmpSet('accept')">Accept all</button>
  <button id="cmp-reject" onclick="cmpSet('reject')">Reject all</button>
</div>"""

CMP_JS = """
function cmpState(){var m=document.cookie.match(/(?:^|; )cmp=(accept|reject)/);return m?m[1]:'none';}
function cmpSet(v){document.cookie='cmp='+v+'; path=/; max-age=31536000';var b=document.getElementById('cmp-banner');if(b)b.remove();if(window.onConsent)window.onConsent(v);}
"""


def video_page(vid):
    adv = CFG["advertisers"][int(vid) % len(CFG["advertisers"])]["id"]
    aclk = f"https://{REDIR['adservices']}/pagead/aclk?" + urlencode({"adv": adv, "vid": vid, "sa": "L", "ai": "Cx" + secrets.token_hex(4)})
    return f"""<!doctype html><html><head><meta charset=utf-8><title>Video {vid}</title>
<script>{CMP_JS}</script></head><body>
<h1>Trending video {vid}</h1>
<div id="movie_player" style="width:640px;height:360px;background:#000;position:relative">
  <div id="player-ads" class="video-ads ytp-ad-module">
    <div class="ytp-ad-player-overlay">Ad &middot; sponsored</div>
    <a class="ytp-ad-button" href="{html.escape(aclk)}" target="_blank" style="color:#fff">Learn more</a>
    <div class="ytp-visit-advertiser-link"><a href="{html.escape(aclk)}" target="_blank"><span class="ytp-visit-advertiser-link__text">{adv}.test</span></a></div>
  </div>
</div>
<div id="companion"><a href="{html.escape(aclk)}" target="_blank"><img alt="companion banner" width=300 height=60></a></div>
<script>if(cmpState()==='none'){{document.write({json.dumps(BANNER_HTML)});}}</script>
</body></html>"""


def landing_page(adv):
    a = ADV[adv]
    ref_meta = "" if a["referrer_policy"] == "default" else f'<meta name="referrer" content="{a["referrer_policy"]}">'
    tag_js = []
    for t in a["tags"]:
        v = VENDORS[t]
        h = v["host"]
        if v["channel"] == "url_full":
            src = f"'https://{h}/collect?ev=PageView&dl='+encodeURIComponent(location.href)+'&cb='+Math.random().toString(16).slice(2)"
        elif v["channel"] == "url_gclid":
            path = "/pagead/conversion" if t == "conversion" else "/track"
            src = f"'https://{h}{path}?label=AW-'+'{adv}'+'&gclid='+encodeURIComponent(g||'')"
        elif v["channel"] == "url_b64":
            src = f"'https://{h}/px?d='+encodeURIComponent(btoa(g||''))"
        else:  # static resource: only the Referer header can carry page data
            src = f"'https://{h}/static/{t}.gif'"
        tag_js.append(f"(function(){{var i=new Image();i.src={src};document.body.appendChild(i);}})();")
    linker_store = []
    if "cookie" in a["storage"]:
        linker_store.append(f"document.cookie='_gcl_aw=GCL.'+Math.floor(Date.now()/1000)+'.'+g+'; path=/; max-age={a['cookie_days']*86400}';")
    if "localStorage" in a["storage"]:
        linker_store.append("try{localStorage.setItem('_gcl_ls',JSON.stringify({value:g,ts:Date.now()}));}catch(e){}")
    linker_cond = {"ignore": "true", "respect": "(c==='accept'||!BANNER)", "none": "false"}[a["linker"]]
    tag_cond = "true" if a["tag_consent"] == "ignore" else "(c==='accept'||!BANNER)"
    return f"""<!doctype html><html><head><meta charset=utf-8>{ref_meta}<title>{adv} landing</title>
<script>{CMP_JS}</script></head><body>
<h1>Welcome to {adv}.test</h1><p>Product page.</p>
<script>
var BANNER={str(a['banner']).lower()};
var g=new URLSearchParams(location.search).get('gclid');
var linked=false, fired=false;
function runTags(c){{
  if(!linked && g && {linker_cond}){{ linked=true; {''.join(linker_store)} }}
  if(!fired && {tag_cond}){{ fired=true; {''.join(tag_js)} }}
}}
window.onConsent=function(c){{runTags(c);}};
var c0=cmpState();
if(!BANNER){{runTags('none');}}
else if(c0!=='none'){{runTags(c0);}}
else{{ document.write({json.dumps(BANNER_HTML)}); if({str(a['tag_consent']=='ignore').lower()}||{str(a['linker']=='ignore').lower()}) runTags('none'); }}
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, body=b"", ctype="text/html; charset=utf-8", headers=()):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        ref = self.headers.get("Referer", "")
        ck = self.headers.get("Cookie", "")
        # ---- ground truth: which issued gclids reached this host, and how
        if host not in ("video.test",):
            for ch, txt in (("url", self.path), ("referer", ref), ("cookie_sent", ck)):
                for g, enc in find_gclids(txt).items():
                    gt({"t": time.time(), "host": host, "path": u.path, "gclid": g, "channel": ch, "encoding": enc})
        set_cookie = []

        if host == "video.test" and u.path == "/watch":
            return self.send(200, video_page(q.get("v", "0")))

        if host == REDIR["adservices"] and u.path == "/pagead/aclk":
            adv = q["adv"]
            a = ADV[adv]
            g = new_gclid()
            with LOCK:
                ISSUED.add(g)
            gt({"t": time.time(), "event": "issue", "gclid": g, "adv": adv, "vid": q.get("vid")})
            land = f"https://{adv}.test/landing?" + urlencode({
                "utm_source": "youtube", "utm_medium": "video", "utm_campaign": "winter_sale",
                "cmp": "brandcampaign", "ts": str(int(time.time() * 1000)), "gclid": g})
            nxt = land
            for hop in reversed(a["path"][1:]):
                hh = REDIR[hop]
                nxt = f"https://{hh}/clk?" + urlencode({"u": nxt, "cb": secrets.token_hex(8)})
            return self.send(302, "", headers=[("Location", nxt)])

        if host in (REDIR["dclick"], REDIR["thirdredirect"]) and u.path == "/clk":
            return self.send(302, "", headers=[("Location", q["u"])])

        if host.endswith(".test") and host.split(".")[0] in ADV and u.path == "/landing":
            return self.send(200, landing_page(host.split(".")[0]))

        if host in VENDOR_BY_HOST or host == REDIR["adservices"]:
            vkey = VENDOR_BY_HOST.get(host)
            if host == REDIR["adservices"]:
                vkey = "conversion"
            v = VENDORS[vkey]
            if v["sets_cookie"]:
                found = find_gclids(self.path)
                if found:
                    g = next(iter(found))
                    name = {"conversion": "gcl_conv", "meta": "_fbc_sim", "tradedesk": "ttd_gid"}.get(vkey, "vid")
                    set_cookie.append(("Set-Cookie", f"{name}=v1.{int(time.time())}.{g}; Path=/; Max-Age=7776000; SameSite=None; Secure"))
                    gt({"t": time.time(), "host": host, "gclid": g, "channel": "set_cookie", "encoding": "raw"})
            return self.send(200, PIXEL, "image/gif", headers=set_cookie)

        return self.send(404, "not found", "text/plain")


def main():
    global GT_LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--gt", default=os.path.join(ROOT, "logs", "ground_truth.jsonl"))
    args = ap.parse_args()
    os.makedirs(os.path.dirname(args.gt), exist_ok=True)
    GT_LOG = open(args.gt, "a", encoding="utf-8")
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(os.path.join(ROOT, "certs", "cert.pem"), os.path.join(ROOT, "certs", "key.pem"))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    print(f"testbed listening on https://127.0.0.1:{args.port} (map *.test here)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
