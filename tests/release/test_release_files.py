"""Static checks on the release workflow, package metadata and Homebrew formula draft."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import yaml

import krewkal

ROOT = Path(__file__).resolve().parent.parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = WORKFLOWS / "release.yml"
FORMULA = ROOT / "release" / "homebrew" / "krewkal.rb"
REPO = "https://github.com/KrewKal/krewkal-core"
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")


def _release() -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load(RELEASE.read_text())
    return data


def _jobs() -> dict[str, dict[str, Any]]:
    jobs: dict[str, dict[str, Any]] = _release()["jobs"]
    return jobs


def _uses(path: Path) -> list[str]:
    return re.findall(r"^\s*-?\s*uses:\s*(\S+)", path.read_text(), re.MULTILINE)


def test_every_action_is_pinned_by_commit_sha() -> None:
    files = sorted(WORKFLOWS.glob("*.yml"))
    assert RELEASE in files
    for path in files:
        for ref in _uses(path):
            assert PINNED.match(ref), f"{path.name}: {ref} is not pinned to a commit SHA"
        for line in path.read_text().splitlines():
            if re.search(r"\buses:", line):
                assert "# v" in line, f"{path.name}: say which version a SHA is: {line}"


def test_release_runs_on_version_tags_and_by_hand() -> None:
    triggers = _release()[True]  # YAML reads the bare key `on` as true
    assert triggers["push"] == {"tags": ["v*"]}
    assert "workflow_dispatch" in triggers
    assert "pull_request" not in triggers


def test_default_token_is_read_only() -> None:
    assert _release()["permissions"] == {"contents": "read"}


def test_only_the_signing_and_upload_jobs_get_an_oidc_token() -> None:
    jobs = _jobs()
    with_oidc = {
        name for name, job in jobs.items() if job.get("permissions", {}).get("id-token") == "write"
    }
    assert with_oidc == {"attest", "pypi", "testpypi"}
    assert jobs["attest"]["permissions"]["attestations"] == "write"
    writers = {
        name for name, job in jobs.items() if job.get("permissions", {}).get("contents") == "write"
    }
    assert writers == {"github-release"}


def test_pypi_upload_waits_for_the_protected_environment() -> None:
    pypi = _jobs()["pypi"]
    assert pypi["environment"]["name"] == "pypi"
    assert "github-release" in pypi["needs"]
    assert pypi["if"] == "github.repository == 'KrewKal/krewkal-core'"
    steps = [s.get("uses", "") for s in pypi["steps"]]
    assert any(s.startswith("pypa/gh-action-pypi-publish@") for s in steps)
    # Trusted publishing: no stored token in any job but the helper's signing step.
    for name, job in _jobs().items():
        if name != "helper":
            assert "secrets." not in yaml.safe_dump(job), name


def test_apple_secrets_reach_only_the_helper_build_step() -> None:
    """ADR 0032: the signing secrets are named, and only the macOS build step sees them."""
    text = RELEASE.read_text()
    named = set(re.findall(r"secrets\.(\w+)", text))
    assert named == {
        "APPLE_TEAM_ID",
        "APPLE_DEVELOPER_ID_P12_BASE64",
        "APPLE_DEVELOPER_ID_P12_PASSWORD",
        "APPLE_NOTARY_KEY_P8_BASE64",
        "APPLE_NOTARY_KEY_ID",
        "APPLE_NOTARY_ISSUER_ID",
    }
    helper = _jobs()["helper"]
    assert helper["runs-on"].startswith("macos")
    with_secrets = [s for s in helper["steps"] if "secrets." in yaml.safe_dump(s)]
    assert [s["id"] for s in with_secrets] == ["build"]
    assert "sh release/build-presence-helper.sh presence-helper" in with_secrets[0]["run"]
    assert "permissions" not in helper  # the read-only default token


def test_wheel_build_waits_for_the_checked_helper() -> None:
    jobs = _jobs()
    assert jobs["build"]["needs"] == "helper"
    helper_runs = " ".join(s.get("run", "") for s in jobs["helper"]["steps"])
    assert "release/check_presence_helper.py presence-helper" in helper_runs
    build = jobs["build"]["steps"]
    names = [s.get("name", s.get("uses", "")) for s in build]
    download = next(
        i for i, s in enumerate(build) if s.get("with", {}).get("name") == "presence-helper"
    )
    assert build[download]["with"]["path"] == "src/krewkal/core/presence/macos/release"
    assert names.index("Test") < download < names.index("Build wheel and sdist")
    # The wheel must be built from the checkout, not from the sdist (which has no helper).
    build_run = build[names.index("Build wheel and sdist")]["run"]
    assert "uv build --wheel" in build_run
    assert "uv build --out-dir" not in build_run
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text())
    wheel = meta["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel["artifacts"] == ["src/krewkal/core/presence/macos/release/*"]


def test_testpypi_dry_run_is_manual_and_uses_its_own_environment() -> None:
    triggers = _release()[True]
    testpypi_input = triggers["workflow_dispatch"]["inputs"]["testpypi"]
    assert testpypi_input["type"] == "boolean"
    assert testpypi_input["default"] is False
    job = _jobs()["testpypi"]
    assert job["needs"] == "build"
    assert "github.event_name == 'workflow_dispatch'" in job["if"]
    assert "inputs.testpypi" in job["if"]
    assert "github.repository == 'KrewKal/krewkal-core'" in job["if"]
    assert job["environment"]["name"] == "testpypi"
    assert job["permissions"] == {"id-token": "write"}
    action = "pypa/gh-action-pypi-publish@"
    publish = [s for s in job["steps"] if s.get("uses", "").startswith(action)]
    assert len(publish) == 1
    assert publish[0]["with"]["repository-url"] == "https://test.pypi.org/legacy/"
    run = "\n".join(s.get("run", "") for s in job["steps"])
    # The uploaded wheel is downloaded back and must match the build byte for byte.
    assert "release-assets/SHA256SUMS" in run
    assert "krewkal lookback --demo" in run


def test_real_pypi_upload_never_points_at_testpypi() -> None:
    pypi = _jobs()["pypi"]
    for step in pypi["steps"]:
        assert "repository-url" not in step.get("with", {})


def test_testpypi_builds_a_unique_dev_version_only_on_manual_runs() -> None:
    build = _jobs()["build"]
    step = next(s for s in build["steps"] if s.get("id") == "version")
    assert '[ "$EVENT" = "workflow_dispatch" ] && [ "$TESTPYPI" = "true" ]' in step["run"]
    assert ".dev${RUN_NUMBER}" in step["run"]
    assert step["env"]["RUN_NUMBER"] == "${{ github.run_number }}"


def test_presence_helper_hook_point_is_replaced_by_the_helper_job() -> None:
    text = RELEASE.read_text()
    assert "HOOK POINT: presence helper" not in text
    names = [s.get("name", "") for s in _jobs()["build"]["steps"]]
    assert not any(n.startswith("Presence helper: hook point") for n in names)
    assert _jobs()["build"]["needs"] == "helper"


def test_build_smoke_runs_lookback_from_the_wheel() -> None:
    assert '"$RUNNER_TEMP/smoke/bin/krewkal" lookback --demo' in RELEASE.read_text()


def test_readme_install_lines_match_the_pypi_package() -> None:
    readme = (ROOT / "README.md").read_text()
    assert "uvx krewkal lookback" in readme
    assert "uv tool install krewkal" in readme
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    # `uvx krewkal` needs the package and its command to share the name.
    assert project["name"] == "krewkal"
    assert "krewkal" in project["scripts"]


def test_github_release_is_a_draft_with_checksums_and_attestation() -> None:
    text = RELEASE.read_text()
    assert "gh release create" in text
    assert "--draft" in text
    assert "sha256sum -- * > SHA256SUMS" in text
    assert "subject-checksums: release-assets/SHA256SUMS" in text
    attest = _jobs()["attest"]
    assert attest["if"] == "github.event_name == 'push' && github.ref_type == 'tag'"


def test_release_builds_sbom_and_stamps_the_installer() -> None:
    text = RELEASE.read_text()
    assert "cyclonedx-py environment" in text
    assert 'CYCLONEDX_BOM_VERSION: "9.0.2"' in text
    assert "sh release/stamp-install.sh" in text
    assert "twine check --strict" in text


def test_version_has_one_source() -> None:
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text())
    project = meta["project"]
    assert "version" not in project
    assert set(project["dynamic"]) == {"version", "readme"}
    assert meta["tool"]["hatch"]["version"]["path"] == "src/krewkal/__init__.py"
    assert re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?(\.dev\d+)?", krewkal.__version__)


def test_package_metadata_is_ready_for_pypi() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["license"] == "Apache-2.0"
    assert project["requires-python"] == ">=3.12,<3.13"
    urls = project["urls"]
    assert urls["Homepage"] == "https://krewkal.dev"
    assert urls["Repository"] == REPO
    assert all(u.startswith(("https://krewkal.dev", REPO)) for u in urls.values())
    assert project["scripts"] == {
        "krewkal": "krewkal.cli.main:main",
        "krewkald": "krewkal.core.daemon:main",
    }
    assert "Programming Language :: Python :: 3.12" in project["classifiers"]
    assert not any(c.startswith("License ::") for c in project["classifiers"])


def test_formula_draft() -> None:
    text = FORMULA.read_text()
    assert text.isascii()
    assert "class Krewkal < Formula" in text
    assert "include Language::Python::Virtualenv" in text
    assert "virtualenv_install_with_resources" in text
    assert 'license "Apache-2.0"' in text
    assert 'depends_on "python@3.12"' in text
    assert 'homepage "https://krewkal.dev"' in text
    assert f'head "{REPO}.git"' in text


def test_release_scripts_are_ascii() -> None:
    for path in (ROOT / "release").rglob("*"):
        if path.is_file():
            assert path.read_bytes().isascii(), path


def test_release_doc_describes_pre_release_helper_mode() -> None:
    doc = (ROOT / "docs" / "release.md").read_text()
    assert "RELEASE_TEAM_ID" in doc
    assert "pre-release mode" in doc
    assert "pinned hash" in doc
