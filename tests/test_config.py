"""Tests for the declarative cache configuration."""

import pathlib

import pytest

import dandi_cache_utils as dandi_cache


def write_config(directory: pathlib.Path, text: str) -> pathlib.Path:
    file_path = directory / dandi_cache.CONFIG_FILE_NAME
    file_path.write_text(text)
    return file_path


@pytest.mark.ai_generated
def test_defaults_are_derived_from_the_cache_name(tmp_path):
    file_path = write_config(tmp_path, '[cache]\nname = "valid-nwb-file-to-number-of-groups"\n')

    parsed = dandi_cache.read_config(file_path)

    assert parsed.file_stem == "valid_nwb_file_to_number_of_groups"
    assert parsed.cache_file_name == "valid_nwb_file_to_number_of_groups.jsonl"
    assert parsed.image == "ghcr.io/dandi-cache/valid-nwb-file-to-number-of-groups"
    assert parsed.outputs == ("valid_nwb_file_to_number_of_groups.jsonl",)
    assert parsed.directory == tmp_path.resolve()


@pytest.mark.ai_generated
@pytest.mark.parametrize("archive", ["ember", "ember-sandbox"])
def test_an_ember_cache_lives_in_the_ember_organization(tmp_path, archive):
    """The archive decides where the cache, its image and every cache it reads are found.

    The sandbox shares production's organization, so a cache moves between the two by one key.
    """
    file_path = write_config(
        tmp_path,
        f'[cache]\nname = "my-cache"\narchive = "{archive}"\n\n[[inputs]]\nname = "content-id-to-dandiset-paths"\n',
    )

    parsed = dandi_cache.read_config(file_path)

    assert parsed.archive == archive
    assert parsed.image == "ghcr.io/ember-cache/my-cache"
    assert parsed.url == "https://github.com/ember-cache/my-cache.git"
    assert parsed.only_input.url == "https://github.com/ember-cache/content-id-to-dandiset-paths.git"
    assert parsed.description["ReferencesAndLinks"] == ["https://github.com/ember-cache/my-cache"]
    assert "CACHE_URL=https://github.com/ember-cache/my-cache.git" in dandi_cache.as_shell(parsed).splitlines()


@pytest.mark.ai_generated
def test_a_cache_that_names_no_archive_describes_dandi(tmp_path):
    parsed = dandi_cache.read_config(write_config(tmp_path, '[cache]\nname = "my-cache"\n'))

    assert parsed.archive == "dandi"
    assert parsed.url == "https://github.com/dandi-cache/my-cache.git"


@pytest.mark.ai_generated
def test_an_unknown_archive_names_the_known_ones(tmp_path):
    file_path = write_config(tmp_path, '[cache]\nname = "my-cache"\narchive = "elsewhere"\n')

    with pytest.raises(ValueError, match="dandi, ember"):
        dandi_cache.read_config(file_path)


@pytest.mark.ai_generated
def test_an_input_needs_only_its_name(tmp_path):
    file_path = write_config(
        tmp_path,
        '[cache]\nname = "my-cache"\n\n[[inputs]]\nname = "content-id-to-valid-nwb-file"\n',
    )

    only_input = dandi_cache.read_config(file_path).only_input

    assert only_input.url == "https://github.com/dandi-cache/content-id-to-valid-nwb-file.git"
    assert only_input.path == "sourcedata/content-id-to-valid-nwb-file"
    assert only_input.branch == "derivatives"
    assert only_input.file_name == "content_id_to_valid_nwb_file.jsonl"
    assert only_input.format == "lookup"
    assert str(only_input.relative_file_path) == (
        "sourcedata/content-id-to-valid-nwb-file/derivatives/content_id_to_valid_nwb_file.jsonl"
    )


@pytest.mark.ai_generated
def test_several_inputs_are_kept_in_order(tmp_path):
    file_path = write_config(
        tmp_path,
        "\n".join(
            [
                "[cache]",
                'name = "qualifying-aind-content-ids"',
                "",
                "[[inputs]]",
                'name = "qualifying-lfp-content-ids"',
                "",
                "[[inputs]]",
                'name = "content-id-to-usage-dandiset-path"',
                "",
                "[[inputs]]",
                'name = "content-id-to-valid-nwb-file"',
                "",
            ]
        ),
    )

    parsed = dandi_cache.read_config(file_path)

    assert [entry.name for entry in parsed.inputs] == [
        "qualifying-lfp-content-ids",
        "content-id-to-usage-dandiset-path",
        "content-id-to-valid-nwb-file",
    ]
    assert parsed.input("content-id-to-valid-nwb-file").path == "sourcedata/content-id-to-valid-nwb-file"


@pytest.mark.ai_generated
def test_update_is_always_an_operation(tmp_path):
    file_path = write_config(tmp_path, '[cache]\nname = "my-cache"\n')

    update = dandi_cache.read_config(file_path).operation("update")

    assert update.script == "code/update.py"
    assert update.label == "Update"
    assert update.limit is None


@pytest.mark.ai_generated
def test_extra_operations_are_declared(tmp_path):
    file_path = write_config(
        tmp_path,
        '[cache]\nname = "my-cache"\n\n[operations.update]\nlimit = 500\n\n[operations.refresh]\nlabel = "Refresh"\n',
    )

    parsed = dandi_cache.read_config(file_path)

    assert parsed.operation("update").limit == 500
    assert parsed.operation("refresh").script == "code/refresh.py"
    assert parsed.operation("refresh").label == "Refresh"


@pytest.mark.ai_generated
def test_an_operation_declares_both_of_its_batch_sizes(tmp_path):
    file_path = write_config(
        tmp_path,
        '[cache]\nname = "my-cache"\n\n[operations.update]\nlimit = 500\ntesting_limit = 2\n',
    )

    update = dandi_cache.read_config(file_path).operation("update")

    assert update.limit == 500
    assert update.testing_limit == 2


@pytest.mark.ai_generated
def test_an_unknown_operation_names_the_declared_ones(tmp_path):
    parsed = dandi_cache.read_config(write_config(tmp_path, '[cache]\nname = "my-cache"\n'))

    with pytest.raises(KeyError, match="update"):
        parsed.operation("rebuild")


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    "text",
    [
        '[cache]\nfile_stem = "no_name"\n',
        '[cache]\nname = "Not_Hyphenated"\n',
        '[cache]\nname = "my-cache"\noutputs = ["results.yaml"]\n',
        '[cache]\nname = "my-cache"\n\n[[inputs]]\nname = "a"\nformat = "yaml"\n',
        '[cache]\nname = "my-cache"\n\n[operations.update]\nlimit = 0\n',
        '[cache]\nname = "my-cache"\n\n[operations.update]\nlimit = true\n',
        '[cache]\nname = "my-cache"\n\n[operations.update]\ntesting_limit = 0\n',
        # A testing run larger than a scheduled one is a mistake rather than a preference.
        '[cache]\nname = "my-cache"\n\n[operations.update]\nlimit = 5\ntesting_limit = 10\n',
        '[cache]\nname = "my-cache"\n\n[operations.update]\nscript = "../outside.py"\n',
    ],
)
def test_invalid_configurations_are_rejected(tmp_path, text):
    file_path = write_config(tmp_path, text)

    with pytest.raises((ValueError, TypeError)):
        dandi_cache.read_config(file_path)


@pytest.mark.ai_generated
def test_an_input_can_be_streamed(tmp_path):
    file_path = write_config(
        tmp_path,
        '[cache]\nname = "my-cache"\n\n[[inputs]]\nname = "big"\nstream = true\n\n[[inputs]]\nname = "small"\n',
    )

    parsed = dandi_cache.read_config(file_path)

    assert [entry.stream for entry in parsed.inputs] == [True, False]
    assert "INPUT_STREAMED=(true false)" in dandi_cache.as_shell(parsed).splitlines()


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    "entry",
    [
        'name = "big"\nstream = "yes"\n',
        # Streaming reads GitHub's raw files, so another host cannot be streamed.
        'name = "big"\nstream = true\nurl = "https://gitlab.com/someone/big.git"\n',
    ],
)
def test_a_streamed_input_is_checked(tmp_path, entry):
    file_path = write_config(tmp_path, f'[cache]\nname = "my-cache"\n\n[[inputs]]\n{entry}')

    with pytest.raises((ValueError, TypeError)):
        dandi_cache.read_config(file_path)


@pytest.mark.ai_generated
def test_two_inputs_cannot_share_a_path(tmp_path):
    file_path = write_config(
        tmp_path,
        '[cache]\nname = "my-cache"\n\n[[inputs]]\nname = "a"\npath = "sourcedata/x"\n\n'
        '[[inputs]]\nname = "b"\npath = "sourcedata/x"\n',
    )

    with pytest.raises(ValueError, match="same `path`"):
        dandi_cache.read_config(file_path)


@pytest.mark.ai_generated
def test_shell_rendering_round_trips_through_bash(tmp_path):
    parsed = dandi_cache.read_config(
        write_config(
            tmp_path,
            '[cache]\nname = "my-cache"\noutputs = ["a.jsonl", "b.jsonl"]\n\n'
            '[[inputs]]\nname = "up-one"\n\n[[inputs]]\nname = "up-two"\nbranch = "min"\n',
        )
    )

    rendered = dandi_cache.as_shell(parsed)

    assert "CACHE_NAME=my-cache" in rendered
    # The public URL, never an authenticated one: it is recorded in `derivatives` for the code subdataset.
    assert "CACHE_URL=https://github.com/dandi-cache/my-cache.git" in rendered
    assert "CACHE_OUTPUTS=(a.jsonl b.jsonl)" in rendered
    assert "INPUT_BRANCHES=(derivatives min)" in rendered
    assert "OPERATION_SCRIPT=code/update.py" in rendered


@pytest.mark.ai_generated
def test_shell_rendering_quotes_awkward_values(tmp_path):
    parsed = dandi_cache.read_config(
        write_config(tmp_path, '[cache]\nname = "my-cache"\n\n[[inputs]]\nname = "up"\npath = "source data/up"\n')
    )

    assert "INPUT_PATHS=('source data/up')" in dandi_cache.as_shell(parsed)


@pytest.mark.ai_generated
def test_every_documented_description_key_is_read(tmp_path):
    """The `[description]` keys the usage page lists are the ones the parser acts on.

    A key that is documented but not read is worse than one that is missing: a cache sets it,
    nothing complains, and the published metadata quietly carries the default instead.
    """
    file_path = tmp_path / dandi_cache.CONFIG_FILE_NAME
    file_path.write_text(
        '[cache]\nname = "my-cache"\n\n[description]\n'
        'title = "My Cache"\n'
        'authors = ["Cody Baker"]\n'
        'license = "CC0-1.0"\n'
        'bids_version = "1.9.0"\n'
        'keywords = ["DANDI"]\n'
        'references = ["https://example.org/paper"]\n'
    )

    parsed = dandi_cache.read_config(file_path)

    assert parsed.description == {
        "Name": "My Cache",
        "BIDSVersion": "1.9.0",
        "DatasetType": "study",
        "License": "CC0-1.0",
        "Authors": ["Cody Baker"],
        "Keywords": ["DANDI"],
        "ReferencesAndLinks": ["https://example.org/paper"],
    }


@pytest.mark.ai_generated
def test_dataset_description_is_generated(tmp_path):
    parsed = dandi_cache.read_config(
        write_config(
            tmp_path,
            '[cache]\nname = "my-cache"\n\n[description]\ntitle = "My Cache"\nauthors = ["Cody Baker"]\n'
            'keywords = ["DANDI", "NWB"]\n',
        )
    )

    assert parsed.description["Name"] == "My Cache"
    assert parsed.description["DatasetType"] == "study"
    assert parsed.description["License"] == "CC-BY-4.0"
    assert parsed.description["Authors"] == ["Cody Baker"]
    assert parsed.description["Keywords"] == ["DANDI", "NWB"]
    assert parsed.description["ReferencesAndLinks"] == ["https://github.com/dandi-cache/my-cache"]


@pytest.mark.ai_generated
def test_the_config_is_found_from_a_subdirectory(tmp_path):
    write_config(tmp_path, '[cache]\nname = "my-cache"\n')
    nested = tmp_path / "code" / "deeper"
    nested.mkdir(parents=True)

    assert dandi_cache.load_config(nested).name == "my-cache"


@pytest.mark.ai_generated
def test_the_environment_variable_wins(tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    file_path = write_config(elsewhere, '[cache]\nname = "pointed-at"\n')
    write_config(tmp_path, '[cache]\nname = "nearby"\n')
    monkeypatch.setenv(dandi_cache.CONFIG_PATH_VARIABLE, str(file_path))

    assert dandi_cache.load_config(tmp_path).name == "pointed-at"
