"""Figure for the report: share of advertisers (or interactions) exhibiting each gclid behaviour,
per testbed campaign. Reads results/summary.json written by analyze.py."""
import json, os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = json.load(open(os.path.join(ROOT, "results", "summary.json")))
RUNS = [("baseline", "Accept"), ("rejection", "Reject"), ("strip", "Accept + strip"), ("reject_strip", "Reject + strip")]
COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600"]  # reference categorical slots 1-4 (validated adjacent)
CATS = ["Landing URL\ncarries gclid", "1st-party gclid\ncookie", "gclid in 3rd-party\nURL", "gclid in Referer\nto 3rd party", "3rd-party cookie\nholds gclid"]


def values(run):
    t, l = S[run]["table1"], S[run]["table3_leakage"]
    n_adv = t["unique_advertisers"]
    return [100 * t["interactions_where_landing_url_carried_gclid"] / t["ad_interactions_with_landing"],
            100 * t["unique_advertisers_storing_gclid_cookie"] / n_adv,
            100 * l["url"]["advertisers"] / n_adv,
            100 * l["referer"]["advertisers"] / n_adv,
            100 * l["cookie"]["advertisers"] / n_adv]


fig, ax = plt.subplots(figsize=(9, 3.8), dpi=200)
w = 0.19
for i, (run, label) in enumerate(RUNS):
    if run not in S:
        continue
    vals = values(run)
    xs = [k + (i - 1.5) * (w + 0.01) for k in range(len(CATS))]
    bars = ax.bar(xs, vals, width=w, color=COLORS[i], label=label, edgecolor="white", linewidth=1)
    for x, v in zip(xs, vals):
        ax.text(x, v + 1.5, f"{v:.0f}", ha="center", va="bottom", fontsize=6.5, color="#191919")
ax.set_xticks(range(len(CATS)))
ax.set_xticklabels(CATS, fontsize=8, color="#191919")
ax.set_ylabel("% (of interactions for the first group,\nof advertisers otherwise)", fontsize=7.5, color="#666666")
ax.set_ylim(0, 112)
ax.yaxis.grid(True, color="#e6e6e6", linewidth=0.6)
ax.set_axisbelow(True)
for s in ["top", "right"]:
    ax.spines[s].set_visible(False)
for s in ["left", "bottom"]:
    ax.spines[s].set_color("#bbbbbb")
ax.tick_params(colors="#666666", labelsize=7.5)
ax.legend(ncol=4, fontsize=7.5, frameon=False, loc="upper center", bbox_to_anchor=(0.5, 1.13))
fig.tight_layout()
out = os.path.join(ROOT, "results", "fig_testbed_campaigns.png")
fig.savefig(out)
print("wrote", out)
