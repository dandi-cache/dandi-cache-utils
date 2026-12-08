"""Resolving assets through the REST API of the cache's archive, DANDI's or EMBER's.

Three caches independently reimplemented the same three-line resolution, so it lives here once.
The client is always tokenless: a cache publishes its results publicly, so it must only ever see
public Dandisets, and running without a token is what guarantees that.

Prefer `dandi_cache_utils.s3` when a content ID alone is enough. The API is needed only when
the cache has to go from a Dandiset path to the bytes, or wants asset metadata such as `created`.
"""

import typing

from . import _archive, s3

#: What this module offers on `<TAB>`. Everything here is defined below; the module's own
#: imports are deliberately left out, which is what `__dir__` at the foot of the file enforces.
__all__ = [
    "AssetResolver",
    "client",
    "split_location",
]


def client():
    """A tokenless API client for the cache's archive, so only public Dandisets are ever reachable."""
    import dandi.dandiapi

    return dandi.dandiapi.DandiAPIClient(api_url=_archive.current().api_url)


class AssetResolver:
    """Resolves `(dandiset_id, path)` pairs to assets and their streamable S3 URLs, caching the lookups.

    A batch usually touches the same Dandiset many times in a row, and re-fetching it per asset is
    the difference between one request and hundreds.

    A path is looked for in every version of the Dandiset, not only the one `dandi` picks by
    default. The caches name an asset by a path read from whichever version's manifest held it,
    and carry no version. `dandi` resolves a Dandiset without a version to its most recent
    published version, so a path that only the draft holds, or that a newer release dropped, was
    never found. In `content-id-to-valid-nwb-file` that recorded some 5,400 files as failing
    without opening them.

    The versions are tried in a fixed order, and the first that holds the path wins:

    1. the version `dandi` picks by default, so every path that resolved before resolves the same;
    2. the draft;
    3. the other published versions, newest first.

    One path can hold different content in different versions. A caller that holds the content ID
    should pass it as `content_id`, and then only an asset holding that content counts. Without
    it, a path that a later version re-uploaded resolves to the content that version holds.
    """

    def __init__(self, api_client=None, /) -> None:
        self.client = api_client if api_client is not None else client()
        self._dandisets: dict = {}
        self._other_versions: dict = {}

    def dandiset(self, dandiset_id: str, /):
        """The remote Dandiset at its default version, fetched once and reused.

        Public because "no such Dandiset" and "no such asset within it" are different problems: a
        caller resolving several paths wants to report the first once, rather than once per path.
        Both raise `dandi.exceptions.NotFoundError`, so they can only be told apart by asking
        separately. It is fetched here rather than lazily, since a lazy one would only raise later,
        from the first asset lookup.
        """
        if dandiset_id not in self._dandisets:
            self._dandisets[dandiset_id] = self.client.get_dandiset(dandiset_id=dandiset_id, lazy=False)
        return self._dandisets[dandiset_id]

    def versions(self, dandiset_id: str, /) -> typing.Iterator:
        """The Dandiset at each of its versions, in the order a path is looked for.

        The default version comes first and costs nothing further. The rest are listed with one
        request, and only once some path is not in the default version.
        """
        dandiset = self.dandiset(dandiset_id)
        yield dandiset

        if dandiset_id not in self._other_versions:
            published = [
                version
                for version in dandiset.get_versions(order="-created")
                if version.identifier not in (dandiset.version_id, "draft")
            ]
            others = [dandiset.draft_version] if dandiset.version_id != "draft" else []
            self._other_versions[dandiset_id] = [dandiset.for_version(version) for version in others + published]
        yield from self._other_versions[dandiset_id]

    def asset(self, dandiset_id: str, path: str, /, *, content_id: str | None = None):
        """The remote asset at `path` within `dandiset_id`, from the first version that holds it.

        With `content_id`, only an asset holding that content counts. Raises
        `dandi.exceptions.NotFoundError` when no version has one.
        """
        import dandi.exceptions

        searched = []
        for dandiset in self.versions(dandiset_id):
            searched.append(dandiset.version_id)
            try:
                asset = dandiset.get_asset_by_path(path=path)
            except dandi.exceptions.NotFoundError:
                continue
            if content_id is None or _content_id(asset) == content_id:
                return asset

        holding = "" if content_id is None else f" holding {content_id}"
        message = (
            f"No asset at path {path!r}{holding} in any version of Dandiset {dandiset_id} ({', '.join(searched)})."
        )
        raise dandi.exceptions.NotFoundError(message)

    def content_url(self, dandiset_id: str, path: str, /, *, content_id: str | None = None) -> str:
        """The direct S3 URL of an asset, suitable for a streaming reader.

        Built from the asset's blob or Zarr ID rather than by following the API's download
        redirect, which costs a request and, for a Zarr asset, fails over to the API's own URL.
        A caller that already holds the content ID needs no lookup at all: `s3.blob_url` or
        `s3.zarr_url` gives the same URL.
        """
        asset = self.asset(dandiset_id, path, content_id=content_id)
        zarr_id = getattr(asset, "zarr", None)
        url = s3.zarr_url(zarr_id) if zarr_id is not None else s3.blob_url(asset.blob)
        return url

    def created(self, dandiset_id: str, path: str, /, *, content_id: str | None = None):
        """When an asset was created, used to break ties between several paths for one content ID."""
        return self.asset(dandiset_id, path, content_id=content_id).created


def _content_id(asset, /) -> str | None:
    """The blob or Zarr ID an asset holds, which is the content ID the caches key on."""
    return getattr(asset, "zarr", None) or getattr(asset, "blob", None)


def split_location(location: typing.Mapping, /) -> tuple[str, str]:
    """Unpack the `{dandiset_id: path}` single-entry mapping the caches use to name an asset."""
    ((dandiset_id, path),) = location.items()
    return dandiset_id, path


def __dir__() -> list[str]:
    return list(__all__)
