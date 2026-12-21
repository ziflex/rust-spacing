"""GitHub and crates.io adapters for the release workflow."""

import hashlib
import io
import json
import os
import subprocess
import tarfile
import time

from package_check import output, require

REPO = "ziflex/rust-spacing"
ENVIRONMENT = "crates-io"
TASK = "publish:crate"
# Starts the description of each status that follows an acknowledged upload.
ACKNOWLEDGED = "Cargo acknowledged"
# Cargo, the unpacked tests and the installed executable need no GitHub token.
_TOKEN = os.environ.pop("GH_TOKEN", None)


def gh_env():
    return dict(os.environ, GH_TOKEN=_TOKEN) if _TOKEN else os.environ


def api(path, body=None, *, pages=False):
    args = ["gh", "api", path if path == "graphql" else f"repos/{REPO}/{path}"]
    if pages:
        args.extend(["--paginate", "--slurp"])
    if body is not None:
        args.extend(["--input", "-"])
    raw = subprocess.check_output(args, input=json.dumps(body) if body else None,
                                  env=gh_env(), text=True)
    result = json.loads(raw)
    return [item for page in result for item in page] if pages else result


def remote_commit(tag):
    ref = f"refs/tags/{tag}"
    lines = output("git", "ls-remote", "--exit-code", f"https://github.com/{REPO}.git",
                   ref, ref + "^{}")
    refs = {name: sha for sha, name in (line.split() for line in lines.splitlines())}
    return refs.get(ref + "^{}", refs[ref])


def check_tag(candidate):
    require(remote_commit(candidate["tag"]) == candidate["commit"],
            "remote tag moved, stop and investigate")


def check_ci(sha):
    runs = api(f"actions/workflows/ci.yml/runs?branch=main&event=push&head_sha={sha}")
    require(runs["workflow_runs"], "missing main push CI, rerun CI for the reviewed commit")
    run = runs["workflow_runs"][0]
    require(run["head_sha"] == sha and run["head_branch"] == "main" and run["event"] == "push"
            and run["conclusion"] == "success", "main push CI did not succeed for this commit")
    jobs = api(f"actions/runs/{run['id']}/jobs?filter=latest&per_page=100")["jobs"]
    job_name = "check (ubuntu-latest)"
    matches = [job for job in jobs if job["name"] == job_name]
    require(len(matches) == 1 and matches[0]["conclusion"] == "success",
            f"expected exactly one {job_name} job with a successful conclusion on the release commit")


def deployments():
    return api(f"deployments?environment={ENVIRONMENT}&task={TASK}&per_page=100", pages=True)


def current(deployment, *, unrecorded=False):
    """Read the latest status. Only failure confirmation accepts a missing one."""
    query = """query($id: ID!) {
      node(id: $id) { ... on Deployment { latestStatus { state description createdAt } } }
    }"""
    result = api("graphql", {"query": query, "variables": {"id": deployment["node_id"]}})
    status = result["data"]["node"]["latestStatus"]
    if unrecorded and not status:
        return "unrecorded", deployment["created_at"]
    require(status, "missing deployment status, reconcile before uploading")
    return status["state"].lower(), status["createdAt"]


def record(candidate, payload):
    check_tag(candidate)
    deployment = api("deployments", {
        "ref": candidate["commit"], "environment": ENVIRONMENT, "task": TASK,
        "auto_merge": False, "production_environment": True, "payload": payload,
        "description": f"Publish {candidate['crate']} {candidate['version']}",
    })
    require(deployment.get("id") and deployment["sha"] == candidate["commit"]
            and deployment["payload"] == payload, "deployment not confirmed, do not upload")
    return deployment


def mark(candidate, deployment, state, detail):
    check_tag(candidate)
    result = api(f"deployments/{deployment['id']}/statuses", {
        "state": state, "description": detail, "auto_inactive": False,
    })
    require(result["state"] == state, "unconfirmed deployment update, reconcile before proceeding")
    return result


def statuses(deployment):
    return api(f"deployments/{deployment['id']}/statuses?per_page=100", pages=True)


def acknowledged(deployment):
    """Read the whole history, a later status must not hide the acknowledgement."""
    return any((s["description"] or "").startswith(ACKNOWLEDGED) for s in statuses(deployment))


def claim(candidate, deployment):
    """Let at most one process consume a pending deployment, on any machine.

    Statuses are append-only and every process posts before it reads, so of two
    competitors the later one to post always sees the other. Both may lose.
    """
    mine = mark(candidate, deployment, "in_progress", "Claimed for a single Cargo upload")
    found = statuses(deployment)
    others = [s["state"] for s in found if s["id"] != mine["id"]]
    require(len(found) == 2 and others == ["pending"],
            f"could not exclusively claim deployment {deployment['id']}, do not upload. "
            "Another process may hold it.")


def existing_release(candidate, notes):
    tag = candidate["tag"]
    releases = api("releases?per_page=100", pages=True)
    matches = [r for r in releases if r["tag_name"] == tag]
    if not matches:
        return False
    release, = matches
    require(not release["draft"] and not release["prerelease"] and release["name"] == tag
            and (release["body"] or "").replace("\r\n", "\n").strip() == notes.strip(),
            "conflicting GitHub Release, inspect it manually")
    return True


def announce(candidate, notes):
    if existing_release(candidate, notes):
        print("Equivalent GitHub Release already exists.")
        return
    check_tag(candidate)
    tag = candidate["tag"]
    subprocess.run(["gh", "release", "create", tag, "--repo", REPO, "--verify-tag",
                    "--title", tag, "--notes-file", "-"], input=notes, text=True,
                   env=gh_env(), check=True)


class Unavailable(RuntimeError):
    """A failed read is never evidence that a version is available to publish."""


def fetch(url, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Unavailable("registry read deadline expired")
    result = subprocess.run(
        ["curl", "--silent", "--show-error", "--location", "--proto", "=https",
         "--user-agent", f"rust-spacing release (github.com/{REPO})",
         "--max-time", str(min(30, remaining)), "--write-out", "%{http_code}", url],
        capture_output=True)
    if result.returncode:
        raise Unavailable(f"registry request failed (curl {result.returncode})")
    return result.stdout[-3:], result.stdout[:-3]


def lookup(name, deadline):
    code, data = fetch(f"https://crates.io/api/v1/crates/{name}", deadline)
    try:
        body = json.loads(data)
        if code == b"404" and body == {"errors": [{"detail": f"crate `{name}` does not exist"}]}:
            return None
        if code == b"200" and isinstance(body["versions"], list) and body["versions"]:
            require(body["crate"]["name"] == name, "crate name conflict")
            return body["versions"]
    except (ValueError, TypeError, KeyError):
        pass
    raise Unavailable(f"indeterminate crates.io response ({code!r})")


def registry(candidate, deadline=None):
    """Return only a positively established state, or raise."""
    deadline = deadline or time.monotonic() + 60
    name, version = candidate["crate"], candidate["version"]
    versions = lookup(name, deadline)
    if versions is None:
        alias = name.replace("-", "_")
        if alias != name:
            require(lookup(alias, deadline) is None, "crate name conflict, do not rename or upload")
        return "unclaimed"
    matches = [v for v in versions if v["num"] == version]
    if not matches:
        return "absent"
    entry, = matches
    require(entry["crate"] == name and entry["yanked"] is False
            and entry["checksum"] == candidate["checksum"],
            "unexpected or yanked registry version, investigate before proceeding")
    prefix = f"{name}-{version}"
    code, data = fetch(f"https://static.crates.io/crates/{name}/{prefix}.crate", deadline)
    if code != b"200":
        raise Unavailable("registry archive unavailable")
    require(hashlib.sha256(data).hexdigest() == entry["checksum"], "registry checksum mismatch")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        info = json.load(archive.extractfile(f"{prefix}/.cargo_vcs_info.json"))
    require(info["git"]["sha1"] == candidate["commit"] and not info["git"].get("dirty")
            and info["path_in_vcs"] == "", "registry archive source does not match tag")
    return "verified"
