#!/usr/bin/env python3
"""Aurora Silicon merge-readiness bot.

Keeps one sticky comment and a set of labels on every open pull request of a
repository, from the rules in aurora-silicon/agent-guidelines:
policy/merge-policy.md (CI green, hardware row at the head, one non-author
review), policy/pr-structure.md (body sections, Merge risk) and
docs/MAINTAINER-HANDBOOK.md (what the labels mean).

It reads pull requests with GraphQL and writes only labels and its own
comment. It never checks out or runs pull request code.

Environment:
  GITHUB_TOKEN   token with pull-requests/issues write (required)
  REPO           owner/name (required)
  PR             evaluate this pull request only (event mode)
  STATE_FILE     JSON fingerprints from the previous sweep (optional)
  CUTOFF         ISO date; PRs created before it are not marked needs-template
                 and get a comment only once something happens on them
  COMMENT_NEW    1 = a sweep may create the comment on PRs created after CUTOFF
  DRY_RUN        1 = print what would change, change nothing
  MAX_WRITES     cap on write requests per run (default 400)
  TIME_BUDGET    seconds to spend on pull requests per run (default 720);
                 the rest wait for the next sweep
"""
import base64
import calendar
import fnmatch
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

VERSION = "1"
LOGIC = "5"  # bump when evaluation changes: the next sweep re-reads every PR
MARKER = "<!-- aurora-pr-readiness"
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
REPO = os.environ.get("REPO", "")
DRY = os.environ.get("DRY_RUN") == "1"
CUTOFF = os.environ.get("CUTOFF", "2026-11-25T00:00:00Z")
COMMENT_NEW = os.environ.get("COMMENT_NEW", "1") == "1"
MAX_WRITES = int(os.environ.get("MAX_WRITES", "400"))
TIME_BUDGET = int(os.environ.get("TIME_BUDGET", "720"))
POLICY = "https://github.com/aurora-silicon/agent-guidelines/blob/main"

# Labels this bot owns. Anything else on a PR (hold, soc:*, human labels)
# is never touched, except hw-row-ok, which it removes on a new head.
STATE_LABELS = {
    "ready-to-merge": ("0e8a16", "Meets the merge policy: merge it (bot)"),
    "needs-review": ("fbca04", "No approving review from a code owner yet (bot)"),
    "needs-hw-row": ("d4c5f9", "No hardware row at the PR head (bot)"),
    "changes-requested": ("e99695", "A reviewer requested changes (bot)"),
    "ci-failing": ("b60205", "A check failed at the PR head (bot)"),
    "merge-conflict": ("b60205", "Conflicts with the base branch (bot)"),
    "needs-template": ("c5def5", "PR body lacks required sections (bot)"),
}
PREFIX_LABELS = {"area:": "1d76db", "blast:": "5319e7", "door:": "bfd4f2"}
HOLD_LABELS = {"hold", "blocked"}  # set by people; the bot never touches them
BOT_LOGINS = {x for x in os.environ.get("BOT_LOGINS", "github-actions,github-actions[bot]").split(",") if x}
TRUSTED = {"OWNER", "MEMBER"}
TRUSTED_BOTS = {x for x in os.environ.get("TRUSTED_BOTS", "aurora-silicon-review,aurora-silicon-review[bot]").split(",") if x}
HWOK_LABEL = "hw-row-ok"
# This bot's own check, and advisory statuses that people weigh themselves.
IGNORE_CHECKS = re.compile(r"pr-readiness|readiness|^perf-gate$", re.I)
# Checks whose verdict is about the PR text (title/body), not the code. A body
# edit starts a new run at the same head, so only the newest run of the job
# describes the current text: an older failed run is superseded by it.
TEXT_CHECKS = re.compile(r"^(pr-text / )?pr-text$")

GENS = {  # chip -> generation label
    "m1": "T8103 T6000 T6001 T6002",
    "m2": "T8112 T6020 T6021 T6022",
    "m3": "T8122 T6030 T6031 T6032 T6034",
    "m4": "T8132 T6040 T6041",
    "m5": "T8142 T6050 T8152",
    "neo": "T8140",
}
CHIP_GEN = {c: g for g, cs in GENS.items() for c in cs.split()}
MAC_RE = re.compile(r"(?<![\w/.-])([JK]\d{3}[a-z]{0,2}|T[68]\d{3}|M[1-5](?: (?:Pro|Max|Ultra|Air|mini))?|Neo|MacBook(?: \w+)?|Mac ?mini|iMac|Mac Studio)(?![\w/.-])", re.I)
NO_RUNTIME_RE = re.compile(
    r"\bno\s+runtime\s+(?:change|effect)\b"
    r"(?!\s+(?:(?:was|is|has\s+been|yet|currently)\s+)*(?:verified|tested|proven|checked|run|observed)\b)",
    re.I,
)
ZERO_FAILURE_RE = re.compile(
    r"(?:\b(?:0|zero|no)\s+fail(?:s|ed|ures?)?\b"
    r"|\bfail(?:s|ed|ures?)?\s*[=:]?\s*0\b)",
    re.I,
)
ZERO_SUCCESS_RE = re.compile(
    r"(?<![\w/.-])0\s*/\s*[1-9]\d*(?!\.\d|[\d/])(?!\s*(?:errors?|crashes?|panics?|avcs?|denials?|faults?|hangs?|timeouts?)\b)",
    re.I,
)
FAILED_ROW_RE = re.compile(r"\bfail(?:s|ed|ures?)?\b", re.I)
RESULT_RE = re.compile(
    r"\b(?:booted|boots|ran|tested|pass(?:es|ed)?|ok|clean|works?|working|verified"
    r"|resumed|woke|no change)\b", re.I
)
PASS_RE = re.compile(r"\bpass(?:es|ed)?\b", re.I)
PLACEHOLDER_RE = re.compile(
    r"(?:<|&lt;)\s*(?:your\s+)?(?:mac(?:book)?|board|model|machine|device)\b[^<>&\n]*(?:>|&gt;)", re.I
)
NOT_ROW_RE = re.compile(
    r"^\W*(?:(?:forward-)?(?:merged?|rebased?|cherry-picked)\b"
    r"|(?:not\s+yet|still\s+to\s+run|todo)\s*:)",
    re.I,
)
NEGATED_ROW_RE = re.compile(
    r"(?:"
    r"\b(?:not|never|n't|hasn't|haven't|didn't|wasn't|weren't)\s+(?:yet\s+)?(?:been\s+)?"
    r"(?:boot(?:ed|s|ing)?|test(?:ed|s|ing)?|re-?test(?:ed|ing)?|run|ran|re-?run|verified|tried)\b"
    r"|\b(?:not|no|never|without|\w+n't)\s+(?:yet\s+)?(?:a\s+)?[`*]*pass(?:ed|es)?\b"
    r"|\b(?:untested|unbooted)\b"
    r"|\bno\s+(?:hardware\s+)?(?:row|boot|test)\b"
    r"|\bwould\s+(?:do|suffice|cover)\b"
    r"|\bneeds?\s+(?:a\s+)?(?:hardware\s+)?(?:boot|row|test)\b"
    r"|\b(?:rows?|boots?|tests?|runs?)\s+(?:(?:is|are|still)\s+)*(?:owed|pending|deferred)\b"
    r"|\b(?:owed|pending|deferred)\s+(?:hardware\s+)?(?:rows?|boots?|tests?|runs?)\b"
    r"|\b(?:exact[- ]head|at\s+head|at\s+this\s+head|at\s+the\s+head)\b[^.;\n]*\b(?:queued|pending|deferred|owed|missing|not\s+(?:yet\s+)?(?:booted|tested|run|verified))\b"
    r"|\b(?:boot|row|test|smoke|refresh|run)\s+(?:of|at|on|for)\s+`?[0-9a-f]{7,40}`?\s*(?:\(\s*)?(?:is\s+)?(?:queued|pending|needed|deferred|owed|missing|would\s+do)\b"
    r"|\b`?[0-9a-f]{7,40}`?\s*(?:\(\s*)?(?:is\s+)?(?:queued|pending|deferred|owed|untested|unbooted)\b"
    r")",
    re.I,
)
SENT_SPLIT_RE = re.compile(r"(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)(?<!\bno)[.!?]+\s+")
HEX_RE = re.compile(r"\b[0-9a-f]{7,40}\b")
VERDICT_RE = re.compile(r"^[^\w\n]*verdict[^\w\n]{0,8}(MERGE|FINISH|HOLD|CLOSE)\b", re.I | re.M)

writes = 0
RATE = {}  # X-RateLimit-Resource -> remaining, from the latest response
RATE_FLOOR = 150


class WriteCap(Exception):
    pass


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def request(method, path, body=None, tries=4):
    global writes
    if method != "GET" and path != "/graphql":
        if DRY:
            log(f"DRY {method} {path}" + ("\n" + body["body"] if body and "body" in body else " " + json.dumps(body)[:200] if body else ""))
            return {}
        if writes >= MAX_WRITES:
            raise WriteCap()
        writes += 1
    url = path if path.startswith("http") else API + path
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(tries):
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "aurora-pr-readiness",
        })
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                left = r.headers.get("X-RateLimit-Remaining")
                if left and left.isdigit():
                    RATE[r.headers.get("X-RateLimit-Resource") or "core"] = int(left)
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="replace")[:300]
            limited = e.code in (429, 500, 502, 503, 504) or (e.code == 403 and ("rate limit" in msg.lower() or e.headers.get("X-RateLimit-Remaining") == "0"))
            if limited and attempt < tries - 1:
                wait = int(e.headers.get("Retry-After") or 0) or 20 * (attempt + 1)
                log(f"{method} {path}: HTTP {e.code}, retry in {wait}s: {msg}")
                time.sleep(wait)
                continue
            if e.code == 404 and method == "DELETE":
                return {}
            raise SystemExit(f"{method} {path}: HTTP {e.code}: {msg}")
        except urllib.error.URLError as e:
            if attempt < tries - 1:
                time.sleep(10)
                continue
            raise SystemExit(f"{method} {path}: {e}")
    return {}


def graphql(query, **variables):
    r = request("POST", "/graphql", {"query": query, "variables": variables})
    if r.get("errors"):
        raise SystemExit("GraphQL: " + json.dumps(r["errors"])[:500])
    return r["data"]


LIST_Q = """
query($owner:String!,$name:String!,$after:String){
  repository(owner:$owner,name:$name){
    pullRequests(states:OPEN,first:50,after:$after){
      pageInfo{hasNextPage endCursor}
      nodes{number updatedAt headRefOid baseRefOid isDraft mergeable reviewDecision
        labels(first:30){nodes{name}}
        commits(last:1){nodes{commit{statusCheckRollup{state}}}}}}}}
"""

FIRST_COMMENTS_Q = """
query($owner:String!,$name:String!,$n:Int!){
  repository(owner:$owner,name:$name){pullRequest(number:$n){
    comments(first:100){nodes{databaseId body url author{login} authorAssociation createdAt}}}}}
"""

DETAIL_Q = """
query($owner:String!,$name:String!,$n:Int!){
  repository(owner:$owner,name:$name){
    pullRequest(number:$n){
      number state title body url createdAt updatedAt isDraft mergeable reviewDecision
      headRefOid baseRefName baseRefOid author{login __typename}
      labels(first:50){nodes{name}}
      files(first:100){totalCount nodes{path changeType}}
      latestOpinionatedReviews(first:30){nodes{state author{login} authorAssociation submittedAt url commit{oid}}}
      reviews(last:30){pageInfo{hasPreviousPage startCursor} nodes{state body url author{login} authorAssociation submittedAt commit{oid}}}
      comments(last:100){totalCount nodes{databaseId body url author{login} authorAssociation createdAt}}
      commits(last:1){nodes{commit{oid committedDate SUITES statusCheckRollup{state contexts(first:100){
        pageInfo{hasNextPage endCursor} nodes{CTX_NODES}}}}}}}}}
"""
# The rest of a head's check contexts, 100 at a time (heads with re-runs and twin events pass 100).
MORE_Q = """
query($owner:String!,$name:String!,$oid:GitObjectID!,$after:String){
  repository(owner:$owner,name:$name){object(oid:$oid){... on Commit{statusCheckRollup{
    contexts(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{CTX_NODES}}}}}}}
"""
CTX_NODES = """
        __typename
        ... on CheckRun{name status conclusion detailsUrl databaseId startedAt CHECK_SUITE}
        ... on StatusContext{context state targetUrl}"""
CHECK_SUITE = "checkSuite{app{databaseId} workflowRun{workflow{resourcePath}}}"
SUITES = "checkSuites(first:100){pageInfo{hasNextPage} nodes{conclusion workflowRun{workflow{name resourcePath}}}}"
MAX_CONTEXT_PAGES = 10  # 1000 contexts; beyond that the CI row is "pending" (never read as passed)
DETAIL_Q_FULL = DETAIL_Q.replace("CTX_NODES", CTX_NODES).replace("CHECK_SUITE", CHECK_SUITE).replace("SUITES", SUITES)
DETAIL_Q_BASIC = DETAIL_Q.replace("CTX_NODES", CTX_NODES).replace(" CHECK_SUITE", "").replace(" SUITES", "")
MORE_Q_FULL = MORE_Q.replace("CTX_NODES", CTX_NODES).replace("CHECK_SUITE", CHECK_SUITE)
MORE_Q_BASIC = MORE_Q.replace("CTX_NODES", CTX_NODES).replace(" CHECK_SUITE", "")
full_checks = [True]  # False once the token cannot read workflow runs


REVIEWS_Q = """
query($owner:String!,$name:String!,$n:Int!,$before:String!){
  repository(owner:$owner,name:$name){pullRequest(number:$n){
    reviews(last:100,before:$before){pageInfo{hasPreviousPage startCursor}
      nodes{state body url author{login} authorAssociation submittedAt commit{oid}}}}}}
"""


def detail(owner, name, n):
    d = None
    if full_checks[0]:
        try:
            d = graphql(DETAIL_Q_FULL, owner=owner, name=name, n=n)
        except SystemExit as e:
            if "workflowRun" not in str(e) and "not accessible" not in str(e).lower():
                raise
            log(f"::notice::check suite identity not readable ({e}); cancelled checks are never superseded")
            full_checks[0] = False
    if d is None:
        d = graphql(DETAIL_Q_BASIC, owner=owner, name=name, n=n)
    pr = (d.get("repository") or {}).get("pullRequest")
    more_contexts(owner, name, pr)
    reviews = (pr or {}).get("reviews") or {}
    page = reviews.get("pageInfo") or {}
    cursors = set()
    while page.get("hasPreviousPage"):
        cursor = page.get("startCursor")
        if not cursor or cursor in cursors:
            raise SystemExit("GraphQL: incomplete review pagination")
        cursors.add(cursor)
        older = graphql(REVIEWS_Q, owner=owner, name=name, n=n, before=cursor)
        older = older["repository"]["pullRequest"]["reviews"]
        reviews["nodes"] = older["nodes"] + reviews["nodes"]
        page = older["pageInfo"]
    return d


def more_contexts(owner, name, pr):
    """Read every check context of the head, not only the first 100."""
    commit = (((pr or {}).get("commits") or {}).get("nodes") or [{}])[0].get("commit") or {}
    roll = commit.get("statusCheckRollup") or {}
    ctx = roll.get("contexts") or {}
    if not roll.get("contexts"):
        return  # no status rollup at all: nothing to page
    page = ctx.get("pageInfo")
    if not isinstance(page, dict) or not isinstance(page.get("hasNextPage"), bool):
        ctx["truncated"] = True  # contexts without page metadata: never read the prefix as the whole list
        return
    pages = 1
    while page.get("hasNextPage"):
        if pages >= MAX_CONTEXT_PAGES:
            ctx["truncated"] = True
            return
        q = MORE_Q_FULL if full_checks[0] else MORE_Q_BASIC
        if not commit.get("oid") or not page.get("endCursor"):
            ctx["truncated"] = True  # cannot continue: never read the prefix as the whole list
            return
        nxt = graphql(q, owner=owner, name=name, oid=commit["oid"], after=page["endCursor"])
        c = ((((nxt.get("repository") or {}).get("object") or {}).get("statusCheckRollup") or {}).get("contexts"))
        if (not isinstance(c, dict) or not isinstance(c.get("nodes"), list) or not isinstance(c.get("pageInfo"), dict)
                or not isinstance(c["pageInfo"].get("hasNextPage"), bool)):
            ctx["truncated"] = True  # null commit, rollup, page or page flag: CI stays pending
            return
        ctx["nodes"] = (ctx.get("nodes") or []) + c["nodes"]
        page = c["pageInfo"]
        pages += 1


# ---------------------------------------------------------------- body parsing

def strip_comments(text):
    return re.sub(r"<!--.*?-->", "", text or "", flags=re.S)


FIELDS = ("what", "tested", "risk", "not yet")
FIELD_RE = re.compile(r"^(what|tested|risk|not yet)\s*:(.*)$")
HEAD_RE = re.compile(r"^(what|tested|risk|not yet)\s*$")


def fields(body):
    """Visible 'Label:' fields (agent-guidelines policy/pr-structure.md).

    Same rules as agent-policy.sh pr_field: a field starts at a 'Label:'
    line (bold, list marker or heading allowed) or a '## Label' heading and
    runs to the next field, heading or <details>; folded blocks are skipped.
    """
    out, cur, fold = {}, None, 0
    for raw in strip_comments(body).splitlines():
        low_raw = raw.lower()
        if "<details" in low_raw:
            fold += 1
            cur = None
        if "</details>" in low_raw:
            fold = max(0, fold - 1)
            continue
        if fold:
            continue
        l = raw.lstrip()
        head = l.startswith("#")
        l = re.sub(r"^#+\s*", "", l)
        l = re.sub(r"^[-*+]\s+", "", l)
        l = re.sub(r"[*_]", "", l)
        m = FIELD_RE.match(l.lower())
        if m or (head and HEAD_RE.match(l.lower().strip())):
            cur = (m or HEAD_RE.match(l.lower().strip())).group(1)
            out.setdefault(cur, "")
            if m:
                out[cur] += l.split(":", 1)[1].strip() + "\n"
            continue
        if head:
            cur = None
            continue
        if cur:
            out[cur] += raw + "\n"
    return {k: v.strip() for k, v in out.items()}


def structure(body):
    f = fields(body)
    missing = []
    if not f.get("tested"):
        missing.append("a 'Tested:' line")
    risk = " ".join(f.get("risk", "").split())
    door = ""
    m = re.search(r"\b(one|two)[ -]way\b", risk, re.I)
    if m:
        door = m.group(1).lower() + "-way"
    blast = re.sub(r"\b(one|two)[ -]way( door)?\b", "", risk, flags=re.I).strip(" ·,;:-|")
    if not risk:
        missing.append("a 'Risk:' line (door and Macs)")
        # Older PRs (Omarchy Mac's 'Merge Danger' block): labels only.
        text = strip_comments(body)
        m = re.search(r"door\W*:\W*(one|two)[ -]way", text, re.I)
        door = m.group(1).lower() + "-way" if m else ""
        m = re.search(r"blast[ -]?radius\W*:[*_ ]*(.+)", text, re.I)
        blast = m.group(1).strip(" *_") if m else ""
    else:
        if not door:
            missing.append("'one-way' or 'two-way' in Risk")
        if not re.search(r"[A-Za-z0-9]", blast):
            missing.append("the Macs in Risk")
            blast = ""
    return f, missing, door, blast


def blast_labels(blast):
    if not blast:
        return set()
    b = blast.lower()
    if re.search(r"\bnone\b|no runtime", b):
        return {"blast:none"}
    if re.search(r"\ball\b|every mac|fleet", b):
        return {"blast:all"}
    out = {f"blast:m{g}" for g in re.findall(r"\bm([1-5])\b", b)}
    if re.search(r"\bneo\b", b):
        out.add("blast:neo")
    for chip in re.findall(r"\bt[68]\d{3}\b", b):
        g = CHIP_GEN.get(chip.upper())
        if g:
            out.add(f"blast:{g}")
    return out


# ---------------------------------------------------------------- CODEOWNERS areas

def load_areas(owner, name):
    """Parse '# area: <name>' sections of CODEOWNERS -> [(pattern, area)]."""
    for path in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"):
        try:
            r = request("GET", f"/repos/{owner}/{name}/contents/{path}")
        except SystemExit:
            continue
        if not r.get("content"):
            continue
        text = base64.b64decode(r["content"]).decode(errors="replace")
        rules, area = [], None
        for line in text.splitlines():
            m = re.match(r"^\s*#\s*area:\s*([a-z0-9-]+)", line, re.I)
            if m:
                area = m.group(1).lower()
                continue
            if re.match(r"^\s*#\s*end[- ]area", line, re.I):
                area = None
                continue
            line = line.split("#", 1)[0].strip()
            if line and area:
                rules.append((line.split()[0], area))
        return rules, r.get("sha", "")
    return [], ""


def co_match(pattern, path):
    """CODEOWNERS (gitignore-style) match, good enough for area labels."""
    anchored = pattern.startswith("/") or "/" in pattern.rstrip("/")
    p = pattern.strip("/")
    is_dir = pattern.endswith("/")
    rx = re.escape(p).replace(r"\*\*", "\0").replace(r"\*", "[^/]*").replace(r"\?", "[^/]").replace("\0", ".*")
    if not anchored:
        rx = r"(?:.*/)?" + rx
    last = p.rsplit("/", 1)[-1]
    if is_dir or "*" not in last:
        rx += r"(?:/.*)?"  # a directory: everything below it
    return re.fullmatch(rx, path) is not None


def areas_for(files, rules):
    out = set()
    for f in files:
        hit = None
        for pat, area in rules:  # last match wins, as in CODEOWNERS
            if co_match(pat, f):
                hit = area
        if hit:
            out.add("area:" + hit)
    return out


# ---------------------------------------------------------------- evaluation

def short(sha):
    return sha[:8]


def ci_state(pr):
    nodes = (((pr["commits"]["nodes"] or [{}])[0].get("commit") or {}).get("statusCheckRollup") or {})
    ctx = (nodes.get("contexts") or {}).get("nodes") or []
    failing, pending, passed = [], [], 0
    skipped_or_neutral = False
    if (nodes.get("contexts") or {}).get("truncated"):
        pending.append(f"more than {len(ctx)} checks at this head (not all read)")
    # A cancelled run is not a verdict on the code. It is superseded when
    # the same job (same app, same workflow file, same check name) started
    # later at this head and is pending or passed. Without the workflow
    # identity nothing is superseded. A failed text check (TEXT_CHECKS) is
    # superseded the same way, because its newer run judged the newer text;
    # a failed code check stays failing whatever ran after it.
    def job(c):
        cs = c.get("checkSuite") or {}
        app = (cs.get("app") or {}).get("databaseId")
        wf = ((cs.get("workflowRun") or {}).get("workflow") or {}).get("resourcePath")
        return (app, wf, c["name"]) if app and wf else None
    replacements = {}
    for c in ctx:
        if c["__typename"] == "CheckRun" and job(c):
            if c["status"] != "COMPLETED" or c["conclusion"] == "SUCCESS":
                replacements.setdefault(job(c), []).append(c)

    def superseded(c):
        for other in replacements.get(job(c), ()):
            old_id, new_id = c.get("databaseId"), other.get("databaseId")
            if old_id and new_id:
                if new_id > old_id:
                    return True
            elif c.get("startedAt") and (other.get("startedAt") or "") > c["startedAt"]:
                return True
        return False

    # A fork's run that waits for a maintainer's approval has a check suite
    # but no check, so the contexts do not show it. It is outstanding CI
    # unless its workflow is already pending or passed at this head: an edit
    # starts another run there, and that one may never be approved.
    suites = ((pr["commits"]["nodes"] or [{}])[0].get("commit") or {}).get("checkSuites") or {}
    if (suites.get("pageInfo") or {}).get("hasNextPage"):
        pending.append("more than 100 check suites at this head (not all read)")
    started = {wf for _, wf, _ in replacements}
    unapproved = [s["workflowRun"]["workflow"] for s in suites.get("nodes") or []
                  if s["conclusion"] == "ACTION_REQUIRED" and s["workflowRun"]]
    waiting = sorted({w["name"] for w in unapproved
                      if w["resourcePath"] not in started and not IGNORE_CHECKS.search(w["name"])})

    for c in ctx:
        if c["__typename"] == "CheckRun":
            name = c["name"]
            if IGNORE_CHECKS.search(name):
                continue
            conclusion = c["conclusion"]
            if c["status"] != "COMPLETED":
                pending.append(name)
            elif conclusion == "SUCCESS":
                passed += 1
            elif conclusion in ("SKIPPED", "NEUTRAL"):
                skipped_or_neutral = True
            elif conclusion == "CANCELLED" and superseded(c):
                continue
            elif TEXT_CHECKS.match(name) and conclusion in ("FAILURE", "TIMED_OUT") and superseded(c):
                continue
            elif conclusion in ("FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE", "STALE"):
                failing.append(f"[{name}]({c.get('detailsUrl') or pr['url']})")
            else:
                pending.append(name)
        else:
            name = c["context"]
            if IGNORE_CHECKS.search(name):
                continue
            if c["state"] in ("PENDING", "EXPECTED"):
                pending.append(name)
            elif c["state"] in ("FAILURE", "ERROR"):
                failing.append(f"[{name}]({c.get('targetUrl') or pr['url']})")
            elif c["state"] == "SUCCESS":
                passed += 1
            else:
                pending.append(name)
    if failing:
        return "failing", "failing: " + ", ".join(failing[:6])
    if waiting:
        UNSURE.add(pr["number"])  # once approved, it can pass between two sweeps and leave the listing as it was
        return "pending", "waiting for approval to run: " + ", ".join(waiting[:6])
    if pending:
        return "pending", "running: " + ", ".join(pending[:6])
    if passed:
        return "ok", f"{passed} check{'s' if passed != 1 else ''} passed"
    if skipped_or_neutral:
        return "pending", "no successful checks (skipped or neutral checks only)"
    when = ((pr["commits"]["nodes"] or [{}])[0].get("commit") or {}).get("committedDate") or ""
    if when and time.time() - calendar.timegm(time.strptime(when, "%Y-%m-%dT%H:%M:%SZ")) < 900:
        return "pending", "no checks reported yet for this head"
    return "none", "no CI for this change (the hardware row is the gate)"


def head_prefix_in(text, head):
    for tok in HEX_RE.findall(text.lower()):
        if head.startswith(tok):
            return True
    return False


def row_sentences(line, *, comment=False):
    """Yield affirmative evidence from a line with no pending or failed result."""
    if NOT_ROW_RE.search(line) or NEGATED_ROW_RE.search(line) or PLACEHOLDER_RE.search(line):
        return
    if FAILED_ROW_RE.search(ZERO_FAILURE_RE.sub("", line)) or ZERO_SUCCESS_RE.search(line):
        return
    if re.search(r"\b(?:queued|pending|deferred|owed|unverified|will|would|should)\b", line, re.I):
        return
    for sentence in SENT_SPLIT_RE.split(line):
        evidence = re.sub(r"^\s*(?:[-*]\s+)?(?:\*\*)?tested:\*{0,2}\s*", "", sentence, flags=re.I)
        # A comment may report a successful boot while other tests are still open.
        if comment and not PASS_RE.search(evidence):
            continue
        if MAC_RE.search(evidence) and (RESULT_RE.search(evidence) or ZERO_FAILURE_RE.search(evidence)):
            yield evidence


def is_row(line, head):
    return any(head_prefix_in(sentence, head) for sentence in row_sentences(line))


_resolved = {}  # token -> full SHA, or "" when GitHub says no such commit (kept across sweeps)
_eq = {}  # "base tip|sha|head" -> True/False (kept across sweeps; only definite answers)
_same = {}
UNSURE = set()  # PRs with an unknown comparison: the next sweep reads them again
CARRIED = set()  # PRs whose row (or hw-row-ok) counts through an earlier commit
_head_mb = {}
COMPARE_MAX = 300  # the compare API lists at most 300 files


class Unknown(Exception):
    """The API could not answer: neither proof nor disproof."""


def resolve_sha(token):
    """Full commit SHA for a 7+ hex prefix in this repository, or None."""
    if token not in _resolved:
        try:
            r = request("GET", f"/repos/{REPO}/commits/{token}")
            sha = r.get("sha") or ""
            _resolved[token] = sha if re.fullmatch(r"[0-9a-f]{40}", sha) and sha.startswith(token) else ""
        except SystemExit as e:  # unknown, ambiguous or not reachable: fail closed
            if not re.search(r"HTTP (404|422)", str(e)):
                return None  # transient: do not remember
            _resolved[token] = ""
    return _resolved[token] or None


def rate_low():
    return any(v < RATE_FLOOR for v in RATE.values())


def compare(a, b, files=True):
    """(merge-base SHA, files changed on b since it, status), or Unknown.
    The compare API lists the changed files (at most 300 for the whole
    comparison) on the first page only; per_page pages the commits."""
    try:
        r = request("GET", f"/repos/{REPO}/compare/{a}...{b}?per_page=1")
    except SystemExit as e:
        raise Unknown(str(e))
    mb = (r.get("merge_base_commit") or {}).get("sha") or ""
    out = r.get("files") or []
    if not mb or (files and len(out) >= COMPARE_MAX):
        raise Unknown("compare truncated or without a merge base")
    return mb, out, r.get("status") or ""


def entries(sha_dirs):
    """{(sha, dir): {name: (oid, mode, type)} or None if the dir is absent}.
    Raises Unknown unless every commit resolves and every dir is a tree."""
    owner, name = REPO.split("/", 1)
    keys = sorted(sha_dirs)
    shas = sorted({k[0] for k in keys})
    decl, sel, var = [], [], {"owner": owner, "name": name}
    for i, sha in enumerate(shas):
        decl.append(f"$c{i}:String!")
        sel.append(f"c{i}:object(expression:$c{i}){{oid}}")
        var[f"c{i}"] = sha
    for i, (sha, d) in enumerate(keys):
        decl.append(f"$t{i}:String!")
        sel.append(f"t{i}:object(expression:$t{i}){{__typename ... on Tree{{entries{{name oid mode type}}}}}}")
        var[f"t{i}"] = f"{sha}:{d}"
    q = "query($owner:String!,$name:String!," + ",".join(decl) + "){repository(owner:$owner,name:$name){" + " ".join(sel) + "}}"
    try:
        r = graphql(q, **var)["repository"]
    except SystemExit as e:
        raise Unknown(str(e))
    for i, sha in enumerate(shas):
        if (r.get(f"c{i}") or {}).get("oid") != sha:
            raise Unknown(f"commit {short(sha)} does not resolve")
    out = {}
    for i, k in enumerate(keys):
        t = r.get(f"t{i}")
        if t is None:
            out[k] = None  # the commit resolves, so the directory is absent
        elif t.get("__typename") != "Tree" or t.get("entries") is None:
            raise Unknown(f"{k[1] or '/'} is not a directory at {short(k[0])}")
        else:
            out[k] = {e["name"]: (e["oid"], e["mode"], e["type"]) for e in t["entries"]}
    return out


def same_pr_files(pr, sha, head):
    """merge-policy.md 5: a forward merge or rebase that leaves the changed
    files byte-identical keeps the row.

    True when the base only moved forward and every file the PR changes
    (at the head, and at `sha` against the base branch) has the same tree
    entry (blob or submodule commit, mode, type) or is absent at both
    commits. False when that is disproved, None when the API could not
    tell (rate limit, errors, truncated lists)."""
    if not sha or sha == head:
        return False
    key = (pr["number"], sha, head)
    if key in _same:
        return _same[key]
    tip = pr.get("baseRefOid") or ""
    ekey = f"{tip}|{sha}|{head}"
    if re.fullmatch(r"[0-9a-f]{40}", tip) and ekey in _eq:
        _same[key] = _eq[ekey]
        return _eq[ekey]
    res = None
    try:
        if rate_low():
            raise Unknown("API rate limit low")
        files = pr.get("files") or {}
        nodes = files.get("nodes") or []
        if not nodes or files.get("totalCount", 0) > len(nodes):
            raise Unknown("PR file list empty or truncated")
        # Both comparisons use the resolved base tip, which is also part of
        # the cache key: a moved base is compared afresh.
        if not re.fullmatch(r"[0-9a-f]{40}", tip):
            raise Unknown("base tip unknown")
        base = tip
        mb_then, then, _ = compare(base, sha)
        if not then or not {f["path"] for f in nodes} <= {f["filename"] for f in then}:
            res = False  # the commit does not change every file the PR changes: not this PR
        else:
            if (tip, head) not in _head_mb:
                mb, now_files, _ = compare(base, head)
                _head_mb[(tip, head)] = (mb, now_files)
            mb_now, now_files = _head_mb[(tip, head)]
            if mb_then != mb_now and compare(mb_then, mb_now, files=False)[2] != "ahead":
                res = False  # the base did not move forward (retarget or older base)
            else:
                paths = {f["path"] for f in nodes}
                for f in then + now_files:  # old paths of renames on either side
                    paths.add(f["filename"])
                    if f.get("previous_filename"):
                        paths.add(f["previous_filename"])
                split = {pth: (pth.rsplit("/", 1) if "/" in pth else ["", pth]) for pth in paths}
                tree = entries({(c, d) for d, _ in split.values() for c in (sha, head)})
                for f in nodes:  # a file the head has must be listed at the head
                    if f.get("changeType") != "DELETED":
                        d, b = split[f["path"]]
                        if not (tree[(head, d)] or {}).get(b):
                            raise Unknown(f"{f['path']} not found at the head")
                res = all(((tree[(sha, d)] or {}).get(b)) == ((tree[(head, d)] or {}).get(b))
                          for d, b in split.values())
    except Unknown as e:
        log(f"#{pr['number']}: equivalence {short(sha)}..{short(head)} unknown: {e}")
        res = None
        UNSURE.add(pr["number"])
    _same[key] = res
    if res is not None:
        _eq[ekey] = res
    return res


MAX_EQUIV = 6


def body_row_lines(body):
    """Lines of a PR body outside the visible 'Not yet:' field."""
    cur, fold = None, 0
    for raw in strip_comments(body).splitlines():
        low_raw = raw.lower()
        if "<details" in low_raw:
            fold += 1
            cur = None
        if "</details>" in low_raw:
            fold = max(0, fold - 1)
            continue
        if fold:
            yield raw
            continue
        l = raw.lstrip()
        head_line = l.startswith("#")
        l = re.sub(r"^#+\s*", "", l)
        l = re.sub(r"^[-*+]\s+", "", l)
        l = re.sub(r"[*_]", "", l)
        m = FIELD_RE.match(l.lower())
        if m or (head_line and HEAD_RE.match(l.lower().strip())):
            cur = (m or HEAD_RE.match(l.lower().strip())).group(1)
        elif head_line:
            cur = None
        if cur == "not yet":
            continue
        yield raw


def row_evidence(pr):
    """Yield the source and sentence together so both SHA checks use the same rules."""
    for line in body_row_lines(pr["body"] or ""):
        for sentence in row_sentences(line):
            yield "the PR body", sentence
    for c in reversed(pr["comments"]["nodes"]):
        if MARKER in (c["body"] or ""):
            continue
        for line in strip_comments(c["body"] or "").splitlines():
            for sentence in row_sentences(line, comment=True):
                yield f"[comment]({c['url']})", sentence


def find_row(pr, sec, head):
    if NO_RUNTIME_RE.search(sec.get("tested", "")):
        return "ok", "not needed: no runtime change"
    earlier = []
    for where, sentence in row_evidence(pr):
        if head_prefix_in(sentence, head):
            return "ok", f"{where} at `{short(head)}`"
        earlier.append((where, sentence))
    # A row at an earlier commit still counts when the PR's changed files
    # are byte-identical at the head (a merge of the base branch, a clean
    # rebase, or a candidate that carries the PR unchanged).
    tried, unsure = set(), False
    for where, sentence in earlier:
        for tok in HEX_RE.findall(sentence.lower()):
            if tok in tried or head.startswith(tok) or len(tried) >= MAX_EQUIV or re.fullmatch(r"20\d{6}", tok):
                continue
            tried.add(tok)
            sha = resolve_sha(tok)
            eq = same_pr_files(pr, sha, head) if sha else False
            if eq:
                CARRIED.add(pr["number"])
                return "ok", (f"{where} at `{short(sha)}`; the changed files are byte-identical "
                              f"at `{short(head)}`")
            if eq is None:
                unsure = True
    if unsure:
        return "missing", (f"no line with the head SHA `{short(head)}`; a row at an earlier commit could not "
                           "be compared yet (checked again on the next run)")
    return "missing", f"no line with the head SHA `{short(head)}`, a Mac and a result in the PR body or an explicit pass in a comment"


def review_state(pr, head):
    author = (pr["author"] or {}).get("login", "")
    # App reviews can be absent from latestOpinionatedReviews. Derive each
    # reviewer's latest opinion from reviews; comments do not replace an
    # opinion, but a dismissal invalidates an earlier approval or request.
    latest = {}
    opinions = (pr["latestOpinionatedReviews"]["nodes"] or []) + pr["reviews"]["nodes"]
    for r in sorted(opinions, key=lambda r: r.get("submittedAt") or ""):
        who = (r["author"] or {}).get("login")
        if who and who != author and r["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[who] = r
    approvals, changes = [], []
    for who, r in latest.items():
        if r["state"] == "APPROVED" and (r.get("commit") or {}).get("oid") == head:
            approvals.append((who, r))
        elif r["state"] == "CHANGES_REQUESTED":
            changes.append((who, r))
    decision = pr.get("reviewDecision")
    trusted = [w for w, r in approvals if r["authorAssociation"] in TRUSTED or w in TRUSTED_BOTS]
    # Agents that share the author's account post their verdict as a review
    # or comment (policy/pr-review.md). Only members' verdicts count, only a
    # line with one verdict (not the template's list), latest one wins.
    # The author's own account never approves its PR (merge-policy.md 4),
    # so its MERGE verdicts are ignored; its FINISH, HOLD and CLOSE verdicts
    # (an agent sharing the account reporting blockers) still count.
    cands = [(r.get("submittedAt") or "", r.get("authorAssociation"), r["body"] or "", r["url"], (r.get("commit") or {}).get("oid", ""),
              (r.get("author") or {}).get("login") == author) for r in pr["reviews"]["nodes"]]
    cands += [(c.get("createdAt") or "", c.get("authorAssociation"), c["body"] or "", c["url"], "",
               (c.get("author") or {}).get("login") == author)
              for c in pr["comments"]["nodes"] if MARKER not in (c["body"] or "")]
    agent = None
    for when, assoc, body, url, oid, own in sorted(cands, key=lambda c: c[0]):
        if assoc not in TRUSTED:
            continue
        text = strip_comments(body)
        for m in VERDICT_RE.finditer(text):
            end = text.find("\n", m.start())
            line = text[m.start():end if end >= 0 else len(text)]
            if "|" in line:
                continue
            if own and m.group(1).upper() == "MERGE":
                continue
            if oid == head or head_prefix_in(line, head):
                agent = (m.group(1).upper(), url)
    if approvals and (decision == "APPROVED" or (decision is None and trusted)):
        names = ", ".join(sorted({w for w, _ in approvals})) or "approved"
        state = ("ok", f"approved by {names}")
    elif agent and agent[0] == "MERGE":
        state = ("ok", f"[review verdict MERGE at `{short(head)}`]({agent[1]}); no GitHub approval yet, so approve it or merge through the bypass (`--admin`)")
    elif approvals:
        state = ("missing", "approved by " + ", ".join(w for w, _ in approvals) + ", but GitHub does not count it yet (it must come from a team in .github/CODEOWNERS, or it went stale)")
    else:
        state = ("missing", "needs one approving review from a code owner (not the author)")
    ch = ("ok", "none") if not changes else ("open", "requested by " + ", ".join(f"[{w}]({r['url']})" for w, r in changes))
    if agent and agent[0] in ("FINISH", "HOLD", "CLOSE") and not changes:
        ch = ("open", f"[review verdict {agent[0]} at `{short(head)}`]({agent[1]})")
    return state, ch


def bot_comments(pr):
    return [c for c in pr["comments"]["nodes"]
            if (c["body"] or "").startswith(MARKER) and ((c.get("author") or {}).get("login") in BOT_LOGINS)]


def evaluate(pr, rules, prev_hwok):
    head = pr["headRefOid"]
    mine = bot_comments(pr)
    if mine:  # the comment marker is current; the sweep state may be older
        m = re.search(r"hwok=([0-9a-f]*)", mine[-1]["body"])
        prev_hwok = m.group(1) if m else ""
    labels = {l["name"] for l in pr["labels"]["nodes"]}
    sec, missing, door, blast = structure(pr["body"] or "")
    new_pr = pr["createdAt"] >= CUTOFF
    ci, ci_msg = ci_state(pr)
    (rv, rv_msg), (ch, ch_msg) = review_state(pr, head)
    row, row_msg = find_row(pr, sec, head)
    hwok_head = prev_hwok
    if HWOK_LABEL in labels:
        # The label vouches for the commit it was set on (hwok in the marker).
        eq = same_pr_files(pr, prev_hwok, head) if prev_hwok and prev_hwok != head else True
        if eq is False:
            labels.discard(HWOK_LABEL)
            hwok_head = ""
        elif eq is None:
            hwok_head = prev_hwok  # keep the label, do not count it until compared
            if row != "ok":
                row_msg = (f"`{HWOK_LABEL}` was set for `{short(prev_hwok)}`; GitHub could not compare it with "
                           f"`{short(head)}` yet (checked again on the next run; a maintainer may re-apply the label)")
        else:
            hwok_head = prev_hwok or head
            if hwok_head != head:
                CARRIED.add(pr["number"])
            if row != "ok":
                row, row_msg = "ok", f"`{HWOK_LABEL}` set by a maintainer for `{short(hwok_head)}`" + (
                    f"; the changed files are byte-identical at `{short(head)}`" if hwok_head != head else "")
    else:
        hwok_head = ""
    conflict = pr["mergeable"] == "CONFLICTING"
    unknown = pr["mergeable"] == "UNKNOWN"
    # GitHub answers `files: null` when it cannot compute the diff. That is
    # not an empty PR: keep the areas it had and read it again next sweep.
    files_known = (pr.get("files") or {}).get("nodes") is not None
    if not files_known:
        UNSURE.add(pr["number"])
    held = bool(labels & HOLD_LABELS)

    want = set()
    if ci == "failing":
        want.add("ci-failing")
    if conflict:
        want.add("merge-conflict")
    if rv != "ok":
        want.add("needs-review")
    if row != "ok":
        want.add("needs-hw-row")
    if ch == "open":
        want.add("changes-requested")
    if missing:
        want.add("needs-template")
    ready = (ci in ("ok", "none") and rv == "ok" and row == "ok" and ch == "ok"
             and not conflict and not unknown and files_known and not held and (not missing or not new_pr))
    if ready:
        want.add("ready-to-merge")
    if door:
        want.add("door:" + door)
    want |= blast_labels(blast)
    if files_known:
        want |= areas_for([f["path"] for f in pr["files"]["nodes"]], rules)
    else:
        want |= {l for l in labels if l.startswith("area:")}

    def mark(ok):
        return "ok" if ok else "**no**"
    lines = [
        f"{MARKER} v={VERSION} head={head} hwok={hwok_head} -->",
        f"**Merge readiness at `{short(head)}`: " + ("ready to merge**" if ready else "not ready yet**"),
        "",
        "| Check | | Detail |",
        "| --- | --- | --- |",
        f"| CI at head | {mark(ci in ('ok', 'none')) if ci != 'pending' else 'running'} | {ci_msg} |",
        f"| Review | {mark(rv == 'ok')} | {rv_msg} |",
        f"| Requested changes | {mark(ch == 'ok')} | {ch_msg} |",
        f"| Hardware row at head | {mark(row == 'ok')} | {row_msg} |",
        f"| Conflicts | {mark(not conflict)} | {'merge conflicts with `' + pr['baseRefName'] + '`: merge it in (no force push)' if conflict else 'none' if pr['mergeable'] == 'MERGEABLE' else 'not computed yet'} |",
    ]
    if missing:
        what = "; ".join(missing)
        lines.append(f"| PR text | {'**no**' if new_pr else 'adopt when you next edit'} | add {what} ([guide]({POLICY}/policy/pr-structure.md)) |")
    else:
        lines.append(f"| PR text | ok | Risk: {door} · {blast} |")
    if held:
        lines.append("| Hold | **no** | labelled `" + "`, `".join(sorted(labels & HOLD_LABELS)) + "` by a maintainer |")
    if not files_known:
        lines.append("| Changed files | not known yet | GitHub returned no file list for this PR (checked again on the next run) |")
    extra = sorted(l for l in want if l.startswith("area:"))
    lines += ["", "Areas: " + (", ".join(f"`{a}`" for a in extra) if extra else "none matched in CODEOWNERS" if files_known else "not known yet")]
    if ready:
        lines.append(f"Merge: `gh pr merge {pr['number']} --merge` (Owners and Core through the bypass: add `--admin`).")
    lines += ["", f"<sub>Updated by [pr-readiness](https://github.com/aurora-silicon/.github/blob/main/.github/workflows/pr-readiness.yml) on pushes, edits, reviews and comments, and on a schedule. Rules: [merge policy]({POLICY}/policy/merge-policy.md) · [labels](https://github.com/aurora-silicon/.github/blob/main/docs/pr-readiness.md).</sub>"]
    return want, labels, "\n".join(lines), hwok_head, new_pr


# ---------------------------------------------------------------- apply

ensured = set()


def ensure_label(owner, name, label):
    if label in ensured:
        return
    color, desc = STATE_LABELS.get(label, (None, None))
    if color is None:
        for p, c in PREFIX_LABELS.items():
            if label.startswith(p):
                color, desc = c, {"area:": "Area from CODEOWNERS (bot)", "blast:": "Macs affected, from Merge risk (bot)", "door:": "Revertible or not, from Merge risk (bot)"}[p]
    try:
        request("GET", f"/repos/{owner}/{name}/labels/{urllib.request.quote(label, safe='')}")
    except SystemExit:
        request("POST", f"/repos/{owner}/{name}/labels", {"name": label, "color": color or "ededed", "description": desc or ""})
    ensured.add(label)


def owned(label):
    return label in STATE_LABELS or any(label.startswith(p) for p in PREFIX_LABELS)


def apply(owner, name, pr, want, have_after, body, event_pr, new_pr):
    n = pr["number"]
    have = {l["name"] for l in pr["labels"]["nodes"]}
    add = sorted(want - have)
    remove = sorted(l for l in have if (owned(l) and l not in want) or (l == HWOK_LABEL and l not in have_after))
    # Removals first, ready-to-merge first of all: a run cut short must not
    # leave ready-to-merge next to a new blocker.
    remove.sort(key=lambda l: l != "ready-to-merge")
    for l in remove:
        request("DELETE", f"/repos/{owner}/{name}/issues/{n}/labels/{urllib.request.quote(l, safe='')}")
    for l in add:
        ensure_label(owner, name, l)
    if add:
        request("POST", f"/repos/{owner}/{name}/issues/{n}/labels", {"labels": add})
    mine = bot_comments(pr)
    changed = bool(add or remove)
    if mine:
        if mine[-1]["body"].strip() != body.strip():
            request("PATCH", f"/repos/{owner}/{name}/issues/comments/{mine[-1]['databaseId']}", {"body": body})
            changed = True
    elif event_pr or (new_pr and COMMENT_NEW):
        request("POST", f"/repos/{owner}/{name}/issues/{n}/comments", {"body": body})
        changed = True
    log(f"#{n}: {'ready' if 'ready-to-merge' in want else 'not ready'}; +{add} -{remove}{' comment' if changed else ''}")


def main():
    if not TOKEN or "/" not in REPO:
        raise SystemExit("GITHUB_TOKEN and REPO=owner/name are required")
    owner, name = REPO.split("/", 1)
    rules, co_sha = load_areas(owner, name)
    state_file = os.environ.get("STATE_FILE", "")
    state = {}
    if state_file and os.path.exists(state_file):
        try:
            state = json.load(open(state_file))
        except ValueError:
            state = {}
    gen = f"{VERSION}:{LOGIC}:{co_sha}"
    if state.get("_gen") != gen:
        state = {"_gen": gen, "_eq": state.get("_eq", {}), "_sha": state.get("_sha", {})}
    _eq.update(state.get("_eq") or {})
    _resolved.update(state.get("_sha") or {})
    only = os.environ.get("PR", "").strip()
    todo = []
    if only:
        todo = [int(only)]
    else:
        after = None
        open_now, heads_now = set(), set()
        while True:
            d = graphql(LIST_Q, owner=owner, name=name, after=after)["repository"]["pullRequests"]
            for p in d["nodes"]:
                open_now.add(str(p["number"]))
                heads_now.add(p["headRefOid"])
                roll = (((p["commits"]["nodes"] or [{}])[0].get("commit") or {}).get("statusCheckRollup") or {}).get("state")
                fp = "|".join(str(x) for x in (p["headRefOid"], p["updatedAt"], roll, p["mergeable"], p["reviewDecision"], p["isDraft"], sorted(l["name"] for l in p["labels"]["nodes"])))
                old = state.get(str(p["number"]), {})
                # A row carried from an earlier commit was proved against
                # one base tip: read the PR again when the base moves.
                if old.get("fp") != fp or (old.get("tip") and old["tip"] != p.get("baseRefOid")):
                    todo.append(p["number"])
                state.setdefault(str(p["number"]), {})["seen"] = fp
            if not d["pageInfo"]["hasNextPage"]:
                break
            after = d["pageInfo"]["endCursor"]
        for k in [k for k in state if not k.startswith("_") and k not in open_now]:
            del state[k]
        log(f"{REPO}: {len(open_now)} open, {len(todo)} changed since the last sweep")
    start = time.time()
    failed = 0
    try:
        for i, n in enumerate(todo):
            if not only and time.time() - start > TIME_BUDGET:
                log(f"time budget used; {len(todo) - i} PRs left for the next sweep")
                break
            try:
                pr = detail(owner, name, n)["repository"]["pullRequest"]
            except SystemExit as e:
                log(f"::warning::#{n}: {e}")
                failed += 1
                continue
            if pr is None or pr["state"] != "OPEN":
                continue
            if pr["comments"]["totalCount"] > len(pr["comments"]["nodes"]) and not bot_comments(pr):
                first = graphql(FIRST_COMMENTS_Q, owner=owner, name=name, n=n)["repository"]["pullRequest"]["comments"]["nodes"]
                pr["comments"]["nodes"] = [c for c in first if (c["body"] or "").startswith(MARKER)] + pr["comments"]["nodes"]
            key = str(n)
            st = state.setdefault(key, {})
            if pr["isDraft"] or (pr["author"] or {}).get("__typename") == "Bot":
                have = {l["name"] for l in pr["labels"]["nodes"]}
                drop = sorted(l for l in have if l in STATE_LABELS)
                try:
                    for l in drop:
                        request("DELETE", f"/repos/{owner}/{name}/issues/{n}/labels/{urllib.request.quote(l, safe='')}")
                except WriteCap:
                    log(f"write cap {MAX_WRITES} reached; the next run continues")
                    break
                log(f"#{n}: draft or bot, skipped" + (f"; -{drop}" if drop else ""))
            else:
                try:
                    want, have_after, body, hwok, new_pr = evaluate(pr, rules, st.get("hwok", ""))
                    apply(owner, name, pr, want, have_after, body, bool(only), new_pr)
                    st["hwok"] = hwok
                except WriteCap:
                    log(f"write cap {MAX_WRITES} reached; the next run continues")
                    break
                except SystemExit as e:
                    log(f"::warning::#{n}: {e}")
                    failed += 1
                    continue
            if "seen" in st:
                # Labels we just wrote change the fingerprint; record the
                # listing fingerprint with our labels so the next sweep
                # does not re-read an unchanged PR.
                # A PR with an unknown comparison stays eligible, so it is
                # compared again once the API answers.
                st["fp"] = st["seen"] if not only and n not in UNSURE else ""
            if n in CARRIED and pr and pr.get("baseRefOid"):
                st["tip"] = pr["baseRefOid"]
            else:
                st.pop("tip", None)
    finally:
        if state_file:
            for v in state.values():
                if isinstance(v, dict):
                    v.pop("seen", None)
            if not only:  # keep answers for current heads, and the newest SHA lookups
                state["_eq"] = {k: v for k, v in _eq.items() if k.rsplit("|", 1)[-1] in heads_now}
                state["_sha"] = dict(list(_resolved.items())[-3000:])
            json.dump(state, open(state_file, "w"))
    log(f"done; {writes} writes, {failed} PRs failed")
    if only and failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
