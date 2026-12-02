"""Offline regression tests for canonical-state publication and README recovery."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

from opportunities.readme import (
    BEGIN_MARKER,
    END_MARKER,
    STATE_SEAL_PREFIX,
    SUMMARY_BEGIN_MARKER,
    SUMMARY_END_MARKER,
    ReadmeMetadata,
    render_readme,
)
from tests.shell_helpers import offline_shell_environment

WORKFLOWS = Path(__file__).parents[2] / ".github" / "workflows"


def workflow(name: str) -> dict[str, object]:
    # BaseLoader preserves GitHub's "on" key and scalar strings without YAML 1.1 coercion.
    document: dict[str, object] = yaml.load(
        (WORKFLOWS / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )
    return document


def test_python_ci_checks_lockfile_before_code_validation() -> None:
    document = yaml.load(
        (WORKFLOWS / "python-ci.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )
    commands = [step.get("run") for step in document["jobs"]["ruff"]["steps"]]
    assert "uv lock --check" in commands
    assert commands.index("uv lock --check") < commands.index("uv run ruff format --check .")


def test_dependabot_uses_bun_and_groups_coupled_toolchains() -> None:
    root = WORKFLOWS.parents[1]
    document = yaml.safe_load((root / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    site_updates = [update for update in document["updates"] if update["directory"] == "/site"]
    assert len(site_updates) == 1
    assert site_updates[0]["package-ecosystem"] == "bun"
    assert (root / "site" / "bun.lock").is_file()
    for filename in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml"):
        assert not (root / "site" / filename).exists()

    actions = next(
        update for update in document["updates"] if update["package-ecosystem"] == "github-actions"
    )
    site_manifest = json.loads((root / "site" / "package.json").read_text(encoding="utf-8"))
    for update, packages in (
        (site_updates[0], ("react", "react-dom", "@types/react", "@types/react-dom")),
        (site_updates[0], ("next", "eslint-config-next")),
        (
            actions,
            (
                "github/codeql-action/init",
                "github/codeql-action/analyze",
                "github/codeql-action/upload-sarif",
            ),
        ),
    ):
        memberships: set[str | None] = set()
        for package in packages:
            dependency_type = (
                "development" if package in site_manifest["devDependencies"] else "production"
            )
            # Dependabot assigns a dependency to its first matching group.
            membership = next(
                (
                    name
                    for name, group in update.get("groups", {}).items()
                    if group.get("applies-to", "version-updates") == "version-updates"
                    and group.get("dependency-type", dependency_type) == dependency_type
                    and any(fnmatchcase(package, pattern) for pattern in group["patterns"])
                    and not any(
                        fnmatchcase(package, pattern)
                        for pattern in group.get("exclude-patterns", [])
                    )
                ),
                None,
            )
            memberships.add(membership)
        assert None not in memberships, packages
        assert len(memberships) == 1, packages


def test_site_ci_pins_browser_runner_and_keeps_required_gates() -> None:
    document = yaml.load(
        (WORKFLOWS / "site-ci.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )
    job = document["jobs"]["site"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert "continue-on-error" not in job
    commands = [step for step in job["steps"] if "run" in step]
    assert commands[0]["run"] == "bun install --frozen-lockfile"
    assert commands[1]["run"] == "bunx playwright install-deps chromium"
    assert commands[1]["timeout-minutes"] == "10"
    assert "bunx playwright install chromium" in commands[2]["run"]
    assert commands[2]["timeout-minutes"] == "10"
    assert commands[3]["run"] == "bun run ci"
    assert "bun run lighthouse" in commands[4]["run"]
    for step in commands:
        assert "if" not in step
        assert "continue-on-error" not in step


@pytest.mark.parametrize(
    ("failures", "failure_status", "attempts", "exit_status"),
    [(0, 1, 1, 0), (2, 1, 3, 0), (3, 1, 3, 1), (3, 124, 3, 1), (3, 137, 3, 1)],
)
def test_site_browser_install_retries_are_bounded_and_fail_closed(
    tmp_path: Path, failures: int, failure_status: int, attempts: int, exit_status: int
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Browser-install workflow test requires Bash")
    steps = yaml.load(
        (WORKFLOWS / "site-ci.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )["jobs"]["site"]["steps"]
    install = next(step for step in steps if step.get("name") == "Install Playwright browser")
    fakes = """
set -euo pipefail
calls=0
timeout() {
  [ "$1" = "--kill-after=10s" ] && [ "$2" = "180s" ] || exit 97
  shift 2
  "$@"
}
bunx() {
  [ "$*" = "playwright install chromium" ] || exit 98
  calls=$((calls + 1))
  printf 'install\\n' >> calls.log
  if [ "$calls" -le "$FAILURES" ]; then return "$FAILURE_STATUS"; fi
}
sleep() {
  printf 'sleep %s\\n' "$1" >> calls.log
}
"""
    result = subprocess.run(
        [bash, "-c", fakes + install["run"]],
        cwd=tmp_path,
        env={
            **offline_shell_environment(tmp_path),
            "FAILURES": str(failures),
            "FAILURE_STATUS": str(failure_status),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == exit_status, result.stderr
    assert (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines() == [
        entry
        for attempt in range(1, attempts + 1)
        for entry in ([f"sleep {(attempt - 1) * 10}"] if attempt > 1 else []) + ["install"]
    ]
    assert not (tmp_path / "blocked-network.log").exists()


def process_steps() -> list[dict[str, object]]:
    document = yaml.load(
        (WORKFLOWS / "reusable-process-state.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    steps: list[dict[str, object]] = document["jobs"]["process"]["steps"]
    return steps


def process_step(name: str) -> dict[str, object]:
    return next(step for step in process_steps() if step.get("name") == name)


def projection(tmp_path: Path, timestamp: datetime) -> str:
    readme = tmp_path / "synthetic-README.md"
    readme.write_text(
        f"# Synthetic directory\n{SUMMARY_BEGIN_MARKER}\n{SUMMARY_END_MARKER}\n"
        f"{BEGIN_MARKER}\n{END_MARKER}\n",
        encoding="utf-8",
        newline="\n",
    )
    render_readme(readme, [], ReadmeMetadata(0, timestamp))
    return readme.read_text(encoding="utf-8")


def run_review_gate(
    tmp_path: Path,
    reviewed: str,
    rendered: str,
    *,
    adopt: bool = False,
    recover: bool = False,
    render_status: int = 0,
) -> subprocess.CompletedProcess[str]:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("README workflow tests require Bash")
    (tmp_path / "README.md").write_text(reviewed, encoding="utf-8", newline="\n")
    (tmp_path / "rendered.md").write_text(rendered, encoding="utf-8", newline="\n")
    script = process_step("Require restored state to match reviewed main")["run"]
    assert isinstance(script, str)
    # Only the render command is replaced; execute the checked-in comparison and exits.
    fake_render = """
uv() {
  if [ "$*" != "run opportunities render" ]; then return 98; fi
  if [ "$RENDER_STATUS" != "0" ]; then return "$RENDER_STATUS"; fi
  cp rendered.md README.md
}
"""
    result = subprocess.run(
        [bash, "-c", fake_render + script],
        cwd=tmp_path,
        env={
            **offline_shell_environment(tmp_path),
            "RUNNER_TEMP": tmp_path.as_posix(),
            "ADOPT_PUBLIC_REVIEW_SEAL": str(adopt).lower(),
            "RECOVER_README_PROPOSAL": str(recover).lower(),
            "RENDER_STATUS": str(render_status),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert not (tmp_path / "blocked-network.log").exists(), result.stderr
    return result


@pytest.mark.parametrize(("adopt", "recover"), [(False, False), (True, False), (False, True)])
def test_matching_reviewed_state_passes(tmp_path: Path, adopt: bool, recover: bool) -> None:
    reviewed = projection(tmp_path, datetime(2026, 9, 28, tzinfo=UTC))
    result = run_review_gate(tmp_path, reviewed, reviewed, adopt=adopt, recover=recover)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("adopt", "recover"), [(False, False), (True, False), (False, True)])
def test_only_explicit_recovery_can_propose_unmerged_state(
    tmp_path: Path, adopt: bool, recover: bool
) -> None:
    timestamp = datetime(2026, 9, 28, tzinfo=UTC)
    reviewed = projection(tmp_path, timestamp)
    # Even a seal-only mismatch must block new collection and deployment.
    restored = projection(tmp_path, timestamp + timedelta(microseconds=1))
    assert reviewed != restored
    result = run_review_gate(tmp_path, reviewed, restored, adopt=adopt, recover=recover)
    if recover:
        assert result.returncode == 0, result.stderr
        assert "manual review; durable state remains unchanged" in result.stdout
        assert (tmp_path / "README.md").read_text(encoding="utf-8") == restored
    else:
        assert result.returncode == 1
        assert "recover_readme_proposal=true" in result.stdout
        assert "fresh workflow from updated main" in result.stdout
    assert (tmp_path / "reviewed-main-README.md").read_text(encoding="utf-8") == reviewed


@pytest.mark.parametrize("drift", [False, True])
def test_seal_adoption_still_accepts_only_the_initial_seal(tmp_path: Path, drift: bool) -> None:
    timestamp = datetime(2026, 9, 28, tzinfo=UTC)
    current = projection(tmp_path, timestamp)
    legacy = "".join(
        line for line in current.splitlines(keepends=True) if not line.startswith(STATE_SEAL_PREFIX)
    )
    restored = projection(tmp_path, timestamp + timedelta(days=1)) if drift else current
    result = run_review_gate(tmp_path, legacy, restored, adopt=True)
    assert result.returncode == (1 if drift else 0), result.stderr


@pytest.mark.parametrize(("adopt", "recover"), [(False, False), (True, False), (False, True)])
def test_render_failure_cannot_be_recovered(tmp_path: Path, adopt: bool, recover: bool) -> None:
    result = run_review_gate(
        tmp_path, "reviewed", "candidate", adopt=adopt, recover=recover, render_status=3
    )
    assert result.returncode == 3
    assert (tmp_path / "README.md").read_text(encoding="utf-8") == "reviewed"


@pytest.mark.parametrize("exit_code", [0, 1, 2, 3, 4])
def test_collection_quality_gate_propagates_blocking_failures(
    tmp_path: Path, exit_code: int
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Collection workflow tests require Bash")
    script = process_step("Scrape and persist selected searches")["run"]
    assert isinstance(script, str)
    fake_scrape = """
uv() {
  local expected="run opportunities scrape --quality-report"
  if [ "$*" != "$expected quality-reports/data-quality-report.json" ]; then return 98; fi
  return "$SCRAPE_EXIT_CODE"
}
"""
    result = subprocess.run(
        [bash, "-c", fake_scrape + script],
        cwd=tmp_path,
        env={
            **offline_shell_environment(tmp_path),
            "SCRAPE_EXIT_CODE": str(exit_code),
            "GITHUB_OUTPUT": (tmp_path / "outputs").as_posix(),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == (0 if exit_code in (0, 4) else exit_code), result.stderr
    output = tmp_path / "outputs"
    if exit_code in (0, 4):
        assert output.read_text().strip() == (
            "collection_outcome=partial" if exit_code == 4 else "collection_outcome=full"
        )
    else:
        assert not output.exists()
    assert not (tmp_path / "blocked-network.log").exists(), result.stderr


@pytest.mark.parametrize("exit_code", [0, 1, 2, 3, 4])
def test_availability_source_stop_skips_scrape_and_preserves_only_eligible_handoffs(
    tmp_path: Path, exit_code: int
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Availability workflow tests require Bash")
    step = process_step("Check due public job pages for closure alerts")
    script = step["run"]
    assert isinstance(script, str)
    fake_audit = """
uv() {
  if [ "$*" != "run opportunities check-availability" ]; then return 98; fi
  return "$AUDIT_EXIT_CODE"
}
"""
    result = subprocess.run(
        [bash, "-c", fake_audit + script],
        cwd=tmp_path,
        env={
            **offline_shell_environment(tmp_path),
            "AUDIT_EXIT_CODE": str(exit_code),
            "GITHUB_OUTPUT": (tmp_path / "outputs").as_posix(),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == (0 if exit_code in (0, 2, 4) else exit_code), result.stderr
    output = tmp_path / "outputs"
    if exit_code == 4:
        assert output.read_text().strip() == "collection_outcome=partial"
        assert "scraping stopped" in result.stdout
    else:
        assert not output.exists()
    assert step["id"] == "availability"
    assert "continue-on-error" not in step
    scrape = process_step("Scrape and persist selected searches")
    # Default success() blocks denied audits; eligible 429 partials must not reset the fetcher.
    assert scrape["if"] == (
        "inputs.run_scrape && steps.availability.outputs.collection_outcome != 'partial'"
    )
    processor = yaml.load(
        (WORKFLOWS / "reusable-process-state.yml").read_text(), Loader=yaml.BaseLoader
    )
    assert processor["jobs"]["process"]["outputs"]["collection_outcome"] == (
        "${{ steps.availability.outputs.collection_outcome || "
        "steps.scrape.outputs.collection_outcome || 'none' }}"
    )
    steps = process_steps()
    assert steps.index(step) < steps.index(scrape)
    for name in (
        "Validate database and generated projections",
        "Publish and restore-verify VPS canonical snapshot",
        "Upload README handoff",
    ):
        gate = process_step(name)
        assert steps.index(scrape) < steps.index(gate)
        assert "always()" not in str(gate.get("if", ""))
        assert "continue-on-error" not in gate
    assert not (tmp_path / "blocked-network.log").exists(), result.stderr


@pytest.mark.parametrize(
    ("policy", "scenario", "automatic"),
    [
        ("true", "ready", True),
        ("false", "ready", True),
        ("false", "ready", False),
        ("true", "scope_changed", True),
        ("false", "scope_changed", True),
        ("null", "ready", True),
        ("false", "policy_error", True),
        ("true", "merge_denied", True),
        ("false", "merge_denied", True),
    ],
)
def test_readme_merge_respects_repository_policy_and_validated_head(
    tmp_path: Path, policy: str, scenario: str, automatic: bool
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("README workflow tests require Bash")
    document = yaml.load(
        (WORKFLOWS / "reusable-readme-pr.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    script = document["jobs"]["propose"]["steps"][-1]["run"]
    assert isinstance(script, str)
    merge_start = script.index('if [ "$UPDATE_AUTO_MERGE" = "true" ]; then')
    assert script.index('gh run watch "${validation_run_ids[$index]}" --compact --exit-status') < (
        merge_start
    )
    # Exercise only the checked-in post-validation merge block. Every gh/jq call is fake;
    # no commit, push, workflow dispatch, repository mutation, or network is possible.
    fakes = """
set -euo pipefail
pr_number=123
head_sha=0123456789012345678901234567890123456789
UPDATE_BRANCH=automated/nightly
UPDATE_TITLE='data: nightly update'
gh() {
  printf '%s\\n' "$*" >> "$CALLS_FILE"
  case "$1 $2" in
    'pr view') printf '%s\\n' '{}' ;;
    'api repos/synthetic/repository') printf '%s\\n' "$POLICY"; return "$POLICY_STATUS" ;;
    'pr merge') return "$MERGE_STATUS" ;;
    *) return 97 ;;
  esac
}
jq() {
  local input
  read -r input
  printf '%s\\n' "$SAFE_SCOPE"
}
"""
    calls_path = tmp_path / "gh-calls.log"
    result = subprocess.run(
        [bash, "-c", fakes + script[merge_start:]],
        cwd=tmp_path,
        env={
            **offline_shell_environment(tmp_path),
            "GITHUB_REPOSITORY": "synthetic/repository",
            "CALLS_FILE": calls_path.as_posix(),
            "UPDATE_AUTO_MERGE": str(automatic).lower(),
            "SAFE_SCOPE": str(scenario != "scope_changed").lower(),
            "POLICY": policy,
            "POLICY_STATUS": str(int(scenario == "policy_error")),
            "MERGE_STATUS": str(int(scenario == "merge_denied")),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    expected_failure = automatic and (scenario != "ready" or policy == "null")
    assert result.returncode == int(expected_failure), result.stderr
    calls = calls_path.read_text(encoding="utf-8").splitlines() if calls_path.exists() else []
    merge_calls = [call for call in calls if call.startswith("pr merge ")]
    if automatic and scenario in {"ready", "merge_denied"} and policy in {"true", "false"}:
        expected = (
            "pr merge 123 --squash --match-head-commit 0123456789012345678901234567890123456789"
        )
        assert merge_calls == [expected + (" --auto" if policy == "true" else "")]
    else:
        assert merge_calls == []
    if not automatic:
        assert calls == []
    if scenario == "scope_changed":
        assert all(call.startswith("pr view ") for call in calls)
    assert not (tmp_path / "blocked-network.log").exists(), result.stderr


@pytest.mark.parametrize("outcome", ["full", "partial", "invalid"])
def test_partial_proposals_force_manual_review_independently_of_caller(
    tmp_path: Path,
    outcome: str,
) -> None:
    document = yaml.load((WORKFLOWS / "reusable-readme-pr.yml").read_text(), Loader=yaml.BaseLoader)
    step = document["jobs"]["propose"]["steps"][-1]
    script = step["run"]
    start = script.index('case "$COLLECTION_OUTCOME" in')
    end = script.index('if [ "$UPDATE_APPEND_ROME_DATE"', start)
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Proposal guard requires Bash")
    result = subprocess.run(
        [
            bash,
            "-c",
            "set -euo pipefail\n"
            + script[start:end]
            + 'printf "%s|%s|%s" "$UPDATE_AUTO_MERGE" "$UPDATE_BRANCH" "$UPDATE_TITLE"',
        ],
        cwd=tmp_path,
        env={
            **offline_shell_environment(tmp_path),
            "COLLECTION_OUTCOME": outcome,
            "UPDATE_AUTO_MERGE": "true",
            "UPDATE_BRANCH": "automated/nightly-full-update",
            "UPDATE_TITLE": "nightly",
            "UPDATE_BODY": "Synthetic",
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == (1 if outcome == "invalid" else 0)
    if outcome == "partial":
        automatic, branch, title = result.stdout.split("|", 2)
        assert automatic == "false"
        assert branch == "automated/nightly-full-update-partial"
        assert title.startswith("nightly")
        assert "partial" in title.casefold()
        assert "manual review" in title.casefold()
    elif outcome == "full":
        assert result.stdout == "true|automated/nightly-full-update|nightly"
    assert "--disable-auto" in script
    assert (
        step["env"]["UPDATE_AUTO_MERGE"]
        == "${{ inputs.auto_merge && inputs.collection_outcome != 'partial' }}"
    )
    nightly = yaml.load((WORKFLOWS / "nightly.yml").read_text(), Loader=yaml.BaseLoader)
    assert (
        nightly["jobs"]["update-readme"]["with"]["auto_merge"]
        == "${{ needs.process-state.outputs.collection_outcome == 'full' }}"
    )
    assert not (tmp_path / "blocked-network.log").exists()


def test_processor_uses_repository_request_and_availability_settings() -> None:
    processor = yaml.load(
        (WORKFLOWS / "reusable-process-state.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    job = processor["jobs"]["process"]
    assert processor["on"]["workflow_call"]["inputs"]["timeout_minutes"]["default"] == "360"
    assert job["timeout-minutes"] == "${{ inputs.timeout_minutes }}"
    for setting in (
        "OPPORTUNITIES_MAX_CONCURRENCY",
        "OPPORTUNITIES_RATE_LIMIT_SECONDS",
        "OPPORTUNITIES_AVAILABILITY_INTERVAL_DAYS",
    ):
        assert job["env"][setting] == "${{ vars." + setting + " }}"
    assert job["env"]["OPPORTUNITIES_AVAILABILITY_MAX_JOBS"] == (
        "${{ vars.OPPORTUNITIES_AVAILABILITY_MAX_JOBS || '50' }}"
    )
    assert job["env"]["OPPORTUNITIES_LINKEDIN_CRAWL_AUTHORIZED"] == (
        "${{ inputs.crawl_authorized }}"
    )


def test_nightly_supports_manual_and_scheduled_full_updates() -> None:
    nightly = yaml.load(
        (WORKFLOWS / "nightly.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )
    assert nightly["on"]["schedule"] == [{"cron": "23 4 * * *"}]
    inputs = nightly["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"skip_availability"}
    assert inputs["skip_availability"]["type"] == "boolean"
    assert inputs["skip_availability"]["default"] == "false"
    assert inputs["skip_availability"]["required"] == "false"
    assert nightly["concurrency"] == {
        "group": "opportunity-collection",
        "cancel-in-progress": "false",
    }
    assert nightly["permissions"] == {}
    cadence = nightly["jobs"]["cadence"]
    assert "secrets" not in cadence
    assert cadence["outputs"]["run_update"] == "${{ steps.cadence.outputs.run_update }}"
    process = nightly["jobs"]["process-state"]
    assert process["needs"] == "cadence"
    assert process["if"] == "needs.cadence.outputs.run_update == 'true'"
    assert process["uses"] == "$/.github/workflows/reusable-process-state.yml"
    assert process["with"]["run_availability"] == (
        "${{ github.event_name != 'workflow_dispatch' || !inputs.skip_availability }}"
    )
    assert process["with"]["run_scrape"] == "true"
    assert process["with"]["crawl_authorized"] == "${{ vars.LINKEDIN_CRAWL_AUTHORIZED }}"
    assert process_step("Check due public job pages for closure alerts")["if"] == (
        "inputs.run_availability"
    )


@pytest.mark.parametrize(
    ("day", "event", "expected"),
    [
        ("2026-10-29", "schedule", True),
        ("2026-10-31", "schedule", False),
        ("2026-11-01", "schedule", True),
        ("2028-02-27", "schedule", True),
        ("2028-02-29", "schedule", False),
        ("2028-03-01", "schedule", True),
        ("2026-10-31", "workflow_dispatch", True),
    ],
)
def test_nightly_cadence_preserves_three_day_gaps_and_manual_runs(
    tmp_path: Path, day: str, event: str, expected: bool
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Nightly cadence tests require Bash")
    nightly = yaml.load((WORKFLOWS / "nightly.yml").read_text(), Loader=yaml.BaseLoader)
    script = nightly["jobs"]["cadence"]["steps"][0]["run"]
    assert isinstance(script, str)
    clock = """
date() {
  if [ "$*" = "-u +%s" ]; then
    printf '%s\\n' "$SCHEDULE_TIMESTAMP"
  else
    command date "$@"
  fi
}
"""
    output = tmp_path / "outputs"
    timestamp = int(datetime.fromisoformat(f"{day}T04:23:00+00:00").timestamp())
    result = subprocess.run(
        [bash, "-e", "-o", "pipefail", "-c", clock + script],
        cwd=tmp_path,
        env={
            **offline_shell_environment(tmp_path),
            "GITHUB_EVENT_NAME": event,
            "GITHUB_OUTPUT": output.as_posix(),
            "SCHEDULE_TIMESTAMP": str(timestamp),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text().strip() == f"run_update={str(expected).lower()}"
    assert not (tmp_path / "blocked-network.log").exists()


@pytest.mark.parametrize("filename", ["nightly.yml", "check-availability.yml"])
def test_availability_failure_prevents_readme_handoff_to_mutation_job(filename: str) -> None:
    document = yaml.load((WORKFLOWS / filename).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    process = document["jobs"]["process-state"]
    proposal = document["jobs"]["update-readme"]
    if filename == "check-availability.yml":
        assert process["with"]["run_availability"] == "true"
    assert process["uses"] == "$/.github/workflows/reusable-process-state.yml"
    assert "continue-on-error" not in process
    assert proposal["needs"] == "process-state"
    assert proposal["with"]["collection_outcome"] == (
        "${{ needs.process-state.outputs.collection_outcome }}"
    )
    assert "if" not in proposal  # Default success() must not be bypassed after audit failure.
    assert "continue-on-error" not in proposal


def test_collection_retains_only_the_quality_report_even_on_blocking_failure() -> None:
    steps = process_steps()
    scrape = process_step("Scrape and persist selected searches")
    upload = process_step("Upload aggregate data-quality report")
    # README recovery and other source-free modes must not run the gate or upload a stale report.
    assert scrape["id"] == "scrape"
    assert scrape["if"] == (
        "inputs.run_scrape && steps.availability.outputs.collection_outcome != 'partial'"
    )
    assert "continue-on-error" not in scrape
    assert upload["if"] == (
        "always() && (steps.scrape.outcome == 'success' || steps.scrape.outcome == 'failure')"
    )
    assert upload["with"] == {
        "name": "${{ inputs.projection_artifact_name }}-data-quality",
        "retention-days": "30",
        "if-no-files-found": "error",
        "path": "quality-reports/data-quality-report.json",
    }
    assert steps.index(scrape) < steps.index(upload)
    for name in (
        "Validate database and generated projections",
        "Publish and restore-verify VPS canonical snapshot",
        "Upload retained public-projection bundle",
        "Upload README handoff",
    ):
        step = process_step(name)
        assert steps.index(upload) < steps.index(step)
        assert "always()" not in str(step.get("if", ""))
        assert "failure()" not in str(step.get("if", ""))
        assert "continue-on-error" not in step


def test_recovery_mode_guard_precedes_restore_and_forbids_side_effects() -> None:
    steps = process_steps()
    guard = process_step("Keep README recovery modes read-only")
    assert guard["if"] == (
        "(inputs.adopt_public_review_seal && inputs.recover_readme_proposal) || "
        "((inputs.adopt_public_review_seal || inputs.recover_readme_proposal) && "
        "(inputs.run_availability || inputs.run_scrape || inputs.add_manual_jobs || "
        "inputs.deploy_to_vps || inputs.readme_artifact_name == ''))"
    )
    assert "exit 1" in str(guard["run"])
    assert steps.index(guard) < steps.index(process_step("Restore verified canonical state"))

    for name in (
        "Configure restricted VPS snapshot access",
        "Publish and restore-verify VPS canonical snapshot",
    ):
        assert process_step(name)["if"] == (
            "inputs.adopt_public_review_seal != true && inputs.recover_readme_proposal != true"
        )

    validation = process_step("Validate database and generated projections")
    handoff = process_step("Upload README handoff")
    assert "if" not in validation
    assert validation["run"] == "uv run opportunities validate"
    assert steps.index(validation) < steps.index(handoff)
    assert handoff["if"] == "inputs.readme_artifact_name != ''"


def test_recovery_requires_explicit_dispatch_and_manual_readme_only_review() -> None:
    drill = yaml.load(
        (WORKFLOWS / "canonical-state-drill.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    processor = yaml.load(
        (WORKFLOWS / "reusable-process-state.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    for inputs in (
        drill["on"]["workflow_dispatch"]["inputs"],
        processor["on"]["workflow_call"]["inputs"],
    ):
        assert inputs["recover_readme_proposal"]["default"] == "false"
        assert inputs["recover_readme_proposal"]["type"] == "boolean"
    assert drill["concurrency"] == workflow("nightly.yml")["concurrency"]
    processing = drill["jobs"]["verify-recovery"]
    assert processing["permissions"] == {"contents": "read"}
    assert processing["with"]["require_crawl_authorization"] == "false"
    assert processing["with"]["recover_readme_proposal"] == "${{ inputs.recover_readme_proposal }}"
    for flag in ("run_availability", "run_scrape", "add_manual_jobs", "deploy_to_vps"):
        assert flag not in processing["with"]

    proposal = drill["jobs"]["propose-readme-recovery"]
    assert proposal["if"] == "inputs.recover_readme_proposal"
    assert proposal["needs"] == "verify-recovery"
    assert proposal["uses"] == "$/.github/workflows/reusable-readme-pr.yml"
    assert "secrets" not in proposal
    assert proposal["with"]["auto_merge"] == "false"
    assert proposal["with"]["branch"] == "automated/readme-recovery"
    assert proposal["with"]["artifact_name"] == (
        "opportunities-recovery-readme-${{ github.run_id }}"
    )
    assert processing["with"]["readme_artifact_name"] == (
        "${{ (inputs.adopt_public_review_seal || inputs.recover_readme_proposal) && "
        "format('opportunities-recovery-readme-{0}', github.run_id) || '' }}"
    )
    # Ordinary nightly runs still fail closed instead of automatically approving drift.
    assert "recover_readme_proposal:" not in (WORKFLOWS / "nightly.yml").read_text(encoding="utf-8")
