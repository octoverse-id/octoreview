"""scripts/release-notes.sh: the GitHub release notes publish-image.yml creates a release with."""

from __future__ import annotations

import os

import pytest

DIGEST = "sha256:" + "ab" * 32

CHANGELOG = """# Changelog

## [Unreleased]

## [1.3.0] - 2026-12-11

### Added

- The namespace rating aggregate.

## [1.3.0-rc.1] - 2026-12-10

### Added

- A candidate's entry.

## [1.2.0] - 2026-12-04

## [1.1.0] - 2026-12-02

### Fixed

- An older entry.
"""


@pytest.fixture
def changelog(tmp_path):
    path = tmp_path / "CHANGELOG.md"
    path.write_text(CHANGELOG)
    return str(path)


def test_prints_the_pull_line_digest_tags_then_the_section(run_script, changelog):
    result = run_script("release-notes.sh", "1.3.0", DIGEST, "1.3.0 1.3 latest", changelog)

    assert result.returncode == 0, result.output
    assert result.stdout == (
        "```\n"
        "docker pull ghcr.io/octoverse-id/octoreview:1.3.0\n"
        "```\n"
        "\n"
        f"`{DIGEST}` (tags `:1.3.0`, `:1.3`, `:latest`)\n"
        "\n"
        "### Added\n"
        "\n"
        "- The namespace rating aggregate.\n"
    )


def test_a_final_version_never_picks_up_its_candidate_section(run_script, changelog):
    result = run_script("release-notes.sh", "1.3.0", DIGEST, "1.3.0", changelog)

    assert "A candidate's entry." not in result.stdout


def test_a_final_version_without_its_own_section_fails_even_if_a_candidate_has_one(
    run_script, tmp_path
):
    """Only the candidate is in the CHANGELOG: the final release must not borrow its notes."""

    path = tmp_path / "CHANGELOG.md"
    path.write_text("# Changelog\n\n## [2.0.0-rc.1] - 2026-12-20\n\n- A candidate's entry.\n")

    result = run_script("release-notes.sh", "2.0.0", DIGEST, "2.0.0", str(path))

    assert result.returncode == 1
    assert result.stdout == ""


def test_a_candidate_gets_its_own_section_and_one_tag(run_script, changelog):
    result = run_script("release-notes.sh", "v1.3.0-rc.1", DIGEST, "1.3.0-rc.1", changelog)

    assert result.returncode == 0, result.output
    assert "docker pull ghcr.io/octoverse-id/octoreview:1.3.0-rc.1\n" in result.stdout
    assert f"`{DIGEST}` (tag `:1.3.0-rc.1`)\n" in result.stdout
    assert "A candidate's entry." in result.stdout
    assert "The namespace rating aggregate." not in result.stdout


def test_the_image_name_comes_from_the_environment(run_script, changelog):
    result = run_script(
        "release-notes.sh",
        "1.3.0",
        DIGEST,
        "1.3.0",
        changelog,
        env={**os.environ, "IMAGE": "ghcr.io/example/octoreview"},
    )

    assert "docker pull ghcr.io/example/octoreview:1.3.0\n" in result.stdout


@pytest.mark.parametrize("version", ["9.9.9", "1.2.0"], ids=["no-section", "empty-section"])
def test_a_missing_or_empty_section_fails_without_printing_notes(run_script, changelog, version):
    result = run_script("release-notes.sh", version, DIGEST, version, changelog)

    assert result.returncode == 1
    assert result.stdout == ""
    assert f'"## [{version}]"' in result.stderr


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("1.3.0", "sha256:abc", "1.3.0"), id="short-digest"),
        pytest.param(("1.3.0", "AB" * 32, "1.3.0"), id="digest-without-algorithm"),
        pytest.param(("1.3", DIGEST, "1.3"), id="not-a-version"),
        pytest.param(("Unreleased", DIGEST, "edge"), id="unreleased-is-not-a-release"),
        pytest.param(("1.3.0", DIGEST, " "), id="no-tags"),
    ],
)
def test_bad_arguments_are_a_usage_error(run_script, changelog, args):
    result = run_script("release-notes.sh", *args, changelog)

    assert result.returncode == 2
    assert result.stdout == ""


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("1.3.0", DIGEST), id="too-few"),
        pytest.param(("1.3.0", DIGEST, "1.3.0", "CHANGELOG.md", "extra"), id="too-many"),
    ],
)
def test_the_wrong_number_of_arguments_is_a_usage_error(run_script, args):
    result = run_script("release-notes.sh", *args)

    assert result.returncode == 2
    assert "usage:" in result.stderr


def test_an_unreadable_changelog_is_a_usage_error(run_script, tmp_path):
    result = run_script("release-notes.sh", "1.3.0", DIGEST, "1.3.0", str(tmp_path / "missing.md"))

    assert result.returncode == 2
    assert "cannot read" in result.stderr


def test_the_repository_changelog_has_notes_for_the_current_release(run_script):
    """The default CHANGELOG path resolves, and the shipped 1.3.0 section is not empty."""

    result = run_script("release-notes.sh", "1.3.0", DIGEST, "1.3.0 1.3 latest")

    assert result.returncode == 0, result.output
    assert "Namespace rating aggregate" in result.stdout
