"""The declarative description of a cache, read from its `cache.toml`.

This is the single source of truth that both halves of the pipeline read: the Python update
logic imports `load_config`, and the pipeline script evaluates the output of
`python3 config.py cache.toml` to learn the same facts. Everything a cache repository used to
spell out twice -- once in `update_pipeline.sh` and once in `code/update.py` -- is declared here
exactly once.

This module deliberately imports nothing outside the standard library. The pipeline script
parses `cache.toml` with the CI runner's bare `python3`, before any environment is built, so
adding a third-party import here would break the orchestration.
"""

import dataclasses
import itertools
import os
import pathlib
import re
import shlex
import sys
import tomllib
import typing
import warnings

CONFIG_FILE_NAME = "cache.toml"


@dataclasses.dataclass(frozen=True)
class Archive:
    """Where one archive keeps its data and its caches.

    EMBER runs the DANDI archive software with its own bucket and API, and lays the bucket out the
    same way, so a cache of it is a DANDI cache pointed somewhere else. What differs is collected
    here, once, and a cache names its archive with `cache.archive`; one that names none describes
    DANDI.

    EMBER's sandbox is a third archive of the same kind, and an exception. A cache describes
    production from its first run, as every other cache does. The sandbox is only for one whose
    output is unusually delicate or consequential, such as one that feeds another team's
    dashboard, and that is worth trying against test data first. Its caches live in
    `ember-cache` too, so such a cache moves to production by that one key, with the same
    repository and image.
    """

    name: str
    #: The GitHub organization its caches live in and publish their runtime images under.
    organization: str
    bucket: str
    region: str
    api_url: str

    @property
    def public_base_url(self) -> str:
        """The public HTTPS root of the bucket, for streaming readers."""
        return f"https://{self.bucket}.s3.amazonaws.com"


ARCHIVES = {
    archive.name: archive
    for archive in (
        Archive(
            name="dandi",
            organization="dandi-cache",
            bucket="dandiarchive",
            region="us-east-2",
            api_url="https://api.dandiarchive.org/api",
        ),
        Archive(
            name="ember",
            organization="ember-cache",
            bucket="ember-open-data",
            region="us-east-1",
            api_url="https://api-dandi.emberarchive.org/api",
        ),
        Archive(
            name="ember-sandbox",
            organization="ember-cache",
            bucket="ember-public-data-sandbox",
            region="us-east-1",
            api_url="https://api-dandi.sandbox.emberarchive.org/api",
        ),
    )
}
DEFAULT_ARCHIVE = "dandi"


def archive(name: str, /) -> Archive:
    """The archive called `name`, with a helpful error listing the known ones."""
    if name not in ARCHIVES:
        known = ", ".join(sorted(ARCHIVES))
        raise ValueError(f"`cache.archive` is {name!r}; expected one of: {known}.")
    return ARCHIVES[name]


# Every cache of an archive lives in that archive's organization and publishes its runtime image
# there, so both are derived from the cache name and its `archive` rather than repeated in each
# `cache.toml`. This library itself lives in DANDI's.
ORGANIZATION = ARCHIVES[DEFAULT_ARCHIVE].organization
REPOSITORY_URL_TEMPLATE = "https://github.com/{organization}/{name}.git"
IMAGE_TEMPLATE = "ghcr.io/{organization}/{name}"

#: GitHub refuses any file over 100 MiB, so a push of `derivatives` carrying one fails outright,
#: after the whole run's work is done. Every output is kept as a Zarr store whose chunk files are cut
#: at `cache.chunk_bytes`, so no output ever holds a file near it.
GITHUB_FILE_LIMIT_BYTES = 100 * 1024 * 1024

#: The size of each chunk file of an output's Zarr store, unless `cache.chunk_bytes` says otherwise:
#: 48 MiB, under the 50 MiB at which GitHub warns about a file on every push, and well under its
#: 100 MiB limit. An existing store keeps the chunk size it was made with.
DEFAULT_CHUNK_BYTES = 48 * 2**20

#: The `cache.toml` keys of the layouts there used to be a choice between, before every output became
#: a Zarr store. They are read and ignored, with a warning, so a cache that still declares one keeps
#: working until it is tidied.
# TODO: remove this, and the legacy-layout support below, a couple of weeks after every cache has a Zarr store.
REMOVED_LAYOUT_KEYS = ("split", "split_digits", "split_files", "publish_split", "zarr", "zarr_chunk_bytes")

_HEX_DIGITS = "0123456789abcdef"

# TODO: remove this legacy-layout support a couple of weeks after every cache has moved to Zarr stores.
#: How many files an output was kept as before it became a store, when it was split by key prefix:
#: one per leading hexadecimal digit of its keys, per leading pair, or per leading three. They are
#: still read, once, to move such an output into its store, and when an upstream cache has not yet
#: moved.
SPLIT_FILE_COUNTS = (16, 256, 4096)


def split_names(name: str, /, files: int = 16) -> list[str]:
    """The files an output was kept as when split, e.g. `<stem>_0.jsonl` to `<stem>_f.jsonl`."""
    if files not in SPLIT_FILE_COUNTS:
        raise ValueError(f"An output used to be split into {SPLIT_FILE_COUNTS} files, not {files}.")
    width = SPLIT_FILE_COUNTS.index(files) + 1
    path = pathlib.PurePosixPath(name)
    return [f"{path.stem}_{''.join(digits)}{path.suffix}" for digits in itertools.product(_HEX_DIGITS, repeat=width)]


# Caches publish their data on a dedicated branch; their default branch holds only code.
DEFAULT_INPUT_BRANCH = "derivatives"

# The three shapes an upstream cache's JSON Lines file can take, as consumed by
# `dandi_cache_utils.jsonl.read_input`:
#   lookup   one single-key object per line, merged into one `{key: value}` mapping
#   records  one independent JSON value per line, kept as a list
#   ids      one bare scalar per line, collected into a set
INPUT_FORMATS = ("lookup", "records", "ids")

DEFAULT_OPERATION = "update"


@dataclasses.dataclass(frozen=True)
class InputCache:
    """An upstream cache registered as a DataLad input subdataset of this one."""

    name: str
    url: str
    path: str
    branch: str
    file_name: str
    format: str
    #: Read over HTTPS at the pinned commit, one chunk at a time, rather than cloned. See `_remote`.
    stream: bool = False

    @property
    def relative_file_path(self) -> pathlib.PurePosixPath:
        """The input file's path relative to the cache's base directory."""
        return pathlib.PurePosixPath(self.path) / "derivatives" / self.file_name


@dataclasses.dataclass(frozen=True)
class Operation:
    """One entry point of a cache: the ordinary `update`, plus any extras such as `refresh`.

    Both limits bound how much work one run does; neither bounds what the run publishes. `limit`
    is how much a scheduled run gets through, and `testing_limit` is the smallest batch that still
    exercises the operation end to end, for `--testing`.
    """

    name: str
    script: str
    label: str
    limit: int | None
    testing_limit: int | None = None


@dataclasses.dataclass(frozen=True)
class CacheConfig:
    """The full declarative description of one cache repository."""

    name: str
    file_stem: str
    image: str
    outputs: tuple[str, ...]
    inputs: tuple[InputCache, ...]
    operations: dict[str, Operation]
    #: The BIDS study description, published with the dataset on both `derivatives` and `dist`.
    description: dict = dataclasses.field(default_factory=dict)
    #: The size in bytes of each chunk file of an output's Zarr store, which is also the longest record
    #: it can hold. See `dandi_cache_utils._zarr`.
    chunk_bytes: int = DEFAULT_CHUNK_BYTES

    #: The archive the cache describes, which decides the bucket, the API and the organization.
    archive: str = DEFAULT_ARCHIVE

    #: The repository root, when the config was read from a file; used as the default base directory.
    directory: pathlib.Path | None = None

    @property
    def organization(self) -> str:
        """The GitHub organization this cache, and every cache it reads, lives in."""
        return archive(self.archive).organization

    @property
    def url(self) -> str:
        """This cache's own repository."""
        return REPOSITORY_URL_TEMPLATE.format(organization=self.organization, name=self.name)

    @property
    def cache_file_name(self) -> str:
        """The primary derivatives file name, e.g. `my_cache.jsonl`."""
        return f"{self.file_stem}.jsonl"

    def operation(self, name: str, /) -> Operation:
        """Look up one operation by name, with a helpful error listing the declared ones."""
        if name not in self.operations:
            declared = ", ".join(sorted(self.operations)) or "none"
            raise KeyError(f"No operation named {name!r} in {CONFIG_FILE_NAME} (declared: {declared}).")
        return self.operations[name]

    def input(self, name: str, /) -> InputCache:
        """Look up one input cache by its repository name."""
        for input_cache in self.inputs:
            if input_cache.name == name:
                return input_cache
        declared = ", ".join(input_cache.name for input_cache in self.inputs) or "none"
        raise KeyError(f"No input named {name!r} in {CONFIG_FILE_NAME} (declared: {declared}).")

    @property
    def only_input(self) -> InputCache:
        """The single input cache, for the common one-input case."""
        if len(self.inputs) != 1:
            raise ValueError(f"{self.name} declares {len(self.inputs)} inputs; name the one you want with `input()`.")
        return self.inputs[0]


def _require_mapping(value: typing.Any, /, *, where: str) -> dict:
    if not isinstance(value, dict):
        raise TypeError(f"`{where}` in {CONFIG_FILE_NAME} must be a table, got {type(value).__name__}.")
    return value


def _parse_input(raw: dict, /, *, organization: str) -> InputCache:
    name = raw.get("name")
    if not name:
        raise ValueError(f"Every `[[inputs]]` entry in {CONFIG_FILE_NAME} requires a `name`.")

    input_format = raw.get("format", "lookup")
    if input_format not in INPUT_FORMATS:
        allowed = ", ".join(INPUT_FORMATS)
        raise ValueError(f"Input {name!r} has format {input_format!r}; expected one of: {allowed}.")

    stream = raw.get("stream", False)
    if not isinstance(stream, bool):
        raise TypeError(f"Input {name!r} has stream {stream!r}; expected true or false.")
    url = raw.get("url", REPOSITORY_URL_TEMPLATE.format(organization=organization, name=name))
    # Streaming reads the upstream's files from GitHub's raw file service, so only a GitHub repository
    # can be streamed. Checked here rather than at the first read, so the mistake fails the config.
    if stream and not re.match(r"^https://github\.com/[^/]+/[^/]+?(?:\.git)?/?$", url):
        raise ValueError(f"Input {name!r} is streamed, which needs a GitHub repository URL, not {url!r}.")

    return InputCache(
        name=name,
        url=url,
        path=raw.get("path", f"sourcedata/{name}"),
        branch=raw.get("branch", DEFAULT_INPUT_BRANCH),
        file_name=raw.get("file", f'{name.replace("-", "_")}.jsonl'),
        format=input_format,
        stream=stream,
    )


def _parse_limit(entry: dict, key: str, /, *, operation: str) -> int | None:
    """One of an operation's two batch caps, validated as a positive integer if it is given at all."""
    value = entry.get(key)
    if value is None:
        return None
    # `isinstance(True, int)` is true in Python, and a `limit = true` is a mistake worth naming.
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"Operation {operation!r} has {key} {value!r}; expected a positive integer or no {key}.")
    return value


def _parse_operations(raw: dict, /, *, cache_name: str) -> dict[str, Operation]:
    operations = {}
    for name, entry in raw.items():
        entry = _require_mapping(entry, where=f"operations.{name}")
        limit = _parse_limit(entry, "limit", operation=name)
        testing_limit = _parse_limit(entry, "testing_limit", operation=name)
        # A testing run is meant to be the smallest batch that still exercises the operation, so a
        # testing limit above the scheduled one is a configuration mistake rather than a preference.
        if limit is not None and testing_limit is not None and testing_limit > limit:
            raise ValueError(
                f"Operation {name!r} has testing_limit {testing_limit} above its limit {limit}; "
                "a testing run must not be larger than a scheduled one."
            )
        operations[name] = Operation(
            name=name,
            script=entry.get("script", f"code/{name}.py"),
            label=entry.get("label", name.capitalize()),
            limit=limit,
            testing_limit=testing_limit,
        )

    # Every cache can always be updated, even when it declares no `[operations]` table at all.
    if DEFAULT_OPERATION not in operations:
        operations[DEFAULT_OPERATION] = Operation(
            name=DEFAULT_OPERATION,
            script=f"code/{DEFAULT_OPERATION}.py",
            label=DEFAULT_OPERATION.capitalize(),
            limit=None,
        )

    for operation in operations.values():
        if operation.script.startswith("/") or ".." in pathlib.PurePosixPath(operation.script).parts:
            raise ValueError(f"Operation {operation.name!r} of {cache_name} must name a path inside the repository.")
    return operations


#: The current BIDS release, which every cache declares unless it says otherwise, so that the
#: family moves forward together rather than one repository at a time.
DEFAULT_BIDS_VERSION = "1.11.1"
DEFAULT_LICENSE = "CC-BY-4.0"

#: This library, named as the process that generates every cache, for BIDS `GeneratedBy`.
LIBRARY_NAME = "dandi-cache-utils"
LIBRARY_URL = f"https://github.com/{ORGANIZATION}/{LIBRARY_NAME}"


def _parse_description(raw: dict, /, *, name: str, inputs: tuple, organization: str) -> dict:
    """Build the BIDS `dataset_description.json` contents from the `[description]` table.

    Generating it from `cache.toml` is what lets a cache repository drop the hand-maintained file
    that only ever differed from its neighbours by one `Name` field -- and it removes a whole class
    of drift, such as one cache quietly declaring a different BIDS version and no license.

    `Name` and `BIDSVersion` are all BIDS requires. The rest is what it recommends, and most of it
    is already declared elsewhere in this file: a cache's upstream caches are its `SourceDatasets`,
    so the one place that lists them fills in both.
    """
    description = {
        "Name": raw.get("title", name),
        "BIDSVersion": raw.get("bids_version", DEFAULT_BIDS_VERSION),
        "DatasetType": "study",
        "License": raw.get("license", DEFAULT_LICENSE),
    }
    # Optional in BIDS, and an empty list would assert there are none rather than leave it
    # undeclared, so a cache that names no authors publishes no `Authors` key.
    if raw.get("authors"):
        description["Authors"] = list(raw["authors"])
    if raw.get("keywords"):
        description["Keywords"] = list(raw["keywords"])
    description["ReferencesAndLinks"] = list(
        raw.get("references", [f"https://github.com/{organization}/{name}"]),
    )
    if inputs:
        description["SourceDatasets"] = [{"URL": input_cache.url} for input_cache in inputs]
    return description


def dataset_description(config: "CacheConfig", /, *, version: str | None = None) -> dict:
    """The BIDS document to publish: what the cache declares, plus how this copy was generated.

    `GeneratedBy` describes the process that produced the dataset in hand rather than anything the
    cache declares about itself, so it is added here, by whoever knows which version of the library
    is doing the generating. Without a `version` the entry is still valid -- BIDS requires only
    `Name` of a `GeneratedBy` entry -- and simply does not claim one.
    """
    generated_by = {"Name": LIBRARY_NAME}
    if version is not None:
        generated_by["Version"] = version
    generated_by["CodeURL"] = LIBRARY_URL
    generated_by["Container"] = {"ContainerType": "docker", "ContainerTag": config.image}

    return {**config.description, "GeneratedBy": [generated_by]}


def parse_config(raw: dict, /, *, directory: pathlib.Path | None = None) -> CacheConfig:
    """Build a `CacheConfig` from an already-parsed `cache.toml` mapping."""
    cache = _require_mapping(raw.get("cache", {}), where="cache")

    name = cache.get("name")
    if not name:
        raise ValueError(f"{CONFIG_FILE_NAME} requires `cache.name` (the hyphenated repository name).")
    if name != name.lower() or "_" in name or " " in name:
        raise ValueError(f"`cache.name` must be the lowercase, hyphenated repository name; got {name!r}.")

    file_stem = cache.get("file_stem", name.replace("-", "_"))
    outputs = tuple(cache.get("outputs", [f"{file_stem}.jsonl"]))
    if not outputs:
        raise ValueError(f"{name} declares no `cache.outputs`; at least one derivatives file must be published.")
    for output in outputs:
        if not output.endswith(".jsonl"):
            raise ValueError(f"`cache.outputs` entry {output!r} must be a `.jsonl` file name.")
    for key in REMOVED_LAYOUT_KEYS:
        if key in cache:
            warnings.warn(
                f"`cache.{key}` is ignored: every output is kept as a Zarr store now, so remove it from "
                f"{CONFIG_FILE_NAME}.",
                stacklevel=2,
            )
    chunk_bytes = cache.get("chunk_bytes", DEFAULT_CHUNK_BYTES)
    if isinstance(chunk_bytes, bool) or not isinstance(chunk_bytes, int) or chunk_bytes < 1_000:
        raise ValueError(f"`cache.chunk_bytes` must be a whole number of bytes, got {chunk_bytes!r}.")
    if chunk_bytes > GITHUB_FILE_LIMIT_BYTES:
        raise ValueError(
            f"`cache.chunk_bytes` is {chunk_bytes:,}, past GitHub's limit of {GITHUB_FILE_LIMIT_BYTES:,} "
            "bytes for one file."
        )

    archive_name = cache.get("archive", DEFAULT_ARCHIVE)
    if not isinstance(archive_name, str):
        raise TypeError(f"`cache.archive` must be a string, got {type(archive_name).__name__}.")
    organization = archive(archive_name).organization

    inputs = tuple(_parse_input(entry, organization=organization) for entry in raw.get("inputs", []))
    input_paths = [input_cache.path for input_cache in inputs]
    if len(set(input_paths)) != len(input_paths):
        raise ValueError(f"{name} declares two inputs at the same `path`; each needs its own `sourcedata/` location.")

    return CacheConfig(
        name=name,
        file_stem=file_stem,
        image=cache.get("image", IMAGE_TEMPLATE.format(organization=organization, name=name)),
        outputs=outputs,
        chunk_bytes=chunk_bytes,
        inputs=inputs,
        operations=_parse_operations(_require_mapping(raw.get("operations", {}), where="operations"), cache_name=name),
        description=_parse_description(
            _require_mapping(raw.get("description", {}), where="description"),
            name=name,
            inputs=inputs,
            organization=organization,
        ),
        archive=archive_name,
        directory=directory,
    )


#: Set by the pipeline so the container never has to guess where the repository was mounted.
CONFIG_PATH_VARIABLE = "DANDI_CACHE_CONFIG"


def find_config(start: pathlib.Path | str | None = None, /) -> pathlib.Path:
    """Locate a cache's `cache.toml`.

    The search order is what makes one library work in all three places a cache runs: the pipeline
    container (where the repository is bind-mounted at an arbitrary path and the variable is set),
    a developer's checkout, and the tests.

    1. `$DANDI_CACHE_CONFIG`, if set.
    2. Upward from `start`, when given.
    3. Upward from the directory of the running entry point (`code/update.py` -> the repository root).
    4. Upward from the current working directory.
    """
    from_environment = os.environ.get(CONFIG_PATH_VARIABLE)
    if from_environment:
        candidate = pathlib.Path(from_environment)
        if not candidate.is_file():
            raise FileNotFoundError(f"{CONFIG_PATH_VARIABLE} points at {candidate}, which is not a file.")
        return candidate

    searched = []
    starting_points = [pathlib.Path(start)] if start is not None else []
    if not starting_points:
        script = pathlib.Path(sys.argv[0]).resolve().parent if sys.argv and sys.argv[0] else None
        starting_points = [point for point in (script, pathlib.Path.cwd()) if point is not None]

    for starting_point in starting_points:
        starting_point = starting_point.resolve()
        searched.append(str(starting_point))
        for candidate_directory in (starting_point, *starting_point.parents):
            candidate = candidate_directory / CONFIG_FILE_NAME
            if candidate.is_file():
                return candidate

    raise FileNotFoundError(
        f"No {CONFIG_FILE_NAME} found in {' or '.join(searched)} or any parent directory. "
        f"Set {CONFIG_PATH_VARIABLE} to point at it explicitly."
    )


def load_config(start: pathlib.Path | str | None = None, /) -> CacheConfig:
    """Find and read a cache's `cache.toml`; see `find_config` for the search order."""
    return read_config(find_config(start))


def read_config(file_path: pathlib.Path | str, /) -> CacheConfig:
    """Read and validate one `cache.toml` file."""
    file_path = pathlib.Path(file_path)
    with file_path.open(mode="rb") as file_stream:
        raw = tomllib.load(file_stream)
    try:
        return parse_config(raw, directory=file_path.resolve().parent)
    except (ValueError, TypeError) as exception:
        raise type(exception)(f"{file_path}: {exception}") from exception


def _shell_array(name: str, values: typing.Iterable[str], /) -> str:
    quoted = " ".join(shlex.quote(value) for value in values)
    return f"{name}=({quoted})"


def as_shell(config: CacheConfig, /, *, operation: str = DEFAULT_OPERATION) -> str:
    """Render the config as bash assignments for `update_pipeline.sh` to `eval`.

    Emitting the arrays from here -- rather than hand-maintaining them in each cache's shell
    script -- is what lets one orchestrator serve a cache with no inputs and a cache with three.
    """
    selected = config.operation(operation)
    lines = [
        f"CACHE_NAME={shlex.quote(config.name)}",
        f"CACHE_FILE_STEM={shlex.quote(config.file_stem)}",
        f"CACHE_IMAGE={shlex.quote(config.image)}",
        f"CACHE_URL={shlex.quote(config.url)}",
        _shell_array("CACHE_OUTPUTS", config.outputs),
        _shell_array("INPUT_PATHS", [input_cache.path for input_cache in config.inputs]),
        _shell_array("INPUT_URLS", [input_cache.url for input_cache in config.inputs]),
        _shell_array("INPUT_BRANCHES", [input_cache.branch for input_cache in config.inputs]),
        _shell_array("INPUT_STREAMED", ["true" if input_cache.stream else "false" for input_cache in config.inputs]),
        f"OPERATION_NAME={shlex.quote(selected.name)}",
        f"OPERATION_SCRIPT={shlex.quote(selected.script)}",
        f"OPERATION_LABEL={shlex.quote(selected.label)}",
        f"OPERATION_DEFAULT_LIMIT={shlex.quote('' if selected.limit is None else str(selected.limit))}",
    ]
    return "\n".join(lines)


def describe(config: CacheConfig, /) -> str:
    """A human-readable summary of a cache's configuration."""
    lines = [
        f"cache:      {config.name}",
        f"image:      {config.image}",
        f"outputs:    {', '.join(config.outputs)}",
        f"chunks:     {config.chunk_bytes:,} bytes per Zarr chunk",
        f"operations: {', '.join(sorted(config.operations))}",
    ]
    lines.extend(
        f"input:      {entry.name} ({entry.format}) @ {entry.branch} -> {'streamed' if entry.stream else entry.path}"
        for entry in config.inputs
    )
    return "\n".join(lines)


def _main(argv: list[str] | None = None) -> None:
    """The bootstrap entry point, run as a plain script by the pipeline.

    This is deliberately not part of the `dandi-cache` command: the pipeline renders the config
    before the runner has an environment, so this path must work with a bare `python3` and the
    vendored sources alone. `dandi-cache config shell` prints the same thing, once there is an
    environment to run it in.
    """
    import argparse

    parser = argparse.ArgumentParser(description="Render a DANDI cache's cache.toml as bash assignments.")
    parser.add_argument("config", type=pathlib.Path, nargs="?", default=None, help=f"Path to {CONFIG_FILE_NAME}.")
    parser.add_argument("--operation", default=DEFAULT_OPERATION, help="Which operation to render.")
    arguments = parser.parse_args(argv)

    config = read_config(arguments.config) if arguments.config is not None else load_config()
    print(as_shell(config, operation=arguments.operation))


if __name__ == "__main__":
    _main()
