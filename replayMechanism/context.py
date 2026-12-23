"""Collect discussion explicitly related to one replayed commit."""

import re

from .initialize import GitHubNotFound, parse_date


REFERENCE = re.compile(
    r"https?://github\.com/(?P<link_repo>[\w.-]+/[\w.-]+)/(?:issues|pull)/(?P<link_num>\d+)"
    r"|(?<![\w/#])(?:(?P<repo>[\w.-]+/[\w.-]+))?#(?P<num>[1-9]\d*)"
)


def references(text, repository):
    for match in REFERENCE.finditer(text or ""):
        yield ((match["link_repo"] or match["repo"] or repository).lower(),
               int(match["link_num"] or match["num"]))


def discussion(api, path, cutoff, date_key="created_at"):
    rows = []
    for item in api.pages(path):
        date = item.get(date_key)
        if date and parse_date(date) <= cutoff:
            row = {k: item[k] for k in ("body", "html_url", "path", "updated_at") if k in item}
            row.update(author=(item.get("user") or {}).get("login"), created_at=date)
            if item.get("updated_at") and parse_date(item["updated_at"]) > cutoff:
                row["edited_after_commit"] = True
            rows.append(row)
    return rows


def collect_context(api, repository, commit):
    sha = commit["sha"]
    cutoff = parse_date(commit["commit"]["committer"]["date"])
    associated = {(repository.lower(), p["number"]) for p in
             api.pages(f"/repos/{repository}/commits/{sha}/pulls")}
    # A message may explicitly cite a PR other than the one GitHub associates.
    pulls = associated.union(references(commit["commit"]["message"], repository))
    result = {"commit": sha, "pull_requests": [], "issues": []}
    issues = set()
    for repo, number in sorted(pulls):
        base = f"/repos/{repo}"
        try:
            item = api.get(f"{base}/pulls/{number}")
        except GitHubNotFound:
            if (repo, number) in associated:
                raise
            # An explicit reference in the commit can name an issue instead of a PR.
            issues.add((repo, number))
            continue
        if parse_date(item["created_at"]) > cutoff:
            continue
        pr = record(item, repo, cutoff)
        pr["comments"] = discussion(api, f"{base}/issues/{number}/comments", cutoff)
        pr["reviews"] = discussion(api, f"{base}/pulls/{number}/reviews", cutoff, "submitted_at")
        pr["review_comments"] = discussion(api, f"{base}/pulls/{number}/comments", cutoff)
        texts = [pr["title"], pr["body"]]
        for rows in (pr["comments"], pr["reviews"], pr["review_comments"]):
            texts.extend(row.get("body") for row in rows)
        links = {ref for text in texts for ref in references(text, repo)}
        issues.update(links)
        result["pull_requests"].append(pr)
    for repo, number in sorted(issues - pulls_found(result)):
        path = f"/repos/{repo}/issues/{number}"
        try:
            item = api.get(path)
        except GitHubNotFound:
            continue
        if "pull_request" in item or parse_date(item["created_at"]) > cutoff:
            continue
        issue = record(item, repo, cutoff)
        issue["comments"] = discussion(api, f"{path}/comments", cutoff)
        result["issues"].append(issue)
    return result


def record(item, repo, cutoff=None):
    data = {**{key: item[key] for key in ("number", "title", "body", "created_at", "html_url")},
            "repository": repo, "author": (item.get("user") or {}).get("login")}
    if item.get("updated_at"):
        data["updated_at"] = item["updated_at"]
        if cutoff is not None and parse_date(item["updated_at"]) > cutoff:
            data["edited_after_commit"] = True
    return data


def pulls_found(result):
    return {(pr["repository"], pr["number"]) for pr in result["pull_requests"]}
