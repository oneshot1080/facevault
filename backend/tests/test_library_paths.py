import pytest

from facevault.core.library_paths import (
    is_forbidden_path,
    managed_scan_exclusions,
    validate_person_directory_name,
)
from facevault.db.models import Person


def test_do_not_scan_is_forbidden_at_every_depth(tmp_path):
    output = tmp_path / "library"

    assert is_forbidden_path(output / "DoNot_Scan", output)
    assert is_forbidden_path(output / "DoNot_Scan" / "nested" / "a.jpg", output)
    assert not is_forbidden_path(output / "Nhung" / "a.jpg", output)


def test_do_not_scan_symlink_boundary_remains_forbidden(tmp_path):
    output = tmp_path / "library"
    output.mkdir()
    redirected = tmp_path / "redirected"
    redirected.mkdir()
    boundary = output / "DoNot_Scan"
    try:
        boundary.symlink_to(redirected, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")

    assert is_forbidden_path(boundary / "nested" / "a.jpg", output)


def test_person_name_rejects_system_and_casefold_collisions():
    with pytest.raises(ValueError, match="reserved"):
        validate_person_directory_name("Unknown")
    with pytest.raises(ValueError, match="already exists"):
        validate_person_directory_name("NHUNG", ["Nhung"])


def test_managed_scan_exclusions_include_active_person_directories(session, tmp_path):
    output = tmp_path / "library"
    session.add_all([
        Person(display_name="Nhung", status="active"),
        Person(display_name="Former", status="inactive"),
    ])
    session.commit()

    assert managed_scan_exclusions(session, output) == {
        output / "DoNot_Scan",
        output / "No_Face",
        output / "Nhung",
        output / "Unknown",
    }
