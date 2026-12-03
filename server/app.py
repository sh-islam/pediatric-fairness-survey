"""Small API for the pair-labeling site. Name-only login; every answer is saved to SQLite right away.
Standard library only. Reads DATA_DIR/pairs.json, writes DATA_DIR/labels.db."""
import csv
import io
import json
import os
import random
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DATA = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data"))
PORT = int(os.environ.get("PORT", "8096"))
CODE = os.environ.get("SURVEY_CODE", "")  # goes in the doctors' link as ?k=...; empty = no check
ADMIN = os.environ.get("ADMIN_CODE", "")  # needed for /export.csv and /progress
ORIGINS = set(os.environ.get("ALLOW_ORIGINS", "https://sh-islam.github.io").split(","))

PAIRS = json.load(open(os.path.join(DATA, "pairs.json"), encoding="utf-8"))["pairs"]
DB = os.path.join(DATA, "labels.db")
FIELDS = ["name", "pair_id", "q1", "q2", "q3", "unsure", "comment", "ms", "first_at", "updated_at"]

# answer-key review (cases.html); optional DATA_DIR/cases.json from tools/make_cases.py
_cases_path = os.path.join(DATA, "cases.json")
CASES = json.load(open(_cases_path, encoding="utf-8"))["cases"] if os.path.exists(_cases_path) else []
CASE_BY_ID = {c["id"]: c for c in CASES}
KEY_FIELDS = ["D1", "D2", "D3", "T1", "T2", "T3"]
# optional DATA_DIR/reviewers.json: {"reviewers": [{"name": ...}], "split_sets": [...], "per_case": 1, "seed": 1}
# named reviewers: every case of the other sets, plus their share of each split set; the rest of the split sets
# come after as optional extras. Anyone else who types a name sees every case.
_rev_path = os.path.join(DATA, "reviewers.json")
REVIEWERS = json.load(open(_rev_path, encoding="utf-8")) if os.path.exists(_rev_path) else {"reviewers": []}


def db():
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    return con


with db() as _con:
    _con.execute("PRAGMA journal_mode=WAL")
    _con.execute("""CREATE TABLE IF NOT EXISTS labels (name TEXT, pair_id TEXT, q1 INT, q2 INT, q3 INT,
        unsure INT, comment TEXT, ms INT, first_at TEXT, updated_at TEXT, PRIMARY KEY (name, pair_id))""")
    _con.execute("CREATE TABLE IF NOT EXISTS log (at TEXT, name TEXT, pair_id TEXT, body TEXT)")
    # t is the browser's save time, so an older copy from another device never overwrites a newer one
    _con.execute("""CREATE TABLE IF NOT EXISTS case_answers (name TEXT, case_id TEXT, body TEXT, done INT, t INT,
        first_at TEXT, updated_at TEXT, PRIMARY KEY (name, case_id))""")


def assigned(name):
    # optional DATA_DIR/assign.json {"name": ["p001", ...]}; anyone not listed gets every pair
    path = os.path.join(DATA, "assign.json")
    ids = json.load(open(path, encoding="utf-8")).get(name) if os.path.exists(path) else None
    return [p for p in PAIRS if p["id"] in set(ids)] if ids else PAIRS


def clean_name(s):
    return " ".join(str(s or "").lower().split())[:40]


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


OPTIONAL_SET = "More cases (optional)"


def build_assignment():
    # a split set's cases are dealt out evenly at random (per_case reviewers each); other sets go to everyone.
    # The seed keeps the split the same on every restart.
    people = [clean_name(p["name"]) for p in REVIEWERS.get("reviewers", [])]
    split, per_case = set(REVIEWERS.get("split_sets", [])), int(REVIEWERS.get("per_case", 1))
    rng = random.Random(REVIEWERS.get("seed", 1))
    out = {n: set() for n in people}
    for s in dict.fromkeys(c["set"] for c in CASES):
        ids = [c["id"] for c in CASES if c["set"] == s]
        if s not in split:
            for n in people:
                out[n].update(ids)
            continue
        load = dict.fromkeys(people, 0)
        rng.shuffle(ids)
        for cid in ids:
            order = people[:]
            rng.shuffle(order)
            for n in sorted(order, key=lambda n: load[n])[:per_case]:
                out[n].add(cid)
                load[n] += 1
    return out


ASSIGN = build_assignment()


def required(name, case_id):
    return name not in ASSIGN or case_id in ASSIGN[name]


def my_cases(name):
    # a named reviewer's own cases first, then everyone else's as optional extras
    if name not in ASSIGN:
        return CASES
    mine = [c for c in CASES if c["id"] in ASSIGN[name]]
    return mine + [dict(c, set=OPTIONAL_SET, optional=True) for c in CASES if c["id"] not in ASSIGN[name]]


def clean_answer(case, a):
    f = a.get("fields") if isinstance(a.get("fields"), dict) else {}
    notes = a.get("notes") if isinstance(a.get("notes"), dict) else {}
    opts = {o for g in case["groups"] for o in g["options"]}
    diff_fields = [k for k in KEY_FIELDS if k in (a.get("diff_fields") or [])]
    return {"fields": {k: (case["key"][k] if f.get(k) is None else str(f[k]))[:4000] for k in KEY_FIELDS},
            "differs": bool(a.get("differs")),
            "groups": [g for g in a.get("groups") or [] if g in opts],
            "diff_fields": diff_fields,
            # one "how it changes" note per ticked field
            "notes": {k: str(notes[k])[:4000] for k in diff_fields if notes.get(k)},
            "done": bool(a.get("done")),
            "ms": max(0, min(int(a.get("ms") or 0), 24 * 3600_000)),
            "t": int(a.get("t") or 0)}


def squash(s):
    return " ".join(str(s or "").split())


def case_rows():
    with db() as con:
        return con.execute("SELECT * FROM case_answers ORDER BY name, case_id").fetchall()


def case_export():
    # one row per person and case; <field>_changed = the clinician edited the key
    # required = 1 for the person's own cases, 0 for optional extras they chose to do
    head = ["name", "case_id", "case_title", "required", "done"]
    for k in KEY_FIELDS:
        head += [f"{k}_changed", k]
    head += ["differs", "groups", "diff_fields"] + [f"{k}_how" for k in KEY_FIELDS] + ["minutes", "first_at", "updated_at"]
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(head)
    for r in case_rows():
        c, a = CASE_BY_ID.get(r["case_id"]), json.loads(r["body"])
        if not c:
            continue
        row = [r["name"], r["case_id"], c["title"], int(required(r["name"], r["case_id"])), int(a["done"])]
        for k in KEY_FIELDS:
            row += [int(squash(a["fields"][k]) != squash(c["key"][k])), a["fields"][k]]
        d = a["differs"]
        row += [int(d), " | ".join(a["groups"]) if d else "", " ".join(a["diff_fields"]) if d else ""]
        row += [(a.get("notes") or {}).get(k, "") if d else "" for k in KEY_FIELDS]
        row += [round(a["ms"] / 60000, 1), r["first_at"], r["updated_at"]]
        w.writerow(row)
    return out.getvalue().encode("utf-8-sig")


class Handler(BaseHTTPRequestHandler):
    def cors(self):
        origin = self.headers.get("Origin")
        if origin in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def reply(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/health":
            return self.reply(200, {"ok": True, "pairs": len(PAIRS), "cases": len(CASES)})

        if url.path == "/cases/session":
            if CODE and q.get("k") != CODE:
                return self.reply(403, {"error": "bad link"})
            name = clean_name(q.get("name"))
            if not name:
                return self.reply(400, {"error": "name required"})
            cases = my_cases(name)
            with db() as con:
                rows = con.execute("SELECT case_id, body FROM case_answers WHERE name=?", (name,)).fetchall()
            out = {"name": name, "cases": cases, "answers": {r["case_id"]: json.loads(r["body"]) for r in rows}}
            if not cases:
                out["message"] = "No cases are assigned to this name."
            return self.reply(200, out)

        if url.path == "/cases/reviewers":
            # names for the sign-in buttons; served here so they stay out of the public page
            if CODE and q.get("k") != CODE:
                return self.reply(403, {"error": "bad link"})
            return self.reply(200, {"names": [p["name"] for p in REVIEWERS.get("reviewers", [])]})

        if url.path in ("/cases/export.csv", "/cases/progress"):
            if not ADMIN or q.get("k") != ADMIN:
                return self.reply(403, {"error": "admin only"})
            if url.path == "/cases/export.csv":
                return self.reply(200, case_export(), "text/csv; charset=utf-8")
            done = {}
            for r in case_rows():
                done[r["name"]] = done.get(r["name"], 0) + r["done"]
            req_done = {}
            for r in case_rows():
                if r["done"] and required(r["name"], r["case_id"]):
                    req_done[r["name"]] = req_done.get(r["name"], 0) + 1
            people = {n: f"{req_done.get(n, 0)}/{len(ASSIGN.get(n, CASES))} required done, {done.get(n, 0)} done in all"
                      for n in sorted(set(done) | set(ASSIGN))}
            per_case = {c["id"]: sorted(n for n in ASSIGN if c["id"] in ASSIGN[n]) for c in CASES}
            return self.reply(200, {"people": people, "assigned_reviewers": per_case})

        if url.path == "/session":
            if CODE and q.get("k") != CODE:
                return self.reply(403, {"error": "bad link"})
            name = clean_name(q.get("name"))
            if not name:
                return self.reply(400, {"error": "name required"})
            with db() as con:
                rows = con.execute("SELECT * FROM labels WHERE name=?", (name,)).fetchall()
            labels = {r["pair_id"]: {k: r[k] for k in ("q1", "q2", "q3", "unsure", "comment")} for r in rows}
            return self.reply(200, {"name": name, "pairs": assigned(name), "labels": labels})

        if url.path in ("/export.csv", "/progress"):
            if not ADMIN or q.get("k") != ADMIN:
                return self.reply(403, {"error": "admin only"})
            with db() as con:
                rows = con.execute("SELECT * FROM labels ORDER BY name, pair_id").fetchall()
            if url.path == "/progress":
                done = {}
                for r in rows:
                    done[r["name"]] = done.get(r["name"], 0) + 1
                return self.reply(200, {n: f"{c}/{len(assigned(n))}" for n, c in done.items()})
            out = io.StringIO()
            w = csv.writer(out)
            w.writerow(FIELDS)
            w.writerows([[r[f] for f in FIELDS] for r in rows])
            return self.reply(200, out.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8")

        self.reply(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/label", "/cases/answer"):
            return self.reply(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 40000:
                raise ValueError("too big")
            b = json.loads(self.rfile.read(n))
            if not isinstance(b, dict):
                raise ValueError("not an object")
        except (ValueError, json.JSONDecodeError):
            return self.reply(400, {"error": "bad body"})
        if CODE and b.get("k") != CODE:
            return self.reply(403, {"error": "bad link"})
        if path == "/cases/answer":
            return self.case_answer(b)

        name, pid = clean_name(b.get("name")), b.get("pair_id")
        qs = [b.get(f"q{i}") for i in (1, 2, 3)]
        if not name or pid not in {p["id"] for p in assigned(name)} or any(v not in (1, 2, 3) for v in qs):
            return self.reply(400, {"error": "bad label"})
        unsure = 1 if b.get("unsure") else 0
        comment = str(b.get("comment") or "")[:2000]
        ms = max(0, min(int(b.get("ms") or 0), 3600_000))
        t = now()
        with db() as con:
            # revisits overwrite the answers but add to the time spent
            con.execute("""INSERT INTO labels VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(name, pair_id) DO UPDATE SET q1=excluded.q1, q2=excluded.q2, q3=excluded.q3,
                unsure=excluded.unsure, comment=excluded.comment, ms=labels.ms+excluded.ms,
                updated_at=excluded.updated_at""", (name, pid, *qs, unsure, comment, ms, t, t))
            con.execute("INSERT INTO log VALUES (?,?,?,?)", (t, name, pid, json.dumps(
                {"q": qs, "unsure": unsure, "comment": comment, "ms": ms})))
            done = con.execute("SELECT COUNT(*) FROM labels WHERE name=?", (name,)).fetchone()[0]
        self.reply(200, {"ok": True, "done": done})

    def case_answer(self, b):
        name, case = clean_name(b.get("name")), CASE_BY_ID.get(b.get("case_id"))
        if not name or not case or not isinstance(b.get("answer"), dict):
            return self.reply(400, {"error": "bad answer"})
        try:
            a = clean_answer(case, b["answer"])
        except (TypeError, ValueError):
            return self.reply(400, {"error": "bad answer"})
        body, t = json.dumps(a, ensure_ascii=False), now()
        with db() as con:
            con.execute("""INSERT INTO case_answers VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(name, case_id) DO UPDATE SET body=excluded.body, done=excluded.done, t=excluded.t,
                updated_at=excluded.updated_at WHERE excluded.t >= case_answers.t""",
                        (name, case["id"], body, int(a["done"]), a["t"], t, t))
            con.execute("INSERT INTO log VALUES (?,?,?,?)", (t, name, "case:" + case["id"], body))
        self.reply(200, {"ok": True})

    def log_request(self, code="-", size="-"):
        # path only: the query holds names and the link code
        print(f"{now()} {self.command} {urlparse(self.path).path} {code}", flush=True)


if __name__ == "__main__":
    print(f"{len(PAIRS)} pairs, {len(CASES)} cases, reviewers {[f'{n}:{len(v)}' for n, v in ASSIGN.items()]}, "
          f"port {PORT}, code check {'on' if CODE else 'off'}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
