"""scripts/version-check.sh: a release's version stamps agree (make version-check)."""

from __future__ import annotations

from pathlib import Path

import pytest


def readme(image="1.0.0", branch="1.0.0") -> str:
    """A README with the install steps the version gate reads; None leaves a part out."""

    text = "# Octoreview\n\nInstall:\n\n"
    if image is not None:
        text += f"    docker pull ghcr.io/octoverse-id/octoreview:{image}\n"
    if branch is not None:
        text += (
            f"    git clone --depth 1 --branch v{branch} https://example.invalid/octoreview.git\n"
        )
    return text


def security(line: str = "1.0", older: str | None = None) -> str:
    """A SECURITY.md naming LINE as supported and `< OLDER` (LINE by default) as not."""

    older = older or line
    return (
        "# Security Policy\n\n## Supported versions\n\n"
        f"Security fixes go to the latest release line, `{line}.x`.\n\n"
        "| Version | Supported |\n| ------- | --------- |\n"
        f"| {line}.x   | yes |\n| < {older}   | no |\n"
    )


DEFAULT = object()


@pytest.fixture
def tree(tmp_path):
    def build(
        pyproject="1.0.0rc1",
        openapi="1.0.0-rc.1",
        settings="1.0.0-rc.1",
        heading=True,
        final=None,
        readme_text=DEFAULT,
        security_text=DEFAULT,
    ):
        (tmp_path / "docs").mkdir(exist_ok=True)
        (tmp_path / "config").mkdir(exist_ok=True)
        (tmp_path / "pyproject.toml").write_text(f'[project]\nversion = "{pyproject}"\n')
        (tmp_path / "docs" / "openapi.yaml").write_text(
            f"openapi: 3.1.0\ninfo:\n  title: Octoreview API\n  version: {openapi}\npaths: {{}}\n"
        )
        (tmp_path / "config" / "settings.py").write_text(
            f'SPECTACULAR_SETTINGS = {{\n    "VERSION": "{settings}",\n}}\n'
        )
        changelog = "# Changelog\n\n## [Unreleased]\n"
        if heading:
            changelog += f"\n## [{openapi}] - 2026-11-20\n"
        if final:
            changelog += f"\n## [{final}] - 2026-11-01\n"
        (tmp_path / "CHANGELOG.md").write_text(changelog)
        # By default the README names the tree's version without its -rc.N suffix.
        if readme_text is DEFAULT:
            version = openapi.split("-")[0]
            readme_text = readme(version, version)
        if readme_text is not None:
            (tmp_path / "README.md").write_text(readme_text)
        # By default SECURITY.md names the line of the release the README names.
        if security_text is DEFAULT:
            security_text = security(".".join((final or openapi).split(".")[:2]))
        if security_text is not None:
            (tmp_path / "SECURITY.md").write_text(security_text)
        return str(tmp_path)

    return build


def test_agreeing_candidate_stamps_pass(run_script, tree):
    result = run_script("version-check.sh", tree())
    assert result.returncode == 0, result.output
    assert "version-check OK (1.0.0-rc.1)" in result.stdout


def test_agreeing_final_stamps_pass(run_script, tree):
    result = run_script(
        "version-check.sh", tree(pyproject="1.0.0", openapi="1.0.0", settings="1.0.0")
    )
    assert result.returncode == 0, result.output


@pytest.mark.parametrize(
    ("stamps", "message"),
    [
        ({"openapi": "1.0.0-rc.2"}, "docs/openapi.yaml info.version is 1.0.0-rc.2"),
        ({"settings": "1.0.0-dev"}, "config/settings.py VERSION is 1.0.0-dev"),
        ({"heading": False}, 'no "## [1.0.0-rc.1]" heading'),
        ({"pyproject": "0.0.0"}, "info.version is 1.0.0-rc.1, not 0.0.0"),
    ],
)
def test_a_disagreeing_stamp_fails(run_script, tree, stamps, message):
    result = run_script("version-check.sh", tree(**stamps))
    assert result.returncode == 1
    assert message in result.stdout


def test_the_repository_today_names_its_stamps(run_script):
    """Before the first release PR the stamps disagree; the check must say so, not crash."""

    result = run_script("version-check.sh")
    assert result.returncode in (0, 1), result.output
    assert result.stdout.startswith("pyproject=")


@pytest.mark.parametrize(("tag", "passes"), [("1.0.0-rc.1", True), ("1.0.0-rc.0", False)])
def test_deploy_image_tags_must_name_the_version(run_script, tree, tag, passes):
    root = tree()
    deploy = Path(root) / "deploy" / "kubernetes"
    deploy.mkdir(parents=True)
    (deploy / "deployment.yaml").write_text(f"image: ghcr.io/octoverse-id/octoreview:{tag}\n")
    result = run_script("version-check.sh", root)
    assert (result.returncode == 0) is passes, result.output
    if not passes:
        assert "deploy/ references ghcr.io/octoverse-id/octoreview:1.0.0-rc.0" in result.stdout


FINAL = {"pyproject": "1.0.0", "openapi": "1.0.0", "settings": "1.0.0"}
CANDIDATE = {"pyproject": "1.0.1rc1", "openapi": "1.0.1-rc.1", "settings": "1.0.1-rc.1"}
MINOR_CANDIDATE = {"pyproject": "1.1.0rc1", "openapi": "1.1.0-rc.1", "settings": "1.1.0-rc.1"}


@pytest.mark.parametrize(
    ("case", "stamps", "readme_text", "code", "message"),
    [
        ("final, all match", FINAL, readme(), 0, "version-check OK (1.0.0)"),
        (
            "final, stale image",
            FINAL,
            readme(image="0.9.9"),
            1,
            "FAIL  README.md:5 references ghcr.io/octoverse-id/octoreview:0.9.9, not 1.0.0",
        ),
        (
            "final, stale --branch",
            FINAL,
            readme(branch="0.9.9"),
            1,
            "FAIL  README.md:6 references --branch v0.9.9, not 1.0.0",
        ),
        (
            "final, no --branch",
            FINAL,
            readme(branch=None),
            1,
            "FAIL  README.md has no --branch v1.0.0 clone",
        ),
        (
            "final, no image",
            FINAL,
            readme(image=None),
            1,
            "FAIL  README.md has no image reference",
        ),
        ("final, no README", FINAL, None, 2, "version-check: could not read README.md"),
        (
            "rc, README at the last final",
            {**CANDIDATE, "final": "1.0.0"},
            readme(),
            0,
            "NOTE  release candidate: README.md must name the last final release, 1.0.0",
        ),
        (
            "rc, README at the rc",
            {**CANDIDATE, "final": "1.0.0"},
            readme(image="1.0.1-rc.1"),
            1,
            "references ghcr.io/octoverse-id/octoreview:1.0.1-rc.1, not 1.0.0",
        ),
        (
            "rc, README at latest",
            {**CANDIDATE, "final": "1.0.0"},
            readme(image="latest"),
            1,
            "references ghcr.io/octoverse-id/octoreview:latest, not 1.0.0",
        ),
        (
            "rc, no final release yet",
            CANDIDATE,
            readme(image="0.0.1"),
            0,
            "NOTE  README.md not checked: CHANGELOG.md has no final release yet",
        ),
        (
            "final, tag at the end of a sentence",
            FINAL,
            "Pull `ghcr.io/octoverse-id/octoreview:1.0.0`, or see octoreview:1.0.0.\n"
            "Or ghcr.io/octoverse-id/octoreview:1.0.0.\n"
            "git clone --branch v1.0.0.\n",
            0,
            "version-check OK (1.0.0)",
        ),
    ],
)
def test_readme_names_the_release(run_script, tree, case, stamps, readme_text, code, message):
    result = run_script("version-check.sh", tree(**stamps, readme_text=readme_text))
    assert result.returncode == code, f"{case}: {result.output}"
    assert message in result.output, f"{case}: {result.output}"
    if code == 0:
        assert "FAIL" not in result.stdout, f"{case}: {result.output}"


@pytest.mark.parametrize(
    ("case", "stamps", "security_text", "code", "message"),
    [
        ("final, line matches", FINAL, security("1.0"), 0, "version-check OK (1.0.0)"),
        (
            "final, stale line",
            FINAL,
            security("0.9"),
            1,
            "FAIL  SECURITY.md:5 names 0.9.x, not the 1.0 line",
        ),
        (
            "final, stale older row",
            FINAL,
            security("1.0", older="0.9"),
            1,
            "FAIL  SECURITY.md:10 names < 0.9, not the 1.0 line",
        ),
        (
            "final, no line",
            FINAL,
            "# Security Policy\n\nNo release has been published yet.\n",
            1,
            "FAIL  SECURITY.md does not name the supported 1.0.x line",
        ),
        ("final, no SECURITY.md", FINAL, None, 2, "version-check: could not read SECURITY.md"),
        (
            # 1.1.0-rc.1 keeps the README, and so the supported line, on the last final release.
            "rc, line at the last final",
            {**MINOR_CANDIDATE, "final": "1.0.0"},
            security("1.0"),
            0,
            "version-check OK (1.1.0-rc.1)",
        ),
        (
            "rc, line moved early",
            {**MINOR_CANDIDATE, "final": "1.0.0"},
            security("1.1"),
            1,
            "names 1.1.x, not the 1.0 line",
        ),
        (
            "rc, no final release yet",
            CANDIDATE,
            None,
            0,
            "NOTE  README.md not checked: CHANGELOG.md has no final release yet",
        ),
    ],
)
def test_security_names_the_supported_line(
    run_script, tree, case, stamps, security_text, code, message
):
    readme_text = readme(stamps.get("final", "1.0.0"), stamps.get("final", "1.0.0"))
    root = tree(**stamps, readme_text=readme_text, security_text=security_text)
    result = run_script("version-check.sh", root)
    assert result.returncode == code, f"{case}: {result.output}"
    assert message in result.output, f"{case}: {result.output}"
    if code == 0:
        assert "FAIL" not in result.stdout, f"{case}: {result.output}"
