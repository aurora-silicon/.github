#!/usr/bin/env python3
"""Offline tests for pr-readiness.py (mocked GitHub API, no network).

Usage: python3 -I .github/aurora/pr-readiness-test.py [path to pr-readiness.py]
"""
import importlib.util, os, sys
os.environ.update(REPO="o/r", GITHUB_TOKEN="x")
spec = importlib.util.spec_from_file_location("prr", sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "pr-readiness.py")); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
H = "a" * 40; X = "b" * 40; MB = "c" * 40; MB2 = "d" * 40; TIP = "e" * 40; TIP2 = "f" * 40
TREES = {}      # sha -> {path: entry} ; entry = blob text, or ("commit", oid) for a gitlink, or (blob, mode)
BASEFILES = {}  # sha -> files changed vs base
MBASE = {}      # sha -> merge base with the base branch
AHEAD = {}      # (a, b) -> status
FAIL = set()    # api kinds that error
def ent(v):
    if isinstance(v, tuple) and v[0] == "commit": return (v[1], 57344, "commit")
    if isinstance(v, tuple): return (v[0], v[1], "blob")
    return (v, 33188, "blob")
def request(method, path, body=None, tries=4):
    if "/commits/" in path:
        tok = path.rsplit("/", 1)[1]
        for s in TREES:
            if s.startswith(tok): return {"sha": s}
        raise SystemExit("404")
    if "/compare/" in path:
        if "compare" in FAIL: raise SystemExit("HTTP 403 rate limit")
        a, b = path.split("/compare/")[1].split("?")[0].split("...")
        if a in (MB, MB2):
            return {"merge_base_commit": {"sha": a}, "status": AHEAD.get((a, b), "behind"), "files": []}
        fl = [f if isinstance(f, dict) else {"filename": f} for f in BASEFILES.get(b, [])][:300]
        return {"merge_base_commit": {"sha": MBASE.get(b, MB)}, "status": "ahead", "files": fl}
    raise AssertionError(path)
def graphql(q, **v):
    if "graphql" in FAIL: raise SystemExit("GraphQL: error")
    out = {}
    for k, e in v.items():
        if k in ("owner", "name"): continue
        if k.startswith("c"):
            out[k] = {"oid": e} if e in TREES else None
            continue
        sha, d = e.split(":", 1)
        if sha not in TREES: out[k] = None; continue
        pre = d + "/" if d else ""
        ents = {}
        for pth, val in TREES[sha].items():
            if pth.startswith(pre) and "/" not in pth[len(pre):]:
                o, mo, ty = ent(val); ents[pth[len(pre):]] = {"name": pth[len(pre):], "oid": o, "mode": mo, "type": ty}
        dir_exists = (d == "") or any(p.startswith(pre) for p in TREES[sha])
        out[k] = {"__typename": "Tree", "entries": list(ents.values())} if dir_exists else None
    return {"repository": out}
m.request = request; m.graphql = graphql
def pr(files, body="", comments=(), checks=()):
    return {"number": 1, "baseRefName": "main", "baseRefOid": TIP, "body": body, "url": "u",
            "files": {"totalCount": len(files), "nodes": [{"path": f, "changeType": "MODIFIED"} for f in files]},
            "comments": {"nodes": [{"body": c, "url": "c"} for c in comments]},
            "commits": {"nodes": [{"commit": {"committedDate": "2026-01-01T00:00:00Z", "statusCheckRollup": {"contexts": {"nodes": list(checks)}}}}]}}
def reset():
    m._same.clear(); m._resolved.clear(); m._head_mb.clear(); m.RATE.clear(); m._eq.clear(); m.UNSURE.clear(); m.CARRIED.clear()
    for d in (TREES, BASEFILES, MBASE, AHEAD): d.clear()
    FAIL.clear()
fails = 0
def check(name, got, want):
    global fails
    ok = got == want; fails += not ok
    print(("PASS " if ok else "FAIL ") + name, "" if ok else f"got={got!r} want={want!r}")
row = f"J616s tested at {X[:8]}: boots, 0 failed units"
R = lambda p: m.find_row(p, {}, H)[0]
reset(); TREES[H] = {"d/f.c": "1", "main.c": "9"}; TREES[X] = {"d/f.c": "1", "main.c": "8"}; BASEFILES[X] = ["d/f.c"]
check("merge-forward keeps row", R(pr(["d/f.c"], body=row)), "ok")
# A comment can be a request for testing or a progress report (#43).
for source, sha in (("head", H[:12]), ("same files", X[:12])):
    for reason, text in (
        ("placeholder", f"`{sha} on <your Mac>: PASS`"),
        ("board in request", f"J714s: `{sha} on <your Mac>: PASS`"),
        ("model placeholder", f"`{sha} on <your MacBook>: PASS`"),
        ("escaped placeholder", f"J714s `{sha} on &lt;board&gt;: PASS`"),
        ("unfinished", f"Booted `aura.bin` from run 51030053932 (`{sha}`) once via aura-try on J614s:\n"
                       "Leaving out PASS until I test HDMI."),
        ("other sentence", f"J614s booted {sha}. The old image passed."),
        ("negated pass", f"J614s did not pass at {sha}"),
        ("withheld pass", f"J614s at {sha}: no PASS yet"),
        ("zero failed alone", f"J614s {sha} booted, 0 failed units"),
    ):
        check(f"{source} comment rejects {reason}", R(pr(["d/f.c"], comments=[text])), "missing")
    for result in ("PASS", "passed", "Passes"):
        check(f"{source} comment accepts {result}",
              R(pr(["d/f.c"], comments=[f"K114s {sha} smoke {result}, 0 failed units"])), "ok")
    check(f"{source} body keeps booted", R(pr(["d/f.c"], body=f"J614s booted {sha}")), "ok")
    check(f"{source} body rejects template",
          R(pr(["d/f.c"], body=f"J614s: `{sha} on <your Mac>: PASS`")), "missing")
reset(); TREES[H] = {"f.c": "2"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]
check("changed file drops row", R(pr(["f.c"], body=row)), "missing")
reset(); TREES[H] = {"f.c": "1", "g.c": "base"}; TREES[X] = {"f.c": "1", "g.c": "pr"}; BASEFILES[X] = ["f.c", "g.c"]
check("revert of a PR file drops row", R(pr(["f.c"], body=row)), "missing")
reset(); TREES[H] = {"f.c": "1", "n.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]
check("added file drops row", R(pr(["f.c", "n.c"], body=row)), "missing")
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]
p = pr(["f.c"], body=row); p["files"]["totalCount"] = 101
check("truncated list fails closed", R(p), "missing")
reset(); TREES[H] = {"f.c": "1"}
check("unknown sha fails closed", R(pr(["f.c"], body=row)), "missing")
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]
check("no Mac on the line", R(pr(["f.c"], body=f"tested at {X[:8]}: pass")), "missing")
check("merged line not a row", R(pr(["f.c"], body=f"Merged {X[:8]} on J616s, tested ok")), "missing")
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = [f"x{i}" for i in range(300)]
check("300-file base diff fails closed", R(pr(["f.c"], comments=[row + ", PASS"])), "missing")
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = []
check("row commit already on base fails closed", R(pr(["f.c"], body=row)), "missing")
# reviewer finding 1: submodule bump, mode change, symlink swap
reset(); TREES[H] = {"aura": ("commit", "y" * 40)}; TREES[X] = {"aura": ("commit", "x" * 40)}; BASEFILES[X] = ["aura"]
check("submodule bump drops row", R(pr(["aura"], body=row)), "missing")
reset(); TREES[H] = {"aura": ("commit", "x" * 40)}; TREES[X] = {"aura": ("commit", "x" * 40)}; BASEFILES[X] = ["aura"]
check("same submodule pin keeps row", R(pr(["aura"], body=row)), "ok")
reset(); TREES[H] = {"s.sh": ("1", 33261)}; TREES[X] = {"s.sh": ("1", 33188)}; BASEFILES[X] = ["s.sh"]
check("mode change drops row", R(pr(["s.sh"], body=row)), "missing")
# reviewer finding 6: base moved backwards / retarget
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]; MBASE[X] = MB2; MBASE[H] = MB; AHEAD[(MB2, MB)] = "behind"
check("older base drops row", R(pr(["f.c"], body=row)), "missing")
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]; MBASE[X] = MB2; MBASE[H] = MB; AHEAD[(MB2, MB)] = "ahead"
check("newer base keeps row", R(pr(["f.c"], body=row)), "ok")
# reviewer finding 3: errors and low rate are 'unknown', never ok
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]; FAIL.add("graphql")
check("graphql error -> unknown", m.same_pr_files(pr(["f.c"]), X, H), None)
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]; FAIL.add("compare")
check("compare error -> unknown", m.same_pr_files(pr(["f.c"]), X, H), None)
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]; m.RATE["core"] = 10
check("low rate -> unknown", m.same_pr_files(pr(["f.c"]), X, H), None)
# hw-row-ok via evaluate(): carry, drop, keep-on-unknown, anchor stays on labelled commit
def ev(p, prev):
    p.update(headRefOid=H, createdAt="2026-01-01T00:00:00Z", mergeable="MERGEABLE", title="t", author={"login": "u"},
             labels={"nodes": [{"name": "hw-row-ok"}]}, latestOpinionatedReviews={"nodes": []}, reviews={"nodes": []}, reviewDecision=None)
    want, have_after, body, hwok, _ = m.evaluate(p, [], prev)
    return ("needs-hw-row" not in want, "hw-row-ok" in have_after, hwok)
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]
check("hwok carried, anchor kept", ev(pr(["f.c"]), X), (True, True, X))
reset(); TREES[H] = {"f.c": "2"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]
check("hwok dropped on change", ev(pr(["f.c"]), X), (False, False, ""))
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]; FAIL.add("graphql")
check("hwok kept but not counted on unknown", ev(pr(["f.c"]), X), (False, True, X))
reset(); TREES[H] = {"f.c": "1"}
check("hwok set on this head", ev(pr(["f.c"]), ""), (True, True, H))
# CI (reviewer finding 2)
def CR(n, c, t="2026-01-01T00:00:00Z", wf=".github/workflows/a.yml", app=15368, s="COMPLETED"):
    return {"__typename": "CheckRun", "name": n, "status": s, "conclusion": c, "detailsUrl": "d", "startedAt": t,
            "checkSuite": {"app": {"databaseId": app}, "workflowRun": {"workflow": {"resourcePath": wf}} if wf else None}}
C = lambda *cs: m.ci_state(pr([], checks=list(cs)))[0]
PERF = lambda state: {"__typename": "StatusContext", "context": "perf-gate", "state": state, "targetUrl": None}
check("advisory perf-gate failure does not block", C(CR("build", "SUCCESS"), PERF("FAILURE")), "ok")
check("advisory perf-gate success is not CI", C(PERF("SUCCESS")), C())
check("other failed statuses still block", C(CR("build", "SUCCESS"), dict(PERF("FAILURE"), context="perf-gate-build")), "failing")
check("cancelled then newer success = ok", C(CR("pr-text", "CANCELLED", "T1"), CR("pr-text", "SUCCESS", "T2")), "ok")
check("success then newer cancel = failing", C(CR("b", "SUCCESS", "T1"), CR("b", "CANCELLED", "T2")), "failing")
check("same name other workflow = failing", C(CR("build", "CANCELLED", "T1", wf="x.yml"), CR("build", "SUCCESS", "T2", wf="y.yml")), "failing")
check("same name other app = failing", C(CR("build", "CANCELLED", "T1"), CR("build", "SUCCESS", "T2", app=999)), "failing")
check("no workflow identity = failing", C(CR("b", "CANCELLED", "T1", wf=None), CR("b", "SUCCESS", "T2", wf=None)), "failing")
check("cancelled alone = failing", C(CR("pr-text", "CANCELLED")), "failing")
check("failure + newer success twin = failing", C(CR("build", "FAILURE", "T1"), CR("build", "SUCCESS", "T2")), "failing")
check("pr-text failure + newer success = ok", C(CR("pr-text", "FAILURE", "T1"), CR("pr-text", "SUCCESS", "T2")), "ok")
check("pr-text success then newer failure = failing", C(CR("pr-text", "SUCCESS", "T1"), CR("pr-text", "FAILURE", "T2")), "failing")
check("pr-text failure + newer queued run = pending", C(dict(CR("pr-text", "FAILURE"), databaseId=1), dict(CR("pr-text", None, t=None, s="QUEUED"), databaseId=2)), "pending")
check("pr-text failure from another workflow = failing", C(CR("pr-text", "FAILURE", "T1", wf="x.yml"), CR("pr-text", "SUCCESS", "T2", wf="y.yml")), "failing")
check("reusable-workflow pr-text failure + newer success = ok", C(CR("pr-text / pr-text", "FAILURE", "T1"), CR("pr-text / pr-text", "SUCCESS", "T2")), "ok")
check("other check named like pr-text = failing", C(CR("pr-text-lint", "FAILURE", "T1"), CR("pr-text-lint", "SUCCESS", "T2")), "failing")
check("pr-text failure alone = failing", C(CR("pr-text", "FAILURE")), "failing")
check("cancelled + skipped = failing", C(CR("b", "CANCELLED", "T1"), CR("b", "SKIPPED", "T2")), "failing")
skipped = [CR(name, "SKIPPED") for name in ("Apple build", "Host tests", "KUnit plan", "KUnit matrix")]
check("skipped-only CI still requires a successful check", C(*skipped), "pending")
check("neutral-only CI still requires a successful check", C(CR("build", "NEUTRAL")), "pending")
check("only successful checks contribute to the count",
      m.ci_state(pr([], checks=skipped + [CR("build", "SUCCESS"), CR("optional", "NEUTRAL")])),
      ("ok", "1 check passed"))
check("superseded checks do not inflate the count",
      m.ci_state(pr([], checks=[CR("pr-text", "FAILURE", "T1"), CR("pr-text", "SUCCESS", "T2")])),
      ("ok", "1 check passed"))
check("no reported CI retains the hardware-only path", C(), "none")
old = dict(CR("build", "CANCELLED"), databaseId=1)
new = dict(CR("build", None, t=None, s="QUEUED"), databaseId=2)
check("new queued rerun supersedes cancellation", C(old, new), "pending")
# a fork's run that waits for approval has a check suite and no check run
def SU(name, c="ACTION_REQUIRED"): return {"conclusion": c, "workflowRun": {"workflow": {"name": name, "resourcePath": name + ".yml"}}}
def W(suites, *cs, more=False):
    p = pr([], checks=cs); p["commits"]["nodes"][0]["commit"]["checkSuites"] = {"pageInfo": {"hasNextPage": more}, "nodes": suites}
    return m.ci_state(p)
tests, text, own = SU("tests"), SU("pr-text"), SU("pr-readiness")
check("runs waiting for approval = pending, each named once", W([tests, text, text, own]), ("pending", "waiting for approval to run: pr-text, tests"))
check("skipped twin does not hide a waiting run", W([tests], CR("unit", "SKIPPED", wf="tests.yml")), ("pending", "waiting for approval to run: tests"))
check("another workflow's success does not hide a waiting run",
      W([tests, text], CR("pr-text", "SUCCESS", wf="pr-text.yml")), ("pending", "waiting for approval to run: tests"))
check("waiting twin of a workflow that passed is ignored", W([tests], CR("unit", "SUCCESS", wf="tests.yml")), ("ok", "1 check passed"))
check("waiting twin of a running workflow is ignored", W([tests], CR("unit", None, wf="tests.yml", s="IN_PROGRESS")), ("pending", "running: unit"))
check("a failure is reported before a waiting run", W([tests], CR("lint", "FAILURE"))[0], "failing")
check("a waiting run is reported before a running check",
      W([tests], CR("lint", None, s="IN_PROGRESS")), ("pending", "waiting for approval to run: tests"))
check("only this bot's own run waiting = no CI", W([own])[0], "none")
check("a skipped workflow is not waiting", W([SU("kunit", "SKIPPED")], CR("unit", "SUCCESS", wf="tests.yml")), ("ok", "1 check passed"))
check("more than 100 check suites reads as pending", W([], CR("unit", "SUCCESS"), more=True)[0], "pending")
check("only the full query reads check suites", ["checkSuites(" in q for q in (m.DETAIL_Q_FULL, m.DETAIL_Q_BASIC)], [True, False])
for label, value in (
    ("separate SHA", f"J615 passed on the previous build. Current commit {H[:8]}."),
    ("not yet", f"Not yet: J615 smoke passed {H[:8]}."),
    ("explicit failure", f"J615 {H[:8]} smoke failed."),
    ("caption", f"J615 {H[:8]} smoke."),
    ("queued", f"J615 {H[:8]} smoke queued."),
    ("partial failure", f"J615 {H[:8]} boot passed. Smoke failed."),
    ("section caption", f"**Tested:** J615 {H[:8]} smoke."),
    ("zero-numerator pass", f"J615 {H[:8]}: passed 0/3 deep-sleep cycles."),
    ("zero-numerator ratio", f"J615 {H[:8]}: boot ok, s2idle 0/10."),
):
    check("row rejects " + label, m.is_row(value, H), False)
check("row accepts measured pass", m.is_row(f"J615 {H[:8]} smoke passed, 0 failed units.", H), True)
check("row accepts K-series board", m.is_row(f"K114s {H[:8]} booted clean, 0 failed units.", H), True)
check("row accepts K116s board", m.is_row(f"K116s {H[:8]} passed 10/10 cycles.", H), True)
check("row accepts nonzero ratio", m.is_row(f"J615 {H[:8]}: passed 10/10 deep-sleep cycles.", H), True)
R_sec = lambda p: m.find_row(p, m.structure(p["body"])[0], H)[0]
check("no runtime change exempts docs/host PR",
      R_sec(pr([], body="**Tested:** No runtime change: host tests 12/12 passed.")), "ok")
check("no runtime change verified on hardware is not an exemption",
      R_sec(pr([], body=f"**Tested:** Host tests passed at {H[:8]}; no runtime change verified on hardware yet.")), "missing")
check("no runtime effect tested yet is not an exemption",
      R_sec(pr([], body="**Tested:** No runtime effect has been tested on J714s.")), "missing")
check("Not yet field cannot supply a row",
      R(pr([], body=f"**Not yet:** J615 {H[:8]} smoke passed.")), "missing")
check("carried row rejects caption", R(pr(["f.c"], body=f"J615 {X[:8]} smoke.")), "missing")
app = {"author": {"login": "aurora-silicon-review[bot]"}, "authorAssociation": "NONE",
       "state": "APPROVED", "commit": {"oid": H}, "submittedAt": "T1", "body": "", "url": "a"}
review_pr = pr([])
review_pr.update(author={"login": "author"}, latestOpinionatedReviews={"nodes": []},
                 reviews={"nodes": [app]})
check("current App approval from review history", m.review_state(review_pr, H)[0][0], "ok")
review_pr["reviews"]["nodes"].append(dict(app, state="DISMISSED", submittedAt="T2"))
check("dismissed App approval no longer counts", m.review_state(review_pr, H)[0][0], "missing")
# re-review finding 1: head renames old.c -> new.c, row commit still had old.c
reset(); TREES[H] = {"new.c": "1"}; TREES[X] = {"new.c": "1", "old.c": "0"}; BASEFILES[X] = ["new.c"]
BASEFILES[H] = [{"filename": "new.c", "previous_filename": "old.c"}]
check("rename at head drops row (old path compared)", R(pr(["new.c"], body=row)), "missing")
# re-review finding 3: a PR file missing from the head listing is unknown
reset(); TREES[H] = {"x.c": "1"}; TREES[X] = {"x.c": "1"}; BASEFILES[X] = ["f.c"]
check("PR file missing at head -> unknown", m.same_pr_files(pr(["f.c"]), X, H), None)
# persistent cache: definite answers reused without API calls; unknown never stored
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]; FAIL.add("graphql")
check("unknown not cached", (m.same_pr_files(pr(["f.c"]), X, H), len(m._eq)), (None, 0))
reset(); m._eq[f"{TIP}|{X}|{H}"] = False; FAIL.update({"graphql", "compare"})
check("cached answer used without calls", m.same_pr_files(pr(["f.c"]), X, H), False)
# App review: the cache is keyed by the base tip; a moved base is compared afresh
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]
p1 = pr(["f.c"])
check("true at base tip 1", m.same_pr_files(p1, X, H), True)
m._same.clear(); m._head_mb.clear(); MBASE[X] = MB2; MBASE[H] = MB; AHEAD[(MB2, MB)] = "behind"
p2 = pr(["f.c"]); p2["baseRefOid"] = TIP2
check("moved base re-evaluated (cached true not reused)", m.same_pr_files(p2, X, H), False)
check("both answers cached under their own tips", (m._eq.get(f"{TIP}|{X}|{H}"), m._eq.get(f"{TIP2}|{X}|{H}")), (True, False))
p3 = pr(["f.c"]); p3["baseRefOid"] = ""
m._same.clear()
check("missing base tip -> unknown", m.same_pr_files(p3, X, H), None)
# readiness reads every check context of the head, not only the first 100
def CRn(n, c): return {"__typename": "CheckRun", "name": n, "status": "COMPLETED", "conclusion": c, "detailsUrl": "d", "startedAt": "T"}
pages = [[CRn(f"ok{i}", "SUCCESS") for i in range(100)], [CRn("late-fail", "FAILURE")]]
def gq(q, **v):
    assert "contexts(first:100,after:$after)" in q and v["oid"] == "c" * 40
    return {"repository": {"object": {"statusCheckRollup": {"contexts": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": pages[1]}}}}}
m.graphql = gq
P = {"url": "u", "commits": {"nodes": [{"commit": {"oid": "c" * 40, "committedDate": "2026-01-01T00:00:00Z", "statusCheckRollup": {"contexts": {
    "pageInfo": {"hasNextPage": True, "endCursor": "X"}, "nodes": list(pages[0])}}}}]}}
m.more_contexts("o", "r", P)
check("failure on page 2 is seen", m.ci_state(P)[0], "failing")
def gq_inf(q, **v):
    return {"repository": {"object": {"statusCheckRollup": {"contexts": {"pageInfo": {"hasNextPage": True, "endCursor": "Y"}, "nodes": [CRn("x", "SUCCESS")]}}}}}
m.graphql = gq_inf
P2 = {"url": "u", "commits": {"nodes": [{"commit": {"oid": "c" * 40, "committedDate": "2026-01-01T00:00:00Z", "statusCheckRollup": {"contexts": {
    "pageInfo": {"hasNextPage": True, "endCursor": "X"}, "nodes": [CRn("a", "SUCCESS")]}}}}]}}
m.more_contexts("o", "r", P2)
check("more than 1000 contexts reads as pending", m.ci_state(P2)[0], "pending")
for name, resp in (("null commit", {"repository": {"object": None}}), ("null rollup", {"repository": {"object": {"statusCheckRollup": None}}}),
                   ("no pageInfo", {"repository": {"object": {"statusCheckRollup": {"contexts": {"nodes": []}}}}})):
    m.graphql = lambda q, _r=resp, **v: _r
    P3 = {"url": "u", "commits": {"nodes": [{"commit": {"oid": "c" * 40, "committedDate": "2026-01-01T00:00:00Z", "statusCheckRollup": {"contexts": {
        "pageInfo": {"hasNextPage": True, "endCursor": "X"}, "nodes": [CRn("a", "SUCCESS")]}}}}]}}
    m.more_contexts("o", "r", P3)
    check(f"green first page + {name} on page 2 reads as pending", m.ci_state(P3)[0], "pending")
P4 = {"url": "u", "commits": {"nodes": [{"commit": {"oid": "c" * 40, "committedDate": "2026-01-01T00:00:00Z", "statusCheckRollup": {"contexts": {
    "pageInfo": {"hasNextPage": True, "endCursor": None}, "nodes": [CRn("a", "SUCCESS")]}}}}]}}
m.more_contexts("o", "r", P4)
check("next page without a cursor reads as pending", m.ci_state(P4)[0], "pending")
for name, pi in (("empty pageInfo", {}), ("null hasNextPage", {"hasNextPage": None, "endCursor": "Z"})):
    m.graphql = lambda q, _p=pi, **v: {"repository": {"object": {"statusCheckRollup": {"contexts": {"pageInfo": _p, "nodes": []}}}}}
    P5 = {"url": "u", "commits": {"nodes": [{"commit": {"oid": "c" * 40, "committedDate": "2026-01-01T00:00:00Z", "statusCheckRollup": {"contexts": {
        "pageInfo": {"hasNextPage": True, "endCursor": "X"}, "nodes": [CRn("a", "SUCCESS")]}}}}]}}
    m.more_contexts("o", "r", P5)
    check(f"green first page + {name} on page 2 reads as pending", m.ci_state(P5)[0], "pending")
P6 = {"url": "u", "commits": {"nodes": [{"commit": {"oid": "c" * 40, "committedDate": "2026-01-01T00:00:00Z", "statusCheckRollup": {"contexts": {
    "pageInfo": {}, "nodes": [CRn("a", "SUCCESS")]}}}}]}}
m.more_contexts("o", "r", P6)
check("first page with an empty pageInfo reads as pending", m.ci_state(P6)[0], "pending")
for name, pi in (("absent", "ABSENT"), ("null", None)):
    c = {"nodes": [CRn("a", "SUCCESS")]}
    if pi != "ABSENT":
        c["pageInfo"] = pi
    P7 = {"url": "u", "commits": {"nodes": [{"commit": {"oid": "c" * 40, "committedDate": "2026-01-01T00:00:00Z", "statusCheckRollup": {"contexts": c}}}]}}
    m.more_contexts("o", "r", P7)
    check(f"first page with {name} pageInfo reads as pending", m.ci_state(P7)[0], "pending")
P8 = {"url": "u", "commits": {"nodes": [{"commit": {"oid": "c" * 40, "committedDate": "2026-01-01T00:00:00Z", "statusCheckRollup": None}}]}}
m.more_contexts("o", "r", P8)
check("commit without a status rollup is unchanged", m.ci_state(P8)[0], "none")
m.graphql = graphql
# apply order: removals before additions, ready-to-merge first
calls = []
m.request = lambda method, path, body=None, tries=4: calls.append((method, path)) or {}
m.ensure_label = lambda *a: None
m.apply("o", "r", {"number": 1, "labels": {"nodes": [{"name": "ready-to-merge"}, {"name": "area:x"}]}, "comments": {"nodes": []}},
        {"ci-failing"}, {"ready-to-merge", "area:x"}, "body", False, False)
order = [c[0] for c in calls[:3]]
check("apply deletes ready-to-merge first", (order[0], "ready-to-merge" in calls[0][1], order.index("POST") > order.index("DELETE")), ("DELETE", True, True))

# App review: an unknown comparison must keep the PR eligible for the next incremental sweep
import json, tempfile
def run_main(prdict, statefile, tree_fail):
    reset_keep = dict(TREES), dict(BASEFILES)
    m._same.clear(); m._resolved.clear(); m._head_mb.clear(); m.RATE.clear(); m.UNSURE.clear(); m._eq.clear(); m.CARRIED.clear()
    seen = []
    def gql(q, **v):
        if "pullRequests(states:OPEN" in q:
            return {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [
                {"number": 1, "updatedAt": "U1", "headRefOid": H, "baseRefOid": prdict["baseRefOid"], "isDraft": False, "mergeable": "MERGEABLE", "reviewDecision": None,
                 "labels": {"nodes": [{"name": l} for l in prdict["_labels"]]}, "commits": {"nodes": []}}]}}}
        if "pullRequest(number:$n)" in q:
            seen.append(1)
            d = {k: v for k, v in prdict.items() if not k.startswith("_")}
            d["labels"] = {"nodes": [{"name": l} for l in prdict["_labels"]]}
            return {"repository": {"pullRequest": d}}
        if tree_fail:
            raise SystemExit("GraphQL: timeout")
        return graphql(q, **v)
    def req(method, path, body=None, tries=4):
        if method == "GET" and ("/commits/" in path or "/compare/" in path):
            return request(method, path, body)
        if method == "GET":
            raise SystemExit("404")  # CODEOWNERS etc.
        if method == "POST" and path.endswith("/labels"):
            prdict["_labels"] = sorted(set(prdict["_labels"]) | set(body["labels"]))
        if method == "DELETE" and "/labels/" in path:
            prdict["_labels"] = [l for l in prdict["_labels"] if l != path.rsplit("/", 1)[1]]
        return {}
    m.graphql, m.request = gql, req
    os.environ["STATE_FILE"] = statefile; os.environ.pop("PR", None)
    m.main()
    m.graphql, m.request = graphql, request
    return len(seen)
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]
P = pr(["f.c"], body="Tested: " + row + "\nRisk: two-way, M2")
P.update(headRefOid=H, createdAt="2026-01-01T00:00:00Z", mergeable="MERGEABLE", title="t", author={"login": "u", "__typename": "User"},
         latestOpinionatedReviews={"nodes": []}, reviews={"nodes": []}, reviewDecision=None, state="OPEN", isDraft=False,
         comments={"totalCount": 0, "nodes": []}, _labels=[])
sf = tempfile.mktemp()
r0 = run_main(P, sf, tree_fail=True)   # labels settle while the comparison is unknown
r1 = run_main(P, sf, tree_fail=True)   # same listing fingerprint, still unknown
r2 = run_main(P, sf, tree_fail=False)  # same listing fingerprint, API answers: must be read again
check("unknown comparison re-read on next sweep", (r0, r1, r2), (1, 1, 1))
check("recovered comparison clears needs-hw-row", "needs-hw-row" in P["_labels"], False)
r3 = run_main(P, sf, tree_fail=False)
r4 = run_main(P, sf, tree_fail=False)
check("settled PR skipped once stable", r4, 0)
os.unlink(sf)
# App review: a base-only move re-reads PRs whose row was carried (and only those)
reset(); TREES[H] = {"f.c": "1"}; TREES[X] = {"f.c": "1"}; BASEFILES[X] = ["f.c"]
P2 = dict(P); P2["_labels"] = []; P2["baseRefOid"] = TIP
sf = tempfile.mktemp()
run_main(P2, sf, tree_fail=False); run_main(P2, sf, tree_fail=False)
stable = run_main(P2, sf, tree_fail=False)
P2["baseRefOid"] = TIP2
moved = run_main(P2, sf, tree_fail=False)
after = run_main(P2, sf, tree_fail=False)
check("carried row re-read when only the base tip moves", (stable, moved, after), (0, 1, 0))
os.unlink(sf)
reset(); TREES[H] = {"f.c": "1"}
P3 = dict(P); P3["_labels"] = []; P3["baseRefOid"] = TIP; P3["body"] = "Tested: nothing yet\nRisk: two-way, M2"
sf = tempfile.mktemp()
run_main(P3, sf, tree_fail=False); run_main(P3, sf, tree_fail=False)
P3["baseRefOid"] = TIP2
check("PR without a carried row not re-read on a base move", run_main(P3, sf, tree_fail=False), 0)
os.unlink(sf)
# GitHub answers `files: null` when it cannot compute a diff (linux#7257): unknown, not a crash and not an empty PR
RULES = [("/f.c", "gpu")]
def approved_pr(files, labels=(), checks=(CR("build", "SUCCESS"),), suites=()):
    reset(); TREES[H] = {"f.c": "1"}
    p = pr(["f.c"], body="Tested: " + f"J616s tested at {H[:8]}: boots, 0 failed units" + "\nRisk: two-way, M2",
           checks=checks)
    p["commits"]["nodes"][0]["commit"]["checkSuites"] = {"nodes": suites}
    p.update(headRefOid=H, createdAt="2026-01-01T00:00:00Z", mergeable="MERGEABLE", title="t", author={"login": "u"}, files=files,
             labels={"nodes": [{"name": l} for l in labels]}, latestOpinionatedReviews={"nodes": []}, reviewDecision="APPROVED",
             reviews={"nodes": []})
    p["latestOpinionatedReviews"]["nodes"] = [{"state": "APPROVED", "author": {"login": "r"}, "authorAssociation": "MEMBER",
                                               "submittedAt": "2026-01-02T00:00:00Z", "url": "u", "commit": {"oid": H}}]
    return p
for status, expected in (("booted", (True, False)), ("PASS", (False, True))):
    p = approved_pr({"totalCount": 0, "nodes": []})
    p["body"] = "Tested: host checks only\nRisk: two-way, M2"
    p["comments"] = pr([], comments=[f"J614s {H[:8]} {status}"])["comments"]
    want = m.evaluate(p, RULES, "")[0]
    check("labels for comment " + status, ("needs-hw-row" in want, "ready-to-merge" in want), expected)
def ev_files(*args, **kwargs):
    want, _, body, _, _ = m.evaluate(approved_pr(*args, **kwargs), RULES, "")
    return "ready-to-merge" in want, sorted(l for l in want if l.startswith("area:")), 1 in m.UNSURE, "no file list" in body
check("known files: ready, area set", ev_files({"totalCount": 1, "nodes": [{"path": "f.c", "changeType": "MODIFIED"}]}), (True, ["area:gpu"], False, False))
check("null file list: not ready, areas kept, read again", ev_files(None, ["area:gpu"]), (False, ["area:gpu"], True, True))
check("null file nodes: same", ev_files({"totalCount": 0, "nodes": None}), (False, [], True, True))
check("empty file list is known", ev_files({"totalCount": 0, "nodes": []}), (True, [], False, False))
check("approved with a row, no CI: ready", ev_files({"totalCount": 0, "nodes": []}, checks=())[0], True)
check("approved with a row, runs waiting for approval: not ready", ev_files({"totalCount": 0, "nodes": []}, checks=(), suites=[tests, text])[0], False)
P4 = dict(P); P4["_labels"] = []; P4["files"] = None
sf = tempfile.mktemp()
nulls = [run_main(P4, sf, tree_fail=False) for _ in range(3)]
P4["files"] = P["files"]
run_main(P4, sf, tree_fail=False); run_main(P4, sf, tree_fail=False)
check("null file list re-read every sweep until known", (nulls, run_main(P4, sf, tree_fail=False)), ([1, 1, 1], 0))
os.unlink(sf)
# an approved run can pass between two sweeps and leave the listing as it was
P5 = dict(P); P5["_labels"] = []; P5["commits"] = {"nodes": [{"commit": {"checkSuites": {"nodes": [tests]}}}]}
sf = tempfile.mktemp()
waits = [run_main(P5, sf, tree_fail=False) for _ in range(3)]
P5["commits"] = pr([], checks=[CR("unit", "SUCCESS", wf="tests.yml")])["commits"]
run_main(P5, sf, tree_fail=False); run_main(P5, sf, tree_fail=False)
check("waiting run re-read every sweep until it has run", (waits, run_main(P5, sf, tree_fail=False)), ([1, 1, 1], 0))
os.unlink(sf)
sys.exit(1 if fails else 0)
