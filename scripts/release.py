"""Release policy. The workflow runs these commands from its main checkout."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import hosting as host
from package_check import install, metadata, output, package, require
from upload import upload

NUMBER = r"(?:0|[1-9][0-9]*)"
TAG = re.compile(rf"v{NUMBER}\.{NUMBER}\.{NUMBER}")
MANUAL = "manual"
CONFIRM = "confirm-failure"


def report(message):
    print(message, flush=True)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            print(message, "\n", file=stream)


def emit(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        for key, value in values.items():
            print(f"{key}={value}", file=stream)


def notes(candidate):
    name, version = candidate["crate"], candidate["version"]
    changes = output("git", "show", f"{candidate['commit']}:releases/{version}.md")
    return (f"{changes}\n\nInstall with Rust and Git available.\n\n"
            f"```sh\ncargo install {name} --version {version} --locked\n```\n\n"
            f"[{name} on crates.io](https://crates.io/crates/{name}/{version})\n")


def candidate(tag, *, local=False, test=True):
    require(TAG.fullmatch(tag), "expected a stable vMAJOR.MINOR.PATCH tag")
    sha = host.remote_commit(tag)
    subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/main"], check=True)
    host.check_ci(sha)
    if not local:
        # Keep running orchestration from the dispatch commit on main.
        work = Path(os.environ["RUNNER_TEMP"]) / "verified-crate"
        subprocess.run(["git", "worktree", "add", "--detach", work, sha], check=True)
        os.chdir(work)
    require(output("git", "rev-parse", "HEAD") == sha, "checkout does not match remote tag")
    name, version, _ = metadata()
    require(tag == f"v{version}", "tag does not match Cargo version")
    result = dict(crate=name, version=version, tag=tag, commit=sha, checksum=package(test))
    report(f"Candidate `{name}@{version}` · `{tag}`\n\nCommit `{sha}`\n\n"
           f"Package SHA-256 `{result['checksum']}`")
    return result


def history(c):
    """Check by crate and version across all commits, including moved tags."""
    records = []
    established = False
    for d in host.deployments():
        payload = d["payload"]
        require(payload["crate"] == c["crate"], "unexpected crate in deployment history")
        if payload["version"] != c["version"]:
            if not established:
                established = host.current(d)[0] == "success"
            continue
        require(d["sha"] == c["commit"] and all(payload[k] == v for k, v in c.items()),
                "previous attempt has different release identity, investigate")
        records.append(d)
    records.sort(key=lambda d: d["id"])
    for i, d in enumerate(records):
        previous = records[i-1] if i else None
        require(d["payload"].get("retry_of") == (previous and previous["id"]),
                "incomplete retry history")
        if previous:
            require(host.current(previous)[0] == "failure", "retry lacks a confirmed rejection")
    return (records[-1] if records else None), established


def route(c, operation, *, confirmation="", retry_of="", run_id=None):
    """No writes. Repeated after approval, inside the workflow concurrency group."""
    last, established = history(c)
    state = host.registry(c)
    if state == "verified":
        require(last, "version exists without a matching deployment, investigate")
        require(operation != CONFIRM, "version is published, use Finalize")
        accepted = ["success", "pending", "in_progress", "error"]
        if operation == "finalize":
            accepted.append("failure")  # A verified archive disproves a confirmed failure.
        require(host.current(last)[0] in accepted,
                "registry conflicts with prior deployment, investigate")
        return "finalize"
    if operation == "finalize":
        raise RuntimeError("publication not visible, reconcile with crates.io before Finalize")
    require((state == "absent") == established,
            "crate name conflict or missing prior publication, investigate")
    if operation == "verify":
        return "verify"
    if last is None:
        if not established:
            require(operation == MANUAL, "first publication must use the local manual helper")
            return MANUAL
        require(operation == "publish", "expected a first Publish attempt")
        return "upload"
    require(not host.acknowledged(last),
            f"Cargo acknowledged the upload in deployment {last['id']}, do not upload again. "
            "Reconcile with crates.io and use Finalize once the version is visible.")
    status, when = host.current(last, unrecorded=operation == CONFIRM)
    if operation == CONFIRM:
        require(status in ("unrecorded", "pending", "in_progress", "error"),
                f"previous attempt {last['id']} is {status}, there is no failure to confirm")
    else:
        require(status == "failure" and operation == "retry-publish",
                f"previous attempt {last['id']} is {status}, do not upload again. "
                "Use Finalize for a matching publication, retry-publish only after a recorded "
                f"failure, {CONFIRM} once crates.io evidence rules out a publication.")
    require(confirmation == f"{c['crate']}@{c['version']}" and retry_of == str(last["id"]),
            "confirm the exact crate@version and latest deployment ID")
    run = host.api(f"actions/runs/{run_id}")
    require(datetime.fromisoformat(run["created_at"]) > datetime.fromisoformat(when),
            "stale dispatch, start a new one after investigating the latest attempt")
    if operation == CONFIRM:
        return CONFIRM
    return "upload" if established else "authorize-local"


def begin(c, operation, run_id, attempt, retry_of=None):
    require(not host.existing_release(c, notes(c)), "GitHub Release exists without a visible crate")
    payload = dict(c, operation=operation, run_id=int(run_id), run_attempt=int(attempt))
    if operation == "retry-publish":
        payload["retry_of"] = int(retry_of)
    d = host.record(c, payload)
    host.mark(c, d, "pending", "Recorded before upload")
    report(f"Deployment `{d['id']}` recorded.")
    return d


def start(c, d, *, local):
    last, _ = history(c)
    require(last and last["id"] == d["id"] and host.current(last)[0] == "pending",
            "expected this exact pending deployment, do not upload")
    # Without a confirmed claim another process may own this attempt. Write nothing more.
    host.claim(c, d)
    try:
        host.check_tag(c)
        state = host.registry(c)
        require(state in ("verified", "unclaimed" if local else "absent"),
                "crate ownership changed, investigate")
    except Exception as exc:
        report(f"Deployment `{d['id']}` stopped before Cargo started. Nothing was uploaded.")
        host.mark(c, d, "failure", "Stopped before Cargo started, nothing uploaded")
        raise RuntimeError(
            f"{exc}. Resolve this, then dispatch retry-publish for {d['id']}.") from exc
    return state != "verified"


def reconcile(c, d, outcome):
    """Use only registry reads after an uncertain upload. Never repeat Cargo."""
    deadline = time.monotonic() + 300
    delay = 2
    state = "indeterminate"
    result = "error"
    action = "Investigate with crates.io. Use Finalize when verified. Do not upload again."
    if outcome != "acknowledged":
        action += (f" Dispatch {CONFIRM} for {d['id']} only with evidence "
                   "that nothing was published.")
    try:
        if outcome == "acknowledged":
            # Record this before polling. It rules out any retry, even if this process dies.
            report(f"Cargo acknowledged the upload for deployment `{d['id']}`.")
            host.mark(c, d, "in_progress", f"{host.ACKNOWLEDGED} the upload")
        while time.monotonic() < deadline:
            state = host.registry(c, deadline)
            if state == "verified":
                require(outcome != "rejected", "rejection conflicts with existing version")
                result = "success"
                action = "Proceed to Finalize."
                return
            if outcome == "rejected":
                result = "failure"
                action = f"Investigate rejection before dispatching retry-publish for {d['id']}."
                break
            time.sleep(min(delay, max(0, deadline - time.monotonic())))
            delay = min(30, delay * 2)
    except host.Unavailable:
        state = "indeterminate"
        raise
    except Exception:
        state = "conflicting or unreadable evidence"
        raise
    finally:
        report(f"### Publication {result}\n\n`{c['crate']}@{c['version']}` · `{c['tag']}` · "
               f"`{c['commit']}`\n\nPackage SHA-256 `{c['checksum']}`\n\n"
               f"Deployment `{d['id']}` · Cargo {outcome} · registry {state}. {action}")
        evidence = host.ACKNOWLEDGED if outcome == "acknowledged" else f"Cargo {outcome}"
        host.mark(c, d, result, f"{evidence}, registry {state}")
    raise RuntimeError(action)


def finalize(c):
    host.check_tag(c)
    require(route(c, "finalize") == "finalize", "unverified registry publication")
    last, _ = history(c)
    if host.current(last)[0] != "success":
        host.mark(c, last, "success", "Verified registry archive and source commit")
    install(c["crate"], c["version"])
    report("Registry install and smoke test passed.")


def manual(tag, verify_id, expected_sha, checksum, pending=None):
    """Tim runs this on the clean first tag using local gh and Cargo sessions."""
    require(not os.getenv("GITHUB_ACTIONS") and verify_id.isdecimal(), "local Verify run ID required")
    c = candidate(tag, local=True)
    require((c["commit"], c["checksum"]) == (expected_sha, checksum),
            "local candidate differs from Verify")
    run = host.api(f"actions/runs/{verify_id}")
    require(run["event"] == "workflow_dispatch" and run["head_branch"] == "main"
            and run["path"] == ".github/workflows/release.yml"
            and run["display_title"] == f"release verify {tag}" and run["conclusion"] == "success",
            "expected a successful Verify dispatch on main for this tag")
    if pending:
        d, established = history(c)
        require(not established and d and str(d["id"]) == pending
                and d["payload"]["operation"] == "retry-publish", "missing approved local retry")
    else:
        require(route(c, MANUAL) == MANUAL, "already published, use Finalize")
        d = begin(c, MANUAL, verify_id, run["run_attempt"])
    if start(c, d, local=True):
        reconcile(c, d, upload())


def workflow(step):
    env = os.environ
    require(env["GITHUB_EVENT_NAME"] == "workflow_dispatch" and env["GITHUB_REF"] == "refs/heads/main"
            and env["GITHUB_REPOSITORY"] == host.REPO, "dispatch on the repository main branch only")
    operation, tag = env["OPERATION"], env["TAG"]
    attempt, run_id = env["GITHUB_RUN_ATTEMPT"], env["GITHUB_RUN_ID"]
    args = dict(confirmation=env["CONFIRMATION"], retry_of=env["RETRY_OF"], run_id=run_id)
    if step == "verify":
        c = candidate(tag)
        report(notes(c))
        target = route(c, operation, **args)
        if operation != "verify" and host.existing_release(c, notes(c)):
            require(target == "finalize", "GitHub Release exists without a visible crate")
        emit(candidate=json.dumps(c), route=target)
        return

    c = json.loads(env["CANDIDATE"])
    require(operation != "verify" and tag == c["tag"], "read-only operation or tag mismatch")
    if step == "prepare":
        require(attempt == "1", "reruns cannot upload. Dispatch Finalize to reconcile.")
        require(c == candidate(tag, test=False), "candidate changed after approval")
        target = route(c, operation, **args)
        if target == "finalize":
            emit(upload="false", local="false")
            return
        require(target == env["ROUTE"], "publication route changed")
        if target == CONFIRM:
            last, _ = history(c)
            host.mark(c, last, "failure", f"Confirmed as not published in run {run_id}")
            report(f"Deployment `{last['id']}` recorded as not published. "
                   "A new attempt needs its own retry-publish dispatch and approval.")
            # No `local` output, so the finalize job stays skipped.
            emit(upload="false")
            return
        d = begin(c, operation, run_id, attempt, args["retry_of"])
        if target == "authorize-local":
            report("Use the manual helper with this pending deployment ID. No upload in Actions.")
            emit(upload="false", local="true")
            return
        emit(deployment=d["id"], upload=str(start(c, d, local=False)).lower(), local="false")
    elif step == "observe":
        d, _ = history(c)
        require(str(d["id"]) == env["DEPLOYMENT"] and d["payload"]["run_id"] == int(run_id),
                "deployment changed. Reconcile manually.")
        reconcile(c, d, env["OUTCOME"] or "uncertain")
    elif step == "finalize":
        finalize(c)
    elif step == "announce":
        host.check_tag(c)
        require(route(c, "finalize") == "finalize", "registry changed")
        host.announce(c, notes(c))
    else:
        raise RuntimeError(f"unknown step {step}")


if __name__ == "__main__":
    try:
        if sys.argv[1] == MANUAL:
            manual(*sys.argv[2:])
        else:
            workflow(sys.argv[1])
    except Exception as exc:
        report(f"Release stopped. {exc}")
        raise SystemExit(1)
