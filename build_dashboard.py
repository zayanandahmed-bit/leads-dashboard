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
import os
import re
import subprocess
import sys

SHELL = "dashboard_shell.html"
OUT = "signal_board.html"

DEFAULT_CSV = {"uk": "uk_leads_master.csv", "uae": "uae_leads_master.csv", "usa": "usa_leads_master.csv", "pk": "khi_leads_master.csv"}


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


HACKED = re.compile(r"slotmantap|\b\w{4,}toto\b|\bslot\d+|\b(slot|gacor|togel|judi|casino|poker|sbobet|maxwin|jackpot|situs|link alternatif|bokep|viagra|toto macau|macau pools)\b", re.I)


def bot_of(a):
    """What the browser check saw on one site -> the board's bot fields."""
    if HACKED.search(a.get("title") or ""):         # taken over by casino spam: nothing on it is theirs
        return {"bot": "hacked"}
    out = {"bot": {"whatsapp": "wa"}.get(a["bot"], a["bot"])}
    # A chat button the site built itself, named as an assistant or a chat (not a WhatsApp one).
    marks = " ".join(a.get("marks") or [])
    if not a["tools"] and re.search(r"assistant|chat-?bot|\bai[- ]chat", marks, re.I):
        out = {"bot": "ai", "botT": "their own assistant"}
    elif out["bot"] == "none" and re.search(r"live-?\s?chat|open chat|chat with us|chat now", marks, re.I):
        out = {"bot": "chat", "botT": "their own chat"}
    if a["tools"]:
        out["botT"] = ", ".join(a["tools"][:3])
    return out


def add_site_checks(leads):
    """Chatbot and social pages. Never adds or removes a lead.

    Karachi: site_khi/all.jsonl (site_check.py, in a real browser), links_all.jsonl
    (more pages of the same site) and the social page Maps itself listed.
    UK, UAE, USA: bots.json (the outreach desk's website scan) and socials.json (khi_socials.py)."""
    from site_check import socials

    def lines(path):
        try:
            return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
        except FileNotFoundError:
            return []
    seen = {x["site"]: x for x in lines("site_khi/all.jsonl")}
    more = {x["site"]: x for x in lines("site_khi/links_all.jsonl")}
    try:
        bots = json.load(open("bots.json", encoding="utf-8"))
    except FileNotFoundError:
        bots = {}
    try:
        pages = json.load(open("socials.json", encoding="utf-8"))
    except FileNotFoundError:
        pages = {}
    try:        # listings whose "website" was only "instagram.com" / "facebook.com", opened again on Maps (khi_maps_apply.py)
        again = json.load(open("maps_pages.json", encoding="utf-8"))
    except FileNotFoundError:
        again = {}
    # A page named by several different businesses' sites is the web designer's or theme's, not theirs.
    used = {}
    for site, x in seen.items():
        for urls in x["social"].values():
            for u in urls:
                used.setdefault(u.lower(), set()).add(site)
    for lead in leads:
        maps = lead.pop("mapsSocial", "")
        if lead["country"] != "PK":
            lead.update(bots.get(lead["id"], {}))
            soc = pages.get(lead["website"])
            if re.search(r"(^|\.)(instagram|facebook|tiktok)\.com$", lead["website"] or ""):      # not a website, and the link went nowhere
                lead["website"] = again.get(lead["id"], {}).get("website", "")
                soc = again.get(lead["id"], {}).get("soc") or pages.get(lead["website"])
            if maps:
                soc = {**{k: v[0] for k, v in socials(maps.split()).items()}, **(soc or {})}
            if soc and lead.get("bot") != "hacked":
                lead["soc"] = soc
            continue
        a, b = seen.get(lead["website"], {}), more.get(lead["website"], {})
        if a.get("ok"):
            lead.update(bot_of(a))
            if lead["bot"] == "hacked":     # its links are the spammer's
                a, b = {}, {}
        elif a.get("down"):
            lead["bot"] = "down"
        soc = {k: v for k, v in socials(maps.split()).items()}
        for src in (a.get("social") or {}, socials([u for v in (b.get("social") or {}).values() for u in (v if isinstance(v, list) else [v])])):
            for k, v in src.items():
                own = [u for u in v if len(used.get(u.lower(), ())) < 3]
                if own and k not in soc:
                    soc[k] = own
        soc.pop("linkedin", None)   # LinkedIn has its own field, filled only when confirmed
        if soc:
            lead["soc"] = {k: v[0] for k, v in soc.items()}


def main(args):
    if "--all" in args:
        countries = ["uk", "uae", "usa", "pk"]
        args.remove("--all")
    else:
        countries = ["uk"]
        for flag in ("--uk", "--uae", "--usa", "--pk"):
            if flag in args:
                countries = [flag[2:]]
                args.remove(flag)

    all_leads = []
    for key in countries:
        sources = args if (args and len(countries) == 1) else [DEFAULT_CSV[key]]
        if key == "usa" and not args:
            # The nationwide run writes one CSV per search into raw_usa/.
            sources += sorted(glob.glob("raw_usa/*.csv"))
        if not args:
            sources += glob.glob(f"ig_only_{key}.csv")      # a social page but no phone (khi_ig_only.py)
        try:
            all_leads.extend(build_one(key, sources))
        except subprocess.CalledProcessError:
            print(f"skipping {key.upper()} — no data yet ({sources[0]} missing?)")

    all_leads.sort(key=lambda x: -x["score"])
    add_linkedin(all_leads)
    add_qualified(all_leads)
    add_site_checks(all_leads)
    # A business known only by its social page, when that page is already on another lead, is that lead listed twice.
    known = {u.lower() for l in all_leads if not l["id"].startswith("social:") for u in (l.get("soc") or {}).values()}
    all_leads = [l for l in all_leads if not (l["id"].startswith("social:") and any(u.lower() in known for u in (l.get("soc") or {}).values()))]

    # Businesses Google Maps marks as permanently closed: {lead id: name}.
    if os.path.exists("closed.json"):
        closed = json.load(open("closed.json", encoding="utf-8"))
        all_leads = [l for l in all_leads if l["id"] not in closed]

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
