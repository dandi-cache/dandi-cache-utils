"""The asset resolver, against a stand-in for the DANDI API client.

The caches name an asset by a path read from whichever version's manifest held it, and carry no
version, so what is pinned here is which version a path is found in and which content it is.
"""

import types

import pytest

from dandi_cache_utils import api, s3

dandi_exceptions = pytest.importorskip("dandi.exceptions")


class StubDandiset:
    """One version of a Dandiset: the slice of `RemoteDandiset` the resolver uses.

    `versions` maps each version ID to its `{path: asset}`, in the order `created` would sort
    them, oldest first. `requests` is shared by every version, so a test can count the lookups.
    """

    def __init__(self, identifier, version_id, versions, requests):
        self.identifier = identifier
        self.version_id = version_id
        self.versions = versions
        self.requests = requests

    @property
    def draft_version(self):
        return types.SimpleNamespace(identifier="draft")

    def get_versions(self, order=None):
        self.requests.append(("versions", order))
        ordered = list(self.versions)
        if order == "-created":
            ordered.reverse()
        return (types.SimpleNamespace(identifier=version_id) for version_id in ordered)

    def for_version(self, version):
        return StubDandiset(self.identifier, version.identifier, self.versions, self.requests)

    def get_asset_by_path(self, *, path):
        self.requests.append((self.version_id, path))
        assets = self.versions[self.version_id]
        if path not in assets:
            raise dandi_exceptions.NotFoundError(f"No asset at path {path!r} in version {self.version_id}.")
        return assets[path]


class StubClient:
    """Resolves a Dandiset without a version as `dandi` does: to its newest published version."""

    def __init__(self, dandisets):
        self.dandisets = dandisets
        self.requests = []

    def get_dandiset(self, *, dandiset_id, lazy=True):
        self.requests.append(("dandiset", dandiset_id, lazy))
        if dandiset_id not in self.dandisets:
            raise dandi_exceptions.NotFoundError(f"No such Dandiset: {dandiset_id!r}.")
        versions = self.dandisets[dandiset_id]
        published = [version_id for version_id in versions if version_id != "draft"]
        default = published[-1] if published else "draft"
        return StubDandiset(dandiset_id, default, versions, self.requests)


def blob(content_id, created="2024-01-01"):
    return types.SimpleNamespace(blob=content_id, created=created)


def zarr(content_id):
    return types.SimpleNamespace(zarr=content_id, created="2024-01-01")


@pytest.fixture
def archive():
    """000971 as it was found: a path re-uploaded with new content, and one only the draft holds."""
    return StubClient(
        {
            "000971": {
                "draft": {"a.nwb": blob("A-NEW", "2026-11-30"), "new.nwb": blob("006834d0")},
                "0.240802.2004": {"a.nwb": blob("A-OLD", "2024-06-18"), "dropped.nwb": blob("DROPPED")},
                "0.261013.1707": {"a.nwb": blob("A-OLD", "2024-06-18")},
            },
            "001412": {"draft": {"b.nwb": blob("B")}},
            "002015": {"draft": {"c.nwb.zarr": zarr("Z")}},
        }
    )


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("dandiset_id", "path", "expected"),
    [
        ("000971", "a.nwb", "A-OLD"),
        ("000971", "new.nwb", "006834d0"),
        ("000971", "dropped.nwb", "DROPPED"),
        ("001412", "b.nwb", "B"),
    ],
)
def test_a_path_is_found_in_whichever_version_holds_it(archive, dandiset_id, path, expected):
    """The default version first, so what resolved before still resolves the same, then the rest."""
    resolver = api.AssetResolver(archive)

    assert resolver.asset(dandiset_id, path).blob == expected


@pytest.mark.ai_generated
def test_the_versions_are_searched_default_then_draft_then_newest_first(archive):
    resolver = api.AssetResolver(archive)

    searched = [dandiset.version_id for dandiset in resolver.versions("000971")]

    assert searched == ["0.261013.1707", "draft", "0.240802.2004"]


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("content_id", "expected_created"),
    [
        ("A-OLD", "2024-06-18"),
        ("A-NEW", "2026-11-30"),
    ],
)
def test_a_content_id_picks_the_version_that_holds_that_content(archive, content_id, expected_created):
    """A path re-uploaded in the draft holds other content in the release `dandi` picks by default."""
    resolver = api.AssetResolver(archive)

    assert resolver.created("000971", "a.nwb", content_id=content_id) == expected_created


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("path", "content_id", "expected_message"),
    [
        ("missing.nwb", None, "No asset at path 'missing.nwb' in any version of Dandiset 000971"),
        ("a.nwb", "ELSEWHERE", "No asset at path 'a.nwb' holding ELSEWHERE in any version of Dandiset 000971"),
    ],
)
def test_a_path_no_version_holds_is_not_found(archive, path, content_id, expected_message):
    resolver = api.AssetResolver(archive)

    with pytest.raises(dandi_exceptions.NotFoundError, match=expected_message):
        resolver.asset("000971", path, content_id=content_id)


@pytest.mark.ai_generated
def test_no_such_dandiset_is_reported_by_dandiset_itself(archive):
    """Fetched eagerly, so a caller can tell a missing Dandiset from a missing asset."""
    resolver = api.AssetResolver(archive)

    with pytest.raises(dandi_exceptions.NotFoundError, match="No such Dandiset"):
        resolver.dandiset("000403")

    assert archive.requests == [("dandiset", "000403", False)]


@pytest.mark.ai_generated
def test_the_other_versions_are_listed_only_when_needed_and_only_once(archive):
    resolver = api.AssetResolver(archive)

    resolver.asset("000971", "a.nwb")
    assert ("versions", "-created") not in archive.requests

    resolver.asset("000971", "new.nwb")
    resolver.asset("000971", "dropped.nwb")
    assert archive.requests.count(("versions", "-created")) == 1
    assert archive.requests.count(("dandiset", "000971", False)) == 1


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("dandiset_id", "path", "expected"),
    [
        ("000971", "new.nwb", "https://dandiarchive.s3.amazonaws.com/blobs/006/834/006834d0"),
        ("002015", "c.nwb.zarr", "https://dandiarchive.s3.amazonaws.com/zarr/Z/"),
    ],
)
def test_the_content_url_is_built_from_the_blob_or_zarr_id(archive, dandiset_id, path, expected):
    resolver = api.AssetResolver(archive)

    assert resolver.content_url(dandiset_id, path) == expected


@pytest.mark.ai_generated
def test_a_zarr_url_is_its_store_root():
    assert s3.zarr_url("0a1b2c3d") == "https://dandiarchive.s3.amazonaws.com/zarr/0a1b2c3d/"
