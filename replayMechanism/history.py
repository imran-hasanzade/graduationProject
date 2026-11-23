"""Walk only parent zero, even when GitHub interleaves merged branch commits."""

def first_parents(api, repository, ref):
    path = f"/repos/{repository}/commits"
    expected = None
    cached = {}
    for item in api.pages(path, sha=ref):
        cached[item["sha"]] = item
        if expected is None:
            expected = item["sha"]
        while expected in cached:
            commit = cached.pop(expected)
            yield commit
            if not commit["parents"]:
                return
            expected = commit["parents"][0]["sha"]
    if expected is not None:
        raise ValueError("GitHub returned incomplete first-parent history.")
