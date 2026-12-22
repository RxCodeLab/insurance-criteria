import json
from fnmatch import fnmatchcase
import os
import re
import shutil
import sys
import tarfile
import subprocess
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml

from drug_criteria.infra import common
from drug_criteria.sources.law.benefit import RULE_NAME, version_dir
from drug_criteria.contracts.collection import FEED_SOURCES
from drug_criteria.storage.collection import SOURCES

WORKFLOW = Path(__file__).parents[1] / ".github" / "workflows" / "update.yml"


def _source() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


AUDIT = "Audit collected data for leaked secrets"
PAGES_AUDIT = "Audit Pages files for leaked secrets"
AUDIT_SCRIPT = WORKFLOW.parents[1] / "scripts" / "audit-publication-inputs.py"
SOURCE_GATE = "Verify source fallbacks and promote fresh collections"
HIRA_GUARD = "Require restored HIRA publication cache"
COLLECTION_ONLY = "github.event_name != 'push'"
DATA_PUBLISH = "always() && !cancelled() && github.event_name != 'push' && needs.build.outputs.data_candidate == 'success'"


def _promotion_script():
    path = ".github/scripts/promote-data.sh"
    assert _step("publish-data", "Promote canonical data and commit")["run"] == "bash " + path
    return (WORKFLOW.parents[2] / path).read_text(encoding="utf-8")


def _workflow(path=WORKFLOW) -> dict:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if True in document:
        document["on"] = document.pop(True)
    return document


def _steps(job: str) -> list[dict]:
    return _workflow()["jobs"][job]["steps"]


def _step(job: str, name: str) -> dict:
    matches = [step for step in _steps(job) if step.get("name") == name]
    assert len(matches) == 1, f"step {name!r} not found in job {job!r}"
    return matches[0]


@pytest.fixture
def benefit_candidate(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(WORKFLOW.parents[2]))
    data = tmp_path / "data"
    item = {"행정규칙일련번호": "42", "행정규칙명": RULE_NAME, "발령번호": "2026-42",
            "발령일자": "20261201", "시행일자": "20261202"}
    directory = version_dir(item, data / "raw_benefit")
    directory.mkdir(parents=True)
    payload = b"%PDF-1.4 benefit fixture"
    attachment = directory / "001_별지.pdf"
    attachment.write_bytes(payload)
    manifest = directory / "meta.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "complete": True, "version": item, "attachments": [{
            "ordinal": 1, "source_url": "https://www.law.go.kr/flDownload.do?flSeq=42",
            "original_name": "별지.pdf", "stored_name": attachment.name, "format": "pdf",
            "role": "annex", "size": len(payload), "sha256": sha256(payload).hexdigest(),
            "status": "complete",
        }],
    }))
    versions = data / "versions_benefit.json"
    versions.write_text(json.dumps([item]))
    (data / "lineage_benefit.json").write_text("[]")
    return {str(path.relative_to(tmp_path)): path.read_bytes() for path in (attachment, manifest, versions, data / "lineage_benefit.json")}


def test_workflow_parses_as_yaml():
    assert set(_workflow()["jobs"]) == {"gate", "build", "publish-data", "report-upstream", "deploy-pages"}
    assert "Run tests" in [step.get("name") for step in _steps("build")]


def test_code_and_workflow_changes_trigger_publication():
    """*.py 변경이 다음 cron까지 배포되지 않던 문제: push 트리거가 소스도 포함해야 한다."""
    paths = _workflow()["on"]["push"]["paths"]
    assert "data/coverage/*.json" in paths
    assert {".github/workflows/update.yml", "*.py", "drug_criteria/**", "requirements.txt", "tests/**"} <= set(paths)

    law = _step("build", "Fetch law notices")
    law_commands = {line.strip() for line in law["run"].splitlines()}
    assert {'fetch_staged law python -m drug_criteria.cli.fetch_law --changes-since "$law_changes_since"',
            "fetch_staged law python -m drug_criteria.cli.fetch_law"} <= law_commands
    assert _step("build", "Normalize and build SQLite")["run"] == "python -m drug_criteria.cli.ingest"
    assert _step("build", "Verify candidate publication")["run"] == "python -m drug_criteria.cli.verify --require-series"


def test_push_builds_from_cache_and_collection_still_runs_on_schedule_and_dispatch():
    workflow = _workflow()
    triggers = workflow["on"]
    assert triggers["push"]["branches"] == ["main"]
    assert [entry["cron"] for entry in triggers["schedule"]] == ["23 12 * * 1-5", "23 12 * * 6", "23 14 * * 1-6"]
    assert set(triggers["workflow_dispatch"]["inputs"]) == {"law_changes_since", "mfds_changes_since", "full_sweep"}
    assert workflow["concurrency"] == {"group": "drug-criteria-publication", "cancel-in-progress": False}
    for name in ("Fetch law notices", "Identify MFDS checkpoint base",
                 "Restore MFDS collection checkpoint", "Fetch MFDS permit data", "Fetch MOHW benefit notices",
                 "Fetch HIRA oncology and guidelines"):
        assert _step("build", name)["if"] == COLLECTION_ONLY
    for name in ("Apply verified MFDS checkpoint", "Validate MFDS collection checkpoint", "Save verified MFDS checkpoint",
                 "Save verified supplement cache", SOURCE_GATE, "Record last successful collection date",
                 "Encrypt audited HIRA cache", "Save audited encrypted HIRA cache"):
        assert COLLECTION_ONLY in _step("build", name)["if"]
    assert _step("build", "Fetch HIRA oncology and guidelines")["run"].rstrip().endswith(" --publication")
    mfds = _step("build", "Fetch MFDS permit data")
    assert "github.event.schedule == '23 12 * * 6' || inputs.full_sweep" in mfds["env"]["MFDS_FULL_SWEEP"]
    assert mfds["run"].count("python -m drug_criteria.cli.fetch_mfds") == 3
    assert COLLECTION_ONLY in workflow["jobs"]["report-upstream"]["if"]
    checkout = workflow["jobs"]["build"]["steps"][0]
    assert checkout["with"]["ref"] == "${{ github.event_name != 'schedule' && github.sha || 'refs/heads/main' }}"
    assert checkout["with"]["fetch-depth"] == 0
    for name in ("Run tests", "Run search script tests", "Normalize benefit and HIRA series", "Normalize and build SQLite",
                 "Verify candidate publication", "Build static search", "Check target page links", "Audit research caches",
                 AUDIT):
        step = _step("build", name)
        assert "if" not in step and not step.get("continue-on-error")
    assert "--require-series --hira-book-mode links" in _step("build", "Build static search")["run"]
    assert _step("build", "Check target page links")["run"] == "python -m drug_criteria.cli.check_site_links public"
    steps = _steps("build")
    names = [step.get("name") for step in steps]
    assert names.index("Build static search") + 1 == names.index("Check target page links") < names.index(PAGES_AUDIT)

def test_material_audit_is_a_merge_check_independent_of_publication(tmp_path):
    audit_path = WORKFLOW.with_name("material-audit.yml")
    workflow = _workflow(audit_path)
    assert {"pull_request", "merge_group", "push"} == workflow["on"].keys()
    assert all("paths" not in (event or {}) for event in workflow["on"].values())
    steps = {step["name"]: step for step in workflow["jobs"]["material-audit"]["steps"] if "name" in step}
    audit = steps["Run pinned material workbook audit"]
    assert audit["if"] == "steps.material_paths.outputs.changed == 'true'"
    assert audit["run"] == "sh scripts/test_material_workbooks.sh"

    publication = _workflow()
    assert "material-audit" not in str(publication["jobs"])
    assert "requirements-audit.txt" not in _step("build", "Install dependencies")["run"]
    root = WORKFLOW.parents[2]
    requirements = (root / "requirements-audit.txt").read_text().splitlines()
    assert {"openpyxl==3.1.5", "jsonschema==4.26.0"} <= set(requirements)
    runner = (root / "scripts/test_material_workbooks.sh").read_text()
    assert "-r requirements-audit.txt" in runner
    assert "tests/test_material_ledger_build.py" in runner
    assert "tests/test_workflow.py::test_material_audit_is_a_merge_check_independent_of_publication" in runner
    publication_tests = _step("build", "Run tests")["run"]
    for ignored in ("--ignore-glob='tests/test_material*.py'", "--ignore=tests/test_ledger.py",
                    "--ignore=tests/test_shadow_benefit.py",
                    "--deselect=tests/test_workflow.py::test_material_audit_is_a_merge_check_independent_of_publication"):
        assert ignored in publication_tests

    paths = publication["on"]["push"]["paths"]

    def triggers_publication(path):
        applicable = [pattern for pattern in paths if pattern != "*.py" or "/" not in path]
        matches = [not pattern.startswith("!") for pattern in applicable
                   if fnmatchcase(path, pattern.removeprefix("!"))]
        return bool(matches and matches[-1])

    for path in (".github/workflows/material-audit.yml", "requirements-audit.txt", "pytest.ini",
                 "scripts/audit_material_current.py",
                 "drug_criteria/parsing/material_full.py", "drug_criteria/verify/material_current.py",
                 "tests/test_material_workbooks.py",
                 "drug_criteria/contracts/ledger_contract.md", "tests/fixtures/ledger/tariff.json"):
        assert not triggers_publication(path), path
    assert triggers_publication("drug_criteria/parsing/benefit.py")
    assert triggers_publication("drug_criteria/search/evaluation.py")
    assert triggers_publication("eval/public_search_v2.jsonl")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    commit = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit")
    git(*commit, "--allow-empty", "-qm", "base")
    base = git("rev-parse", "HEAD")
    check = steps["Check for material audit changes"]["run"]
    output = tmp_path / "output"
    for path, expected in (
        ("README.md", "false"),
        ("scripts/audit_material_current.py", "true"),
        ("eval/queries_v1.jsonl", "true"),
        ("drug_criteria/parsing/benefit.py", "true"),
        ("drug_criteria/parsing/documents.py", "true"),
        ("drug_criteria/sources/law/benefit.py", "true"),
        ("drug_criteria/sources/law/renditions.py", "true"),
        ("drug_criteria/sources/hira/cache.py", "true"),
        ("drug_criteria/ingest/drug.py", "true"),
        ("tests/conftest.py", "true"),
        ("drug_criteria/cli/ingest.py", "true"),
        ("tests/fixtures/ledger/tariff.json", "true"),
    ):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        git("add", path)
        git(*commit, "-qm", "change")
        head = git("rev-parse", "HEAD")
        subprocess.run(["bash", "-e", "-c", check], cwd=tmp_path, check=True,
                       env={**os.environ, "BEFORE": base, "GITHUB_SHA": head, "GITHUB_EVENT_NAME": "push",
                            "GITHUB_OUTPUT": str(output)})
        assert output.read_text().splitlines()[-1] == f"changed={expected}", path
        base = head

def test_auxiliary_fetch_failures_are_reported_without_skipping_offline_verification(tmp_path):
    names = [step.get("name") for step in _steps("build")]
    steps = [_step("build", name) for name in (
        "Check ministry supplementary attachments", "Download missing reviewed supplementary attachments",
        "Refresh treatment material observation",
    )]
    assert all(step["continue-on-error"] for step in steps)
    assert "mohw --new" in steps[0]["run"]
    assert "steps.supplement_discovery.outcome == 'success'" in _step("build", AUDIT)["env"]["QA_REVIEW_PATH"]
    reviewed = _step("build", "Verify reviewed supplementary attachments offline")
    assert not reviewed.get("continue-on-error") and "restore --offline" in reviewed["run"]
    assert names.index(steps[1]["name"]) < names.index(reviewed["name"]) < names.index("Normalize and build SQLite")
    report = _step("build", "Report auxiliary collection failures")
    summary = tmp_path / "summary"
    subprocess.run(["bash", "-e", "-c", report["run"]], check=True,
                   env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary), "DISCOVERY": "failure",
                        "DOWNLOAD": "failure", "MATERIAL": "failure"})
    for label in ("보충 첨부 후보 수집 실패", "검토 첨부 다운로드 실패", "치료재료 관측판 갱신 실패"):
        assert label in summary.read_text()


def test_upstream_failures_block_publication_and_are_reported():
    jobs = _workflow()["jobs"]
    assert jobs["build"]["outputs"]["mfds_fetch"] == "${{ steps.fetch_mfds.outcome }}"
    mfds = _step("build", "Fetch MFDS permit data")
    law = _step("build", "Fetch law notices")
    assert (mfds["id"], law["id"]) == ("fetch_mfds", "fetch_law")
    assert mfds["continue-on-error"] is True and law["continue-on-error"] is True
    assert 'test -n "$DATA_GO_KEY" || {' in mfds["run"]
    products = _step("build", "Fetch HIRA product prices")
    assert products["continue-on-error"] is True
    assert products["if"] == COLLECTION_ONLY
    assert products["env"] == {"HIRA_DATA_GO_KEY": "${{ secrets.HIRA_DATA_GO_KEY }}"}
    assert jobs["build"]["outputs"]["hira_products_fetch"] == "${{ steps.fetch_hira_products.outcome }}"
    sources = ("law", "mfds", "benefit", "hira", "hira_products")
    gate = _step("build", SOURCE_GATE)
    assert gate["if"] == COLLECTION_ONLY and not gate.get("continue-on-error")
    assert set(gate["env"]) >= {f"{source.upper()}_FETCH" for source in sources}
    assert _step("build", "Record last successful collection date")["if"] == COLLECTION_ONLY
    report_gate = jobs["report-upstream"]["if"]
    assert report_gate.startswith(f"always() && !cancelled() && {COLLECTION_ONLY} &&")
    for source in sources:
        assert f"needs.build.outputs.{source}_fetch == 'failure'" in report_gate
        assert f"needs.build.outputs.{source}_fetch == 'success'" in report_gate
    assert "${source^^}" not in gate["run"]
    assert "from drug_criteria.verify.collection_fallbacks import verify_fallbacks" in gate["run"]


def test_secret_audit_is_a_fail_closed_step_before_publication():
    """비밀값 누출 검사가 continue-on-error 스텝 안에 있으면 감지해도 게시가 진행된다.

    게시되는 모든 산출물(정규화, MFDS, 공개 DB, Pages)이 만들어진 뒤, artifact 업로드 전에 검사한다.
    """
    steps = _steps("build")
    names = [step.get("name") for step in steps]
    audit = _step("build", AUDIT)
    assert "continue-on-error" not in audit
    assert "if" not in audit
    assert audit["env"]["LAW_OC"] == "${{ secrets.LAW_OC }}"
    assert audit["env"]["DATA_GO_KEY"] == "${{ secrets.DATA_GO_KEY }}"
    assert audit["env"]["HIRA_DATA_GO_KEY"] == "${{ secrets.HIRA_DATA_GO_KEY }}"
    assert audit["env"]["PREPARE_CANDIDATE"] == f"${{{{ {COLLECTION_ONLY} }}}}"
    pages = _step("build", PAGES_AUDIT)
    assert "if" not in pages and not pages.get("continue-on-error")
    assert pages["env"]["AUDIT_PAGES_ONLY"] == "true"
    assert pages["env"]["SOURCE_RELEASE_AUDIT_DIR"] == "${{ runner.temp }}/publication-source"
    assert pages["env"]["HIRA_CACHE_KEY"] == "${{ secrets.HIRA_CACHE_KEY }}"
    assert pages["run"] == audit["run"]
    assert names.index("Verify candidate publication") < names.index(AUDIT) < names.index("Build static search") < names.index(PAGES_AUDIT)
    expected_uploads = {
        "publication-candidate": ("actions/upload-artifact", "candidate", COLLECTION_ONLY),
        "publication-source-${{ steps.source_release.outputs.sha256 }}": (
            "actions/upload-artifact", "${{ runner.temp }}/publication-source.tar.gz.gpg",
            "steps.source_release.outcome == 'success'",
        ),
        "github-pages": ("actions/upload-pages-artifact", "public",
                         "steps.retained_source_release.outcome == 'success' && steps.retained_source_release.outputs.artifact-id != ''"),
    }
    for index, step in enumerate(steps):
        action = step.get("uses", "").split("@", 1)[0]
        if action.startswith("actions/upload-"):
            inputs = step.get("with", {})
            default_name = "github-pages" if action == "actions/upload-pages-artifact" else None
            name = inputs.get("name", default_name)
            boundary = AUDIT if name == "publication-candidate" else PAGES_AUDIT
            assert names.index(boundary) < index, f"{action} must follow the audit"
            assert name in expected_uploads, f"{action} must have a declared publication path"
            expected_action, expected_path, guard = expected_uploads.pop(name)
            assert (action, inputs.get("path"), step.get("if")) == (expected_action, expected_path, guard), (
                f"{action} must use its declared path and guard"
            )
            if action == "actions/upload-pages-artifact":
                assert inputs.get("include-hidden-files") == "false"
    assert not expected_uploads
    assert "leaked" not in _step("build", "Fetch law notices")["run"]


def test_encrypted_inventory_storage_gates_pages_but_not_data_commit():
    jobs = _workflow()["jobs"]
    steps = jobs["build"]["steps"]
    candidate = next(step for step in steps if step.get("with", {}).get("name") == "publication-candidate")
    step_by_id = {step["id"]: step for step in steps if "id" in step}
    encrypt = step_by_id["source_release"]
    upload = step_by_id["retained_source_release"]
    pages = step_by_id["pages_upload"]
    assert steps.index(candidate) < steps.index(encrypt) < steps.index(upload) < steps.index(pages)
    assert candidate["if"] == COLLECTION_ONLY
    assert encrypt["env"] == {"HIRA_CACHE_KEY": "${{ secrets.HIRA_CACHE_KEY }}"}
    assert 'exec 3<<< "$HIRA_CACHE_KEY"' in encrypt["run"]
    report = next(step for step in steps if step.get("name") == "Report blocked Pages publication")
    assert steps.index(upload) < steps.index(report) < steps.index(pages)
    assert "steps.source_release.outcome == 'failure'" in report["if"]
    assert "steps.retained_source_release.outcome == 'failure'" in report["if"]
    assert "steps.retained_source_release.outputs.artifact-id == ''" in report["if"]
    assert "::error::" in report["run"] and "$GITHUB_STEP_SUMMARY" in report["run"]
    assert report["run"].rstrip().endswith("exit 1")
    assert encrypt["continue-on-error"] is upload["continue-on-error"] is True
    assert upload["with"]["retention-days"] == "${{ github.retention_days }}"
    assert upload["with"]["if-no-files-found"] == "error"
    assert jobs["publish-data"]["needs"] == "build"
    assert jobs["publish-data"]["if"] == DATA_PUBLISH
    assert jobs["deploy-pages"]["needs"] == "build"
    assert jobs["deploy-pages"]["if"] == "needs.build.outputs.pages_upload == 'success'"
    assert jobs["build"]["outputs"]["pages_upload"] == "${{ steps.pages_upload.outcome }}"


@pytest.mark.parametrize("phase", ["encrypt", "decrypt"])
def test_injected_audit_storage_failure_exits_the_pages_job_nonzero(tmp_path, phase):
    runner = tmp_path / "runner"
    audit = runner / "publication-source"
    audit.mkdir(parents=True)
    for file in ("stage5-source-audit.json", "stage5-release.json"):
        (audit / file).write_text("{}")
    failing_gpg = tmp_path / "gpg"
    if phase == "encrypt":
        failing_gpg.write_text("#!/bin/sh\ncat <&3 >&2\nexit 73\n")
    else:
        failing_gpg.write_text("#!/bin/sh\ncase \"$*\" in\n  *--decrypt*) cat <&4 >&2; exit 73 ;;\n  *) cat >/dev/null ;;\nesac\n")
    failing_gpg.chmod(0o700)
    output, summary = runner / "outputs", runner / "summary"
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"], "RUNNER_TEMP": str(runner),
           "HIRA_CACHE_KEY": "fixture-passphrase", "GITHUB_OUTPUT": str(output),
           "GITHUB_STEP_SUMMARY": str(summary)}
    encrypt = _step("build", "Encrypt the verified source inventory and release receipt")["run"]
    injection = subprocess.run(["bash", "-ex", "-c", encrypt], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert injection.returncode == 1
    assert not output.exists()
    report = _step("build", "Report blocked Pages publication")["run"]
    failure = subprocess.run(["bash", "-e", "-c", report], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert failure.returncode == 1
    assert failure.stdout == "::error::" + summary.read_text()
    assert "fixture-passphrase" not in injection.stdout + injection.stderr + failure.stdout + failure.stderr + summary.read_text()


def test_page_release_gates_cannot_block_the_audited_data_candidate():
    jobs = _workflow()["jobs"]
    data, pages, build = (jobs[name] for name in ("publish-data", "deploy-pages", "build"))
    assert data["needs"] == "build"
    assert data["if"] == DATA_PUBLISH
    assert build["outputs"]["data_candidate"] == "${{ steps.data_candidate.outcome }}"
    assert pages["needs"] == "build" and pages["if"] == "needs.build.outputs.pages_upload == 'success'"
    steps = build["steps"]
    artifact = next(i for i, step in enumerate(steps) if step.get("id") == "data_candidate")
    assert steps[artifact]["if"] == COLLECTION_ONLY and not steps[artifact].get("continue-on-error")
    for name in (SOURCE_GATE, "Normalize benefit and HIRA series", "Normalize and build SQLite",
                 "Verify candidate publication", "Audit research caches", AUDIT, "Compress MFDS SQLite"):
        assert steps.index(_step("build", name)) < artifact
    for name in ("Run tests", "Run search script tests", "Build publication relations", "Build static search",
                 "Check target page links", "Evaluate public search candidate", "Verify search verdict for the upload tree"):
        assert artifact < steps.index(_step("build", name))
    assert _step("build", "Build the network reference from current publication inputs")["if"] == "github.event_name == 'push'"
    for name in ("Gate default search request counts and transfer bytes", "Verify network verdict for the upload tree"):
        step = _step("build", name)
        assert step["if"] == "github.event_name == 'push' && steps.network_reference.outputs.overridden == 'false'"
        assert '--reference-revision "$SEARCH_REFERENCE"' in step["run"]


def test_push_checks_compare_against_the_last_published_commit():
    assert "github.event.before" not in WORKFLOW.read_text(encoding="utf-8")
    assert _workflow()["permissions"] == {"contents": "read", "deployments": "read"}
    steps = _steps("build")
    published = _step("build", "Find the published commit")
    assert published["id"] == "published" and published["if"] == "github.event_name == 'push'"
    assert "environment=github-pages" in published["run"] and "= success" in published["run"]
    assert "exit 1" in published["run"]
    for name in ("Build the network reference from current publication inputs",):
        step = _step("build", name)
        assert step["env"]["PREVIOUS_PUBLISHED_COMMIT"] == "${{ steps.published.outputs.commit }}"
        assert steps.index(published) < steps.index(step)
    users = [step for step in steps if step.get("env", {}).get("PREVIOUS_PUBLISHED_COMMIT")]
    assert len(users) == 2
    assert all(step["env"]["PREVIOUS_PUBLISHED_COMMIT"] == "${{ steps.published.outputs.commit }}" for step in users)


def test_pages_audit_is_independent_of_the_data_candidate(tmp_path, monkeypatch, capsys):
    marker = "fixture-pages-only-secret"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AUDIT_PAGES_ONLY", "true")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("DATA_GO_KEY", marker)
    page = tmp_path / "public/index.html"
    page.parent.mkdir()
    vector = tmp_path / "semantic-cache/vectors.sqlite"
    vector.parent.mkdir()
    vector.write_bytes(b"verified vectors")
    monkeypatch.setattr(subprocess, "check_output", lambda *args: b"")
    audit = compile(AUDIT_SCRIPT.read_text(), str(AUDIT_SCRIPT), "exec")
    page.write_text("public fixture")
    with pytest.raises(SystemExit) as result:
        exec(audit, {})
    assert result.value.code == 0
    assert not (tmp_path / "candidate").exists()
    page.write_text(marker)
    with pytest.raises(SystemExit) as result:
        exec(audit, {})
    assert result.value.code == 1
    assert marker not in capsys.readouterr().out


def test_pages_audit_checks_detached_release(tmp_path, monkeypatch, capsys):
    marker = "fixture-source-archive-secret"
    audit_dir = tmp_path / "publication-source"
    audit_dir.mkdir()
    vector = tmp_path / "semantic-cache/vectors.sqlite"
    vector.parent.mkdir()
    vector.write_bytes(b"verified vectors")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AUDIT_PAGES_ONLY", "true")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("SOURCE_RELEASE_AUDIT_DIR", str(audit_dir))
    monkeypatch.setenv("HIRA_CACHE_KEY", marker)
    monkeypatch.setattr(subprocess, "check_output", lambda *args: b"")
    audit = compile(AUDIT_SCRIPT.read_text(), str(AUDIT_SCRIPT), "exec")
    with pytest.raises(SystemExit, match="비공개 출처 감사 자료"):
        exec(audit, {})
    (audit_dir / "stage5-release.json").write_text("{}")
    (audit_dir / "stage5-source-audit.json").write_text(json.dumps({"secret": marker}))
    with pytest.raises(SystemExit) as failure:
        exec(audit, {})
    assert failure.value.code == 1
    assert marker not in capsys.readouterr().out


def test_workflow_contracts_accept_yaml_quoting(monkeypatch):
    expected = _workflow()
    quoted = _source().replace("on:\n", '"on":\n', 1)
    quoted = quoted.replace(f"name: {AUDIT}\n", f'name: "{AUDIT}"\n')
    quoted = quoted.replace('- "*.py"', "- '*.py'")
    monkeypatch.setitem(globals(), "_source", lambda: quoted)
    assert _workflow() == expected
    test_code_and_workflow_changes_trigger_publication()
    test_secret_audit_is_a_fail_closed_step_before_publication()


@pytest.mark.parametrize("action", ["actions/upload-artifact", "actions/upload-pages-artifact"])
@pytest.mark.parametrize("mutation", [
    "before_audit", "always", "extra_unaudited", "wrong_path", "wrong_name", "duplicate",
])
def test_secret_audit_contract_rejects_unsafe_uploads(monkeypatch, action, mutation):
    document = _workflow()
    steps = document["jobs"]["build"]["steps"]
    upload = next(step for step in steps if step.get("uses", "").startswith(f"{action}@"))
    if mutation == "before_audit":
        audit_index = next(index for index, step in enumerate(steps) if step.get("name") == AUDIT)
        steps.insert(audit_index, upload.copy())
    elif mutation == "always":
        upload["if"] = "always()"
    elif mutation == "extra_unaudited":
        steps.append({**upload, "with": {**upload["with"], "path": "scratch-output"}})
    elif mutation == "wrong_path":
        upload["with"]["path"] = "scratch-output"
    elif mutation == "wrong_name":
        upload["with"]["name"] = "unexpected-artifact"
    else:
        steps.append(upload.copy())
    monkeypatch.setitem(globals(), "_workflow", lambda: document)
    with pytest.raises(AssertionError, match=re.escape(action + " must ")):
        test_secret_audit_is_a_fail_closed_step_before_publication()


def test_actions_are_pinned_to_full_commits():
    actions = [step["uses"] for job in _workflow()["jobs"].values() for step in job["steps"] if "uses" in step]
    assert actions
    assert all(re.fullmatch(r"[^@]+@[0-9a-f]{40}", action) for action in actions)


def test_checkout_persists_credentials_only_for_data_push():
    for name, job in _workflow()["jobs"].items():
        for step in job["steps"]:
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"].get("persist-credentials", True) is (name == "publish-data")
    assert 'git push origin "HEAD:$GITHUB_REF"' in _promotion_script()


def test_raw_archive_cache_is_gone():
    """raw는 git에 커밋되므로 run_id별 55MB 캐시는 무의미했고 실패한 실행의 자료까지 보존했다."""
    assert all(not step.get("uses", "").startswith("actions/cache@")
               for job in _workflow()["jobs"].values() for step in job["steps"])


def test_hira_cache_path_is_encrypted_and_saved_after_gates():
    names = [step.get("name") for step in _steps("build")]
    restore, open_cache = "Restore encrypted HIRA cache", "Open HIRA cache"
    encrypt, save = "Encrypt audited HIRA cache", "Save audited encrypted HIRA cache"
    order = [names.index(name) for name in (
        restore, open_cache, "Fetch HIRA oncology and guidelines", SOURCE_GATE,
        "Verify candidate publication", "Audit research caches", AUDIT, encrypt, save,
    )]
    assert order == sorted(order)
    restored = _step("build", restore)["with"]
    saved = _step("build", save)
    assert restored["path"] == saved["with"]["path"] == "${{ runner.temp }}/hira-cache.tar.gz.gpg"
    assert "${{ github.run_id }}-${{ github.run_attempt }}" in restored["key"]
    assert restored["key"].startswith(restored["restore-keys"].strip())
    assert restored["key"].startswith("hira-raw-v2-")
    assert "steps.hira_cache_config.outputs.enabled" in _step("build", restore)["if"]
    assert saved["with"]["key"] == "${{ steps.hira_cache.outputs.cache-primary-key }}"
    assert saved["if"].startswith("success()")
    assert "--cipher-algo AES256" in _step("build", encrypt)["run"]
    assert "--decrypt" in _step("build", open_cache)["run"]
    for name in (open_cache, encrypt):
        step = _step("build", name)
        assert step["continue-on-error"] is True
        assert step["env"]["HIRA_CACHE_KEY"] == "${{ secrets.HIRA_CACHE_KEY }}"
        assert step["run"].startswith("set +x\n")
        assert "--passphrase-fd 3" in step["run"]
        assert "unset HIRA_CACHE_KEY" in step["run"]
        subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)
    assert saved["continue-on-error"] is True
    assert "steps.encrypt_hira_cache.outcome == 'success'" in saved["if"]


def test_push_requires_hira_cache_before_normalizing(tmp_path):
    from drug_criteria.contracts.hira_products import API_FIELDS, CATALOGUE_BASELINE_COUNT, PRODUCTS_FILE, PRODUCT_FIELDS, PROVENANCE_FILE
    from drug_criteria.parsing.hira_guideline_pdf import GUIDELINE_BOOK
    from drug_criteria.parsing.hira_onc_history import COMPILATION
    from drug_criteria.storage.hira_products import store_products

    guard = _step("build", "Require restored HIRA publication cache")
    assert guard["if"] == "github.event_name == 'push' || steps.fetch_hira.outcome != 'success' || steps.fetch_hira_products.outcome != 'success'"
    assert not guard.get("continue-on-error")
    names = [step.get("name") for step in _steps("build")]
    assert names.index(guard["name"]) < names.index("Normalize benefit and HIRA series")
    command = ["bash", "-e", "-c", guard["run"].replace("python -", '"$TEST_PYTHON" -')]
    env = {**os.environ, "PYTHONPATH": str(WORKFLOW.parents[2]), "TEST_PYTHON": sys.executable}
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "심평원 게시 원본 캐시" in result.stdout
    cache = tmp_path / "data/raw_hira"
    for name in ("onc.json", "guideline.json", "guideline_amendment.json", "listings.json", COMPILATION):
        path = cache / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and GUIDELINE_BOOK in result.stdout
    book = cache / GUIDELINE_BOOK
    book.parent.mkdir(parents=True, exist_ok=True)
    book.write_bytes(b"fixture")
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "약가기준 수집 자료와 매니페스트" in result.stderr
    data = tmp_path / "data"
    product = dict.fromkeys(PRODUCT_FIELDS, "") | {
        "insurance_code": "073400340", "name": "리피토정", "coverage": "급여",
        "ceiling_price": "638", "prescription": "전문", "effective_date": "20260101",
        "manufacturer": "제조사", "ingredient_code": "111501ATB", "unit": "정",
        "class_no": "218",
    }
    raw = json.dumps([product]).encode()
    (data / PRODUCTS_FILE).write_bytes(raw)
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "약가기준 수집 자료와 매니페스트" in result.stderr
    manifest_path = data / PROVENANCE_FILE
    source = dict(zip(API_FIELDS, [product[field] for field in PRODUCT_FIELDS], strict=True)) | {"meftDivNo": "218"}
    rows = [product | {"insurance_code": code, "source_fields": source | {"mdsCd": code}}
            for i in range(CATALOGUE_BASELINE_COUNT) for code in (f"{100000000 + i:09}",)]
    receipt = store_products(data, rows, "20260101")
    subprocess.run(command, cwd=tmp_path, env=env, check=True)
    manifest_path.write_text(json.dumps(receipt | {"query": {"mdsCd": product["insurance_code"]}}))
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "약가기준 수집 자료와 매니페스트" in result.stderr
    manifest_path.write_text(json.dumps(receipt))
    store_products(data, [rows[0] | {"ceiling_price": "9999999"}, *rows[1:]], "20260101")
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "약가기준 수집 자료와 매니페스트" in result.stderr


@pytest.mark.parametrize("leaked", [False, True, "product", "compressed-product", "receipt"])
def test_push_audits_pages_without_creating_a_candidate(tmp_path, benefit_candidate, leaked):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    marker = "fixture-push-secret"
    public = tmp_path / "public"
    public.mkdir()
    (public / "index.html").write_text(marker if leaked is True else "published")
    if leaked == "compressed-product":
        import gzip
        from hashlib import sha256
        from drug_criteria.contracts.hira_products import CATALOGUE_SCHEMA_VERSION, PROVENANCE_FILE, catalogue_blob

        data = tmp_path / "data"
        payload = gzip.compress(marker.encode(), mtime=0)
        digest = sha256(payload).hexdigest()
        path = data / catalogue_blob(digest)
        path.parent.mkdir(parents=True)
        path.write_bytes(payload)
        (data / PROVENANCE_FILE).write_text(json.dumps({"schema_version": CATALOGUE_SCHEMA_VERSION, "sha256": digest}))
    elif isinstance(leaked, str):
        filename = "hira_products.json" if leaked == "product" else "hira_products.manifest.json"
        (tmp_path / "data").mkdir(exist_ok=True)
        (tmp_path / "data" / filename).write_text(marker)
    env = {**os.environ, "PREPARE_CANDIDATE": "false", "LAW_OC": marker, "DATA_GO_KEY": "", "QA_REVIEW_PATH": ""}
    result = subprocess.run([sys.executable, str(AUDIT_SCRIPT)], cwd=tmp_path, env=env,
                            capture_output=True, text=True)
    assert result.returncode == int(bool(leaked))
    assert marker not in result.stdout + result.stderr
    assert not (tmp_path / "candidate").exists()


@pytest.mark.parametrize("mode", ["race", "conflict", "outside_data", "outside_after_rebase", "push_rejected"])
def test_publish_data_rebases_and_retries_only_data(tmp_path, mode):
    remote = tmp_path / "remote.git"
    source = tmp_path / "source"
    publisher = tmp_path / "publisher"

    def git(directory, *args):
        return subprocess.check_output(["git", "-C", str(directory), *args], text=True).strip()

    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(tmp_path, "init", "-q", "-b", "main", str(source))
    git(source, "config", "user.name", "Fixture")
    git(source, "config", "user.email", "fixture@example.test")
    (source / "data/series").mkdir(parents=True)
    (source / "data/series/state.txt").write_text("base\n")
    git(source, "add", "data")
    git(source, "commit", "-qm", "base")
    git(source, "push", "-q", str(remote), "main")
    base = git(source, "rev-parse", "HEAD")
    git(tmp_path, "clone", "-q", "-b", "main", str(remote), str(publisher))
    git(publisher, "checkout", "-q", "--detach")
    candidate = publisher / "candidate"
    changed = {
        "outside_data": "workflow.txt",
        "outside_after_rebase": "data/series/new.txt",
    }.get(mode, "data/series/state.txt")
    file = candidate / "canonical" / changed
    file.parent.mkdir(parents=True)
    file.write_text("collected\n")
    (candidate / "canonical-paths").write_bytes(os.fsencode(changed) + b"\0")

    if mode in {"race", "conflict"}:
        upstream_path = "code.txt" if mode == "race" else changed
        (source / upstream_path).write_text("upstream\n")
        git(source, "add", upstream_path)
        git(source, "commit", "-qm", "concurrent change")
    elif mode == "outside_after_rebase":
        git(source, "mv", "data/series", "archive")
        git(source, "commit", "-qm", "move series")
        git(publisher, "config", "merge.directoryRenames", "true")
    upstream = git(source, "rev-parse", "HEAD")
    hook = publisher / ".git/hooks/pre-push"
    if mode == "race":
        hook.write_text('#!/bin/bash\nif [ ! -e "$PUSH_MARKER" ]; then\n'
                        '  touch "$PUSH_MARKER"\n  git -C "$SOURCE" push -q "$REMOTE" main\nfi\n')
        hook.chmod(0o755)
    elif mode in {"conflict", "outside_after_rebase"}:
        git(source, "push", "-q", str(remote), "main")
    elif mode == "push_rejected":
        hook.write_text('#!/bin/bash\necho attempted >> "$PUSH_MARKER"\nexit 1\n')
        hook.chmod(0o755)

    output = tmp_path / "output"
    marker = tmp_path / "push-marker"
    env = {**os.environ, "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ID": "42", "GITHUB_OUTPUT": str(output),
           "SOURCE": str(source), "REMOTE": str(remote), "PUSH_MARKER": str(marker)}
    script = _promotion_script()
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=publisher, env=env,
                            capture_output=True, text=True)
    published = git(remote, "rev-parse", "refs/heads/main")
    if mode == "race":
        assert result.returncode == 0, result.stdout + result.stderr
        assert "failed to push" in result.stderr and marker.exists()
        assert git(remote, "rev-parse", f"{published}^") == upstream
        assert git(remote, "diff", "--name-only", upstream, published) == changed
        assert git(remote, "show", f"{published}:{changed}") == "collected"
        assert output.read_text() == "changed=true\ntag=data-42\n"
    else:
        assert result.returncode == 1 and not output.exists()
        assert published == upstream
        if mode == "conflict":
            assert "충돌했습니다" in result.stdout
            assert not (publisher / ".git/rebase-merge").exists()
        elif mode == "outside_data":
            assert "데이터 경로 밖" in result.stdout
            assert git(publisher, "rev-parse", "HEAD") == base
        elif mode == "outside_after_rebase":
            assert "적용한 변경에 데이터 경로 밖" in result.stdout
            assert git(publisher, "diff", "--name-only", upstream, "HEAD") == "archive/new.txt"
        else:
            assert marker.read_text().splitlines() == ["attempted"] * 3


@pytest.mark.skipif(shutil.which("gpg") is None, reason="GnuPG executable unavailable")
def test_hira_encrypted_cache_round_trip(tmp_path):
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    home = tmp_path / "gpg"
    home.mkdir(mode=0o700)
    root = tmp_path / "data/raw_hira"
    root.mkdir(parents=True)
    book = root / "linked.pdf"
    book.write_bytes(b"local HIRA cache fixture")
    env = {**os.environ, "RUNNER_TEMP": str(runner_temp), "GNUPGHOME": str(home),
           "HIRA_CACHE_KEY": "fixture-passphrase", "GITHUB_OUTPUT": str(tmp_path / "output")}
    encrypt = _step("build", "Encrypt audited HIRA cache")["run"]
    restore = _step("build", "Open HIRA cache")["run"].replace(
        "python .github/scripts/restore_hira_cache.py", f'"{sys.executable}" "{WORKFLOW.parents[1] / "scripts/restore_hira_cache.py"}"',
    )

    subprocess.run(["bash", "-e", "-c", encrypt], cwd=tmp_path, env=env, check=True)
    archive, = runner_temp.iterdir()
    assert book.read_bytes() not in archive.read_bytes()
    book.unlink()
    root.rmdir()
    wrong_key = {**env, "HIRA_CACHE_KEY": "changed-fixture-passphrase"}
    subprocess.run(["bash", "-e", "-c", restore], cwd=tmp_path, env=wrong_key, check=True)
    assert not book.exists()
    subprocess.run(["bash", "-e", "-c", restore], cwd=tmp_path, env=env, check=True)
    assert book.read_bytes() == b"local HIRA cache fixture"
    assert list(runner_temp.iterdir()) == [archive]
    assert (tmp_path / "output").read_text() == "restored=true\n"


def test_build_site_no_longer_receives_collection_status():
    """푸터는 실패·시도 정보를 담지 않으므로 COLLECTION_STATUS 경로는 사라져야 한다."""
    build = _step("build", "Build static search")
    assert {"COLLECTION_STATUS", "LAW_FETCH"}.isdisjoint(build.get("env", {}))
    command = build["run"].replace("\\\n", "").split()
    assert command == [
        "time", "python", "-m", "drug_criteria.cli.build_site", "--require-series", "--hira-book-mode", "links", "--series-workers", "3",
        "--semantic-cache", '"$RUNNER_TEMP/semantic-cache"', "--audit-dir", '"$RUNNER_TEMP/publication-source"',
    ]


def test_collection_marker_runs_before_candidate_verification_and_site():
    record_name = "Record last successful collection date"
    record = _step("build", record_name)
    assert record["if"] == COLLECTION_ONLY
    assert record["env"]["SUCCESSFUL_SOURCES"] == "${{ steps.collect.outputs.succeeded }}"
    names = [step.get("name") for step in _steps("build")]
    order = [names.index(name) for name in
             (SOURCE_GATE, HIRA_GUARD, record_name, "Verify candidate publication", "Build static search")]
    assert order == sorted(order)


def _run_source_step(name, root, env, *, hira_fixture=False):
    script = _step("build", name)["run"].replace("python -", '"$TEST_PYTHON" -')
    if hira_fixture:
        # Substitute the fixture's book pins. All manifest and attachment checks still run.
        script = script.replace("from drug_criteria.verify.series import hira_origins, verified_book",
                                "from drug_criteria.verify.series import hira_origins, verified_book\n"
                                '    ONC_DIGEST = GUIDELINE_DIGEST = os.environ["FIXTURE_BOOK_SHA"]')
    return subprocess.run(["bash", "-e", "-c", script], cwd=root, env=env, capture_output=True, text=True)


@pytest.fixture
def collection_runner(tmp_path, benefit_candidate):
    from drug_criteria.parsing.hira_guideline_pdf import GUIDELINE_BOOK
    from drug_criteria.parsing.hira_onc_history import COMPILATION
    from drug_criteria.sources.mfds.merge import merge_item
    from drug_criteria.storage.hira_products import product_snapshot_path
    from drug_criteria.storage.mfds_state import MfdsState

    repo = WORKFLOW.parents[2]
    data = tmp_path / "data"
    paths = {
        "law": "raw/20261202_2026-42/001_별지.pdf",
        "benefit": next((data / "raw_benefit").glob("*/*.pdf")).relative_to(data).as_posix(),
        "mfds": "mfds/items/42.json",
        "hira": f"raw_hira/{GUIDELINE_BOOK}",
        "hira_products": "hira_products.manifest.json",
    }
    benefit_dir = (data / paths["benefit"]).parent
    shutil.copytree(benefit_dir, (data / paths["law"]).parent)
    shutil.copyfile(data / "versions_benefit.json", data / "versions.json")
    merge_item({"ITEM_SEQ": "42", "ITEM_NAME": "예시"}, data / "mfds/items", "2026-12-15T00:00:00Z")
    MfdsState(data / "mfds/sync.json", data / "mfds/backfill.json").save_sync("20261215", None)

    hira = data / "raw_hira"
    book = b"pinned book fixture"
    for name in (GUIDELINE_BOOK, COMPILATION):
        path = hira / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(book)
    listings = {}
    for folder in ("onc", "guideline", "guideline_amendment"):
        row = {"id": "1", "url": "https://www.hira.or.kr/1", "title": "기준", "posted": "20261215",
               "reference": "예시"}
        html = (hira / folder / "1.html")
        html.parent.mkdir(exist_ok=True)
        html.write_text(
            '<html><body><div class="title">기준</div><ul class="writer"><li>관련근거 예시 게시일 2026-12-15</li></ul>'
            "<div class=\"view\">본문</div><script>({furl: '/?brdBltNo=1'})</script></body></html>",
            encoding="utf-8",
        )
        (hira / f"{folder}.json").write_text(json.dumps([row | {"html": f"{folder}/1.html"}]))
        listings["guideline_search" if folder == "guideline_amendment" else folder] = [row]
    (hira / "listings.json").write_text(json.dumps(listings | {"onc_board_checked_on": "20261214"}))

    receipt = repo / "data/hira_products.manifest.json"
    shutil.copyfile(receipt, data / receipt.name)
    blob = product_snapshot_path(repo / "data", json.loads(receipt.read_bytes()))
    relative = blob.relative_to(repo / "data")
    (data / relative).parent.mkdir(exist_ok=True)
    shutil.copyfile(blob, data / relative)
    (data / "collection.json").write_text(json.dumps({"last_success_date": "20261215", "feeds": {}}))

    (tmp_path / "drug_criteria").symlink_to(repo / "drug_criteria", target_is_directory=True)
    (tmp_path / ".github").symlink_to(repo / ".github", target_is_directory=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    stream = BytesIO()
    stream.write(b"commit refs/heads/fixture\ncommitter Fixture <fixture@example.test> 0 +0000\ndata 0\n")
    for item in sorted((data / "mfds").rglob("*.json")):
        body = item.read_bytes()
        stream.write(f"M 100644 inline {item.relative_to(tmp_path)}\ndata {len(body)}\n".encode())
        stream.write(body + b"\n")
    stream.write(b"\n")
    subprocess.run(["git", "fast-import", "--quiet"], cwd=tmp_path, input=stream.getvalue(), check=True)
    subprocess.run(["git", "symbolic-ref", "HEAD", "refs/heads/fixture"], cwd=tmp_path, check=True)
    subprocess.run(["git", "read-tree", "HEAD"], cwd=tmp_path, check=True)
    env = {**os.environ, "GITHUB_WORKSPACE": str(tmp_path), "RUNNER_TEMP": str(tmp_path),
           "GITHUB_OUTPUT": str(tmp_path / "output"), "PYTHONPATH": str(repo), "TEST_PYTHON": sys.executable,
           "FIXTURE_BOOK_SHA": sha256(book).hexdigest(),
           "LAW_OC": "", "DATA_GO_KEY": "", "PREVIOUS_PUBLISHED_COMMIT": ""}
    helper = Path(".github/scripts/collect-source.sh")
    (tmp_path / helper.parent).mkdir(parents=True, exist_ok=True)
    (tmp_path / helper).write_bytes((repo / helper).read_bytes())
    result = _run_source_step("Prepare isolated source collection", tmp_path, env)
    assert result.returncode == 0, result.stderr
    return data, paths, env


@pytest.mark.parametrize("failed", tuple(SOURCES))
@pytest.mark.parametrize("corrupt", [False, True])
def test_each_source_requires_verified_fallback_and_keeps_failed_files(collection_runner, failed, corrupt):
    from drug_criteria.contracts.coverage_dates import today_kst

    data, paths, env = collection_runner
    root = data.parent
    prior = data / paths[failed]
    if corrupt:
        prior.write_bytes(b"invalid baseline")
    originals = {name: (data / path).read_bytes() for name, path in paths.items()}
    for source, relative in paths.items():
        status = "failure" if source == failed else "success"
        env[f"{source.upper()}_FETCH"] = status
        simulate = [
            "bash", "-e", "-c",
            'source "$RUNNER_TEMP/collect-source.sh"; stage_collection "$1"; '
            'fetch_staged "$1" bash -c \'printf fresh > "$1"; exit "$2"\' bash "$2" "$3"',
            "bash", source, f"data/{relative}", "124" if status == "failure" else "0",
        ]
        result = subprocess.run(simulate, cwd=root, env=env, capture_output=True, text=True)
        assert result.returncode == (124 if status == "failure" else 0), result.stderr
    assert all((data / path).read_bytes() == originals[name] for name, path in paths.items())
    assert "failure_class=transient" in (root / "output").read_text()

    result = _run_source_step(SOURCE_GATE, root, env)
    if result.returncode == 0 and failed in {"hira", "hira_products"}:
        env.update(CHECK_HIRA=str(failed == "hira").lower(), CHECK_PRICES=str(failed == "hira_products").lower(),
                   HIRA_FALLBACK=str(failed == "hira").lower(), PRICES_FALLBACK=str(failed == "hira_products").lower(),
                   HIRA_CACHE_RESTORED="true")
        result = _run_source_step(HIRA_GUARD, root, env, hira_fixture=True)
    assert (result.returncode != 0) is corrupt, result.stdout + result.stderr
    assert prior.read_bytes() == originals[failed]
    state = data / "collection.json"
    if corrupt:
        assert "source_dates" not in json.loads(state.read_bytes())
        return
    assert all((data / paths[name]).read_bytes() == b"fresh" for name in paths if name != failed)
    outputs = dict(line.split("=", 1) for line in (root / "output").read_text().splitlines())
    result = _run_source_step("Record last successful collection date", root, env | {
        "SUCCESSFUL_SOURCES": outputs["succeeded"], "HIRA_FALLBACK_DATE": outputs.get("hira_date", ""),
        "PRICES_FALLBACK_DATE": outputs.get("prices_date", ""),
    })
    assert result.returncode == 0, result.stderr
    record = json.loads(state.read_bytes())
    assert record["last_success_date"] == "20261215"
    assert record["feeds"].keys() == {feed for feed, source in FEED_SOURCES.items() if source != failed}
    assert all(window["verified_through"] == window["last_success"] == today_kst()
               for window in record["feeds"].values())
    fallback_date = {
        "hira": "20261214",
        "hira_products": json.loads(originals["hira_products"])["fetched_on"],
    }.get(failed, "20261215")
    assert record["source_dates"] == {name: fallback_date if name == failed else today_kst() for name in paths}


def test_all_sources_failed_stops_publication_even_with_previous_data(collection_runner):
    data, _, env = collection_runner
    result = _run_source_step(SOURCE_GATE, data.parent,
                              env | {f"{name.upper()}_FETCH": "failure" for name in SOURCES})
    assert result.returncode and "모든 출처" in result.stderr
    assert not (data.parent / "output").exists()


def test_mfds_staging_failure_is_an_independent_source_failure(tmp_path):
    stage = _step("build", "Apply verified MFDS checkpoint")
    fetch = _step("build", "Fetch MFDS permit data")
    assert stage["continue-on-error"] and fetch["continue-on-error"]
    assert fetch["env"]["MFDS_STAGE"] == "${{ steps.stage_mfds.outcome }}"
    (tmp_path / "collect-source.sh").write_text("fetch_staged() { echo unexpected-fetch; }\n")
    result = _run_source_step(fetch["name"], tmp_path, {
        **os.environ, "TEST_PYTHON": sys.executable, "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(tmp_path / "output"), "MFDS_STAGE": "failure", "DATA_GO_KEY": "fixture",
    })
    assert result.returncode and "unexpected-fetch" not in result.stdout
    assert (tmp_path / "output").read_text() == "failure_class=structural\n"


def test_mfds_fallback_rejects_untracked_permit_even_when_git_diff_is_clean(collection_runner):
    data, _, env = collection_runner
    from drug_criteria.sources.mfds.merge import merge_item

    merge_item({"ITEM_SEQ": "43", "ITEM_NAME": "미검증"}, data / "mfds/items", "2026-12-15T00:00:00Z")
    subprocess.run(["git", "diff", "--quiet", "HEAD", "--", "data/mfds"], cwd=data.parent, check=True)
    result = _run_source_step(SOURCE_GATE, data.parent, env | {
        f"{source.upper()}_FETCH": "failure" if source == "mfds" else "success" for source in SOURCES
    })
    assert result.returncode and "식약처 허가정보 이전 검증 자료" in result.stderr


@pytest.mark.parametrize("restored", ["false", "true"])
def test_hira_fallback_requires_a_restored_cache_and_prefers_its_receipt(collection_runner, restored):
    data, _, env = collection_runner
    receipt = data / "raw_hira/collection-receipt.json"
    receipt.write_text('{"collected_on":"20261213"}')
    env.update(CHECK_HIRA="true", CHECK_PRICES="false", HIRA_FALLBACK="true", HIRA_CACHE_RESTORED=restored)
    result = _run_source_step(HIRA_GUARD, data.parent, env, hira_fixture=True)
    if restored == "true":
        assert result.returncode == 0, result.stderr
        assert "hira_date=20261213" in (data.parent / "output").read_text()
    else:
        assert result.returncode and "이전 검증 자료" in result.stderr
        assert not (data.parent / "output").exists()


def test_all_sources_succeed_and_advance_the_legacy_collection_date(tmp_path):
    from drug_criteria.storage.collection import record_collection

    path = tmp_path / "collection.json"
    path.write_text(json.dumps({"last_success_date": "20261215", "feeds": {"fixture_feed": {}}}))
    record_collection(path, "20261218", set(SOURCES))
    record = json.loads(path.read_bytes())
    assert record["last_success_date"] == "20261218"
    assert record["source_dates"] == dict.fromkeys(SOURCES, "20261218")
    assert record["feeds"] == {feed: {
        "feed": feed, "scope": SOURCES[source], "first_covered": "20261218", "verified_through": "20261218",
        "last_success": "20261218", "holes": [], "historical": "unknown", "observed_days": ["20261218"],
    } for feed, source in FEED_SOURCES.items() if feed.startswith("hira_")}


def _registry(data, name, raw, rows, collected):
    (data / name).write_text(json.dumps([{"시행일자": day, "행정규칙일련번호": sequence} for day, sequence in rows]))
    for day, sequence in rows:
        folder = data / raw / f"{day}_{sequence}"
        folder.mkdir(parents=True, exist_ok=True)
        meta = {"complete": sequence in collected, "version": {"행정규칙일련번호": sequence}}
        (folder / "meta.json").write_text(json.dumps(meta))


def test_collection_extends_verified_history_and_keeps_failed_feed_windows(tmp_path):
    from drug_criteria.storage.collection import read_collection, record_collection

    path = tmp_path / "collection.json"
    _registry(tmp_path, "versions.json", "raw", [("20180101", "1"), ("20261220", "2")], {"1"})
    path.write_text(json.dumps({"last_success_date": "20261215"}))
    record_collection(path, "20261216", set(SOURCES))
    record_collection(path, "20261218", set(SOURCES) - {"law", "hira"}, fallback_dates={"hira": "20261216"})
    record_collection(path, "20261219", set(SOURCES) - {"law"})
    feeds = read_collection(path)["feeds"]
    assert feeds["mohw_drug"] == {
        "feed": "mohw_drug", "scope": SOURCES["law"], "first_covered": "20180101", "verified_through": "20261216",
        "last_success": "20261216", "holes": [], "historical": "verified"}
    assert "mohw_benefit" not in feeds
    assert feeds["hira_onc"]["observed_days"] == ["20261215", "20261216", "20261219"]
    assert "hira_drug" not in feeds


@pytest.mark.parametrize(("collected", "start"), [
    ({"a", "b", "c", "d"}, "20150630"),
    ({"c", "d"}, "20180401"),
    ({"a", "c", "d"}, "20180401"),
    ({"a", "b", "c"}, None),
    (set(), None),
])
def test_verified_window_starts_after_the_newest_uncollected_registry_version(tmp_path, collected, start):
    from drug_criteria.storage.collection import read_collection, record_collection

    path = tmp_path / "collection.json"
    _registry(tmp_path, "versions_benefit.json", "raw_benefit",
              [("20150630", "a"), ("20171001", "b"), ("20180401", "c"), ("20180501", "d"), ("20270101", "e")], collected)
    record_collection(path, "20261220", set(SOURCES))
    window = read_collection(path)["feeds"].get("mohw_benefit")
    if start is None:
        assert window is None
    else:
        assert (window["historical"], window["first_covered"]) == ("verified", start)


def test_collection_rejects_a_malformed_feed_record(tmp_path):
    from drug_criteria.storage.collection import read_collection

    path = tmp_path / "collection.json"
    path.write_text(json.dumps({"last_success_date": "20261215", "feeds": []}))
    with pytest.raises(ValueError):
        read_collection(path)


@pytest.mark.parametrize(("status", "expected"), [
    (404, "structural"), (503, "transient"), ("invalid-format", "structural"), (None, "transient"),
])
def test_collection_failure_uses_typed_cause(tmp_path, monkeypatch, status, expected):
    from urllib.error import HTTPError

    from drug_criteria.infra.collection_outcome import run_fetch

    output = tmp_path / "failures"
    monkeypatch.setenv("COLLECTION_FAILURES", str(output))
    if status is None:
        error = TimeoutError("fixture")
    elif status == "invalid-format":
        error = ValueError("fixture")
    else:
        error = HTTPError("https://example.test", status, "fixture", None, None)

    def fetch():
        try:
            raise error
        except (OSError, ValueError):
            raise RuntimeError("수집 실패") from None

    with pytest.raises(RuntimeError):
        run_fetch(fetch)
    assert output.read_text() == expected + "\n"


@pytest.mark.parametrize("wrapper", [False, True])
def test_terminating_structural_failure_is_recorded_after_a_timeout(tmp_path, monkeypatch, wrapper):
    from drug_criteria.infra.collection_outcome import note_failure, run_fetch

    output = tmp_path / "failures"
    monkeypatch.setenv("COLLECTION_FAILURES", str(output))

    def fetch():
        note_failure(TimeoutError())
        if not wrapper:
            raise KeyError("첨부파일")
        try:
            raise KeyError("첨부파일")
        except KeyError:
            raise SystemExit("수집 실패") from None

    with pytest.raises(SystemExit if wrapper else KeyError):
        run_fetch(fetch)
    assert output.read_text().splitlines() == ["transient", "structural"]


def test_reported_transport_budget_failure_is_not_reclassified(tmp_path, monkeypatch):
    from drug_criteria.infra.collection_outcome import CollectionFailuresRecorded, note_failure, run_fetch

    output = tmp_path / "failures"
    monkeypatch.setenv("COLLECTION_FAILURES", str(output))

    def fetch():
        note_failure(TimeoutError())
        raise SystemExit("수집 실패") from CollectionFailuresRecorded("전송 한도 초과")

    with pytest.raises(SystemExit):
        run_fetch(fetch)
    assert output.read_text().splitlines() == ["transient"]


def test_upstream_failure_opens_or_updates_issue():
    report = _workflow()["jobs"]["report-upstream"]
    assert report["permissions"]["issues"] == "write"
    step = _step("report-upstream", "Report stale upstream data")
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    run = step["run"]
    assert "gh issue list --label upstream-failure --state open" in run
    assert "gh issue edit" in run and "gh issue create --title" in run
    assert "gh issue comment" not in run
    assert "GITHUB_STEP_SUMMARY" in run
    assert "exit 1" not in run


@pytest.mark.parametrize(("existing", "published"), [("17", True), ("", False)])
def test_upstream_report_names_and_classifies_each_failure(tmp_path, existing, published):
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\nif [ "$2" = list ]; then printf "%s" "$EXISTING"; '
                  'else printf "%s\\n" "$@" >> "$ISSUE_CALLS"; fi\n')
    gh.chmod(0o755)
    summary = tmp_path / "summary"
    calls = tmp_path / "calls"
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "GITHUB_STEP_SUMMARY": str(summary),
           "ISSUE_CALLS": str(calls), "EXISTING": existing, "RUN_ID": "12", "DATA_PUBLISHED": str(published).lower(),
           "PAGES_DEPLOYED": str(published).lower(), "RUN_URL": "https://example.test/run",
           "LAW_FETCH": "success", "MFDS_FETCH": "failure", "MFDS_FAILURE_CLASS": "structural",
           "BENEFIT_FETCH": "failure", "BENEFIT_FAILURE_CLASS": "transient",
           "HIRA_FETCH": "success", "HIRA_PRODUCTS_FETCH": "success"}
    command = _step("report-upstream", "Report stale upstream data")["run"]
    subprocess.run(["bash", "-e", "-c", command], cwd=tmp_path, env=env, check=True)
    issue = calls.read_text()
    assert ("edit\n17" if existing else "create\n--title") in issue
    assert re.search(r"\[구조적 수집 실패\].*식약처 허가정보", issue)
    for body in (issue, summary.read_text()):
        assert "식약처 허가정보 · 구조적 실패 (structural)" in body
        assert "보건복지부 보험급여 · 일시적 실패 (transient)" in body
        assert ("이전 검증 자료로 데이터 및 Pages 게시" if published else "미게시") in body


def test_issue_escalates_consecutive_transient_runs_and_separates_source_labels(tmp_path):
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\ncase "$2" in\nlist) echo 17 ;;\nview) printf "%s\\n" "$PREVIOUS" ;;\n'
                  'edit|close) printf "%s\\n" "$@" > "$CALLS" ;;\nesac\n')
    gh.chmod(0o755)
    calls = tmp_path / "calls"
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "CALLS": str(calls),
           "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"), "RUN_URL": "https://example.test/run",
           "DATA_PUBLISHED": "true", "PAGES_DEPLOYED": "true",
           **{f"{name.upper()}_FETCH": "success" for name in SOURCES}}
    command = _step("report-upstream", "Report stale upstream data")["run"]

    def issue(run, previous, **overrides):
        subprocess.run(["bash", "-e", "-c", command], check=True,
                       env=env | {"RUN_ID": run, "PREVIOUS": previous} | overrides)
        return calls.read_text()

    failures = {"MFDS_FETCH": "failure", "BENEFIT_FETCH": "failure",
                "MFDS_FAILURE_CLASS": "transient", "BENEFIT_FAILURE_CLASS": "transient"}
    first = issue("12", "", **failures)
    assert "연속 실패" not in first
    repeated = issue("13", first, **failures)
    assert "연속 실패 식약처 허가정보, 보건복지부 보험급여" in repeated
    assert "연속 실패 식약처 허가정보, 보건복지부 보험급여" in issue("13", repeated, **failures)
    assert "연속 실패" not in issue("12", first, **failures)
    structural = issue("14", "", **(failures | {"MFDS_FAILURE_CLASS": "structural",
                                                "BENEFIT_FAILURE_CLASS": "structural"}))
    assert "식약처 허가정보, 보건복지부 보험급여" in structural
    assert issue("15", structural, PAGES_DEPLOYED="false") == structural
    assert issue("15", structural, DATA_PUBLISHED="false") == structural
    assert "close\n17" in issue("15", structural)


def test_fallback_runtime_error_uses_the_source_message(tmp_path, monkeypatch):
    from drug_criteria.verify import collection_fallbacks

    def fail(_):
        raise RuntimeError("internal guard details")

    monkeypatch.setattr(collection_fallbacks, "verify_law", fail)
    with pytest.raises(ValueError, match="^보건복지부 약제 고시 이전 검증 자료를 확인할 수 없습니다.$"):
        collection_fallbacks.verify_fallbacks(tmp_path, set(SOURCES) - {"law"}, {})


def test_pages_deploy_does_not_wait_for_data_commit():
    deploy = _workflow()["jobs"]["deploy-pages"]
    assert deploy["needs"] == "build"
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}


def test_http_timeout_is_short_enough_to_fail_fast():
    """차단된 상위 서버에 60초×3회씩 기다리면 실행당 30분을 버린다."""
    assert common.HTTP_TIMEOUT_SECONDS <= 15


def _schedule_crons(document):
    return [entry["cron"] for entry in document["on"]["schedule"]]


def test_schedule_has_separate_weekday_and_saturday_crons():
    """평일 증분 / 토요일 전량을 서로 다른 cron으로 나눈다. 일요일은 어느 쪽에도 없어야 한다."""
    document = _workflow()
    crons = _schedule_crons(document)
    assert len(crons) == 3
    dow_fields = [cron.split()[-1] for cron in crons]
    assert "1-5" in dow_fields, dow_fields
    assert "6" in dow_fields, dow_fields
    for field in dow_fields:
        assert "0" not in field.split(",")
        assert "7" not in field.split(",")
        assert "*" != field


def _mfds_full_sweep_expression() -> str:
    value = _step("build", "Fetch MFDS permit data")["env"]["MFDS_FULL_SWEEP"]
    return value.removeprefix("${{").removesuffix("}}").strip()


def test_full_sweep_only_on_saturday_schedule():
    crons = _schedule_crons(_workflow())
    saturday_cron = next(cron for cron in crons if cron.split()[-1] == "6")
    weekday_cron = next(cron for cron in crons if cron.split()[-1] == "1-5")
    expression = _mfds_full_sweep_expression()
    assert f"github.event.schedule == '{saturday_cron}'" in expression
    assert weekday_cron not in expression
    assert "inputs.full_sweep" in expression
    assert "--full" in _step("build", "Fetch MFDS permit data")["run"]


def test_saturday_cron_literal_in_expression_matches_actual_schedule():
    """cron 표현을 바꾸면 MFDS_FULL_SWEEP 식 안의 리터럴도 같이 바뀌지 않으면 토요일에도 전량이 안 돌아간다."""
    crons = _schedule_crons(_workflow())
    saturday_cron = next(cron for cron in crons if cron.split()[-1] == "6")
    assert f"github.event.schedule == '{saturday_cron}'" in _mfds_full_sweep_expression()


def test_boolean_full_sweep_input_is_not_compared_to_a_string_literal():
    """full_sweep은 type: boolean이라 inputs.full_sweep은 문자열이 아니라 불리언이다. GitHub Actions 식의
    loose equality는 타입이 다르면 숫자로 변환하므로(Boolean true -> 1, String 'true' -> NaN),
    ``inputs.full_sweep == 'true'``는 항상 false로 평가된다. 식은 불리언 입력을 문자열 리터럴과
    ``==``로 비교하지 않고 그대로 써야 한다.
    """
    inputs = _workflow()["on"]["workflow_dispatch"]["inputs"]
    assert inputs["full_sweep"]["type"] == "boolean"
    expression = _mfds_full_sweep_expression()
    assert "inputs.full_sweep" in expression
    assert expression.count("==") == 1
    assert expression.endswith("inputs.full_sweep")


def test_push_trigger_stays_incremental():
    """push로 도는 실행에서는 github.event.schedule이 빈 값이고 inputs.full_sweep도 없어 증분 경로로 떨어져야 한다."""
    assert _mfds_full_sweep_expression().startswith("github.event.schedule ==")


def test_workflow_dispatch_has_full_sweep_input():
    document = _workflow()
    inputs = document["on"]["workflow_dispatch"]["inputs"]
    assert "full_sweep" in inputs
    assert inputs["full_sweep"]["type"] == "boolean"
    assert inputs["full_sweep"]["default"] is False
    assert "law_changes_since" in inputs
    assert "mfds_changes_since" in inputs


def test_full_and_changes_since_are_mutually_exclusive_in_branch():
    """--full과 --changes-since를 함께 붙이면 drug_criteria.cli.fetch_mfds의 argparse가 거부한다. 워크플로도 그 조합을 만들면 안 된다."""
    fetch_mfds = _step("build", "Fetch MFDS permit data")["run"]
    assert 'if [ "$MFDS_FULL_SWEEP" = "true" ]; then' in fetch_mfds
    branch = fetch_mfds.split('if [ "$MFDS_FULL_SWEEP" = "true" ]; then', 1)[1].split("fi\n", 1)[0]
    full_branch = branch.split("elif", 1)[0]
    invocation_lines = [line for line in full_branch.splitlines() if "python -m drug_criteria.cli.fetch_mfds" in line]
    assert len(invocation_lines) == 1
    assert "--full" in invocation_lines[0]
    assert "--changes-since" not in invocation_lines[0]


def test_mfds_fetch_branches_execute_expected_argv(tmp_path):
    """run 블록을 뽑아 bash로 실제 실행하고, 각 트리거 조합의 최종 argv를 검증한다."""
    run_script = _step("build", "Fetch MFDS permit data")["run"]
    script = run_script.replace("timeout --kill-after=10s 89m python -m drug_criteria.cli.fetch_mfds", "echo drug_criteria.cli.fetch_mfds")
    settings = {**os.environ, "GITHUB_WORKSPACE": str(tmp_path), "RUNNER_TEMP": str(tmp_path),
                "GITHUB_OUTPUT": str(tmp_path / "output")}
    subprocess.run(["bash", "-e", "-c", _step("build", "Prepare isolated source collection")["run"]],
                   env=settings, check=True)
    (tmp_path / ".collection/mfds").mkdir()

    def run(full_sweep: str, changes_since: str = "") -> str:
        env = {
            **settings,
            "DATA_GO_KEY": "dummy-key",
            "MFDS_CHANGES_SINCE": changes_since,
            "MFDS_FULL_SWEEP": full_sweep,
            "MFDS_STAGE": "success",
        }
        result = subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True, env=env, check=True)
        return result.stdout.strip()

    weekday_cron_argv = run(full_sweep="false")
    assert weekday_cron_argv == "drug_criteria.cli.fetch_mfds"

    saturday_cron_argv = run(full_sweep="true")
    assert saturday_cron_argv == "drug_criteria.cli.fetch_mfds --full"

    dispatch_full_argv = run(full_sweep="true")
    assert dispatch_full_argv == "drug_criteria.cli.fetch_mfds --full"

    dispatch_incremental_argv = run(full_sweep="false")
    assert dispatch_incremental_argv == "drug_criteria.cli.fetch_mfds"

    push_argv = run(full_sweep="false")
    assert push_argv == "drug_criteria.cli.fetch_mfds"

    dispatch_with_changes_since_argv = run(full_sweep="false", changes_since="20260101")
    assert dispatch_with_changes_since_argv == "drug_criteria.cli.fetch_mfds --changes-since 20260101"


def test_timeout_budget_documented_for_full_sweep():
    """토요일 전량 실행(열거 ~8분 + 매칭 + 이력 백필)이 350분 예산 안에 들어온다는 근거가 있어야 한다."""
    document = _workflow()
    assert document["jobs"]["build"]["timeout-minutes"] == 350
    step = _step("build", "Fetch MFDS permit data")
    assert step["timeout-minutes"] == 90
    invocations = [line.strip() for line in step["run"].splitlines() if "python -m drug_criteria.cli.fetch_mfds" in line]
    assert len(invocations) == 3
    assert all(line.startswith("fetch_staged mfds timeout --kill-after=10s 89m ") for line in invocations)


def test_mfds_snapshot_is_built_on_full_listings_and_published_to_a_fixed_release():
    workflow = _workflow()
    build = {step.get("name"): step for step in workflow["jobs"]["build"]["steps"]}
    publish = {step.get("name"): step for step in workflow["jobs"]["publish-data"]["steps"]}
    assert "python -m drug_criteria.cli.build_mfds_db --output data/mfds.db --current-full-verified" in build["Build MFDS SQLite"]["run"]
    assert '--release-notes "$RUNNER_TEMP/mfds-release.md"' in build["Build MFDS SQLite"]["run"]
    condition = build["Build MFDS SQLite"]["if"]
    assert f"github.event.schedule == '{_schedule_crons(workflow)[1]}'" in condition
    assert "steps.fetch_mfds.outcome == 'success'" in condition
    assert "inputs.full_sweep" not in condition
    order = list(build)
    assert order.index("Build MFDS SQLite") < order.index("Audit collected data for leaked secrets")
    assert order.index("Audit collected data for leaked secrets") < order.index("Compress MFDS SQLite")
    assert build["Compress MFDS SQLite"]["if"] == "steps.build_mfds_db.outcome == 'success'"
    candidate = next(step["with"] for step in _steps("build")
                     if step.get("uses", "").startswith("actions/upload-artifact@"))
    assert "mv data/mfds.db.gz data/mfds.db.gz.sha256 " + candidate["path"] + "/" in build["Compress MFDS SQLite"]["run"]
    run = publish["Publish MFDS SQLite snapshot"]["run"]
    assert "gh release edit mfds-latest --notes-file candidate/mfds-release.md" in run
    assert "--latest=false" in run and "gh release upload mfds-latest" in run and "--clobber" in run


@pytest.mark.parametrize("artifact", ["data/cautions/cautions.jsonl", "data/mfds.db"])
def test_secret_audit_rejects_decoded_mfds_key_across_chunks(tmp_path, artifact, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    path = tmp_path / artifact
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded, decoded = "fake%2FMFDS%3D", "fake/MFDS="
    path.write_bytes(b"x" * (1024 * 1024 - 3) + decoded.encode())
    result = subprocess.run([sys.executable, str(AUDIT_SCRIPT)], cwd=tmp_path,
                            env={**os.environ, "DATA_GO_KEY": encoded, "LAW_OC": ""},
                            capture_output=True, text=True)
    assert result.returncode == 1
    assert artifact in result.stdout
    assert all(value not in result.stdout + result.stderr for value in (encoded, decoded))


@pytest.mark.parametrize("relative_path", [
    "data/raw/notice/001_notice.pdf",
    "data/raw/notice/999_unlisted.txt",
    "data/normalized/nested/extra.txt",
    "data/mfds/items/extra.txt",
    "data/collection.json",
    "data/criteria.db",
    "public/nested/page.html",
    "public/search-lookup.json",
])
def test_secret_audit_rejects_leaks_from_publication_paths(tmp_path, relative_path, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "data/mfds/items").mkdir(parents=True)
    content = tmp_path / relative_path
    content.parent.mkdir(parents=True, exist_ok=True)
    marker = "fixture-value/for-audit"
    content.write_text(marker, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(AUDIT_SCRIPT)],
        cwd=tmp_path, env={**os.environ, "LAW_OC": marker, "DATA_GO_KEY": ""},
        capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert relative_path in result.stdout
    assert marker not in result.stdout + result.stderr
    assert not (tmp_path / "candidate").exists()


@pytest.mark.parametrize("path_type", ["visible_directory", "hidden_directory", "hidden_directory_link"])
def test_secret_audit_matches_pages_archive_paths(tmp_path, path_type, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    marker = "fixture-pages-marker"
    pages = tmp_path / "public"
    leaked = path_type == "visible_directory"
    if leaked:
        (pages / "nested" / marker).mkdir(parents=True)
    else:
        hidden = pages / "nested" / ".hidden"
        if path_type == "hidden_directory_link":
            hidden.parent.mkdir(parents=True)
            target = tmp_path / "outside"
            target.mkdir()
            hidden.symlink_to(target, target_is_directory=True)
        else:
            hidden.mkdir(parents=True)
        (hidden / "page.html").write_text(marker, encoding="utf-8")
    (tmp_path / "data/criteria.db").touch()

    result = subprocess.run(
        [sys.executable, str(AUDIT_SCRIPT)],
        cwd=tmp_path, env={**os.environ, "LAW_OC": marker, "DATA_GO_KEY": ""},
        capture_output=True, text=True,
    )
    assert result.returncode == int(leaked)
    assert marker not in result.stdout + result.stderr
    assert (tmp_path / "candidate").exists() == (not leaked)


@pytest.mark.parametrize("link_type", ["directory", "file", "dangling", "root"])
def test_secret_audit_rejects_pages_symlinks(tmp_path, link_type, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "data/criteria.db").touch()
    marker = "fixture-pages-marker"
    target = tmp_path / "outside"
    target.mkdir()
    page = target / "page.html"
    page.write_text(marker, encoding="utf-8")
    pages = tmp_path / "public"
    if link_type == "root":
        pages.symlink_to(target, target_is_directory=True)
    else:
        nested = pages / "nested"
        nested.mkdir(parents=True)
        link_target = {"directory": target, "file": page, "dangling": target / "absent"}[link_type]
        (nested / "linked").symlink_to(link_target, target_is_directory=link_type == "directory")

    result = subprocess.run(
        [sys.executable, str(AUDIT_SCRIPT)],
        cwd=tmp_path, env={**os.environ, "LAW_OC": marker, "DATA_GO_KEY": ""},
        capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert "심볼릭 링크" in result.stderr
    assert marker not in result.stdout + result.stderr
    assert not (tmp_path / "candidate").exists()


@pytest.mark.parametrize("leaked", [True, False])
def test_secret_audit_checks_mfds_state_without_items(tmp_path, leaked, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    relative_path = Path("data/mfds/sync.json")
    state = tmp_path / relative_path
    state.parent.mkdir(parents=True)
    marker = "fixture-value/for-audit"
    state.write_text(json.dumps({"state": marker if leaked else "clean"}), encoding="utf-8")
    (tmp_path / "data" / "criteria.db").touch()

    result = subprocess.run(
        [sys.executable, str(AUDIT_SCRIPT)],
        cwd=tmp_path, env={**os.environ, "LAW_OC": marker, "DATA_GO_KEY": ""},
        capture_output=True, text=True,
    )
    candidate = tmp_path / "candidate"
    assert result.returncode == int(leaked)
    if leaked:
        assert str(relative_path) in result.stdout
        assert marker not in result.stdout + result.stderr
        assert not candidate.exists()
    else:
        assert set((candidate / "canonical-paths").read_bytes().decode().strip("\0").split("\0")) == set(benefit_candidate)
        assert not (candidate / "canonical" / relative_path).exists()


def test_secret_audit_and_publish_use_identical_canonical_paths(tmp_path, benefit_candidate):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path)

    git("init", "-q")
    (tmp_path / ".gitignore").write_text("data/raw/\ndata/raw_benefit/\n*.tmp\n", encoding="utf-8")
    canonical = {
        "data/raw/notice/001_[첨부] 안내.pdf",
        "data/raw/notice/999_unlisted.txt",
        "data/raw/notice/meta.json",
        "data/normalized/nested/extra.txt",
        "data/mfds/items/extra.txt",
        "data/versions.json",
        "data/collection.json",
        "data/qa_pending.json",
    }
    other = {"data/criteria.db", "data/raw/notice/notes.txt", "data/normalized/ignored.tmp",
             "data/raw_benefit/extra.pdf", "data/raw_hira/books/onc.pdf", "data/hira_portal/raw/popup.html"}
    for relative_path in canonical | other:
        path = tmp_path / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(os.fsencode(relative_path))
    expected = {**{path: os.fsencode(path) for path in canonical}, **benefit_candidate}

    qa_review = tmp_path / "qa-review.json"
    qa_review.write_text("[]", encoding="utf-8")
    env = {**os.environ, "LAW_OC": "", "DATA_GO_KEY": "", "QA_REVIEW_PATH": str(qa_review)}
    subprocess.run([sys.executable, str(AUDIT_SCRIPT)], cwd=tmp_path, env=env, check=True)
    candidate = tmp_path / "candidate"
    manifest = set(os.fsdecode((candidate / "canonical-paths").read_bytes()).rstrip("\0").split("\0"))
    assert manifest == set(expected)
    assert (candidate / "criteria.db").read_bytes() == b"data/criteria.db"
    assert (candidate / "qa-review.json").read_bytes() == qa_review.read_bytes()
    assert {str(path.relative_to(candidate / "canonical"))
            for path in (candidate / "canonical").rglob("*") if path.is_file()} == set(expected)

    for relative_path in expected:
        (tmp_path / relative_path).unlink()
    script = _promotion_script()
    subprocess.run(["bash", "-e", "-c", script.split("if git diff --cached --quiet", 1)[0]], cwd=tmp_path, check=True)
    staged = set(os.fsdecode(git("diff", "--cached", "--name-only", "-z")).rstrip("\0").split("\0"))
    assert staged == manifest
    for relative_path in staged:
        assert git("show", f":{relative_path}") == expected[relative_path]


def test_candidate_replaces_previous_hira_blobs_with_one_gzip(tmp_path, benefit_candidate):
    from hashlib import sha256
    import gzip

    from drug_criteria.contracts.hira_products import CATALOGUE_SCHEMA_VERSION, PROVENANCE_FILE, catalogue_blob

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path)

    git("init", "-q")
    payload = gzip.compress(b"[]", mtime=0)
    digest = sha256(payload).hexdigest()
    current = Path("data") / catalogue_blob(digest)
    old_paths = {str(Path("data") / catalogue_blob("1" * 64, compressed=False)),
                 str(Path("data") / catalogue_blob("2" * 64))}
    (tmp_path / current.parent).mkdir()
    for name in old_paths:
        (tmp_path / name).touch()
        git("add", "--", name)
    git("-c", "user.email=fixture@example.com", "-c", "user.name=Fixture", "commit", "-qm", "fixture")
    (tmp_path / current).write_bytes(payload)
    receipt = Path("data") / PROVENANCE_FILE
    (tmp_path / receipt).write_text(json.dumps({"schema_version": CATALOGUE_SCHEMA_VERSION, "sha256": digest}))
    (tmp_path / "data/criteria.db").touch()
    env = {**os.environ, "LAW_OC": "", "DATA_GO_KEY": "", "HIRA_DATA_GO_KEY": "", "QA_REVIEW_PATH": ""}
    subprocess.run([sys.executable, str(AUDIT_SCRIPT)], cwd=tmp_path, env=env, check=True)
    candidate = tmp_path / "candidate"
    split = lambda path: set((candidate / path).read_text().rstrip("\0").split("\0"))
    assert split("canonical-withdrawals") == old_paths
    assert {name for name in split("canonical-paths") if "hira_products" in name} == {str(receipt), str(current)}
    script = _promotion_script()
    subprocess.run(["bash", "-e", "-c", script.split("if git diff --cached --quiet", 1)[0]],
                   cwd=tmp_path, check=True)
    assert git("ls-files", "data/hira_products").decode().splitlines() == [str(current)]


def test_secret_audit_opens_each_file_once_for_all_key_forms(tmp_path, monkeypatch, benefit_candidate):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    monkeypatch.setenv("LAW_OC", "fixture credential/first")
    monkeypatch.setenv("DATA_GO_KEY", "fixture%2Fsecond")
    paths = [Path("data/raw/notice/meta.json"), Path("data/criteria.db"), Path("public/index.html")]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"benign fixture")
    opened = []
    original = Path.open

    def count_open(self, *args, **kwargs):
        if self in paths:
            opened.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", count_open)
    script = AUDIT_SCRIPT.read_text()
    exec(compile(script, str(WORKFLOW), "exec"), {})
    assert sorted(opened) == sorted(paths)


def test_secret_audit_does_not_print_a_leaked_filename(tmp_path, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    marker = "fixture-value-in-filename"
    attachment = tmp_path / "data" / "raw" / "notice" / f"001_{marker}.pdf"
    attachment.parent.mkdir(parents=True)
    attachment.touch()
    result = subprocess.run(
        [sys.executable, str(AUDIT_SCRIPT)],
        cwd=tmp_path, env={**os.environ, "LAW_OC": marker, "DATA_GO_KEY": ""},
        capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert marker not in result.stdout + result.stderr
    assert not (tmp_path / "candidate").exists()


def test_hira_cache_configuration_does_not_print_key(tmp_path):
    step = _step("build", "Check HIRA cache configuration")
    output = tmp_path / "outputs"

    def check(value):
        env = {**os.environ, "HIRA_CACHE_KEY": value, "GITHUB_OUTPUT": str(output)}
        return subprocess.run(["bash", "-ex", "-c", step["run"]], env=env, text=True,
                              capture_output=True, check=True)

    check("")
    assert not output.exists()
    result = check("synthetic-test-secret-value")
    assert "synthetic-test-secret-value" not in result.stdout + result.stderr
    assert output.read_text() == "enabled=true\n"


@pytest.mark.parametrize("failure", [None, "symlink", "traversal", "truncated"])
def test_hira_cache_restore_installs_only_a_complete_valid_tree(tmp_path, failure):
    runner = tmp_path / "runner"
    runner.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    gpg = bin_path / "gpg"
    gpg.write_text(
        '#!/bin/bash\n'
        'test -z "$HIRA_CACHE_KEY" || exit 91\n'
        'IFS= read -r key <&3\n'
        'test "$key" = "fixture-passphrase" || exit 92\n'
        'while [ "$1" != "--output" ]; do shift; done\n'
        'cp "$4" "$2"\n'
    )
    gpg.chmod(0o700)

    archive_path = runner / "hira-cache.tar.gz.gpg"
    payload = b"synthetic HIRA fixture"
    with tarfile.open(archive_path, "w:gz") as archive:
        path = tarfile.TarInfo("raw_hira/valid.bin")
        path.size = len(payload)
        archive.addfile(path, BytesIO(payload))
        if failure == "symlink":
            invalid = tarfile.TarInfo("raw_hira/invalid")
            invalid.type = tarfile.SYMTYPE
            invalid.linkname = "valid.bin"
            archive.addfile(invalid)
        elif failure == "traversal":
            archive.addfile(tarfile.TarInfo("raw_hira/../outside"))
    if failure == "truncated":
        archive_path.write_bytes(archive_path.read_bytes()[:-5])

    script = _step("build", "Open HIRA cache")["run"].replace(
        "python .github/scripts/restore_hira_cache.py", f'"{sys.executable}" "{WORKFLOW.parents[1] / "scripts/restore_hira_cache.py"}"',
    )
    env = {**os.environ, "PATH": f"{bin_path}{os.pathsep}{os.environ['PATH']}", "RUNNER_TEMP": str(runner),
           "HIRA_CACHE_KEY": "fixture-passphrase", "GITHUB_OUTPUT": str(tmp_path / "output")}
    result = subprocess.run(["bash", "-ex", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=True)
    assert "fixture-passphrase" not in result.stdout + result.stderr
    assert not list(data.glob(".hira-cache.*"))
    if failure:
        assert not list(data.iterdir())
        assert "원본을 다시 수집합니다" in result.stdout
    else:
        assert (data / "raw_hira/valid.bin").read_bytes() == payload


def test_mfds_checkpoint_is_saved_independently_of_candidate_gates():
    names = [step.get("name") for step in _steps("build")]
    steps = ("Restore MFDS collection checkpoint", "Apply verified MFDS checkpoint", "Fetch MFDS permit data",
             "Validate MFDS collection checkpoint", "Save verified MFDS checkpoint", SOURCE_GATE)
    assert [names.index(name) for name in steps] == sorted(names.index(name) for name in steps)
    validate = _step("build", steps[3])
    assert "steps.fetch_mfds.outcome == 'failure'" in validate["if"]
    assert validate["continue-on-error"] is True
    assert _step("build", steps[4])["continue-on-error"] is True


def test_mfds_checkpoint_carries_validated_progress_to_a_clean_runner(tmp_path, monkeypatch):
    from drug_criteria.sources.mfds.merge import merge_history, merge_item
    from drug_criteria.storage.mfds_state import MfdsState

    repo = WORKFLOW.parents[2]
    monkeypatch.setenv("PYTHONPATH", str(repo))
    monkeypatch.setenv("DATA_GO_KEY", "synthetic-private-key-value")
    base = tmp_path / "work"
    base.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=base)

    git("init", "-q")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "--allow-empty", "-qm", "base")
    data = base / "data"
    items = data / "mfds/items"
    observed = "2026-12-06T00:00:00Z"
    merge_item({"ITEM_SEQ": "42", "ITEM_NAME": "예시", "EE_DOC_DATA": "현재 효능"}, items, observed)
    merge_history("42", [], items, observed)
    state = MfdsState(items.parent / "sync.json", items.parent / "backfill.json")
    state.save_backfill("20261101", "20261201", "20261206")
    queue = {"EE": {"cursor": "42", "retry_after": {}}, "UD": {"cursor": "", "retry_after": {}}}
    state.save_history_queue(queue)
    checkpoint = tmp_path / "checkpoint.zip"
    script = WORKFLOW.parents[1] / "scripts/mfds_checkpoint.py"

    def run(mode):
        return subprocess.run([sys.executable, str(script), mode, str(checkpoint)], cwd=base, capture_output=True, text=True)

    assert run("save").returncode == 0
    shutil.rmtree(data)
    data.mkdir()
    assert run("restore").returncode == 0
    assert state.load_backfill("20261101")["next_date"] == "20261201"
    assert state.load_history_queue() == queue
    assert json.loads((items / "42.json").read_text())["history_fetched_at_verified"] is True

    with ZipFile(checkpoint, "a") as archive:
        archive.writestr("data/raw_hira/private.html", b"not permitted")
    shutil.rmtree(data)
    data.mkdir()
    result = run("restore")
    assert result.returncode == 0 and "검증 실패" in result.stdout
    assert not list(data.iterdir())

    merge_item({"ITEM_SEQ": "42", "EE_DOC_DATA": "synthetic-private-key-value"}, items, observed)
    result = run("save")
    assert result.returncode != 0
    assert "synthetic-private-key-value" not in result.stdout + result.stderr
    assert not checkpoint.exists()


def test_promotion_removes_only_reviewed_benefit_withdrawals(tmp_path, benefit_candidate, monkeypatch):
    from drug_criteria.sources.law import benefit

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LAW_OC", "")
    monkeypatch.setenv("DATA_GO_KEY", "")
    (tmp_path / "data/criteria.db").touch()
    raw = Path("data/raw_benefit")
    current = next(raw.glob("*/meta.json")).parent
    reviewed = current / "002_[철회] 별지.pdf"
    unreviewed = current / "003_보존.pdf"
    previous = {"행정규칙일련번호": "41", "행정규칙명": RULE_NAME, "발령번호": "2026-41",
                "발령일자": "20261201", "시행일자": "20261202"}
    withdrawn = version_dir(previous, raw)
    withdrawn.mkdir()
    (withdrawn / "meta.json").write_text(json.dumps({"version": previous}))
    (withdrawn / "001_철회.pdf").touch()
    reviewed.touch()
    unreviewed.touch()

    def git(*args):
        return subprocess.check_output(["git", *args])

    git("init", "-q")
    git("add", "-f", str(raw))
    git("-c", "user.email=fixture@example.com", "-c", "user.name=Fixture", "commit", "-qm", "fixture")
    monkeypatch.setattr(benefit, "REVIEWED_ATTACHMENT_WITHDRAWALS", {("42", reviewed.name)})
    monkeypatch.setattr(benefit, "REVIEWED_LINEAGE_REMOVALS", {"41": None})
    audit = AUDIT_SCRIPT.read_text().splitlines()
    exec(compile("\n".join(audit), "workflow_audit", "exec"), {})
    paths = Path("candidate/canonical-withdrawals").read_bytes().decode().strip("\0").split("\0")
    assert set(paths) == {str(reviewed), str(withdrawn / "meta.json"), str(withdrawn / "001_철회.pdf")}
    script = _promotion_script()
    subprocess.run(["bash", "-e", "-c", script.split("if git diff --cached --quiet", 1)[0]], check=True)
    assert not reviewed.exists()
    assert not withdrawn.exists()
    assert unreviewed.exists()
    assert (current / "001_별지.pdf").is_file()


def _decide_catch_up(tmp_path, schedule, last_success):
    script = re.search(r"python - <<'PY'\n(.*?)\n\s*PY", _step("gate", "Decide whether to run")["run"], re.S).group(1)
    script = "\n".join(line[10:] if line.startswith(" " * 10) else line for line in script.splitlines())
    (tmp_path / "data").mkdir(parents=True)
    (tmp_path / "data" / "collection.json").write_text(json.dumps({"last_success_date": last_success}), encoding="utf-8")
    output = tmp_path / "output"
    subprocess.run([sys.executable, "-c", script], cwd=tmp_path, check=True,
                   env={**os.environ, "SCHEDULE": schedule, "GITHUB_OUTPUT": str(output), "PYTHONPATH": str(WORKFLOW.parents[2])})
    return output.read_text(encoding="utf-8").strip()


def test_catch_up_collection_runs_only_when_today_has_no_successful_collection(tmp_path):
    from datetime import timedelta, timezone
    today = datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d")
    assert _workflow()["jobs"]["build"]["needs"] == "gate"
    assert _workflow()["jobs"]["build"]["if"] == "needs.gate.outputs.run == 'true'"
    assert _decide_catch_up(tmp_path / "done", "23 14 * * 1-6", today) == "run=false"
    assert _decide_catch_up(tmp_path / "missed", "23 14 * * 1-6", "20000101") == "run=true"
    assert _decide_catch_up(tmp_path / "regular", "23 12 * * 1-5", today) == "run=true"

def test_audit_checks_compressed_stage4b_payload(tmp_path, benefit_candidate, monkeypatch, capsys):
    import gzip

    from drug_criteria.contracts.stage4b import compact, digest
    from drug_criteria.storage.material_observation import promote

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    directory = tmp_path / "data" / "stage4b"
    pairs = [["B0000001", "품목"]]
    promote(directory, "20261211", pairs, [["material", 1, 1, 1, "B0000001", "B0000001", digest(compact(pairs))]])
    marker = "stage4b-fixture-secret"
    (directory / "sample.json.gz").write_bytes(gzip.compress(marker.encode()))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LAW_OC", marker)
    audit = AUDIT_SCRIPT.read_text().splitlines()
    with pytest.raises(SystemExit) as error:
        exec(compile("\n".join(audit), "workflow_audit", "exec"), {})
    assert error.value.code == 1
    output = capsys.readouterr().out
    assert "sample.json.gz" in output
    assert marker not in output


def test_stage4b_candidate_reuse_replacement_and_withdrawal(tmp_path, benefit_candidate, monkeypatch):
    from drug_criteria.contracts.stage4b import compact, digest
    from drug_criteria.storage.material_observation import CURRENT, promote

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data" / "criteria.db").write_bytes(b"fixture")
    monkeypatch.setenv("PREPARE_CANDIDATE", "true")
    monkeypatch.delenv("QA_REVIEW_PATH", raising=False)
    source = "\n".join(AUDIT_SCRIPT.read_text().splitlines())
    audit = compile(source, "workflow_audit", "exec")
    root = Path("data/stage4b")

    def edition(day, code):
        rows = [[code, "품목"]]
        return promote(root, day, rows, [["material", 1, 1, 1, code, code, digest(compact(rows))]])

    def paths(path):
        return set(Path(name) for name in path.read_text().split("\0") if name)

    first = edition("20261211", "B0000001")
    prior = {root / CURRENT, root / first["projection"]["name"], *root.glob("material-observation-*.json")}
    prior_listing = b"".join(os.fsencode(path) + b"\0" for path in sorted(prior))
    monkeypatch.setattr(subprocess, "check_output", lambda args: prior_listing if str(root) in args else b"")

    same = edition("20261212", "B0000001")
    exec(audit, {})
    candidate = Path("candidate")
    published = {path for path in paths(candidate / "canonical-paths") if path.is_relative_to(root)}
    assert same["projection"] == first["projection"]
    assert len(published) == 4 and prior <= published
    assert not paths(candidate / "canonical-withdrawals")
    candidate.rename("candidate-reuse")

    new = edition("20261213", "B0000002")
    exec(audit, {})
    published = {path for path in paths(candidate / "canonical-paths") if path.is_relative_to(root)}
    assert len(published) == 3 and root / new["projection"]["name"] in published
    assert paths(candidate / "canonical-withdrawals") == prior - {root / CURRENT}


@pytest.mark.parametrize("folder,name,credential_url", [
    ("eval", "probe.jsonl", False), (".github/scripts", "probe.cjs", True), ("tests/fixtures", "probe.txt", False),
])
def test_secret_audit_checks_eval_runner_and_fixture_credentials(tmp_path, monkeypatch, benefit_candidate,
                                                                folder, name, credential_url):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    monkeypatch.setenv("DATA_GO_KR_KEY", "test-audit-credential")
    file = Path(folder) / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("https://example.invalid/doc?service" + "Key=unlisted"
                    if credential_url else "test-audit-credential")
    script = AUDIT_SCRIPT.read_text()
    with pytest.raises(SystemExit) as failure:
        exec(compile(script, str(WORKFLOW), "exec"), {})
    assert failure.value.code == 1


def test_secret_audit_distinguishes_pinned_schema_regex_from_a_credential_url(tmp_path, monkeypatch, benefit_candidate):
    monkeypatch.setenv("PREPARE_CANDIDATE", "false")
    source = (WORKFLOW.parents[2] / "eval/queries_v1.schema.json").read_text()
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    schema = Path("eval/queries_v1.schema.json")
    schema.parent.mkdir()
    schema.write_text(source)
    script = AUDIT_SCRIPT.read_text()
    with pytest.raises(SystemExit) as clean:
        exec(compile(script, str(WORKFLOW), "exec"), {})
    assert clean.value.code == 0
    payload = json.loads(source)
    payload["description"] = "https://example.invalid/doc?service" + "Key=unlisted"
    schema.write_text(json.dumps(payload))
    with pytest.raises(SystemExit) as failure:
        exec(compile(script, str(WORKFLOW), "exec"), {})
    assert failure.value.code == 1


@pytest.mark.parametrize("failure", ["", "parse_benefit", "consolidate_benefit", "parse_hira_onc",
                                    "hira_onc_notices", "parse_hira_guideline"])
def test_series_normalization_waits_for_every_writer_and_fails_closed(tmp_path, failure):
    script = _step("build", "Normalize benefit and HIRA series")["run"]
    stub = """
    python() {
        name=${2##*.}
        echo "$name" >> calls
        test "$name" != "$FAIL"
    }
    """
    result = subprocess.run(["bash", "-e", "-c", stub + script], cwd=tmp_path, env={**os.environ, "FAIL": failure})
    assert (result.returncode == 0) == (not failure)
    calls = (tmp_path / "calls").read_text().splitlines()
    assert "parse_hira_guideline" in calls
    for first, second in [("parse_benefit", "consolidate_benefit"), ("parse_hira_onc", "hira_onc_notices")]:
        assert first in calls
        if failure == first:
            assert second not in calls
        else:
            assert calls.index(first) < calls.index(second)


def test_scheduled_data_promotes_against_the_actual_build_revision(tmp_path):
    jobs = _workflow()["jobs"]
    build = jobs["build"]
    revision = _step("build", "Record the checked out revision")
    assert build["steps"][1] == revision and revision["id"] == "revision"
    assert build["outputs"]["build_revision"] == "${{ steps.revision.outputs.sha }}"
    publish = jobs["publish-data"]["steps"]
    verify = _step("publish-data", "Verify data candidate base")
    assert publish[1] == verify
    assert publish[0]["with"]["ref"] == verify["env"]["BUILD_REVISION"] == "${{ needs.build.outputs.build_revision }}"
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    def commit():
        subprocess.run(["git", "-c", "user.email=test@example.com", "-c", "user.name=test",
                        "commit", "--allow-empty", "-qm", "data"], cwd=tmp_path, check=True)
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()

    trigger, built = commit(), commit()
    output = tmp_path / "outputs"
    subprocess.run(["bash", "-e", "-c", revision["run"]], cwd=tmp_path, check=True,
                   env={**os.environ, "GITHUB_OUTPUT": str(output), "GITHUB_SHA": trigger})
    assert output.read_text().strip() == f"sha={built}"
    for sha in (built, trigger, ""):
        result = subprocess.run(["bash", "-e", "-c", verify["run"]], cwd=tmp_path,
                                env={**os.environ, "BUILD_REVISION": sha})
        assert (result.returncode == 0) == (sha == built)
