# Releasing rust-spacing

Only Tim publishes. A tag alone does nothing. Run **Actions → Release → Run
workflow** on `main` with an existing stable tag. The default operation,
`verify`, makes no external writes. Never put credentials in inputs, source,
deployment metadata, summaries or logs.

## One-time setup and first publication

1. Merge the reviewed PR. Wait for push CI on the exact `main` commit to
   pass, including the Linux job `check (ubuntu-latest)`. A PR merge simulation
   does not qualify. If CI was cancelled, rerun the original push workflow.
2. Create the `crates-io` GitHub environment. Limit deployments to the `main`
   branch. Set Tim as required reviewer, allow self-review for this single
   maintainer and disable administrator bypass. Use built-in reviewers.
   [GitHub keeps this approval](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/control-deployments#using-environments-without-deployments)
   with `deployment: false`. The release helper creates the one deployment for
   each actual attempt. Preserve these records.
3. Confirm your crates.io account, verified email and name availability.
   Create and push `v0.1.0` at the reviewed SHA. Dispatch `verify` for it.
   Check the preview and copy the successful run ID, full commit and archive
   SHA-256 from the run URL and summary.
4. Use a clean clone with Git, rustup, Python 3.12+, curl and authenticated
   GitHub CLI with deployment access. Authenticate Cargo locally using
   [Cargo's login mechanism](https://doc.rust-lang.org/cargo/commands/cargo-login.html).
   From the repository root, set `VERIFY_ID`, `COMMIT` and `CHECKSUM` to
   the three reviewed values. **The last command publishes to crates.io.**
   Run it once, from one terminal.

   ```sh
   git fetch origin main --tags
   git switch --detach v0.1.0
   python3 -B scripts/release.py manual v0.1.0 "$VERIFY_ID" "$COMMIT" "$CHECKSUM"
   ```

   The helper repeats the locked dry run, tests the archive, checks the
   version, commit and checksum, and records a `manual` deployment tied to
   the Verify run. Only after confirming the deployment and rechecking
   crates.io does it call `cargo publish --locked --registry crates-io`.
   Do not run a second publish command. If it stops, follow
   [Recovering a partial release](#recovering-a-partial-release).
5. Once the crate exists, configure [Trusted Publishing](https://crates.io/docs/trusted-publishing)
   on crates.io for repository `ziflex/rust-spacing`, workflow `release.yml`
   and environment `crates-io`. No stored registry token is needed in Actions.
6. Dispatch `finalize` for `v0.1.0`. It verifies the registry archive against
   the tag and the recorded checksum, reconciles the same deployment, installs
   the exact version and tests the CLI outside the checkout. It creates the
   GitHub Release only after that test passes. It cannot upload a crate.

## Subsequent versions

Update Cargo.toml and Cargo.lock together. Add `releases/<version>.md`
with the changes. The workflow adds the installation command and crate link.
Merge after review, wait for green push CI, tag that commit and run `verify`.
Then dispatch `publish` and approve the exact commit and package. A matching
publication goes straight to finalization.

## Recovering a partial release

Consult the run summary and the current `crates-io` deployment for the exact
crate, version, commit and package checksum. The registry determines what
was published. An Actions failure alone cannot tell you whether Cargo uploaded.

| Observation | Next step |
| --- | --- |
| Matching version, missing GitHub Release or failed install | Dispatch `finalize`. An equivalent release is left alone. |
| Cargo timed out and the version is absent | The helper polls with exponential backoff for at most five minutes. A match resumes finalization. If still absent, investigate with crates.io. |
| Cargo acknowledged the upload, but the version is not visible | Stop uploads. Reconcile with crates.io and run `finalize` once the version appears. `retry-publish` and `confirm-failure` refuse this deployment. There is deliberately no override. |
| Registry unavailable, missing evidence, or an unacknowledged deployment still `pending`, `in_progress`, `error` or without a status | Stop uploads. Resolve uncertainty with crates.io. Run `finalize` once the matching version appears. If the evidence shows that nothing was published, use `confirm-failure` as described below. Never infer rejection from elapsed time. |
| Stopped before Cargo started, or a definite rejection, recorded as `failure` | Investigate and correct the cause. Only then dispatch `retry-publish` with the tag, exact confirmation such as `rust-spacing@0.1.1` and the rejected deployment ID in `retry_of`. Approve the new attempt. |
| Moved tag, yanked version, name, checksum, source or release conflict | Stop and investigate the mismatch. Never overwrite, yank, retag or silently bump a version. |

### Confirming that nothing was published

The helper records `failure` itself when a check stops it before Cargo starts,
or when crates.io definitively rejects the upload. An upload that Cargo
acknowledged can only be finalized. If a terminal or run summary shows an
acknowledgement that GitHub failed to record, do not use `confirm-failure`.
Any other interrupted attempt stays blocked until you establish what happened:

1. Make sure no manual helper or Release run is still working on the attempt.
   Actions cannot see a helper running on your machine.
2. Establish that crates.io did not accept the version. The run summary or
   terminal may show that Cargo never started. After an uncertain upload, get
   confirmation from crates.io. Absence after a delay is not enough.
3. Dispatch `confirm-failure` with the tag, the exact `crate@version` in
   `confirmation` and the latest deployment ID in `retry_of`, then approve it.
   It refuses if the registry is unavailable or already has the version, or
   if the deployment records an acknowledged upload.

This only changes the deployment to `failure` and records the run ID. It cannot
upload. A new attempt still needs its own `retry-publish` dispatch and approval.
If the matching version appears later after all, dispatch `finalize`.

### Retrying

A retry links to its failed predecessor. It requires the identical commit and
package bytes. Re-running jobs cannot authorize an upload. If the **first**
manual attempt was recorded as `failure`, the approved retry only records
a pending deployment. Repeat the manual helper command with that new pending
deployment ID as a fifth argument after `"$CHECKSUM"`. Keep the original
Verify values. This is the only local retry path.

Each deployment authorizes one upload. Before starting Cargo, a helper adds
`in_progress` to the deployment and continues only if that is the sole status
after `pending`. Concurrent helpers therefore cannot both use one deployment.
If they collide exactly, both stop and the deployment needs `confirm-failure`.

Still use one terminal. Two helpers started together for the **first** manual
publication can each create a deployment. At most one uploads, but the
unlinked second record then stops every later step with `incomplete retry
history`. Investigate, and remove only the later record, and only if it never
reached `in_progress`. GitHub requires marking it `inactive` before deletion.

To exercise the recovery cases without any external writes, run
`python3 -B -m unittest discover -s scripts -v`. To test the actual package
from a clean commit, run `python3 -B scripts/package_check.py`.
