"""One-time conversion of data/<chamber>/<congress>/votes/*.json to the slim format (see "slim vote files" in
update_votes.py). For each Congress it builds roster.json from each member's most common name/party/state/district,
rewrites every vote file as [id, vote] rows (plus differences), and checks that decoding gives back exactly the
original rows. Nothing is written for a Congress unless every file passes. Run from the repository root:
    CONGRESS_API_KEY=x python3 slim_votes.py            (convert)
    CONGRESS_API_KEY=x python3 slim_votes.py --check    (only verify, change nothing)
"""
import collections
import glob
import json
import os
import sys

import update_votes as u


def rows_key(rows):
    return sorted(json.dumps(r, sort_keys=True, ensure_ascii=False) for r in rows)


def main():
    check_only = "--check" in sys.argv
    before = after = files = 0
    for cdirp in sorted(glob.glob(os.path.join(u.OUT, "*", "*"))):
        chamber, cg = os.path.basename(os.path.dirname(cdirp)), os.path.basename(cdirp)
        if chamber not in ("house", "senate") or not cg.isdigit():
            continue
        cg = int(cg)
        paths = sorted(glob.glob(os.path.join(cdirp, "votes", "*.json")))
        docs = {}
        for p in paths:
            d = u.load_vote(p)  # reads either format
            if d:
                docs[p] = d
        if not docs:
            continue
        # roster: most common tuple per member (ties: the one seen last)
        cnt = collections.defaultdict(collections.Counter)
        for p in sorted(docs):
            for r in docs[p]["members"]:
                if r.get("id") and not (set(r) - set(u.ROSTER_FIELDS) - {"id", "vote"}):
                    cnt[r["id"]][tuple(r.get(f) for f in u.ROSTER_FIELDS)] += 1
        roster = {mid: list(c.most_common(1)[0][0]) for mid, c in cnt.items()}
        # encode, then decode, and compare with the original rows
        plan = {}
        for p, d in docs.items():
            items, _ = u.encode_rows(d["members"], roster)
            back = u.decode_rows(items, roster)
            if rows_key(back) != rows_key(d["members"]):
                sys.exit("MISMATCH in %s - nothing written" % p)
            out = {k: v for k, v in d.items() if k != "members"}
            out["v"], out["m"] = 2, items
            plan[p] = out
        for p, out in plan.items():
            before += os.path.getsize(p)
        if check_only:
            print("%s %d: %d files verify" % (chamber, cg, len(plan)))
            continue
        u.save_json(u.roster_path(chamber, cg), roster)
        for p, out in plan.items():
            u.save_json(p, out)
            after += os.path.getsize(p)
        files += len(plan)
        print("%s %d: %d files converted, roster of %d members" % (chamber, cg, len(plan), len(roster)))
    if not check_only:
        print("vote files: %.1f MB -> %.1f MB (%d files)" % (before / 1048576, after / 1048576, files))


if __name__ == "__main__":
    main()
