"""A batch of blobs, described as the source of a generic-stamped-capsule capsule.

No network: the manifest is only URL records, which the framework mints in a run of its own.
"""

import json

import pytest

import dandi_cache_utils as dandi_cache

FIRST = "063b9771-b0c0-4b84-8b7d-fb52929b3087"
SECOND = "1809f541-1cb1-48b8-b916-9a696bab488d"
SHA256 = "8d1e87886816241d34c0ca248fc564d325c3aae1a35d0b22e01900ab1bd1a442"


@pytest.mark.ai_generated
def test_each_blob_is_named_by_its_content_id_and_found_in_the_archives_bucket():
    records = dandi_cache.blob_records(content_ids=[FIRST, SECOND])

    assert records == [
        {"path": FIRST, "url": f"https://dandiarchive.s3.amazonaws.com/blobs/063/b97/{FIRST}"},
        {"path": SECOND, "url": f"https://dandiarchive.s3.amazonaws.com/blobs/180/9f5/{SECOND}"},
    ]


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("sizes", "sha256s", "expected"),
    [
        ({FIRST: 796920}, {FIRST: SHA256}, {"size": 796920, "sha256": SHA256}),
        ({FIRST: 796920}, {}, {"size": 796920}),
        # git-annex keys content by its size and its digest together, so a digest alone is not used.
        ({}, {FIRST: SHA256}, {}),
    ],
    ids=["size and digest", "size only", "digest only"],
)
def test_what_is_known_of_a_blob_is_recorded_with_it(sizes, sha256s, expected):
    (record,) = dandi_cache.blob_records(content_ids=[FIRST], sizes=sizes, sha256s=sha256s)

    assert {key: value for key, value in record.items() if key not in ("path", "url")} == expected


@pytest.mark.ai_generated
def test_a_content_id_given_twice_is_described_once():
    records = dandi_cache.blob_records(content_ids=[FIRST, SECOND, FIRST])

    assert [record["path"] for record in records] == [FIRST, SECOND]


@pytest.mark.ai_generated
def test_the_same_batch_always_writes_the_same_manifest(tmp_path):
    first = dandi_cache.write_blob_manifest(content_ids=[SECOND, FIRST], path=tmp_path / "a" / "blobs.urls.jsonl")
    second = dandi_cache.write_blob_manifest(content_ids=[FIRST, SECOND], path=tmp_path / "b" / "blobs.urls.jsonl")

    assert first.read_bytes() == second.read_bytes()
    lines = [json.loads(line) for line in first.read_text().splitlines()]
    assert [line["path"] for line in lines] == [FIRST, SECOND]
