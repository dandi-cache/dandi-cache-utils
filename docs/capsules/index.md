# An operation as a STAMPED capsule

This page shows what a cache's operation looks like when it runs in a capsule of [generic-stamped-capsule](https://github.com/CodyCBakerPhD/generic-stamped-capsule), the framework that DANDI Validations now runs on.
It is a demonstration on the worked example, not a change to how caches run: `update_pipeline.sh` is untouched.

## What it changes

Today an operation reads the archive's bytes itself.
`nwb.walk_structure` streams each blob by its content ID with remfile, so the `datalad containers-run` record of an update names its upstream caches as inputs, and nothing of what it read from the archive.

In a capsule, the batch of blobs is a **source**:

1. `dandi_cache.write_blob_manifest` describes the batch as URL records, one per blob, with the size and SHA-256 an upstream cache or the archive's manifest gives.
2. The framework mints the source from that manifest, in a recorded run of its own: every blob becomes an annexed file named by its content ID, registered with its URL in the bucket.
   Nothing is downloaded.
3. The operation runs in the cache's image over the source, which it reads as plain files through a datalad-fuse mount, fetched as they are read.
   Its run record names `sourcedata/blobs` as its input.

So the record of a batch says which bytes it read, by their keys, and `datalad rerun` reads the same ones again.
The operation needs nothing of the archive: it opens a local path with `h5py` and calls `nwb.walk_hdf5_group`, which the library already has.

## The declaration

```{literalinclude} ../examples/valid-nwb-file-to-number-of-groups/capsule.toml
:language: toml
```

The batch's manifest, written with `write_blob_manifest` for the first three files of Dandiset 000006:

```{literalinclude} ../examples/valid-nwb-file-to-number-of-groups/blobs.urls.jsonl
:language: json
```

## The operation

```{literalinclude} ../examples/valid-nwb-file-to-number-of-groups/code/count_groups.py
:language: python
```

## What a run records

```text
Record valid-nwb-file-to-number-of-groups (successful)
[DATALAD RUNCMD] valid-nwb-file-to-number-of-groups: The number of groups in each NWB file of a batch of valid ones
[DATALAD] Configure containerized environment 'valid-nwb-file-to-number-of-groups'
[DATALAD RUNCMD] Mint sourcedata/blobs from sourcedata/blobs.urls.jsonl
Submit valid-nwb-file-to-number-of-groups
Start the capsule
```

The second run record names `sourcedata/blobs` as its input and `derivatives` as its output, and the capsule holds no content but the image's.

## What stays the library's

The capsule is one batch.
Everything around it is unchanged:

- **Which items a batch holds.** `select_new`, `select_stale` and the limits pick the content IDs that `write_blob_manifest` describes.
- **The record store.** The operation's JSON Lines are merged into `derivatives/<stem>.zarr` as before.
- **The pipeline.** Cloning `derivatives`, pinning the inputs and the image, pushing, and publishing `dist` stay with `update_pipeline.sh` and `dandi-cache-action`.

What the capsule takes over is the part between selecting a batch and recording it: reading the archive, running the operation in its image, and the record of both.
A cache that adopted it would hand `run_incremental_update`'s per-item reads to a capsule per batch, and keep the rest.

## What is not covered

- **Zarr assets.** A Zarr asset is a directory of objects, not one blob with one URL, so it cannot be a record of a source.
- **Per-item failure policies.** The operation above fails the batch on the first unreadable file.
  `SKIP`, `RECORD` and `RETRY` would move into the operation, or the batch would be re-selected without the failed item.
- **Time and memory limits per item.** The framework bounds a run, not an item.
