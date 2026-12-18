#!/usr/bin/env bash
#
# The DANDI cache update pipeline: one orchestrator for every cache in the organization.
#
# The script is part of the `dandi_cache_utils` package, so it ships wherever the package does. It
# is vendored inside the runtime container image and extracted from it at run time, which is what
# pins the orchestration and the runtime environment to one digest; `dandi-cache pipeline` runs
# this same file from an ordinary installation.
#
# Everything that used to differ between repositories -- the number of input subdatasets, the
# output file names, the entry point, the batch size -- is read from the cache's own `cache.toml`
# rather than written into the script. A cache with no inputs and a cache with three run the same
# code path here.
#
#   - `main`        holds only the code, the config, and the CI (this checkout).
#   - `derivatives` is a persistent DataLad dataset on its own branch, cloned standalone into
#                   scratch. The processing is recorded there with `datalad containers-run`, so
#                   every update carries full provenance: the command, the input subdataset
#                   commits, the output diff, the container image digest, and the run's own log
#                   under `logs/`.
#   - `dist`        is the lightweight, force-recreated publication artifact consumed by
#                   downstream users.
#
# The published image is used purely as the runtime environment: the code and the dataset are
# bind-mounted in, and only the image digest is stored in the dataset (a small text file), so the
# dataset stays annex-free and ghcr holds the bytes.
#
# Required environment variables:
#   REPO_URL     Authenticated https remote for the cache repository (clone/push).
#   WORKSPACE    Path to a git checkout of the cache's code and `cache.toml`, at the commit to run.
#                That commit is recorded in `derivatives` as the `workspace` subdataset.
#   IMAGE        Container image reference to run the processing in.
# Optional:
#   OPERATION    Which entry point from `[operations]` to run (default: `update`).
#   TESTING      "true" runs the operation in testing mode: a handful of items, written to
#                `testing_`-prefixed files, leaving the real cache untouched.
#   LIMIT        Cap on the number of new items processed this run. Falls back to the operation's
#                `limit` in `cache.toml`.
#   RUNNER_TEMP  Scratch directory for the working clones (default: /tmp).
#   PUBLISH_DIST "false" stages the `dist` content without pushing it, and reports the directory as
#                the `dist-directory` step output, for a later step to publish. Anything else pushes
#                it here, as every cache did before that step existed.
#   DANDI_CACHE_UTILS_DIR  The installable source tree this script was extracted with (default:
#                three levels above this script, which is where it sits inside the package).
set -euo pipefail

: "${REPO_URL:?REPO_URL must be set}"
: "${WORKSPACE:?WORKSPACE must be set}"
IMAGE="${IMAGE:-}"  # Defaults below to the image `cache.toml` declares for this cache.
OPERATION="${OPERATION:-update}"
TESTING="${TESTING:-}"
LIMIT="${LIMIT:-}"
PUBLISH_DIST="${PUBLISH_DIST:-true}"

BOT_NAME="github-actions[bot]"
BOT_EMAIL="github-actions[bot]@users.noreply.github.com"

# This file lives at <tree>/src/dandi_cache_utils/pipeline/, so the package directory is its
# parent and the installable tree is three levels up. DANDI_CACHE_UTILS_DIR overrides the latter,
# which is how the extracted copy in CI names where it was unpacked to.
SCRIPT_DIRECTORY="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PACKAGE_DIRECTORY="$(dirname "${SCRIPT_DIRECTORY}")"
UTILS_DIR="${DANDI_CACHE_UTILS_DIR:-$(dirname "$(dirname "${PACKAGE_DIRECTORY}")")}"

DS="${RUNNER_TEMP:-/tmp}/derivatives-dataset"
DISTDIR="${RUNNER_TEMP:-/tmp}/dist-publish"
RUNNER_VENV="${RUNNER_TEMP:-/tmp}/pipeline-venv"

# ---------------------------------------------------------------------------------------------
# Transient-failure handling.
#
# Several steps occasionally fail for reasons that have nothing to do with the operation itself:
# GitHub's git backend timing out a clone or fetch, rejecting a push with "fatal error in commit_refs" or "cannot lock ref
# 'refs/heads/<branch>': is at <X> but expected <Y>", or ghcr.io answering a manifest request with
# a transient "denied" right after a successful login. Retry a few times before giving up, so a
# one-off hiccup does not fail a run that may have taken hours.
# ---------------------------------------------------------------------------------------------
retry_with_backoff() {
  local label="$1"
  shift
  local attempt=1
  local max_attempts=5
  local delay=5
  while ! "$@"; do
    if [ "${attempt}" -ge "${max_attempts}" ]; then
      echo "ERROR: '${label}' failed after ${attempt} attempts." >&2
      return 1
    fi
    echo "WARNING: '${label}' failed (attempt ${attempt}/${max_attempts}); retrying in ${delay}s." >&2
    sleep "${delay}"
    attempt=$((attempt + 1))
    delay=$((delay * 2))
  done
}

# Push a local ref to a remote branch, retrying on transient failures and reconciling the case
# where the push actually landed.
#
# The "cannot lock ref" rejection deserves the extra check: when <X> is the commit this run just
# created, the push was applied server-side and GitHub reported a failure anyway. Comparing the
# remote's ref against what we are pushing detects exactly that, so the run proceeds to publish
# `dist` instead of leaving it stale. A genuine non-fast-forward still fails once retries run out.
#
#   push_with_retry <repo-dir> <remote-branch> <local-ref> [extra git-push args...]
push_with_retry() {
  local repo_dir="$1" branch="$2" local_ref="$3"
  shift 3
  local attempt=1
  local max_attempts=5
  local delay=5
  local want remote_sha
  want=$(git -C "${repo_dir}" rev-parse "${local_ref}")

  while true; do
    if git -C "${repo_dir}" push "$@" "${REPO_URL}" "${local_ref}:${branch}"; then
      return 0
    fi

    remote_sha=$(git ls-remote --heads "${REPO_URL}" "${branch}" | cut -f1 || true)
    if [ -n "${remote_sha}" ] && [ "${remote_sha}" = "${want}" ]; then
      echo "Remote '${branch}' is already at ${want}; the push landed despite the reported failure."
      return 0
    fi

    if [ "${attempt}" -ge "${max_attempts}" ]; then
      echo "ERROR: push of '${branch}' failed after ${attempt} attempts." >&2
      return 1
    fi
    echo "WARNING: push of '${branch}' failed (attempt ${attempt}/${max_attempts}); retrying in ${delay}s." >&2
    sleep "${delay}"
    attempt=$((attempt + 1))
    delay=$((delay * 2))
  done
}

# ---------------------------------------------------------------------------------------------
# Read the cache's declarative configuration.
#
# The same `cache.toml` the update code reads is parsed here, with the runner's bare `python3`
# against the sources vendored beside this script. At this point in the run no environment exists
# yet, so `_config.py` is run as a plain script rather than through the `dandi-cache` command,
# which needs one. That is why that module imports nothing outside the standard library; running
# it as a script also means the package's `__init__.py` never executes, so only the one file has
# to hold to it.
# ---------------------------------------------------------------------------------------------
CONFIG_FILE="${WORKSPACE}/cache.toml"
if [ ! -f "${CONFIG_FILE}" ]; then
  echo "ERROR: no cache.toml at ${CONFIG_FILE}. Every cache declares its inputs and outputs there." >&2
  exit 1
fi

config_as_shell() { python3 "${PACKAGE_DIRECTORY}/_config.py" "$@"; }

# Everything after the runner's environment is built goes through the installed command instead.
dandi_cache() { "${RUNNER_VENV}/bin/dandi-cache" "$@"; }

# Declared up front so that a malformed config fails the `:?` checks below rather than leaving a
# stale or unset variable to surface much later, and so shellcheck can see them assigned. The eval
# also sets CACHE_FILE_STEM and OPERATION_NAME, which are part of the shared config contract but
# are not needed by this script.
CACHE_NAME=""
CACHE_IMAGE=""
CACHE_URL=""
CACHE_OUTPUTS=()
INPUT_PATHS=()
INPUT_URLS=()
INPUT_BRANCHES=()
INPUT_STREAMED=()
OPERATION_SCRIPT=""
OPERATION_LABEL=""
OPERATION_DEFAULT_LIMIT=""

eval "$(config_as_shell "${CONFIG_FILE}" --operation "${OPERATION}")"
: "${CACHE_NAME:?cache.toml did not yield a cache name}"
: "${OPERATION_SCRIPT:?cache.toml did not yield an entry point for operation ${OPERATION}}"

LIMIT="${LIMIT:-${OPERATION_DEFAULT_LIMIT}}"
# The image is a convention of the cache name, so the workflow does not have to repeat it.
IMAGE="${IMAGE:-${CACHE_IMAGE}:latest}"

echo "Cache:     ${CACHE_NAME}"
echo "Image:     ${IMAGE}"
echo "Operation: ${OPERATION_LABEL} (${OPERATION_SCRIPT})"
echo "Inputs:    ${#INPUT_PATHS[@]}"
echo "Outputs:   ${CACHE_OUTPUTS[*]}"

# Build the argument string for the entry point. `containers-run` takes the command as one string,
# so this is a string rather than an array. Testing mode and the batch cap compose: the Python side
# lets testing win on size, so a smoke run stays small whatever the cache's batch size is.
RUN_ARGUMENTS=""
if [ "${TESTING}" = "true" ]; then
  RUN_ARGUMENTS="${RUN_ARGUMENTS} --testing"
fi
if [ -n "${LIMIT}" ]; then
  RUN_ARGUMENTS="${RUN_ARGUMENTS} --limit ${LIMIT}"
fi

# ---------------------------------------------------------------------------------------------
# The runner's own environment: datalad and the container extension, pinned beside this script,
# plus the vendored library itself so the `dandi-cache` command is available here. The cache
# repositories no longer carry any of these as dependencies of their processing environment.
# ---------------------------------------------------------------------------------------------
if [ ! -x "${RUNNER_VENV}/bin/datalad" ] || [ ! -x "${RUNNER_VENV}/bin/dandi-cache" ]; then
  uv venv "${RUNNER_VENV}"
  uv pip install --python "${RUNNER_VENV}/bin/python" \
    -r "${SCRIPT_DIRECTORY}/runner-requirements.txt" "${UTILS_DIR}"
fi
datalad() { "${RUNNER_VENV}/bin/datalad" "$@"; }

git config --global user.name "${BOT_NAME}"
git config --global user.email "${BOT_EMAIL}"

# The `derivatives` dataset is a standalone clone (not a git worktree): datalad writes each input
# subdataset's config into `.git/config`, which is a file -- not a directory -- in a worktree, so
# subdataset registration fails there.
rm -rf "${DS}" "${DISTDIR}"

# ---------------------------------------------------------------------------------------------
# Reuse the persistent `derivatives` dataset branch, or bootstrap a new one.
# ---------------------------------------------------------------------------------------------
# A failed listing must fail the run rather than read as "no branch": bootstrapping a fresh dataset
# over an existing `derivatives` branch would discard its history. The label never names REPO_URL,
# which carries the token.
clone_derivatives() {
  rm -rf "${DS}"
  git clone --branch derivatives --single-branch "${REPO_URL}" "${DS}"
}
derivatives_heads=$(retry_with_backoff "git ls-remote derivatives" git ls-remote --heads "${REPO_URL}" derivatives)
if printf '%s\n' "${derivatives_heads}" | grep -q refs/heads/derivatives; then
  echo "Reusing the existing 'derivatives' dataset branch."
  retry_with_backoff "git clone derivatives" clone_derivatives
else
  echo "Bootstrapping a new 'derivatives' DataLad dataset."
  datalad create --no-annex "${DS}"
  datalad save -d "${DS}" -m "Initialize derivatives dataset"
fi

# Establish the dataset as the working directory for every operation that follows. All subsequent
# dataset paths are dataset-relative from here, so a `datalad save`/`status` argument can never
# resolve against WORKSPACE (the code checkout) and silently fall outside the dataset. This is the
# only `cd` in the script.
cd "${DS}"

git config user.name "${BOT_NAME}"
git config user.email "${BOT_EMAIL}"
mkdir -p derivatives logs

# Write the study-level BIDS dataset_description.json onto the derivatives dataset so the published
# dataset is self-describing. It is rendered from `cache.toml` rather than copied from a file each
# repository maintained by hand. No `|| true` mask, so a genuine save failure fails the run loudly
# (`datalad save` already exits 0 when there is nothing to save).
dandi_cache dataset-description "${CONFIG_FILE}" --output dataset_description.json
datalad save -m "Update dataset_description.json" dataset_description.json

# ---------------------------------------------------------------------------------------------
# Advance every declared input subdataset to the tip of the branch it publishes on.
#
# Registration is idempotent: an input added to a cache that already has a `derivatives` branch is
# cloned on first sight rather than failing. The tracking branch is set explicitly on every run and
# the submodule is only ever updated with `--remote`, so the previously recorded commit is never
# fetched -- an upstream cache may have rewritten its history, and fetching a commit that no longer
# exists on the remote fails the run with "not our ref".
# ---------------------------------------------------------------------------------------------
#
# A streamed input (`stream = true`) is never cloned: the operation reads its store over HTTPS, one
# chunk at a time, at the commit recorded here. Only its gitlink is moved to the tip of its branch,
# which is the same record a cloned input gets, so every result still names the upstream commit it
# was computed from. It is left uninstalled, and so costs the runner neither the clone nor the disk.
# ---------------------------------------------------------------------------------------------
pin_streamed_input() {
  local input_path="$1" input_url="$2" input_branch="$3" listing commit
  listing=$(retry_with_backoff "git ls-remote ${input_url}" git ls-remote "${input_url}" "refs/heads/${input_branch}")
  commit=$(printf '%s\n' "${listing}" | cut -f1)
  if [ -z "${commit}" ]; then
    echo "ERROR: ${input_url} has no '${input_branch}' branch to stream ${input_path} from." >&2
    exit 1
  fi
  git config -f .gitmodules "submodule.${input_path}.path" "${input_path}"
  git config -f .gitmodules "submodule.${input_path}.url" "${input_url}"
  git config -f .gitmodules "submodule.${input_path}.datalad-url" "${input_url}"
  git config -f .gitmodules "submodule.${input_path}.branch" "${input_branch}"
  git update-index --add --cacheinfo "160000,${commit},${input_path}"
  # An uninstalled subdataset is an empty directory, as a fresh clone leaves it; without one, git
  # reports the input as deleted, and the clean-tree check before the run fails.
  mkdir -p "${input_path}"
  git add .gitmodules
  echo "Pinned streamed input ${input_path} to ${commit}."
}

CLONED_INPUT_PATHS=()
if [ "${#INPUT_PATHS[@]}" -gt 0 ]; then
  for index in "${!INPUT_PATHS[@]}"; do
    input_path="${INPUT_PATHS[${index}]}"
    input_url="${INPUT_URLS[${index}]}"
    input_branch="${INPUT_BRANCHES[${index}]}"

    if [ "${INPUT_STREAMED[${index}]:-false}" = "true" ]; then
      pin_streamed_input "${input_path}" "${input_url}" "${input_branch}"
      continue
    fi
    CLONED_INPUT_PATHS+=("${input_path}")

    if ! git config -f .gitmodules --get "submodule.${input_path}.url" > /dev/null 2>&1; then
      echo "Registering new input subdataset ${input_path}."
      retry_with_backoff "datalad clone ${input_url}" datalad clone -d . "${input_url}" "${input_path}"
    fi

    git submodule set-branch --branch "${input_branch}" -- "${input_path}"
    # GitHub occasionally leaves a fetch hanging until curl's five-minute connect timeout. The
    # update is idempotent, so a second attempt picks up where the first left off.
    retry_with_backoff "git submodule update ${input_path}" git submodule update --init --remote "${input_path}"
  done

  # The streamed pins are staged by plain git, since there is no installed subdataset for DataLad to
  # save, and are committed before DataLad saves the cloned ones.
  if ! git diff --cached --quiet; then
    git commit --quiet -m "Pin streamed input subdatasets to latest"
  fi

  # `-d .` is required: without it, `datalad save` resolves the target dataset by walking up from
  # the given path, and since that path is itself a subdataset mount point it silently targets the
  # (clean, nothing-to-save) subdataset instead of registering the new commit in the superdataset
  # -- exiting 0 without having saved anything.
  if [ "${#CLONED_INPUT_PATHS[@]}" -gt 0 ]; then
    datalad save -d . -m "Update input subdatasets to latest" "${CLONED_INPUT_PATHS[@]}" .gitmodules
  fi
fi

# ---------------------------------------------------------------------------------------------
# Record the code this run executes as the `workspace` subdataset, and run it from there.
#
# The run record used to mount the runner's own checkout, `$WORKSPACE`, which only existed on the
# runner, so `datalad rerun` could not work from a clone of `derivatives`. Now that clone holds all
# of it: the input subdatasets, the image digest, and the exact commit of the cache's own code.
#
# Its URL is `../<name>.git`, which git resolves against the remote it was cloned from to this same
# repository, so the record holds on whichever host or fork that is. It is not `.`, which git
# resolves the same way but GitHub cannot link. DataLad cannot install from a relative URL
# (datalad/datalad#7889), so `datalad-url` names the repository in full for it. The runner's
# checkout is cloned locally rather than fetched again, at the commit it is at, which is the code
# this run executes.
# ---------------------------------------------------------------------------------------------
CODE_SHA=$(git -C "${WORKSPACE}" rev-parse HEAD)
if [ -n "$(git -C "${WORKSPACE}" status --porcelain --untracked-files=no)" ]; then
  echo "WARNING: ${WORKSPACE} has uncommitted changes, which this run uses but its record of ${CODE_SHA} does not hold." >&2
fi
rm -rf workspace
git clone --quiet --no-checkout "${WORKSPACE}" workspace
git -C workspace checkout --quiet --detach "${CODE_SHA}"
git -C workspace remote set-url origin "${CACHE_URL}"
datalad save -d . -m "Record the code this run executes (${CODE_SHA})" workspace
# Registering it writes DataLad's own idea of the URL, so the URLs are set after, and replace it.
git config -f .gitmodules --replace-all submodule.workspace.url "../${CACHE_NAME}.git"
git config -f .gitmodules --replace-all submodule.workspace.datalad-url "${CACHE_URL}"
datalad save -d . -m "Resolve the code subdataset from this repository" .gitmodules

# ---------------------------------------------------------------------------------------------
# Pin the published image digest and register it as a container. Only the digest is stored (a
# small text file), so the dataset stays annex-free; ghcr holds the image bytes.
# ---------------------------------------------------------------------------------------------
retry_with_backoff "docker pull ${IMAGE}" docker pull "${IMAGE}"
DIGEST=$(docker inspect --format '{{index .RepoDigests 0}}' "${IMAGE}")
mkdir -p .datalad/environments/pipeline
printf '%s\n' "${DIGEST}" > .datalad/environments/pipeline/image

# The {img}/{cmd} placeholders and the $-expansions are interpolated by datalad at run time, not by
# this shell, so they are intentionally left unexpanded here. The whole `workspace` subdataset is
# mounted (not just `code/`) so the container finds `cache.toml` next to the entry point, and it is
# mounted from inside the dataset, so the recorded command needs nothing from the runner.
# shellcheck disable=SC2016
datalad containers-add pipeline --update \
  --image .datalad/environments/pipeline/image \
  --call-fmt 'docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":/tmp -w /tmp -v "$PWD/workspace":/workspace:ro "$(cat {img})" {cmd}'
datalad save -m "Pin runtime container image to ${DIGEST}" .datalad

# Fail fast if the dataset is not clean before the recorded run. `containers-run` requires a clean
# tree to detect the command's changes and otherwise aborts with a generic "clean dataset required"
# error; surfacing the offending paths here is far easier to diagnose. The JSON renderer is
# required: the default renderer prints "nothing to save, working tree clean" on a clean dataset,
# and the JSON one also emits records for clean paths, so filter to the non-clean states.
DATASET_STATUS=$(datalad -f json status | jq -r 'select(.state != "clean") | "\(.state): \(.path)"')
if [ -n "${DATASET_STATUS}" ]; then
  echo "ERROR: derivatives dataset is not clean before containers-run." >&2
  echo "Offending paths:" >&2
  echo "${DATASET_STATUS}" >&2
  exit 1
fi

# ---------------------------------------------------------------------------------------------
# Run the processing inside the published image.
#
# `--explicit` keeps datalad from clearing the outputs first, which is required because a cache's
# previous output is the input of its next incremental run. Each declared input subdataset is
# pinned with `--input`, so every result records the exact upstream commits it was computed from; a
# first-in-chain cache declares none and fetches its own inputs over the network instead. The
# `workspace` subdataset is an input too, so a rerun from a fresh clone installs the code first.
#
# `logs` is a second output: the operation writes a timestamped log of each run there, so the log
# of every completed update is committed to `derivatives` with the results it produced. Only
# `derivatives` is published to `dist`.
# ---------------------------------------------------------------------------------------------
# A streamed input is not an `--input`: DataLad would install it to satisfy one, which is the clone
# streaming exists to avoid. Its commit is still pinned, by the gitlink recorded above.
RUN_INPUT_ARGS=(--input workspace)
for input_path in ${CLONED_INPUT_PATHS[@]+"${CLONED_INPUT_PATHS[@]}"}; do
  RUN_INPUT_ARGS+=(--input "${input_path}")
done

datalad containers-run -n pipeline --explicit \
  ${RUN_INPUT_ARGS[@]+"${RUN_INPUT_ARGS[@]}"} \
  --output derivatives \
  --output logs \
  -m "${OPERATION_LABEL} ${CACHE_NAME} (code @ ${CODE_SHA}; image ${DIGEST})" \
  "python /workspace/${OPERATION_SCRIPT} --base-directory /tmp${RUN_ARGUMENTS}"

# GitHub refuses a push carrying any file over 100 MiB, and says so only after the upload. Check
# first, so a file approaching the limit is reported while there is still room -- as an annotation,
# and as the `size-warnings` output the action notifies on -- and one past it stops the run here with
# what to do about it.
dandi_cache check-sizes "${DS}"

# A store that is not what it promises must never reach a branch: check every one, and have
# zarr-python 3 read each as well.
dandi_cache validate "${DS}/derivatives" --with-zarr-python --zarr-environment "${RUNNER_TEMP:-/tmp}/zarr-check-venv"

# Publish the full results to the `derivatives` branch.
push_with_retry "${DS}" derivatives HEAD

# ---------------------------------------------------------------------------------------------
# Build and force-publish the consumer-facing `dist` artifact from a fresh repository.
#
# Only the outputs `cache.toml` declares are published. That is what keeps a `testing_` artifact left
# by a smoke run from ever reaching consumers, and it replaces the guesswork of globbing
# `derivatives`.
# ---------------------------------------------------------------------------------------------
mkdir -p "${DISTDIR}/derivatives"
# Each declared output, compacted: one `<stem>.jsonl.gz` where that fits under the size at which
# GitHub warns about a file, and otherwise a store with its chunks gzip-compressed.
dandi_cache compress --base-directory "${DS}" --config "${CONFIG_FILE}" --dist-directory "${DISTDIR}"

published=0
for output in "${DISTDIR}"/derivatives/*.jsonl.gz "${DISTDIR}"/derivatives/*.zarr; do
  if [ -e "${output}" ]; then
    published=$((published + 1))
  fi
done

if [ "${published}" -eq 0 ]; then
  echo "No declared outputs were produced, so 'dist' is left as it was."
  exit 0
fi

cp "${DS}/dataset_description.json" "${DISTDIR}/dataset_description.json"

# The same check for what `dist` is about to publish, compressed.
dandi_cache check-sizes "${DISTDIR}" --output-name dist-size-warnings
dandi_cache validate "${DISTDIR}/derivatives" --with-zarr-python --zarr-environment "${RUNNER_TEMP:-/tmp}/zarr-check-venv"

if [ "${PUBLISH_DIST}" = "false" ]; then
  echo "Staged 'dist' in ${DISTDIR} for a later step to publish."
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "dist-directory=${DISTDIR}" >> "${GITHUB_OUTPUT}"
  fi
  exit 0
fi

git -C "${DISTDIR}" init -q -b dist
git -C "${DISTDIR}" config user.name "${BOT_NAME}"
git -C "${DISTDIR}" config user.email "${BOT_EMAIL}"
git -C "${DISTDIR}" add dataset_description.json derivatives
git -C "${DISTDIR}" commit -q -m "Publish ${CACHE_NAME}"
push_with_retry "${DISTDIR}" dist dist -f
