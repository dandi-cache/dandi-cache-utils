# Changelog

## Upcoming

### 💥 Breaking

- Every output is kept as a Zarr store, `derivatives/<stem>.zarr`, instead of as a JSONL file or as files split by key prefix.
  The store is a 1-D `uint8` array of the JSON Lines text with no compression codec, so each chunk file is plain text that git diffs; a record never straddles two chunks; the group's `zarr.json` carries consolidated metadata; a replaced entry is a new line and the last one wins, and the end of `run_incremental_update` compacts the store once a fifth of its lines (and a thousand) are superseded. A run changes only the last chunk and any new ones, so there is no file to outgrow GitHub's 100 MiB limit, no width to choose and no repacking.
  It is written and read with the standard library, so the library still imports nothing outside it, and `zarr-python` 3 opens what it writes, raw or compressed.
  `split`, `split_digits`, `split_files`, `publish_split`, `zarr` and `zarr_chunk_bytes` are read and ignored with a warning; `chunk_bytes` (48 MiB by default, under the 50 MiB at which GitHub warns on every push; an existing store keeps its chunk size) sizes the chunks, and bounds the longest record.
  An output kept as a file or as split files is moved into its store by its first write, and an upstream cache that has not moved yet is still read as it is, so nothing has to be done in a cache beyond removing those keys.
  `dist` publishes each output compacted, as one `<stem>.jsonl.gz` as before, unless that would pass the 50 MiB at which GitHub warns about a file ([#32](https://github.com/dandi-cache/dandi-cache-utils/pull/32)). Only then is it a store with every chunk gzip-compressed, which is the Zarr `gzip` codec, so it opens over HTTP anywhere Zarr does and its chunks are gzip-compressed JSONL that needs no Zarr library.
  `compress` and `compress_derivatives` are gone, and `dandi-cache compress` takes `--config` and `--dist-directory`, both required. `CacheDataset` gains `read_output_ids`, `write_output_ids`, `output_store_path`, `compact_output` and `compact_output_if_superseded`; a cache that read or wrote an output's file by its path, as the two qualifying caches did for `error_ids`, uses them.
- `nwb.electrical_series_paths` is gone, and with it the library's last use of SpikeInterface.
  It existed for the two qualifying caches, and listing and opening an NWB file's ElectricalSeries is those caches' own business, as is the `spikeinterface` pin they carry: each now does it in a `code/ephys_recordings.py` of its own ([qualifying-aind-content-ids#76](https://github.com/dandi-cache/qualifying-aind-content-ids/pull/76), [qualifying-lfp-content-ids#17](https://github.com/dandi-cache/qualifying-lfp-content-ids/pull/17)).
  A cache that called it needs a function of its own that asks SpikeInterface for `NwbRecordingExtractor.fetch_available_electrical_series_paths`.
- `run_full_rebuild` no longer takes a `limit`, because a limit bounds the work a run does and never the records it publishes.
  It used to `islice` the records on their way out, so a rebuild cache that declared `limit = 500` would publish 500 entries and delete the rest of itself from every consumer -- and six of the organization's caches reached that code path by passing their configured limit straight through.
  A rebuild cache that has real work to bound now bounds it inside `build`, on what it fetches, and still publishes everything it knows.
- `effective_limit` is gone. `dataset.limit(arguments.limit)` is the one way to resolve a batch cap, and it reads both the operation's `limit` and its `testing_limit` out of `cache.toml` rather than having the caller assemble them.
  Keeping a second entry point that took those as arguments meant two implementations of one rule, and the one nothing called was the one that could drift.


### 🚀 Enhancement

- `archive = "ember-sandbox"` describes EMBER's sandbox, which holds test data: `s3` reads `ember-public-data-sandbox` and `api.client()` the sandbox's API.
  It is an exception, not a step every cache takes: a cache describes production from the start, and only one whose output is unusually delicate or consequential is tried on the sandbox first.
  Its caches live in `ember-cache`, as an `"ember"` cache's do, so a cache started on the sandbox moves to production by changing that one key ([#53](https://github.com/dandi-cache/dandi-cache-utils/pull/53)).
- `run_incremental_update` ends every batch with one line a workflow can parse: `Batch summary: considered=N new=N failed=N left=N stopped=none|time|memory`. `left` counts the items a time or memory limit stopped it from reaching, including an item abandoned at the time limit, and `BatchResult` gains `reached`, `left` and `stopped` to match.
  `dandi-cache-action` reads it to queue the next run as soon as one ends with work it never reached and something new recorded, rather than leaving the rest of a backlog to the next scheduled run ([dandi-cache-action#16](https://github.com/dandi-cache/dandi-cache-action/pull/16)).
- An input can be streamed rather than cloned, by declaring `stream = true` in its `[[inputs]]` entry. The pipeline records the tip of the input's branch as its subdataset's gitlink, without cloning it, and `iter_input` and `read_input` read the store at that commit over HTTPS from GitHub's raw file service, one chunk at a time, in memory, with retries and two chunks fetched ahead. A lookup is read in one pass, newest entries first.
  `valid-nwb-file-to-byte-weighted-structure` reads `valid-nwb-file-to-array-sizes`, whose store is 13.5 GiB on disk and too large to clone onto a runner; streamed, it is about 550 MiB over the network and under four minutes, with nothing on disk.
- `run_incremental_update`'s time limit now also covers an item that never finishes. Items run in daemon threads, and one still running a second after the limit passes is abandoned, unrecorded, while the batch writes what it has, logging which item it gave up on.
  The limit was checked between items, so a read of `valid-nwb-file-to-number-of-groups` that hung for five hours inside one item was never interrupted, and the run was killed at the job's 330-minute limit with everything since its last checkpoint lost. Seven of the nine caches that read NWB files give an item no timeout of their own. With one worker, items still run one at a time, and the next starts only after the last is recorded.
- A cache can describe the [EMBER archive](https://emberarchive.org) instead of DANDI, by declaring `archive = "ember"` under `[cache]` in its `cache.toml`.
  EMBER runs the DANDI archive software with its own bucket and API and lays its bucket out the same way, so that one key is all that differs: opening the dataset points `s3` at `ember-open-data` (`BUCKET`, `REGION` and `PUBLIC_BASE_URL` follow it) and `api.client()` at EMBER's API, and the cache, its image and its inputs are looked for in the `ember-cache` organization. A cache that names no archive describes DANDI, as before.
- `run_incremental_update` stops a batch early, and writes what it has, once it has run for `time_limit_minutes` (240 by default, `math.inf` turns it off); `BatchResult.stopped_for_time` says it happened. A batch of `valid-nwb-file-to-array-sizes` that ran into twenty-minute read timeouts item after item was killed at the job's 330-minute limit and published nothing, not even the failures that would have let the next run move past those items.
- `run_incremental_update` given `candidates` ends with a `Progress: <recorded> of <candidates> candidates recorded (<percent>%).` line in its log, which the cache dashboard reads to show how much of each cache is done.
  `log_progress(done, total)` logs the same line, for a cache that selects its own batch or reads its whole source every run.
- `dandi-cache validate DIRECTORY... [--with-zarr-python]` checks every Zarr store below the directories (metadata, chunks being whole lines of JSON, padding) and fails if any is malformed. With `--with-zarr-python` it also has `zarr` 3 decode every chunk in a throwaway environment and compares with the files' bytes. The pipeline runs it on `derivatives` before pushing it and on `dist` before publishing, so every cache's stores are checked on every run (a cross-check that cannot run fails the run), and a `ZarrCompatibility` CI job runs the tests that need `zarr` 3.
- `run_incremental_update` stops a batch early, and writes what it has, once the process's peak memory passes `memory_limit_mib`, which defaults to three quarters of the memory the machine or its container has (`math.inf` turns it off); `BatchResult.stopped_for_memory` says it happened.
  A batch of `content-id-to-valid-nwb-file` grew to 10 GB inspecting files in one process, stalled, and was killed on a 16 GB runner, and a killed run publishes nothing, so the 2200 results it had checkpointed were lost.
  The usage guide now says what that cache's fix was: open and inspect each file in a child process with `run_isolated`, which returns all of its memory, since HDF5 and pynwb never do.
- `run_incremental_update` takes `in_memory=False`, for an output too large to load whole.
  The recorded items are read one at a time, keeping only which are recorded and which `retry_when` selects again, and every checkpoint appends only the results added since the last one. The mapping returned holds only this batch's results.
  The pieces are public: `dataset.iter_output()` and `dataset.iter_input()` yield `(key, value)` pairs one at a time, and `dataset.merge_output_lookup(records)` appends `records` to an output without reading the rest of it.
  `valid-nwb-file-to-array-sizes` needs this: held in memory, its output at full coverage would take some 40 GB.
- `run_isolated` takes `start_method`, and `"spawn"` is the one to use beside `workers`: a child forked while other threads run inherits their locks, still held.
- `run_incremental_update` takes `workers`, to process that many items at once, in threads, for an operation that waits on the network or on a child process.
  Only `process` runs in the threads; recording results, logging, `on_error`, `on_write` and checkpoints stay on the calling thread. `ErrorLog` appends are now locked, so concurrent failures cannot interleave in one log. ([#26](https://github.com/dandi-cache/dandi-cache-utils/pull/26))
- A run recorded on `derivatives` can be re-executed from a clone of `derivatives` alone ([dandi-cache/cache-template#31](https://github.com/dandi-cache/cache-template/issues/31)).
  The cache's own code is recorded there as the `workspace` subdataset, at the commit the run executes, and the run mounts it from there rather than from the runner's `$WORKSPACE` checkout, which `datalad rerun` could never reach.
  Its `url` is `../<name>.git`, which git and GitHub resolve to the same repository; `datalad-url` names it in full, since DataLad cannot install from a relative URL ([datalad/datalad#7889](https://github.com/datalad/datalad/issues/7889)).
  It is a declared `--input` of the run, so `datalad rerun` installs it first. A run whose code did not change records nothing new.
- An output listed in `cache.toml`'s new `split` is kept on `derivatives` as sixteen files, `<stem>_0.jsonl` to `<stem>_f.jsonl`, by the first digit of each key, for one that would pass GitHub's 100 MiB limit on a plain-git branch.
  It is a declaration and nothing more: `read_output_lookup`, `write_output_lookup` and `write_output_records` read and write the sixteen files for such an output, so a cache's code does not change, and the first run after declaring it reads the single file and removes it.
  `dist` still publishes it as one `<stem>.jsonl.gz`, the sixteen joined in order by `dandi-cache compress`, so no consumer URL changes.
  `read_input` reads an upstream's sixteen files whenever its single file is absent, so a downstream cache needs no change either ([#24](https://github.com/dandi-cache/dandi-cache-utils/pull/24)).
  `content-id-to-valid-nwb-file` had already stopped publishing, its messages file at 100.5 MiB, and `content-id-to-dandiset-paths` and `content-id-to-usage-dandiset-path` were within days of it.
- `dandi-cache check-sizes` reports the files under a directory past 80% of GitHub's 100 MiB limit, as GitHub Actions annotations, a step summary and a step output, and fails on any past the limit.
  The pipeline runs it on `derivatives` before pushing and on `dist` before publishing, so a cache's growth is reported while there is room, and a file too large to push stops the run with what to do rather than GitHub's rejection. ([#24](https://github.com/dandi-cache/dandi-cache-utils/pull/24))

- The pipeline can leave publishing `dist` to a later step. With `PUBLISH_DIST=false` it stages the same files it would have pushed, the compressed declared outputs and `dataset_description.json`, and reports their directory as the `dist-directory` step output.
  That lets `dandi-cache-action` publish them with [`dist-bundle-action`](https://github.com/CodyCBakerPhD/dist-bundle-action) and its `files` format, which writes the same tree, so every consumer URL stays as it is.
  Without the variable the pipeline pushes `dist` itself, as before, so a cache on an older action is unaffected. ([#24](https://github.com/dandi-cache/dandi-cache-utils/pull/24))

- A third failure policy, `RETRY`, publishes a failure and still selects the item again later.
  `SKIP` retried but left nothing for a consumer to see, and `RECORD` published but never retried, so a cache that had to report a timeout and also try the file again had to write its own frontier.
  `retry_when` says which recorded values are worth another attempt, and those come after every item never tried, so a file that fails every time cannot hold the rest of the backlog back.
  `select_new` takes the same `retry_when`. ([#23](https://github.com/dandi-cache/dandi-cache-utils/pull/23))
- `failure_value` may be a callable, called with the item and its error scope, so a recorded failure can say what went wrong. ([#23](https://github.com/dandi-cache/dandi-cache-utils/pull/23))
- Added `run_isolated`, which runs one call in a forked child process under a timeout.
  A read that stalls inside `h5py` cannot be interrupted safely in the process that made it, and a slow file would otherwise hold up its whole batch.
  It raises `TimeoutError` past the limit, the call's own exception when it fails, and `ChildProcessError` when the child dies without answering. ([#23](https://github.com/dandi-cache/dandi-cache-utils/pull/23))

- Every operation declares how much work one run does. `[operations.<name>] limit` is how much of the backlog a scheduled run gets through, and the new `testing_limit` is the smallest batch that still exercises that operation end to end.
  A testing run was previously a single organization-wide `TESTING_LIMIT = 10` whatever the cache did, which is far too many items for a cache that streams an NWB file each time and too few to exercise one that reads a manifest.
  `TESTING_LIMIT` is gone with it: both numbers are read from `cache.toml` and nowhere else. An operation that declares no `testing_limit` runs its ordinary batch under `--testing`, which then changes only where it writes.
  A `testing_limit` above the operation's own `limit` is rejected as a configuration mistake.
- `CacheDataset` knows which operation is being run and resolves the batch cap for it: `dataset.limit(arguments.limit)` replaces `effective_limit(testing=dataset.testing, limit=arguments.limit)` at every entry point.
  The declaration in `cache.toml` is then the only place a cache's batch size is written, rather than something each entry point reassembles.
- `dandi-cache check-operations` now also holds every keyword a script passes to a library function against that function's signature, read with `inspect.signature` at check time.
  A stale keyword is already a `TypeError`, but only once the call is reached -- which for these caches is the next scheduled run against the real `derivatives` branch, and the caches track the library through a floating base-image tag rather than a version bound, so the window between a release and its migrations is real.
  Deriving it from the signature rather than from a list of known removals means there is nothing to keep in step: a dropped parameter, a renamed one and a misspelled one are all reported the same way.

- Added `dandi-cache check-operations`, which holds a cache's own operation scripts to the library its image carries.
  The image build proved the image and the `cache.toml` and never the one file the cache itself contributes, so a script naming a function the installed library does not have passed every check and failed at the next scheduled run, on the real `derivatives` branch.
  That is not hypothetical: it was the exposure between a library release and the migrations depending on it ([#14](https://github.com/dandi-cache/dandi-cache-utils/pull/14)).
- The check reads the syntax tree rather than importing the script, because an import cannot catch this.
  A name used inside a function body is resolved when that function runs, so importing the module executes its top level and never touches it.
  A test pins that distinction so a later simplification does not quietly undo the check ([#14](https://github.com/dandi-cache/dandi-cache-utils/pull/14)).

- `s3` gained `dandiset_ids`, `asset_manifest_keys`, `dandiset_assets` and `content_id_from_content_urls`, the four things every cache that reads the archive's manifests had its own copy of.
  `asset_manifest_keys` walks every version rather than only `draft`, because an asset a draft has since dropped is still part of the published version holding it ([#13](https://github.com/dandi-cache/dandi-cache-utils/pull/13)).
- `content_id_from_content_urls` is one function rather than a line each cache repeats, because the rule is not obvious and failing it is silent.
  An HDF5 asset's ID is the last segment of its S3 URL and a Zarr asset's is the second to last, so reading the wrong one labels every Zarr asset with a filename rather than raising ([#13](https://github.com/dandi-cache/dandi-cache-utils/pull/13)).
- `dandiset_assets` raises when a manifest is not a JSON array instead of returning it.
  A caller counting assets would otherwise publish a mapping's key count as an asset count and never notice the archive's layout had changed ([#13](https://github.com/dandi-cache/dandi-cache-utils/pull/13)).

- `nwb.walk_structure` takes a `links` policy, because an HDF5 file with a soft link is two different trees and the `valid-nwb-file-to-*` caches were split between them.
  `LINKS_SKIPPED` walks the hard-link object tree, exactly as `h5py.Group.visititems` does, which is what the published values were computed with; `LINKS_FOLLOWED` walks the hierarchy as named, guarding cycles by object address, which is what the out-degree and cophenetic caches always did.
  Half of the archive's NWB files contain a soft link -- `/acquisition/<series>/imaging_plane` routinely points at `/general/optophysiology` -- so this is the difference between migrating a cache and rewriting tens of thousands of its published numbers ([#12](https://github.com/dandi-cache/dandi-cache-utils/pull/12)).
- `Structure` gained `out_degrees` and `total_cophenetic_index`, the two shape measures that cannot be recovered after the fact.
  Both are properties of the arrangement, and the walk is the only place the arrangement exists: two very differently shaped trees can have identical leaf depths ([#12](https://github.com/dandi-cache/dandi-cache-utils/pull/12)).
- `Structure.leaf_depths` now counts a childless group as a leaf, which it always was.
  The field previously counted datasets only, and every cache that computes a tree-shape index has always counted the empty group, so a cache wired to it as it stood would have published different numbers for any file containing one.
  Nothing read the field yet, so the correction costs nothing ([#12](https://github.com/dandi-cache/dandi-cache-utils/pull/12)).
- `nwb.walk_hdf5_group` and `nwb.walk_zarr_group` summarize an already-open hierarchy, the structural counterpart to `inspect_nwbfile_object`.
  They are what makes the walk testable against a file built to contain the constructs the two policies disagree about, rather than only against the archive ([#12](https://github.com/dandi-cache/dandi-cache-utils/pull/12)).

- `dandi-cache dataset-description` gained `--declared`, the rendering a cache commits beside its `cache.toml`, and `--check`, which fails with a diff when that committed copy is not what the configuration declares.
  A repository can now carry the description it publishes without it becoming a second source of truth ([#11](https://github.com/dandi-cache/dandi-cache-utils/pull/11)).
- Every cache now declares BIDS `1.11.1`, the current release, rather than the version each repository happened to carry.
  A cache can still name its own, but the default moving is what keeps the family on one spec ([#10](https://github.com/dandi-cache/dandi-cache-utils/pull/10)).
- The published `dataset_description.json` now carries what BIDS recommends and not only what it requires.
  `GeneratedBy` names this library, its version and the runtime image, and `SourceDatasets` lists the upstream caches, which `cache.toml` already declares as `[[inputs]]` ([#9](https://github.com/dandi-cache/dandi-cache-utils/pull/9)).
- A cache that names no authors no longer publishes `"Authors": []`.
  The field is optional in BIDS, and an empty list asserts there are none rather than leaving it undeclared ([#9](https://github.com/dandi-cache/dandi-cache-utils/pull/9)).

- `run_incremental_update` takes a `batch` that the cache selected itself, so a `refresh` entry point can re-assess what it already recorded.
  `select_stale` existed for exactly that and had no way to reach the loop, whose frontier drops anything already in the cache ([#6](https://github.com/dandi-cache/dandi-cache-utils/pull/6)).
- `run_incremental_update` calls `on_write` after each write of the cache, checkpoints included, so a cache that keeps side outputs in files of their own can write them at the same moments.
  Checkpointing only the main file would otherwise leave a killed run with one file ahead of the others ([#6](https://github.com/dandi-cache/dandi-cache-utils/pull/6)).
- `nwb.inspect_nwbfile_object` runs the NWB Inspector over an already-open file, so a cache can keep opening and inspecting in separate error logs.
  They fail for unrelated reasons, and `inspect_nwbfile` did both in one call ([#6](https://github.com/dandi-cache/dandi-cache-utils/pull/6)).
- `AssetResolver.dandiset()` is public, so a cache can tell "no such Dandiset" from "no such asset within it".
  Both raise `dandi.exceptions.NotFoundError`, so a caller resolving several paths could only report the Dandiset failure once per path rather than once ([#5](https://github.com/dandi-cache/dandi-cache-utils/pull/5)).
- Added `dandi_cache_utils`, the shared codebase every DANDI cache runs on: the JSONL shapes, the logging and size-capped error logs, the incremental frontier and batch loop with its two explicit failure policies, the standard command line, and the concrete DANDI operations (unsigned S3 client, tokenless asset resolution, remote NWB readers, and the structural walk the `valid-nwb-file-to-*` family shares).
- Added the orchestration script, one for every cache, shipped inside the package as `dandi_cache_utils.pipeline` and driven by the cache's own `cache.toml` rather than by straight-line code per repository.
- The CI a cache calls lives in [`dandi-cache-action`](https://github.com/dandi-cache/dandi-cache-action) rather than here: they are actions, versioned at their own interface, and a reusable workflow cannot be listed on the Marketplace.
  A cache's own `update.yml` is a schedule and one step.
- Added the base images, published as `ghcr.io/dandi-cache/dandi-cache-utils:latest` (core, S3 and the DANDI API) and `:nwb` (plus the remote NWB reading stack).
  Each release also publishes the version as its own tag, so a cache can pin its orchestration to an exact release.
- Added the `dandi-cache` command (`compress`, `config show`, `config shell`, `dataset-description`), built on `rich-click`, the distribution's one required dependency.
  The optional extras stay out of the import graph: `api`, `nwb` and `s3` import theirs inside the functions that use them, so a cache on the `:latest` image never pays for the NWB stack.
- `blob_records` and `write_blob_manifest` describe a batch of blobs as the source of a [generic-stamped-capsule](https://github.com/CodyCBakerPhD/generic-stamped-capsule) capsule: one URL record per content ID, with its size and SHA-256 where known.
  The framework mints the batch in a recorded run, and the operation reads the blobs as plain files in a second one, whose record names them as its input.
  [An operation as a STAMPED capsule](https://dandi-cache-utils.readthedocs.io/en/latest/capsules/) runs the worked example this way ([#57](https://github.com/dandi-cache/dandi-cache-utils/pull/57)).

### 🐛 Bug Fix

- A streamed input that GitHub does not serve now fails with an error that says so and names the file, rather than with a bare `HTTP Error 503: Backend.max_conn reached`. `dandi-cache-action` reads that error to say in the failure email that the outage is GitHub's ([#58](https://github.com/dandi-cache/dandi-cache-utils/pull/58)).
- The update pipeline now retries cloning the `derivatives` branch and fetching each input subdataset, so a GitHub fetch that hangs until curl's five-minute timeout no longer fails the run. A failed listing of the `derivatives` branch now fails the run instead of bootstrapping a new dataset over it ([#56](https://github.com/dandi-cache/dandi-cache-utils/pull/56)).
- A `records` input kept as a Zarr store is now read as `dist` publishes it: the last line for each key, in order, and not every line the store holds. A store only grows by appending, so a line a later one replaced stays in it, and a `records` read passed both on.
  `content-id-to-nwb-file` reads `content-id-to-usage-dandiset-path` as `records`, and wrote 4,806 records for 4,805 content IDs: `ca563ad5-7f29-4c90-8df5-a23a5446ea13` under its path before a rename and under the one after. `dist` hid the duplicate, but a path renamed from `.nwb` to anything else would have left the old line the only one for its key, published as an NWB file. A streamed `records` input is read the same way ([#54](https://github.com/dandi-cache/dandi-cache-utils/pull/54)).
- A cache whose batch abandons an item at the time limit now exits once the batch is written, rather than hanging until the job is killed. Finalizing the interpreter needed `h5py`'s global lock, which the abandoned read held, so `valid-nwb-file-to-chunk-stats` and `valid-nwb-file-to-number-of-datasets` wrote their records, never exited, and published nothing. In a cache's entry point (`open_dataset`), the process now ends without finalizing if an abandoned item is still running. ([#51](https://github.com/dandi-cache/dandi-cache-utils/pull/51))
- The `archive` extra requires `dandi>=0.85.0`, the archive's `cli-minimal-version`. Below it, `DandiAPIClient` raises `CliVersionTooOldError` before making a request, so every `api` call failed: `content-id-to-usage-dandiset-path`'s update stopped on its first lookup on the base image built with `dandi` 0.84.0 ([content-id-to-usage-dandiset-path run](https://github.com/dandi-cache/content-id-to-usage-dandiset-path/actions/runs/48296320423), [#52](https://github.com/dandi-cache/dandi-cache-utils/pull/52)).
- `AssetResolver` now finds a path in every version of a Dandiset, not only the one `dandi` picks when no version is given, which is the most recent published version.
  It tries that version first, so every path that resolved before resolves the same, then the draft, then the other published versions, newest first.
  The caches carry a path from whichever version's manifest held it and no version, so a path only the draft held, or one a newer release dropped, raised `NotFoundError` every time: `content-id-to-valid-nwb-file` recorded some 5,400 files as failing without opening them, across 45 Dandiset versions ([content-id-to-valid-nwb-file#25](https://github.com/dandi-cache/content-id-to-valid-nwb-file/pull/25)).
  `asset`, `content_url` and `created` take `content_id`, and with it only an asset holding that content counts. One path can hold different content in different versions: in 000971, 2,595 paths hold one blob in the draft and another in release `0.261013.1707`, so a lookup by path alone reads the release's bytes for the draft's content ID.
  `content_url` builds the URL from the asset's blob or Zarr ID instead of following the API's download redirect, which costs a request per asset and, for a Zarr asset, fell back to the API's own URL. `s3.zarr_url` is the Zarr counterpart of `s3.blob_url`, for a cache that holds the content ID and needs no lookup at all.
  `AssetResolver.dandiset` fetches the Dandiset rather than returning a lazy one, so "no such Dandiset" is raised there as documented, and not from each asset lookup after it. ([#49](https://github.com/dandi-cache/dandi-cache-utils/pull/49))
- `walk_hdf5_group` under `LINKS_FOLLOWED` no longer fails a file holding a soft link to a path that is not in it, which no number of retries could get past: the link is a leaf of the group that names it, neither a group nor a dataset. 65 files in the archive carry one (`/general/devices/camera_device N/model`, pointing at a device model that was never written), and `valid-nwb-file-to-out-degrees` and `valid-nwb-file-to-cophenetic-index` had been retrying them on every run.
- `RETRY` now reaches every item it retries, not only the first ones. Each run starts the retries at a different place in their sorted order, wrapping around, while the items never tried still come first and in order.
  The retries were sorted and started from the beginning every run, so a run that its time limit stopped partway through them retried the same items every time and never the rest. `valid-nwb-file-to-array-sizes` holds 393 files that timed out: each four-hour run got through the same 88, all of which timed out again, and the other 305 were never tried a second time.
- `run_incremental_update` given `recorded` now writes that whole mapping, not only the batch's results: what the caller added to it, changed in it or dropped from it before handing it over is recorded by the first write, appending what differs and rewriting the output only when an entry was dropped. Later checkpoints append as before.
  Since every output became a Zarr store, only the batch's results were appended, so a cache that filled in entries needing no processing lost them silently while logging that it had written them. `content-id-to-usage-dandiset-path` passes through every content ID that has a single Dandiset path: its first run on EMBER published 8 of its 6,061 records, and the DANDI cache was missing the 1,145 content IDs that had become unique since its store was made.
- The `workspace` subdataset on `derivatives` now links to the cache's own repository on GitHub.
  Its `url` was `.`, which git resolves but GitHub cannot, so GitHub showed `workspace @ <commit>` as plain text.
  It is now `../<name>.git`, which both resolve to the same repository, and every cache's next run rewrites it. ([#34](https://github.com/dandi-cache/dandi-cache-utils/pull/34))

### 📝 Documentation

- The `api` and `s3` modules and `StagedErrorLog` describe the archive's API rather than the DANDI API, since they serve an EMBER cache the same way ([#50](https://github.com/dandi-cache/dandi-cache-utils/pull/50)).

### 🏠 Internal

- A new base image now asks the caches of every archive to rebuild on it, `ember-cache`'s as well as `dandi-cache`'s, so an EMBER cache no longer stays on the base it was last built on until someone rebuilds it by hand. An organization the token cannot list still fails the run, after the others have been asked.
- Publishing the base images now asks every cache to rebuild its own image, through a `repository_dispatch` its build workflow listens for.
  A cache's image is built `FROM` the base and `FROM` resolves at build time, so a release reached ghcr and stopped there: a cache kept whatever base it was last built on until its Dockerfile or its dependencies happened to change.
  The caches are found by having a `cache.toml`, so one joins the fan-out by migrating rather than by being added to a list ([#7](https://github.com/dandi-cache/dandi-cache-utils/pull/7)).

- The image build now runs the test suite against the library as installed in the image, in both the `:latest` and `:nwb` stages.
  The test matrix only ever exercised the sources on the runner, where the extras the package must not import are not installed, so `check_core_imports.py` was passing partly by luck; inside the image they are present.

- Adopted the organization's `AGENTS.md` conventions.
  Every test carries the `ai_generated` marker, the tests import only what `__init__.py` exposes publicly (`dandi_cache_cli` among it, bound lazily so the library still imports without rich-click), and version resolution moved out of `__init__.py` into `_version.py`.

- `__version__` resolves from `pyproject.toml` -- from the installed distribution's metadata, or, for the copy vendored into the image and imported straight from `src/`, by reading the `pyproject.toml` shipped beside it.
  It is no longer a second copy of the version that can drift.
- The pipeline renders `cache.toml` by running `config.py` directly rather than through `python -m`, which drops a `runpy` warning and keeps the bootstrap independent of the command line.
  From the runner's virtual environment onwards it calls the installed `dandi-cache`.
- Every module declares `__all__` and a `__dir__` that returns it, not just the package and the three DANDI accessors.
  `dandi_cache.jsonl.<TAB>` listed `gzip`, `json`, `pathlib`, `shutil` and `typing` alongside its functions; it lists its functions now.
- The package declares its own completion surface.
  `dandi_cache.<TAB>` lists the API and the three accessor modules (`nwb`, `s3`, `api`) rather than the implementation modules bound as a side effect of the re-exports, and each accessor module lists what it defines rather than what it imports.
  `tests/check_core_imports.py` checks this alongside the standard-library-only rule.
