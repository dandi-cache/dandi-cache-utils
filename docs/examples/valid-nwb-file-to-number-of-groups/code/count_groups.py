"""The operation of a capsule: count the groups of every NWB file of a source.

A capsule of generic-stamped-capsule mints the batch's blobs as a source and runs this in the cache's
image, over the source, which it reads as plain files. It writes one lookup line per blob, keyed by
the blob's content ID, which names its file in the source (see `dandi_cache.blob_records`).

    python code/count_groups.py SOURCE_DIRECTORY OUTPUT_FILE
"""

import json
import pathlib
import sys

import h5py

import dandi_cache_utils as dandi_cache


def count_groups(path: pathlib.Path, /) -> int:
    with h5py.File(path, "r") as file:
        structure = dandi_cache.nwb.walk_hdf5_group(file)
    return structure.number_of_groups


def main() -> None:
    source, output = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w") as stream:
        for path in sorted(path for path in source.iterdir() if path.is_file()):
            number_of_groups = count_groups(path)
            stream.write(json.dumps({path.name: number_of_groups}) + "\n")
            print(f"{path.name}: {number_of_groups} groups", flush=True)


if __name__ == "__main__":
    main()
