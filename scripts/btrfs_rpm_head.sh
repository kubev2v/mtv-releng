#!/usr/bin/env bash
# Move the internal-only RPM commits to the head of an internal forklift branch.
#
# Pipelines-as-Code evaluates pathChanged() on a GitLab push against the head
# commit's diff only. virt-v2v-int-<stream>-on-push is the one internal build
# with a path filter ("*.rpm".pathChanged() among others), so after a
# btrfs_sync force-push it only builds when the head commit adds RPMs.
# (forklift-api-int and forklift-controller-int build on every push.)
#
# This replays the branch's internal-only commits onto the same base with the
# commits touching *.rpm last. The result must have exactly the branch's
# current tree, or nothing is pushed: a GitLab merge commit can carry a
# conflict resolution that a linear replay loses.
#
# Pushing triggers the internal builds and, with cancel-in-progress, cancels
# any running ones on that branch, so pick the moment.
#
# Run from anywhere:
#   scripts/btrfs_rpm_head.sh <branch>          # dry run: prints the new order
#   scripts/btrfs_rpm_head.sh <branch> --push   # force-push (with lease) to internal
#
# Auth: GITLAB_TOKEN (and optional GITLAB_USER) as for btrfs_sync, else SSH.

set -euo pipefail

die() { echo "error: $*" >&2; exit 1; }
log() { echo "[rpm-head] $*"; }

BRANCH="${1:-}"
PUSH="${2:-}"
[ -n "$BRANCH" ] || die "usage: $0 <branch> [--push]"
[ -z "$PUSH" ] || [ "$PUSH" = "--push" ] || die "unknown argument: $PUSH"

PUBLIC_REPO="https://github.com/kubev2v/forklift.git"
if [ -n "${GITLAB_TOKEN:-}" ]; then
  INTERNAL_REPO="https://${GITLAB_USER:-oauth2}:${GITLAB_TOKEN}@gitlab.cee.redhat.com/mtv/forklift.git"
else
  INTERNAL_REPO="git@gitlab.cee.redhat.com:mtv/forklift.git"
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp" "$tmp.pick.log"' EXIT
cd "$tmp"

# Blobless: full commit history for the merge-base, file contents on demand.
git init -q
# Checked here, not in the caller's repo: the replay only sees global config.
git config user.email >/dev/null || die "set a git identity (git config --global user.name/user.email) first"
git remote add internal "$INTERNAL_REPO"
git remote add public "$PUBLIC_REPO"
git fetch -q --filter=blob:none internal "refs/heads/$BRANCH:refs/remotes/internal/$BRANCH" \
  || die "fetching internal $BRANCH failed"
# Like btrfs_sync, a branch not on public yet was created from public main.
# (ls-remote exits 2 only when the branch is missing, not on a network error.)
public_branch="$BRANCH"
rc=0; git ls-remote -q --exit-code --heads public "$BRANCH" >/dev/null || rc=$?
case "$rc" in
  0) ;;
  2) public_branch=main; log "$BRANCH is not on public yet; using public main as the base" ;;
  *) die "querying public $BRANCH failed" ;;
esac
git fetch -q --filter=blob:none public "refs/heads/$public_branch:refs/remotes/public/$public_branch" \
  || die "fetching public $public_branch failed"

tip="$(git rev-parse "internal/$BRANCH")"
base="$(git merge-base "$tip" "public/$public_branch")"
# Read loops rather than mapfile, which macOS's bash 3.2 lacks.
all=(); rpm=()
while read -r c; do all+=("$c"); done < <(git rev-list --reverse --no-merges "$base..$tip")
while read -r c; do rpm+=("$c"); done < <(git rev-list --reverse --no-merges "$base..$tip" -- '*.rpm')

[ "${#all[@]}" -gt 0 ] || die "internal $BRANCH has no commits beyond public"
[ "${#rpm[@]}" -gt 0 ] || die "no internal-only commit on $BRANCH touches *.rpm"

adds_rpm() { [ -n "$(git show --name-only --format= "$1" -- '*.rpm')" ]; }

if adds_rpm "$tip"; then
  log "the head of internal $BRANCH already adds RPMs; nothing to do"
  exit 0
fi

others=()
for c in "${all[@]}"; do
  [[ " ${rpm[*]} " == *" $c "* ]] || others+=("$c")
done

log "internal $BRANCH: ${tip:0:9}, base ${base:0:9} (public), $(git rev-list --merges --count "$base..$tip") merge commit(s) dropped"
log "new order (oldest first):"
for c in ${others[@]+"${others[@]}"} "${rpm[@]}"; do log "  $(git log -1 --format='%h %s' "$c")"; done

# Check out the tip, then the base: each checkout pulls its missing blobs in
# one batch, so the replay itself barely touches the network.
git -c advice.detachedHead=false checkout -q "$tip" || die "fetching the tree of internal $BRANCH failed"
git checkout -q "$base" || die "fetching the tree of the base failed"
if ! git cherry-pick --allow-empty ${others[@]+"${others[@]}"} "${rpm[@]}" >"$tmp.pick.log" 2>&1; then
  tail -20 "$tmp.pick.log" >&2
  git cherry-pick --abort 2>/dev/null || true
  die "replay failed; nothing pushed"
fi
git diff --quiet "$tip" HEAD \
  || die "replayed tree differs from internal $BRANCH (a merge commit resolved something); nothing pushed"
adds_rpm HEAD \
  || die "the replayed head no longer adds RPMs (its change became redundant during the replay); nothing pushed"
log "replayed tree is identical to internal $BRANCH; new head $(git rev-parse --short HEAD)"

if [ "$PUSH" != "--push" ]; then
  log "dry run; rerun with --push to force-push (lease on ${tip:0:9})"
  exit 0
fi
git push -q internal "HEAD:refs/heads/$BRANCH" --force-with-lease="refs/heads/$BRANCH:$tip" \
  || die "push rejected (internal $BRANCH moved since the fetch?)"
log "pushed: internal $BRANCH ${tip:0:9} -> $(git rev-parse --short HEAD)"
