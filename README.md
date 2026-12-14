# MTV Releng Tooling

Automation tooling for MTV (Migration Toolkit for Virtualization) release engineering.
Handles automatic IIB builds, FBC catalog management, Konflux/Jenkins orchestration, and Slack notifications.

---

## Repository layout

```
mtv_pipelines/          # Main Python package
  main.py               # CLI entry point (pipeline subcommands)
  utils.py              # Shared helpers (temp dirs, Jira key extraction, …)
  auth/                 # Environment-backed credential helpers
  config/               # config.yaml + accessor functions
  core/                 # Async pipeline runner, task graph, DB persistence
  models/               # Domain models (Bundle, Component, IIB, FBCRepo, …)
  pipelines/            # One module per CLI subcommand
  tasks/                # Reusable async/sync units of work
  wrappers/             # Thin wrappers around external tools (Slack, Git, gh, Skopeo, Jenkins)
  templates/            # Slack Block Kit JSON snippets

scripts/                # Shell scripts (legacy / complementary automation)
templates/              # Top-level JSON templates used by shell scripts
Containerfile           # Python 3.14 image with Poetry, skopeo, gh
Makefile                # install / build / shell / run targets
pyproject.toml          # Poetry project + dependencies
```

---

## Running the tooling

### Prerequisites

| Requirement | Notes |
|-------------|-------|
| Python 3.14 | Managed via Poetry |
| `skopeo` | For pulling/copying container images |
| `gh` CLI | GitHub CLI for PR management |
| Registry access | [registry.redhat.io](https://access.redhat.com/terms-based-registry/) token |

**Install dependencies:**
```bash
make install   # runs poetry install
```

**Run a pipeline:**
```bash
# The pipeline name is the first token of ARGS (there is no PIPELINE variable):
make run ARGS="<pipeline_name> [options]"
# e.g. make run ARGS="branching 5.0.0 --ocp-versions v4.22-v5.0"
# or directly (outside the container):
poetry run python mtv_pipelines/main.py <pipeline_name> [options]
```

**Run inside the container:**
```bash
make build      # build container image
make shell      # open a shell inside the container
make run        # run the container
```

### Required environment variables

| Variable | Purpose |
|----------|---------|
| `SLACK_AUTH_TOKEN` | Slack Bot token |
| `GH_TOKEN` | GitHub personal access token (push + PRs to kubev2v repos) |
| `GITLAB_TOKEN` / `GITLAB_USER` | GitLab token (`write_repository` + `api`) and optional user for `btrfs_sync` (mtv/forklift) `konflux_stream` (konflux-release-data), and `onboard_component` (pyxis-repo-configs, konflux-release-data) |
| `KONFLUX_SERVICE_TOKEN` | `oc login` token for the service cluster (rh-mtv-1); used by `bundle_sync` to read releases/snapshots |
| `KONFLUX_BTRFS_TOKEN` | `oc login` token for the btrfs cluster (rh-mtv-btrfs) |
| `JENKINS_USER` | Jenkins username |
| `JENKINS_TOKEN` | Jenkins API token |
| `REGISTRY_PROD_USER` / `REGISTRY_PROD_TOKEN` | Production registry credentials |
| `REGISTRY_STAGE_USER` / `REGISTRY_STAGE_TOKEN` | Stage registry credentials |
| `STORAGE_OFFLOAD_CLUSTER_EDGE112` | Kubeadmin password for ocp-edge112; required when MTV 2.11 storage offload is enabled |
| `STORAGE_OFFLOAD_CLUSTER_EDGE113` | Kubeadmin password for ocp-edge113; required when MTV 2.12 storage offload is enabled |
| `ROOTCOZ` | Rootcoz Bearer token for the Jenkins analyzer API |
| `JIRA_EMAIL` / `JIRA_API_TOKEN` | Jira Cloud REST credentials for `cve_triage` (Browse + Add Comments + Edit on MTV security issues) |

---

## Pipelines

Each pipeline is a subcommand of `main.py`. Run `python mtv_pipelines/main.py <pipeline> --help` for available flags.

### `automatic_iib`
The main end-to-end automation pipeline:

1. Login to Skopeo registries
2. Fetch latest stage bundles for each tracked MTV version
3. Prepare and process FBC repos (OPM, catalog files)
4. Open/update GitHub PRs for each FBC change
5. Wait for Konflux PR checks to pass
6. Extract component commits from previous and current IIB
7. Compute per-repo commit diffs with Jira key extraction
8. Send a Slack build summary (OCP URLs, Jira issues, per-repo changes, Konflux info). If Slack rejects a build's message, the error is logged and that build gets no CI thread; the run continues
9. Trigger Jenkins jobs (release gate, non-gate, optional storage offload / UI tests)
10. Wait for Jenkins jobs and post each build's CI status to its Slack thread

**Key flags:** `--process-version`, `--process-bundle`, `--skip-jenkins`, `--skip-slack`

After Konflux FBC checks pass, `automatic_iib` also upserts `/app/data/latest_iib.json` (host `./data/latest_iib.json`) for versions listed under the `tier1_jobs` / `hyperv_gate_jobs` / `vddk_gate_jobs` maps in `config.yaml`. Saturday `trigger_weekly_gates` reads that pointer. Konflux is not the scheduler.

### `trigger_weekly_gates`
Weekly (Saturday) pipeline: trigger the weekly gate Jenkins jobs (tier1, and for MTV 5.0+ the Hyper-V and VDDK gates) against the latest IIB recorded by `automatic_iib`.

1. Read `data/latest_iib.json` (missing file → nothing to do until the first successful weekday IIB)
2. For each `tier1_jobs` entry (today: MTV 2.12 on OCP 4.22, MTV 5.0 on OCP 5.0, MTV 5.1 on OCP 5.1), rewrite the IIB OCP infix and trigger `mtv-{xy}-ocp-{ocp}-test-tier1` unless `last_tier1_iib` already equals that IIB
3. For each `hyperv_gate_jobs` entry (MTV 5.0 and newer only), trigger `mtv-{xy}-ocp-{ocp}-test-hyperv-gate` unless `last_hyperv_iib` already equals that IIB — deduped independently of tier1, so a gate that hasn't run an IIB yet still triggers it even if the other gate already has
4. For each `vddk_gate_jobs` entry (MTV 5.0 and newer only), trigger `mtv-{xy}-ocp-{ocp}-test-vddk-gate` — the release gate's vSphere runners with `--explicit-vddk-image` — unless `last_vddk_iib` already equals that IIB (deduped like the other gates)
5. After Jenkins accepts a job, set its `last_*_iib` so the same IIB is not tested again by that gate
6. Post a Slack parent thread per version on the same slackMTV bot / `slack_builds_channel` as weekday builds (not the IIB changelog), then job links
7. Wait for Jenkins, run the analyzer (best-effort), post CI pass/fail in the same thread

All gates for the same OCP version share one cluster (e.g. MTV 5.0 tier1, Hyper-V gate and VDDK gate all run on the OCP 5.0 cluster); the Jenkins cluster lock serializes them.

The container stays up until Jenkins finishes, like `automatic_iib`. This is not a Konflux timer; run it from the same releng host and `./data/` volume as weekday IIB automation:

```bash
make run ARGS="trigger_weekly_gates"
```

Host crontab example (ops, not stored in this repo):

```cron
0 8 * * 6 cd /path/to/mtv-releng && make run ARGS="trigger_weekly_gates"
```

Pointer file shape (one key per MTV x.y):

```json
{
  "2.12": {
    "mtv_version": "2.12.6",
    "iib": "forklift-fbc-prod-v50:on-pr-abc123",
    "recorded_at": "2026-09-17T14:02:00Z",
    "last_tier1_iib": null
  },
  "5.0": {
    "mtv_version": "5.0.0",
    "iib": "forklift-fbc-prod-v50:on-pr-abc123",
    "recorded_at": "2026-09-17T14:02:00Z",
    "last_tier1_iib": null,
    "last_hyperv_iib": null
  }
}
```

**Key flags:** `--skip-slack`, `--dry-run`

**Env:** same as `automatic_iib` (`JENKINS_USER`, `JENKINS_TOKEN`, `SLACK_AUTH_TOKEN`, `ROOTCOZ`)

### `handle_pr`
Processes an IIB from an FBC PR (PR-driven flow, mirrors `automatic_iib`).

**Key flags:** `--mtv`, `--ocps`

### `extract_iib_info`
Extracts component commit SHAs for a given IIB image.

**Key flags:** `--iib`, `--mtv`

### `extract_diff`
Computes the commit diff between two IIBs.

**Key flags:** `--new_iib`, `--old_iib`, `--old_version`, `--new_version`

### `create_fbc_release`
Creates a release branch in the FBC repo and opens a PR. Each catalog it renders gets its `defaultChannel` set to the newest Y stream channel it contains (`release-vX.Y`, compared numerically, so `release-v5.0` beats `release-v2.12`).

**Key flags:** `--process-bundle`

### `analyze_jenkins`
Waits for Jenkins job URLs to finish, analyzes failures, and optionally posts to a Slack thread.

**Key flags:** `--ts`

### `btrfs_sync`
Mirrors a public forklift branch into the internal GitLab repository (rebases onto the internal mirror and origin, then force-pushes). Uses shallow, targeted fetches; when a rebase conflicts under a shallow fetch (the depth window can hide the merge-base after a sync gap, replaying commits the other side already has), both sides are refetched in full and the rebase retried once before giving up. Python port of `scripts/btrfs_sync.sh`.

**Key flags:** `--branch` (required), `--dry-run`, `--fetch-depth` (overrides `btrfs_sync.fetch_depth` without an image rebuild; `0` fetches the full history)

### `bundle_sync`
Updates `Containerfile-downstream` ARG `*_IMAGE` SHA references from the latest stage snapshot and opens (or rebases and updates an existing) PR against the target branch. Pulls the virt-v2v-int SHA from the internal quay tenant. Python port of `scripts/bundle_sync.sh`. **Dry-run by default** — pass `--apply` to push.

**Key flags:** `version` (positional, required), `--target-branch`, `--apply`

### `branching`
Branches the MTV operator repos (forklift, console-plugin, must-gather, go-nfc) for a release. For each origin it creates the `release-X.Y` branch from main and opens a `CF-<version>` code-freeze PR into it that regenerates `build/release.conf` and retargets the `.tekton` pipelines from dev-preview to the release stream (and, for forklift, bumps `images.conf`). Python port of the MTV-repo half of `scripts/branching.sh` (uses the bot's direct push + PR model instead of personal forks). **Dry-run by default** — pass `--apply`.

In parallel it opens an `idms-<X-Y>` PR on mtv-fbc that adds the new stream's quay mirror next to every dev-preview mirror in `.tekton/images-mirror-set.yaml` (including the `-int` btrfs lines), so FBC builds can resolve the stream's images. It doesn't check that the quay repos exist yet: `konflux_stream` creates the stream from `dev-preview.yaml`, so every dev-preview component gets one. A failure here is reported as skipped and doesn't affect the branching.

**Key flags:** `version` (positional, required), `--origin` (repeatable), `--release`, `--channel`, `--default-channel`, `--registry`, `--ocp-versions`, `--skip-fbc-idms`, `--apply`

### `konflux_stream`
Adds a release stream to the Konflux releng repo (`konflux-release-data`): renders the prod tenant's `operator/streams/<version>.yaml` from `dev-preview.yaml` and registers it in `kustomization.yaml`, appends the btrfs tenant `ProjectDevelopmentStream`, retargets both tenants' `ReleasePlanAdmission`s, runs `build-single.sh` (optionally `tox`), pushes `mtv_add_stream`, and opens the MR via the GitLab API (falls back to logging manual instructions if the token lacks `api` scope). Python port of the Konflux half of `scripts/branching.sh` (post-#53 model). **Dry-run by default** — pass `--apply`.

**Key flags:** `version` (positional, required), `--registry`, `--run-tox`, `--apply`

### `onboard_component`
Onboards a new forklift image across every repo in one run (the MTV-5292 template). It reads `build/<component>/Containerfile-downstream` on forklift `main` for the downstream name (`name` label), RHEL major, description and the runtime stage's RPMs, then opens one PR/MR per target. Each new entry is cloned from a reference component (`onboard_component.reference_*` in config, `openstack-populator`), so contacts, nudges and layout match what's in the file today.

| Target | Repo | Change |
|---|---|---|
| `pyxis` | releng/pyxis-repo-configs (MR) | GA + candidate delivery repos (the old Comet step); the GA repo is attached to the product listing once it exists in Pyxis |
| `konflux` | releng/konflux-release-data (MR) | Component + ImageRepository per stream (without `configure-pac-no-mr`, so Konflux opens the PaC `.tekton` PR), stage/prod RPA mappings, `build-single.sh` |
| `forklift` | kubev2v/forklift (one PR per stream branch) | `.konflux/<cmp>/rpms.in.yaml`, bundle `ARG` with a zero digest (the first build's nudge replaces it), `images.conf`; the PR body asks `scripts/rpm_refresh_prs.sh` for the lockfile |
| `releng` | kubev2v/mtv-releng | `cmp_mappings` and the component lists in `scripts/` |
| `fbc` | kubev2v/mtv-fbc | IDMS mirrors for the new image, plus missing mirrors of existing images for the requested streams (only where the quay repo exists) |

Re-runs are safe: entries already present are left alone, and a target with an open PR/MR is skipped. A failing target is reported as skipped without stopping the others. `.tekton` files are not generated.

```bash
make run ARGS="onboard_component --component nutanix-nfs-populator --streams dev-preview 5-0"          # dry run, logs every diff
make run ARGS="onboard_component --component nutanix-nfs-populator --streams dev-preview 5-0 --apply"
```

After `--apply`:
1. On the host, run `scripts/rpm_refresh_prs.sh` to push `rpms.lock.yaml` to the forklift PRs.
2. Get releng to merge the pyxis and konflux-release-data MRs. Once the pyxis MR merges, re-run the same command to attach the product listing.
3. Merge the forklift PRs. Konflux then opens a PaC `.tekton` PR per stream. Keep its generated task bundles, and in both the pull-request and push files add what every forklift component sets:
   - CEL trigger on `.tekton/<cmp>-<stream>-*.yaml`, `.konflux/<cmp>/rpms.lock.yaml`, `build/<cmp>/Containerfile-downstream` and `cmd/<cmp>/***`, plus any `pkg/` directories the image builds from
   - `hermetic` default `"true"`
   - params `build-source-image: "true"`, `prefetch-input: '[{"type": "rpm", "path": ".konflux/<cmp>"}]'`, `build-args-file: build/release.conf` and `build-args: REVISION={{revision}}`
   - on the `prefetch-dependencies` task: `dev-package-managers: "true"` and `ACTIVATION_KEY: activation-key-rhel<N>`, matching the image's RHEL

   Retitle the PR to `chore(konflux): …` so `validate-pr-title` passes, then trigger the first build.
4. Before the new repo's first stage and prod release, drop `{{ labels.version }}-{{ incrementer }}` from the RPAs the konflux target flags in its notes. `apply-mapping` resolves `{{ incrementer }}` with `skopeo list-tags`, and `registry(.stage).redhat.io` answers `unauthorized` (not "repository not found") for a repo that was never pushed. The task treats that as fatal, so the release fails for every component in the RPA, not just the new one. Per-component tags can't override it, because they're added on top of the defaults.
5. QE evidence, then regenerate the FBC.

The run's last task logs every PR/MR URL and these steps.

**Key flags:** `--component` (required), `--streams` (required; `dev-preview` and/or `X-Y`), `--targets`, `--apply`

**Env:** `GH_TOKEN`, `GITLAB_TOKEN`

### `pyxis_listing_sync`
Attaches every published `migration-toolkit-virtualization/*` repo to the MTV product listing in releng/pyxis-repo-configs, as one MR (branch `mtv-listing-sync`). It's a catch-up for repos `onboard_component` couldn't attach because they weren't in Pyxis yet, or that were onboarded before it existed. Published repos come from the public Pyxis API. Repos defined in `products/mtv/mtv-all-repos.yaml` but not in Pyxis yet are logged; they need a first release, then a re-run. Candidate repos are never listed. Re-runs are safe, and an open MR from the branch is skipped.

```bash
make run ARGS="pyxis_listing_sync"          # dry run, logs the diff
make run ARGS="pyxis_listing_sync --apply"
```

**Env:** `GITLAB_TOKEN`

### `dep_bump`
Mass dependency and base image update for one release branch, as one PR per repo (forklift and forklift-must-gather; the console plugin is left to MintMaker). It automates what kubev2v/forklift #8571/#8572 (base image refresh, patch bumps) and #8853/#8854 (Go CVE fixes) did by hand.

1. **Base images.** For every `registry.redhat.io` `FROM` in the downstream Containerfiles (forklift `build/**/Containerfile-downstream*` except the operator bundle; must-gather `build/Dockerfile-downstream`), it picks the newest build of the *same major*, so out-of-support minors move forward: newest Go for go-toolset (`1.25.9-…` → `1.26.10-…`), newest RHEL minor for ubi (`9.6-…` → `9.8-…`). A tag keeps its number of version parts, so `1.25.9-…` never lands on a floating `1.26-…` or a RHEL-versioned `9.8-…` go-toolset tag. `ose-*` images follow the release's supported OpenShift range — `OCP_VERSIONS` in forklift's `build/release.conf` for the branch (`release_conf_url`; must-gather's release.conf has none, so forklift's applies to both). An image whose stream is inside or above the range stays on it; one below it (release-2.12's `v4.18.0-…` with `OCP_VERSIONS=v4.20-v4.22`) moves to the lowest supported stream it's published for, listed as `OpenShift v4.18 -> v4.20` in the PR. If nothing in the range is published yet (main's `v4.23-v5.1`), it moves to the newest stream below the range (must-gather main: `v4.16` → `v4.22`). Images never move down or above the range, and stay put if release.conf can't be read. Digest pins such as must-gather's `ose-cli-rhel9@sha256:…` stay digest pins, moved to the newest manifest list of the target stream. A newer minor is only taken once its first build is `settle_days` (30) old — the tag's epoch suffix — so a just-released `ubi9:9.9` or `go-toolset:1.27.3` waits for its early respins; within the current minor the newest build is always taken. A go-toolset whose Go release (the image's `version` label, which RHEL-versioned tags don't name) moves to a newer minor is only taken if every configured Go module builds with that exact Go (`GOTOOLCHAIN=go1.26.10`, checked on the committed modules); otherwise the next older tag minor is tried and the failure is listed under what was left out. Minor jumps are listed as `newest minor` in the PR. RHEL major jumps are never made.
2. **Go modules** (forklift root, `cmd/kubectl-mtv`, the vsphere populator, `.konflux/validation`). Security fixes come first: `govulncheck -scan module` (for `.konflux/validation`, which only pins OPA, the built OPA binary is scanned instead). Each target is taken to the newest patch release of its fixed minor, which also picks up fixes the Go vulnerability database doesn't list (e.g. mongo-driver 1.17.10 for CVE-2026-88031). When one target needs a newer version of another, `go get` says so and that target is raised. Patch bumps of direct dependencies are then listed against the post-security state. A bump is kept only if:
   - it doesn't move a guarded module (`cascade_guard`: k8s, kubevirt, govmomi, ...) by a minor version, or anything by a major version;
   - it doesn't raise the module's `go` directive beyond what the builders run: allowed when every go-toolset `FROM` in the repo, after the base image step, ships at least that Go (its `version` label), or when all of the module's configured builders are free of RPM lockfiles (validation, kubectl-mtv), which then move to a go-toolset that supports the new directive. Only security fixes may raise it: patch bumps are capped at the go line the security fixes settled on, since a routine patch can drag in a newer go line and a pile of minor bumps (gin-contrib/cors 1.7.11 wants go 1.26.10 and gin 1.12). The `toolchain` line is kept unless it falls below the new directive;
   - the module still builds (`go build` with `-mod=vendor`, as Konflux does).

   If the combined set fails, the bumps are retried one at a time and only the passing ones are kept. Root changes are re-vendored into the modules that `replace` forklift with `../../`. A module with a pre-existing problem is skipped with one note instead of a rejection per bump: its baseline build fails, it isn't tidy-clean (`go mod tidy` alone moves guarded modules), or re-running `go mod tidy`/`go mod vendor` alone breaks its build (stale `vendor/`). `.konflux/validation` is never tidied (it has no imports, so tidy would drop every requirement); its `go.sum` is filled by building OPA, then checked with a read-only build as Konflux does. Everything left out is listed in the PR with the reason.
3. **Jira tickets.** The bumps are matched to open MTV `Vulnerability` tickets on the branch's stream: security bumps through their govulncheck CVE ids against the tickets' `CVE-` labels, and base image bumps through tickets the `cve_triage` pipeline labelled `BASE_BUMP_NEEDED` (its comment names the base image), matched by repository. The PR body gets a "Jira tickets" table and a `Resolves: MTV-…` line per ticket — only ticket keys and public advisory ids, since the PR is public while the trackers are not. This step is read-only, needs `JIRA_EMAIL`/`JIRA_API_TOKEN` (without them it logs a warning and continues), and can be turned off with `--skip-jira`.
4. **PR.** Tables of image and Go changes, what was left out and why, and the RPM-locked components whose base changed, with the exact `scripts/rpm_lockfile_refresh.sh` command. The body is also written to `dep_bump.report_dir` (`data/dep_bump/<repo>-<branch>.md`), so dry runs can be reviewed. RPM lockfiles, `.tekton` digests, bundle `ARG *_IMAGE` nudges and `release.conf` are not touched.

**Dry-run by default** (it still clones and runs the Go tooling, but stops before committing). If an open `dep_bump` PR already exists for the branch, the run is skipped unless `--update-existing` is given; that replaces the PR branch and drops commits added to it by hand, such as RPM lockfile refreshes.

Run it through `make run` (Linux container): the forklift root module links libvirt through cgo, so builds need the image's `libvirt-dev`, and they fail on macOS. Local builds use `-tags=strictfipsruntime` without Red Hat's `strictfipsruntime` Go experiment, so they approximate the Konflux build; Konflux CI on the PR does the real one.

```bash
make run ARGS="dep_bump --branch release-2.12"                 # dry run, both repos
make run ARGS="dep_bump --branch release-2.12 --repo forklift --apply"
```

**RPM lockfiles.** After the PR is open, on an x86_64 VM with podman and skopeo, check out the PR branch and run the command from the PR body:

```bash
REGISTRY_AUTH_USER='11009103|migration-toolkit-virtualization' REGISTRY_AUTH_PASS=... \
  scripts/rpm_lockfile_refresh.sh /path/to/forklift .konflux/forklift-api .konflux/virt-v2v/appliance
```

For each component it reads the `rpms.in.yaml` stage's base image and takes the RHEL version from its `cpe` label. Components sharing a solver image (same RHEL major and minor) are then refreshed together in one `ubiN` container — one RHSM registration and one dependency install per group — following the RPM update guide: register with the `mtv-konflux-rhelN` activation key, disable EUS repos, regenerate `redhat.repo`, then run `rpm-lockfile-prototype`. Registrations are retried and unregistered on exit, and failed components get one retry after a cooldown, since RHSM rate-limits rapid registrations. RHEL 7 and 8 components (e.g. `winlegacyiso`, `ovirt-populator`) use the guide's two-stage flow instead — repo files from a `ubi7`/`ubi8` container, then the solve in `ubi9` with its entitlement ids swapped in — because their system pythons are too old for `rpm-lockfile-prototype`. The script never commits; review `git status` and push to the PR branch.

Two details keep the regenerated locks buildable. `$releasever` in the repo files is pinned to the base image's RHEL minor (e.g. `9.6` for a `ubi9:9.6` base) — dnf inside UBI would otherwise expand it to the rolling current-GA stream and produce a lock from a newer minor than the base image (which breaks stages that run `dnf update`). And a lock that already contains the base image's own packages (detected via `glibc`) is regenerated with `rpm-lockfile-prototype --bare`, keeping the full rootfs closure that some builds need — `copy-appliance`'s bake step installs into an empty installroot. If such a lock was previously regenerated without `--bare` and lost its base packages, restore it from the base branch first (`git checkout <base> -- <component>/rpms.lock.yaml`) so the detection sees its original mode.

**Key flags:** `--branch` (required), `--repo`, `--skip-images`, `--skip-go`, `--skip-jira`, `--apply`, `--update-existing`, `--report-dir`

**Env:** `GH_TOKEN`, `REGISTRY_PROD_USER` / `REGISTRY_PROD_TOKEN`

### `cve_triage`
Weekly triage of open MTV `SecurityTracking` Jira tickets. For each ticket it:

1. Parses the branch (`[mtv-2.11]` → `release-2.11`), CVE and `pscomponent` label
2. Resolves the image digest the branch's operator bundle pins (`cmp_mappings` ARG) and pulls it from the Konflux quay tenant. A component the bundle doesn't ship (e.g. `mtv-must-gather-rhel8`) is `NOT_BUILT`
3. Reads the shipped version of the affected package from the Go buildinfo / Python `dist-info` in the image, or from the branch lockfile for the console plugin. Layers shared with the final `FROM` image mark the package as inherited from the base image
4. Gets vulnerable ranges and import paths from OSV, falling back to the flaw text
5. For packages inherited from an OpenShift base image, looks up OpenShift's OCPBUGS tracker for the same CVE and stream, and scans the newest same-stream assembly of that base (same tag choice as `dep_bump`): a fixed version there means `BASE_BUMP_NEEDED` even before OCPBUGS resolves; a still-vulnerable version is recorded as evidence on `BLOCKED_ON_OCP`
6. Classifies the ticket: `FIXED_IN_BUILD`, `NOT_AFFECTED_VERSION`, `NOT_AFFECTED_CODE_ABSENT`, `NOT_AFFECTED_OCP`, `NOT_BUILT`, `BLOCKED_ON_OCP`, `BASE_BUMP_NEEDED`, `AFFECTED`, `NEEDS_REVIEW` or `SKIPPED` (embargoed)
7. Writes `report-<timestamp>.md` / `.json` to `cve_triage.report_dir` and posts a Slack summary (counts + Jira links only) to `cve_triage.slack_channel`

The triage is deterministic: API lookups, file parsing and a fixed rule order, with no AI involved. The only heuristics are the `package_aliases` title keywords and the flaw-text version regex, used when OSV has no record; when they find nothing the ticket is `NEEDS_REVIEW`. Any failure while scanning a component (registry, network, archive, OCPBUGS lookup) also lands its tickets in `NEEDS_REVIEW` rather than aborting the run or guessing.

```text
 1. COLLECT
    Jira REST: open SecurityTracking tickets (MTV)
      [mtv-2.11] -> release-2.11 | CVE-* label -> CVE | pscomponent -> component
      skip tickets that already carry a triage:* label
      (except triage:blocked-upstream: its blocking condition is
       external and can clear, so those are re-triaged every run)
                                  |
 2. ANALYZE  (once per branch + component; once per CVE)
    OSV: vulnerable ranges + import paths    Operator bundle on the branch:
      (fallback: flaw-text regex,              ARG <cmp>_IMAGE = digest
       title -> package keywords)              bundle ships another image -> NOT_BUILT
                                                     |
                                               Konflux quay image @ digest
                                                 Go binaries   -> buildinfo
                                                 Python        -> dist-info
                                                 console plugin -> branch lockfile
                                                     |
                                               Component Containerfile, final FROM:
                                                 version label  -> OpenShift stream
                                                 layer digests  -> "inherited"
                                                     |
                                               inherited from openshift4/*?
                                                 -> OCPBUGS tracker (CVE + image + stream)
                                  |
 3. CLASSIFY  (first match wins)
    embargoed ....................................... SKIPPED
    bundle ships a different image .................. NOT_BUILT
    package not found / scan failed ................. NEEDS_REVIEW
    shipped version outside the range:
      older than the vulnerable range ............... NOT_AFFECTED_VERSION
      at or above the fix ........................... FIXED_IN_BUILD
    vulnerable paths not linked into the binary ..... NOT_AFFECTED_CODE_ABSENT
    vulnerable copy built by MTV .................... AFFECTED
    vulnerable copy inherited from OpenShift, tracker:
      Not a Bug ..................................... NOT_AFFECTED_OCP
      Done / Errata ................................. BASE_BUMP_NEEDED
      still open .................................... BLOCKED_ON_OCP
      not found ..................................... NEEDS_REVIEW
                                  |
 4. ACT & REPORT
    report-<ts>.md / .json -> ./data/cve_triage (private host volume)
    --apply: evidence comment ([cve-triage:X] marker) + triage:* label
             (never changes the ticket status)
    Slack (private channel only): counts + Jira links
```

The findings describe unfixed vulnerabilities on non-public trackers, so evidence and comment bodies only go to the report file on the host's `./data/` volume, never to logs or Slack. Set `slack_channel` to a private channel; when it's empty no summary is posted.

**Dry-run by default.** With `--apply` it posts the structured assessment comment and a `triage:*` label (`ready-for-assigned`, `ready-to-close`, `blocked-upstream`, `needs-fix`). It never changes a ticket's status; a person verifies the label and transitions or closes the ticket. Tickets that already carry a `triage:*` label are skipped unless listed with `--keys`. A ticket with an existing `[cve-triage:...]` comment is never commented on twice, but still gets its label, so a run that commented and then failed to label is completed by the next one.

Curated `vulnerable_paths` in `config.yaml` take precedence over OSV's import list for the "vulnerable code not present" check; add an entry when OSV lists shared packages that every binary links.

```bash
make run ARGS="cve_triage --keys MTV-6839,MTV-6519"   # dry run, specific tickets
make run ARGS="cve_triage --apply"                    # weekly run
```

Host crontab example (ops, not stored in this repo; Monday 07:00):

```cron
0 7 * * 1 cd /path/to/mtv-releng && make run ARGS="cve_triage --apply"
```

**Key flags:** `--apply`, `--keys`, `--jql`, `--branches`, `--skip-slack`, `--report-dir`

**Env:** `JIRA_EMAIL`, `JIRA_API_TOKEN`, `SLACK_AUTH_TOKEN`, `REGISTRY_PROD_USER` / `REGISTRY_PROD_TOKEN` (to inspect base images on registry.redhat.io; stage credentials are not needed)

---

## Tasks

Reusable async/sync work units composed inside pipelines.

| Task | Purpose |
|------|---------|
| `extract_bundle_from_iib` | Pulls IIB image, finds the `mtv-operator` bundle image ref in the catalog |
| `extract_cmps_from_bundle` | Pulls bundle, parses the CSV, returns a `Component` list with commits |
| `get_origin_commits_from_cmps` | Maps component images to upstream repo SHAs via config `cmp_mappings` |
| `extract_info` | Orchestrates bundle → components → origin commits for one IIB |
| `get_commit_diff` | Walks `git log` between two SHAs and builds `CommitDTO` list with Jira keys |
| `get_mtv_versions` | Fetches `VERSION=X.Y.Z` from raw GitHub URLs per repo/branch |
| `prepare_slack_build` | Assembles a `SlackBuildMessageDTO` from FBC repo + diffs |
| `process_fbc_repo` | Bumps the prerelease version in FBC git, updates catalogs per OCP, commits/pushes |
| `process_ocp_catalog` | Initializes/renders an OPM catalog, adds bundle and channel entries |
| `wait_for_pr` | Polls GitHub PR checks; retries `/retest` on failure until success or max retries |
| `bundle_sync_sha` | virt-v2v probe + snapshot→SHA mapping and Containerfile ARG edits for the `bundle_sync` pipeline |
| `branching` | release.conf rendering + `.tekton` retargeting transforms for the `branching` pipeline |
| `konflux_stream` | prod stream / btrfs PDS / ReleasePlanAdmission transforms for the `konflux_stream` pipeline |
| `onboard_component` | Containerfile parsing + per-repo text transforms for the `onboard_component` pipeline |
| `fbc_idms` | mtv-fbc `images-mirror-set.yaml` edits, shared by `onboard_component` and `branching` |

---

## Wrappers

| Wrapper | External tool | Purpose |
|---------|--------------|---------|
| `slack.py` | `slack-sdk` | Block Kit message builder + `send_build` / `send_ci_status` methods |
| `git.py` | `GitPython` | Clone (incl. shallow), fetch, checkout, rebase/merge, add (incl. dirs/renames), commit, push (incl. force/with-lease), remotes |
| `gh_cli.py` | `gh` CLI | List/create PRs, list/trigger checks, post comments |
| `skopeo.py` | `skopeo` | `inspect`, `copy`, `login` for stage/prod registries |
| `gitlab.py` | GitLab REST API | Create an MR, find an open MR for a branch (`konflux_stream`, `onboard_component`) |
| `oc.py` | `oc` CLI | Latest release, snapshot-from-release, snapshot content (for `bundle_sync`) |
| `jenkins.py` | `python-jenkins` | Trigger jobs, wait for queue/build, MTV-specific job helpers |
| `jenkins_analyzer.py` | HTTP service | POST failed job info to analyzer, return structured `JenkinsJobAnalysisDTO` |

### Slack build message structure

When a build completes, `send_build` posts a threaded message with the following blocks:

1. **Header** — `IIB <version> | <date> UTC`
2. **OCP Versions** — per-OCP FBC fragment URLs
3. **Changes introduced since previous build** — previous build context
4. **Jira Issues** — deduplicated list of all Jira keys found across all repos (linked)
5. **\<repo\> changes** _(one block per origin)_ — table of Jira / commit message / SHA. Slack allows 100 table rows, so past 98 commits the last row reads "…and N more commits" and links to the GitHub compare view
6. **Konflux** — bundle URL and image commit SHAs

---

## Models

| Model | Purpose |
|-------|---------|
| `Bundle` | Operator bundle image metadata (version, OCPs, channel, CPE, RHEL) |
| `Component` | Bundle component (image ref, upstream commit SHA) |
| `IIB` | IIB image reference + semver version |
| `FBCRepo` | Cloned FBC git workspace, OPM operations, catalog helpers |
| `GitRepo` | Named upstream clone in a temp dir |
| `dto.py` | All Pydantic DTOs used between pipelines/tasks |

---

## Shell scripts (`scripts/`)

Legacy and complementary shell-based automation. See [`scripts/README.md`](scripts/README.md) for bundle sync details.

Key scripts:

| Script | Purpose |
|--------|---------|
| `automatic_iib.sh` | End-to-end IIB automation shell entry point |
| `iib_notify.sh` | Posts IIB diff to Slack |
| `extract_diff.sh` / `extract_info.sh` | IIB diff extraction |
| `branching.sh` | MTV operator branching helper |
| `jenkins_*.sh` | Jenkins trigger/watch/report |
| `bundle_sync.sh` | Syncs bundles between registries |
| `snapshot_*.sh` | Snapshot management |
| `create_release_cr.sh` | Creates release CR |
| `btrfs_sync.sh` | BTRFS-based image sync |
| `btrfs_rpm_head.sh` | Moves the internal-only RPM commits to the head of an internal forklift branch so the next push triggers `virt-v2v-int` (PaC `pathChanged()` only sees the head commit). Dry run by default; `--push` force-pushes, cancelling running internal builds on that branch |

### Legacy script flow of automatic IIB builds

```
automatic_iib
├── authenticate
├── latest_stage_bundle
│   └── verify_versions
├── create_iib_pr
│   └── verify_versions
├── wait_for_build
├── extract_diff
│   ├── extract_info (previous IIB)
│   │   ├── iib → replace_for_quay → bundle → replace_for_quay → component
│   └── extract_info (next IIB)
│   └── commit_history
└── iib_notify
```

---

## Branching helper

Automates branching of the MTV operator across all relevant repositories.

> **Note:** there are now Python equivalents — the `branching` pipeline (MTV repos)
> and `konflux_stream` pipeline (Konflux releng side). Both are dry-run by default
> (`--apply` to push). They use the automation bot's direct push + PR model rather
> than personal forks. The interactive shell script below remains for manual runs.

```bash
scripts/branching.sh
```

**What it does:**
- Creates `release-X.Y` branches for `forklift`, `forklift-console-plugin`, and `forklift-must-gather`
- Modifies version files with correct values
- Pushes changes to user forks
- Creates Konflux releng files and pushes them to the releng repo

**Prerequisites:** Forks of all repositories to be branched.

---

## Configuration

All tunable settings live in [`mtv_pipelines/config/config.yaml`](mtv_pipelines/config/config.yaml):

- Operator name, cutoff version, CPE version init
- OCP cluster mappings (version → cluster name)
- Tracked MTV versions and branches
- FBC repo URL and image URL templates
- Slack channel IDs and failure mention users
- Jira base URL and allowed project keys
- Jenkins URL, analyzer URL, retry intervals
- Registry namespaces
- Component mappings (`cmp_mappings`) — downstream name → upstream + git origin
- Commit character limit for Slack messages
- Storage offload cluster mappings (`storage_offload_clusters`) — MTV x.y → cluster name, API URL, OCP version, and `password_env`
- Saturday weekly gate config (`weekly_gates`) — gate name → jobs getter, Jenkins job suffix, and trigger method for the Saturday `trigger_weekly_gates` pipeline; per-gate job maps (`tier1_jobs`, `hyperv_gate_jobs`, `vddk_gate_jobs`) — MTV x.y → OCP version, plus `latest_iib_state_path`

### Storage offload clusters

The `storage_offload_clusters` map in `config.yaml` controls which cluster is used for copyoffload tests per MTV minor version:

```yaml
storage_offload_clusters:
  "2.11":
    custom_cluster_name: "ocp-edge112"
    ocp_api_url: "https://api.ocp-edge112-0.lab.eng.tlv2.redhat.com:6443"
    ocp_version: "4.20"
    password_env: "STORAGE_OFFLOAD_CLUSTER_EDGE112"
  "2.12":
    custom_cluster_name: "ocp-edge113"
    ocp_api_url: "https://api.ocp-edge113-0.lab.eng.tlv2.redhat.com:6443"
    ocp_version: "4.21"
    password_env: "STORAGE_OFFLOAD_CLUSTER_EDGE113"
```

Each entry's `password_env` names the environment variable holding the kubeadmin password for that cluster. Add a new entry here (and the corresponding env var to `.env`) to onboard additional clusters.
