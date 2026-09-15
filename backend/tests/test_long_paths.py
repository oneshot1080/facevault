import os
import shutil
import pytest
from pathlib import Path
from facevault.core.library_paths import to_extended_path, strip_extended_prefix
from facevault.core.file_hash import sha256_file
from facevault.engine.organizer import FileOrganizer
from facevault.db.models import Photo, Person
from facevault.core.staging_allocation_service import DesiredLocation
from facevault.core.filesystem_operation import FilesystemOperationJournal


def test_extended_path_helpers():
    normal = r"C:\path\to\something"
    ext = to_extended_path(normal)
    if os.name == "nt":
        assert str(ext).startswith(r"\\?\C:")
        assert strip_extended_prefix(ext) == normal
    else:
        assert str(ext) == normal


def test_long_path_file_operations(tmp_path):
    if os.name != "nt":
        pytest.skip("Long path Win32 tests only run on Windows")

    # Construct a path that exceeds 260 characters
    deep_dir = tmp_path
    segment = "a_very_long_folder_name_to_exceed_windows_max_path_limit_easily_12345"
    while len(str(deep_dir)) < 240:
        deep_dir = deep_dir / segment
    to_extended_path(deep_dir).mkdir(parents=True, exist_ok=True)

    long_filename = "Photo_with_an_extremely_descriptive_and_long_name_that_causes_length_to_be_over_260.jpeg"
    long_file = deep_dir / long_filename
    assert len(str(long_file)) > 260

    # Write file using extended path
    ext_file = to_extended_path(long_file)
    with ext_file.open("wb") as f:
        f.write(b"facevault long path content test")

    assert ext_file.is_file()

    # sha256_file should work on long_file
    h = sha256_file(long_file)
    assert len(h) == 64

    # Test move_file with FileOrganizer into another long path
    dest_dir = tmp_path / "another_deep_branch_with_long_characters_xyz" / segment
    organizer = FileOrganizer(tmp_path)
    moved_dest = organizer.move_file(long_file, dest_dir)
    assert moved_dest is not None
    assert to_extended_path(moved_dest).exists()
    assert not to_extended_path(long_file).exists()
