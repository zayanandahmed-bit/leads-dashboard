"""Build the Signal Board from one or more countries' lead data.

Usage:
    python build_dashboard.py                # UK only (default)
    python build_dashboard.py --uae           # UAE only
    python build_dashboard.py --all           # UK + UAE combined, one page

Each country's CSV/enrichment/verification files stay separate
(uk_leads_master.csv vs uae_leads_master.csv, whatsapp.json vs
whatsapp_uae.json, ...) — this script just runs prep_leads.py once per
country and merges the results into a single leads.json for the page,
tagged with a "country" field the dashboard filters on.
"""

import glob
import json
import subprocess
import sys

SHELL = "dashboard_shell.html"
OUT = "signal_board.html"

DEFAULT_CSV = {"uk": "uk_leads_master.csv", "uae": "uae_leads_master.csv", "usa": "usa_leads_master.csv"}


def build_one(country_key, sources):
    out_path = f"/tmp/leads_{country_key}.json"
    subprocess.run(
        [sys.executable, "prep_leads.py", f"--{country_key}", *sources, out_path],
        check=True,
    )
    return json.load(open(out_path, encoding="utf-8"))


def add_linkedin(leads):
    """Put the confirmed LinkedIn pages back on their leads. Never adds or removes a lead."""
    try:
        pages = json.load(open("linkedin.json", encoding="utf-8"))
    except FileNotFoundError:
        return
    for lead in leads:
        x = pages.get(lead["id"])
        if x:
            lead.update({k: x[f] for k, f in (("li", "url"), ("liName", "name"), ("liRole", "role"), ("liCo", "company")) if x.get(f) and x[f] != "Named in the business"})


def add_qualified(leads):
    """Mark the qualified leads (from outreach-desk). Never adds or removes a lead."""
    try:
        good = json.load(open("qualified.json", encoding="utf-8"))
    except FileNotFoundError:
        return
    for lead in leads:
        lead.update(good.get(lead["id"], {}))


def main(args):
    if "--all" in args:
        countries = ["uk", "uae", "usa"]
        args.remove("--all")
    else:
        countries = ["uk"]
        for flag in ("--uk", "--uae", "--usa"):
            if flag in args:
                countries = [flag[2:]]
                args.remove(flag)

    all_leads = []
    for key in countries:
        sources = args if (args and len(countries) == 1) else [DEFAULT_CSV[key]]
        if key == "usa" and not args:
            # The nationwide run writes one CSV per search into raw_usa/.
            sources += sorted(glob.glob("raw_usa/*.csv"))
        try:
            all_leads.extend(build_one(key, sources))
        except subprocess.CalledProcessError:
            print(f"skipping {key.upper()} — no data yet ({sources[0]} missing?)")

    all_leads.sort(key=lambda x: -x["score"])
    add_linkedin(all_leads)
    add_qualified(all_leads)

    shell = open(SHELL, encoding="utf-8").read()
    leads_json = json.dumps(all_leads, ensure_ascii=False).replace("</", r"<\/")

    if "__LEADS__" not in shell:
        raise SystemExit(f"{SHELL} has no __LEADS__ placeholder")

    try:
        pending_json = open("pending.json", encoding="utf-8").read().replace("</", r"<\/")
    except FileNotFoundError:
        pending_json = "[]"
    html = shell.replace("__LEADS__", leads_json).replace("__PENDING__", pending_json)
    open(OUT, "w", encoding="utf-8").write(html)
    print(f"built {OUT}: {len(html):,} bytes, {len(all_leads)} leads "
          f"across {', '.join(c.upper() for c in countries)}")


if __name__ == "__main__":
    main(sys.argv[1:])
