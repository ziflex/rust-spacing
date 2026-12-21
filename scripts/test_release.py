"""Offline acceptance tests. Only the network, clock, Cargo and Git are stubbed."""

import hashlib
import io
import json
import os
import subprocess
import tarfile
import unittest
from unittest.mock import patch

import hosting as host
import release as r
import upload

FIRST = dict(crate="rust-spacing", version="0.1.0", tag="v0.1.0", commit="a"*40, checksum="b"*64)
NEXT = dict(FIRST, version="0.1.1", tag="v0.1.1", commit="c"*40, checksum="d"*64)
NOTES = "Changes\n"
WHEN = "2026-01-01T00:00:00Z"


class Simulation(unittest.TestCase):
    def setUp(self):
        self.records = []
        self.statuses = []
        self.on_status = None
        self.releases = []
        self.uploads = 0
        self.now = 0
        self.visible = False
        self.c = FIRST
        self.outcome = "acknowledged"
        self.mock(host, "api", side_effect=self.api)
        self.remote = self.mock(host, "remote_commit", side_effect=lambda tag: self.c["commit"])
        self.registry = self.mock(host, "registry", side_effect=self.read_registry)
        self.smoke = self.mock(r, "install")
        self.cargo = self.mock(r, "upload", side_effect=self.send)
        self.create = self.mock(subprocess, "run", side_effect=self.gh_release)
        self.report = self.mock(r, "report")
        self.mock(r.time, "monotonic", side_effect=lambda: self.now)
        self.mock(r.time, "sleep", side_effect=self.advance)
        self.mock(r, "notes", return_value=NOTES)
        self.prepare = self.mock(r, "candidate", side_effect=lambda *a, **kw: self.c)
        self.outputs = {}
        self.mock(r, "emit", side_effect=lambda **values: self.outputs.update(values))
        self.env = patch.dict(os.environ, {
            "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": host.REPO,
            "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "20",
            "CONFIRMATION": "", "RETRY_OF": "",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("GITHUB_ACTIONS", None)
        self.configure(FIRST, "verify")

    def mock(self, module, attr, **kwargs):
        p = patch.object(module, attr, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def advance(self, seconds):
        self.now += seconds

    def configure(self, candidate, operation):
        self.c = candidate
        os.environ.update(OPERATION=operation, TAG=candidate["tag"], CANDIDATE=json.dumps(candidate))

    def api(self, path, body=None, **kwargs):
        if path.startswith("deployments?"):
            self.assertTrue(kwargs["pages"])
            return list(reversed(self.records))
        if path == "deployments":
            self.assertFalse(body["auto_merge"])
            self.assertEqual(body["environment"], "crates-io")
            self.assertEqual(body["ref"], self.c["commit"])
            i = len(self.records) + 1
            d = dict(body, id=i, node_id=i, sha=body["ref"], state=None, created_at=WHEN)
            self.records.append(d)
            return d
        if path.endswith("/statuses"):
            self.assertFalse(body["auto_inactive"])
            self.assertLessEqual(len(body["description"]), 140)  # GitHub rejects longer ones.
            if self.on_status:
                self.on_status(body["state"])
            i = int(path.split("/")[1])
            status = dict(body, id=len(self.statuses) + 1, deployment=i)
            self.statuses.append(status)
            self.records[i-1]["state"] = body["state"]
            return status
        if "/statuses?" in path:
            self.assertTrue(kwargs["pages"])
            i = int(path.split("/")[1])
            return [s for s in reversed(self.statuses) if s["deployment"] == i]
        if path == "graphql":
            state = self.records[body["variables"]["id"]-1]["state"]
            status = dict(state=state.upper(), createdAt=WHEN) if state else None
            return {"data": {"node": {"latestStatus": status}}}
        if path.startswith("actions/runs/"):
            return dict(created_at="2026-05-01T00:00:00Z", event="workflow_dispatch",
                        head_branch="main", path=".github/workflows/release.yml",
                        display_title="release verify v0.1.0", conclusion="success", run_attempt=1)
        if path.startswith("releases?"):
            return self.releases
        self.fail(path)

    def read_registry(self, c, deadline=None):
        if self.visible:
            return "verified"
        return "unclaimed" if c == FIRST else "absent"

    def send(self):
        self.assertEqual(self.records[-1]["state"], "in_progress")
        self.uploads += 1
        self.visible = self.outcome == "acknowledged"
        return self.outcome

    def gh_release(self, cmd, **kwargs):
        self.assertIn("--verify-tag", cmd)
        self.assertTrue(self.smoke.called)
        self.releases.append(dict(tag_name=cmd[3], name=cmd[3], draft=False, prerelease=False,
                                  body=kwargs["input"]))

    def counts(self, uploads, records, releases):
        actual = (self.uploads, len(self.records), len(self.releases))
        self.assertEqual(actual, (uploads, records, releases))
        print(f"{self._testMethodName}: uploads={uploads} deployments={records} releases={releases}")

    def manual(self, pending=None):
        r.manual(FIRST["tag"], "12", FIRST["commit"], FIRST["checksum"], pending)

    def later(self):
        self.manual()
        self.uploads = 0  # Exclude the already published first version.
        self.visible = False
        self.configure(NEXT, "publish")

    def prepare_upload(self):
        r.workflow("verify")
        os.environ.update(ROUTE=self.outputs["route"])
        r.workflow("prepare")
        self.assertEqual(self.outputs["upload"], "true")
        os.environ.update(DEPLOYMENT=str(self.outputs["deployment"]), OUTCOME=self.send())

    def test_manual_and_finalize_same_record(self):
        r.workflow("verify")
        self.counts(0, 0, 0)
        self.manual()
        self.records[0]["state"] = "error"  # Lost the successful status write.
        self.configure(FIRST, "finalize")
        r.workflow("finalize")
        r.workflow("announce")
        r.workflow("announce")
        self.assertEqual(self.records[0]["state"], "success")
        self.counts(1, 1, 1)

    def test_later_publish_and_release_retry(self):
        self.later()
        self.prepare_upload()
        r.workflow("observe")
        r.workflow("finalize")
        self.create.side_effect = RuntimeError("GitHub down")
        with self.assertRaisesRegex(RuntimeError, "GitHub down"):
            r.workflow("announce")
        self.assertEqual(self.records[-1]["state"], "success")
        self.create.side_effect = self.gh_release
        self.assertEqual(r.route(NEXT, "publish"), "finalize")
        r.workflow("finalize")
        r.workflow("announce")
        self.counts(1, 2, 1)

    def test_timeout_then_visible(self):
        self.later()
        self.outcome = "uncertain"
        self.prepare_upload()
        self.registry.side_effect = lambda *a: "verified" if self.now >= 30 else "absent"
        r.workflow("observe")
        self.assertEqual(self.now, 30)
        r.workflow("finalize")
        r.workflow("announce")
        self.counts(1, 2, 1)

    def test_deadline_blocks_queued_publish_retry_and_rerun(self):
        self.later()
        self.prepare_upload()
        self.visible = False
        with self.assertRaisesRegex(RuntimeError, "Do not upload"):
            r.workflow("observe")
        self.assertEqual(self.now, 300)
        self.assertEqual(self.records[-1]["state"], "error")
        summary = self.report.call_args.args[0]
        for value in [*NEXT.values(), "acknowledged", "absent"]:
            self.assertIn(value, summary)
        for op in ["publish", "retry-publish"]:
            with self.assertRaises(RuntimeError):
                r.route(NEXT, op, confirmation="rust-spacing@0.1.1", retry_of="2")
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        with self.assertRaisesRegex(RuntimeError, "reruns"):
            r.workflow("prepare")
        self.counts(1, 2, 0)

    def test_rejection_allows_only_one_linked_retry(self):
        self.later()
        self.outcome = "rejected"
        self.prepare_upload()
        with self.assertRaisesRegex(RuntimeError, "Investigate rejection"):
            r.workflow("observe")
        self.assertEqual(self.records[1]["state"], "failure")
        self.configure(NEXT, "retry-publish")
        for name, deployment in [("", "2"), ("rust-spacing@0.1.1", "1")]:
            with self.assertRaises(RuntimeError):
                r.route(NEXT, "retry-publish", confirmation=name, retry_of=deployment)
        os.environ.update(CONFIRMATION="rust-spacing@0.1.1", RETRY_OF="2", GITHUB_RUN_ID="21")
        self.outcome = "acknowledged"
        self.prepare_upload()
        self.assertEqual(self.records[2]["payload"]["retry_of"], 2)
        self.visible = False
        with self.assertRaises(RuntimeError):
            r.route(NEXT, "retry-publish", confirmation="rust-spacing@0.1.1", retry_of="2",
                    run_id="22")
        self.visible = True
        r.workflow("observe")
        r.workflow("finalize")
        r.workflow("announce")
        self.counts(2, 3, 1)

    def test_confirmed_first_rejection_keeps_upload_local(self):
        self.outcome = "rejected"
        with self.assertRaises(RuntimeError):
            self.manual()
        self.configure(FIRST, "retry-publish")
        os.environ.update(CONFIRMATION="rust-spacing@0.1.0", RETRY_OF="1", ROUTE="authorize-local")
        r.workflow("prepare")
        self.assertEqual(self.outputs["upload"], "false")
        self.outcome = "acknowledged"
        self.manual("2")
        with self.assertRaises(RuntimeError):
            self.manual("2")
        self.counts(2, 2, 0)

    def test_unavailable_stops_immediately(self):
        self.later()
        self.prepare_upload()
        self.registry.side_effect = host.Unavailable("unreachable")
        with self.assertRaises(host.Unavailable):
            r.workflow("observe")
        self.assertEqual(self.now, 0)
        self.assertEqual(self.records[-1]["state"], "error")
        self.counts(1, 2, 0)

    def test_changed_archive_commit_or_missing_status(self):
        self.manual()
        for field in ("checksum", "commit"):
            with self.assertRaises(RuntimeError):
                r.route(dict(FIRST, **{field: "different"}), "retry-publish")
        self.records[0]["state"] = None
        with self.assertRaisesRegex(RuntimeError, "missing deployment"):
            r.route(FIRST, "publish")
        self.counts(1, 1, 0)

    def test_record_failure_moved_tag_and_unexpected_package(self):
        self.remote.side_effect = None
        self.remote.return_value = "c"*40
        with self.assertRaisesRegex(RuntimeError, "tag moved"):
            self.manual()
        self.remote.return_value = FIRST["commit"]
        with patch.object(host, "record", side_effect=RuntimeError("unconfirmed")):
            with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
                self.manual()
        self.visible = True
        with self.assertRaisesRegex(RuntimeError, "without a matching deployment"):
            self.manual()
        self.counts(0, 0, 0)

    def test_appears_during_approval_and_conflicting_release(self):
        self.later()
        self.prepare_upload()
        r.workflow("observe")
        r.workflow("prepare")
        self.assertEqual(self.outputs["upload"], "false")
        self.releases.append(dict(tag_name=NEXT["tag"], name="wrong", draft=False, prerelease=False))
        with self.assertRaisesRegex(RuntimeError, "conflicting GitHub Release"):
            r.workflow("announce")
        self.create.assert_not_called()
        self.counts(1, 2, 1)

    def test_fresh_read_can_stop_prepared_upload(self):
        self.later()
        self.registry.side_effect = ["absent", "absent", "verified"]
        r.workflow("verify")
        os.environ["ROUTE"] = self.outputs["route"]
        r.workflow("prepare")
        self.assertEqual(self.outputs["upload"], "false")
        self.counts(0, 2, 0)

    def retry(self, operation, deployment, run_id="21"):
        """Dispatch and approve one operation against the latest deployment."""
        self.configure(self.c, operation)
        os.environ.update(CONFIRMATION=f"rust-spacing@{self.c['version']}",
                          RETRY_OF=str(deployment), GITHUB_RUN_ID=run_id)
        self.outputs.clear()
        r.workflow("verify")
        os.environ["ROUTE"] = self.outputs["route"]
        r.workflow("prepare")

    def publish_retry(self, deployment):
        self.retry("retry-publish", deployment)
        self.assertEqual(self.outputs["upload"], "true")
        os.environ.update(DEPLOYMENT=str(self.outputs["deployment"]), OUTCOME=self.send())
        r.workflow("observe")
        r.workflow("finalize")

    def outage(self, *before):
        """Lose the registry at the check that follows the claim."""
        self.registry.side_effect = [*before, host.Unavailable("unreachable")]

    def restore(self):
        self.registry.side_effect = self.read_registry

    def test_outage_before_upload_can_be_retried(self):
        self.later()
        self.outage("absent", "absent")
        r.workflow("verify")
        os.environ["ROUTE"] = self.outputs["route"]
        with self.assertRaisesRegex(RuntimeError, "unreachable.*retry-publish for 2"):
            r.workflow("prepare")
        self.assertNotIn("upload", self.outputs)
        self.assertEqual(self.records[1]["state"], "failure")
        self.counts(0, 2, 0)
        self.restore()
        with self.assertRaisesRegex(RuntimeError, "do not upload again"):
            r.route(NEXT, "publish")
        self.publish_retry(2)
        self.assertEqual(self.records[2]["payload"]["retry_of"], 2)
        self.assertEqual(self.records[2]["state"], "success")
        self.counts(1, 3, 0)

    def test_outage_before_first_upload_keeps_retry_local(self):
        self.outage("unclaimed")
        with self.assertRaisesRegex(RuntimeError, "unreachable"):
            self.manual()
        self.assertEqual(self.records[0]["state"], "failure")
        self.restore()
        self.retry("retry-publish", 1)
        self.assertEqual(self.outputs, dict(candidate=json.dumps(FIRST), route="authorize-local",
                                            upload="false", local="true"))
        self.manual("2")
        self.assertEqual(self.records[1]["state"], "success")
        self.counts(1, 2, 0)

    def test_changed_owner_stops_before_upload(self):
        self.registry.side_effect = ["unclaimed", "absent"]
        with self.assertRaisesRegex(RuntimeError, "ownership changed"):
            self.manual()
        self.assertEqual(self.records[0]["state"], "failure")
        self.counts(0, 1, 0)

    def test_unrecorded_early_failure_can_be_confirmed(self):
        self.later()
        self.outage("absent", "absent")

        def github_down(state):
            if state == "failure":
                raise RuntimeError("GitHub down")

        self.on_status = github_down
        r.workflow("verify")
        os.environ["ROUTE"] = self.outputs["route"]
        with self.assertRaisesRegex(RuntimeError, "GitHub down"):
            r.workflow("prepare")
        self.assertIn("Nothing was uploaded", self.report.call_args.args[0])
        self.assertEqual(self.records[1]["state"], "in_progress")
        self.on_status = None
        self.restore()
        self.retry("confirm-failure", 2)
        self.publish_retry(2)
        self.counts(1, 3, 0)

    def test_uncertain_upload_can_be_confirmed_as_failed(self):
        self.later()
        self.outcome = "uncertain"
        self.prepare_upload()
        with self.assertRaisesRegex(RuntimeError, "Do not upload again.*confirm-failure for 2"):
            r.workflow("observe")
        for op in ("publish", "retry-publish"):
            with self.assertRaisesRegex(RuntimeError, "2 is error, do not upload again"):
                r.route(NEXT, op, confirmation="rust-spacing@0.1.1", retry_of="2", run_id="21")
        self.retry("confirm-failure", 2)
        # Confirming never uploads, authorizes a local upload or starts finalization.
        self.assertEqual(self.outputs, dict(candidate=json.dumps(NEXT), route="confirm-failure",
                                            upload="false"))
        self.assertEqual(self.records[1]["state"], "failure")
        self.assertIn("run 21", self.statuses[-1]["description"])
        self.counts(1, 2, 0)
        self.outcome = "acknowledged"
        self.publish_retry(2)
        self.counts(2, 3, 0)

    def assert_only_finalize(self, deployment):
        """Neither recovery operation may touch an acknowledged upload."""
        written, records = len(self.statuses), len(self.records)
        for op in ("confirm-failure", "retry-publish"):
            with self.assertRaisesRegex(RuntimeError, "acknowledged.*do not upload again"):
                self.retry(op, deployment)
            self.assertNotIn("route", self.outputs)
        self.assertEqual((len(self.statuses), len(self.records)), (written, records))
        self.assertEqual(self.uploads, 1)

    def acknowledge(self):
        """Publish NEXT, with an acknowledged upload that is not visible yet."""
        self.later()
        self.prepare_upload()
        self.visible = False

    def test_acknowledged_upload_cannot_be_retried_after_timeout(self):
        self.acknowledge()
        with self.assertRaisesRegex(RuntimeError, "Do not upload again.$"):
            r.workflow("observe")
        self.assertEqual(self.now, 300)
        self.assertEqual(self.records[1]["state"], "error")
        self.assert_only_finalize(2)
        self.visible = True
        self.configure(NEXT, "finalize")
        r.workflow("finalize")
        r.workflow("announce")
        self.assertEqual(self.records[1]["state"], "success")
        self.counts(1, 2, 1)

    def test_acknowledged_first_upload_cannot_be_retried(self):
        self.registry.side_effect = lambda *a: "unclaimed"
        with self.assertRaisesRegex(RuntimeError, "Do not upload again.$"):
            self.manual()
        self.assert_only_finalize(1)
        self.restore()
        self.configure(FIRST, "finalize")
        r.workflow("finalize")
        self.assertEqual(self.records[0]["state"], "success")
        self.counts(1, 1, 0)

    def test_acknowledgement_survives_death_while_polling(self):
        self.acknowledge()
        recorded = []

        def read(*args):
            recorded.append(list(self.statuses))
            return "absent"

        self.registry.side_effect = read
        with self.assertRaises(RuntimeError):
            r.workflow("observe")
        self.restore()
        # Continue from what GitHub held at the first registry read.
        self.statuses = recorded[0]
        self.records[1]["state"] = self.statuses[-1]["state"]
        self.assertEqual(self.records[1]["state"], "in_progress")
        self.assert_only_finalize(2)

    def test_failed_acknowledgement_write_is_recorded_at_the_end(self):
        self.acknowledge()

        def lose_first_write(state):
            self.on_status = None
            raise RuntimeError("GitHub down")

        self.on_status = lose_first_write
        with self.assertRaisesRegex(RuntimeError, "GitHub down"):
            r.workflow("observe")
        self.assertEqual(self.records[1]["state"], "error")
        self.assert_only_finalize(2)

    def test_later_status_cannot_hide_an_acknowledgement(self):
        self.acknowledge()
        with self.assertRaises(RuntimeError):
            r.workflow("observe")
        for state in ("in_progress", "failure"):
            with self.subTest(state=state):
                host.mark(NEXT, self.records[1], state, "Written by another process")
                self.assert_only_finalize(2)

    def test_confirm_failure_from_every_unresolved_state(self):
        self.later()
        self.outcome = "uncertain"
        self.prepare_upload()
        for state in (None, "pending", "in_progress", "error"):
            with self.subTest(state=state):
                self.records[1]["state"] = state
                self.retry("confirm-failure", 2)
                self.assertEqual(self.records[1]["state"], "failure")
        self.counts(1, 2, 0)

    def test_confirm_failure_refusals_write_nothing(self):
        self.later()
        with self.assertRaisesRegex(RuntimeError, "expected a first Publish"):
            r.route(NEXT, "confirm-failure")
        self.outcome = "uncertain"
        self.prepare_upload()
        written = len(self.statuses)
        good = dict(confirmation="rust-spacing@0.1.1", retry_of="2", run_id="21")

        def refused(message, **changes):
            with self.assertRaisesRegex(RuntimeError, message):
                r.route(NEXT, "confirm-failure", **dict(good, **changes))

        self.assertEqual(r.route(NEXT, "confirm-failure", **good), "confirm-failure")
        refused("exact crate@version", confirmation="rust-spacing@0.1.0")
        refused("exact crate@version", confirmation="")
        refused("latest deployment ID", retry_of="1")
        with patch.object(host, "current", side_effect=lambda d, **kw: (
                d["state"], "2026-12-01T00:00:00Z")):
            refused("stale dispatch")
        for state in ("success", "failure"):
            self.records[1]["state"] = state
            refused("no failure to confirm")
        self.records[1]["state"] = "error"
        self.registry.side_effect = host.Unavailable("unreachable")
        refused("unreachable")
        self.restore()
        self.visible = True
        refused("use Finalize")
        self.assertEqual(len(self.statuses), written)
        self.counts(1, 2, 0)

    def test_publication_after_confirmed_failure_can_be_finalized(self):
        self.later()
        self.outcome = "uncertain"
        self.prepare_upload()
        with self.assertRaises(RuntimeError):
            r.workflow("observe")
        self.retry("confirm-failure", 2)
        self.visible = True
        with self.assertRaisesRegex(RuntimeError, "registry conflicts"):
            self.retry("retry-publish", 2)
        self.configure(NEXT, "finalize")
        r.workflow("verify")
        self.assertEqual(self.outputs["route"], "finalize")
        r.workflow("finalize")
        r.workflow("announce")
        self.assertEqual(self.records[1]["state"], "success")
        self.counts(1, 2, 1)

    def authorize_first_retry(self):
        self.outcome = "rejected"
        with self.assertRaises(RuntimeError):
            self.manual()
        self.retry("retry-publish", 1)
        self.uploads = 0

    def test_concurrent_helpers_consume_one_retry(self):
        """Run a whole rival helper at each point around the first one's claim."""
        real_claim, real_api = host.claim, self.api
        for point in ("before post", "both posted", "after claim"):
            for outcome in ("acknowledged", "rejected", "uncertain"):
                with self.subTest(point=point, outcome=outcome):
                    self.records.clear()
                    self.statuses.clear()
                    self.visible = False
                    self.configure(FIRST, "verify")
                    self.authorize_first_retry()
                    self.outcome = outcome
                    started = []

                    def compete():
                        if started:
                            return
                        started.append(True)
                        try:
                            if point == "both posted":
                                # This rival read `pending` before the first helper posted.
                                real_claim(FIRST, self.records[1])
                                self.send()
                            else:
                                self.manual("2")
                        except RuntimeError:
                            pass

                    def api(path, body=None, **kwargs):
                        if point == "before post" and body and body.get("state") == "in_progress":
                            compete()
                        if point == "both posted" and "/statuses?" in path:
                            compete()
                        return real_api(path, body, **kwargs)

                    def claim(*args):
                        real_claim(*args)
                        if point == "after claim":
                            compete()

                    with (patch.object(host, "api", side_effect=api),
                          patch.object(host, "claim", side_effect=claim)):
                        try:
                            self.manual("2")
                        except RuntimeError:
                            pass
                    self.assertTrue(started)
                    # A tie stops both. It never admits both.
                    self.assertEqual(self.uploads, 0 if point == "both posted" else 1)

    def test_losing_a_claim_writes_nothing_more(self):
        self.authorize_first_retry()
        real_api = self.api

        def api(path, body=None, **kwargs):
            result = real_api(path, body, **kwargs)
            if body and body.get("state") == "in_progress" and not self.uploads:
                # The rival posted first and is uploading.
                self.statuses.insert(-1, dict(result, id=99))
                self.uploads = 1
            return result

        with patch.object(host, "api", side_effect=api):
            with self.assertRaisesRegex(RuntimeError, "could not exclusively claim deployment 2"):
                self.manual("2")
        self.assertEqual([s["state"] for s in self.statuses[-2:]], ["in_progress"]*2)
        self.counts(1, 2, 0)

    def test_concurrent_first_helpers_upload_once(self):
        real_record, real_claim = host.record, host.claim
        for point in ("record", "claim"):
            with self.subTest(point=point):
                self.records.clear()
                self.statuses.clear()
                self.visible = False
                self.uploads = 0
                started = []

                def compete():
                    if not started:
                        started.append(True)
                        try:
                            self.manual()
                        except RuntimeError:
                            pass

                def record(*args):
                    if point == "record":
                        compete()
                    return real_record(*args)

                def claim(*args):
                    if point == "claim":
                        compete()
                    return real_claim(*args)

                with (patch.object(host, "record", side_effect=record),
                      patch.object(host, "claim", side_effect=claim)):
                    try:
                        self.manual()
                    except RuntimeError:
                        pass
                self.assertTrue(started)
                self.assertEqual(self.uploads, 1)

    def test_stale_dispatch_cannot_retry(self):
        self.later()
        self.outcome = "rejected"
        with self.assertRaises(RuntimeError):
            self.prepare_upload()
            r.workflow("observe")
        with patch.object(host, "current", side_effect=lambda d, **kw: (
                d["state"], "2026-12-01T00:00:00Z")):
            with self.assertRaisesRegex(RuntimeError, "stale dispatch"):
                r.route(NEXT, "retry-publish", confirmation="rust-spacing@0.1.1",
                        retry_of="2", run_id="21")
        self.counts(1, 2, 0)

    def test_only_main_dispatch_can_prepare(self):
        for event, ref in [("push", "main"), ("pull_request", "main"),
                           ("workflow_dispatch", "other")]:
            os.environ.update(GITHUB_EVENT_NAME=event, GITHUB_REF=f"refs/heads/{ref}")
            with self.assertRaisesRegex(RuntimeError, "dispatch on"):
                r.workflow("prepare")
        self.counts(0, 0, 0)

    def test_smoke_failure_cannot_create_release(self):
        self.manual()
        self.smoke.side_effect = RuntimeError("smoke failed")
        with self.assertRaisesRegex(RuntimeError, "smoke failed"):
            r.finalize(FIRST)
        self.counts(1, 1, 0)


class Evidence(unittest.TestCase):
    def test_stable_annotated_and_lightweight_tags(self):
        tag = FIRST["tag"]
        ref = "refs/tags/" + tag
        sha = FIRST["commit"]
        for lines in [f"{sha}\t{ref}", f"{'d'*40}\t{ref}\n{sha}\t{ref}^{{}}"]:
            with patch.object(host, "output", return_value=lines):
                self.assertEqual(host.remote_commit(tag), sha)
        for bad in ["v01.0.0", "v1.2.0-beta", "1.2.0", "v1.2", "v1.2.3+4"]:
            with self.assertRaisesRegex(RuntimeError, "expected a stable"):
                r.candidate(bad)

    def test_unmerged_tag_version_mismatch_and_ci_block_before_packaging(self):
        sha = FIRST["commit"]
        with (patch.object(host, "remote_commit", return_value=sha),
              patch.object(subprocess, "run") as git, patch.object(host, "api") as api,
              patch.object(r, "output", return_value=sha),
              patch.object(r, "metadata", return_value=("rust-spacing", "0.1.1", None)),
              patch.object(r, "package") as package, patch.object(host, "record") as record):
            git.side_effect = subprocess.CalledProcessError(1, "merge-base")
            with self.assertRaises(subprocess.CalledProcessError):
                r.candidate(FIRST["tag"], local=True)
            git.side_effect = None

            run = dict(head_sha=sha, head_branch="main", event="push", conclusion="success", id=8)
            for runs in [
                [],
                [dict(run, conclusion="failure")],
                [dict(run, head_sha="b"*40)],
                [dict(run, head_branch="other")],
                [dict(run, event="pull_request")],
            ]:
                api.return_value = dict(workflow_runs=runs)
                with self.subTest(runs=runs), self.assertRaisesRegex(RuntimeError, "main push CI"):
                    r.candidate(FIRST["tag"], local=True)

            linux = dict(name="check (ubuntu-latest)", conclusion="success")
            for jobs in [
                [],
                [dict(linux, name="unrelated")],
                [linux, linux],
                [dict(linux, conclusion="failure")],
                [dict(linux, conclusion="cancelled")],
                [dict(linux, conclusion="skipped")],
                [dict(linux, conclusion=None)],
            ]:
                api.side_effect = [dict(workflow_runs=[run]), dict(jobs=jobs)]
                with self.subTest(jobs=jobs), self.assertRaisesRegex(RuntimeError, "ubuntu-latest"):
                    r.candidate(FIRST["tag"], local=True)

            # A green Linux job alone lets the candidate reach version validation.
            api.side_effect = [dict(workflow_runs=[run]), dict(jobs=[linux])]
            with self.assertRaisesRegex(RuntimeError, "Cargo version"):
                r.candidate(FIRST["tag"], local=True)
            package.assert_not_called()
            record.assert_not_called()

    def test_archive_checksum_source_and_yank(self):
        stream = io.BytesIO()
        data = json.dumps(dict(git={"sha1": FIRST["commit"]}, path_in_vcs="")).encode()
        with tarfile.open(fileobj=stream, mode="w:gz") as archive:
            info = tarfile.TarInfo("rust-spacing-0.1.0/.cargo_vcs_info.json")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        blob = stream.getvalue()
        c = dict(FIRST, checksum=hashlib.sha256(blob).hexdigest())
        version = dict(crate=c["crate"], num=c["version"], yanked=False, checksum=c["checksum"])
        with (patch.object(host, "lookup", return_value=[version]),
              patch.object(host, "fetch", return_value=(b"200", blob)) as download):
            self.assertEqual(host.registry(c), "verified")
            with self.assertRaisesRegex(RuntimeError, "source"):
                host.registry(dict(c, commit="0"*40))
            with self.assertRaisesRegex(RuntimeError, "unexpected"):
                host.registry(FIRST)
            download.return_value = (b"200", blob + b"!")
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                host.registry(c)
            version["yanked"] = True
            with self.assertRaisesRegex(RuntimeError, "yanked"):
                host.registry(c)

    def test_failed_registry_lookup_is_not_absence(self):
        for response in [(b"404", b"{}"), (b"500", b"error"), (b"200", b"[]")]:
            with patch.object(host, "fetch", return_value=response):
                with self.assertRaises(host.Unavailable):
                    host.registry(FIRST)

    def test_cargo_outcomes(self):
        rejected = "  the remote server responded with an error (status 403 Forbidden): denied"
        for code, text, expected in [
            (0, "warning: timed out waiting for index", "acknowledged"),
            (101, "  Uploaded rust-spacing v0.1.1\n" + rejected, "acknowledged"),
            (101, rejected, "rejected"),
            (101, "connection lost", "uncertain"),
            (101, "already exists on crates.io", "uncertain"),
        ]:
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], code, stderr=text)) as cargo:
                self.assertEqual(upload.upload(), expected)
                self.assertEqual(cargo.call_count, 1)
                self.assertEqual(cargo.call_args.args[0],
                                 ["cargo", "publish", "--locked", "--registry", "crates-io"])
