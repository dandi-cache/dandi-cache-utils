"""Describe a batch of archive blobs as a source of a generic-stamped-capsule capsule.

A capsule of [generic-stamped-capsule](https://github.com/CodyCBakerPhD/generic-stamped-capsule)
reads its inputs as a source: a tree of annexed files, each registered with the URL of its content
and minted in a recorded run of its own, from a manifest of URL records. The operation then reads
plain files, and its `datalad containers-run` record names the source as its input. The bytes an
operation reads from the archive are part of its provenance, rather than reads it makes on its own.

This module writes that manifest for a batch of content IDs, in the framework's `urls` format: JSON
Lines, one record per blob, with its `path` in the source and its `url` in the archive's bucket.
A record that also gives the blob's `size` and `sha256` is minted without a request, under the
git-annex key of that digest. One without them is minted under a key made from its URL.

It imports nothing outside the standard library, so it needs none of the extras, and none of the
framework: the manifest is the whole interface.
"""

import collections.abc
import json
import pathlib

from . import s3


def blob_records(
    *,
    content_ids: collections.abc.Iterable[str],
    sizes: collections.abc.Mapping[str, int] | None = None,
    sha256s: collections.abc.Mapping[str, str] | None = None,
) -> list[dict]:
    """The URL record of each blob of a batch, as a generic-stamped-capsule `urls` manifest holds it.

    Each blob is named by its content ID in the source, so a capsule's operation reads
    `sourcedata/<source>/<content_id>` and keys what it records by the file's name.
    Its URL is the blob's in the bucket of the archive the dataset describes.
    A content ID given twice is described once.

    `sizes` and `sha256s` give what is known of a blob, by content ID, as an upstream cache or the
    archive's manifest records it. A digest is only given with a size, since git-annex keys content
    by both.
    """
    sizes = sizes or {}
    sha256s = sha256s or {}
    records = []
    for content_id in dict.fromkeys(content_ids):
        record: dict = {"path": content_id, "url": s3.blob_url(content_id)}
        if content_id in sizes:
            record["size"] = int(sizes[content_id])
            if content_id in sha256s:
                record["sha256"] = sha256s[content_id]
        records.append(record)
    return records


def write_blob_manifest(
    *,
    content_ids: collections.abc.Iterable[str],
    path: pathlib.Path,
    sizes: collections.abc.Mapping[str, int] | None = None,
    sha256s: collections.abc.Mapping[str, str] | None = None,
) -> pathlib.Path:
    """Write the `urls` manifest of a batch of blobs, which a capsule's `[[sources]]` names.

    The records are sorted by content ID, so the same batch always writes the same manifest, and a
    capsule mints its source again only when the batch changes.
    """
    records = sorted(
        blob_records(content_ids=content_ids, sizes=sizes, sha256s=sha256s),
        key=lambda record: record["path"],
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path
