#!/usr/bin/env python3
"""Saves House and Senate roll call votes as permanent JSON files, works out
per-member statistics, and gradually collects each member's sponsored and
cosponsored legislation.

Run it on a schedule. Every run only adds what is new.

Layout (all under OUT_DIR, default "data"):
  congresses.json                          which Congresses/chambers exist
  house/119/index.json                     list of votes (newest first)
  house/119/votes/2-327.json               one file per vote (session-roll); members stored as [id, vote]
  house/119/roster.json                    id -> first, last, party, state, district for that Congress (see load_vote)
  house/119/matrix.json                    every member's vote on every roll call
  senate/119/...                           same for the Senate
  members/directory.json                   every member + per-Congress stats
  members/cache-119.json                   bioguide ID -> district/name/state
  legislation/B001323.json                 a member's sponsored/cosponsored bills

Environment variables:
  CONGRESS_API_KEY   (required)
  CONGRESSES         e.g. "118,119". Default: the current Congress, plus the previous one until 21 days after the new Congress begins.
  MAX_NEW            max new votes saved per chamber and Congress per run (default 400)
  TITLE_BUDGET       Max API requests for bill/amendment titles per run.
  LEG_BUDGET         max API requests spent on bills per run (default 1500)
  LEG_REFRESH_DAYS   re-fetch a member's bills after this many days (default 5)
  OUT_DIR            default "data"

To rebuild the member statistics from scratch, delete
data/*/*/matrix.json and data/members/directory.json and run again.
"""
import datetime
import html
import itertools
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

API = "https://api.congress.gov/v3"
SENATE_BASE = "https://www.senate.gov/legislative/LIS/roll_call_votes"
OUT = os.environ.get("OUT_DIR", "data")
ATLARGE = {"AK", "DE", "ND", "SD", "VT", "WY"}
YES = {"yea", "aye", "yes", "guilty"}
NO = {"nay", "no", "not guilty"}
BIOGUIDE = re.compile(r"^[A-Z]\d{6}$")
STATES = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA",
    "Colorado": "CO", "Connecticut": "CT", "Delaware": "DE", "District of Columbia": "DC",
    "Florida": "FL", "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID", "Illinois": "IL",
    "Indiana": "IN", "Iowa": "IA", "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA",
    "Maine": "ME", "Maryland": "MD", "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN",
    "Mississippi": "MS", "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
    "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY",
    "North Carolina": "NC", "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR",
    "Pennsylvania": "PA", "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD",
    "Tennessee": "TN", "Texas": "TX", "Utah": "UT", "Vermont": "VT", "Virginia": "VA",
    "Washington": "WA", "West Virginia": "WV", "Wisconsin": "WI", "Wyoming": "WY",
    "Puerto Rico": "PR", "Guam": "GU", "American Samoa": "AS", "Northern Mariana Islands": "MP",
    "Virgin Islands": "VI", "U.S. Virgin Islands": "VI",
}
REQS = 0
MEMBERS = {}
T0 = time.time()
STEP = {"n": 0, "of": 0}
SUMMARY = []


LAW_RE = re.compile(r"Became (Public|Private) Law No: ?([0-9]+-[0-9]+)", re.I)


RUN_LIMIT_MIN = float(os.environ.get("RUN_LIMIT_MIN", "300") or 300)
STOP_MARGIN_MIN = float(os.environ.get("STOP_MARGIN_MIN", "30") or 30)
TIME_UP = {"flag": False}


def time_up():
    """True once the run is within STOP_MARGIN_MIN minutes of RUN_LIMIT_MIN. GitHub stops a job at its time limit and
    anything not yet saved is lost, so every loop checks this and wraps up (saving what it has) instead."""
    if TIME_UP["flag"]:
        return True
    if time.time() - T0 >= (RUN_LIMIT_MIN - STOP_MARGIN_MIN) * 60:
        TIME_UP["flag"] = True
        print("!!!! %d minutes are left before the run limit: stopping new requests and saving what has been collected." % STOP_MARGIN_MIN, flush=True)
    return TIME_UP["flag"]


def spent(start, budget):
    """True when this task has used its request budget or the run is out of time."""
    return REQS - start >= budget or time_up()


def log(*a):
    print(*a, flush=True)


def elapsed():
    sec = int(time.time() - T0)
    return "%d:%02d:%02d" % (sec // 3600, sec % 3600 // 60, sec % 60)


def step(title):
    """Announce the start of one of the run's tasks, with elapsed time and requests used so far."""
    STEP["n"] += 1
    log("")
    log("===== Step %d of %d: %s  [elapsed %s, %d API requests so far] =====" % (STEP["n"], STEP["of"], title, elapsed(), REQS))


def note(msg):
    """Log a result line and remember it for the summary at the end of the run."""
    log(msg)
    SUMMARY.append(msg)


# ---------------------------------------------------------------- HTTP
_STAMPS = []


def pace():
    """Stay under Congress.gov's 5,000 requests per hour: if the last hour already holds 4,700 requests, wait."""
    now = time.time()
    while _STAMPS and now - _STAMPS[0] > 3600:
        _STAMPS.pop(0)
    if len(_STAMPS) >= 4700:
        wait = 3600 - (now - _STAMPS[0]) + 5
        print("Rate limit pacing: waiting %d seconds" % wait, flush=True)
        time.sleep(max(wait, 1))
    _STAMPS.append(time.time())


def get(path, **params):
    """One Congress.gov API request (JSON). Returns None on 404."""
    global REQS
    q = {"format": "json", "limit": 250, "api_key": os.environ["CONGRESS_API_KEY"]}
    q.update(params)
    url = API + path + "?" + urllib.parse.urlencode(q)
    for attempt in range(4):
        try:
            REQS += 1
            pace()
            req = urllib.request.Request(url, headers={"User-Agent": "vote-archive"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 429 or e.code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            raise
        except Exception:
            time.sleep(3 * (attempt + 1))
    raise RuntimeError("Request failed: " + path)


def fetch_bytes(url):
    """Plain download (used for senate.gov). Returns None if the page does not exist."""
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "vote-archive"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return None
            if e.code == 429 or e.code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            return None
        except Exception:
            time.sleep(3 * (attempt + 1))
    return None


def find_list(j, preferred):
    if not j:
        return []
    if isinstance(j.get(preferred), list):
        return j[preferred]
    for v in j.values():
        if isinstance(v, list) and v and isinstance(v[0], dict):
            return v
    return []


def paged(path, finder, keyfn, max_pages=20, single=False, quiet=False):
    """Fetch every page. Stops when a page is short, repeats itself, or adds nothing new.
    single=True makes just one request (the House vote-members endpoint returns everyone at once)."""
    items, seen, offset, first = [], set(), 0, None
    for _ in range(max_pages):
        if not quiet:
            log("  GET", path, "offset", offset)
        j = get(path, offset=offset)
        if first is None:
            first = j
        page = finder(j) if j else []
        new = [x for x in page if keyfn(x) not in seen]
        seen.update(keyfn(x) for x in new)
        items += new
        if single or len(page) < 250 or not new:
            break
        offset += 250
    return items, first


# ---------------------------------------------------------------- files
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def web(path):
    return path.replace(os.sep, "/")


def cdir(chamber, cg):
    return os.path.join(OUT, chamber, str(cg))


# ---------------------------------------------------------------- slim vote files
# A vote file stores each member as [id, vote] (plus a small dict of differences when the member's name, party, state or
# district on that day differs from the roster of the Congress). The roster, data/<chamber>/<congress>/roster.json,
# holds {id: [first, last, party, state, district]}. Nothing is lost: load_vote() rebuilds the full rows, so the rest of
# the code (and the pages, through Site.vote) see the same rows as before.
ROSTER_FIELDS = ("first", "last", "party", "state", "district")
ROSTERS = {}


def roster_path(chamber, cg):
    return os.path.join(cdir(chamber, cg), "roster.json")


def get_roster(chamber, cg):
    k = (chamber, cg)
    if k not in ROSTERS:
        ROSTERS[k] = load_json(roster_path(chamber, cg), {})
    return ROSTERS[k]


def encode_rows(rows, roster):
    """Returns the compact list; adds members seen for the first time to the roster (returns True in 2nd value then)."""
    out, grew = [], False
    for r in rows:
        mid = r.get("id")
        if not mid or set(r) - set(ROSTER_FIELDS) - {"id", "vote"}:
            out.append(r)  # unusual row: kept whole
            continue
        base = roster.get(mid)
        if base is None:
            base = roster[mid] = [r.get(f) for f in ROSTER_FIELDS]
            grew = True
        diff = {f: r.get(f) for f, b in zip(ROSTER_FIELDS, base) if r.get(f) != b}
        out.append([mid, r.get("vote")] + ([diff] if diff else []))
    return out, grew


def decode_rows(items, roster):
    rows = []
    for it in items:
        if isinstance(it, dict):
            rows.append(it)
            continue
        base = roster.get(it[0]) or [None] * len(ROSTER_FIELDS)
        r = {"id": it[0]}
        r.update(zip(ROSTER_FIELDS, base))
        if len(it) > 2:
            r.update(it[2])
        r["vote"] = it[1]
        rows.append(r)
    return rows


def save_vote(path, d):
    """Saves a vote file (d has the full 'members' rows) in the slim format."""
    roster = get_roster(d["chamber"], d["congress"])
    items, grew = encode_rows(d["members"], roster)
    if grew:  # the roster goes first, so a vote file never exists without the roster entries it needs
        save_json(roster_path(d["chamber"], d["congress"]), roster)
    out = {k: v for k, v in d.items() if k != "members"}
    out["v"] = 2
    out["m"] = items
    save_json(path, out)


def load_vote(path):
    """Loads a vote file in either format; returns the full-row form ('members') or None."""
    d = load_json(path, None)
    if d and d.get("v") == 2 and "m" in d:
        d = dict(d)
        d["members"] = decode_rows(d.pop("m"), get_roster(d["chamber"], d["congress"]))
        d.pop("v", None)
    return d


def vote_path(chamber, cg, session, roll):
    return os.path.join(cdir(chamber, cg), "votes", "%d-%d.json" % (session, roll))


def load_index(chamber, cg):
    return load_json(os.path.join(cdir(chamber, cg), "index.json"), [])


def save_index(chamber, cg, index):
    index.sort(key=lambda e: (e.get("date") or "", e["session"], e["roll"]), reverse=True)
    save_json(os.path.join(cdir(chamber, cg), "index.json"), index)


def current_congress(today=None):
    today = today or datetime.date.today()
    c = (today.year - 1789) // 2 + 1
    if today.year % 2 == 1 and (today.month, today.day) < (1, 3):
        c -= 1
    return c


def years_of(cg):
    start = 1789 + 2 * (cg - 1)
    return "%d–%d" % (start, start + 2)


# ---------------------------------------------------------------- tallies
def vkind(v):
    v = (v or "").strip().lower()
    if v in YES:
        return "Y"
    if v in NO:
        return "N"
    if v == "present":
        return "P"
    if v == "not voting":
        return "M"
    return None


def tally(rows):
    """Per-party YES/NO counts plus Present / Not Voting, for the list-page bars."""
    t = {"dY": 0, "dN": 0, "rY": 0, "rN": 0, "iY": 0, "iN": 0, "present": 0, "notVoting": 0}
    for m in rows:
        k = vkind(m.get("vote"))
        p = (m.get("party") or "").upper()
        p = p.lower() if p in ("D", "R") else "i"
        if k in ("Y", "N"):
            t[p + k] += 1
        elif k == "P":
            t["present"] += 1
        elif k == "M":
            t["notVoting"] += 1
    return t


def nname(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z]", "", s)


# ---------------------------------------------------------------- members cache
def fetch_members(cg):
    log("Fetching member list for Congress", cg)
    items, _ = paged("/member/congress/" + str(cg), lambda j: find_list(j, "members"),
                     lambda m: m.get("bioguideId"), max_pages=10)
    out = {}
    for m in items:
        mid = m.get("bioguideId")
        if not mid:
            continue
        terms = m.get("terms") or {}
        tl = terms.get("item") if isinstance(terms, dict) else terms
        chamber = ""
        if isinstance(tl, list) and tl and isinstance(tl[-1], dict):
            chamber = tl[-1].get("chamber", "") or ""
        st = m.get("state", "") or ""
        out[mid] = [m.get("district"), m.get("name", "") or "", STATES.get(st, st), chamber]
    return out


def update_photos(cgs):
    """Official portraits from Congress.gov (depiction.imageUrl), saved to members/photos.json as {bioguide: url}.
    Congress.gov keeps these up to date (new members and replaced portraits get a new URL), so the newest Congress is
    re-read on every run (about 3 requests); older Congresses are read only until each has been fetched once."""
    path = os.path.join(OUT, "members", "photos.json")
    store = load_json(path, {"v": 1, "done": [], "p": {}})
    newest = max(cgs)
    for cg in sorted(cgs):
        if cg != newest and cg in store.get("done", []):
            continue
        items, _ = paged("/member/congress/" + str(cg), lambda j: find_list(j, "members"),
                         lambda m: m.get("bioguideId"), max_pages=10)
        n = 0
        for m in items:
            u = ((m.get("depiction") or {}).get("imageUrl") or "").strip()
            if m.get("bioguideId") and u.startswith("https://"):
                store["p"][m["bioguideId"]] = u
                n += 1
        if cg not in store["done"] and items:
            store["done"].append(cg)
        log("Photos: Congress %d, %d portraits" % (cg, n))
    save_json(path, store)


def get_members(cg, force=False):
    if cg in MEMBERS and not force:
        return MEMBERS[cg]
    path = os.path.join(OUT, "members", "cache-%d.json" % cg)
    cached = None if force else load_json(path, None)
    if not cached or cached.get("v") != 2:
        cached = {"v": 2, "members": fetch_members(cg)}
        save_json(path, cached)
    MEMBERS[cg] = cached["members"]
    return MEMBERS[cg]


def district_of(members, bio, state):
    info = members.get(bio)
    d = info[0] if info else None
    if d in (None, 0, "0", "") and state in ATLARGE:
        return 1
    return d


def senator_id(members, state, first, last):
    """Senate XML has no Bioguide ID, so match on state + name against the member list."""
    L = nname(last)
    c = [i for i, v in members.items()
         if v[2] == state and nname((v[1] or "").split(",")[0]) == L]
    if len(c) > 1:
        s = [i for i in c if (members[i][3] or "").lower().startswith("sen")]
        c = s or c
    if len(c) > 1:
        f = nname(first)
        s = [i for i in c
             if nname(((members[i][1] or "").split(",")[-1].strip().split(" ") or [""])[0]) == f]
        c = s or c
    return c[0] if len(c) == 1 else "SEN-%s-%s" % (state, nname(last))


# ---------------------------------------------------------------- legacy migration
def migrate_legacy():
    """Moves votes saved by the first version (data/index.json, data/votes/*) into data/house/<congress>/."""
    old_idx = os.path.join(OUT, "index.json")
    if not os.path.exists(old_idx):
        return
    entries = load_json(old_idx, [])
    log("Migrating", len(entries), "saved votes to the new folder layout")
    by = {}
    for e in entries:
        cg = e["congress"]
        old_file = os.path.join(OUT, "votes", "%d-%d-%d.json" % (cg, e["session"], e["roll"]))
        d = load_json(old_file, None)
        if not d:
            continue
        d["chamber"] = "house"
        p = vote_path("house", cg, e["session"], e["roll"])
        save_vote(p, d)
        e2 = dict(e)
        e2["chamber"] = "house"
        e2["file"] = web(p)
        if "dY" not in e2:
            e2.update(tally(d["members"]))
        by.setdefault(cg, []).append(e2)
        try:
            os.remove(old_file)
        except OSError:
            pass
    for cg, lst in by.items():
        have = {(x["session"], x["roll"]) for x in load_index("house", cg)}
        idx = load_index("house", cg) + [x for x in lst if (x["session"], x["roll"]) not in have]
        save_index("house", cg, idx)
    for stale in [old_idx] + [os.path.join(OUT, f) for f in os.listdir(OUT)
                              if re.match(r"members-\d+\.json$", f)]:
        try:
            os.remove(stale)
        except OSError:
            pass
    try:
        os.rmdir(os.path.join(OUT, "votes"))
    except OSError:
        pass


# ---------------------------------------------------------------- House
def refresh_house_bills(cg, index, budget=40):
    """Congress.gov often publishes a House vote before it has filled in which bill it was on. Re-read recent votes that
    still have no bill (a few times each, for up to three weeks) and fill in the bill and amendment when they appear."""
    today = datetime.date.today()
    start, fixed = REQS, 0
    for e in sorted(index, key=lambda x: x.get("date") or "", reverse=True):
        if spent(start, budget):
            break
        if e.get("bill") or e.get("amendment") or (e.get("bc") or 0) >= 8:
            continue
        try:
            age = (today - datetime.date.fromisoformat((e.get("date") or "")[:10])).days
        except ValueError:
            continue
        if age > 21:
            continue
        e["bc"] = (e.get("bc") or 0) + 1
        j = get("/house-vote/%d/%d/%d" % (cg, e["session"], e["roll"]))
        R = (j or {}).get("houseRollCallVote") or {}
        bill = ((R.get("legislationType") or "") + " " + str(R.get("legislationNumber") or "")).strip()
        amend = ((R.get("amendmentType") or "") + " " + str(R.get("amendmentNumber") or "")).strip()
        if not (bill or amend):
            continue
        upd = {"bill": bill, "billUrl": R.get("legislationUrl"), "amendment": amend, "amendmentAuthor": R.get("amendmentAuthor")}
        if R.get("voteQuestion"):
            upd["question"] = R["voteQuestion"]
        if R.get("result"):
            upd["result"] = R["result"]
        d = load_vote(e.get("file", ""))
        if d:
            d.update(upd)
            save_vote(e["file"], d)
        e.update(upd)
        fixed += 1
    if fixed:
        note("House %d: filled in the bill for %d recent vote(s) that had none" % (cg, fixed))
    return fixed


def process_house(cg, max_new):
    members = get_members(cg)
    index = load_index("house", cg)
    have = {(e["session"], e["roll"]) for e in index}
    refreshed = False
    added = 0
    for ss in (1, 2):
        log("House", cg, "session", ss, "- listing votes")
        votes, _ = paged("/house-vote/%d/%d" % (cg, ss), lambda j: find_list(j, "houseRollCallVotes"),
                         lambda x: x.get("rollCallNumber"))
        log("  found", len(votes), "votes")
        for v in sorted(votes, key=lambda x: x.get("rollCallNumber") or 0):
            roll = v.get("rollCallNumber")
            if roll is None or (ss, roll) in have:
                continue
            if added >= max_new or time_up():
                break
            log("Vote", ss, roll)
            detail, first = paged("/house-vote/%d/%d/%d/members" % (cg, ss, roll),
                                  lambda j: ((j or {}).get("houseRollCallVoteMemberVotes") or {}).get("results", []),
                                  lambda m: m["bioguideID"], single=True)
            if not detail:
                continue  # not published yet; try again next run
            R = (first or {}).get("houseRollCallVoteMemberVotes", {})
            if any(m["bioguideID"] not in members for m in detail) and not refreshed:
                members = get_members(cg, force=True)
                refreshed = True
            rows = []
            for m in detail:
                rows.append({"id": m["bioguideID"], "first": m.get("firstName", ""),
                             "last": m.get("lastName", ""), "party": m.get("voteParty", ""),
                             "state": m["voteState"],
                             "district": district_of(members, m["bioguideID"], m["voteState"]),
                             "vote": m.get("voteCast", "")})
            bill = ((R.get("legislationType") or "") + " " + str(R.get("legislationNumber") or "")).strip()
            meta = {"chamber": "house", "congress": cg, "session": ss, "roll": roll,
                    "date": R.get("startDate") or v.get("startDate"),
                    "question": R.get("voteQuestion") or v.get("voteQuestion"),
                    "result": R.get("result") or v.get("result"),
                    "bill": bill, "billUrl": R.get("legislationUrl"),
                    "amendment": ((R.get("amendmentType") or "") + " " + str(R.get("amendmentNumber") or "")).strip(),
                    "amendmentAuthor": R.get("amendmentAuthor")}
            p = vote_path("house", cg, ss, roll)
            save_vote(p, dict(meta, members=rows))
            yes = sum(vkind(r["vote"]) == "Y" for r in rows)
            no = sum(vkind(r["vote"]) == "N" for r in rows)
            index.append(dict(meta, yes=yes, no=no, **tally(rows), file=web(p)))
            have.add((ss, roll))
            added += 1
            log("saved", web(p))
    for e in index:  # fill in party counts for votes saved by an older version
        if "dY" not in e:
            d = load_vote(e.get("file", ""))
            if d:
                e.update(tally(d["members"]))
    if index:
        refresh_house_bills(cg, index)
        save_index("house", cg, index)
    note("House %d: added %d new vote(s); %d total" % (cg, added, len(index)))


# ---------------------------------------------------------------- Senate
def norm_bill(s):
    """'H.R. 5371' -> 'HR 5371', 'S.J.Res. 132' -> 'SJRES 132', 'S.Amdt. 12' -> 'SAMDT 12'."""
    s = (s or "").strip()
    m = re.match(r"^([A-Za-z.\s]+?)\s*(\d[\w\-]*)$", s)
    if not m:
        return s
    return re.sub(r"[.\s]", "", m.group(1)).upper() + " " + m.group(2)


def parse_senate_date(s):
    s = re.sub(r"\s+", " ", (s or "").strip())
    for fmt in ("%B %d, %Y, %I:%M %p", "%B %d, %Y"):
        try:
            return datetime.datetime.strptime(s, fmt).isoformat()
        except ValueError:
            pass
    return s


def senate_root(raw):
    """Parse a senate.gov roll call page. senate.gov sometimes answers with an HTML 'not available' page
    instead of a 404, and a few vote files contain stray characters; reject the first and repair the second."""
    head = raw.lstrip()[:200].lower()
    if not (head.startswith(b"<?xml") or b"<roll_call_vote" in head):
        raise ValueError("senate.gov returned a page that is not vote data (the vote is probably not available)")
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        pass
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)", "&amp;", text)
    text = re.sub(r"^<\?xml[^>]*\?>", "", text.lstrip())
    return ET.fromstring(text)


def parse_senate(raw, cg, ss):
    root = senate_root(raw)

    def t(path, node=None):
        el = (node if node is not None else root).find(path)
        return (el.text or "").strip() if el is not None and el.text else ""

    roll = int(t("vote_number"))
    dtype, dnum, dname = t("document/document_type"), t("document/document_number"), t("document/document_name")
    if dtype == "PN" and dnum:
        bill = "PN" + dnum
    elif dname:
        bill = norm_bill(dname)
    elif dtype and dnum:
        bill = norm_bill(dtype + " " + dnum)
    else:
        bill = ""
    amend = norm_bill(t("amendment/amendment_number")) if t("amendment/amendment_number") else ""
    rows = []
    for m in root.findall("members/member"):
        rows.append({"first": t("first_name", m), "last": t("last_name", m),
                     "party": t("party", m), "state": t("state", m),
                     "vote": t("vote_cast", m), "district": None})
    tie = ""
    if t("tie_breaker/by_whom"):
        tie = (t("tie_breaker/by_whom") + ": " + t("tie_breaker/tie_breaker_vote")).strip(": ")
    meta = {"chamber": "senate", "congress": cg, "session": ss, "roll": roll,
            "date": parse_senate_date(t("vote_date")),
            "question": t("question") or t("vote_question_text"),
            "title": t("vote_title"), "result": t("vote_result"),
            "bill": bill, "billUrl": None, "amendment": amend, "amendmentAuthor": None,
            "majority": t("majority_requirement"), "tieBreaker": tie}
    return meta, rows


def process_senate(cg, max_new):
    members = get_members(cg)
    index = load_index("senate", cg)
    refreshed = False
    added = 0
    for ss in (1, 2):
        have = {e["roll"] for e in index if e["session"] == ss}
        top = max(have) if have else 0
        missing = [n for n in range(1, top + 1) if n not in have]
        log("Senate", cg, "session", ss, "- checking for new votes after", top)

        def numbers():
            for n in missing:
                yield n
            n = top
            while True:
                n += 1
                yield n

        misses = 0  # consecutive unavailable votes past the last known one
        for n in numbers():
            if added >= max_new or time_up():
                break
            url = "%s/vote%d%d/vote_%d_%d_%05d.xml" % (SENATE_BASE, cg, ss, cg, ss, n)
            raw = fetch_bytes(url)
            bad = None
            if raw is None:
                bad = "not found"
            else:
                try:
                    meta, rows = parse_senate(raw, cg, ss)
                    if not rows:
                        bad = "no member votes listed yet"
                except Exception as ex:
                    bad = "could not read (%s)" % ex
            if bad:
                if n <= top:
                    continue  # a gap that is still not available; it is retried on later runs
                misses += 1
                if raw is not None:
                    log("  Senate vote %d: %s" % (n, bad))
                if misses >= 3:
                    break  # three in a row past the last vote: we have reached the end
                continue
            misses = 0
            if any(r["state"] not in {v[2] for v in members.values()} for r in rows) and not refreshed:
                members = get_members(cg, force=True)
                refreshed = True
            for r in rows:
                r["id"] = senator_id(members, r["state"], r["first"], r["last"])
            p = vote_path("senate", cg, ss, meta["roll"])
            save_vote(p, dict(meta, members=rows))
            yes = sum(vkind(r["vote"]) == "Y" for r in rows)
            no = sum(vkind(r["vote"]) == "N" for r in rows)
            index.append(dict(meta, yes=yes, no=no, **tally(rows), file=web(p)))
            added += 1
            log("saved", web(p))
    if index:
        save_index("senate", cg, index)
    note("Senate %d: added %d new vote(s); %d total" % (cg, added, len(index)))


# ---------------------------------------------------------------- member statistics
def vote_codes(rows):
    """One character per member for this roll call.
    y/n   voted Yea/Nay with the majority of their own party
    Y/N   voted Yea/Nay against the majority of their own party
    a/b   Yea/Nay, but there is no party majority to compare with (tie, or independent)
    p     Present      m   Not Voting      -   not on the roll"""
    cnt = {"D": [0, 0], "R": [0, 0]}
    for m in rows:
        p = (m.get("party") or "").upper()
        k = vkind(m.get("vote"))
        if p in cnt and k in ("Y", "N"):
            cnt[p][0 if k == "Y" else 1] += 1
    maj = {p: ("Y" if c[0] > c[1] else "N" if c[1] > c[0] else None) for p, c in cnt.items()}
    out = {}
    for m in rows:
        p = (m.get("party") or "").upper()
        k = vkind(m.get("vote"))
        if k in ("Y", "N"):
            mj = maj.get(p)
            if mj:
                out[m["id"]] = k.lower() if k == mj else k
            else:
                out[m["id"]] = "a" if k == "Y" else "b"
        elif k == "P":
            out[m["id"]] = "p"
        elif k == "M":
            out[m["id"]] = "m"
        else:
            out[m["id"]] = "-"
    return out


def stats_of(s):
    return {"eligible": len(s) - s.count("-"), "missed": s.count("m"), "present": s.count("p"),
            "against": s.count("Y") + s.count("N"),
            "partyVotes": sum(s.count(c) for c in "yYnN")}


def maverick_of(s, votes, byroll, party):
    """Maverick score: on every roll call where the member voted against the majority of their own party,
    add (party members with the majority) minus (party members against). Independents have no party majority."""
    if party not in ("D", "R"):
        return 0
    a, b = ("dY", "dN") if party == "D" else ("rY", "rN")
    total = 0
    for i, ch in enumerate(s):
        if ch in "YN" and i < len(votes):
            v = byroll.get((votes[i][0], votes[i][1]))
            if v:
                total += abs(v.get(a, 0) - v.get(b, 0))
    return total


def touch_directory(dirmap, chamber, cg, rows):
    for m in rows:
        e = dirmap.setdefault(m["id"], {"id": m["id"], "c": {}})
        e["first"], e["last"] = m.get("first", ""), m.get("last", "")
        e["party"], e["state"], e["district"], e["chamber"] = m.get("party", ""), m.get("state", ""), m.get("district"), chamber
        c = e["c"].setdefault(str(cg), {})
        c.update({"chamber": chamber, "party": m.get("party", ""), "state": m.get("state", ""),
                  "district": m.get("district")})


def update_matrix(chamber, cg, dirmap):
    index = load_index(chamber, cg)
    if not index:
        return
    mpath = os.path.join(cdir(chamber, cg), "matrix.json")
    mx = load_json(mpath, {"votes": [], "members": {}})
    done = {(v[0], v[1]) for v in mx["votes"]}
    new = sorted((e for e in index if (e["session"], e["roll"]) not in done),
                 key=lambda e: (e["session"], e["roll"]))
    for e in new:
        d = load_vote(vote_path(chamber, cg, e["session"], e["roll"]))
        if not d:
            continue
        rows = d["members"]
        codes = vote_codes(rows)
        n = len(mx["votes"])
        for mid in codes:
            mx["members"].setdefault(mid, "-" * n)
        for mid in mx["members"]:
            mx["members"][mid] += codes.get(mid, "-")
        mx["votes"].append([e["session"], e["roll"]])
        touch_directory(dirmap, chamber, cg, rows)
    if new:
        save_json(mpath, mx)
    byroll = {(e["session"], e["roll"]): e for e in index}
    for mid, s in mx["members"].items():
        e = dirmap.get(mid)
        if e is not None:
            slot = e["c"].setdefault(str(cg), {"chamber": chamber})
            st = stats_of(s)
            st["maverick"] = maverick_of(s, mx["votes"], byroll, slot.get("party") or e.get("party"))
            slot.update(st)
    note("%s %d: statistics (missed votes, party-line votes, Maverick scores) cover %d votes and %d members" % (chamber.title(), cg, len(mx["votes"]), len(mx["members"])))


def write_congresses():
    found = {}
    for ch in ("house", "senate"):
        d = os.path.join(OUT, ch)
        if os.path.isdir(d):
            for name in os.listdir(d):
                if name.isdigit() and os.path.exists(os.path.join(d, name, "index.json")):
                    found.setdefault(int(name), []).append(ch)
    lst = [{"congress": c, "years": years_of(c), "chambers": [x for x in ("house", "senate") if x in chs]}
           for c, chs in sorted(found.items(), reverse=True)]
    if lst:
        save_json(os.path.join(OUT, "congresses.json"), {"latest": lst[0]["congress"], "congresses": lst})


# ---------------------------------------------------------------- sponsored / cosponsored legislation

def tracked_congresses(cgs):
    """Congresses worth keeping bill data for: those being updated this run plus every Congress already on the site."""
    keep = set(cgs)
    j = load_json(os.path.join(OUT, "congresses.json"), None) or {}
    for x in j.get("congresses", []):
        try:
            keep.add(int(x["congress"]))
        except (KeyError, ValueError, TypeError):
            pass
    return sorted(keep)


FINAL_DAYS = 14
LEG_FULL_DAYS = int(os.environ.get("LEG_FULL_DAYS", "30") or 30)


def congress_end(cg):
    """The Congress ends at noon on January 3 of the year after its second session."""
    return datetime.date(1789 + 2 * cg, 1, 3)


def slot_asof(old, cg):
    """The date this member's data for Congress cg was last read, or None if it never was."""
    if not old:
        return None
    slot = (old.get("congresses") or {}).get(str(cg))
    a = slot.get("asof") if slot else None
    if not a and (slot or cg in (old.get("tracked") or [])):
        a = old.get("updated")  # files saved by older versions of this script
    try:
        return datetime.date.fromisoformat(a) if a else None
    except (TypeError, ValueError):
        return None


def slot_final(asof, cg):
    """Data read at least FINAL_DAYS after a Congress ended can no longer change, so it is never read again."""
    return asof is not None and (asof - congress_end(cg)).days >= FINAL_DAYS


def legislation_due(e, old, keep, today, refresh_days, force):
    """None when this member needs nothing, else (rank, oldest date): rank 0 = a Congress never read,
    1 = a Congress being forced, 2 = a Congress still open to change and read more than refresh_days ago."""
    rank, oldest = None, today
    for cg in keep:
        if str(cg) not in e["c"]:
            continue
        a = slot_asof(old, cg)
        if a is None:
            r, a = 0, datetime.date.min
        elif cg in force and a < today:
            r = 1
        elif not slot_final(a, cg) and (today - a).days >= refresh_days:
            r = 2
        else:
            continue
        rank = r if rank is None else min(rank, r)
        oldest = min(oldest, a)
    return None if rank is None else (rank, oldest)


def update_legislation(dirmap, keep, budget, refresh_days, force=()):
    """One pair of requests per member returns their whole history, so a member is only read when one of their
    Congresses has never been read, is being forced (a manual backfill run), or is still open to change and stale."""
    if budget <= 0:
        return
    today = datetime.date.today()
    force = set(force)
    ids = [e for e in dirmap.values() if BIOGUIDE.match(e["id"]) and any(str(c) in e["c"] for c in keep)]
    due = []
    for e in ids:
        old = load_json(os.path.join(OUT, "legislation", e["id"] + ".json"), None)
        d = legislation_due(e, old, keep, today, refresh_days, force)
        if d:
            due.append((d, e))
    due.sort(key=lambda t: (t[0], t[1]["id"]))
    todo = [e for _, e in due]
    by = {0: 0, 1: 0, 2: 0}
    for d, _ in due:
        by[d[0]] += 1
    log("Legislation: %d member(s) in the Congresses kept; %d need requests (%d never read for some Congress, %d forced, %d refreshes of Congresses still open)."
        % (len(ids), len(todo), by[0], by[1], by[2]))
    log("  Congresses whose data was read at least %d days after they ended are final and are skipped%s."
        % (FINAL_DAYS, " (forcing: " + ", ".join(map(str, sorted(force))) + ")" if force else ""))
    log("  Each member needs requests for sponsored and cosponsored bills; this run may use up to %d requests, so at most %d member(s) can be done (each needs at least 2 requests)." % (budget, min(len(todo), budget // 2)))
    start = REQS
    done = 0
    tot = {"sponsored": 0, "cosponsored": 0}
    for e in todo:
        if spent(start, budget):
            log("  Legislation: request budget reached (%d); the remaining %d member(s) will be done on later runs." % (budget, len(todo) - done))
            break
        f = os.path.join(OUT, "legislation", e["id"] + ".json")
        prev = load_json(f, None) or {}
        mine = [cg for cg in keep if str(cg) in e["c"]]
        data = {"updated": today.isoformat(),
                "tracked": sorted(set(prev.get("tracked") or []) | set(mine)),
                "congresses": dict(prev.get("congresses") or {})}
        # Incremental read: the lists come newest first, so when every Congress we keep for this member was read in full
        # recently, only the first page or two are needed (stop once a page reaches a bill already saved). A full read of
        # everything is done for new members, new Congresses, forced backfills, and every LEG_FULL_DAYS days.
        def due_full(cg):
            sl = (prev.get("congresses") or {}).get(str(cg)) or {}
            if cg in force or not sl.get("full"):
                return True
            try:
                return (today - datetime.date.fromisoformat(sl["full"])).days >= LEG_FULL_DAYS
            except ValueError:
                return True
        full = any(due_full(cg) for cg in mine)
        for cg in mine:
            old_slot = (prev.get("congresses") or {}).get(str(cg)) or {}
            if full or not old_slot:
                data["congresses"][str(cg)] = {"sponsored": [], "cosponsored": [], "sponsored_amdt": [], "cosponsored_amdt": [], "asof": today.isoformat(), "full": today.isoformat()}
            else:
                data["congresses"][str(cg)] = {"sponsored": [x for x in old_slot.get("sponsored") or [] if good_bill(x)], "cosponsored": [x for x in old_slot.get("cosponsored") or [] if good_bill(x)],
                                               "sponsored_amdt": list(old_slot.get("sponsored_amdt") or []), "cosponsored_amdt": list(old_slot.get("cosponsored_amdt") or []),
                                               "asof": today.isoformat(), "full": old_slot.get("full")}
        try:
            for kind, k in (("sponsored", "sponsoredLegislation"), ("cosponsored", "cosponsoredLegislation")):
                known = {}
                for cg in mine:
                    for it in data["congresses"][str(cg)][kind]:
                        known[(cg, it.get("type"), str(it.get("number")))] = it
                offset, seen, pages = 0, set(), 0
                while True:
                    j = get("/member/%s/%s-legislation" % (e["id"], kind), offset=offset)
                    page = find_list(j, k) if j else []
                    pages += 1
                    def ident(x):
                        if good_bill(x):
                            return (x.get("congress"), x.get("type"), str(x.get("number")))
                        return (x.get("congress"), x.get("url") or "", x.get("title") or "", x.get("introducedDate") or "")
                    fresh = [x for x in page if ident(x) not in seen]
                    seen.update(ident(x) for x in fresh)
                    tot[kind] += len(fresh)
                    unknown, hit = 0, False
                    for x in fresh:
                        cg = x.get("congress")
                        if cg not in mine:
                            continue
                        if not good_bill(x):
                            am = amend_item(x)
                            lst = data["congresses"][str(cg)].setdefault(kind + "_amdt", [])
                            if am not in lst:
                                lst.append(am)
                            if not PROBED["amdt"]:
                                PROBED["amdt"] = True
                                save_json(os.path.join(OUT, "probe", "legislation-amendment.json"), {"kind": kind, "member": e["id"], "raw": x, "saved_as": am})
                            continue
                        item = {"type": x.get("type"), "number": str(x.get("number")),
                                "title": (x.get("title") or "")[:300],
                                "date": x.get("introducedDate")}
                        la = x.get("latestAction") or {}
                        lm = LAW_RE.search(la.get("text") or "")
                        if lm:
                            item["law"] = lm.group(2)
                            item["lawDate"] = la.get("actionDate")
                        key = (cg, item["type"], item["number"])
                        slot = data["congresses"][str(cg)][kind]
                        if key in known:
                            hit = True
                            slot[slot.index(known[key])] = item
                        else:
                            slot.append(item)
                            unknown += 1
                        known[key] = item
                    if len(page) < 250 or not fresh:
                        break
                    if not full:
                        ds = [x.get("introducedDate") for x in fresh if x.get("introducedDate")]
                        newest_first = len(ds) < 2 or ds[0] >= ds[-1]
                        if newest_first and (hit or unknown == 0):
                            break
                    offset += 250
                    if pages >= 40:
                        break
        except Exception as ex:
            log("  legislation failed for", e["id"], ex)
            continue
        for slot in data["congresses"].values():
            for kind in ("sponsored", "cosponsored"):
                slot[kind].sort(key=lambda x: x.get("date") or "", reverse=True)
        save_json(f, data)
        done += 1
        if done % 10 == 0 or done == len(todo):
            log("  Legislation progress: %d of %d member(s) refreshed | %d sponsored and %d cosponsored bills read | %d of %d requests used | elapsed %s"
                % (done, len(todo), tot["sponsored"], tot["cosponsored"], REQS - start, budget, elapsed()))
    note("Legislation: read sponsored and cosponsored bills for %d member(s) using %d requests (%d sponsored and %d cosponsored bills read); %d still waiting"
         % (done, REQS - start, tot["sponsored"], tot["cosponsored"], len(todo) - done))


PROBED = {"amdt": False}


def good_bill(x):
    """A real bill reference has a bill type and a numeric number. The API sometimes returns entries without them."""
    return bool(isinstance(x, dict) and x.get("type") and str(x.get("number") or "").isdigit())


def amend_item(x):
    """Entries in a member's sponsored/cosponsored list that are not bills (amendments carry no bill type or number).
    Keep whatever identifies them so an amendments tab can be built later."""
    url = x.get("url") or ""
    m = re.search(r"/amendment/\d+/([A-Za-z]+)/(\d+)", url)
    t = (m.group(1).upper() if m else str(x.get("type") or "")).replace("NONE", "")
    n = m.group(2) if m else (str(x.get("number") or x.get("amendmentNumber") or "") if str(x.get("number") or "").isdigit() or x.get("amendmentNumber") else "")
    it = {"type": t, "number": n, "title": (x.get("title") or x.get("description") or x.get("purpose") or "")[:300],
          "date": x.get("introducedDate") or x.get("dateSubmitted") or x.get("submittedDate") or ""}
    la = x.get("latestAction") or {}
    if la.get("text"):
        it["action"] = (la.get("text") or "")[:200]
        it["actionDate"] = la.get("actionDate")
    if url:
        it["url"] = url.split("?")[0]
    return it


def migrate_amendments():
    """Earlier runs saved these non-bill entries in the bill lists as "None" bills. Move them into separate amendment
    lists (nothing is deleted) so they stop counting as bills."""
    base = os.path.join(OUT, "legislation")
    moved = 0
    for fn in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        if not fn.endswith(".json"):
            continue
        f = os.path.join(base, fn)
        d = load_json(f, None)
        if not d:
            continue
        changed = False
        for slot in (d.get("congresses") or {}).values():
            for kind in ("sponsored", "cosponsored"):
                items = slot.get(kind) or []
                bad = [x for x in items if not good_bill(x)]
                if not bad:
                    continue
                am = slot.setdefault(kind + "_amdt", [])
                for x in bad:
                    it = {"type": "", "number": "", "title": (x.get("title") or "")[:300], "date": x.get("date") or ""}
                    if it not in am:
                        am.append(it)
                slot[kind] = [x for x in items if good_bill(x)]
                moved += len(bad)
                changed = True
        if changed:
            save_json(f, d)
    if moved:
        note("Legislation: moved %d amendment entr%s out of the bill lists" % (moved, "y" if moved == 1 else "ies"))


def apply_counts(dirmap, cgs):
    """Copy sponsored / cosponsored totals from each member's legislation file into the directory."""
    n = 0
    for e in dirmap.values():
        d = load_json(os.path.join(OUT, "legislation", e["id"] + ".json"), None)
        if not d:
            continue
        for cg in cgs:
            c = e["c"].get(str(cg))
            slot = d.get("congresses", {}).get(str(cg))
            if c is None:
                continue
            c["sponsored"] = len(slot["sponsored"]) if slot else 0
            c["cosponsored"] = len(slot["cosponsored"]) if slot else 0
            n += 1
    log("Legislation counts saved for %d member/Congress pair(s)." % n)
# ---------------------------------------------------------------- CRS bill summaries (bulk)
SUMCHUNK = 250


def plain_text(html_text, limit=0):
    """CRS summaries come as HTML; keep paragraphs and list items as plain text lines."""
    t = re.sub(r"(?i)</(p|li|div|h\d)>|<br\s*/?>", "\n", html_text or "")
    t = re.sub(r"(?s)<[^>]+>", "", t)
    t = html.unescape(t)
    t = "\n".join(re.sub(r"[ \t ]+", " ", ln).strip() for ln in t.split("\n"))
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    if limit and len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return t


def snippet(text, limit=150):
    """The first sentence or so of a summary, for the bill lists."""
    t = re.sub(r"\s+", " ", text or "").strip()
    t = re.sub(r"^(This (bill|joint resolution|resolution|concurrent resolution)|The bill)\s+", "", t)
    t = t[:1].upper() + t[1:]
    if len(t) <= limit:
        return t
    cut = t[:limit]
    m = re.search(r"^(.{40,}?[.;])\s", t[:limit + 60])
    if m and len(m.group(1)) <= limit + 40:
        return m.group(1)
    return cut.rsplit(" ", 1)[0].rstrip(",;:") + "…"


def update_summaries(cgs, budget):
    """data/summaries/{cg}/{TYPE}-{k}.json (250 bill numbers per file): {number: {t, d, a, u}} holding the newest CRS
    summary of each bill. The bulk /summaries/{congress} endpoint returns 250 summaries per request, so a whole Congress
    takes a few dozen requests. It only returns recent items unless fromDateTime is given, so each Congress remembers
    how far it has read (meta.json 'through') and carries on from there."""
    if budget <= 0:
        return
    start_reqs = REQS
    for cg in sorted(cgs, reverse=True):
        base = os.path.join(OUT, "summaries", str(cg))
        meta = load_json(os.path.join(base, "meta.json"), {})
        through = meta.get("through")
        today = datetime.date.today()
        if through and (today - congress_end(cg)).days >= FINAL_DAYS and meta.get("final"):
            continue
        frm = through or datetime.date(1789 + 2 * (cg - 1), 1, 1).isoformat() + "T00:00:00Z"
        to = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        offset, got, chunks, last, finished = 0, 0, {}, through, False
        while not spent(start_reqs, budget):
            try:
                j = get("/summaries/%d" % cg, fromDateTime=frm, toDateTime=to, sort="updateDate asc", offset=offset)
            except Exception as ex:
                log("  summaries for Congress %d failed: %s" % (cg, ex))
                break
            page = find_list(j, "summaries")
            for x in page:
                b = x.get("bill") or {}
                ty, n = (b.get("type") or "").upper(), str(b.get("number") or "")
                if not ty or not n.isdigit():
                    continue
                key = (ty, (int(n) - 1) // SUMCHUNK)
                if key not in chunks:
                    chunks[key] = load_json(os.path.join(base, "%s-%d.json" % key), {})
                row = {"t": plain_text(x.get("text")), "d": x.get("actionDate") or "", "a": x.get("actionDesc") or "",
                       "u": x.get("updateDate") or ""}
                if row["t"]:
                    old = chunks[key].get(n)
                    if not old or (row["u"] or "") >= (old.get("u") or ""):
                        chunks[key][n] = row
                        got += 1
                if x.get("updateDate"):
                    last = x["updateDate"]
            if len(page) < 250:
                finished = True
                break
            offset += 250
        for (ty, k), rows in chunks.items():
            save_json(os.path.join(base, "%s-%d.json" % (ty, k)), rows)
        if last:
            meta = {"through": last, "updated": today.isoformat(), "complete": finished}
            meta["final"] = bool(finished and (today - congress_end(cg)).days >= FINAL_DAYS)
            save_json(os.path.join(base, "meta.json"), meta)
        note("Summaries: Congress %d, %d summary(ies) saved%s" % (cg, got, "" if finished else " (more on the next run)"))
        if spent(start_reqs, budget):
            log("  Summaries: request budget reached (%d); the rest will be read on later runs." % budget)
            break


def summary_snippets(cg, rows):
    """Add the first-sentence snippet 'm' to bill-list rows from the saved summaries."""
    cache = {}
    for r in rows:
        key = (r["y"], (r["n"] - 1) // SUMCHUNK)
        if key not in cache:
            cache[key] = load_json(os.path.join(OUT, "summaries", str(cg), "%s-%d.json" % key), {})
        s = cache[key].get(str(r["n"]))
        if s and s.get("t"):
            r["m"] = snippet(s["t"])


# ---------------------------------------------------------------- bill lists (built from members' sponsored/cosponsored files)
BILLTITLES = {}
CHUNK = 2000


def pcode_of(p):
    p = (p or "").upper()
    return p if p in ("D", "R") else "I"


def update_new_bills(dirmap, cg, budget):
    """Newly introduced bills show up on the site as soon as Congress.gov lists them, without waiting for the sponsor's own
    bill list to be refreshed. Reads the newest-changed bills (1 request), then for each bill not yet known fetches its
    title, introduction date and sponsor (1 request) and its cosponsors (1 request). Saved in billlist/{cg}/extra.json,
    which build_bills merges in; once a member's own list has the bill, the member data wins."""
    if budget <= 0:
        return
    base = os.path.join(OUT, "billlist", str(cg))
    path = os.path.join(base, "extra.json")
    extra = load_json(path, {})
    known = set(extra)
    meta = load_json(os.path.join(base, "meta.json"), {})
    for ty, ks in (meta.get("chunks") or {}).items():
        for k in ks:
            for r in load_json(os.path.join(base, "%s-%d.json" % (ty, k)), []):
                known.add(ty + " " + str(r.get("n")))
    pcode = {}
    for e in dirmap.values():
        c = e["c"].get(str(cg))
        if c is not None:
            pcode[e["id"]] = pcode_of(c.get("party") or e.get("party"))
    left = budget
    today = datetime.date.today()

    def cosponsors(t, n):
        out, off = [], 0
        while True:
            j = get("/bill/%d/%s/%s/cosponsors" % (cg, t, n), offset=off)
            rows = (j or {}).get("cosponsors") or []
            for c in rows:
                if c.get("bioguideId") and not c.get("sponsorshipWithdrawnDate"):
                    out.append([c["bioguideId"], (c.get("sponsorshipDate") or "")[:10]])
            if len(rows) < 250:
                return out
            off += 250

    # cosponsors keep arriving in the first days: re-check recent extras
    for key, r in list(extra.items()):
        try:
            age = (today - datetime.date.fromisoformat(r.get("d") or "1900-01-01")).days
        except ValueError:
            age = 999
        if age <= 5 and left > 0:
            t, n = split_bill(key)
            left -= 1
            r["cos"] = cosponsors(t, n)
    j = get("/bill/%d" % cg, sort="updateDate desc", limit=250)
    added = 0
    for b in (j or {}).get("bills") or []:
        ty, n = (b.get("type") or "").upper(), str(b.get("number") or "")
        key = ty + " " + n
        if not n.isdigit() or key in known or left < 2:
            continue
        d = get("/bill/%d/%s/%s" % (cg, ty.lower(), n))
        left -= 1
        bill = (d or {}).get("bill") or {}
        sp = (bill.get("sponsors") or [{}])[0]
        r = {"y": ty, "n": int(n), "t": (bill.get("title") or b.get("title") or "")[:400],
             "d": (bill.get("introducedDate") or "")[:10], "s": sp.get("bioguideId") or "",
             "sp": pcode_of(sp.get("party")) if sp.get("party") else pcode.get(sp.get("bioguideId"), "I")}
        r["cos"] = cosponsors(ty.lower(), n)
        left -= 1
        extra[key] = r
        added += 1
    save_json(path, extra)
    note("New bills: Congress %d, %d new bill(s) added from the newest-changed list, %d request(s) left" % (cg, added, left))


def build_bills(dirmap, cgs):
    """data/billlist/{cg}/: every bill any tracked member sponsored, with cosponsor counts by party.
    recent.json (newest 400), {TYPE}-{k}.json chunks of 2000 bill numbers, and meta.json."""
    for cg in cgs:
        bills, cos, cosids = {}, {}, {}
        for e in dirmap.values():
            c = e["c"].get(str(cg))
            if c is None:
                continue
            d = load_json(os.path.join(OUT, "legislation", e["id"] + ".json"), None)
            slot = ((d or {}).get("congresses") or {}).get(str(cg))
            if not slot:
                continue
            p = pcode_of(c.get("party") or e.get("party"))
            for x in slot.get("sponsored", []):
                if not x.get("type") or not str(x.get("number") or "").isdigit():
                    continue
                key = x["type"] + " " + str(x["number"])
                r = {"y": x["type"], "n": int(x["number"]), "t": x.get("title") or "", "d": x.get("date") or "", "s": e["id"], "sp": p}
                if x.get("law"):
                    r["l"] = x["law"]
                    r["ld"] = x.get("lawDate") or ""
                bills[key] = r
            for x in slot.get("cosponsored", []):
                if not good_bill(x):
                    continue
                key = (x.get("type") or "") + " " + str(x.get("number"))
                cc = cos.setdefault(key, [0, 0, 0])
                cc[{"D": 0, "R": 1}.get(p, 2)] += 1
                cosids.setdefault(key, []).append([e["id"], x.get("date") or ""])
        extra = load_json(os.path.join(OUT, "billlist", str(cg), "extra.json"), {})
        pmap = {e["id"]: pcode_of((e["c"].get(str(cg)) or {}).get("party") or e.get("party")) for e in dirmap.values()}
        for key, x in extra.items():
            if key not in bills:
                bills[key] = {"y": x["y"], "n": x["n"], "t": x.get("t") or "", "d": x.get("d") or "", "s": x.get("s") or "", "sp": x.get("sp") or "I"}
            if key not in cos:
                for cid, cdate in x.get("cos") or []:
                    cc = cos.setdefault(key, [0, 0, 0])
                    cc[{"D": 0, "R": 1}.get(pmap.get(cid, "I"), 2)] += 1
                    cosids.setdefault(key, []).append([cid, cdate])
        for key, cc in cos.items():
            r = bills.get(key)
            if r:
                for i, nm in enumerate(("cd", "cr", "ci")):
                    if cc[i]:
                        r[nm] = cc[i]
        BILLTITLES[cg] = {k: r["t"] for k, r in bills.items() if r["t"]}
        base = os.path.join(OUT, "billlist", str(cg))
        groups = {}
        for r in bills.values():
            groups.setdefault((r["y"], (r["n"] - 1) // CHUNK), []).append(r)
        chunks = {}
        summary_snippets(cg, bills.values())
        for (ty, k), rows in groups.items():
            rows.sort(key=lambda r: r["n"])
            save_json(os.path.join(base, "%s-%d.json" % (ty, k)), rows)
            cmap = {str(r["n"]): cosids[r["y"] + " " + str(r["n"])] for r in rows if (r["y"] + " " + str(r["n"])) in cosids}
            if cmap:
                save_json(os.path.join(base, "cos-%s-%d.json" % (ty, k)), cmap)
            chunks.setdefault(ty, []).append(k)
        recent = sorted(bills.values(), key=lambda r: (r["d"], r["n"]), reverse=True)[:400]
        save_json(os.path.join(base, "recent.json"), recent)
        per_day = {}
        for r in bills.values():
            if r.get("d"):
                per_day[r["d"]] = per_day.get(r["d"], 0) + 1
        save_json(os.path.join(base, "intro.json"), {"days": dict(sorted(per_day.items()))})
        expected = None
        j = get("/bill/%d" % cg, limit=1)
        if j:
            expected = (j.get("pagination") or {}).get("count")
        save_json(os.path.join(base, "meta.json"), {
            "updated": datetime.date.today().isoformat(), "total": len(bills), "expected": expected,
            "chunks": {k: sorted(v) for k, v in chunks.items()}, "chunk": CHUNK})
        note("Bill list: Congress %d has %d bill(s) collected%s" % (cg, len(bills), " of %s" % expected if expected else ""))



# ---------------------------------------------------------------- bill and amendment titles
def split_bill(key):
    m = re.match(r"^([A-Za-z]+)\s+(\d[\w\-]*)$", (key or "").strip())
    return (m.group(1).lower(), m.group(2)) if m else (None, None)


def update_titles(cgs, budget):
    """data/bills/{cg}.json: title of every bill and the purpose of every amendment that a saved roll call refers to.
    Newest votes first; only items not already cached are requested (up to `budget` requests)."""
    if budget <= 0:
        note("Titles skipped (TITLE_BUDGET is 0)")
        return
    left = budget
    for cg in cgs:
        path = os.path.join(OUT, "bills", "%d.json" % cg)
        cache = load_json(path, {"bills": {}, "amendments": {}})
        cache.setdefault("bills", {})
        cache.setdefault("amendments", {})
        for k, t in (BILLTITLES.get(cg) or {}).items():
            if k not in cache["bills"] or not cache["bills"][k].get("t"):
                cache["bills"][k] = {"t": t[:400]}
        want_b, want_a = [], []
        for ch in ("house", "senate"):
            idx = load_json(os.path.join(OUT, ch, str(cg), "index.json"), [])
            for v in sorted(idx, key=lambda x: (x.get("date") or ""), reverse=True):
                b, a = (v.get("bill") or "").strip(), (v.get("amendment") or "").strip()
                if b and b not in cache["bills"] and b not in want_b:
                    want_b.append(b)
                if a and a not in cache["amendments"] and a not in want_a:
                    want_a.append(a)
        got = 0
        for key in want_a:
            if left <= 0:
                break
            t, n = split_bill(key)
            if not t:
                cache["amendments"][key] = {}
                continue
            left -= 1
            j = get("/amendment/%d/%s/%s" % (cg, t, n))
            am = (j or {}).get("amendment") or {}
            ab = am.get("amendedBill") or {}
            if j is None:
                cache["amendments"][key] = {}
            else:
                cache["amendments"][key] = {"p": (am.get("purpose") or am.get("description") or "")[:400],
                                            "to": ((ab.get("type") or "") + " " + str(ab.get("number") or "")).strip(),
                                            "tt": (ab.get("title") or "")[:300]}
            got += 1
        for key in want_b:
            if left <= 0:
                break
            t, n = split_bill(key)
            if not t:
                cache["bills"][key] = {}
                continue
            left -= 1
            j = get("/bill/%d/%s/%s" % (cg, t, n))
            if j is None:
                cache["bills"][key] = {}
            else:
                cache["bills"][key] = {"t": ((j.get("bill") or {}).get("title") or "")[:400]}
            got += 1
        save_json(path, cache)
        remaining = len([k for k in want_b if k not in cache["bills"]]) + len([k for k in want_a if k not in cache["amendments"]])
        note("Titles: Congress %d, %d looked up this run, %d still to look up" % (cg, got, remaining))



# ---------------------------------------------------------------- committees and their bills
def bill_key(ty, n):
    return "%s %s" % (str(ty or "").upper(), n)


def save_chunked(base, mapping, size=SUMCHUNK):
    """Group {'HR 5': value} into {TYPE}-{k}.json files of `size` bill numbers: {'5': value}."""
    groups = {}
    for key, val in mapping.items():
        ty, _, n = key.partition(" ")
        if not n.isdigit():
            continue
        groups.setdefault((ty, (int(n) - 1) // size), {})[n] = val
    for (ty, k), rows in groups.items():
        save_json(os.path.join(base, "%s-%d.json" % (ty, k)), rows)
    return len(groups)


def update_committees(cgs, budget, refresh_days=5):
    """Committee lists per Congress, then the bills referred to each committee (one request chain per committee covers
    every Congress at once). Files: data/committees/{cg}.json (committee list), data/committees/bills/{code}.json,
    and data/committees/{cg}/{TYPE}-{k}.json (committee codes of each bill) for the bill pages."""
    if budget <= 0:
        return
    start = REQS
    today = datetime.date.today()
    latest = max(cgs)
    lists = {}
    for cg in sorted(cgs, reverse=True):
        path = os.path.join(OUT, "committees", "%d.json" % cg)
        old = load_json(path, {})
        if old.get("committees") and (cg != latest or old.get("updated") == today.isoformat()):
            lists[cg] = old["committees"]
            continue
        got, offset = [], 0
        while not spent(start, budget):
            try:
                j = get("/committee/%d" % cg, offset=offset)
            except Exception as ex:
                log("  committee list for Congress %d failed: %s" % (cg, ex))
                break
            page = find_list(j, "committees")
            for x in page:
                if x.get("systemCode"):
                    got.append({"c": x["systemCode"].lower(), "n": x.get("name") or "", "ch": (x.get("chamber") or "").lower(),
                                "ty": x.get("committeeTypeCode") or x.get("type") or "",
                                "p": ((x.get("parent") or {}).get("systemCode") or "").lower()})
            if len(page) < 250:
                break
            offset += 250
        if got:
            save_json(path, {"congress": cg, "updated": today.isoformat(), "committees": got})
            lists[cg] = got
        elif old.get("committees"):
            lists[cg] = old["committees"]
    allc = {}
    for cg, cl in lists.items():
        for c in cl:
            allc.setdefault(c["c"], dict(c, cgs=[]))["cgs"].append(cg)
    todo = []
    for code, c in allc.items():
        f = os.path.join(OUT, "committees", "bills", code + ".json")
        old = load_json(f, None)
        if old is None:
            todo.append((0, "", code))
        elif latest in c["cgs"]:
            try:
                age = (today - datetime.date.fromisoformat(old.get("updated", "2000-01-01"))).days
            except ValueError:
                age = 999
            if age >= refresh_days:
                todo.append((1, old.get("updated", ""), code))
    todo.sort()
    log("Committees: %d committee(s) known; %d need their bill lists read." % (len(allc), len(todo)))
    done = 0
    for _, _, code in todo:
        if spent(start, budget):
            log("  Committees: request budget reached (%d); the remaining %d committee(s) will be done on later runs." % (budget, len(todo) - done))
            break
        c = allc[code]
        ch = c["ch"] if c["ch"] in ("house", "senate", "joint") else "house"
        per = {}
        ok, offset = True, 0
        while True:
            try:
                j = get("/committee/%s/%s/bills" % (ch, code), offset=offset)
            except Exception as ex:
                log("  committee %s bills failed: %s" % (code, ex))
                ok = False
                break
            if j is None:
                break
            body = j.get("committee-bills") if isinstance(j.get("committee-bills"), dict) else j
            page = find_list(body, "bills")
            for x in page:
                cg = x.get("congress")
                ty = x.get("type") or x.get("billType")
                if cg in cgs and ty and x.get("number") is not None:
                    per.setdefault(str(cg), []).append(bill_key(ty, x["number"]))
            if len(page) < 250 or offset >= 10000:
                break
            offset += 250
        if ok:
            save_json(os.path.join(OUT, "committees", "bills", code + ".json"), {"updated": today.isoformat(), "bills": per})
            done += 1
    rebuild_committee_lookup(cgs, lists)
    note("Committees: %d committee(s) known, bill lists read for %d this run (%d requests)" % (len(allc), done, REQS - start))


def rebuild_committee_lookup(cgs, lists=None):
    """Per-Congress bill -> committees lookup for the bill pages, and the bill counts for the committee list."""
    for cg in cgs:
        if lists is None or cg not in lists:
            d0 = load_json(os.path.join(OUT, "committees", "%d.json" % cg), None)
            cl = (d0 or {}).get("committees") or []
        else:
            cl = lists[cg]
        rows = {}
        bdir = os.path.join(OUT, "committees", "bills")
        codes = sorted(set([c["c"] for c in cl]) | set(fn[:-5] for fn in (os.listdir(bdir) if os.path.isdir(bdir) else []) if fn.endswith(".json")))
        for code in codes:
            j = load_json(os.path.join(bdir, code + ".json"), None)
            for key in ((j or {}).get("bills") or {}).get(str(cg), []):
                rows.setdefault(key, []).append(code)
        if rows:
            save_chunked(os.path.join(OUT, "committees", str(cg)), rows)
    for cg in cgs:
        f = os.path.join(OUT, "committees", "%d.json" % cg)
        d = load_json(f, None)
        if d and d.get("committees"):
            counts = {}
            for c in d["committees"]:
                j = load_json(os.path.join(OUT, "committees", "bills", c["c"] + ".json"), None)
                if j is not None:
                    counts[c["c"]] = len((j.get("bills") or {}).get(str(cg), []))
            d["counts"] = counts
            save_json(f, d)


def merge_action_committees(cgs):
    """The committee bill lists from the API are often incomplete. A bill's action history names the committees it was
    referred to, so those are folded in: data/billdetail rows keep them under "c", and they are added to
    data/committees/bills/{code}.json before the lookup files are rebuilt."""
    today = datetime.date.today()
    added = 0
    for cg in cgs:
        base = os.path.join(OUT, "billdetail", str(cg))
        if not os.path.isdir(base):
            continue
        byc = {}
        for fn in sorted(os.listdir(base)):
            m = re.match(r"^([A-Z]+)-\d+\.json$", fn)
            if not m:
                continue
            for n, d in load_json(os.path.join(base, fn), {}).items():
                for code in d.get("c") or []:
                    byc.setdefault(code, []).append(bill_key(m.group(1), n))
        for code, keys in byc.items():
            f = os.path.join(OUT, "committees", "bills", code + ".json")
            j = load_json(f, None) or {"updated": "2000-01-01", "bills": {}}
            have = set((j.get("bills") or {}).get(str(cg), []))
            new = [k for k in keys if k not in have]
            if new:
                j.setdefault("bills", {})[str(cg)] = sorted(have | set(new))
                save_json(f, j)
                added += len(new)
    if added:
        rebuild_committee_lookup(cgs)
    note("Committees: %d bill-to-committee link(s) added from bill action histories" % added)


# ---------------------------------------------------------------- bill actions and subjects (bills that moved)
def bill_targets(cg, scope="all"):
    """Bills to read details for. Priority 0-2 are the bills that moved (became law, had a roll call vote, were covered in
    a hearing). With scope "all" every collected bill is included too, at priority 3."""
    pri = {}
    for ch in ("house", "senate"):
        for v in load_json(os.path.join(OUT, ch, str(cg), "index.json"), []):
            b = (v.get("bill") or "").strip()
            m = re.match(r"^([A-Z]+)\s*(\d+)$", b.upper().replace(".", ""))
            if m and m.group(1) != "PN":
                pri[bill_key(m.group(1), m.group(2))] = min(pri.get(bill_key(m.group(1), m.group(2)), 9), 1)
    for l in (load_json(os.path.join(OUT, "laws", "%d.json" % cg), {}) or {}).get("laws", []):
        if l.get("type") and l.get("number") is not None:
            pri[bill_key(l["type"], l["number"])] = 0
    for k in (load_json(os.path.join(OUT, "hearings", "%d-index.json" % cg), {}) or {}):
        if not k.startswith("PN"):
            pri.setdefault(k, 2)
    if scope == "all":
        base = os.path.join(OUT, "billlist", str(cg))
        for fn in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            if fn in ("meta.json", "recent.json", "intro.json") or not fn.endswith(".json"):
                continue
            for r in load_json(os.path.join(base, fn), []):
                if isinstance(r, dict) and r.get("y") and r.get("n") is not None:
                    pri.setdefault(bill_key(r["y"], r["n"]), 3)
    return pri


def update_bill_details(cgs, budget, refresh_days=7, scope="all", other_refresh_days=30):
    """data/billdetail/{cg}/{TYPE}-{k}.json: {number: {a: actions, s: legislative subjects, p: policy area, f: date read}}.
    Actions carry recordedVotes, which is how voice votes and roll calls are tied to a bill. Two or more requests per bill."""
    if budget <= 0:
        return
    start = REQS
    today = datetime.date.today()
    for cg in sorted(cgs, reverse=True):
        base = os.path.join(OUT, "billdetail", str(cg))
        targets = bill_targets(cg, scope)
        final_cg = (today - congress_end(cg)).days >= FINAL_DAYS
        chunks = {}

        def chunk_of(ty, n):
            k = (ty, (int(n) - 1) // SUMCHUNK)
            if k not in chunks:
                chunks[k] = load_json(os.path.join(base, "%s-%d.json" % k), {})
            return chunks[k]
        todo = []
        for key, p in targets.items():
            ty, _, n = key.partition(" ")
            have = chunk_of(ty, n).get(n)
            moved = p < 3
            if have is None:
                todo.append((0 if moved else 2, "", key))
            elif "c" not in have:
                todo.append((1 if moved else 3, "", key))
            elif not (final_cg and str(have.get("f") or "") >= congress_end(cg).isoformat()):
                fdate = str(have.get("f") or "")
                try:
                    age = (today - datetime.date.fromisoformat(fdate)).days
                except ValueError:
                    age = 9999
                if age >= (refresh_days if moved else other_refresh_days):
                    # order: moved bills not read yet, moved bills due a refresh (oldest first), other bills not read,
                    # other bills due a refresh (oldest first), so the whole set is eventually covered and kept current
                    todo.append((1 if moved else 3, fdate, key))
        todo.sort(key=lambda t: (t[0], t[1], t[2]))
        log("Bill details: Congress %d, %d bill(s) in scope (%s); %d need actions and subjects (%d not read yet)." % (cg, len(targets), scope, len(todo), len([t for t in todo if t[0] in (0, 2)])))
        done = 0
        for _, _, key in todo:
            if spent(start, budget):
                break
            ty, _, n = key.partition(" ")
            tl = ty.lower()
            try:
                acts, _ = paged("/bill/%d/%s/%s/actions" % (cg, tl, n), lambda j: find_list(j, "actions"),
                                lambda x: (x.get("actionDate"), x.get("text")), max_pages=10, quiet=True)
                sj = get("/bill/%d/%s/%s/subjects" % (cg, tl, n)) or {}
            except Exception as ex:
                log("  bill details failed for %s: %s" % (key, ex))
                continue
            subs = sj.get("subjects") or {}
            rows, cmcodes = [], set()
            for x in acts:
                rv = [{"ch": (r.get("chamber") or "").lower(), "d": r.get("date") or "", "roll": r.get("rollNumber"),
                       "s": r.get("sessionNumber")} for r in (x.get("recordedVotes") or [])]
                row = {"d": x.get("actionDate") or "", "t": re.sub(r"\s+", " ", x.get("text") or "").strip()[:400]}
                if x.get("type"):
                    row["y"] = x["type"]
                src = (x.get("sourceSystem") or {}).get("name")
                if src:
                    row["src"] = src[:30]
                if rv:
                    row["v"] = rv
                for cm in (x.get("committees") or []):
                    if cm.get("systemCode"):
                        cmcodes.add(cm["systemCode"].lower())
                rows.append(row)
            rows.sort(key=lambda r: r["d"])
            chunk_of(ty, n)[n] = {"a": rows, "s": [s.get("name") for s in (subs.get("legislativeSubjects") or []) if s.get("name")],
                                  "p": (subs.get("policyArea") or {}).get("name") or "", "f": today.isoformat(),
                                  "c": sorted(cmcodes)}
            done += 1
            if done % 25 == 0 or time_up():
                for (t2, k2), rr in chunks.items():
                    save_json(os.path.join(base, "%s-%d.json" % (t2, k2)), rr)
        for (t2, k2), rr in chunks.items():
            if rr:
                save_json(os.path.join(base, "%s-%d.json" % (t2, k2)), rr)
        # subject index for the Bills tab
        subj, area = {}, {}
        for (t2, k2), rr in chunks.items():
            for n, d in rr.items():
                key = "%s %s" % (t2, n)
                for s in d.get("s") or []:
                    subj.setdefault(s, []).append(key)
                if d.get("p"):
                    area.setdefault(d["p"], []).append(key)
        if subj or area:
            save_json(os.path.join(OUT, "subjects", "%d.json" % cg), {"updated": today.isoformat(), "subjects": subj, "areas": area,
                                                                       "bills": sum(len(v) for v in chunks.values())})
        note("Bill details: Congress %d, actions and subjects read for %d bill(s) this run; %d still waiting" % (cg, done, len(todo) - done))
        if spent(start, budget):
            log("  Bill details: request budget reached (%d); the rest will be read on later runs." % budget)
            break


# ---------------------------------------------------------------- presidential nominations
MIL_RE = re.compile(r"^\s*(Air Force|Army|Navy|Marine Corps|Space Force|Coast Guard|Public Health Service|National Oceanic)\b|nominations? (beginning|of)\b", re.I)


def nomination_row(x):
    la = x.get("latestAction") or {}
    nt = x.get("nominationType") or {}
    desc = re.sub(r"\s+", " ", x.get("description") or "").strip()
    mil = nt.get("isMilitary")
    if mil is None:
        mil = bool(MIL_RE.search(desc) or MIL_RE.search(x.get("organization") or ""))
    row = {"n": str(x.get("number")), "d": desc[:300], "o": (x.get("organization") or "")[:80],
           "r": x.get("receivedDate") or "", "a": la.get("actionDate") or "",
           "t": re.sub(r"\s+", " ", la.get("text") or "").strip()[:200], "u": x.get("updateDate") or ""}
    if x.get("partNumber") and str(x.get("partNumber")).strip("0 "):
        row["p"] = str(x.get("partNumber"))
    if mil:
        row["m"] = 1
    return row


def update_nominations(cgs, budget):
    """data/nominations/{cg}.json: every presidential nomination of the Congress (civilian and military) with the
    text and date of its latest action. A Congress has a few thousand, 250 per request, so a refresh is a few dozen
    requests at most. Status (confirmed, withdrawn, pending ...) and subject groups are worked out in the browser
    from the stored text, so they can be refined without reading the API again."""
    if budget <= 0:
        return
    start = REQS
    today = datetime.date.today()
    for cg in sorted(cgs, reverse=True):
        if cg < 81:
            continue
        path = os.path.join(OUT, "nominations", "%d.json" % cg)
        old = load_json(path, {})
        if old.get("final"):
            log("Nominations: Congress %d is already final (fully read after it ended), skipped." % cg)
            continue
        rows, offset, finished, first = {}, 0, False, None
        while not spent(start, budget):
            try:
                j = get("/nomination/%d" % cg, offset=offset)
            except Exception as ex:
                log("  nominations for Congress %d failed: %s" % (cg, ex))
                break
            if first is None:
                first = j
            page = find_list(j, "nominations")
            for x in page:
                if x.get("number") is not None:
                    rows[str(x["number"]) + "|" + str(x.get("partNumber") or "")] = nomination_row(x)
            if len(page) < 250:
                finished = True
                break
            offset += 250
        if not rows:
            note("Nominations: nothing read for Congress %d" % cg)
            continue
        if not finished:
            # keep earlier rows for the part of the list not reached this run
            merged = dict(old.get("rows") or {})
            merged.update(rows)
            rows = merged
        items = sorted(rows.values(), key=lambda r: (r["r"], int(r["n"]) if r["n"].isdigit() else 0), reverse=True)
        out = {"congress": cg, "updated": today.isoformat(), "complete": finished, "items": items,
               "final": bool(finished and (today - congress_end(cg)).days >= FINAL_DAYS)}
        save_json(path, out)
        civ = sum(1 for r in items if not r.get("m"))
        conf = sum(1 for r in items if r["t"].lower().startswith("confirmed"))
        note("Nominations: Congress %d, %d nomination(s) saved (%d civilian), %d confirmed%s"
             % (cg, len(items), civ, conf, "" if finished else "; more on the next run"))
        kinds = {}
        for r in items:
            k = re.sub(r"\d+", "#", r["t"])[:48]
            kinds[k] = kinds.get(k, 0) + 1
        log("  Nomination latest-action texts (most common): " + "; ".join("%s x%d" % kv for kv in sorted(kinds.items(), key=lambda kv: -kv[1])[:8]))
        if first:
            sample = find_list(first, "nominations")[:1]
            save_json(os.path.join(OUT, "probe", "nomination-list.json"), {"keys": sorted(sample[0].keys()) if sample else [], "sample": sample})


# ---------------------------------------------------------------- committee meetings and hearings
def meeting_row(eid, chamber, detail, listu):
    m = (detail or {}).get("committeeMeeting") or detail or {}
    loc = m.get("location") or {}
    where = ", ".join(str(v) for v in (loc.get("room"), loc.get("building")) if v)
    wit = m.get("witnesses") or []
    ri = m.get("relatedItems") or {}
    row = {"id": str(eid), "ch": chamber, "u": listu or "",
           "ti": re.sub(r"\s+", " ", m.get("title") or "").strip()[:400],
           "ty": m.get("type") or "", "st": m.get("meetingStatus") or "",
           "dt": m.get("date") or "", "wh": where[:120],
           "com": [{"n": c.get("name"), "c": c.get("systemCode")} for c in (m.get("committees") or []) if c.get("name")][:4],
           "nw": len(wit),
           "w": [{"n": w.get("name"), "o": (w.get("organization") or "")[:80], "p": (w.get("position") or "")[:80]} for w in wit[:40]],
           "b": [{"t": b.get("type"), "n": b.get("number"), "c": b.get("congress")} for b in (ri.get("bills") or [])[:40]],
           "nm": [str(n.get("number")) + (("-" + str(n.get("partNumber"))) if n.get("partNumber") and str(n.get("partNumber")).strip("0 ") else "") for n in (ri.get("nominations") or [])[:40] if n.get("number") is not None],
           "v": 1 if (m.get("videos") or []) else 0,
           "vd": [{"n": str(v.get("name") or v.get("title") or "")[:120], "u": v.get("url") or ""} for v in (m.get("videos") or []) if isinstance(v, dict) and (v.get("url"))][:5]}
    return row


def update_hearings(cgs, budget):
    """data/hearings/{cg}.json: committee meetings and hearings, upcoming and past, from the committee-meeting endpoint.
    The list gives only an event id and update time, so each meeting needs one detail request. Meetings are read when
    new or when the list says they changed (which covers rescheduled and canceled ones)."""
    if budget <= 0:
        return
    start = REQS
    today = datetime.date.today()
    for cg in sorted(cgs, reverse=True):
        path = os.path.join(OUT, "hearings", "%d.json" % cg)
        old = load_json(path, {})
        if old.get("final"):
            log("Hearings: Congress %d is already final (fully read after it ended), skipped." % cg)
            continue
        have = {m["id"]: m for m in (old.get("meetings") or [])}
        listed = {}
        complete = True
        for ch in ("house", "senate"):
            offset = 0
            while True:
                if spent(start, budget):
                    complete = False
                    break
                try:
                    j = get("/committee-meeting/%d/%s" % (cg, ch), offset=offset)
                except Exception as ex:
                    log("  meeting list for %s %d failed: %s" % (ch, cg, ex))
                    complete = False
                    break
                page = find_list(j, "committeeMeetings")
                if offset == 0:
                    log("  %s meeting list, first page: %d item(s)%s" % (ch, len(page), "" if page else " (keys: %s)" % (sorted(j.keys()) if isinstance(j, dict) else type(j).__name__)))
                    save_json(os.path.join(OUT, "probe", "committee-meeting-list-%s.json" % ch), {"sample": page[:3], "keys": sorted(j.keys()) if isinstance(j, dict) else None})
                for x in page:
                    if x.get("eventId") is not None:
                        listed[str(x["eventId"])] = (ch, x.get("updateDate") or "")
                if len(page) < 250:
                    break
                offset += 250
                if offset > 10000:
                    break
        changed = [i for i, (ch, u) in listed.items() if i in have and have[i].get("u") != u]
        new = [i for i in listed if i not in have]
        changed.sort(key=lambda i: listed[i][1], reverse=True)
        new.sort(key=lambda i: int(i) if i.isdigit() else 0, reverse=True)
        todo = changed + new
        # alternate chambers so neither one is starved when the budget runs out
        byc = {"house": [i for i in todo if listed[i][0] == "house"], "senate": [i for i in todo if listed[i][0] == "senate"]}
        todo = []
        for a, b in itertools.zip_longest(byc["house"], byc["senate"]):
            todo += [x for x in (a, b) if x]
        log("Hearings: %d house and %d senate meeting(s) listed." % (len([1 for v in listed.values() if v[0] == "house"]), len([1 for v in listed.values() if v[0] == "senate"])))
        log("Hearings: Congress %d lists %d meeting(s); %d new and %d changed need requests." % (cg, len(listed), len(new), len(changed)))
        done = 0
        probe = None
        for i in todo:
            if spent(start, budget):
                break
            ch, u = listed[i]
            try:
                d = get("/committee-meeting/%d/%s/%s" % (cg, ch, i))
            except Exception as ex:
                log("  meeting %s failed: %s" % (i, ex))
                continue
            if d is None:
                have[i] = {"id": i, "ch": ch, "u": u, "x": 1}
            else:
                have[i] = meeting_row(i, ch, d, u)
                if probe is None:
                    probe = d
            done += 1
        pending = len([i for i in listed if i not in have or have[i].get("u") != listed[i][1]])
        meetings = sorted(have.values(), key=lambda m: (m.get("dt") or "", m["id"]), reverse=True)
        out = {"congress": cg, "updated": today.isoformat(), "complete": bool(complete and not pending), "meetings": meetings,
               "final": bool(complete and not pending and (today - congress_end(cg)).days >= FINAL_DAYS)}
        save_json(path, out)
        idx = {}
        for m in meetings:
            if m.get("x"):
                continue
            ref = [m["id"], m["ch"], m.get("dt", ""), (m.get("ti") or "")[:140], m.get("ty", "")]
            for b in m.get("b") or []:
                if b.get("c") == cg and b.get("t") and b.get("n") is not None:
                    idx.setdefault(bill_key(b["t"], b["n"]), []).append(ref)
            for n in m.get("nm") or []:
                idx.setdefault("PN" + str(n), []).append(ref)
        save_json(os.path.join(OUT, "hearings", "%d-index.json" % cg), idx)
        if probe is not None:
            save_json(os.path.join(OUT, "probe", "committee-meeting.json"), probe)
        note("Hearings: Congress %d, %d meeting(s) saved, %d read this run, %d still waiting" % (cg, len(meetings), done, pending))
        if spent(start, budget):
            log("  Hearings: request budget reached (%d); the rest will be read on later runs." % budget)
            break


# ---------------------------------------------------------------- member contact details
LEGISLATORS = "https://unitedstates.github.io/congress-legislators/"


def update_contacts():
    """data/members/contact.json: official website, phone, contact form, office and social accounts of each sitting member,
    from the public congress-legislators project (two small files, so two requests in total)."""
    path = os.path.join(OUT, "members", "contact.json")
    old = load_json(path, {})
    if old.get("updated") == datetime.date.today().isoformat() and old.get("members"):
        log("Contact details were already saved today (%d members)." % len(old["members"]))
        return
    raw = fetch_bytes(LEGISLATORS + "legislators-current.json")
    if not raw:
        note("Contact details: could not download the current legislators file; keeping what was saved")
        return
    try:
        people = json.loads(raw.decode("utf-8"))
    except Exception as ex:
        note("Contact details: the legislators file could not be read (%s); keeping what was saved" % ex)
        return
    social = {}
    raw2 = fetch_bytes(LEGISLATORS + "legislators-social-media.json")
    if raw2:
        try:
            for s in json.loads(raw2.decode("utf-8")):
                b = (s.get("id") or {}).get("bioguide")
                if b:
                    social[b] = s.get("social") or {}
        except Exception as ex:
            log("  social media file could not be read:", ex)
    out = {}
    for p in people:
        b = (p.get("id") or {}).get("bioguide")
        terms = p.get("terms") or []
        if not b or not terms:
            continue
        t = terms[-1]
        row = {}
        for k, v in (("w", t.get("url")), ("p", t.get("phone")), ("f", t.get("contact_form")),
                     ("a", t.get("address")), ("o", t.get("office")), ("r", t.get("rss_url"))):
            if v:
                row[k] = str(v).strip()
        sc = social.get(b) or {}
        x = {k: str(sc[k]).strip() for k in ("twitter", "facebook", "youtube", "instagram") if sc.get(k)}
        if x:
            row["x"] = x
        if row:
            out[b] = row
    if out:
        save_json(path, {"updated": datetime.date.today().isoformat(), "members": out})
    note("Contact details: saved official website, phone and contact information for %d sitting member(s)" % len(out))


def update_member_committees():
    """data/members/committees.json: who sits on which committee now (current Congress only), from congress-legislators.
    Codes are lower-cased to match Congress.gov system codes: a full committee HSAG is hsag00, its subcommittee 15 is hsag15."""
    names = {}
    raw = fetch_bytes(LEGISLATORS + "committees-current.json")
    raw2 = fetch_bytes(LEGISLATORS + "committee-membership-current.json")
    if not raw or not raw2:
        note("Committee assignments: could not download the committee files; keeping what was saved")
        return
    try:
        for c in json.loads(raw.decode("utf-8")):
            tid = (c.get("thomas_id") or "").upper()
            if not tid:
                continue
            names[tid.lower() + "00"] = {"n": c.get("name") or "", "ty": c.get("type") or ""}
            for sc in c.get("subcommittees") or []:
                if sc.get("thomas_id"):
                    names[tid.lower() + str(sc["thomas_id"])] = {"n": sc.get("name") or "", "ty": c.get("type") or "", "p": tid.lower() + "00"}
        mem = {}
        for code, people in json.loads(raw2.decode("utf-8")).items():
            full = code.upper()
            key = full.lower() + "00" if len(full) <= 4 else full.lower()
            for p in people:
                b = p.get("bioguide")
                if b:
                    mem.setdefault(b, []).append([key, p.get("rank"), p.get("title") or "", p.get("party") or ""])
    except Exception as ex:
        note("Committee assignments: the files could not be read (%s); keeping what was saved" % ex)
        return
    used = {k for v in mem.values() for k, *_ in v}
    save_json(os.path.join(OUT, "members", "committees.json"),
              {"updated": datetime.date.today().isoformat(), "committees": {k: v for k, v in names.items() if k in used or k.endswith("00")}, "members": mem})
    note("Committee assignments: saved for %d member(s) across %d committee(s)" % (len(mem), len(used)))


# ---------------------------------------------------------------- bills signed into law
def update_laws(cgs, run_cgs=None):
    """data/laws/{cg}.json: every public and private law of the Congress, from the Congress.gov law endpoint.
    Congresses outside this run are only fetched when they have no laws file yet."""
    for cg in cgs:
        if run_cgs is not None and cg not in run_cgs and os.path.exists(os.path.join(OUT, "laws", "%d.json" % cg)):
            continue
        laws = []
        for kind in ("pub", "priv"):
            try:
                items, _ = paged("/law/%d/%s" % (cg, kind), lambda j: find_list(j, "bills"),
                                 lambda x: (x.get("type"), x.get("number")), max_pages=30, quiet=True)
            except Exception as ex:
                log("  laws (%s) for Congress %d failed: %s" % (kind, cg, ex))
                continue
            for x in items:
                nums = [l.get("number") for l in (x.get("laws") or []) if l.get("number")]
                la = x.get("latestAction") or {}
                laws.append({"law": nums[0] if nums else "", "kind": kind, "type": x.get("type"),
                             "number": str(x.get("number")), "title": (x.get("title") or "")[:300],
                             "date": la.get("actionDate") or (x.get("updateDate") or "")[:10]})
        if laws:
            laws.sort(key=lambda l: (l["date"] or "", l["law"]))
            save_json(os.path.join(OUT, "laws", "%d.json" % cg), {"updated": datetime.date.today().isoformat(), "congress": cg, "laws": laws})
        note("Laws: Congress %d has %d public/private law(s) recorded" % (cg, len(laws)))


def write_stats():
    """Totals across every Congress saved on disk, for the Data page. Reads only local files (no API requests)."""
    def lj(*p):
        return load_json(os.path.join(OUT, *p), None)
    cong = (lj("congresses.json") or {}).get("congresses") or []
    per = []
    tot = {"congresses": len(cong), "members": 0, "votes": 0, "actions": 0, "bills": 0, "laws": 0, "nominations": 0, "meetings": 0}
    d = lj("members", "directory.json") or []
    tot["members"] = len(d) if isinstance(d, list) else 0
    for c in cong:
        cg = c.get("congress")
        row = {"congress": cg, "votes": 0, "actions": 0, "bills": 0, "laws": 0, "nominations": 0, "meetings": 0}
        for ch in ("house", "senate"):
            ix = lj(ch, str(cg), "index.json")
            if isinstance(ix, list):
                row["votes"] += len(ix)
        meta = lj("billlist", str(cg), "meta.json") or {}
        row["bills"] = int(meta.get("expected") or meta.get("total") or 0)
        row["laws"] = len((lj("laws", "%s.json" % cg) or {}).get("laws") or [])
        row["nominations"] = len((lj("nominations", "%s.json" % cg) or {}).get("items") or [])
        row["meetings"] = len([m for m in ((lj("hearings", "%s.json" % cg) or {}).get("meetings") or []) if not m.get("x")])
        bd = os.path.join(OUT, "billdetail", str(cg))
        if os.path.isdir(bd):
            for fn in os.listdir(bd):
                if fn.endswith(".json"):
                    ch_ = load_json(os.path.join(bd, fn), {})
                    for v in (ch_ or {}).values():
                        if isinstance(v, dict):
                            row["actions"] += len(v.get("a") or [])
        for k in ("votes", "actions", "bills", "laws", "nominations", "meetings"):
            tot[k] += row[k]
        per.append(row)
    save_json(os.path.join(OUT, "stats.json"), {"updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "totals": tot, "congresses": per})


def write_feeds():
    """RSS feeds (RSS 2.0) written to data/feeds/*.xml from files already on disk (no API requests).
    SITE_URL is the public address of the site, e.g. https://aaronneallucas.github.io/OpenCongress/"""
    from email.utils import format_datetime
    base = os.environ.get("SITE_URL", "https://aaronneallucas.github.io/OpenCongress/").rstrip("/") + "/"
    esc = lambda s: html.escape(str(s or ""), quote=True)
    def when(d):
        try:
            d = str(d or "")[:19]
            dt = datetime.datetime.fromisoformat(d if "T" in d else d + "T12:00:00")
            return format_datetime(dt.replace(tzinfo=datetime.timezone.utc))
        except Exception:
            return None
    def feed(name, title, desc, items, link):
        out = ['<?xml version="1.0" encoding="UTF-8"?>',
               '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel>',
               "<title>%s</title><link>%s</link><description>%s</description><language>en-us</language>" % (esc(title), esc(base + link), esc(desc)),
               '<atom:link href="%s" rel="self" type="application/rss+xml"/>' % esc(base + "data/feeds/" + name + ".xml")]
        for it in items[:50]:
            out.append("<item><title>%s</title><link>%s</link><guid isPermaLink=\"false\">%s</guid>%s<description>%s</description></item>" % (
                esc(it["t"]), esc(base + it["l"]), esc(it["g"]), ("<pubDate>%s</pubDate>" % it["d"]) if it.get("d") else "", esc(it["x"])))
        out.append("</channel></rss>")
        path = os.path.join(OUT, "feeds", name + ".xml"); os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(out))
    cong = [c.get("congress") for c in ((load_json(os.path.join(OUT, "congresses.json"), {}) or {}).get("congresses") or [])]
    cur = max(cong) if cong else None
    if cur is None:
        return
    votes = {"house": [], "senate": []}
    for ch in votes:
        ix = load_json(os.path.join(OUT, ch, str(cur), "index.json"), []) or []
        for v in sorted(ix, key=lambda v: str(v.get("date") or ""), reverse=True)[:50]:
            what = (v.get("bill") + " \u2014 " if v.get("bill") else "") + (v.get("question") or "Roll call")
            votes[ch].append({"t": "%s Roll Call %s: %s" % (ch.title(), v.get("roll"), what), "l": "vote.html#%s-%s-%s-%s" % (ch, cur, v.get("session"), v.get("roll")),
                "g": "vote-%s-%s-%s-%s" % (ch, cur, v.get("session"), v.get("roll")), "d": when(v.get("date")),
                "x": "%s. Yes %s, No %s, Present %s, Not voting %s." % (v.get("result") or "Result not recorded", v.get("yes"), v.get("no"), v.get("present"), v.get("notVoting"))})
    both = sorted(votes["house"] + votes["senate"], key=lambda i: i.get("d") or "", reverse=True)
    feed("votes", "Open Congress: latest roll call votes", "Newest House and Senate roll call votes.", both, "votes.html")
    feed("house-votes", "Open Congress: House votes", "Newest House roll call votes.", votes["house"], "votes.html?chamber=house")
    feed("senate-votes", "Open Congress: Senate votes", "Newest Senate roll call votes.", votes["senate"], "votes.html?chamber=senate")
    laws = (load_json(os.path.join(OUT, "laws", "%s.json" % cur), {}) or {}).get("laws") or []
    items = []
    for l in sorted(laws, key=lambda l: str(l.get("date") or ""), reverse=True)[:50]:
        items.append({"t": "%s: %s" % (l.get("law"), l.get("title") or ""), "l": "bill.html?congress=%s&type=%s&number=%s" % (cur, l.get("type"), l.get("number")),
                      "g": "law-%s" % l.get("law"), "d": when(l.get("date")), "x": "%s %s became %s law %s." % (l.get("type"), l.get("number"), "private" if l.get("kind") == "priv" else "public", l.get("law"))})
    feed("laws", "Open Congress: new laws", "Bills that became law this Congress.", items, "bills.html")
    items = []
    for r in (load_json(os.path.join(OUT, "nominations", "%s.json" % cur), {}) or {}).get("items") or []:
        if re.match(r"^Confirmed by the Senate", r.get("t") or "", re.I):
            items.append({"t": "Confirmed: %s" % (r.get("d") or ""), "l": "nomination.html?congress=%s&n=%s" % (cur, r.get("n")), "g": "nom-%s-%s" % (cur, r.get("n")),
                          "d": when(r.get("a")), "x": "PN %s (%s). %s" % (r.get("n"), r.get("o") or "", r.get("t") or "")})
    items.sort(key=lambda i: i.get("d") or "", reverse=True)
    feed("nominations", "Open Congress: confirmed nominations", "Nominations confirmed by the Senate.", sorted(items, key=lambda i: i["g"], reverse=True) if False else items, "nominations.html")
    # newest bills of the current Congress (introduced date), from the bill list chunks
    allb = []
    bdir = os.path.join(OUT, "billlist", str(cur))
    if os.path.isdir(bdir):
        for fn in sorted(os.listdir(bdir)):
            if fn.endswith(".json") and fn != "meta.json":
                for b in load_json(os.path.join(bdir, fn), []) or []:
                    if isinstance(b, dict) and b.get("y") and b.get("n"):
                        allb.append(b)
    allb.sort(key=lambda b: str(b.get("d") or ""), reverse=True)
    names = {}
    for e in (load_json(os.path.join(OUT, "members", "directory.json"), []) or []):
        if isinstance(e, dict) and e.get("id"):
            names[e["id"]] = ("%s %s" % (e.get("first", ""), e.get("last", ""))).strip()
    def bill_item(b, prefix=""):
        lab = "%s %s" % (b.get("y"), b.get("n"))
        sp = names.get(b.get("s") or "")
        return {"t": "%s%s: %s" % (prefix, lab, b.get("t") or ""), "l": "bill.html?congress=%s&type=%s&number=%s" % (cur, b.get("y"), b.get("n")),
                "g": "bill-%s-%s-%s" % (cur, b.get("y"), b.get("n")), "d": when(b.get("d")),
                "x": ("Introduced %s%s. " % (b.get("d") or "", (" by " + sp) if sp else "")) + (b.get("m") or "")[:300]}
    feed("bills", "Open Congress: newly introduced bills", "The newest bills and resolutions of the current Congress.", [bill_item(b) for b in allb[:50]], "bills.html")
    # one pair of feeds per member (sponsored and cosponsored are separate)
    ldir = os.path.join(OUT, "legislation")
    nm = 0
    if os.path.isdir(ldir):
        for fn in sorted(os.listdir(ldir)):
            if not fn.endswith(".json"):
                continue
            mid = fn[:-5]
            slot = ((load_json(os.path.join(ldir, fn), {}) or {}).get("congresses") or {}).get(str(cur)) or {}
            for kind, label in (("sponsored", "Sponsored"), ("cosponsored", "Cosponsored")):
                rows = [b for b in (slot.get(kind) or []) if isinstance(b, dict) and b.get("type") and str(b.get("number") or "").isdigit()]
                if not rows:
                    continue
                rows.sort(key=lambda b: str(b.get("date") or ""), reverse=True)
                who = names.get(mid) or mid
                its = [bill_item({"y": b["type"], "n": b["number"], "t": b.get("title"), "d": b.get("date"), "s": mid}, label + " ") for b in rows[:25]]
                feed("members/%s-%s" % (mid, kind), "%s: %s bills" % (who, kind), "Bills %s by %s in the current Congress." % (kind, who), its, "member.html?id=%s&congress=%s" % (mid, cur))
                nm += 1
    # committee meetings: one feed per committee plus one for all
    meet = [m for m in ((load_json(os.path.join(OUT, "hearings", "%s.json" % cur), {}) or {}).get("meetings") or []) if isinstance(m, dict) and m.get("id")]
    meet.sort(key=lambda m: str(m.get("dt") or ""), reverse=True)
    def meet_item(m):
        coms = ", ".join(c.get("n", "") for c in (m.get("com") or []))
        return {"t": "%s: %s" % (coms or m.get("ch", "").title(), m.get("ti") or "Meeting"), "l": "hearing.html?congress=%s&id=%s" % (cur, m["id"]), "g": "meeting-%s-%s" % (cur, m["id"]),
                "d": when(m.get("dt")), "x": "%s on %s%s%s." % (m.get("ty") or "Meeting", str(m.get("dt") or "")[:10], (" at " + m["wh"]) if m.get("wh") else "", (" (" + m["st"] + ")") if m.get("st") and m.get("st") != "Scheduled" else "")}
    feed("meetings", "Open Congress: committee meetings", "Newest hearings, markups and meetings.", [meet_item(m) for m in meet[:50]], "hearings.html")
    bycom = {}
    for m in meet:
        for c in (m.get("com") or []):
            if c.get("c"):
                bycom.setdefault(c["c"], []).append(m)
    for code, ms in bycom.items():
        cname = next((c.get("n") for c in (ms[0].get("com") or []) if c.get("c") == code), code)
        feed("committees/%s" % code, "Open Congress: %s meetings" % cname, "Hearings, markups and meetings of the %s." % cname, [meet_item(m) for m in ms[:25]], "committee.html?congress=%s&code=%s" % (cur, code))
    log("RSS feeds written to %s/feeds (%d member feeds, %d committee feeds)" % (OUT, nm, len(bycom)))


def write_status(cgs):
    save_json(os.path.join(OUT, "status.json"), {
        "updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "congresses": cgs, "requests": REQS, "summary": SUMMARY})



def default_congresses(today=None, grace_days=21):
    """The current Congress, plus the previous one only until grace_days after the new Congress begins (Jan 3)."""
    today = today or datetime.date.today()
    cur = current_congress(today)
    start = datetime.date(1789 + 2 * (cur - 1), 1, 3)
    return [cur - 1, cur] if (today - start).days < grace_days else [cur]


# ---------------------------------------------------------------- main
def main():
    migrate_legacy()
    env = os.environ.get("CONGRESSES", "").strip()
    cur = current_congress()
    cgs = sorted(int(x) for x in env.split(",") if x.strip()) if env else default_congresses()
    raw = (os.environ.get("TASKS", "") or "all").lower().replace(" ", "")
    TASKS = set(raw.split(",")) if raw != "all" else None

    def on(name):
        return TASKS is None or name in TASKS
    max_new = int(os.environ.get("MAX_NEW", "400"))
    leg_budget = int(os.environ.get("LEG_BUDGET", "1500"))
    title_budget = int(os.environ.get("TITLE_BUDGET", "600"))
    dpath = os.path.join(OUT, "members", "directory.json")
    dirmap = {e["id"]: e for e in load_json(dpath, [])}

    plan = []
    for cg in cgs:
        plan.append("House %d: fetch new roll call votes and member lists (up to %d new votes)" % (cg, max_new))
        plan.append("Senate %d: fetch new roll call votes from senate.gov (up to %d new votes)" % (cg, max_new))
        plan.append("Congress %d: recompute member statistics (missed votes, votes against party, Maverick scores)" % cg)
    plan.append("Save the member directory and the list of Congresses")
    plan.append("Sponsored and cosponsored bills for members (up to %d requests)" % leg_budget if leg_budget > 0 else
                "Sponsored and cosponsored bills (skipped: LEG_BUDGET is 0)")
    plan.append("CRS bill summaries (bulk, 250 per request, up to %s requests)" % os.environ.get("SUMMARY_BUDGET", "80"))
    plan.append("Bill lists for the Bills tab (built from the sponsored/cosponsored files, 1 request per Congress)")
    plan.append("Bill and amendment titles for the votes (up to %d requests)" % title_budget)
    plan.append("Bills signed into law (public and private laws) for each Congress")
    plan.append("Presidential nominations (250 per request, up to %s requests)" % os.environ.get("NOM_BUDGET", "60"))
    plan.append("Committee meetings and hearings (one request per new or changed meeting, up to %s requests)" % os.environ.get("HEARING_BUDGET", "300"))
    plan.append("Committees and the bills referred to each (up to %s requests)" % os.environ.get("COMMITTEE_BUDGET", "150"))
    plan.append("Bill actions, recorded votes and subjects (%s bills, up to %s requests)" % (os.environ.get("BILLDETAIL_SCOPE", "all"), os.environ.get("BILLDETAIL_BUDGET", "3000")))
    plan.append("Add committees named in bill action histories to the committee bill lists")
    plan.append("Member contact details and committee assignments from congress-legislators")
    plan.append("Save sponsored/cosponsored counts and the data status")
    STEP["of"] = len(plan)
    log("Time guard: new requests stop %d minutes before the %d-minute limit so progress is saved." % (STOP_MARGIN_MIN, RUN_LIMIT_MIN))
    log("Congresses to update: " + ", ".join(str(c) for c in cgs))
    log("Tasks this run:")
    for i, t in enumerate(plan, 1):
        log("  %d. %s" % (i, t))

    if TASKS is not None:
        log("Only these tasks run (TASKS=%s): %s" % (raw, ", ".join(sorted(TASKS))))
    for cg in cgs:
        if not on("votes"):
            break
        step("House %d votes" % cg)
        process_house(cg, max_new)
        step("Senate %d votes" % cg)
        process_senate(cg, max_new)
        step("Member statistics for Congress %d" % cg)
        update_matrix("house", cg, dirmap)
        update_matrix("senate", cg, dirmap)
    step("Saving member directory and Congress list")
    save_json(dpath, sorted(dirmap.values(), key=lambda e: ((e.get("last") or "").lower(), (e.get("first") or "").lower())))
    write_congresses()
    log("Saved %d member(s)." % len(dirmap))
    keep = tracked_congresses(cgs)
    log("Bill data is kept for Congress(es): %s (this run updates %s)." % (", ".join(map(str, keep)), ", ".join(map(str, cgs))))
    step("Sponsored and cosponsored bills")
    force = cgs if (os.environ.get("FORCE_REFRESH", "").lower() in ("1", "true", "yes") and env) else []
    migrate_amendments()
    if on("legislation"):
        update_legislation(dirmap, keep, leg_budget, int(os.environ.get("LEG_REFRESH_DAYS", "5")), force)
        if keep:
            update_new_bills(dirmap, max(keep), int(os.environ.get("NEWBILL_BUDGET", "300")))
    step("Bill summaries")
    if on("summaries"):
        update_summaries(keep, int(os.environ.get("SUMMARY_BUDGET", "80")))
    step("Bill lists")
    if on("legislation") or on("summaries") or on("titles") or on("billdetails"):
        build_bills(dirmap, keep)
    step("Bill and amendment titles")
    if on("titles"):
        update_titles(keep, title_budget)
    step("Bills signed into law")
    if on("laws"):
        update_laws(keep, cgs)
    step("Nominations")
    if on("nominations"):
        update_nominations(keep, int(os.environ.get("NOM_BUDGET", "60")))
    step("Hearings and committee meetings")
    if on("hearings"):
        update_hearings(keep, int(os.environ.get("HEARING_BUDGET", "300")))
    step("Committees")
    if on("committees"):
        update_committees(keep, int(os.environ.get("COMMITTEE_BUDGET", "150")))
    step("Bill actions and subjects")
    if on("billdetails"):
        update_bill_details(keep, int(os.environ.get("BILLDETAIL_BUDGET", "3000")), int(os.environ.get("BILLDETAIL_REFRESH_DAYS", "7")),
                            os.environ.get("BILLDETAIL_SCOPE", "all").lower(), int(os.environ.get("BILLDETAIL_OTHER_REFRESH_DAYS", "30")))
    if on("billdetails") or on("committees"):
        step("Committees from bill action histories")
        merge_action_committees(keep)
    step("Member contact details")
    if on("contacts"):
        update_contacts()
        update_member_committees()
    step("Saving legislation counts and status")
    apply_counts(dirmap, keep)
    save_json(dpath, sorted(dirmap.values(), key=lambda e: ((e.get("last") or "").lower(), (e.get("first") or "").lower())))
    write_status(cgs)
    try:
        update_photos(cgs)
    except Exception as e:
        log("Photos skipped: %s" % e)
    try:
        write_stats()
    except Exception as e:
        log("Stats totals skipped: %s" % e)
    try:
        write_feeds()
    except Exception as e:
        log("RSS feeds skipped: %s" % e)
    log("")
    log("===== Summary (elapsed %s, %d API requests) =====" % (elapsed(), REQS))
    for line in SUMMARY:
        log("  " + line)
    log("Done.")


if __name__ == "__main__":
    if not os.environ.get("CONGRESS_API_KEY"):
        sys.exit("Set CONGRESS_API_KEY first.")
    main()
