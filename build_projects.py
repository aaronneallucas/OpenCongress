#!/usr/bin/env python3
"""Turns the plain text files in projects/ into data/projects/*.json for the website. No API key needed.

A project file (.txt or .md, saved as UTF-8 from LibreOffice, Word, Notepad ...) has a header, a line of three dashes
(---), and then the write-up. See projects/how-to-write-a-project.txt for a complete example of everything it can do:
Title/Date/Author/Summary/Congress tags, Group headings, lists of Bills, Votes, Members, Nominations, Hearings and
Committees (any mix), and write-up formatting (headings, bold, italics, links, lists, quotes).
The file name (without extension) becomes the web address."""
import json, os, re, sys

SRC = sys.argv[1] if len(sys.argv) > 1 else "projects"
OUT = os.path.join(sys.argv[2] if len(sys.argv) > 2 else "data", "projects")
TYPES = {"HR": "HR", "S": "S", "HRES": "HRES", "SRES": "SRES", "HJRES": "HJRES", "SJRES": "SJRES", "HCONRES": "HCONRES", "SCONRES": "SCONRES"}
BILL_RE = re.compile(r"^(?:(\d{2,3})\s+)?([A-Za-z.\s]+?)\s*(\d+)$")
VOTE_RE = re.compile(r"^(house|senate|h|s)\s+(?:(\d{2,3})\s+)?(\d)\s*[-/]\s*(\d+)$", re.I)
NOM_RE = re.compile(r"^(?:(\d{2,3})\s+)?PN\s*(\d+)(?:\s*-\s*(\d+))?$", re.I)
HEAR_RE = re.compile(r"^(?:(\d{2,3})\s+)?(\d{4,})$")
COMM_RE = re.compile(r"^(?:(\d{2,3})\s+)?([a-z]{4}\d\d)$", re.I)
KINDS = {"bills": "bill", "votes": "vote", "members": "member", "nominations": "nomination", "hearings": "hearing", "committees": "committee"}


def slugify(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "project"


def entry(kind, ref, cg0, note, group):
    """One list line (without its note) -> item dict, or None if it does not fit the kind."""
    ref = ref.strip()
    it = None
    if kind == "bill":
        m = BILL_RE.match(ref)
        if m:
            ty = re.sub(r"[^A-Z]", "", m.group(2).upper())
            if ty in TYPES:
                it = {"k": "bill", "cg": int(m.group(1) or cg0), "t": ty, "n": int(m.group(3))}
    elif kind == "vote":
        m = VOTE_RE.match(ref)
        if m:
            it = {"k": "vote", "ch": "house" if m.group(1).lower().startswith("h") else "senate", "cg": int(m.group(2) or cg0),
                  "ss": int(m.group(3)), "roll": int(m.group(4))}
    elif kind == "member":
        if ref:
            it = {"k": "member", "ref": ref}
    elif kind == "nomination":
        m = NOM_RE.match(ref)
        if m:
            it = {"k": "nomination", "cg": int(m.group(1) or cg0), "n": m.group(2), "p": m.group(3) or ""}
    elif kind == "hearing":
        m = HEAR_RE.match(ref)
        if m:
            it = {"k": "hearing", "cg": int(m.group(1) or cg0), "id": m.group(2)}
    elif kind == "committee":
        m = COMM_RE.match(ref)
        if m:
            it = {"k": "committee", "cg": int(m.group(1) or cg0), "code": m.group(2).lower()}
    if it:
        it["note"] = note
        if group:
            it["g"] = group
    return it


def parse(text, default_cg):
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    head, body = (text.split("\n---\n", 1) + [""])[:2] if "\n---\n" in text else (text, "")
    meta, items, kind, group = {}, [], None, ""
    for line in head.split("\n"):
        s = line.strip()
        if not s or s.startswith("//"):
            continue
        m = re.match(r"^(Title|Date|Summary|Congress|Author|Group|Bills|Votes|Members|Nominations|Hearings|Committees)\s*:\s*(.*)$", s, re.I)
        if m:
            key, val = m.group(1).lower(), m.group(2).strip()
            if key in KINDS:
                kind = KINDS[key]
                if not val:
                    continue
                s = val
            elif key == "group":
                group = val
                continue
            else:
                meta[key] = val
                kind = None
                continue
        if kind:
            ref, _, note = s.partition("|")
            cg0 = int(meta.get("congress") or default_cg)
            for part in ([ref] if kind != "bill" or ";" not in ref else ref.split(";")):
                it = entry(kind, part, cg0, note.strip(), group)
                if it:
                    items.append(it)
    return meta, items, body.strip("\n")


def main():
    default_cg = 119
    try:
        j = json.load(open(os.path.join(os.path.dirname(OUT), "congresses.json")))
        default_cg = int(j.get("latest") or 119)
    except Exception:
        pass
    os.makedirs(OUT, exist_ok=True)
    index, bybill, keep = [], {}, set()
    for fn in sorted(os.listdir(SRC)) if os.path.isdir(SRC) else []:
        base, ext = os.path.splitext(fn)
        if ext.lower() not in (".txt", ".md") or base.lower() == "readme":
            continue
        raw = open(os.path.join(SRC, fn), "rb").read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", "replace")
        meta, items, body = parse(text, default_cg)
        title = meta.get("title") or base.replace("-", " ").replace("_", " ").title()
        slug = slugify(base)
        keep.add(slug + ".json")
        seen, uniq = set(), []
        for b in items:
            k = json.dumps({x: v for x, v in b.items() if x not in ("note", "g")}, sort_keys=True)
            if k not in seen:
                seen.add(k)
                uniq.append(b)
        bills = [b for b in uniq if b["k"] == "bill"]
        proj = {"slug": slug, "title": title, "date": meta.get("date", ""), "summary": meta.get("summary", ""),
                "author": meta.get("author", ""), "congress": int(meta.get("congress") or default_cg), "body": body, "items": uniq}
        json.dump(proj, open(os.path.join(OUT, slug + ".json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        index.append({"slug": slug, "title": title, "date": meta.get("date", ""), "summary": meta.get("summary", ""), "n": len(uniq)})
        for b in bills:
            bybill.setdefault("%d %s %d" % (b["cg"], b["t"], b["n"]), []).append(slug)
    index.sort(key=lambda p: (p["date"], p["title"]), reverse=True)
    json.dump({"projects": index}, open(os.path.join(OUT, "index.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(bybill, open(os.path.join(OUT, "bybill.json"), "w"), separators=(",", ":"))
    for fn in os.listdir(OUT):
        if fn.endswith(".json") and fn not in keep and fn not in ("index.json", "bybill.json"):
            os.remove(os.path.join(OUT, fn))
    print("Projects: %d built" % len(index))


if __name__ == "__main__":
    main()
