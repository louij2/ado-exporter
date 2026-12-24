"""Offline tests for ado-exporter: label escaping, epic mapping, tag counting,
and the GitHub half.

Run:  python3 test_exporter.py
No network — the ADO calls are stubbed, so this is safe to run anywhere.
"""
import json, os, sys, time, types, unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ADO_PAT_FILE", "/dev/null")
os.environ.setdefault("ADO_ORG", "https://dev.azure.com/myorg")
import exporter  # noqa: E402

NOW = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86400 * 3))

ITEMS = [
    {"id": 1, "fields": {"System.Id": 1, "System.Title": "Networking",
                         "System.WorkItemType": "Epic", "System.State": "To Do",
                         "System.TeamProject": "Homelab", "System.CreatedDate": NOW}},
    {"id": 2, "fields": {"System.Id": 2, "System.Title": 'Quote " and \\ backslash',
                         "System.WorkItemType": "Issue", "System.State": "To Do",
                         "System.TeamProject": "Homelab", "System.Parent": 1,
                         "System.Tags": "security; hands-on", "System.CreatedDate": NOW,
                         "System.AssignedTo": {"displayName": "LUCA CHANA"}}},
    {"id": 3, "fields": {"System.Id": 3, "System.Title": "Done thing",
                         "System.WorkItemType": "Issue", "System.State": "Done",
                         "System.TeamProject": "MyProject", "System.Parent": 1,
                         "System.Tags": "security", "System.CreatedDate": NOW}},
    {"id": 4, "fields": {"System.Id": 4, "System.Title": "Orphan",
                         "System.WorkItemType": "Issue", "System.State": "To Do",
                         "System.TeamProject": "MyProject", "System.CreatedDate": NOW}},
]


PRS = [
    {"pullRequestId": 46, "title": 'PR with a " quote', "isDraft": False,
     "mergeStatus": "succeeded", "creationDate": NOW,
     "createdBy": {"displayName": "LUCA CHANA"},
     "repository": {"name": "myrepo", "project": {"name": "MyProject"}}},
    {"pullRequestId": 47, "title": "Conflicted one", "isDraft": True,
     "mergeStatus": "conflicts", "creationDate": NOW,
     "createdBy": {"displayName": "LUCA CHANA"},
     "repository": {"name": "myrepo", "project": {"name": "MyProject"}}},
]

# Set to an exception class to simulate a PAT without Code:Read.
PR_FAILS = [None]


def fake_api(method, url, body=None, auth=None):
    if "pullrequests" in url:
        if PR_FAILS[0]:
            raise PR_FAILS[0]
        return {"value": PRS}
    if "wiql" in url:
        return {"workItems": [{"id": i["id"]} for i in ITEMS]}
    return {"value": ITEMS}


def run():
    # code_cached() is the slow half (ADO branches + GitHub) and it is stubbed
    # out here so these stay pure work-item tests with no network at all. The
    # GitHub half gets its own stubs further down.
    with mock.patch.object(exporter, "_auth", lambda: "Basic x"), \
         mock.patch.object(exporter, "_api", fake_api), \
         mock.patch.object(exporter, "code_cached", lambda: []):
        return exporter.collect()


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"   {detail}"))
    return cond


out = run()
lines = out.splitlines()
ok = True

# A quote or backslash in a title must not break the exposition format.
ok &= check("title quotes/backslashes are escaped",
            'title="Quote \\" and \\\\ backslash"' in out,
            [l for l in lines if 'id="2"' in l][:1])

# Done items must not appear in the open-item table.
ok &= check("Done issues are excluded from ado_work_item_info",
            not any('id="3"' in l for l in lines if l.startswith("ado_work_item_info")))

# ...but they must still be counted in ado_work_items.
ok &= check("Done issues still counted in ado_work_items",
            'ado_work_items{project="MyProject",type="Issue",state="Done"} 1' in out)

# A tag on a Done item must not inflate the open-tag count. Both items carry
# `security`, but only one is open.
ok &= check("tag counts only include open issues",
            'ado_open_items_by_tag{tag="security"} 1' in out,
            [l for l in lines if "by_tag" in l])

# An issue with no parent must not vanish from the epic rollup.
ok &= check("parentless issues roll up as (no epic)",
            any('epic="(no epic)"' in l for l in lines if l.startswith("ado_open_items_by_epic")))

# The epic name must be resolved from the parent id, not left numeric.
ok &= check("epic id resolves to its title",
            any('epic="Networking"' in l for l in lines if l.startswith("ado_work_item_info")))

# Age is the metric value; a 3-day-old item should read ~3.
age = [l for l in lines if l.startswith("ado_work_item_info") and 'id="2"' in l]
ok &= check("age in days is the series value",
            bool(age) and 2.9 < float(age[0].rsplit(" ", 1)[1]) < 3.1,
            age)

# Every non-comment line must be parseable as `name{labels} value`.
bad = [l for l in lines if l and not l.startswith("#") and not l.rsplit(" ", 1)[-1]
       .replace(".", "").replace("-", "").isdigit()]
ok &= check("every series line ends in a numeric value", not bad, bad[:2])

# ---- pull requests --------------------------------------------------------

ok &= check("PR read reports success", "ado_exporter_pr_read_ok 1" in out)
ok &= check("open PRs counted per project and repo",
            'ado_pull_requests_open{project="MyProject",repo="myrepo"} 2' in out)
ok &= check("a PR title with a quote is escaped",
            'title="PR with a \\" quote"' in out,
            [l for l in lines if 'id="46"' in l][:1])
ok &= check("the PR deep link is built from project and repo",
            'https://dev.azure.com/myorg/MyProject/_git/myrepo/pullrequest/46' in out)
ok &= check("mergeStatus is exposed so conflicts are visible",
            'merge_status="conflicts"' in out)
ok &= check("draft state is exposed", 'draft="true"' in out and 'draft="false"' in out)

# The isolation that matters: PRs need Code:Read, work items need Work
# Items:Read. A PAT holding only the latter must still produce a full set of
# work-item metrics rather than failing the whole scrape.
import urllib.error  # noqa: E402
PR_FAILS[0] = urllib.error.HTTPError("u", 403, "Forbidden", None, None)
degraded = run()
PR_FAILS[0] = None

ok &= check("a PR 403 does not break the scrape",
            "ado_work_item_info" in degraded and "ado_work_items{" in degraded)
ok &= check("  ...and is reported as pr_read_ok 0",
            "ado_exporter_pr_read_ok 0" in degraded)
ok &= check("  ...with no PR series emitted",
            "ado_pull_request_info{" not in degraded)

# ---- GitHub ---------------------------------------------------------------

GH_REPOS = [
    # A live repo: one open PR, one merged branch, one unmerged branch.
    {"name": "grafana-homelab", "isFork": False, "isArchived": False,
     "pushedAt": NOW, "url": "https://github.com/louij2/grafana-homelab",
     "defaultBranchRef": {"name": "main"},
     "pullRequests": {"totalCount": 1, "nodes": [
         {"number": 9, "title": 'PR with a " quote', "createdAt": NOW,
          "isDraft": False, "mergeable": "MERGEABLE",
          "url": "https://github.com/louij2/grafana-homelab/pull/9",
          "headRefName": "feat/x", "baseRefName": "main",
          "author": {"login": "louij2"}}]},
     "refs": {"totalCount": 3, "nodes": [
         {"name": "main", "target": {"committedDate": NOW}},
         {"name": "fix/already-landed", "target": {"committedDate": NOW}},
         {"name": "feat/x", "target": {"committedDate": NOW}}]}},
    # A fork. Its 22 upstream branches are not our work and must not be counted.
    {"name": "barrier", "isFork": True, "isArchived": False,
     "pushedAt": NOW, "url": "https://github.com/louij2/barrier",
     "defaultBranchRef": {"name": "master"},
     "pullRequests": {"totalCount": 0, "nodes": []},
     "refs": {"totalCount": 22, "nodes": [
         {"name": "master", "target": {"committedDate": NOW}},
         {"name": "upstream/noise", "target": {"committedDate": NOW}}]}},
]

# ahead_by is what the delete decision turns on: 0 means already in main.
GH_COMPARE = {"fix/already-landed": {"status": "behind", "ahead_by": 0, "behind_by": 9},
              "feat/x": {"status": "diverged", "ahead_by": 1, "behind_by": 2}}

GH_FAILS = [None]


def fake_gh(method, url, body=None, auth=None):
    if GH_FAILS[0]:
        raise GH_FAILS[0]
    if url.endswith("/graphql"):
        return ({"data": {"repositoryOwner": {"repositories": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": GH_REPOS}}}}, 4321)
    branch = url.rsplit("...", 1)[-1]
    return (GH_COMPARE[branch], 4321)


def run_github():
    with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
         mock.patch.object(exporter, "_gh", fake_gh):
        return "\n".join(exporter.collect_github(time.time()))


gh = run_github()
gh_lines = gh.splitlines()

ok &= check("GitHub read reports success", "github_read_ok 1" in gh)
ok &= check("forks are excluded from the counted set",
            'github_repos{counted="true"} 1' in gh and 'github_repos{counted="false"} 1' in gh,
            [l for l in gh_lines if l.startswith("github_repos")])
ok &= check("a fork's branches are not compared",
            not any('repo="barrier"' in l for l in gh_lines))
ok &= check("open PRs counted per repo",
            'github_pull_requests_open{repo="grafana-homelab"} 1' in gh)
ok &= check("a GitHub PR title with a quote is escaped",
            'title="PR with a \\" quote"' in gh,
            [l for l in gh_lines if l.startswith("github_pull_request_info")][:1])
ok &= check("the PR url comes straight from the API",
            "https://github.com/louij2/grafana-homelab/pull/9" in gh)

# The distinction the whole branch section exists for. ahead=0 is already in
# main and safe to delete; ahead>0 still holds work that deleting would lose.
ok &= check("a fully-merged branch is counted as merged",
            'github_branches_merged{repo="grafana-homelab"} 1' in gh,
            [l for l in gh_lines if "branches_merged" in l])
ok &= check("an unmerged branch is counted as unmerged",
            'github_branches_unmerged{repo="grafana-homelab"} 1' in gh,
            [l for l in gh_lines if "branches_unmerged" in l])
ok &= check("merged=true/false is on the branch series",
            'branch="fix/already-landed"' in gh and 'merged="true"' in gh
            and 'merged="false"' in gh)
ok &= check("the default branch is not reported as a stale branch",
            not any('branch="main"' in l for l in gh_lines))
ok &= check("rate limit headroom is exposed",
            "github_rate_limit_remaining 4321" in gh)
ok &= check("every GitHub series line ends in a numeric value",
            not [l for l in gh_lines if l and not l.startswith("#")
                 and not l.rsplit(" ", 1)[-1].replace(".", "").replace("-", "").isdigit()])

# A branch that cannot be compared must read `unknown`, never `merged` — the
# direction that would talk someone into deleting unmerged work.
def fake_gh_bad_compare(method, url, body=None, auth=None):
    if url.endswith("/graphql"):
        return fake_gh(method, url, body, auth)
    raise urllib.error.HTTPError(url, 500, "boom", None, None)


with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
     mock.patch.object(exporter, "_gh", fake_gh_bad_compare):
    unknown = "\n".join(exporter.collect_github(time.time()))
ok &= check("an uncomparable branch reads unknown, not merged",
            'status="unknown"' in unknown and 'ahead="-1"' in unknown
            and 'github_branches_merged{repo=""} 0' in unknown,
            [l for l in unknown.splitlines() if "branch_info" in l][:1])

# No token mounted is the normal state until Luca creates one. It must report
# itself, not take the scrape down.
with mock.patch.object(exporter, "_gh_auth", lambda: None):
    notoken = "\n".join(exporter.collect_github(time.time()))
ok &= check("no GitHub token reports read_ok 0",
            "github_read_ok 0" in notoken and "github_pull_request_info{" not in notoken)
ok &= check("  ...with the reason named",
            'github_read_problem{reason="no_token"} 1' in notoken)

GH_FAILS[0] = urllib.error.HTTPError("u", 401, "Bad credentials", None, None)
with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
     mock.patch.object(exporter, "_gh", fake_gh):
    bad = "\n".join(exporter.collect_github(time.time()))
GH_FAILS[0] = None
ok &= check("a GitHub 401 reports read_ok 0 rather than raising",
            "github_read_ok 0" in bad and 'reason="api_error"' in bad)

# GraphQL answers 200 with an errors array; treating that as success is how a
# permissions problem becomes a dashboard full of zeroes.
with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
     mock.patch.object(exporter, "_gh",
                       lambda *a, **k: ({"errors": [{"message": "no"}]}, 1)):
    gqlerr = "\n".join(exporter.collect_github(time.time()))
ok &= check("a GraphQL errors array is treated as failure",
            "github_read_ok 0" in gqlerr and 'reason="api_error"' in gqlerr)

# The failure that has no error in it at all. A token that cannot read a private
# repo's contents gets 200, no errors array, and every refs/pullRequests field
# silently empty -- while name/isPrivate/viewerPermission still come back, so the
# listing looks healthy. Observed live 2026-08-24 with a classic PAT missing the
# `repo` scope: 41 repos listed, only the 3 PUBLIC ones reporting any branches.
# Reporting read_ok 1 on that is worse than reporting nothing, because
# "0 unmerged branches" reads as good news and actually means blindness.
# This is the exact shape the live API returned on 2026-08-24: pushedAt today,
# and defaultBranchRef null with refs empty. Note BOTH are null -- an earlier
# version of the check keyed on defaultBranchRef being set, and so never fired.
BLIND = [{"name": "grafana-homelab", "isFork": False, "isArchived": False,
          "pushedAt": NOW,                               # <- has been pushed to
          "url": "https://github.com/louij2/grafana-homelab",
          "defaultBranchRef": None,                      # <- but no default branch
          "pullRequests": {"totalCount": 0, "nodes": []},
          "refs": {"totalCount": 0, "nodes": []}}]       # <- and zero refs: impossible


def fake_gh_blind(method, url, body=None, auth=None):
    return ({"data": {"repositoryOwner": {"repositories": {
        "pageInfo": {"hasNextPage": False, "endCursor": None},
        "nodes": BLIND}}}}, 4321)


with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
     mock.patch.object(exporter, "_gh", fake_gh_blind):
    scopeless = "\n".join(exporter.collect_github(time.time()))
ok &= check("a repo with a default branch but no refs is caught as unreadable",
            "github_read_ok 0" in scopeless
            and 'github_read_problem{reason="cannot_read_refs"} 1' in scopeless
            and "github_repos_unreadable 1" in scopeless,
            [l for l in scopeless.splitlines() if not l.startswith("#")])
ok &= check("  ...and emits no branch or PR series to be misread",
            "github_branch_info{" not in scopeless
            and "github_branches_unmerged{" not in scopeless)

HALF_BLIND = [dict(BLIND[0], defaultBranchRef={"name": "main"})]


def fake_gh_half(method, url, body=None, auth=None):
    return ({"data": {"repositoryOwner": {"repositories": {
        "pageInfo": {"hasNextPage": False, "endCursor": None},
        "nodes": HALF_BLIND}}}}, 4321)


with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
     mock.patch.object(exporter, "_gh", fake_gh_half):
    half = "\n".join(exporter.collect_github(time.time()))
ok &= check("a pushed repo with a default branch but zero refs is also caught",
            "github_read_ok 0" in half
            and 'github_read_problem{reason="cannot_read_refs"} 1' in half)

# A genuinely empty repo has never been pushed to, so it must NOT trip the check.
EMPTY = [dict(BLIND[0], name="fresh-repo", pushedAt=None)]


def fake_gh_empty(method, url, body=None, auth=None):
    return ({"data": {"repositoryOwner": {"repositories": {
        "pageInfo": {"hasNextPage": False, "endCursor": None},
        "nodes": EMPTY}}}}, 4321)


with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
     mock.patch.object(exporter, "_gh", fake_gh_empty):
    empty = "\n".join(exporter.collect_github(time.time()))
ok &= check("a never-pushed empty repo is not a false positive",
            "github_read_ok 1" in empty
            and not [l for l in empty.splitlines()
                     if l.startswith("github_read_problem{")],
            [l for l in empty.splitlines() if not l.startswith("#")])

# GitHub stamps pushedAt on a brand-new repo seconds after createdAt, so a repo
# nobody has pushed to is not always pushedAt null. One of these switched off the
# whole GitHub half on the live board, PR table included.
CREATED = "2026-11-04T16:25:05Z"
CREATED_EMPTY = [dict(BLIND[0], name="fresh-repo", createdAt=CREATED,
                      pushedAt="2026-11-04T16:25:07Z")]


def fake_gh_created_empty(method, url, body=None, auth=None):
    if url.endswith("/graphql"):
        return ({"data": {"repositoryOwner": {"repositories": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": GH_REPOS + CREATED_EMPTY}}}}, 4321)
    return fake_gh(method, url, body, auth)


with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
     mock.patch.object(exporter, "_gh", fake_gh_created_empty):
    created = "\n".join(exporter.collect_github(time.time()))
ok &= check("a repo stamped at creation but never pushed is not a false positive",
            "github_read_ok 1" in created
            and "github_read_problem{" not in created,
            [l for l in created.splitlines() if l.startswith("github_read")])
ok &= check("  ...and the other repos' PRs still come through",
            "github_pull_request_info{" in created)

# The exemption must not open a hole in the check: a repo pushed to after it was
# created, with no refs visible, is still the scopeless-token shape.
PUSHED_LATER = [dict(BLIND[0], createdAt=CREATED, pushedAt="2026-11-04T16:26:06Z")]
UNDATED = [dict(BLIND[0], createdAt="junk")]
for label, nodes in (("pushed 61s after creation", PUSHED_LATER),
                     ("with a junk createdAt", UNDATED)):
    def fake_gh_exempt(method, url, body=None, auth=None, nodes=nodes):
        return ({"data": {"repositoryOwner": {"repositories": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": nodes}}}}, 4321)

    with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
         mock.patch.object(exporter, "_gh", fake_gh_exempt):
        got = "\n".join(exporter.collect_github(time.time()))
    ok &= check(f"a repo {label} with no refs is still unreadable",
                "github_read_ok 0" in got
                and 'github_read_problem{reason="cannot_read_refs"} 1' in got)

# ---- flow -----------------------------------------------------------------
# Built from CreatedDate/ClosedDate, so it must be right on the first scrape.
DAY = 86400
T0 = time.time()
iso = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(T0 - ago))
FLOW_ITEMS = [
    {"id": 1, "fields": {"System.Title": "Epic A", "System.WorkItemType": "Epic",
                         "System.State": "To Do", "System.TeamProject": "P",
                         "System.CreatedDate": iso(100 * DAY)}},
    # closed by itself: created 10d ago, closed 2d ago -> cycle 8d
    {"id": 10, "fields": {"System.WorkItemType": "Issue", "System.State": "Done",
                          "System.TeamProject": "P", "System.Parent": 1, "System.Rev": 3,
                          "System.CreatedDate": iso(10 * DAY),
                          "Microsoft.VSTS.Common.ClosedDate": iso(2 * DAY)}},
    # needed the owner once (tag removed before close) -> only the history says so
    {"id": 11, "fields": {"System.WorkItemType": "Issue", "System.State": "Done",
                          "System.TeamProject": "P", "System.Rev": 5,
                          "System.CreatedDate": iso(3 * DAY),
                          "Microsoft.VSTS.Common.ClosedDate": iso(1 * DAY)}},
    # open, waiting on the owner, 40 days old
    {"id": 12, "fields": {"System.WorkItemType": "Issue", "System.State": "To Do",
                          "System.TeamProject": "P", "System.Tags": "needs-decision; iac",
                          "System.CreatedDate": iso(40 * DAY)}},
    # open, 1 day old
    {"id": 13, "fields": {"System.WorkItemType": "Issue", "System.State": "Doing",
                          "System.TeamProject": "P", "System.CreatedDate": iso(1 * DAY)}},
]
UPDATES = {11: [{"fields": {"System.Tags": {"newValue": "blocked-on-you"}}},
                {"fields": {"System.Tags": {"oldValue": "blocked-on-you", "newValue": ""}}}],
           10: [{"fields": {"System.Tags": {"newValue": "iac"}}}]}
DONE_PRS = [{"creationDate": iso(3 * DAY), "closedDate": iso(1 * DAY),
             "repository": {"project": {"name": "P"}}}]
CALLS = []


def fake_flow_api(method, url, body=None, auth=None):
    CALLS.append(url)
    if "/updates" in url:
        return {"value": UPDATES.get(int(url.split("/workItems/")[1].split("/")[0]), [])}
    if "status=completed" in url:
        return {"value": DONE_PRS}
    if "pullrequests" in url:
        return {"value": []}
    if "wiql" in url:
        return {"workItems": [{"id": i["id"]} for i in FLOW_ITEMS]}
    return {"value": FLOW_ITEMS}


def run_flow():
    with mock.patch.object(exporter, "_auth", lambda: "Basic x"), \
         mock.patch.object(exporter, "_api", fake_flow_api), \
         mock.patch.object(exporter, "code_cached", lambda: []):
        return exporter.collect()


exporter._tag_hist.clear()
flow = run_flow()
today = time.strftime("%Y-%m-%d", time.gmtime(T0 - 2 * DAY))
ok &= check("flow computed", "ado_flow_read_ok 1" in flow)
ok &= check("created/closed totals", 'ado_items_created_total{project="P"} 4' in flow
            and 'ado_items_closed_total{project="P"} 2' in flow)
ok &= check("daily closed lands on its day",
            f'ado_items_daily{{project="P",kind="closed",day="{today}"}} 1' in flow)
ok &= check("window closed per epic", 'ado_items_window{project="P",epic="Epic A",kind="closed",window="7d"} 1' in flow)
ok &= check("cycle time p90 is the 8 day item",
            'ado_cycle_time_days{project="P",window="7d",quantile="0.9"} 8.00' in flow,
            [l for l in flow.splitlines() if "cycle" in l])
ok &= check("age buckets", 'ado_open_age_items{project="P",bucket="30-90d"} 1' in flow
            and 'ado_open_age_items{project="P",bucket="0-7d"} 1' in flow)
ok &= check("waiting on owner", 'ado_waiting_items{project="P",tag="needs-decision"} 1' in flow
            and 'ado_waiting_age_days{project="P",tag="needs-decision",stat="max"} 40.00' in flow)
ok &= check("self-closing uses tag HISTORY, not just the final tags",
            'ado_closed_by_need{project="P",window="7d",needed_owner="true"} 1' in flow
            and 'ado_closed_by_need{project="P",window="7d",needed_owner="false"} 1' in flow,
            [l for l in flow.splitlines() if "by_need" in l])
ok &= check("ADO PR lead time", 'ado_pr_merge_time_days{project="P",window="7d",quantile="0.5"} 2.000' in flow)
n_updates = len([u for u in CALLS if "/updates" in u])
CALLS.clear()
run_flow()
ok &= check("tag history is cached per revision",
            n_updates == 2 and not [u for u in CALLS if "/updates" in u], (n_updates, CALLS))


def boom(*a, **k):
    raise RuntimeError("flow bug")


with mock.patch.object(exporter, "collect_flow", boom):
    broken = run()
ok &= check("a flow failure never costs the board", "ado_flow_read_ok 0" in broken
            and "ado_work_item_info{" in broken)

# GitHub merged PRs feed the same lead-time shape
GH_MERGED = [dict(GH_REPOS[0], merged={"nodes": [{"createdAt": iso(2 * DAY), "mergedAt": iso(DAY)}]})]


def fake_gh_merged(method, url, body=None, auth=None):
    if url.endswith("/graphql"):
        return ({"data": {"repositoryOwner": {"repositories": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": GH_MERGED}}}}, 4321)
    return (GH_COMPARE[url.rsplit("...", 1)[-1]], 4321)


with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
     mock.patch.object(exporter, "_gh", fake_gh_merged):
    gm = "\n".join(exporter.collect_github(T0))
ok &= check("GitHub PR lead time", 'github_prs_merged_window{project="' in gm
            and 'quantile="0.5"} 1.000' in gm, [l for l in gm.splitlines() if "merge" in l])

# ---- issues + PRs waiting on the owner (#1606) ----------------------------
def it(n, author, created, comments=(), reviews=(), title="t"):
    return {"number": n, "title": title, "createdAt": iso(created),
            "url": f"https://github.com/louij2/r/issues/{n}",
            "author": {"login": author} if author else None,
            "comments": {"nodes": [{"createdAt": iso(d), "author": {"login": a}} for a, d in comments]},
            "reviews": {"nodes": [{"submittedAt": iso(d), "author": {"login": a}} for a, d in reviews]}}


GH_ITEMS = [dict(GH_REPOS[0], name="r",
    issues={"totalCount": 5, "nodes": [
        it(1, "stranger", 5 * DAY),                                   # nobody answered: waiting 5d
        it(2, "stranger", 5 * DAY, [("louij2", 4 * DAY)]),            # owner answered: not waiting
        it(3, "stranger", 5 * DAY, [("louij2", 4 * DAY), ("stranger", 2 * DAY)]),  # they came back: 2d
        it(4, "louij2", 5 * DAY, [("github-actions", DAY)]),          # bot noise on own issue: not waiting
        it(5, "dependabot[bot]", 1 * DAY, title='bump "x"'),          # bot-opened, untouched: waiting
    ]},
    pullRequests={"totalCount": 1, "nodes": [
        dict(it(9, "louij2", 3 * DAY, reviews=[("stranger", DAY)]),
             isDraft=False, mergeable="MERGEABLE", headRefName="feat/x", baseRefName="main"),
    ]})]


def fake_gh_items(method, url, body=None, auth=None):
    if url.endswith("/graphql"):
        return ({"data": {"repositoryOwner": {"repositories": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": GH_ITEMS}}}}, 4321)
    return (GH_COMPARE[url.rsplit("...", 1)[-1]], 4321)


with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
     mock.patch.object(exporter, "_gh", fake_gh_items), \
     mock.patch.object(exporter, "GITHUB_OWNER", "louij2"):
    gi = "\n".join(exporter.collect_github(T0))
gil = gi.splitlines()
waits = {l.split('number="')[1].split('"')[0]: float(l.rsplit(" ", 1)[1])
         for l in gil if l.startswith("github_item_waiting_days{")}
ok &= check("issues counted per repo", 'github_items_open{kind="issue",repo="r"} 5' in gi)
ok &= check("PRs counted in the same metric", 'github_items_open{kind="pr",repo="r"} 1' in gi)
ok &= check("unanswered external issue waits since it opened", abs(waits.get("1", 0) - 5) < 0.01, waits)
ok &= check("owner's reply clears waiting", "2" not in waits, waits)
ok &= check("a fresh external comment restarts the wait", abs(waits.get("3", 0) - 2) < 0.01, waits)
ok &= check("bot comments on the owner's own issue are not waiting", "4" not in waits, waits)
ok &= check("a bot-opened item counts until the owner touches it", "5" in waits, waits)
ok &= check("an external review on the owner's PR waits", abs(waits.get("9", 0) - 1) < 0.01, waits)
ok &= check("author_kind distinguishes owner/bot/external",
            'number="1",title="t",author="stranger",author_kind="external"' in gi
            and 'author_kind="bot"' in gi and 'author_kind="owner"' in gi)
ok &= check("waiting totals per kind", 'github_items_waiting{kind="issue"} 3' in gi
            and 'github_items_waiting{kind="pr"} 1' in gi, [l for l in gil if "items_waiting" in l])
ok &= check("item titles are escaped", 'title="bump \\"x\\""' in gi)
ok &= check("every item line ends in a number",
            not [l for l in gil if l.startswith("github_item") and
                 not l.rsplit(" ", 1)[-1].replace(".", "").isdigit()])
GH_ITEMS[:] = [dict(GH_ITEMS[0], issues={"totalCount": 0, "nodes": []},
                    pullRequests={"totalCount": 0, "nodes": []})]
with mock.patch.object(exporter, "_gh_auth", lambda: "Bearer x"), \
     mock.patch.object(exporter, "_gh", fake_gh_items):
    gz = "\n".join(exporter.collect_github(T0))
ok &= check("the explicit zero appears when nothing is open",
            'github_items_open{kind="",repo=""} 0' in gz and 'github_items_waiting{kind="issue"} 0' in gz)


print("\nOK" if ok else "\nFAILURES")
sys.exit(0 if ok else 1)
