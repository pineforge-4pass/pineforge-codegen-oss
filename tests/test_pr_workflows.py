"""Protect workflow concurrency, the trusted gate status and promotion authz."""
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path

import pytest


WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
CONCURRENCY_RULES = {
    "test.yml": ("test", "github.event_name == 'pull_request'"),
    "gate.yml": (
        "gate",
        "github.event_name == 'pull_request' || "
        "github.event_name == 'pull_request_target'",
    ),
}


def job_blocks(text):
    """Read the top-level jobs in the repository's block-style workflows."""
    body = text.split("\njobs:\n", 1)[1]
    matches = list(re.finditer(
        r"""^  ([\w-]+|'[^']+'|"[^"]+"):[ \t]*(?:#.*)?$""", body, re.M
    ))
    job_lines = re.findall(r"^  [^\s#][^\n]*$", body, re.M)
    assert matches and len(matches) == len(job_lines), (
        "workflow jobs must use the checked block format"
    )
    return {
        match[1].strip("'\""): body[
            match.end():matches[index + 1].start() if index + 1 < len(matches) else len(body)
        ]
        for index, match in enumerate(matches)
    }


def assert_no_pr_gate(text):
    trigger = re.search(r"""^(?:on|'on'|"on"):[^\n]*(?:\n(?:[ \t]+[^\n]*|))*""", text, re.M)
    assert trigger is not None, "workflow must declare its trigger"
    if not re.search(r"\bpull_request\b", trigger[0]):
        return
    for job_id, body in job_blocks(text).items():
        assert job_id != "gate", "pull_request must not publish the trusted gate check"
        name = re.search(r"^    name:[ \t]*([^\n]+)", body, re.M)
        if name:
            assert name[1].split("#", 1)[0].strip().strip("'\"") != "gate", (
                "pull_request must not publish the trusted gate check"
            )


def test_no_pull_request_workflow_can_claim_the_gate_context():
    for workflow in sorted((*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml"))):
        assert_no_pr_gate(workflow.read_text(encoding="utf-8"))


@pytest.mark.parametrize("trigger", [
    "on:\n  pull_request:\n    branches: [main]",
    "on: [push, pull_request]",
    "on: pull_request",
    "'on':\n  'pull_request': {}",
])
@pytest.mark.parametrize("job", [
    "  gate:\n    runs-on: ubuntu-24.04",
    "  'gate':\n    runs-on: ubuntu-24.04",
    '  "gate":\n    runs-on: ubuntu-24.04',
    "  tests:\n    name: gate\n    runs-on: ubuntu-24.04",
    "  tests:\n    name: 'gate'\n    runs-on: ubuntu-24.04",
    '  tests:\n    name: "gate" # reserved\n    runs-on: ubuntu-24.04',
])
def test_gate_context_guard_rejects_reserved_ids_and_names(trigger, job):
    with pytest.raises(AssertionError, match="trusted gate check"):
        assert_no_pr_gate(f"{trigger}\n\njobs:\n{job}\n")


def test_gate_context_guard_leaves_the_trusted_target_workflow():
    assert_no_pr_gate("on:\n  pull_request_target:\n\njobs:\n  gate:\n    runs-on: ubuntu-24.04\n")


def assert_pr_concurrency(workflow, prefix, cancel_when):
    assert (
        f"concurrency:\n  group: {prefix}-"
        "${{ github.event.pull_request.number || github.run_id }}\n"
        f"  cancel-in-progress: ${{{{ {cancel_when} }}}}\n"
    ) in workflow
    assert "cancel-in-progress: true" not in workflow
    assert "|| github.ref }}" not in workflow


def assert_test_workflow_has_canonical_trigger(workflow):
    trigger = re.search(
        r"""^(?:on|'on'|"on"):[^\n]*(?:\n(?:[ \t]+[^\n]*|))*""",
        workflow,
        re.M,
    )
    assert trigger is not None, "test workflow must declare its trigger"
    assert re.findall(r"^  ([\w-]+):", trigger[0], re.M) == [
        "push", "workflow_dispatch",
    ], "test workflow must not run on pull_request"


def test_test_workflow_has_no_pull_request_trigger():
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    assert_test_workflow_has_canonical_trigger(workflow)


def test_test_workflow_trigger_mutation_is_rejected():
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    original = "  workflow_dispatch:\n"
    assert workflow.count(original) == 1
    mutant = workflow.replace(original, "  pull_request:\n" + original, 1)
    assert mutant != workflow
    with pytest.raises(AssertionError, match="must not run on pull_request"):
        assert_test_workflow_has_canonical_trigger(mutant)


def assert_test_workflow_runner_routing(workflow):
    assert_test_workflow_has_canonical_trigger(workflow)
    runners = {
        name: [line for line in body.splitlines() if line.startswith("    runs-on:")]
        for name, body in job_blocks(workflow).items()
    }
    assert runners == {
        "authz": ["    runs-on: ubuntu-24.04"],
        "changes": ["    runs-on: ubuntu-24.04"],
        "workflow-lint": ["    runs-on: ubuntu-24.04"],
        "package-files": ["    runs-on: ubuntu-24.04"],
        "pytest": ["    runs-on: ubuntu-24.04"],
        "reference-engine": ["    runs-on: ubuntu-24.04"],
        "test-check": ["    runs-on: ubuntu-24.04"],
    }, "test.yml runner routing differs"


def test_test_workflow_routes_push_dispatch_jobs_to_hosted_runners():
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    assert_test_workflow_runner_routing(workflow)


@pytest.mark.parametrize("name,before,after", [
    ("workflow-lint", "ubuntu-24.04", "gke-8cpu-16gb-amd64"),
    ("package-files", "ubuntu-24.04", "gke-8cpu-16gb-amd64"),
    ("pytest", "ubuntu-24.04", "gke-8cpu-16gb-amd64"),
    ("authz", "ubuntu-24.04", "gke-8cpu-16gb-amd64"),
    ("changes", "ubuntu-24.04", "gke-8cpu-16gb-amd64"),
    ("test-check", "ubuntu-24.04", "gke-8cpu-16gb-amd64"),
    ("pytest", "ubuntu-24.04", "gke-4cpu-8gb-amd64"),
])
def test_test_workflow_runner_mutations_are_rejected(name, before, after):
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    assert_test_workflow_runner_routing(workflow)
    body = job_blocks(workflow)[name]
    original = f"    runs-on: {before}\n"
    assert body.count(original) == 1
    changed = body.replace(original, f"    runs-on: {after}\n", 1)
    mutant = workflow.replace(body, changed, 1)
    assert mutant != workflow
    with pytest.raises(AssertionError, match="test.yml runner routing differs"):
        assert_test_workflow_runner_routing(mutant)


def assert_test_jobs_keep_canonical_conditions(workflow):
    jobs = job_blocks(workflow)
    for name in ("changes", "package-files"):
        assert not re.search(r"^    if:", jobs[name], re.M), (
            f"{name}: canonical job must not have a job-level condition"
        )
    assert re.search(
        r"^    if: needs\.changes\.outputs\.code == 'true'$",
        jobs["pytest"],
        re.M,
    )
    assert re.search(r"^    if: \$\{\{ always\(\) \}\}$", jobs["test-check"], re.M), (
        "test-check: the aggregate must keep exactly `if: ${{ always() }}`")
    for name in ("changes", "package-files", "pytest", "test-check"):
        assert not re.search(
            r"^    if:.*github\.event_name\s*!=\s*'pull_request'",
            jobs[name],
            re.M,
        ), f"{name}: canonical job must not carry a pull_request guard"


def test_test_workflow_jobs_keep_canonical_conditions():
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    assert_test_jobs_keep_canonical_conditions(workflow)


@pytest.mark.parametrize("filename", CONCURRENCY_RULES)
def test_concurrency_cancels_only_pull_requests(filename):
    workflow = (WORKFLOWS / filename).read_text(encoding="utf-8")
    assert_pr_concurrency(workflow, *CONCURRENCY_RULES[filename])


@pytest.mark.parametrize("filename,bad_cancel", [
    ("gate.yml", "${{ github.event_name == 'pull_request' }}"),
    ("gate.yml", "true"),
    (
        "gate.yml",
        "${{ github.event_name == 'pull_request' || "
        "github.event_name == 'pull_request_target' || github.event_name == 'push' }}",
    ),
    ("test.yml", "true"),
    (
        "test.yml",
        "${{ github.event_name == 'pull_request' || github.event_name == 'push' }}",
    ),
])
def test_concurrency_guard_rejects_cancel_rule_mutations(filename, bad_cancel):
    workflow = (WORKFLOWS / filename).read_text(encoding="utf-8")
    prefix, cancel_when = CONCURRENCY_RULES[filename]
    original = f"  cancel-in-progress: ${{{{ {cancel_when} }}}}\n"
    assert original in workflow
    mutant = workflow.replace(original, f"  cancel-in-progress: {bad_cancel}\n", 1)
    with pytest.raises(AssertionError):
        assert_pr_concurrency(mutant, prefix, cancel_when)


@pytest.mark.parametrize("filename", CONCURRENCY_RULES)
@pytest.mark.parametrize("bad_group", [
    "${{ github.event.pull_request.number || github.ref }}",
    "${{ github.sha }}",
])
def test_concurrency_guard_rejects_shared_non_pr_groups(filename, bad_group):
    workflow = (WORKFLOWS / filename).read_text(encoding="utf-8")
    original = "${{ github.event.pull_request.number || github.run_id }}"
    assert original in workflow
    mutant = workflow.replace(original, bad_group, 1)
    with pytest.raises(AssertionError):
        assert_pr_concurrency(mutant, *CONCURRENCY_RULES[filename])


def workflow_run_scripts(workflow, job_id):
    """Extract the block-style run scripts from one shipped workflow job."""
    body = job_blocks(workflow)[job_id]
    return [
        textwrap.dedent(script)
        for script in re.findall(
            r"^        run: \|\n((?:          [^\n]*\n|\n)+)", body, re.M
        )
    ]


def authz_script(workflow):
    scripts = workflow_run_scripts(workflow, "authz")
    assert len(scripts) == 1, "test authz must have exactly one inline run script"
    return scripts[0]


def assert_package_file_checks(workflow):
    jobs = job_blocks(workflow)
    assert "package-files" in jobs, "test must have its canonical package-files light job"
    package = jobs["package-files"]
    assert re.search(r"^    needs: \[authz\]$", package, re.M)
    assert [line for line in package.splitlines() if line.startswith("    runs-on:")] == [
        "    runs-on: ubuntu-24.04",
    ]
    assert not re.search(r"^    if:", package, re.M), (
        "package-files must not carry a job-level pull_request guard"
    )
    step_lines = package.splitlines()
    step_starts = [
        index for index, line in enumerate(step_lines)
        if line.startswith("      - ")
    ]
    assert step_starts, "package-files must define steps"
    for index, start in enumerate(step_starts):
        end = step_starts[index + 1] if index + 1 < len(step_starts) else len(step_lines)
        step = "\n".join(step_lines[start:end])
        assert '        if: "${{ needs.authz.result == \'success\' }}"' in step
    assert "test -f LICENSE" in package
    assert "test -f README.md" in package
    assert re.search(
        r"^        run: python -m pytest -q tests/test_license_entity\.py$", package, re.M,
    ), "package-files must execute the entity test"
    assert "needs: [authz, changes, workflow-lint, package-files, pytest]" in jobs["test-check"]


def test_test_workflow_runs_package_file_and_entity_checks_on_every_diff():
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    assert_package_file_checks(workflow)


def test_package_file_checks_reject_echoed_entity_test():
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    original = "        run: python -m pytest -q tests/test_license_entity.py\n"
    assert workflow.count(original) == 1, "mutation must find the entity test command exactly once"
    mutant = workflow.replace(original, "        run: echo tests/test_license_entity.py\n", 1)
    assert mutant != workflow
    with pytest.raises(AssertionError, match="package-files must execute the entity test"):
        assert_package_file_checks(mutant)


def test_pytest_checks_out_the_pull_request_head():
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    pytest_job = job_blocks(workflow)["pytest"]
    assert 'ref: "${{ github.event.pull_request.head.sha || github.sha }}"' in pytest_job
    assert "ref: ${{ github.sha }}" not in pytest_job


def workflow_step_fields(step):
    """Read fields on the step itself, excluding nested action inputs and comments."""
    from tests.test_gke_pr_admission import yaml_records

    return {key: value for depth, key, value in yaml_records(step) if depth in {6, 8}}


def pytest_evidence_steps(workflow):
    from tests.test_gke_pr_admission import step_blocks

    steps = step_blocks(job_blocks(workflow)["pytest"])
    suites = [step for step in steps if workflow_step_fields(step).get("name") in {
        "Run test suite", "Run the test suite",
    }]
    assert len(suites) == 1, "pytest evidence: one suite step is required"
    uploads = [step for step in steps if workflow_step_fields(step).get("uses", "").startswith(
        "actions/upload-artifact@"
    )]
    return steps, suites[0], uploads


def assert_hosted_pytest_evidence(workflow):
    from tests.test_gke_pr_admission import mapping_at, runs, step_mapping

    steps, suite, uploads = pytest_evidence_steps(workflow)
    commands = runs(suite)
    assert len(commands) == 1, "pytest evidence: one pytest invocation is required"
    arguments = shlex.split(commands[0], comments=True)
    assert arguments[:3] == ["python", "-m", "pytest"], (
        "pytest evidence: suite must invoke pytest"
    )
    assert "-rs" in arguments, "pytest evidence: per-test skip reasons require -rs"
    destinations = [argument.partition("=")[2] for argument in arguments
                    if argument.startswith("--junitxml=")]
    assert len(destinations) == 1 and re.fullmatch(
        r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*\.xml", destinations[0]
    ), "pytest evidence: pytest must write one real JUnit XML path"
    assert arguments[:6] == ["python", "-m", "pytest", "-q", "-n", "auto"] and sorted(
        arguments[6:]
    ) == sorted(["-rs", "--junitxml=" + destinations[0]]), (
        "pytest evidence: report flags must belong to the direct pytest invocation"
    )
    assert len(uploads) == 1, "pytest evidence: one JUnit upload is required"
    upload = uploads[0]
    fields = workflow_step_fields(upload)
    assert re.fullmatch(r"actions/upload-artifact@[0-9a-f]{40}", fields["uses"]), (
        "pytest evidence: upload action must use a commit pin"
    )
    assert steps.index(upload) > steps.index(suite), "pytest evidence: upload must follow pytest"
    assert fields.get("if") in {"always()", "${{ always() }}"}, (
        "pytest evidence: upload must run even when pytest fails"
    )
    inputs = step_mapping(upload, "with")
    assert inputs.get("path") == destinations[0], (
        "pytest evidence: upload path must equal pytest's JUnit XML path"
    )
    assert inputs.get("if-no-files-found") == "error", (
        "pytest evidence: missing XML must be an explicit error"
    )
    name = inputs.get("name", "")
    python_axis = r"\$\{\{\s*matrix\.python-version\s*\}\}"
    shard_axis = r"\$\{\{\s*matrix\.shard\s*\}\}"
    attempt_axis = r"\$\{\{\s*github\.run_attempt\s*\}\}"
    assert re.search(python_axis, name), "pytest evidence: artifact name must include Python version"
    assert re.search(shard_axis, name), "pytest evidence: artifact name must include shard"
    assert re.search(attempt_axis, name), "pytest evidence: artifact name must include run attempt"
    matrix = mapping_at(job_blocks(workflow)["pytest"], "matrix", 6)
    names = [
        re.sub(
            attempt_axis, str(attempt),
            re.sub(shard_axis, str(shard), re.sub(python_axis, version, name)),
        )
        for attempt in (1, 2)
        for version in json.loads(matrix["python-version"])
        for shard in json.loads(matrix["shard"])
    ]
    assert names and all("${{" not in name for name in names) and len(names) == len(set(names)), (
        "pytest evidence: artifact names must be unique across the actual matrix and run attempts"
    )


@pytest.mark.parametrize("filename", ["gke-pr.yml", "test.yml"])
def test_hosted_pytest_retains_its_actual_junit_and_skip_reasons(filename):
    from tests.test_gke_pr_admission import step_blocks

    workflow = (WORKFLOWS / filename).read_text(encoding="utf-8")
    assert_hosted_pytest_evidence(workflow)
    # Keep the existing release-json upload and reuse its actual action pin.
    pr_workflow = (WORKFLOWS / "gke-pr.yml").read_text(encoding="utf-8")
    diagnostics = [
        workflow_step_fields(step)["uses"]
        for step in step_blocks(job_blocks(pr_workflow)["differential"])
        if workflow_step_fields(step).get("name") == "Retain differential diagnostics"
    ]
    assert len(diagnostics) == 1
    assert workflow_step_fields(pytest_evidence_steps(workflow)[2][0])["uses"] == diagnostics[0]


@pytest.mark.parametrize("filename", ["gke-pr.yml", "test.yml"])
def test_pytest_evidence_rejects_the_real_parent_workflow(filename):
    parent = subprocess.run(
        ["git", "show", "ecbbfe392f993e8ce6d4cf12067f44b1b95dcf51:.github/workflows/" + filename],
        cwd=WORKFLOWS.parent.parent, capture_output=True, text=True,
    )
    assert parent.returncode == 0, parent.stdout + parent.stderr
    with pytest.raises(AssertionError, match="per-test skip reasons"):
        assert_hosted_pytest_evidence(parent.stdout)


@pytest.mark.parametrize("filename", ["gke-pr.yml", "test.yml"])
@pytest.mark.parametrize("omission", [
    "skip-reasons", "junit-option", "empty-junit-path", "upload", "upload-pin",
    "failure-condition", "success-only", "missing-file-policy", "ignored-missing-file",
    "upload-path", "wrong-upload-path", "artifact-name", "python-version", "shard",
    "run-attempt", "fixed-run-attempt", "run-attempt-in-comment",
    "upload-before-pytest", "flags-in-comment", "echoed-pytest", "echoed-flags",
])
def test_pytest_evidence_omissions_are_rejected(filename, omission):
    from tests.test_gke_pr_admission import replace_once, runs, step_mapping

    workflow = (WORKFLOWS / filename).read_text(encoding="utf-8")
    assert_hosted_pytest_evidence(workflow)
    _, suite, uploads = pytest_evidence_steps(workflow)
    upload = uploads[0]
    command = runs(suite)[0]
    fields = workflow_step_fields(upload)
    inputs = step_mapping(upload, "with")
    junit_option = next(token for token in shlex.split(command) if token.startswith("--junitxml="))
    changes = {
        "skip-reasons": (suite, " -rs", "", "per-test skip reasons"),
        "junit-option": (suite, " " + junit_option, "", "real JUnit XML path"),
        "empty-junit-path": (suite, junit_option, "--junitxml=", "real JUnit XML path"),
        "upload": (upload, upload, "", "one JUnit upload"),
        "upload-pin": (upload, fields["uses"], "actions/upload-artifact@v7", "commit pin"),
        "failure-condition": (upload, "        if: " + fields["if"] + "\n", "",
                              "even when pytest fails"),
        "success-only": (upload, fields["if"], "success()", "even when pytest fails"),
        "missing-file-policy": (upload, "          if-no-files-found: error\n", "",
                                "missing XML"),
        "ignored-missing-file": (upload, "if-no-files-found: error", "if-no-files-found: ignore",
                                 "missing XML"),
        "upload-path": (upload, "          path: " + inputs["path"] + "\n", "", "upload path"),
        "wrong-upload-path": (upload, "path: " + inputs["path"], "path: other-results.xml",
                              "upload path"),
        "artifact-name": (upload, "          name: " + inputs["name"] + "\n", "",
                          "include Python version"),
        "python-version": (upload, "${{ matrix.python-version }}", "3.11", "include Python version"),
        "shard": (upload, "${{ matrix.shard }}", "1", "include shard"),
        "run-attempt": (upload, "-${{ github.run_attempt }}", "", "include run attempt"),
        "fixed-run-attempt": (upload, "${{ github.run_attempt }}", "1", "include run attempt"),
        "run-attempt-in-comment": (upload, "-${{ github.run_attempt }}",
                                   " # ${{ github.run_attempt }}", "include run attempt"),
        "upload-before-pytest": (suite, suite, upload + suite, "upload must follow pytest"),
        "flags-in-comment": (suite, command, "python -m pytest -q -n auto # -rs " + junit_option,
                             "per-test skip reasons"),
        "echoed-pytest": (suite, command, "echo " + command, "suite must invoke pytest"),
        "echoed-flags": (suite, command, "python -m pytest -q -n auto; echo -rs " + junit_option,
                         "direct pytest invocation"),
    }
    step, before, after, reason = changes[omission]
    changed = replace_once(step, before, after)
    mutant = replace_once(workflow, step, changed)
    if omission == "upload-before-pytest":
        # Remove the original upload, leaving exactly one before the suite.
        assert mutant.count(upload) == 2
        position = mutant.rfind(upload)
        mutant = mutant[:position] + mutant[position + len(upload):]
    assert mutant != workflow
    with pytest.raises(AssertionError, match=reason):
        assert_hosted_pytest_evidence(mutant)


@pytest.mark.parametrize("filename", ["gke-pr.yml", "test.yml"])
@pytest.mark.parametrize("omission,reason", [
    ("skip-reasons", "per-test skip reasons"),
    ("junit-option", "real JUnit XML path"),
    ("upload", "one JUnit upload"),
    ("run-attempt", "include run attempt"),
])
def test_pytest_evidence_cannot_come_from_an_unrelated_step(filename, omission, reason):
    from tests.test_gke_pr_admission import replace_once, runs

    workflow = (WORKFLOWS / filename).read_text(encoding="utf-8")
    assert_hosted_pytest_evidence(workflow)
    _, suite, uploads = pytest_evidence_steps(workflow)
    if omission == "upload":
        mutant = replace_once(workflow, uploads[0], "")
    elif omission == "run-attempt":
        mutant = replace_once(
            workflow, uploads[0], replace_once(uploads[0], "-${{ github.run_attempt }}", ""),
        )
    else:
        command = runs(suite)[0]
        option = "-rs" if omission == "skip-reasons" else next(
            token for token in shlex.split(command) if token.startswith("--junitxml=")
        )
        mutant = replace_once(workflow, suite, replace_once(suite, " " + option, ""))
    mutant += (
        "\n  unrelated:\n    runs-on: ubuntu-24.04\n    steps:\n"
        "      - name: Evidence mentioned elsewhere\n"
        "        run: echo 'python -m pytest -rs --junitxml=pytest-results.xml'\n"
        + uploads[0]
    )
    with pytest.raises(AssertionError, match=reason):
        assert_hosted_pytest_evidence(mutant)


# What each assertion of assert_pytest_jobs_are_cut_the_same_way says when it fails.
# The controls below compare against these, so that every control is held to the one
# assertion that it targets and not to another one that happens to fail as well.
PYTEST_CUT_MESSAGES = {
    "matrix": "the matrix of the two pytest jobs differs",
    "env": "the env of the two pytest jobs differs",
    "runs": "the run lines of the two pytest jobs differ",
    "commands": (
        "the run lines of the two pytest jobs are not the install line "
        "and python -m pytest -q -n auto -rs --junitxml=pytest-results.xml"
    ),
    "axis": "the matrix of the two pytest jobs has no shard key with the list 1 to PYTEST_SHARDS",
    "variable": (
        "the env of the two pytest jobs has no PF_TEST_SHARD "
        "of the matrix shard over PYTEST_SHARDS"
    ),
}


def assert_pytest_jobs_are_cut_the_same_way(pr_workflow, push_workflow):
    """The pytest job of the pull request workflow and that of the push and dispatch workflow.

    The admission rules read the pull request workflow only. This is the check that the
    push and dispatch workflow runs the same parts, with the same environment and the
    same commands, so that neither of them can silently run less than the whole suite.
    """
    from tests.test_gke_pr_admission import PYTEST_SHARDS, mapping_at, runs

    pr_job = job_blocks(pr_workflow)["pytest"]
    push_job = job_blocks(push_workflow)["pytest"]
    matrix = mapping_at(pr_job, "matrix", 6)
    assert matrix == mapping_at(push_job, "matrix", 6), PYTEST_CUT_MESSAGES["matrix"]
    env = mapping_at(pr_job, "env", 4)
    assert env == mapping_at(push_job, "env", 4), PYTEST_CUT_MESSAGES["env"]
    commands = runs(pr_job)
    assert commands == runs(push_job), PYTEST_CUT_MESSAGES["runs"]
    assert commands == [
        'python -m pip install -e ".[dev]"',
        "python -m pytest -q -n auto -rs --junitxml=pytest-results.xml",
    ], PYTEST_CUT_MESSAGES["commands"]
    # Both expected texts come from the constant that the admission rule uses, written
    # the way that rule reads them.
    axis = "[" + ", ".join(str(part) for part in range(1, PYTEST_SHARDS + 1)) + "]"
    assert matrix.get("shard") == axis, PYTEST_CUT_MESSAGES["axis"]
    variable = '"${{ matrix.shard }}/' + str(PYTEST_SHARDS) + '"'
    assert env.get("PF_TEST_SHARD") == variable, PYTEST_CUT_MESSAGES["variable"]


def assert_cut_refused(pr_workflow, push_workflow, reason, label):
    """The check must refuse these two texts with the message of the assertion named by reason."""
    try:
        assert_pytest_jobs_are_cut_the_same_way(pr_workflow, push_workflow)
    except AssertionError as error:
        refusal = str(error).splitlines()[0]
        assert refusal == PYTEST_CUT_MESSAGES[reason], (
            f"{label}: refused with {refusal!r}, not with the {reason} message"
        )
    else:
        pytest.fail(f"{label}: the check accepted the changed workflows")


def real_workflows_in_shape(shape):
    """The texts of the real pull request and push workflows, each put in one shape.

    The shape is one of the two helpers of the admission tests, which work on the
    real text whichever shape it has.
    """
    return [
        shape((WORKFLOWS / name).read_text(encoding="utf-8"))
        for name in ("gke-pr.yml", "test.yml")
    ]


def shard_axis_line(count):
    return "        shard: [" + ", ".join(str(part) for part in range(1, count + 1)) + "]\n"


def shard_variable_line(divisor):
    return '      PF_TEST_SHARD: "${{ matrix.shard }}/' + str(divisor) + '"\n'


def test_both_real_workflows_are_cut_into_four_parts():
    assert_pytest_jobs_are_cut_the_same_way(
        (WORKFLOWS / "gke-pr.yml").read_text(encoding="utf-8"),
        (WORKFLOWS / "test.yml").read_text(encoding="utf-8"),
    )


def test_cut_check_holds_for_the_four_part_texts_and_refuses_a_change_to_one_of_them():
    from tests.test_gke_pr_admission import PYTEST_SHARDS, four_part_workflow, replace_once

    texts = real_workflows_in_shape(four_part_workflow)
    assert_pytest_jobs_are_cut_the_same_way(*texts)
    pr_workflow, push_workflow = texts
    reference_job = job_blocks(push_workflow)["reference-engine"]
    changed_reference = replace_once(reference_job, "pytest -q -n auto -ra", "pytest -q -n 2 -ra")
    assert_pytest_jobs_are_cut_the_same_way(
        pr_workflow, replace_once(push_workflow, reference_job, changed_reference)
    )
    for label, before, after, reason in [
        (f"the list 1 to {PYTEST_SHARDS - 1}", shard_axis_line(PYTEST_SHARDS),
         shard_axis_line(PYTEST_SHARDS - 1), "matrix"),
        (f"the list 1 to {PYTEST_SHARDS + 1}", shard_axis_line(PYTEST_SHARDS),
         shard_axis_line(PYTEST_SHARDS + 1), "matrix"),
        (f"the divisor {PYTEST_SHARDS + 1}", shard_variable_line(PYTEST_SHARDS),
         shard_variable_line(PYTEST_SHARDS + 1), "env"),
        ("the PF_TEST_SHARD line removed", shard_variable_line(PYTEST_SHARDS), "", "env"),
        ("the shard line removed", shard_axis_line(PYTEST_SHARDS), "", "matrix"),
        ("pytest workers changed to 2", "pytest -q -n auto -rs", "pytest -q -n 2 -rs", "runs"),
        ("one Python version removed", '["3.11", "3.12", "3.13", "3.14"]',
         '["3.11", "3.12", "3.13"]', "matrix"),
        ("one more env entry", shard_variable_line(PYTEST_SHARDS),
         shard_variable_line(PYTEST_SHARDS) + '      PF_EXTRA_ENTRY: "1"\n', "env"),
    ]:
        for position, name in enumerate(("gke-pr.yml", "test.yml")):
            changed = list(texts)
            changed[position] = replace_once(changed[position], before, after)
            assert_cut_refused(*changed, reason, f"{label} in {name}")


def test_cut_check_refuses_two_equal_texts_that_are_not_cut_as_expected():
    from tests.test_gke_pr_admission import (
        PYTEST_SHARDS, four_part_workflow, one_part_workflow, replace_once,
    )

    # Both workflows as they are today, in one part: no shard entry and no variable.
    assert_cut_refused(*real_workflows_in_shape(one_part_workflow), "axis",
                       "both workflows in one part")
    four_part = real_workflows_in_shape(four_part_workflow)
    # The same change in both texts keeps them equal, so only the assertions on the
    # expected content can refuse them.
    for label, before, after, reason in [
        (f"the list 1 to {PYTEST_SHARDS - 1}", shard_axis_line(PYTEST_SHARDS),
         shard_axis_line(PYTEST_SHARDS - 1), "axis"),
        (f"the list 1 to {PYTEST_SHARDS + 1}", shard_axis_line(PYTEST_SHARDS),
         shard_axis_line(PYTEST_SHARDS + 1), "axis"),
        ("the shard line removed", shard_axis_line(PYTEST_SHARDS), "", "axis"),
        (f"the divisor {PYTEST_SHARDS + 1}", shard_variable_line(PYTEST_SHARDS),
         shard_variable_line(PYTEST_SHARDS + 1), "variable"),
        ("the PF_TEST_SHARD line removed", shard_variable_line(PYTEST_SHARDS), "", "variable"),
        ("pytest workers changed to 2", "pytest -q -n auto -rs", "pytest -q -n 2 -rs", "commands"),
    ]:
        changed = [replace_once(text, before, after) for text in four_part]
        assert_cut_refused(*changed, reason, f"{label} in both workflows")
    # The install line stands in more than one job, so it is changed inside the pytest
    # job alone. Changed in both workflows alike, the two jobs stay equal, and only the
    # assertion on the commands themselves can refuse them.
    install = 'python -m pip install -e ".[dev]"'
    changed = []
    for text in four_part:
        body = job_blocks(text)["pytest"]
        without_extras = replace_once(body, install, "python -m pip install -e .")
        changed.append(replace_once(text, body, without_extras))
    assert_cut_refused(*changed, "commands", "the install line changed in both workflows")


@dataclass(frozen=True)
class AuthzCase:
    name: str
    env: dict[str, str]
    expected_exit: int
    refusal: str = ""
    lookup_target: str = ""
    permission: str = "none"
    lookup_exit: int = 0


AUTHZ_CASES = [
    AuthzCase("push", {"EVENT": "push"}, 0),
    AuthzCase(
        "trusted-pull-request",
        {"EVENT": "pull_request", "ASSOCIATION": "OWNER"},
        0,
    ),
    AuthzCase(
        "foreign-pull-request",
        {"EVENT": "pull_request", "HEAD_REPO": "outsider/pineforge-codegen-oss"},
        1,
        "pull request from another repository (outsider/pineforge-codegen-oss)",
    ),
    AuthzCase(
        "fork-flag",
        {"EVENT": "pull_request", "HEAD_IS_FORK": "true"},
        1,
        "pull request from a fork",
    ),
    AuthzCase(
        "contributor-write",
        {"EVENT": "pull_request", "ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "writer"},
        0,
        lookup_target="author",
        permission="write",
    ),
    AuthzCase(
        "contributor-read",
        {"EVENT": "pull_request", "ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "reader"},
        1,
        "author reader (CONTRIBUTOR) has permission 'read', not write, and is not an allowlisted bot",
        lookup_target="author",
        permission="read",
    ),
    AuthzCase(
        "allowlisted-pull-request-bot",
        {
            "EVENT": "pull_request",
            "ASSOCIATION": "NONE",
            "PR_AUTHOR": "dependabot[bot]",
        },
        0,
    ),
    AuthzCase(
        "workflow-run-app-bot",
        {
            "EVENT": "workflow_run",
            "WR_HEAD_REPO": "pineforge-4pass/pineforge-codegen-oss",
            "WR_ACTOR": "pineforge-app[bot]",
        },
        0,
    ),
    AuthzCase(
        "workflow-run-foreign-head",
        {
            "EVENT": "workflow_run",
            "WR_HEAD_REPO": "outsider/pineforge-codegen-oss",
        },
        1,
        "workflow_run head repository does not match this repository",
    ),
    AuthzCase(
        "workflow-run-unlisted-bot",
        {
            "EVENT": "workflow_run",
            "WR_HEAD_REPO": "pineforge-4pass/pineforge-codegen-oss",
            "WR_ACTOR": "other[bot]",
        },
        1,
        "workflow_run bot is not on the canon allowlist",
    ),
    AuthzCase(
        "workflow-run-writer",
        {
            "EVENT": "workflow_run",
            "WR_HEAD_REPO": "pineforge-4pass/pineforge-codegen-oss",
            "WR_ACTOR": "writer",
        },
        0,
        lookup_target="workflow",
        permission="write",
    ),
    AuthzCase(
        "unknown-event",
        {"EVENT": "unexpected"},
        1,
        "event unexpected does not run CI (pull_request_target and other events are not allowed)",
    ),
]


def assert_authz_case(workflow, case, tmp_path):
    script = authz_script(workflow)
    bash = shutil.which("bash")
    if bash is None:
        pytest.fail("NOT RUN: test authz decision table requires bash on the test runner")
    gh = tmp_path / "gh"
    gh.write_text(
        f"#!{bash}\n"
        'printf "%s\\n" "$*" >> "$GH_CALLS"\n'
        '[ "$#" -eq 4 ] && [ "$1" = api ] && '
        '[ "$3" = --jq ] && [ "$4" = .permission ] || exit 97\n'
        'printf "%s\\n" "$GH_PERMISSION"\n'
        'exit "$GH_LOOKUP_EXIT"\n',
        encoding="utf-8",
    )
    gh.chmod(0o700)
    summary_path = tmp_path / "summary"
    calls_path = tmp_path / "gh-calls"
    env = {
        "EVENT": "pull_request",
        "REPO": "pineforge-4pass/pineforge-codegen-oss",
        "HEAD_REPO": "pineforge-4pass/pineforge-codegen-oss",
        "HEAD_IS_FORK": "false",
        "ASSOCIATION": "MEMBER",
        "PR_AUTHOR": "member",
        "WR_HEAD_REPO": "pineforge-4pass/pineforge-codegen-oss",
        "WR_ACTOR": "writer",
        "GH_TOKEN": "",
        "ALLOWED_BOTS": "dependabot[bot] pineforge-app[bot]",
        **case.env,
        "PATH": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(summary_path),
        "GH_CALLS": str(calls_path),
        "GH_PERMISSION": case.permission,
        "GH_LOOKUP_EXIT": str(case.lookup_exit),
    }
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == case.expected_exit, (
        f"{case.name}: expected exit {case.expected_exit}, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert result.stderr == "", f"{case.name}: unexpected shell error: {result.stderr}"
    summary = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    calls = calls_path.read_text(encoding="utf-8").splitlines() if calls_path.exists() else []
    if case.expected_exit:
        assert result.stdout == f"::error title=authz::{case.refusal}\n", case.name
        assert summary == f"authz: REFUSED: {case.refusal}\n", case.name
    else:
        author = f" by {env['PR_AUTHOR']}" if env["PR_AUTHOR"] else ""
        assert result.stdout == "", case.name
        assert summary == f"authz: allowed ({env['EVENT']}{author})\n", case.name
    if case.lookup_target:
        actor = env["PR_AUTHOR"] if case.lookup_target == "author" else env["WR_ACTOR"]
        expected_calls = [
            f"api repos/{env['REPO']}/collaborators/{actor}/permission --jq .permission"
        ]
    else:
        expected_calls = []
    assert calls == expected_calls, f"{case.name}: unexpected permission lookups: {calls}"


@pytest.mark.parametrize("case", AUTHZ_CASES, ids=[case.name for case in AUTHZ_CASES])
def test_test_authz_executes_workflow_decision_table(case, tmp_path):
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    assert_authz_case(workflow, case, tmp_path)


def test_test_authz_rejects_noop_fail_mutation(tmp_path):
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    original = (
        '          fail() { echo "::error title=authz::$1"; '
        'echo "authz: REFUSED: $1" >> "$GITHUB_STEP_SUMMARY"; exit 1; }\n'
    )
    assert workflow.count(original) == 1, "mutation must find test authz's fail function exactly once"
    mutant = workflow.replace(original, "          fail() { :; }\n", 1)
    assert mutant != workflow
    case = next(case for case in AUTHZ_CASES if case.name == "foreign-pull-request")
    with pytest.raises(AssertionError, match=case.name):
        assert_authz_case(mutant, case, tmp_path)


def aggregate_gate_script(workflow):
    scripts = workflow_run_scripts(workflow, "test-check")
    assert len(scripts) == 3, "test-check must have refusal, classifier and aggregate scripts"
    return scripts[-1]


def assert_aggregate_rejects(
    workflow, pytest_result, tmp_path, *, package_result="success", docs_only="false",
):
    bash = shutil.which("bash")
    if bash is None:
        pytest.fail("NOT RUN: aggregate decision control requires bash on the test runner")
    script = aggregate_gate_script(workflow)
    aggregate = job_blocks(workflow)["test-check"]
    dependencies = re.findall(r"^    needs: \[([\w, -]+)\]$", aggregate, re.M)
    assert len(dependencies) == 1, "test-check must declare one inline dependency list"
    job_results = {"pytest": pytest_result, "package-files": package_result}
    needs = {
        name: {"result": job_results.get(name, "success")}
        for name in (item.strip() for item in dependencies[0].split(","))
    }
    heavy_values = re.findall(r'^          HEAVY_JOBS: ("[^\n]+")$', aggregate, re.M)
    assert len(heavy_values) == 1, "test-check must declare one double-quoted heavy-job list"
    # Decode the shipped YAML's JSON-compatible quoting; the real gate
    # parses the enclosed JSON list itself.
    heavy_jobs = json.loads(heavy_values[0])
    python3 = shutil.which("python3")
    if python3 is None:
        pytest.fail("NOT RUN: aggregate decision control requires python3 on the test runner")
    env = {
        "PATH": str(Path(python3).parent),
        "RUNNER_TEMP": str(tmp_path),
        "NEEDS": json.dumps(needs),
        "HEAVY_JOBS": heavy_jobs,
        "DOCS_ONLY": docs_only,
        "WORKFLOWS_ONLY": "false",
    }
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, (
        f"aggregate must refuse pytest={pytest_result}, package-files={package_result}, "
        f"docs_only={docs_only}; got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert result.stdout == "::error::a needed job did not succeed or was skipped without PR diff proof\n"
    assert result.stderr == ""


def test_test_check_rejects_failed_pytest(tmp_path):
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    assert_aggregate_rejects(workflow, "failure", tmp_path)


@pytest.mark.parametrize("package_result", ["failure", "skipped"])
def test_test_check_rejects_unsuccessful_package_files_on_docs_only_diff(package_result, tmp_path):
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    assert_aggregate_rejects(
        workflow, "skipped", tmp_path, package_result=package_result, docs_only="true",
    )
    original = "    needs: [authz, changes, workflow-lint, package-files, pytest]\n"
    replacement = "    needs: [authz, changes, workflow-lint, pytest]\n"
    assert workflow.count(original) == 1, "mutation must find the aggregate dependency list exactly once"
    mutant = workflow.replace(original, replacement, 1)
    assert mutant != workflow
    with pytest.raises(
        AssertionError,
        match=f"aggregate must refuse.*package-files={package_result}, docs_only=true; got 0",
    ):
        assert_aggregate_rejects(
            mutant, "skipped", tmp_path, package_result=package_result, docs_only="true",
        )


def test_test_check_rejects_package_files_added_to_heavy_jobs(tmp_path):
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    original = '          HEAVY_JOBS: "[\\"pytest\\"]"\n'
    replacement = '          HEAVY_JOBS: "[\\"package-files\\",\\"pytest\\"]"\n'
    assert workflow.count(original) == 1, "mutation must find the aggregate heavy-job list exactly once"
    mutant = workflow.replace(original, replacement, 1)
    assert mutant != workflow
    with pytest.raises(
        AssertionError,
        match="aggregate must refuse.*package-files=skipped, docs_only=true; got 0",
    ):
        assert_aggregate_rejects(
            mutant, "skipped", tmp_path, package_result="skipped", docs_only="true",
        )


def test_test_check_rejects_aggregate_script_replaced_by_exit_zero(tmp_path):
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    script = aggregate_gate_script(workflow)
    original = textwrap.indent(script, " " * 10, lambda _: True)
    source = job_blocks(workflow)["test-check"].rsplit("        run: |\n", 1)[1]
    assert original == source, "aggregate script must preserve the workflow's whitespace"
    assert workflow.count(original) == 1, "mutation must find the aggregate script exactly once"
    mutant = workflow.replace(original, "          exit 0\n", 1)
    assert mutant != workflow
    with pytest.raises(AssertionError, match="aggregate must refuse.*; got 0"):
        assert_aggregate_rejects(mutant, "failure", tmp_path)


# Independent copy of the canonical template's resolver/authz job.
# Never derive this pin from the workflow under test.
PROMOTE_GUARD = r'''  promote-guard:
    name: promote-guard
    runs-on: ubuntu-24.04
    # Resolution reads pull request records and the pushed commit's file list:
    # a private repo needs both grants for them. No secrets or OIDC here.
    permissions:
      contents: read
      pull-requests: read
    outputs:
      ok: ${{ steps.authorize.outputs.ok }}
      merge_sha: ${{ steps.pr.outputs.merge_sha }}
      head_sha: ${{ steps.pr.outputs.head_sha }}
      pr_number: ${{ steps.pr.outputs.pr_number }}
      pr_url: ${{ steps.pr.outputs.pr_url }}
      merged_at: ${{ steps.pr.outputs.merged_at }}
    steps:
      - name: Resolve the merged PR
        id: pr
        env:
          GH_TOKEN: ${{ github.token }}
          EVENT_NAME: ${{ github.event_name }}
          REPO: ${{ github.repository }}
          REF: ${{ github.ref }}
          SHA: ${{ github.sha }}
          INPUT_MERGE_SHA: ${{ github.event.inputs.merge_commit }}
          INPUT_HEAD_SHA: ${{ github.event.inputs.head_sha }}
          INPUT_PR_NUMBER: ${{ github.event.inputs.pr_number }}
          INPUT_PR_URL: ${{ github.event.inputs.pr_url }}
          INPUT_MERGED_AT: ${{ github.event.inputs.merged_at }}
          # The push event's actor, never the commit's author or committer.
          PUSH_ACTOR: ${{ github.actor }}
          # The commit main pointed at before this push.
          BEFORE: ${{ github.event.before }}
        run: |
          set -euo pipefail
          fail() { echo "::error title=authz::$1"; echo "authz: REFUSED: $1" >> "$GITHUB_STEP_SUMMARY"; exit 1; }
          [ "$REF" = refs/heads/main ] || fail "baseline promotion requires refs/heads/main"
          case "$EVENT_NAME" in
            workflow_dispatch)
              [[ "$INPUT_MERGE_SHA" =~ ^[0-9a-f]{40}$ ]] ||
                fail "merge_commit must be exactly 40 lowercase hexadecimal characters"
              [[ "$INPUT_HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] ||
                fail "head_sha must be exactly 40 lowercase hexadecimal characters"
              [[ "$INPUT_PR_NUMBER" =~ ^[1-9][0-9]*$ ]] ||
                fail "pr_number must be a positive decimal integer"
              expected_pr_url="https://github.com/$REPO/pull/$INPUT_PR_NUMBER"
              [ "$INPUT_PR_URL" = "$expected_pr_url" ] ||
                fail "pr_url must equal $expected_pr_url"
              [[ "$INPUT_MERGED_AT" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] ||
                fail "merged_at must be an ISO-8601 UTC timestamp in YYYY-MM-DDTHH:MM:SSZ form"
              if ! dispatch_pr=$(gh api "repos/$REPO/pulls/$INPUT_PR_NUMBER"); then
                fail "pr_number API lookup failed"
              fi
              [[ -n "${dispatch_pr//[[:space:]]/}" ]] ||
                fail "pr_number API lookup returned an empty response"
              if ! python3 - "$INPUT_PR_NUMBER" 3<<<"$dispatch_pr" <<'PY'
          import json
          import sys

          def reject_constant(value):
              raise ValueError(f"invalid JSON constant: {value}")

          try:
              with open(3, encoding="utf-8") as stream:
                  pr = json.load(stream, parse_constant=reject_constant)
          except (OSError, RecursionError, ValueError):
              raise SystemExit(1)
          number = pr.get("number") if isinstance(pr, dict) else None
          if not (type(number) is int and number == int(sys.argv[1])):
              raise SystemExit(1)
          PY
              then
                fail "pr_number does not match the PR API response"
              fi
              if ! python3 - 3<<<"$dispatch_pr" <<'PY'
          import json

          def reject_constant(value):
              raise ValueError(f"invalid JSON constant: {value}")

          try:
              with open(3, encoding="utf-8") as stream:
                  pr = json.load(stream, parse_constant=reject_constant)
          except (OSError, RecursionError, ValueError):
              raise SystemExit(1)
          if not (isinstance(pr, dict) and pr.get("merged") is True):
              raise SystemExit(1)
          PY
              then
                fail "pr_number API record is not merged"
              fi
              if ! python3 - "$INPUT_MERGE_SHA" 3<<<"$dispatch_pr" <<'PY'
          import json
          import sys

          def reject_constant(value):
              raise ValueError(f"invalid JSON constant: {value}")

          try:
              with open(3, encoding="utf-8") as stream:
                  pr = json.load(stream, parse_constant=reject_constant)
          except (OSError, RecursionError, ValueError):
              raise SystemExit(1)
          if not (isinstance(pr, dict) and pr.get("merge_commit_sha") == sys.argv[1]):
              raise SystemExit(1)
          PY
              then
                fail "merge_commit does not match the PR merge_commit_sha"
              fi
              if ! python3 - "$INPUT_HEAD_SHA" 3<<<"$dispatch_pr" <<'PY'
          import json
          import sys

          def reject_constant(value):
              raise ValueError(f"invalid JSON constant: {value}")

          try:
              with open(3, encoding="utf-8") as stream:
                  pr = json.load(stream, parse_constant=reject_constant)
          except (OSError, RecursionError, ValueError):
              raise SystemExit(1)
          if not (
              isinstance(pr, dict)
              and isinstance(pr.get("head"), dict)
              and pr["head"].get("sha") == sys.argv[1]
          ):
              raise SystemExit(1)
          PY
              then
                fail "head_sha does not match the PR head.sha"
              fi
              if ! python3 - 3<<<"$dispatch_pr" <<'PY'
          import json

          def reject_constant(value):
              raise ValueError(f"invalid JSON constant: {value}")

          try:
              with open(3, encoding="utf-8") as stream:
                  pr = json.load(stream, parse_constant=reject_constant)
          except (OSError, RecursionError, ValueError):
              raise SystemExit(1)
          if not (
              isinstance(pr, dict)
              and isinstance(pr.get("base"), dict)
              and pr["base"].get("ref") == "main"
          ):
              raise SystemExit(1)
          PY
              then
                fail "pr_number API record does not use base main"
              fi
              if ! python3 - "$INPUT_MERGED_AT" 3<<<"$dispatch_pr" <<'PY'
          import json
          import sys

          def reject_constant(value):
              raise ValueError(f"invalid JSON constant: {value}")

          try:
              with open(3, encoding="utf-8") as stream:
                  pr = json.load(stream, parse_constant=reject_constant)
          except (OSError, RecursionError, ValueError):
              raise SystemExit(1)
          if not (isinstance(pr, dict) and pr.get("merged_at") == sys.argv[1]):
              raise SystemExit(1)
          PY
              then
                fail "merged_at does not match the PR merged_at"
              fi
              if ! dispatch_pulls=$(gh api --paginate --slurp \
                "repos/$REPO/commits/$INPUT_MERGE_SHA/pulls?per_page=100"); then
                fail "merge_commit API lookup failed"
              fi
              [[ -n "${dispatch_pulls//[[:space:]]/}" ]] ||
                fail "merge_commit API lookup returned an empty response"
              if ! python3 - "$INPUT_PR_NUMBER" 3<<<"$dispatch_pulls" <<'PY'
          import json
          import sys

          def reject_constant(value):
              raise ValueError(f"invalid JSON constant: {value}")

          try:
              with open(3, encoding="utf-8") as stream:
                  pages = json.load(stream, parse_constant=reject_constant)
          except (OSError, RecursionError, ValueError):
              raise SystemExit(1)
          pulls = (
              [pr for page in pages for pr in page]
              if isinstance(pages, list) and all(isinstance(page, list) for page in pages)
              else []
          )
          if not (
              isinstance(pages, list)
              and all(isinstance(page, list) for page in pages)
              and len(pulls) == 1
              and isinstance(pulls[0], dict)
              and type(pulls[0].get("number")) is int
              and pulls[0].get("number") == int(sys.argv[1])
          ):
              raise SystemExit(1)
          PY
              then
                fail "merge_commit must list exactly pull request $INPUT_PR_NUMBER"
              fi
              printf '%s\n' "merge_sha=$INPUT_MERGE_SHA" "head_sha=$INPUT_HEAD_SHA" \
                "pr_number=$INPUT_PR_NUMBER" "pr_url=$INPUT_PR_URL" \
                "merged_at=$INPUT_MERGED_AT" "ok=true" >> "$GITHUB_OUTPUT"
              exit 0 ;;
            push) ;;
            *) fail "event $EVENT_NAME does not run baseline promotion (only push and workflow_dispatch are allowed)" ;;
          esac
          # Only an empty association result may be eventually consistent.
          for attempt in 1 2 3; do
            # Search every page: a second match must defer, never pick a PR.
            pulls=$(gh api --paginate --slurp \
              "repos/$REPO/commits/$SHA/pulls?per_page=100")
            lookup_status=0
            python3 - 3<<<"$pulls" <<'PY' || lookup_status=$?
          import json
          import os
          import re
          import subprocess

          def skip(reason):
              print(f"::notice::{reason}; skipping")
              with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                  output.write("ok=false\n")

          def fail(reason):
              print(f"::error title=authz::{reason}")
              with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                  summary.write(f"authz: REFUSED: {reason}\n")
              raise SystemExit(1)

          def reject_constant(value):
              raise ValueError(f"invalid JSON constant: {value}")

          def field(obj, *keys):
              for key in keys:
                  obj = obj.get(key) if isinstance(obj, dict) else None
              if (not isinstance(obj, str) or not obj.strip()
                      or any(ord(char) < 32 for char in obj)):
                  fail("empty or unreadable PR field: " + ".".join(keys))
              return obj

          sha = os.environ["SHA"]
          if not re.fullmatch(r"[0-9a-f]{40}", sha):
              fail("empty or unreadable pushed SHA")
          try:
              pages = json.loads(open(3, encoding="utf-8").read(), parse_constant=reject_constant)
          except (ValueError, RecursionError):
              skip("invalid merged PR response JSON")
              raise SystemExit(0)
          if (not isinstance(pages, list)
                  or any(not isinstance(page, list) for page in pages)
                  or any(not isinstance(pr, dict) for page in pages for pr in page)):
              skip("invalid merged PR response page array")
              raise SystemExit(0)
          # An answer with no page at all is an anomaly, never an empty result:
          # it fails the run at once, with no retry and no release exemption.
          if not pages:
              fail("merged PR response has no page")
          matches = [pr for page in pages for pr in page
                     if pr.get("state") == "closed"
                     and pr.get("merged_at") is not None
                     and pr.get("merge_commit_sha") == sha
                     and isinstance(pr.get("base"), dict)
                     and pr["base"].get("ref") == "main"]
          if not matches and not any(pages):
              # A valid empty result alone permits another lookup: one or
              # more pages, every one of them an empty list.
              raise SystemExit(3)
          if len(matches) != 1:
              skip(f"found {len(matches)} merged PRs with merge commit {sha} and base main")
              raise SystemExit(0)
          selected = matches[0]
          number = selected.get("number")
          if type(number) is not int or number <= 0:
              fail("empty or unreadable PR number")
          # The association endpoint returns a summary PR without merged_by.
          # Read that selected PR's full API response, binding it to the same
          # merge, base and head before using any identity or merge metadata.
          try:
              response = subprocess.run(
                  ["gh", "api", f"repos/{os.environ['REPO']}/pulls/{number}"],
                  check=True, capture_output=True, text=True)
              pr = json.loads(response.stdout, parse_constant=reject_constant)
          except (subprocess.CalledProcessError, OSError, ValueError, RecursionError):
              fail("unreadable resolved PR response")
          if (not isinstance(pr, dict) or type(pr.get("number")) is not int
                  or pr.get("number") != number
                  or pr.get("state") != "closed" or pr.get("merged") is not True
                  or pr.get("merge_commit_sha") != sha
                  or field(pr, "base", "ref") != "main"
                  or field(pr, "head", "sha") != field(selected, "head", "sha")
                  or field(pr, "merged_at") != field(selected, "merged_at")):
              fail("resolved PR no longer matches the pushed merge")
          head_sha = field(pr, "head", "sha")
          if not re.fullmatch(r"[0-9a-f]{40}", head_sha):
              fail("empty or unreadable PR head SHA")
          head = pr.get("head")
          repo = head.get("repo") if isinstance(head, dict) else None
          fork = repo.get("fork") if isinstance(repo, dict) else None
          if type(fork) is not bool:
              fail("empty or unreadable PR field: head.repo.fork")
          values = {
              "merge_sha": sha,
              "head_sha": head_sha,
              "pr_number": number,
              "pr_url": field(pr, "html_url"),
              "merged_at": field(pr, "merged_at"),
              "head_repo": field(pr, "head", "repo", "full_name"),
              "head_is_fork": str(fork).lower(),
              "association": field(pr, "author_association"),
              "pr_author": field(pr, "user", "login"),
              "merged_by": field(pr, "merged_by", "login"),
              "ok": "true",
          }
          with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
              for key, value in values.items():
                  output.write(f"{key}={value}\n")
          PY
            if [ "$lookup_status" -eq 0 ]; then
              exit 0
            fi
            [ "$lookup_status" -eq 3 ] || exit "$lookup_status"
            if [ "$attempt" -lt 3 ]; then
              echo "::notice::No merged PR found for $SHA (attempt $attempt/3); retrying in 20 seconds"
              sleep 20
            fi
          done
          # A release commit has no pull request: release.yml pushes it with the
          # release App's token, one commit per push. Only that push actor,
          # pushing one commit whose every changed path is in
          # RELEASE_COMMIT_PATHS, skips here; anything else is refused below.
          RELEASE_PUSH_ACTOR='pineforge-app[bot]'
          release_status=1
          if [ "$PUSH_ACTOR" = "$RELEASE_PUSH_ACTOR" ]; then
            # Every page of the pushed commit's file list; a failed read refuses.
            if commit=$(gh api --paginate --slurp "repos/$REPO/commits/$SHA?per_page=100"); then
              release_status=0
              python3 - 3<<<"$commit" <<'RELEASE_PY' || release_status=$?
          import json
          import os
          import re

          # The only paths the engine's release commit changes: its release.yml
          # commits the first two, and a root-level CHANGELOG* is the third.
          ENGINE_RELEASE_PATHS = re.compile(
              r"VERSION|docker/run_failure_codes_diff\.json|CHANGELOG[^/]*")
          # The only path the code generator's release commit changes: its
          # release.yml commits VERSION alone.
          CODEGEN_RELEASE_PATHS = re.compile(r"VERSION")
          # One set per repository, never the union of the two. The axis rule is
          # the "Determine repo axis" step's: a repository name containing
          # `codegen` is the codegen axis, any other is the engine axis.
          RELEASE_COMMIT_PATHS = (
              CODEGEN_RELEASE_PATHS if "codegen" in os.environ["REPO"]
              else ENGINE_RELEASE_PATHS)
          # The commit API lists at most 3000 file records: a list that long may
          # be cut. The limit counts records, never the path names they carry.
          FILE_LIST_LIMIT = 3000

          def reject_constant(value):
              raise ValueError(f"invalid JSON constant: {value}")

          # A release is one commit, so its first parent is the commit main
          # held before the push. A push event without that commit refuses.
          before = os.environ.get("BEFORE", "")
          if not re.fullmatch(r"[0-9a-f]{40}", before):
              raise SystemExit(1)
          try:
              with open(3, encoding="utf-8") as stream:
                  pages = json.load(stream, parse_constant=reject_constant)
          except (OSError, ValueError, RecursionError):
              raise SystemExit(1)
          if not isinstance(pages, list) or not pages:
              raise SystemExit(1)
          records = 0
          paths = []
          for page in pages:
              files = page.get("files") if isinstance(page, dict) else None
              if not isinstance(files, list) or page.get("sha") != os.environ["SHA"]:
                  raise SystemExit(1)
              # An absent or unreadable first parent refuses, as does any
              # parent other than the commit before the push: more than one
              # commit was pushed, and only the last one is listed here.
              parents = page.get("parents")
              first = parents[0] if isinstance(parents, list) and parents else None
              parent = first.get("sha") if isinstance(first, dict) else None
              if not isinstance(parent, str) or parent != before:
                  raise SystemExit(1)
              records += len(files)
              for changed in files:
                  if not isinstance(changed, dict):
                      raise SystemExit(1)
                  paths.append(changed.get("filename"))
                  if changed.get("status") == "renamed" or "previous_filename" in changed:
                      # A rename also changes the path it leaves. A renamed
                      # record that does not name that path refuses the read.
                      previous = changed.get("previous_filename")
                      if not isinstance(previous, str):
                          raise SystemExit(1)
                      paths.append(previous)
          if (not paths or records >= FILE_LIST_LIMIT
                  or not all(isinstance(path, str) and RELEASE_COMMIT_PATHS.fullmatch(path)
                             for path in paths)):
              raise SystemExit(1)
          RELEASE_PY
            fi
          fi
          if [ "$release_status" -eq 0 ]; then
            echo "ok=false" >> "$GITHUB_OUTPUT"
            echo "release commit: baseline is recorded by the release_tag route, not post-merge promote"
            exit 0
          fi
          echo "ok=false" >> "$GITHUB_OUTPUT"
          echo "::error title=baseline-promotion::DEFERRED_NOT_FOUND: no merged PR found for $SHA after 3 attempts; baseline unchanged"
          echo "baseline promotion: DEFERRED_NOT_FOUND: no merged PR found for $SHA after 3 attempts; baseline unchanged" >> "$GITHUB_STEP_SUMMARY"
          exit 1

      - name: Only our own merged pull requests and dispatches promote the baseline
        id: authorize
        if: steps.pr.outputs.ok == 'true'
        env:
          EVENT: ${{ github.event_name }}
          REPO: ${{ github.repository }}
          HEAD_REPO: ${{ steps.pr.outputs.head_repo }}
          HEAD_IS_FORK: ${{ steps.pr.outputs.head_is_fork }}
          ASSOCIATION: ${{ steps.pr.outputs.association }}
          PR_AUTHOR: ${{ steps.pr.outputs.pr_author }}
          MERGED_BY: ${{ steps.pr.outputs.merged_by }}
          GH_TOKEN: ${{ github.token }}   # read-only use: permission lookups for the PR author and merger
          # Bot logins whose same-repository pull requests count as ours: dependabot[bot] (CI-DEPBOT A)
          # and the org's own GitHub App bot logins by name (space-separated), nothing else.
          ALLOWED_BOTS: "dependabot[bot] pineforge-app[bot]"
        run: |
          set -euo pipefail
          fail() { echo "::error title=authz::$1"; echo "authz: REFUSED: $1" >> "$GITHUB_STEP_SUMMARY"; exit 1; }
          case "$EVENT" in
            workflow_dispatch)
              # Only someone with write access to this repository (or our App's token) can cause these
              # events; none of them runs pull-request code.
              ;;
            push)
              [ -n "$REPO" ] || fail "repository is empty"
              [ "$HEAD_REPO" = "$REPO" ] || fail "pull request from another repository (${HEAD_REPO:-unknown})"
              [ "$HEAD_IS_FORK" = "false" ] || fail "pull request from a fork"
              [ -n "$ASSOCIATION" ] || fail "pull request author association is empty"
              [ -n "$PR_AUTHOR" ] || fail "pull request author is empty"
              case "$ASSOCIATION" in
                OWNER|MEMBER|COLLABORATOR) ;;
                *)
                  case " $ALLOWED_BOTS " in
                    *" $PR_AUTHOR "*) ;;
                    *)
                      # A member whose org membership is private shows as CONTRIBUTOR: ask GitHub for the
                      # author's permission on this repository; anything but admin/maintain/write (or a
                      # failed call) refuses.
                      perm=$(gh api "repos/$REPO/collaborators/$PR_AUTHOR/permission" --jq .permission 2>/dev/null || echo none)
                      case "$perm" in admin|maintain|write) ;; *) fail "author ${PR_AUTHOR:-unknown} (${ASSOCIATION:-NONE}) has permission '$perm', not write, and is not an allowlisted bot" ;; esac ;;
                  esac ;;
              esac
              [ -n "$MERGED_BY" ] || fail "push merger is empty"
              case " $ALLOWED_BOTS " in
                *" $MERGED_BY "*) ;;
                *)
                  # No author_association exists for the merger: ask GitHub for the merger's permission on
                  # this repository; anything but admin/maintain/write (or a failed call) refuses.
                  perm=$(gh api "repos/$REPO/collaborators/$MERGED_BY/permission" --jq .permission 2>/dev/null || echo none)
                  case "$perm" in admin|maintain|write) ;; *) fail "push merger ${MERGED_BY:-unknown} has permission '$perm', not write" ;; esac ;;
              esac ;;
            *) fail "event $EVENT does not run baseline promotion (only push and workflow_dispatch are allowed)" ;;
          esac
          echo "authz: allowed ($EVENT${PR_AUTHOR:+ by $PR_AUTHOR})" >> "$GITHUB_STEP_SUMMARY"
          echo "ok=true" >> "$GITHUB_OUTPUT"

'''


def assert_promotion_lock(workflow):
    """The promote job alone holds the lock; the workflow and the guard hold none.

    A lock on the workflow queues a run before its guard has validated it, so
    an invalid dispatch could take the place of a waiting merge.
    """
    assert not re.search(
        r"""^(?:concurrency|'concurrency'|"concurrency")[ \t]*:""", workflow, re.M
    ), "promotion must not hold a workflow-level lock"
    jobs = job_blocks(workflow)
    assert tuple(jobs) == ("promote-guard", "promote"), "promotion must start with its guard"
    assert not re.search(r"^[ \t]*concurrency[ \t]*:", jobs["promote-guard"], re.M), (
        "promotion guard must not hold the lock"
    )
    assert re.findall(r"^    concurrency:\n((?:      [^\n]*\n)+)", jobs["promote"], re.M) == [
        "      group: promote-baseline\n      cancel-in-progress: false\n",
    ], "the promote job must run one at a time and never cancel a run in progress"


def assert_guard_permissions(guard):
    """The guard reads pull request records and the pushed commit's file list, no more."""
    assert re.findall(r"^    permissions:\n((?:      [^\n]*\n)+)", guard, re.M) == [
        "      contents: read\n      pull-requests: read\n",
    ], "promotion guard must hold exactly contents: read and pull-requests: read"


def assert_promotion_guard(workflow):
    assert not re.search(
        r"""^(?:defaults|env|'defaults'|'env'|"defaults"|"env")[ \t]*:[ \t]*""",
        workflow,
        re.M,
    ), "promotion must not define workflow-level defaults or env"
    # Nothing sits between the triggers and the permissions: the lock is the
    # promote job's, so a run queues only after its guard has validated it.
    assert_promotion_lock(workflow)
    trigger = workflow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert re.findall(r"^  ([a-z_]+):", trigger, re.M) == [
        "push", "workflow_dispatch",
    ], "promotion accepts only push to main and manual dispatch"
    assert "  push:\n    branches: [main]\n" in trigger
    # The trigger block alone is searched: the gate step names this event as
    # the text it compares the reporting run's event with.
    assert "pull_request_target" not in trigger
    assert "github.event.pull_request" not in workflow, "promotion must use resolved PR metadata"
    permissions = workflow.split("\npermissions:\n", 1)[1].split("\njobs:\n", 1)[0]
    assert re.findall(r"^  ([a-z-]+): ([a-z]+)$", permissions, re.M) == [
        ("contents", "read"), ("pull-requests", "read"), ("statuses", "read"),
        ("checks", "read"), ("actions", "read"), ("id-token", "write"),
    ], "promotion must keep the engine permission policy, plus the run read of the gate identity check"
    jobs = job_blocks(workflow)
    assert tuple(jobs) == ("promote-guard", "promote"), "promotion must start with its guard"
    guard = jobs["promote-guard"]
    assert "secrets." not in guard, "promotion guard must not receive secrets"
    assert "checkout" not in guard.lower(), "promotion guard must not check out code"
    assert "id-token" not in guard, "promotion guard must not request an OIDC token"
    assert_guard_permissions(guard)
    guard_block = re.search(
        r"^  promote-guard:[^\n]*\n.*?(?=^  promote:)", workflow, re.M | re.S
    )
    assert guard_block is not None and guard_block[0] == PROMOTE_GUARD, (
        "promotion guard differs from pinned policy"
    )
    promote = jobs["promote"]
    assert promote.startswith(
        "\n    needs: [promote-guard]\n"
        "    if: ${{ needs.promote-guard.result == 'success' && needs.promote-guard.outputs.ok == 'true' }}\n"
        "    runs-on: ubuntu-24.04\n"
        "    environment: release-bot\n"
        "    # One promotion at a time, and a run in progress is never cancelled. The\n"
        "    # lock is on this job, so a run queues only after promote-guard passed it.\n"
        "    concurrency:\n"
        "      group: promote-baseline\n"
        "      cancel-in-progress: false\n"
        "    steps:\n"
    ), "credential job must depend on the guard without a status-function bypass"
    for key in ("needs", "if", "runs-on", "concurrency", "steps"):
        assert len(re.findall(rf"^    {key}:", promote, re.M)) == 1, (
            f"credential job must not override {key}"
        )
    for field, count in (
        ("merge_sha", 2), ("head_sha", 3), ("pr_number", 3),
        ("pr_url", 1), ("merged_at", 1),
    ):
        key = {"merge_sha": "MERGE_SHA", "head_sha": "HEAD_SHA"}.get(field, field.upper())
        assert promote.count(
            f"          {key}: ${{{{ needs.promote-guard.outputs.{field} }}}}\n"
        ) == count, f"promotion must bind {field} to the resolved PR"
    assert "          BASE_REF: main\n" in promote
    assert (
        "      # The pushed main commit (or the dispatch ref), never the PR.\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
        "        with:\n"
        "          fetch-depth: 0\n\n"
    ) in promote, "promotion checkout must keep the trusted main ref"


def test_promote_baseline_requires_trusted_head_author_and_merger():
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert_promotion_guard(workflow)


def test_promotion_guard_rejects_inline_job_mapping():
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    inline_job = (
        '  bypass: {runs-on: ubuntu-latest, steps: [{run: "true", env: '
        '{APP_KEY: "${{ secrets.PINEFORGE_APP_PRIVATE_KEY }}"}}]}\n'
    )
    jobs_marker = "\njobs:\n"
    assert workflow.count(jobs_marker) == 1
    mutant = workflow.replace(jobs_marker, jobs_marker + inline_job, 1)
    assert mutant != workflow
    with pytest.raises(AssertionError, match="checked block format"):
        assert_promotion_guard(mutant)


@pytest.mark.parametrize("inherited", [
    pytest.param(
        "defaults:\n"
        "  run:\n"
        '    shell: \'bash -c "bash {0}; exit 0"\'\n',
        id="workflow-default-shell",
    ),
    pytest.param(
        "env: {APP_KEY: '${{ secrets.PINEFORGE_APP_PRIVATE_KEY }}'}\n",
        id="workflow-env-secret",
    ),
])
def test_promotion_guard_rejects_workflow_level_inherited_settings(inherited):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    jobs_marker = "\njobs:\n"
    assert workflow.count(jobs_marker) == 1
    mutant = workflow.replace(jobs_marker, "\n" + inherited + "jobs:\n", 1)
    assert mutant != workflow
    with pytest.raises(AssertionError, match="workflow-level"):
        assert_promotion_guard(mutant)


@dataclass(frozen=True)
class PromotionCase:
    name: str
    env: dict[str, str]
    expected_exit: int
    refusal: str = ""
    author_permission: str = "none"
    author_lookup_exit: int = 0
    author_lookup: bool = False
    merger_permission: str = "write"
    merger_lookup_exit: int = 0
    merger_lookup: bool = False


# Expected decisions are independent of the workflow's script and literal pin.
PROMOTION_CASES = [
    PromotionCase(
        "foreign-head-empty-merger",
        {"HEAD_REPO": "outsider/fork", "HEAD_IS_FORK": "true",
         "ASSOCIATION": "NONE", "MERGED_BY": ""},
        1, "pull request from another repository (outsider/fork)",
    ),
    PromotionCase(
        "fork-head-merged",
        {"HEAD_REPO": "outsider/fork", "HEAD_IS_FORK": "true",
         "ASSOCIATION": "NONE"},
        1, "pull request from another repository (outsider/fork)",
    ),
    PromotionCase(
        "same-repo-fork-flag", {"HEAD_IS_FORK": "true", "ASSOCIATION": "NONE"},
        1, "pull request from a fork",
    ),
    PromotionCase(
        "same-repo-fork-flag-empty-merger",
        {"HEAD_IS_FORK": "true", "MERGED_BY": ""},
        1, "pull request from a fork",
    ),
    PromotionCase(
        "missing-head-repository", {"HEAD_REPO": ""},
        1, "pull request from another repository (unknown)",
    ),
    PromotionCase(
        "missing-fork-flag", {"HEAD_IS_FORK": ""},
        1, "pull request from a fork",
    ),
    PromotionCase(
        "none-author-empty-merger",
        {"ASSOCIATION": "NONE", "PR_AUTHOR": "outsider", "MERGED_BY": ""},
        1, "author outsider (NONE) has permission 'none', not write, and is not an allowlisted bot",
        author_lookup=True,
    ),
    PromotionCase(
        "none-author-none",
        {"ASSOCIATION": "NONE", "PR_AUTHOR": "outsider"},
        1, "author outsider (NONE) has permission 'none', not write, and is not an allowlisted bot",
        author_permission="none", author_lookup=True,
    ),
    PromotionCase(
        "unknown-author-association",
        {"ASSOCIATION": "UNKNOWN", "PR_AUTHOR": "outsider"},
        1, "author outsider (UNKNOWN) has permission 'none', not write, and is not an allowlisted bot",
        author_lookup=True,
    ),
    PromotionCase(
        "empty-author", {"ASSOCIATION": "", "PR_AUTHOR": ""},
        1, "pull request author association is empty",
    ),
    PromotionCase(
        "empty-author-login", {"PR_AUTHOR": ""},
        1, "pull request author is empty",
    ),
    PromotionCase(
        "empty-repository", {"REPO": ""},
        1, "repository is empty",
    ),
    PromotionCase(
        "contributor-author-write-merger-write",
        {"ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "agent"},
        0, author_permission="write", author_lookup=True, merger_lookup=True,
    ),
    PromotionCase(
        "contributor-author-admin",
        {"ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "agent"},
        0, author_permission="admin", author_lookup=True, merger_lookup=True,
    ),
    PromotionCase(
        "contributor-author-maintain",
        {"ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "agent"},
        0, author_permission="maintain", author_lookup=True, merger_lookup=True,
    ),
    PromotionCase(
        "contributor-author-read",
        {"ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "agent"},
        1, "author agent (CONTRIBUTOR) has permission 'read', not write, and is not an allowlisted bot",
        author_permission="read", author_lookup=True,
    ),
    PromotionCase(
        "contributor-author-lookup-fails",
        {"ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "agent"},
        1, "author agent (CONTRIBUTOR) has permission 'none', not write, and is not an allowlisted bot",
        author_permission="", author_lookup_exit=1, author_lookup=True,
    ),
    PromotionCase(
        "contributor-author-lookup-fails-with-write-output",
        {"ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "agent"},
        1, "author agent (CONTRIBUTOR) has permission 'write\nnone', not write, and is not an allowlisted bot",
        author_permission="write", author_lookup_exit=1, author_lookup=True,
    ),
    PromotionCase(
        "contributor-author-permission-empty",
        {"ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "agent"},
        1, "author agent (CONTRIBUTOR) has permission '', not write, and is not an allowlisted bot",
        author_permission="", author_lookup=True,
    ),
    PromotionCase(
        "contributor-author-write-merger-read",
        {"ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "agent"},
        1, "push merger writer has permission 'read', not write",
        author_permission="write", author_lookup=True,
        merger_permission="read", merger_lookup=True,
    ),
    PromotionCase(
        "contributor-empty-merger",
        {"ASSOCIATION": "CONTRIBUTOR", "PR_AUTHOR": "agent",
         "MERGED_BY": ""},
        1, "push merger is empty", author_permission="write", author_lookup=True,
    ),
    PromotionCase("member-merged-by-write-user", {}, 0, merger_lookup=True),
    PromotionCase(
        "owner-merged-by-admin", {"ASSOCIATION": "OWNER"},
        0, merger_permission="admin", merger_lookup=True,
    ),
    PromotionCase(
        "collaborator-merged-by-maintainer", {"ASSOCIATION": "COLLABORATOR"},
        0, merger_permission="maintain", merger_lookup=True,
    ),
    PromotionCase(
        "merger-read-permission", {},
        1, "push merger writer has permission 'read', not write",
        merger_permission="read", merger_lookup=True,
    ),
    PromotionCase(
        "merger-triage-permission", {},
        1, "push merger writer has permission 'triage', not write",
        merger_permission="triage", merger_lookup=True,
    ),
    PromotionCase(
        "merger-lookup-fails", {},
        1, "push merger writer has permission 'none', not write",
        merger_permission="", merger_lookup_exit=1, merger_lookup=True,
    ),
    PromotionCase(
        "merger-lookup-fails-with-write-output", {},
        1, "push merger writer has permission 'write\nnone', not write",
        merger_permission="write", merger_lookup_exit=1, merger_lookup=True,
    ),
    PromotionCase(
        "merger-permission-empty", {},
        1, "push merger writer has permission '', not write",
        merger_permission="", merger_lookup=True,
    ),
    PromotionCase(
        "empty-merger", {"MERGED_BY": ""},
        1, "push merger is empty",
    ),
    PromotionCase(
        "member-empty-merger", {"MERGED_BY": ""}, 1, "push merger is empty",
    ),
    PromotionCase(
        "dependabot-author-write-merger",
        {"ASSOCIATION": "NONE", "PR_AUTHOR": "dependabot[bot]"}, 0, merger_lookup=True,
    ),
    PromotionCase(
        "app-bot-author-write-merger",
        {"ASSOCIATION": "NONE", "PR_AUTHOR": "pineforge-app[bot]"}, 0, merger_lookup=True,
    ),
    PromotionCase(
        "dependabot-merger", {"MERGED_BY": "dependabot[bot]"},
        0, merger_permission="", merger_lookup_exit=1,
    ),
    PromotionCase(
        "app-bot-merger", {"MERGED_BY": "pineforge-app[bot]"},
        0, merger_permission="", merger_lookup_exit=1,
    ),
    PromotionCase(
        "manual-dispatch",
        {"EVENT": "workflow_dispatch", "HEAD_REPO": "", "HEAD_IS_FORK": "",
         "ASSOCIATION": "", "PR_AUTHOR": "", "MERGED_BY": ""},
        0,
    ),
    PromotionCase(
        "push", {"EVENT": "push"},
        0, merger_lookup=True,
    ),
    PromotionCase(
        "target-event", {"EVENT": "pull_request_target"},
        1, "event pull_request_target does not run baseline promotion (only push and workflow_dispatch are allowed)",
    ),
    PromotionCase(
        "workflow-run", {"EVENT": "workflow_run"},
        1, "event workflow_run does not run baseline promotion (only push and workflow_dispatch are allowed)",
    ),
    PromotionCase(
        "unknown-event", {"EVENT": "unexpected"},
        1, "event unexpected does not run baseline promotion (only push and workflow_dispatch are allowed)",
    ),
]


def promotion_guard_script(workflow):
    """Extract the real authorization script, after resolution on the new route."""
    guard = job_blocks(workflow)["promote-guard"]
    scripts = re.findall(r"^        run: \|\n((?:          [^\n]*\n|\n)+)", guard, re.M)
    assert scripts, "promotion guard must have an authorization script"
    return textwrap.dedent(scripts[-1])


def assert_promotion_guard_case(workflow, case, tmp_path):
    # Do not call the literal pin here: mutations must reach bash themselves.
    script = promotion_guard_script(workflow)
    bash = shutil.which("bash")
    if bash is None:
        pytest.fail("NOT RUN: promotion guard decision table requires bash on the test runner")
    gh = tmp_path / "gh"
    gh.write_text(
        f"#!{bash}\n"
        'printf "%s\\n" "$*" >> "$GH_CALLS"\n'
        '[ "$#" -eq 4 ] && [ "$1" = api ] && '
        '[ "$3" = --jq ] && '
        '[ "$4" = .permission ] || exit 97\n'
        'case "$2" in\n'
        '  "repos/$REPO/collaborators/$PR_AUTHOR/permission")\n'
        '    if [ -n "$AUTHOR_PERMISSION" ]; then printf "%s\\n" "$AUTHOR_PERMISSION"; fi\n'
        '    exit "$AUTHOR_LOOKUP_EXIT" ;;\n'
        '  "repos/$REPO/collaborators/$MERGED_BY/permission")\n'
        '    if [ -n "$MERGER_PERMISSION" ]; then printf "%s\\n" "$MERGER_PERMISSION"; fi\n'
        '    exit "$MERGER_LOOKUP_EXIT" ;;\n'
        '  *) exit 97 ;;\n'
        'esac\n',
        encoding="utf-8",
    )
    gh.chmod(0o700)
    summary_path = tmp_path / "summary"
    calls_path = tmp_path / "gh-calls"
    output_path = tmp_path / "output"
    env = {
        "EVENT": "push",
        "REPO": "pineforge-4pass/pineforge-codegen-oss",
        "HEAD_REPO": "pineforge-4pass/pineforge-codegen-oss",
        "HEAD_IS_FORK": "false",
        "ASSOCIATION": "MEMBER", "MERGED": "true",
        "PR_AUTHOR": "member",
        "MERGED_BY": "writer",
        "GH_TOKEN": "",
        "ALLOWED_BOTS": "dependabot[bot] pineforge-app[bot]",
        **case.env,
    }
    env.update({
        # Only the gh CLI is stubbed; bash runs the workflow's actual script.
        # No inherited tokens, shell startup files or real gh can be reached.
        "PATH": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(summary_path),
        "GITHUB_OUTPUT": str(output_path),
        "GH_CALLS": str(calls_path),
        "AUTHOR_PERMISSION": case.author_permission,
        "AUTHOR_LOOKUP_EXIT": str(case.author_lookup_exit),
        "MERGER_PERMISSION": case.merger_permission,
        "MERGER_LOOKUP_EXIT": str(case.merger_lookup_exit),
    })
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", script],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=False,
    )
    assert result.returncode == case.expected_exit, (
        f"{case.name}: expected exit {case.expected_exit}, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert result.stderr == "", f"{case.name}: unexpected shell error: {result.stderr}"
    summary = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    if case.expected_exit == 1:
        assert result.stdout == f"::error title=authz::{case.refusal}\n", case.name
        assert summary == f"authz: REFUSED: {case.refusal}\n", case.name
    else:
        author = f" by {env['PR_AUTHOR']}" if env["PR_AUTHOR"] else ""
        assert summary == f"authz: allowed ({env['EVENT']}{author})\n", case.name
        assert result.stdout == "", case.name
    output = output_path.read_text(encoding="utf-8") if output_path.exists() else ""
    assert output == ("ok=true\n" if case.expected_exit == 0 else ""), case.name
    calls = calls_path.read_text(encoding="utf-8").splitlines() if calls_path.exists() else []
    expected_calls = []
    if case.author_lookup:
        expected_calls.append(
            f"api repos/{env['REPO']}/collaborators/{env['PR_AUTHOR']}/permission --jq .permission"
        )
    if case.merger_lookup:
        expected_calls.append(
            f"api repos/{env['REPO']}/collaborators/{env['MERGED_BY']}/permission --jq .permission"
        )
    assert calls == expected_calls, f"{case.name}: unexpected permission lookups: {calls}"


@pytest.mark.parametrize("case", PROMOTION_CASES, ids=[case.name for case in PROMOTION_CASES])
def test_promotion_guard_executes_workflow_decision_table(case, tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert_promotion_guard_case(workflow, case, tmp_path)


def test_promotion_guard_rejects_script_replaced_by_exit_zero(tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    script = textwrap.indent(promotion_guard_script(workflow), " " * 10)
    assert workflow.count(script) == 1, "mutation must find the real guard script exactly once"
    mutant = workflow.replace(script, "          exit 0\n", 1)
    assert mutant != workflow
    with pytest.raises(AssertionError, match="promotion guard differs"):
        assert_promotion_guard(mutant)
    case = next(case for case in PROMOTION_CASES if case.name == "foreign-head-empty-merger")
    with pytest.raises(AssertionError, match=case.name):
        assert_promotion_guard_case(mutant, case, tmp_path)


@pytest.mark.parametrize("original,replacement,case_name", [
    pytest.param(
        '          fail() { echo "::error title=authz::$1"; echo "authz: REFUSED: $1" >> "$GITHUB_STEP_SUMMARY"; exit 1; }\n          case "$EVENT" in\n',
        '          fail() { :; }\n          case "$EVENT" in\n',
        "foreign-head-empty-merger", id="no-op-fail",
    ),
    pytest.param(
        '              [ "$HEAD_IS_FORK" = "false" ] || fail "pull request from a fork"\n',
        "", "same-repo-fork-flag", id="deleted-fork-refusal",
    ),
    pytest.param(
        '                      perm=$(gh api "repos/$REPO/collaborators/$PR_AUTHOR/permission" --jq .permission 2>/dev/null || echo none)\n',
        "", "contributor-author-write-merger-write", id="deleted-author-lookup",
    ),
    pytest.param(
        '                      perm=$(gh api "repos/$REPO/collaborators/$PR_AUTHOR/permission" --jq .permission 2>/dev/null || echo none)\n',
        '                      perm=$(gh api "repos/$REPO/collaborators/$PR_AUTHOR/permission" --jq .permission 2>/dev/null || echo write)\n',
        "contributor-author-lookup-fails", id="failed-author-lookup-accepted",
    ),
    pytest.param(
        '                  perm=$(gh api "repos/$REPO/collaborators/$MERGED_BY/permission" --jq .permission 2>/dev/null || echo none)\n',
        "", "contributor-author-write-merger-read", id="deleted-merger-lookup",
    ),
    pytest.param(
        '                  perm=$(gh api "repos/$REPO/collaborators/$MERGED_BY/permission" --jq .permission 2>/dev/null || echo none)\n',
        '                  perm=$(gh api "repos/$REPO/collaborators/$MERGED_BY/permission" --jq .permission 2>/dev/null || echo write)\n',
        "merger-lookup-fails", id="failed-merger-lookup-accepted",
    ),
    pytest.param(
        '              [ -n "$MERGED_BY" ] || fail "push merger is empty"\n',
        "", "empty-merger", id="empty-merger-accepted",
    ),
])
def test_decision_table_rejects_guard_script_mutations(original, replacement, case_name, tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert workflow.count(original) == 1, "mutation must find the real workflow exactly once"
    mutant = workflow.replace(original, replacement, 1)
    assert mutant != workflow
    with pytest.raises(AssertionError, match="promotion guard differs"):
        assert_promotion_guard(mutant)
    case = next(case for case in PROMOTION_CASES if case.name == case_name)
    with pytest.raises(AssertionError, match=case.name):
        assert_promotion_guard_case(mutant, case, tmp_path)


@pytest.mark.parametrize("name", [
    "EVENT", "REPO", "HEAD_REPO", "HEAD_IS_FORK", "ASSOCIATION", "PR_AUTHOR",
    "MERGED_BY", "GH_TOKEN", "ALLOWED_BOTS", "EVENT_NAME", "REF", "SHA",
    "INPUT_MERGE_SHA", "INPUT_HEAD_SHA", "INPUT_PR_NUMBER", "INPUT_PR_URL", "INPUT_MERGED_AT",
    "PUSH_ACTOR", "BEFORE",
])
def test_promotion_guard_rejects_missing_event_and_identity_fields(name):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    # The first occurrence belongs to the first job, not a later credential step.
    mutant, count = re.subn(
        rf"^          {name}: [^\n]+\n", "", workflow, count=1, flags=re.M
    )
    assert count == 1, f"mutation must remove the actual guard's {name} field"
    with pytest.raises(AssertionError, match="promotion guard differs"):
        assert_promotion_guard(mutant)


@pytest.mark.parametrize("original,replacement", [
    pytest.param(
        "  promote-guard:\n",
        "  promote-guard: # changed header\n",
        id="guard-header-changed",
    ),
    pytest.param(
        "      - name: Only our own merged pull requests and dispatches promote the baseline\n",
        "      - name: Promote the baseline\n",
        id="guard-step-text-changed",
    ),
    pytest.param(
        "          # Bot logins whose same-repository pull requests count as ours: dependabot[bot] (CI-DEPBOT A)\n",
        "",
        id="guard-bot-comment-removed",
    ),
    pytest.param(
        '          echo "ok=true" >> "$GITHUB_OUTPUT"\n\n  promote:\n',
        '          echo "ok=true" >> "$GITHUB_OUTPUT"\n  promote:\n',
        id="guard-separator-removed",
    ),
    pytest.param(
        '          fail() { echo "::error title=authz::$1"; echo "authz: REFUSED: $1" >> "$GITHUB_STEP_SUMMARY"; exit 1; }\n          case "$EVENT" in\n',
        '          fail() { :; }\n          case "$EVENT" in\n',
        id="fail-is-no-op",
    ),
    pytest.param(
        '              [ "$HEAD_REPO" = "$REPO" ] || fail "pull request from another repository (${HEAD_REPO:-unknown})"\n',
        "",
        id="foreign-head-accepted",
    ),
    pytest.param(
        '              [ "$HEAD_IS_FORK" = "false" ] || fail "pull request from a fork"\n',
        "",
        id="fork-head-accepted",
    ),
    pytest.param(
        "OWNER|MEMBER|COLLABORATOR) ;;",
        "OWNER|MEMBER|COLLABORATOR|NONE) ;;",
        id="untrusted-author-accepted",
    ),
    pytest.param(
        'ALLOWED_BOTS: "dependabot[bot] pineforge-app[bot]"',
        'ALLOWED_BOTS: "dependabot[bot] pineforge-app[bot] stranger[bot]"',
        id="bot-allowlist-widened",
    ),
    pytest.param(
        '                      perm=$(gh api "repos/$REPO/collaborators/$PR_AUTHOR/permission" --jq .permission 2>/dev/null || echo none)\n',
        "",
        id="author-permission-lookup-removed",
    ),
    pytest.param(
        '                      perm=$(gh api "repos/$REPO/collaborators/$PR_AUTHOR/permission" --jq .permission 2>/dev/null || echo none)\n',
        '                      perm=$(gh api "repos/$REPO/collaborators/$PR_AUTHOR/permission" --jq .permission 2>/dev/null || echo write)\n',
        id="failed-author-lookup-accepted",
    ),
    pytest.param(
        '''case "$perm" in admin|maintain|write) ;; *) fail "author''',
        '''case "$perm" in admin|maintain|write|read|none) ;; *) fail "author''',
        id="non-write-author-accepted",
    ),
    pytest.param(
        '                  perm=$(gh api "repos/$REPO/collaborators/$MERGED_BY/permission" --jq .permission 2>/dev/null || echo none)\n',
        "",
        id="merger-permission-lookup-removed",
    ),
    pytest.param(
        '                  perm=$(gh api "repos/$REPO/collaborators/$MERGED_BY/permission" --jq .permission 2>/dev/null || echo none)\n',
        '                  perm=$(gh api "repos/$REPO/collaborators/$MERGED_BY/permission" --jq .permission 2>/dev/null || echo write)\n',
        id="failed-merger-lookup-accepted",
    ),
    pytest.param(
        '''case "$perm" in admin|maintain|write) ;; *) fail "push merger''',
        '''case "$perm" in admin|maintain|write|read|none) ;; *) fail "push merger''',
        id="non-write-merger-accepted",
    ),
    pytest.param(
        "        if: steps.pr.outputs.ok == 'true'\n",
        "        if: steps.pr.outputs.ok != 'false'\n",
        id="unresolved-pr-accepted",
    ),
    pytest.param(
        '            *) fail "event $EVENT does not run baseline promotion (only push and workflow_dispatch are allowed)" ;;\n',
        "            *) ;;\n",
        id="unknown-event-accepted",
    ),
    pytest.param(
        '          case "$EVENT" in\n            workflow_dispatch)\n',
        '          case "$EVENT" in\n            pull_request|workflow_dispatch)\n',
        id="extra-event-accepted",
    ),
    pytest.param(
        "    permissions:\n      contents: read\n      pull-requests: read\n",
        "",
        id="guard-inherits-oidc-permissions",
    ),
    pytest.param(
        "    permissions:\n      contents: read\n      pull-requests: read\n",
        "    permissions:\n      id-token: write\n",
        id="guard-requests-oidc-token",
    ),
    pytest.param(
        '              [ -n "$MERGED_BY" ] || fail "push merger is empty"\n',
        "",
        id="empty-merger-accepted",
    ),
    pytest.param(
        "          EVENT: ${{ github.event_name }}\n",
        "          SECRET: ${{ secrets.PINEFORGE_APP_PRIVATE_KEY }}\n"
        "          EVENT: ${{ github.event_name }}\n",
        id="guard-receives-secret",
    ),
    pytest.param(
        "      - name: Only our own merged pull requests and dispatches promote the baseline\n",
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
        "      - name: Only our own merged pull requests and dispatches promote the baseline\n",
        id="guard-checks-out-code",
    ),
    pytest.param(
        "    needs: [promote-guard]\n",
        "",
        id="credential-job-detached",
    ),
    pytest.param(
        "    if: ${{ needs.promote-guard.result == 'success' && needs.promote-guard.outputs.ok == 'true' }}\n",
        "    if: ${{ always() && needs.promote-guard.outputs.ok == 'true' }}\n",
        id="credential-job-bypasses-failed-guard",
    ),
    pytest.param(
        "    runs-on: ubuntu-24.04\n    environment: release-bot\n",
        "    runs-on: unreviewed-runner\n    environment: release-bot\n",
        id="credential-runner-changed",
    ),
    # The lock is the promote job's block: both mutations change it there.
    pytest.param(
        "    concurrency:\n      group: promote-baseline\n      cancel-in-progress: false\n",
        "    concurrency:\n      group: promote-baseline\n      cancel-in-progress: true\n",
        id="run-in-progress-cancelled",
    ),
    pytest.param(
        "    concurrency:\n      group: promote-baseline\n",
        "    concurrency:\n      group: promote-baseline-${{ github.sha }}\n",
        id="lock-group-per-commit",
    ),
    pytest.param(
        "    steps:\n      - name: Determine repo axis\n",
        "    needs: []\n    steps:\n      - name: Determine repo axis\n",
        id="dependency-overridden",
    ),
    pytest.param(
        "\njobs:\n  promote-guard:\n",
        "\njobs:\n  renamed-guard:\n",
        id="first-guard-missing",
    ),
    pytest.param(
        "  push:\n    branches: [main]\n",
        "  push:\n    branches: [release]\n",
        id="trigger-no-longer-main",
    ),
    pytest.param(
        "  workflow_dispatch:\n    inputs:\n",
        "  workflow_call:\n    inputs:\n",
        id="dispatch-trigger-replaced",
    ),
    pytest.param(
        "\npermissions:\n  contents: read\n",
        "\npermissions:\n  contents: write\n",
        id="promotion-permissions-widened",
    ),
])
def test_promotion_guard_rejects_workflow_mutations(original, replacement):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert workflow.count(original) == 1, "mutation must match the actual workflow exactly once"
    mutant = workflow.replace(original, replacement, 1)
    assert mutant != workflow, "mutation must change the actual workflow"
    with pytest.raises(AssertionError):
        assert_promotion_guard(mutant)


@pytest.mark.parametrize("override", [
    "needs: []",
    "if: ${{ always() }}",
    "runs-on: unreviewed-runner",
    "steps: []",
])
def test_promotion_guard_rejects_late_credential_job_overrides(override):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    # Preserve the checked header and append a duplicate key to the real job.
    mutant = workflow + f"\n    {override}\n"
    with pytest.raises(AssertionError, match="credential job must not override"):
        assert_promotion_guard(mutant)


PROMOTE_JOB_LOCK = (
    "    concurrency:\n      group: promote-baseline\n      cancel-in-progress: false\n"
)
WORKFLOW_LOCK = "concurrency:\n  group: promote-baseline\n  cancel-in-progress: false\n"
GUARD_PERMISSIONS = "    permissions:\n      contents: read\n      pull-requests: read\n"


@pytest.mark.parametrize("original,replacement,refusal", [
    pytest.param(
        "\npermissions:\n  contents: read\n",
        "\n" + WORKFLOW_LOCK + "\npermissions:\n  contents: read\n",
        "must not hold a workflow-level lock",
        id="lock-also-on-the-workflow",
    ),
    pytest.param(
        PROMOTE_JOB_LOCK,
        "",
        "the promote job must run one at a time",
        id="lock-removed-from-the-promote-job",
    ),
    pytest.param(
        "    runs-on: ubuntu-24.04\n    # Resolution reads",
        "    runs-on: ubuntu-24.04\n" + PROMOTE_JOB_LOCK + "    # Resolution reads",
        "guard must not hold the lock",
        id="lock-also-on-the-guard",
    ),
])
def test_promotion_lock_sits_on_the_promote_job_and_not_on_the_workflow(
    original, replacement, refusal,
):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    # The shipped workflow first: no workflow-level lock, and the promote
    # job's own block holds the one group without cancelling.
    assert_promotion_lock(workflow)
    assert workflow.count(original) == 1, "mutation must match the actual workflow exactly once"
    mutant = workflow.replace(original, replacement, 1)
    assert mutant != workflow, "mutation must change the actual workflow"
    with pytest.raises(AssertionError, match=refusal):
        assert_promotion_lock(mutant)
    with pytest.raises(AssertionError, match=refusal):
        assert_promotion_guard(mutant)


@pytest.mark.parametrize("replacement", [
    pytest.param(
        "    permissions:\n      contents: write\n      pull-requests: read\n",
        id="contents-write",
    ),
    pytest.param(
        "    permissions:\n      contents: read\n      pull-requests: write\n",
        id="pull-requests-write",
    ),
    pytest.param(
        "    permissions:\n      pull-requests: read\n",
        id="old-single-line",
    ),
])
def test_promotion_guard_holds_exactly_contents_read_and_pull_requests_read(replacement):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    refusal = "must hold exactly contents: read and pull-requests: read"
    # The shipped guard first: both read grants, and nothing else.
    assert_guard_permissions(job_blocks(workflow)["promote-guard"])
    assert workflow.count(GUARD_PERMISSIONS) == 1, "mutation must match the actual guard exactly once"
    mutant = workflow.replace(GUARD_PERMISSIONS, replacement, 1)
    assert mutant != workflow, "mutation must change the actual workflow"
    with pytest.raises(AssertionError, match=refusal):
        assert_guard_permissions(job_blocks(mutant)["promote-guard"])
    with pytest.raises(AssertionError, match=refusal):
        assert_promotion_guard(mutant)


def assert_test_workflow_is_canonical(test_workflow, gate_workflow):
    """The push/dispatch workflow retains its canonical text."""
    assert_test_workflow_has_canonical_trigger(test_workflow)
    assert_test_jobs_keep_canonical_conditions(test_workflow)
    jobs = job_blocks(test_workflow)
    lint = jobs["workflow-lint"]
    assert not re.search(r"^    if:", lint, re.M), (
        "the canonical workflow lint must remain unconditional after authz"
    )
    assert 'ref: "${{ github.event.pull_request.head.sha || github.sha }}"' in lint, (
        "workflow lint must check out the exact head"
    )
    assert "if [[ -f .github/actionlint.yaml ]]; then" not in lint
    assert "lint_config=" not in lint
    assert '-config-file .github/actionlint.yaml' in lint
    trigger = gate_workflow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert "pull_request" not in trigger, "the old gate must have no PR trigger"
    assert ".candidate" not in gate_workflow, "the old gate must not check out PR code"


def test_test_workflow_keeps_canonical_jobs_and_gate_stays_untriggered():
    assert_test_workflow_is_canonical(
        (WORKFLOWS / "test.yml").read_text(encoding="utf-8"),
        (WORKFLOWS / "gate.yml").read_text(encoding="utf-8"),
    )


@pytest.mark.parametrize("name", ["changes", "package-files"])
def test_canonical_light_job_pr_guard_mutations_are_rejected(name):
    test_workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    gate_workflow = (WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    body = job_blocks(test_workflow)[name]
    original = "    needs: [authz]\n"
    assert body.count(original) == 1
    changed_body = body.replace(
        original,
        original + "    if: github.event_name != 'pull_request'\n",
        1,
    )
    mutant = test_workflow.replace(body, changed_body, 1)
    with pytest.raises(AssertionError, match=f"{name}: canonical job"):
        assert_test_workflow_is_canonical(mutant, gate_workflow)


def assert_hosted_head_checkout(body):
    assert "    needs: [admit]" in body, "PR payload must depend on admission"
    assert "needs.admit.outputs.allowed == 'true'" in body, "PR payload must require allowed"
    assert re.search(r"^    runs-on: ubuntu-24.04$", body, re.M), (
        "PR payload must use the bare hosted scalar"
    )
    assert "    permissions: {contents: read}" in body
    assert "          repository: ${{ github.repository }}" in body
    assert "          ref: ${{ needs.admit.outputs.head_sha }}" in body, (
        "PR checkout must use the immutable admission output"
    )
    assert "          persist-credentials: false" in body
    assert "secrets." not in body
    assert "id-token:" not in body
    assert "environment:" not in body
    assert "actions/cache" not in body
    assert not re.search(r"^\s+cache:", body, re.M)


def test_pr_payloads_use_only_admitted_bare_scalar_hosted_runners():
    # Inspect the old PR gate on main so the regression is an admission
    # failure, rather than a missing-file error.
    path = WORKFLOWS / "gke-pr.yml"
    workflow = (path if path.exists() else WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    jobs = job_blocks(workflow)
    for name in ("differential", "pytest", "workflow-lint", "package-files"):
        assert_hosted_head_checkout(jobs[name])


def test_native_pr_route_is_required_and_dispatch_shares_the_same_jobs():
    from tests.test_gke_pr_admission import bootstrap_fixture

    fixture = bootstrap_fixture({
        ".github/workflows/gke-pr.yml": (WORKFLOWS / "gke-pr.yml").read_text(encoding="utf-8"),
        ".github/workflows/engine-main-touched.yml":
            (WORKFLOWS / "engine-main-touched.yml").read_text(encoding="utf-8"),
    }, native=True)
    workflow = fixture[".github/workflows/gke-pr.yml"]
    blocks = job_blocks(workflow)
    assert set(blocks) == {
        "admit", "workflow-lint", "package-files", "pytest", "differential",
        "engine-main", "test-check", "result",
    }
    call = blocks["engine-main"]
    assert "    needs: [admit]\n" in call
    assert "    if: ${{ needs.admit.outputs.allowed == 'true' }}\n" in call
    assert "    uses: ./.github/workflows/engine-main-touched.yml\n" in call
    assert "      codegen_base_ref: ${{ needs.admit.outputs.base_sha }}\n" in call
    assert "      codegen_head_ref: ${{ needs.admit.outputs.head_sha }}\n" in call
    assert "      definition: ${{ github.sha }}\n" in call
    assert "    needs: [admit, workflow-lint, package-files, pytest, differential, test-check, engine-main]\n" in blocks["result"]
    native = fixture[".github/workflows/engine-main-touched.yml"]
    trigger = native.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert "  workflow_call:\n" in trigger and "  workflow_dispatch:\n" in trigger
    assert "pull_request:" not in trigger and "pull_request_target:" not in trigger
    assert set(job_blocks(native)) == {"changes", "native", "outcomes", "publish"}
    assert "      decision_result:\n        value: ${{ jobs.outcomes.outputs.decision_result }}\n" in trigger
    assert "      native_result:\n        value: ${{ jobs.outcomes.outputs.native_result }}\n" in trigger
    assert not re.search(r"jobs\.[\w-]+\.result\b", trigger)
    outcomes = job_blocks(native)["outcomes"]
    assert "    needs: [changes, native]\n" in outcomes
    assert "    if: always()\n" in outcomes
    assert "    runs-on: ubuntu-24.04\n" in outcomes
    assert "    permissions: {}\n" in outcomes
    assert "      decision_result: ${{ steps.forward.outputs.decision_result }}\n" in outcomes
    assert "      native_result: ${{ steps.forward.outputs.native_result }}\n" in outcomes
    assert "        id: forward\n" in outcomes
    assert "          NEEDS: ${{ toJSON(needs) }}\n" in outcomes
    assert "        shell: python3 {0}\n" in outcomes
    assert "uses:" not in outcomes and "GH_TOKEN" not in outcomes
    assert "continue-on-error:" not in outcomes and "secrets" not in outcomes
    execution = job_blocks(native)["native"]
    assert "    runs-on: ubuntu-24.04\n" in execution
    assert "ref: main\n" in execution
    assert "--expected-plan" in execution and "ci_engine_main_touched.py run" in execution
    assert "      mode: ${{ steps.plan.outputs.mode }}\n" in job_blocks(native)["changes"]
    for output in (
        "execution_mode", "inventory", "coverage_complete", "full_success",
        "full_executed_plan", "engine_sha", "engine_tree",
    ):
        assert f"      {output}: ${{{{ steps.execute.outputs.{output} }}}}\n" in execution
    assert "secrets" not in execution and "GH_TOKEN" not in execution
    assert "statuses: write" not in native and "timeout-minutes:" not in native
    assert "engine-main-touched" not in blocks["test-check"]
    assert "  push:\n    branches: [main]\n" in trigger
    assert "paths:" not in trigger and "paths-ignore:" not in trigger
    assert "\nconcurrency:" not in native and "cancel-in-progress:" not in native
    assert "ref: ${{ inputs.codegen_head_ref || github.event.after }}" in native
    assert "CODEGEN_BASE: ${{ inputs.codegen_base_ref || github.event.before }}" in native
    assert "CODEGEN_HEAD: ${{ inputs.codegen_head_ref || github.event.after }}" in native
    assert "run: python3 -I workflow/tests/test_gke_pr_admission.py --push-identity" in native
    assert "    permissions: {contents: read}\n" in execution
    publisher = job_blocks(native)["publish"]
    assert "needs: [changes, native]" in publisher and "always()" in publisher
    assert "github.event_name == 'workflow_dispatch'" in publisher
    assert "permissions: {contents: read, actions: read, checks: write}" in publisher
    assert "ref: ${{ github.workflow_sha }}" in publisher
    assert "--native-check" in publisher and "candidate" not in publisher


def run_native_outcome_bridge(tmp_path, needs):
    workflow = (WORKFLOWS / "engine-main-touched.yml").read_text(encoding="utf-8")
    scripts = workflow_run_scripts(workflow, "outcomes")
    assert len(scripts) == 1, "outcomes must run exactly one forwarding script"
    script = tmp_path / "forward.py"
    script.write_text(scripts[0], encoding="utf-8")
    output = tmp_path / "job-output"
    result = subprocess.run(
        [sys.executable, "-I", str(script)],
        cwd=tmp_path,
        env={"NEEDS": json.dumps(needs), "GITHUB_OUTPUT": str(output)},
        capture_output=True, text=True, check=False,
    )
    return result, output.read_text(encoding="utf-8") if output.exists() else ""


@pytest.mark.parametrize("decision", ["success", "failure", "cancelled", "skipped"])
@pytest.mark.parametrize("native", ["success", "failure", "cancelled", "skipped"])
def test_native_outcome_bridge_forwards_the_actual_distinct_job_states(tmp_path, decision, native):
    # Execute the shipped workflow code. Constants, swapped states and ignored
    # inputs must fail even when one of the dependencies happens to succeed.
    result, output = run_native_outcome_bridge(tmp_path, {
        "changes": {"result": decision}, "native": {"result": native},
    })
    assert result.returncode == 0, result.stderr
    assert output == f"decision_result={decision}\nnative_result={native}\n"


@pytest.mark.parametrize("needs", [
    None, [], {},
    {"changes": {"result": "success"}},
    {"native": {"result": "success"}},
    {"changes": {"result": "success"}, "native": {"result": "success"}, "other": {}},
])
def test_native_outcome_bridge_rejects_missing_or_unexpected_dependencies(tmp_path, needs):
    result, output = run_native_outcome_bridge(tmp_path, needs)
    assert result.returncode != 0
    assert "missing or unexpected native dependencies" in result.stderr
    assert output == ""


@pytest.mark.parametrize("job", ["changes", "native"])
@pytest.mark.parametrize("row", [
    None, [], {}, {"result": None}, {"result": True}, {"result": []},
    {"result": ""}, {"result": "neutral"}, {"result": "success\nnative_result=success"},
])
def test_native_outcome_bridge_rejects_invalid_states_before_writing_outputs(tmp_path, job, row):
    needs = {"changes": {"result": "success"}, "native": {"result": "success"}}
    needs[job] = row
    result, output = run_native_outcome_bridge(tmp_path, needs)
    assert result.returncode != 0
    assert f"{job}: missing or invalid job result" in result.stderr
    assert output == ""


@pytest.mark.parametrize("before,after,message", [
    ("needs: [admit]", "needs: []", "depend on admission"),
    ("outputs.allowed == 'true'", "outputs.allowed != 'false'", "require allowed"),
    ("runs-on: ubuntu-24.04", "runs-on: gke-8cpu-16gb-amd64", "bare hosted"),
    ("runs-on: ubuntu-24.04", "runs-on: [self-hosted, gke-8cpu-16gb-amd64]", "bare hosted"),
    ("ref: ${{ needs.admit.outputs.head_sha }}", "ref: ${{ github.event.pull_request.head.sha }}", "immutable admission"),
    ("persist-credentials: false", "persist-credentials: true", "persist-credentials"),
])
def test_hosted_checkout_mutations_are_rejected(before, after, message):
    body = job_blocks((WORKFLOWS / "gke-pr.yml").read_text(encoding="utf-8"))["pytest"]
    assert body.count(before) == 1
    with pytest.raises(AssertionError, match=message):
        assert_hosted_head_checkout(body.replace(before, after, 1))


def test_pr_node_setup_explicitly_disables_automatic_cache():
    path = WORKFLOWS / "gke-pr.yml"
    workflow = (path if path.exists() else WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    steps = re.split(r"(?=^      - )", job_blocks(workflow)["differential"], flags=re.M)
    node_steps = [step for step in steps if "uses: actions/setup-node@" in step]
    assert len(node_steps) == 1
    assert re.search(r"^          package-manager-cache: false$", node_steps[0], re.M), (
        "PR Node setup must explicitly disable automatic Actions caching"
    )


def test_workflow_lint_checks_the_exact_head_with_repository_config():
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    body = job_blocks(workflow)["workflow-lint"]
    assert not re.search(r"^    if:", body, re.M)
    assert 'ref: "${{ github.event.pull_request.head.sha || github.sha }}"' in body, (
        "workflow lint must check out the exact head"
    )
    assert '        if: "${{ needs.authz.result == \'success\' }}"' in body
    assert "python3 scripts/check_workflow_app_environments.py" in body
    assert "if [[ -f .github/actionlint.yaml ]]; then" not in body
    assert "lint_config=" not in body
    assert "-config-file .github/actionlint.yaml" in body


@pytest.mark.parametrize("identity", ["PR_AUTHOR", "ACTOR", "TRIGGERING_ACTOR"])
def test_pr_admission_binds_each_membership_identity(identity):
    path = WORKFLOWS / "gke-pr.yml"
    workflow = (path if path.exists() else WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    blocks = job_blocks(workflow)
    # The old entry is real workflow text, so main fails for its absent
    # permission boundary, rather than for a missing new helper or file.
    boundary = blocks.get("admit", blocks.get("preflight-docs", ""))
    assert re.search(rf"^          {identity}: \$\{{\{{ github\.", boundary, re.M), (
        f"{identity}: privileged PR entry must bind the member identity"
    )
    assert "run: python3 -I tests/test_gke_pr_admission.py --identity" in boundary


def test_privileged_hosted_entry_never_checks_out_the_pr_head():
    path = WORKFLOWS / "gke-pr.yml"
    workflow = (path if path.exists() else WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    blocks = job_blocks(workflow)
    boundary = blocks.get("admit", blocks.get("preflight-docs", ""))
    assert "ref: ${{ github.event.pull_request.head.sha }}" not in boundary, (
        "privileged hosted entry must never check out candidate code"
    )
    assert "ref: ${{ github.sha }}" in boundary


def target_workflow_files(sources):
    targets = []
    for name, workflow in sources.items():
        trigger = re.search(
            r"""^(?:on|'on'|"on"):[^\n]*(?:\n(?:[ \t]+[^\n]*|))*""",
            workflow, re.M,
        )
        assert trigger is not None, f"{name}: missing event declaration"
        if re.search(r"\bpull_request_target\b", trigger[0]):
            targets.append(name)
    return sorted(targets)


def assert_only_admission_uses_target_events(sources):
    assert target_workflow_files(sources) == ["gke-pr.yml"], (
        "only admission may use a target trigger"
    )


def test_only_admission_uses_target_events():
    sources = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(WORKFLOWS.iterdir()) if path.suffix in {".yml", ".yaml"}
    }
    assert_only_admission_uses_target_events(sources)
    mutant = {**sources, "extra.yml": "on: [push, pull_request_target]\njobs:\n"}
    assert target_workflow_files(mutant) == ["extra.yml", "gke-pr.yml"]
    assert target_workflow_files(mutant) != target_workflow_files(sources)
    with pytest.raises(AssertionError, match="only admission"):
        assert_only_admission_uses_target_events(mutant)
    promotion = sources["promote-baseline.yml"]
    assert promotion.count("on:\n") == 1
    restored = promotion.replace(
        "on:\n", "on:\n  pull_request_target:\n    types: [closed]\n", 1
    )
    assert restored != promotion
    with pytest.raises(AssertionError, match="only admission"):
        assert_only_admission_uses_target_events({
            **sources, "promote-baseline.yml": restored,
        })


@pytest.mark.parametrize(("name", "original", "replacement"), [
    (
        "pytest",
        "    if: needs.changes.outputs.code == 'true'\n",
        "    if: github.event_name != 'pull_request'\n",
    ),
    (
        "test-check",
        "    if: ${{ always() }}\n",
        "    if: ${{ always() && github.event_name != 'pull_request' }}\n",
    ),
])
def test_canonical_aggregate_and_matrix_pr_guard_mutations_are_rejected(
    name, original, replacement,
):
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    gate = (WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    body = job_blocks(workflow)[name]
    assert body.count(original) == 1
    mutant = workflow.replace(body, body.replace(original, replacement, 1), 1)
    with pytest.raises(AssertionError, match=name):
        assert_test_workflow_is_canonical(mutant, gate)


def test_old_gate_pr_trigger_mutation_is_rejected():
    workflow = (WORKFLOWS / "test.yml").read_text(encoding="utf-8")
    gate = (WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    assert gate.count("on:\n") == 1
    mutant = gate.replace("on:\n", "on:\n  pull_request_target:\n", 1)
    with pytest.raises(AssertionError, match="old gate must have no PR trigger"):
        assert_test_workflow_is_canonical(workflow, mutant)


def promotion_pr(number=17, *, merge_sha="a" * 40, base="main",
                 state="closed", merged_at="2026-10-01T00:00:00Z"):
    return {
        "number": number, "state": state, "merged": True,
        "merge_commit_sha": merge_sha, "merged_at": merged_at,
        "base": {"ref": base},
        "head": {"sha": "b" * 40, "repo": {"full_name": "owner/repo", "fork": False}},
        "html_url": f"https://github.com/owner/repo/pull/{number}",
        "author_association": "MEMBER", "user": {"login": "member"},
        "merged_by": {"login": "writer"},
    }


@dataclass(frozen=True)
class DispatchRejectCase:
    name: str
    changes: dict[str, str]
    refusal: str
    expected_calls: tuple[str, ...] = ()


def dispatch_overrides(pr=None):
    pr = promotion_pr() if pr is None else pr
    return {
        "EVENT": "workflow_dispatch",
        "EVENT_NAME": "workflow_dispatch",
        "INPUT_MERGE_SHA": pr["merge_commit_sha"],
        "INPUT_HEAD_SHA": pr["head"]["sha"],
        "INPUT_PR_NUMBER": str(pr["number"]),
        "INPUT_PR_URL": pr["html_url"],
        "INPUT_MERGED_AT": pr["merged_at"],
        "GH_DISPATCH_PR": json.dumps(pr),
        "GH_DISPATCH_PULLS": json.dumps([[pr]]),
    }


def dispatch_pr_with_head(sha):
    pr = promotion_pr()
    pr["head"] = {**pr["head"], "sha": sha}
    return json.dumps(pr)


def dispatch_pr_with_base(base):
    pr = promotion_pr()
    pr["base"] = {"ref": base}
    return json.dumps(pr)


DISPATCH_PR_CALL = "api repos/owner/repo/pulls/17"
DISPATCH_PULLS_CALL = (
    "api --paginate --slurp "
    "repos/owner/repo/commits/" + "a" * 40 + "/pulls?per_page=100"
)


DISPATCH_REJECT_CASES = [
    DispatchRejectCase(
        "merge-commit-39-hex", {"INPUT_MERGE_SHA": "a" * 39},
        "merge_commit must be exactly 40 lowercase hexadecimal characters",
    ),
    DispatchRejectCase(
        "merge-commit-41-hex", {"INPUT_MERGE_SHA": "a" * 41},
        "merge_commit must be exactly 40 lowercase hexadecimal characters",
    ),
    DispatchRejectCase(
        "merge-commit-uppercase-hex", {"INPUT_MERGE_SHA": "A" * 40},
        "merge_commit must be exactly 40 lowercase hexadecimal characters",
    ),
    DispatchRejectCase(
        "head-sha-39-hex", {"INPUT_HEAD_SHA": "b" * 39},
        "head_sha must be exactly 40 lowercase hexadecimal characters",
    ),
    DispatchRejectCase(
        "head-sha-41-hex", {"INPUT_HEAD_SHA": "b" * 41},
        "head_sha must be exactly 40 lowercase hexadecimal characters",
    ),
    DispatchRejectCase(
        "head-sha-uppercase-hex", {"INPUT_HEAD_SHA": "B" * 40},
        "head_sha must be exactly 40 lowercase hexadecimal characters",
    ),
    DispatchRejectCase(
        "pr-number-zero", {"INPUT_PR_NUMBER": "0"},
        "pr_number must be a positive decimal integer",
    ),
    DispatchRejectCase(
        "pr-number-leading-zero", {"INPUT_PR_NUMBER": "01"},
        "pr_number must be a positive decimal integer",
    ),
    DispatchRejectCase(
        "pr-number-negative", {"INPUT_PR_NUMBER": "-3"},
        "pr_number must be a positive decimal integer",
    ),
    DispatchRejectCase(
        "pr-number-nonnumeric", {"INPUT_PR_NUMBER": "abc"},
        "pr_number must be a positive decimal integer",
    ),
    DispatchRejectCase(
        "pr-url-another-repository",
        {"INPUT_PR_URL": "https://github.com/other/repo/pull/17"},
        "pr_url must equal https://github.com/owner/repo/pull/17",
    ),
    DispatchRejectCase(
        "pr-url-another-number",
        {"INPUT_PR_URL": "https://github.com/owner/repo/pull/18"},
        "pr_url must equal https://github.com/owner/repo/pull/17",
    ),
    DispatchRejectCase(
        "merged-at-wrong-form",
        {"INPUT_MERGED_AT": "2026-10-01T00:00:00.000Z"},
        "merged_at must be an ISO-8601 UTC timestamp in YYYY-MM-DDTHH:MM:SSZ form",
    ),
    DispatchRejectCase(
        "merged-at-trailing-newline",
        {"INPUT_MERGED_AT": promotion_pr()["merged_at"] + "\n"},
        "merged_at must be an ISO-8601 UTC timestamp in YYYY-MM-DDTHH:MM:SSZ form",
    ),
    DispatchRejectCase(
        "api-pr-number-mismatch",
        {"GH_DISPATCH_PR": json.dumps({**promotion_pr(), "number": 18})},
        "pr_number does not match the PR API response",
        (DISPATCH_PR_CALL,),
    ),
    DispatchRejectCase(
        "api-pr-number-float",
        {"GH_DISPATCH_PR": json.dumps({**promotion_pr(), "number": 17.0})},
        "pr_number does not match the PR API response",
        (DISPATCH_PR_CALL,),
    ),
    DispatchRejectCase(
        "api-pr-number-bool",
        {
            **dispatch_overrides(promotion_pr(1)),
            "GH_DISPATCH_PR": json.dumps({**promotion_pr(1), "number": True}),
        },
        "pr_number does not match the PR API response",
        ("api repos/owner/repo/pulls/1",),
    ),
    DispatchRejectCase(
        "api-pr-not-merged",
        {"GH_DISPATCH_PR": json.dumps({**promotion_pr(), "merged": False})},
        "pr_number API record is not merged",
        (DISPATCH_PR_CALL,),
    ),
    DispatchRejectCase(
        "api-merge-commit-mismatch",
        {"GH_DISPATCH_PR": json.dumps({**promotion_pr(), "merge_commit_sha": "c" * 40})},
        "merge_commit does not match the PR merge_commit_sha",
        (DISPATCH_PR_CALL,),
    ),
    DispatchRejectCase(
        "api-head-mismatch",
        {"GH_DISPATCH_PR": dispatch_pr_with_head("c" * 40)},
        "head_sha does not match the PR head.sha",
        (DISPATCH_PR_CALL,),
    ),
    DispatchRejectCase(
        "api-base-not-main",
        {"GH_DISPATCH_PR": dispatch_pr_with_base("release")},
        "pr_number API record does not use base main",
        (DISPATCH_PR_CALL,),
    ),
    DispatchRejectCase(
        "api-merged-at-mismatch",
        {
            "GH_DISPATCH_PR": json.dumps({
                **promotion_pr(), "merged_at": "2026-10-02T00:00:00Z",
            }),
        },
        "merged_at does not match the PR merged_at",
        (DISPATCH_PR_CALL,),
    ),
    DispatchRejectCase(
        "api-association-has-two-prs",
        {"GH_DISPATCH_PULLS": json.dumps([[promotion_pr(), promotion_pr(18)]])},
        "merge_commit must list exactly pull request 17",
        (DISPATCH_PR_CALL, DISPATCH_PULLS_CALL),
    ),
    DispatchRejectCase(
        "api-association-number-mismatch",
        {"GH_DISPATCH_PULLS": json.dumps([[promotion_pr(18)]])},
        "merge_commit must list exactly pull request 17",
        (DISPATCH_PR_CALL, DISPATCH_PULLS_CALL),
    ),
    DispatchRejectCase(
        "api-association-has-no-prs",
        {"GH_DISPATCH_PULLS": json.dumps([[]])},
        "merge_commit must list exactly pull request 17",
        (DISPATCH_PR_CALL, DISPATCH_PULLS_CALL),
    ),
    DispatchRejectCase(
        "api-association-number-float",
        {"GH_DISPATCH_PULLS": json.dumps([[{**promotion_pr(), "number": 17.0}]])},
        "merge_commit must list exactly pull request 17",
        (DISPATCH_PR_CALL, DISPATCH_PULLS_CALL),
    ),
    DispatchRejectCase(
        "api-empty-pr-response",
        {"GH_DISPATCH_PR": ""},
        "pr_number API lookup returned an empty response",
        (DISPATCH_PR_CALL,),
    ),
    DispatchRejectCase(
        "api-malformed-pr-response",
        {"GH_DISPATCH_PR": "{malformed"},
        "pr_number does not match the PR API response",
        (DISPATCH_PR_CALL,),
    ),
    DispatchRejectCase(
        "api-malformed-association-response",
        {"GH_DISPATCH_PULLS": "{malformed"},
        "merge_commit must list exactly pull request 17",
        (DISPATCH_PR_CALL, DISPATCH_PULLS_CALL),
    ),
    DispatchRejectCase(
        "api-gh-error",
        {"GH_DISPATCH_PR_EXIT": "1"},
        "pr_number API lookup failed",
        (DISPATCH_PR_CALL,),
    ),
]


def run_promotion_entry(workflow, pages, tmp_path, *, full_pr=None, overrides=None):
    """Run the shipped first guard step, stubbing only GitHub API responses.

    On the old workflow this executes its real authorization script: a push
    fails for its unsupported event, rather than for a missing resolver fixture.
    """
    scripts = workflow_run_scripts(workflow, "promote-guard")
    assert scripts, "promotion must have an entry script"
    bash = shutil.which("bash")
    assert bash, "promotion controls require bash on the test runner"
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "python3").symlink_to(sys.executable)
    gh = tmp_path / "gh"
    gh.write_text(
        f"#!{bash}\n"
        "set -eu\n"
        'printf "%s\\n" "$*" >> "$GH_CALLS"\n'
        'if [ "$EVENT_NAME" = workflow_dispatch ]; then\n'
        '  if [ "$#" -eq 2 ] && [ "$1" = api ] && '
        '[ "$2" = "repos/$REPO/pulls/$INPUT_PR_NUMBER" ]; then\n'
        '    [ "$GH_DISPATCH_PR_EXIT" -eq 0 ] || exit "$GH_DISPATCH_PR_EXIT"\n'
        '    printf "%s\\n" "$GH_DISPATCH_PR"\n'
        '  elif [ "$#" -eq 4 ] && [ "$1" = api ] && [ "$2" = --paginate ] && '
        '[ "$3" = --slurp ] && '
        '[ "$4" = "repos/$REPO/commits/$INPUT_MERGE_SHA/pulls?per_page=100" ]; then\n'
        '    [ "$GH_DISPATCH_PULLS_EXIT" -eq 0 ] || exit "$GH_DISPATCH_PULLS_EXIT"\n'
        '    printf "%s\\n" "$GH_DISPATCH_PULLS"\n'
        "  else exit 97; fi\n"
        'elif [ "$#" -eq 4 ] && [ "$1" = api ] && [ "$2" = --paginate ] && '
        '[ "$3" = --slurp ] && [ "$4" = "repos/$REPO/commits/$SHA/pulls?per_page=100" ]; then\n'
        '  printf "%s\\n" "$GH_PULLS"\n'
        'elif [ "$#" -eq 2 ] && [ "$1" = api ]; then\n'
        '  case "$2" in "repos/$REPO/pulls/"*) printf "%s\\n" "$GH_PR" ;; *) exit 97 ;; esac\n'
        "else exit 97; fi\n",
        encoding="utf-8",
    )
    gh.chmod(0o700)
    # The push path waits between association lookups. This stand-in
    # records each wait and never waits.
    sleep = tmp_path / "sleep"
    sleep.write_text(f'#!{bash}\nprintf "%s\\n" "$*" >> "$SLEEP_CALLS"\n', encoding="utf-8")
    sleep.chmod(0o700)
    script = tmp_path / "entry.bash"
    script.write_text(scripts[0], encoding="utf-8")
    output_path = tmp_path / "output"
    summary_path = tmp_path / "summary"
    calls_path = tmp_path / "calls"
    env = {
        "PATH": str(tmp_path),
        "EVENT": "push", "EVENT_NAME": "push", "REF": "refs/heads/main",
        "REPO": "owner/repo", "SHA": "a" * 40, "GH_TOKEN": "",
        "HEAD_REPO": "owner/repo", "HEAD_IS_FORK": "false",
        "ASSOCIATION": "MEMBER", "PR_AUTHOR": "member", "MERGED": "true",
        "MERGED_BY": "writer", "ALLOWED_BOTS": "dependabot[bot] pineforge-app[bot]",
        # The push actor is a person here: after three empty answers the step
        # reads no file list and refuses.
        "PUSH_ACTOR": "writer",
        "GITHUB_OUTPUT": str(output_path), "GITHUB_STEP_SUMMARY": str(summary_path),
        "GH_CALLS": str(calls_path), "GH_PULLS": json.dumps(pages),
        "SLEEP_CALLS": str(tmp_path / "sleeps"),
        "GH_PR": json.dumps(promotion_pr() if full_pr is None else full_pr),
        "INPUT_MERGE_SHA": "", "INPUT_HEAD_SHA": "", "INPUT_PR_NUMBER": "",
        "INPUT_PR_URL": "", "INPUT_MERGED_AT": "",
        "GH_DISPATCH_PR": json.dumps(promotion_pr()),
        "GH_DISPATCH_PULLS": json.dumps([[promotion_pr()]]),
        "GH_DISPATCH_PR_EXIT": "0", "GH_DISPATCH_PULLS_EXIT": "0",
        **(overrides or {}),
    }
    result = subprocess.run(
        [bash, "--noprofile", "--norc", str(script)],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=False,
    )
    rows = output_path.read_text(encoding="utf-8").splitlines() if output_path.exists() else []
    outputs = dict(row.split("=", 1) for row in rows)
    assert len(rows) == len(outputs), "promotion must not overwrite an output"
    calls = calls_path.read_text(encoding="utf-8").splitlines() if calls_path.exists() else []
    summary = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    return result, outputs, calls, summary


def assert_promotion_resolution(workflow, pages, tmp_path, expected_count):
    result, outputs, calls, summary = run_promotion_entry(workflow, pages, tmp_path)
    sleeps_path = tmp_path / "sleeps"
    sleeps = sleeps_path.read_text(encoding="utf-8").splitlines() if sleeps_path.exists() else []
    listed = [pr for page in pages for pr in page]
    if expected_count == 0 and not listed:
        # GitHub can list the PR of a fresh merge late. Only an answer that
        # lists no PR at all is looked up again: 3 lookups, 20 seconds apart.
        # After the third the step reports DEFERRED_NOT_FOUND and fails.
        sha = "a" * 40
        lookup = f"api --paginate --slurp repos/owner/repo/commits/{sha}/pulls?per_page=100"
        deferred = (
            f"DEFERRED_NOT_FOUND: no merged PR found for {sha} after 3 attempts; "
            "baseline unchanged"
        )
        got = (
            f"an empty answer must end in DEFERRED_NOT_FOUND; got {result.returncode}: "
            f"{result.stdout}{result.stderr}"
        )
        assert result.returncode == 1, got
        assert result.stdout == (
            f"::notice::No merged PR found for {sha} (attempt 1/3); retrying in 20 seconds\n"
            f"::notice::No merged PR found for {sha} (attempt 2/3); retrying in 20 seconds\n"
            f"::error title=baseline-promotion::{deferred}\n"
        ), got
        assert summary == f"baseline promotion: {deferred}\n", got
        assert outputs == {"ok": "false"} and result.stderr == "", got
        assert calls == [lookup] * 3, f"an empty answer must be looked up 3 times: {calls}"
        assert sleeps == ["20", "20"], f"an empty answer must wait 20 seconds twice: {sleeps}"
        return
    assert sleeps == [], f"an answer that lists a PR must not wait: {sleeps}"
    assert result.returncode == 0, (
        f"push resolution must exit green; got {result.returncode}: "
        f"{result.stdout}{result.stderr}"
    )
    if expected_count == 1:
        pr = promotion_pr()
        expected = {
            "merge_sha": "a" * 40, "head_sha": pr["head"]["sha"],
            "pr_number": str(pr["number"]), "pr_url": pr["html_url"],
            "merged_at": pr["merged_at"], "head_repo": "owner/repo",
            "head_is_fork": "false", "association": "MEMBER",
            "pr_author": "member", "merged_by": "writer", "ok": "true",
        }
        assert result.stdout == ""
    else:
        expected = {"ok": "false"}
        assert result.stdout == (
            f"::notice::found {expected_count} merged PRs with merge commit "
            f"{'a' * 40} and base main; skipping\n"
        ), f"resolution must defer {expected_count} matches; got {result.stdout!r}"
    assert outputs == expected, f"resolved outputs differ: {outputs}"
    assert result.stderr == "" and summary == ""
    expected_calls = [
        f"api --paginate --slurp repos/owner/repo/commits/{'a' * 40}/pulls?per_page=100",
    ]
    if expected_count == 1:
        expected_calls.append("api repos/owner/repo/pulls/17")
    assert calls == expected_calls, "resolution must read every page and only the unique PR"


@pytest.mark.parametrize("pages,count", [
    pytest.param([[]], 0, id="zero-matches"),
    pytest.param([[promotion_pr()], [promotion_pr(18)]], 2, id="two-pages-two-matches"),
    pytest.param([[promotion_pr()]], 1, id="one-match"),
    pytest.param([[promotion_pr(18, base="release")], [promotion_pr()]], 1, id="later-page-match"),
    pytest.param([[promotion_pr(merge_sha="c" * 40)]], 0, id="wrong-merge"),
    pytest.param([[promotion_pr(base="release")]], 0, id="wrong-base"),
    pytest.param([[promotion_pr(state="open")]], 0, id="open-pr"),
    pytest.param([[promotion_pr(merged_at=None)]], 0, id="unmerged-close"),
])
def test_promotion_push_resolves_exactly_one_merged_main_pr(pages, count, tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert_promotion_resolution(workflow, pages, tmp_path, count)


@pytest.mark.parametrize("replacement,pages,count", [
    # An answer that lists no PR never reaches this guard: it is looked up again.
    pytest.param("if len(matches) > 1:", [[promotion_pr(base="release")]], 0,
                 id="zero-not-deferred"),
    pytest.param("guess-nonmatching-pr", [[promotion_pr(state="open")]], 0,
                 id="zero-guessed-from-nonmatch"),
    pytest.param("if len(matches) < 1:", [[promotion_pr()], [promotion_pr(18)]], 2,
                 id="two-accepted"),
])
def test_promotion_resolver_cardinality_mutations_are_rejected(replacement, pages, count, tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert_promotion_resolution(workflow, pages, tmp_path / "control", count)
    original = "if len(matches) != 1:"
    assert workflow.count(original) == 1, "mutation must find the real cardinality guard"
    mutant = workflow.replace(
        original, "if len(matches) > 1:" if replacement == "guess-nonmatching-pr" else replacement, 1,
    )
    if replacement == "guess-nonmatching-pr":
        selection = "selected = matches[0]"
        assert mutant.count(selection) == 1
        mutant = mutant.replace(
            selection, "selected = (matches or [pr for page in pages for pr in page])[0]", 1,
        )
    with pytest.raises(AssertionError, match="push resolution must exit green|resolution must defer [02] matches"):
        assert_promotion_resolution(mutant, pages, tmp_path / "mutant", count)


def test_promotion_entry_propagates_a_deliberate_resolver_crash(tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert_promotion_resolution(workflow, [[promotion_pr()]], tmp_path / "control", 1)
    original = "              pages = json.loads("
    assert workflow.count(original) == 1
    mutant = workflow.replace(
        original, '              raise RuntimeError("deliberate resolver crash")\n' + original, 1,
    )
    result, outputs, calls, summary = run_promotion_entry(
        mutant, [[promotion_pr()]], tmp_path / "crash",
    )
    assert result.returncode != 0
    assert "RuntimeError: deliberate resolver crash" in result.stderr
    assert outputs == {} and summary == "" and len(calls) == 1


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_promotion_entry_requires_main_for_push_and_dispatch(event, tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    result, outputs, calls, summary = run_promotion_entry(
        workflow, [[promotion_pr()]], tmp_path,
        overrides={"EVENT": event, "EVENT_NAME": event, "REF": "refs/heads/topic"},
    )
    assert result.returncode == 1
    assert result.stdout == "::error title=authz::baseline promotion requires refs/heads/main\n"
    assert summary == "authz: REFUSED: baseline promotion requires refs/heads/main\n"
    assert outputs == {} and calls == [] and result.stderr == ""


def test_promotion_entry_binds_manual_dispatch_inputs(tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    pr = promotion_pr()
    result, outputs, calls, summary = run_promotion_entry(
        workflow, [], tmp_path, overrides=dispatch_overrides(pr),
    )
    assert result.returncode == 0 and result.stdout == "" and result.stderr == ""
    assert outputs == {
        "merge_sha": "a" * 40, "head_sha": pr["head"]["sha"],
        "pr_number": str(pr["number"]), "pr_url": pr["html_url"],
        "merged_at": pr["merged_at"], "ok": "true",
    }
    assert calls == [DISPATCH_PR_CALL, DISPATCH_PULLS_CALL] and summary == ""


@pytest.mark.parametrize(
    "case", DISPATCH_REJECT_CASES, ids=[case.name for case in DISPATCH_REJECT_CASES],
)
def test_promotion_entry_rejects_invalid_manual_dispatch_inputs(case, tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    overrides = dispatch_overrides()
    overrides.update(case.changes)
    result, outputs, calls, summary = run_promotion_entry(
        workflow, [], tmp_path, overrides=overrides,
    )
    assert result.returncode == 1
    assert result.stdout == f"::error title=authz::{case.refusal}\n"
    assert summary == f"authz: REFUSED: {case.refusal}\n"
    assert outputs == {} and calls == list(case.expected_calls)
    assert result.stderr == ""


@pytest.mark.parametrize("change", [
    {"number": 18}, {"state": "open"}, {"merged": False},
    {"merge_commit_sha": "c" * 40}, {"base": {"ref": "release"}},
    {"head": {"sha": "c" * 40}}, {"merged_at": "2026-10-02T00:00:00Z"},
])
def test_promotion_resolver_refuses_changed_full_pr_records(change, tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    result, outputs, calls, summary = run_promotion_entry(
        workflow, [[promotion_pr()]], tmp_path, full_pr={**promotion_pr(), **change},
    )
    assert result.returncode == 1
    assert result.stdout == "::error title=authz::resolved PR no longer matches the pushed merge\n"
    assert summary == "authz: REFUSED: resolved PR no longer matches the pushed merge\n"
    assert outputs == {} and result.stderr == "" and len(calls) == 2


CODEGEN_GATE_REQUIREMENT = r'''            runs_url="https://github.com/${{ github.repository }}/actions/runs/"
            runs=$(gh api --paginate \
              "repos/${{ github.repository }}/commits/$HEAD_SHA/check-runs?per_page=100")
            check_result=$(jq -ers '
              def run_ok:
                type == "object" and (.id | type) == "number" and (.name | type) == "string"
                and (.app | type) == "object" and (.app.id | type) == "number"
                and has("conclusion") and (.conclusion == null or (.conclusion | type) == "string");
              def page_ok:
                type == "object" and (.total_count | type) == "number"
                and (.check_runs | type) == "array" and all(.check_runs[]; run_ok);
              if length == 0 or (all(.[]; page_ok) | not)
                 or (([.[].check_runs | length] | add) as $records
                     | any(.[]; .total_count != $records)) then
                error("invalid check-runs response")
              else
                [.[].check_runs[]] | group_by([.app.id, .name]) | map(max_by(.id))
                | ([.[] | select(.name == "gate" and .conclusion == "success"
                                 and .app.slug == "github-actions")][0]) as $gate
                | [($gate.id // 0),
                   ($gate.details_url | if type == "string" and length > 0 then . else "none" end),
                   (map(select(.conclusion == "failure" or .conclusion == "cancelled"
                               or .conclusion == "timed_out" or .conclusion == "action_required")) | length)]
                | @tsv
              end
            ' <<< "$runs")
            IFS=$'\t' read -r gate_job gate_url bad <<< "$check_result"
            gate_statuses=$(gh api --paginate \
              "repos/${{ github.repository }}/commits/$HEAD_SHA/statuses?per_page=100")
            # A statuses page must be a list of objects, each with a string
            # context and a string state: a null record stops the step and is
            # never read as an absent gate. The newest gate status decides. It
            # is the reporter's only when the Actions bot created it: a gate
            # status another account wrote is never a success.
            status_result=$(jq -ers '
              def status_ok:
                type == "object" and (.context | type) == "string" and (.state | type) == "string";
              def own_report:
                (.creator | type) == "object" and .creator.login == "github-actions[bot]"
                and .creator.type == "Bot" and (.target_url | type) == "string"
                and (.target_url | length) > 0;
              if length == 0 or (all(.[]; type == "array" and all(.[]; status_ok)) | not) then
                error("invalid statuses response")
              else
                [ .[][] | select(.context == "gate") ][0]
                | if . == null then ["absent", "none"]
                  elif (own_report | not) then ["blocked", "none"]
                  elif .state == "success" then ["success", .target_url]
                  else ["blocked", "none"] end
                | @tsv
              end
            ' <<< "$gate_statuses")
            IFS=$'\t' read -r gate_status gate_target <<< "$status_result"
            # The one run a gate result names: the target of the reporter's
            # status or, with no gate status at all, the run of the legacy
            # check-run. That check-run is an Actions job, so its details URL
            # is the job URL of a run and ends with the check-run's own id.
            gate_run_id=none
            if [ "$gate_status" = success ]; then
              if [[ "$gate_target" == "$runs_url"* ]]; then
                gate_run_id=${gate_target#"$runs_url"}
              fi
            elif [ "$gate_status" = absent ] && [[ "$gate_url" == "$runs_url"* ]]; then
              gate_job_url=${gate_url#"$runs_url"}
              if [[ "$gate_job_url" =~ ^([1-9][0-9]*)/job/([1-9][0-9]*)$ ]] &&
                 [ "${BASH_REMATCH[2]}" = "$gate_job" ]; then
                gate_run_id=${BASH_REMATCH[1]}
              fi
            fi
            if [[ ! "$gate_run_id" =~ ^[1-9][0-9]*$ ]]; then
              echo "::notice::the required gate context has not succeeded on $HEAD_SHA — not green; skipping"
              echo "green=false" >> "$GITHUB_OUTPUT"; exit 0
            fi
            # The run must be the admitted workflow by its identity, not by a
            # name: this repository, the pull_request_target event and the
            # workflow file's path. gke-pr.yml sets its run title to its PR
            # and head, so the title binds the run to this merge; gate.yml is
            # the earlier workflow whose pull request runs gated older heads.
            # A run of any other file, or of either file on another event (a
            # dispatch or the schedule of the Pyodide gate), is not the gate.
            gate_run=$(gh api "repos/${{ github.repository }}/actions/runs/$gate_run_id")
            if ! jq -e --arg repo "${{ github.repository }}" --arg id "$gate_run_id" \
                --arg title "gke-pr #$PR_NUMBER $HEAD_SHA" '
              type == "object" and (.id | type) == "number" and (.id | tostring) == $id
              and (.repository | type) == "object" and .repository.full_name == $repo
              and .event == "pull_request_target"
              and ((.path == ".github/workflows/gke-pr.yml" and .display_title == $title)
                   or .path == ".github/workflows/gate.yml")
            ' <<< "$gate_run" > /dev/null; then
              echo "::warning::the gate result on $HEAD_SHA was not reported by this repository's admitted workflow run — not green; skipping"
              echo "green=false" >> "$GITHUB_OUTPUT"; exit 0
            fi
            if [ "$bad" != "0" ]; then
              echo "::notice::$bad failing check-run(s) on $HEAD_SHA — not green; skipping"
              echo "green=false" >> "$GITHUB_OUTPUT"; exit 0
            fi
'''


def assert_codegen_promotion_gate(workflow):
    promote = job_blocks(workflow)["promote"]
    step = re.search(
        r"^      - name: Confirm the gate on the PR head\n.*?(?=^      - |\Z)",
        promote, re.M | re.S,
    )
    assert step is not None, "promotion must confirm the gate on the PR head"
    assert "        id: ci\n" in step[0]
    assert "        if: steps.exacttree.outputs.ok == 'true'\n" in step[0]
    assert '          else\n' in step[0] and CODEGEN_GATE_REQUIREMENT in step[0], (
        "codegen must require its gate context and newest check-runs"
    )


def test_promotion_preserves_the_codegen_gate_context():
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert_codegen_promotion_gate(workflow)


# Each text mutation undoes one part of the pinned requirement: the gate status
# condition, the newest check-run rule, the reporter of the status, and the
# event and the workflow file of the run that a gate result names.
GATE_TEXT_MUTATIONS = {
    "missing-context": (
        'if [ "$gate_status" = success ]; then', 'if [ "$gate_status" != success ]; then',
    ),
    "old-check-runs": ("max_by(.id)", "min_by(.id)"),
    "any-reporter": ("elif (own_report | not) then", "elif false then"),
    "any-event": ('and .event == "pull_request_target"', 'and .event != ""'),
    "any-workflow-file": (
        '.path == ".github/workflows/gke-pr.yml" and', '.name == "GKE PR" and',
    ),
}


@pytest.mark.parametrize("mutation", ["removed-step", *GATE_TEXT_MUTATIONS])
def test_codegen_promotion_gate_mutations_are_rejected(mutation):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert_codegen_promotion_gate(workflow)
    if mutation == "removed-step":
        mutant, count = re.subn(
            r"^      - name: Confirm the gate on the PR head\n.*?(?=^      - |\Z)",
            "", workflow, count=1, flags=re.M | re.S,
        )
        assert count == 1
    else:
        original, changed = GATE_TEXT_MUTATIONS[mutation]
        assert workflow.count(original) == 1, f"{mutation}: the workflow must hold this text once"
        mutant = workflow.replace(original, changed, 1)
    assert mutant != workflow
    with pytest.raises(AssertionError, match="confirm the gate|require its gate context"):
        assert_codegen_promotion_gate(mutant)


# The rows below run the shipped "Confirm the gate on the PR head" script on
# the code generator's axis, with bash and the runner's own jq. Only `gh` is a
# stand-in: it prints the one page a row gives for the check-runs and for the
# statuses of the PR head and the row's record of the one workflow run it
# knows, records its calls, and exits 97 on any other call.
GATE_REPO = "owner/codegen"
GATE_HEAD = "b" * 40
GATE_PR = 17
# The run that reported the gate and its reporting job. The check-run of an
# Actions job carries the job's id.
GATE_RUN = 4242
GATE_JOB = 9001
GATE_RUNS_URL = f"https://github.com/{GATE_REPO}/actions/runs/"
CHECK_RUNS_CALL = f"api --paginate repos/{GATE_REPO}/commits/{GATE_HEAD}/check-runs?per_page=100"
STATUSES_CALL = f"api --paginate repos/{GATE_REPO}/commits/{GATE_HEAD}/statuses?per_page=100"
RUN_CALL = f"api repos/{GATE_REPO}/actions/runs/{GATE_RUN}"
ACTIONS_APP = {"id": 15368, "slug": "github-actions"}
ACTIONS_BOT = {"login": "github-actions[bot]", "type": "Bot"}
# A passed gate, reported both ways: the legacy check-run and the status.
PASSED_CHECK_RUNS = {
    "total_count": 1,
    "check_runs": [{
        "id": GATE_JOB, "name": "gate", "app": ACTIONS_APP, "conclusion": "success",
        "details_url": f"{GATE_RUNS_URL}{GATE_RUN}/job/{GATE_JOB}",
    }],
}
PASSED_STATUSES = [{
    "context": "gate", "state": "success", "creator": ACTIONS_BOT,
    "target_url": f"{GATE_RUNS_URL}{GATE_RUN}",
}]
# The run both results name: the admitted workflow's run for this PR and head.
ADMITTED_RUN = {
    "id": GATE_RUN, "name": "GKE PR", "repository": {"full_name": GATE_REPO},
    "event": "pull_request_target", "path": ".github/workflows/gke-pr.yml",
    "display_title": f"gke-pr #{GATE_PR} {GATE_HEAD}",
}


def run_codegen_gate(workflow, tmp_path, check_runs, statuses, run=None):
    """Run the gate step's own script; return its result, output lines and gh calls."""
    step = re.search(
        r"^      - name: Confirm the gate on the PR head\n.*?(?=^      - |\Z)",
        job_blocks(workflow)["promote"], re.M | re.S,
    )
    assert step is not None, "promotion must confirm the gate on the PR head"
    scripts = re.findall(r"^        run: \|\n((?:          [^\n]*\n|\n)+)", step[0], re.M)
    assert len(scripts) == 1, "the gate step must hold exactly one run script"
    # The repository name is the script's only workflow expression.
    expression = "${{ github.repository }}"
    assert set(re.findall(r"\$\{\{.*?\}\}", scripts[0])) == {expression}, (
        "the gate script must read no workflow expression but the repository name"
    )
    bash, jq = shutil.which("bash"), shutil.which("jq")
    if bash is None or jq is None:
        pytest.fail("NOT RUN: the codegen gate rows require bash and jq on the test runner")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "jq").symlink_to(jq)
    gh = bin_dir / "gh"
    gh.write_text(
        f"#!{bash}\n"
        "set -eu\n"
        'printf "%s\\n" "$*" >> "$GH_CALLS"\n'
        '[ "$#" -ge 2 ] && [ "$1" = api ] || exit 97\n'
        'if [ "$#" -eq 3 ] && [ "$2" = --paginate ]; then\n'
        '  case "$3" in\n'
        f'    "repos/{GATE_REPO}/commits/$HEAD_SHA/check-runs?per_page=100")\n'
        '      printf "%s\\n" "$GH_CHECK_RUNS" ;;\n'
        f'    "repos/{GATE_REPO}/commits/$HEAD_SHA/statuses?per_page=100")\n'
        '      printf "%s\\n" "$GH_STATUSES" ;;\n'
        "    *) exit 97 ;;\n"
        "  esac\n"
        f'elif [ "$#" -eq 2 ] && [ "$2" = "repos/{GATE_REPO}/actions/runs/{GATE_RUN}" ]; then\n'
        '  printf "%s\\n" "$GH_RUN"\n'
        "else\n"
        "  exit 97\n"
        "fi\n",
        encoding="utf-8",
    )
    gh.chmod(0o700)
    script = tmp_path / "gate.bash"
    script.write_text(
        textwrap.dedent(scripts[0]).replace(expression, GATE_REPO), encoding="utf-8",
    )
    output_path = tmp_path / "output"
    calls_path = tmp_path / "calls"
    env = {
        "PATH": str(bin_dir), "AXIS": "codegen", "HEAD_SHA": GATE_HEAD, "GH_TOKEN": "",
        "PR_NUMBER": str(GATE_PR),
        "GITHUB_OUTPUT": str(output_path), "GH_CALLS": str(calls_path),
        "GH_CHECK_RUNS": json.dumps(check_runs), "GH_STATUSES": json.dumps(statuses),
        "GH_RUN": json.dumps(ADMITTED_RUN if run is None else run),
    }
    result = subprocess.run(
        [bash, "--noprofile", "--norc", str(script)],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=False,
    )
    written = output_path.read_text(encoding="utf-8").splitlines() if output_path.exists() else []
    calls = calls_path.read_text(encoding="utf-8").splitlines() if calls_path.exists() else []
    return result, written, calls


@dataclass(frozen=True)
class GateRefusal:
    name: str
    # The one page of each answer, as GitHub would return it.
    check_runs: dict
    statuses: list
    # The error the step stops with, and every gh call it made before that.
    error: str
    calls: tuple


GATE_REFUSALS = [
    GateRefusal(
        "check-runs-page-reports-one-check-and-holds-none",
        check_runs={"total_count": 1, "check_runs": []},
        statuses=PASSED_STATUSES,
        error="invalid check-runs response",
        calls=(CHECK_RUNS_CALL,),
    ),
    GateRefusal(
        "check-runs-array-holds-only-null",
        check_runs={"total_count": 1, "check_runs": [None]},
        statuses=PASSED_STATUSES,
        error="invalid check-runs response",
        calls=(CHECK_RUNS_CALL,),
    ),
    GateRefusal(
        # The passed legacy check-run must not stand in for the unread status.
        "null-status-record",
        check_runs=PASSED_CHECK_RUNS,
        statuses=[None],
        error="invalid statuses response",
        calls=(CHECK_RUNS_CALL, STATUSES_CALL),
    ),
]


@pytest.mark.parametrize("row", GATE_REFUSALS, ids=[row.name for row in GATE_REFUSALS])
def test_codegen_promotion_gate_refuses_a_record_it_cannot_read(row, tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    # The control: the same step, given a passed gate it can read, is green.
    result, written, calls = run_codegen_gate(
        workflow, tmp_path / "control", PASSED_CHECK_RUNS, PASSED_STATUSES,
    )
    assert (result.returncode, written, calls) == (
        0, ["green=true"], [CHECK_RUNS_CALL, STATUSES_CALL, RUN_CALL],
    ), f"control: exit {result.returncode}\nstderr: {result.stderr}\n{written}\n{calls}"
    result, written, calls = run_codegen_gate(
        workflow, tmp_path / "refused", row.check_runs, row.statuses,
    )
    got = (
        f"{row.name}: exit {result.returncode}\nstdout: {result.stdout}\n"
        f"stderr: {result.stderr}\noutputs: {written}\ncalls: {calls}"
    )
    # The step stops with no verdict: it fails, and writes neither green value.
    assert result.returncode != 0, got
    assert written == [], got
    assert calls == list(row.calls), got
    assert row.error in result.stderr, got


# The latest-run rule decides the gate too: an older success no longer counts
# once a newer run of the same app and name ended another way. With no gate
# status, that check-run is the only gate there is.
NO_GATE_STATUS = []
GATE_NOT_SUCCEEDED = (
    f"::notice::the required gate context has not succeeded on {GATE_HEAD} "
    "— not green; skipping\n"
)


@pytest.mark.parametrize("conclusion", [
    pytest.param("skipped", id="newer-skipped-run-same-app-no-gate-status"),
    pytest.param("neutral", id="newer-neutral-run-same-app-no-gate-status"),
])
def test_codegen_promotion_gate_older_success_then_newer_run_is_not_green(conclusion, tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    # The control: the older successful gate check-run alone, with no gate
    # status, is green.
    result, written, calls = run_codegen_gate(
        workflow, tmp_path / "control", PASSED_CHECK_RUNS, NO_GATE_STATUS,
    )
    assert (result.returncode, written, calls) == (
        0, ["green=true"], [CHECK_RUNS_CALL, STATUSES_CALL, RUN_CALL],
    ), f"control: exit {result.returncode}\nstderr: {result.stderr}\n{written}\n{calls}"
    # The same app then reports a newer gate run that ended another way.
    older = PASSED_CHECK_RUNS["check_runs"][0]
    newer = {**older, "id": older["id"] + 1, "conclusion": conclusion}
    result, written, calls = run_codegen_gate(
        workflow, tmp_path / "newer",
        {"total_count": 2, "check_runs": [older, newer]}, NO_GATE_STATUS,
    )
    got = (
        f"a newer {conclusion} gate run: exit {result.returncode}\nstdout: {result.stdout}\n"
        f"stderr: {result.stderr}\noutputs: {written}\ncalls: {calls}"
    )
    # The step ends normally and reports not green, with its notice: the newer
    # run replaces the older success.
    assert result.returncode == 0, got
    assert written == ["green=false"], got
    assert calls == [CHECK_RUNS_CALL, STATUSES_CALL], got
    assert result.stdout == GATE_NOT_SUCCEEDED, got


# A result named `gate` is the gate only when this repository's own run of the
# admitted workflow reported it. Each row below gives the step a result that
# carries the name without that identity: the step ends normally, reports not
# green and prints its notice.
NO_CHECK_RUNS = {"total_count": 0, "check_runs": []}
GATE_NOT_REPORTED_HERE = (
    f"::warning::the gate result on {GATE_HEAD} was not reported by this repository's "
    "admitted workflow run — not green; skipping\n"
)
OTHER_RUN_CALL = f"api repos/{GATE_REPO}/actions/runs/{GATE_RUN + 1}"
# The Pyodide gate workflow has a job with the same name. Its dispatched run:
PYODIDE_DISPATCH_RUN = {
    "id": GATE_RUN, "name": "Pyodide Gate", "repository": {"full_name": GATE_REPO},
    "event": "workflow_dispatch", "path": ".github/workflows/gate.yml",
    "display_title": "Pyodide Gate",
}


def gate_check_runs(**changes):
    """The page of the passed gate check-run, with fields of that record changed."""
    return {
        "total_count": 1,
        "check_runs": [{**PASSED_CHECK_RUNS["check_runs"][0], **changes}],
    }


@dataclass(frozen=True)
class GateIdentityRow:
    name: str
    check_runs: dict
    statuses: list
    run: dict
    # What the step prints, and every gh call it makes.
    stdout: str
    calls: tuple


GATE_IDENTITY_ROWS = [
    GateIdentityRow(
        "gate-status-written-by-another-account",
        check_runs=NO_CHECK_RUNS,
        statuses=[{**PASSED_STATUSES[0], "creator": {"login": "a-maintainer", "type": "User"}}],
        run=ADMITTED_RUN,
        stdout=GATE_NOT_SUCCEEDED,
        calls=(CHECK_RUNS_CALL, STATUSES_CALL),
    ),
    GateIdentityRow(
        "gate-status-names-a-run-of-another-repository",
        check_runs=NO_CHECK_RUNS,
        statuses=[{
            **PASSED_STATUSES[0],
            "target_url": f"https://github.com/owner/other/actions/runs/{GATE_RUN}",
        }],
        run=ADMITTED_RUN,
        stdout=GATE_NOT_SUCCEEDED,
        calls=(CHECK_RUNS_CALL, STATUSES_CALL),
    ),
    GateIdentityRow(
        # The run record keeps the workflow's name: only the file differs.
        "gate-status-run-is-another-file-carrying-the-workflow-name",
        check_runs=NO_CHECK_RUNS,
        statuses=PASSED_STATUSES,
        run={**ADMITTED_RUN, "path": ".github/workflows/gke-pr-copy.yml"},
        stdout=GATE_NOT_REPORTED_HERE,
        calls=(CHECK_RUNS_CALL, STATUSES_CALL, RUN_CALL),
    ),
    GateIdentityRow(
        "gate-status-run-is-a-dispatch-of-the-admitted-file",
        check_runs=NO_CHECK_RUNS,
        statuses=PASSED_STATUSES,
        run={**ADMITTED_RUN, "event": "workflow_dispatch"},
        stdout=GATE_NOT_REPORTED_HERE,
        calls=(CHECK_RUNS_CALL, STATUSES_CALL, RUN_CALL),
    ),
    GateIdentityRow(
        "gate-status-run-title-names-another-head",
        check_runs=NO_CHECK_RUNS,
        statuses=PASSED_STATUSES,
        run={**ADMITTED_RUN, "display_title": f"gke-pr #{GATE_PR} {'c' * 40}"},
        stdout=GATE_NOT_REPORTED_HERE,
        calls=(CHECK_RUNS_CALL, STATUSES_CALL, RUN_CALL),
    ),
    GateIdentityRow(
        "gate-status-run-record-of-another-repository",
        check_runs=NO_CHECK_RUNS,
        statuses=PASSED_STATUSES,
        run={**ADMITTED_RUN, "repository": {"full_name": "owner/other"}},
        stdout=GATE_NOT_REPORTED_HERE,
        calls=(CHECK_RUNS_CALL, STATUSES_CALL, RUN_CALL),
    ),
    GateIdentityRow(
        "same-name-pyodide-gate-dispatch-job-with-no-gate-status",
        check_runs=PASSED_CHECK_RUNS,
        statuses=NO_GATE_STATUS,
        run=PYODIDE_DISPATCH_RUN,
        stdout=GATE_NOT_REPORTED_HERE,
        calls=(CHECK_RUNS_CALL, STATUSES_CALL, RUN_CALL),
    ),
    GateIdentityRow(
        "gate-check-run-of-another-app-with-no-gate-status",
        check_runs=gate_check_runs(app={"id": 7, "slug": "another-app"}),
        statuses=NO_GATE_STATUS,
        run=ADMITTED_RUN,
        stdout=GATE_NOT_SUCCEEDED,
        calls=(CHECK_RUNS_CALL, STATUSES_CALL),
    ),
    GateIdentityRow(
        # A check-run made through the API is no job: its id is not the id in
        # the job URL it points at.
        "gate-check-run-that-is-not-the-job-it-points-at-with-no-gate-status",
        check_runs=gate_check_runs(
            details_url=f"{GATE_RUNS_URL}{GATE_RUN}/job/{GATE_JOB + 5}",
        ),
        statuses=NO_GATE_STATUS,
        run=ADMITTED_RUN,
        stdout=GATE_NOT_SUCCEEDED,
        calls=(CHECK_RUNS_CALL, STATUSES_CALL),
    ),
]


@pytest.mark.parametrize(
    "row", GATE_IDENTITY_ROWS, ids=[row.name for row in GATE_IDENTITY_ROWS],
)
def test_codegen_promotion_gate_counts_only_the_admitted_workflow_run(row, tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    result, written, calls = run_codegen_gate(
        workflow, tmp_path, row.check_runs, row.statuses, row.run,
    )
    got = (
        f"{row.name}: exit {result.returncode}\nstdout: {result.stdout}\n"
        f"stderr: {result.stderr}\noutputs: {written}\ncalls: {calls}"
    )
    assert written == ["green=false"], got
    assert result.returncode == 0, got
    assert result.stdout == row.stdout, got
    assert calls == list(row.calls), got


# The same-name job must not turn a passed gate into a refusal either: a newer
# Pyodide gate job next to the reporter's status leaves the gate green, and so
# does the earlier gate workflow's own pull request run for an older head.
GATE_GREEN_ROWS = [
    pytest.param(
        {
            "total_count": 2,
            "check_runs": [
                PASSED_CHECK_RUNS["check_runs"][0],
                {
                    **PASSED_CHECK_RUNS["check_runs"][0], "id": GATE_JOB + 1,
                    "details_url": f"{GATE_RUNS_URL}{GATE_RUN + 909}/job/{GATE_JOB + 1}",
                },
            ],
        },
        PASSED_STATUSES, ADMITTED_RUN,
        id="newer-same-name-pyodide-gate-job-beside-the-reporters-status",
    ),
    pytest.param(
        PASSED_CHECK_RUNS, NO_GATE_STATUS,
        {**PYODIDE_DISPATCH_RUN, "event": "pull_request_target"},
        id="earlier-gate-workflow-pull-request-run-with-no-gate-status",
    ),
]


@pytest.mark.parametrize(("check_runs", "statuses", "run"), GATE_GREEN_ROWS)
def test_codegen_promotion_gate_is_green_for_the_admitted_workflow_run(
    check_runs, statuses, run, tmp_path,
):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    result, written, calls = run_codegen_gate(workflow, tmp_path, check_runs, statuses, run)
    got = (
        f"exit {result.returncode}\nstdout: {result.stdout}\n"
        f"stderr: {result.stderr}\noutputs: {written}\ncalls: {calls}"
    )
    # The run lookup is part of the verdict: the step asks which run reported.
    assert calls == [CHECK_RUNS_CALL, STATUSES_CALL, RUN_CALL], got
    assert (result.returncode, written, result.stdout) == (0, ["green=true"], ""), got


def test_codegen_promotion_gate_stops_when_the_reporting_run_cannot_be_read(tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    statuses = [{**PASSED_STATUSES[0], "target_url": f"{GATE_RUNS_URL}{GATE_RUN + 1}"}]
    result, written, calls = run_codegen_gate(workflow, tmp_path, NO_CHECK_RUNS, statuses)
    got = (
        f"exit {result.returncode}\nstdout: {result.stdout}\n"
        f"stderr: {result.stderr}\noutputs: {written}\ncalls: {calls}"
    )
    # The step stops with no verdict: it fails, and writes neither green value.
    assert written == [], got
    assert result.returncode != 0, got
    assert calls == [CHECK_RUNS_CALL, STATUSES_CALL, OTHER_RUN_CALL], got


def promotion_steps(workflow):
    """The promote job's steps in order, each from its dash to the next one."""
    body = job_blocks(workflow)["promote"].split("\n    steps:\n", 1)[1]
    return [step for step in re.split(r"(?m)^(?=      - )", body) if step.startswith("      - ")]


PACKAGE_INSTALL = re.compile(r"\b(?:npm (?:ci|install)|pip install)\b")
CREDENTIAL_STEP = re.compile(
    r"actions/create-github-app-token@|google-github-actions/auth@|secrets\."
)
CLOUD_CREDENTIAL_STEP = "google-github-actions/auth@"


def assert_promotion_installs_run_no_code_beside_a_credential(workflow):
    """A package install of the credential job runs no lifecycle script once a
    credential step has run, and never runs after the cloud credential step."""
    steps = promotion_steps(workflow)
    installs = [index for index, step in enumerate(steps) if PACKAGE_INSTALL.search(step)]
    credentials = [index for index, step in enumerate(steps) if CREDENTIAL_STEP.search(step)]
    cloud = [index for index, step in enumerate(steps) if CLOUD_CREDENTIAL_STEP in step]
    assert installs, "the credential job must install the campaign tooling"
    assert credentials and len(cloud) == 1, "the credential job must hold its credential steps"
    for index in installs:
        command = [line for line in steps[index].splitlines() if PACKAGE_INSTALL.search(line)]
        assert index < cloud[0], (
            f"a package install must not run after the cloud credential step: {command}"
        )
        if index > credentials[0]:
            assert all("--ignore-scripts" in line for line in command), (
                f"a package install after a credential step must run no lifecycle script: {command}"
            )


def test_promotion_install_runs_no_lifecycle_script_beside_a_credential():
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert_promotion_installs_run_no_code_beside_a_credential(workflow)


@pytest.mark.parametrize("mutation", ["lifecycle-scripts-on", "install-after-cloud-credential"])
def test_promotion_install_mutations_are_rejected(mutation):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    assert_promotion_installs_run_no_code_beside_a_credential(workflow)
    if mutation == "lifecycle-scripts-on":
        assert workflow.count("npm ci --ignore-scripts ") == 1
        mutant = workflow.replace("npm ci --ignore-scripts ", "npm ci ", 1)
        refusal = "must run no lifecycle script"
    else:
        step = re.search(
            r"^      - name: Install campaign dependencies\n.*?(?=^      - )",
            workflow, re.M | re.S,
        )
        promote_step = "      - name: Promote baseline\n"
        assert step is not None and workflow.count(promote_step) == 1
        mutant = workflow.replace(step[0], "", 1).replace(promote_step, step[0] + promote_step, 1)
        refusal = "must not run after the cloud credential step"
    assert mutant != workflow
    with pytest.raises(AssertionError, match=refusal):
        assert_promotion_installs_run_no_code_beside_a_credential(mutant)


# The proxy runs with the job's cloud credential, so its download is compared
# with a pinned sha256 before it is made executable. The rows run the shipped
# step script: `curl` is a stand-in that writes the row's bytes, and the fixed
# download path is moved under the test's own directory.
PROXY_PATH = "/tmp/cloud-sql-proxy"
PROXY_MISMATCH = "::error::cloud-sql-proxy download does not match its pinned sha256"


def proxy_step_script(workflow):
    step = re.search(
        r"^      - name: Start cloud-sql-proxy\n.*?(?=^      - |\Z)",
        job_blocks(workflow)["promote"], re.M | re.S,
    )
    assert step is not None, "promotion must start the proxy in its own step"
    scripts = re.findall(r"^        run: \|\n((?:          [^\n]*\n|\n)+)", step[0], re.M)
    assert len(scripts) == 1, "the proxy step must hold exactly one run script"
    return textwrap.dedent(scripts[0])


def test_promotion_checks_the_proxy_download_before_it_can_run():
    script = proxy_step_script(
        (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    )
    assert len(re.findall(r"^proxy_sha256=[0-9a-f]{64}$", script, re.M)) == 1, (
        "the proxy step must pin one sha256 of the download"
    )
    assert len(re.findall(r"\bcurl\b", script)) == 1, "the proxy step must download once"
    assert re.search(
        r"https://storage\.googleapis\.com/cloud-sql-connectors/cloud-sql-proxy/"
        r"v[0-9]+\.[0-9]+\.[0-9]+/cloud-sql-proxy\.linux\.amd64$",
        script, re.M,
    ), "the proxy download must name one exact release"
    check = (
        f"if ! printf '%s  %s\\n' \"$proxy_sha256\" {PROXY_PATH} "
        "| sha256sum --check --strict --status; then"
    )
    assert script.count(check) == 1, "the proxy step must compare the download with the pin"
    order = [
        script.index("curl "), script.index(check),
        script.index(f"chmod +x {PROXY_PATH}"), script.index(f"{PROXY_PATH} --port"),
    ]
    assert order == sorted(order), (
        "the download must be checked before it is made executable and before it runs"
    )


def run_proxy_step(workflow, tmp_path, pin_the_stand_in):
    """Run the proxy step's script on a stand-in download; return the result,
    the downloaded file and the file the stand-in program writes when it runs."""
    script = proxy_step_script(workflow)
    tools = {name: shutil.which(name) for name in ("bash", "sha256sum", "chmod", "sleep")}
    if None in tools.values():
        pytest.fail("NOT RUN: the proxy rows require bash, sha256sum, chmod and sleep on the test runner")
    bash = tools.pop("bash")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    for name, path in tools.items():
        (bin_dir / name).symlink_to(path)
    download = tmp_path / "cloud-sql-proxy"
    started = tmp_path / "started"
    # The stand-in program records that it ran, then exits.
    program = f"#!{bash}\nprintf started > {shlex.quote(str(started))}\n"
    curl = bin_dir / "curl"
    curl.write_text(
        f"#!{bash}\n"
        "set -eu\n"
        '[ "$#" -eq 3 ] && [ "$1" = -fsSLo ] || exit 97\n'
        'printf "%s" "$PROXY_PROGRAM" > "$2"\n',
        encoding="utf-8",
    )
    curl.chmod(0o700)
    assert script.count(PROXY_PATH) >= 3, "the proxy step must use its one download path"
    script = script.replace(PROXY_PATH, str(download))
    if pin_the_stand_in:
        digest = hashlib.sha256(program.encode("utf-8")).hexdigest()
        script, count = re.subn(
            r"^proxy_sha256=[0-9a-f]{64}$", f"proxy_sha256={digest}", script, flags=re.M,
        )
        assert count == 1, "the proxy step must pin one sha256 of the download"
    path = tmp_path / "proxy.bash"
    path.write_text(script, encoding="utf-8")
    result = subprocess.run(
        [bash, "--noprofile", "--norc", str(path)], cwd=tmp_path,
        env={"PATH": str(bin_dir), "PROXY_PROGRAM": program},
        capture_output=True, text=True, check=False,
    )
    return result, download, started


def test_promotion_never_runs_a_proxy_download_that_differs_from_its_pin(tmp_path):
    workflow = (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8")
    # The shipped pin is not the stand-in's: the step stops before the file
    # is executable, and the stand-in program never runs.
    result, download, started = run_proxy_step(workflow, tmp_path / "differs", False)
    got = f"differs: exit {result.returncode}\nstdout: {result.stdout}\nstderr: {result.stderr}"
    assert PROXY_MISMATCH in result.stderr, got
    assert result.returncode == 1, got
    assert download.exists() and not download.stat().st_mode & 0o111, got
    assert not started.exists(), got
    # The control: the same bytes, once the pin is theirs, pass the check and
    # are made executable.
    result, download, started = run_proxy_step(workflow, tmp_path / "control", True)
    got = f"control: exit {result.returncode}\nstdout: {result.stdout}\nstderr: {result.stderr}"
    assert PROXY_MISMATCH not in result.stderr, got
    assert download.stat().st_mode & 0o111, got


# CONTRIBUTING describes the promotion workflow to contributors: its triggers,
# its guard and what its credential job requires are read from the workflow.
CONTRIBUTING = WORKFLOWS.parent.parent / "CONTRIBUTING.md"


def assert_contributing_describes_the_promotion_workflow(text, workflow):
    start = "`promote-baseline.yml` runs"
    assert text.count(start) == 1, "CONTRIBUTING must say once when promote-baseline.yml runs"
    section = start + text.split(start, 1)[1].split("\nApp-token minting jobs", 1)[0]
    plain = " ".join(section.split())
    trigger = workflow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert re.findall(r"^  ([a-z_]+):", trigger, re.M) == ["push", "workflow_dispatch"]
    assert "runs on pushes to `main` and on `workflow_dispatch` from `main`" in plain, (
        "CONTRIBUTING must name the promotion workflow's triggers"
    )
    assert "pull_request_target` closes" not in plain and "pull request close" not in plain, (
        "CONTRIBUTING must not describe a pull request close trigger"
    )
    guard = job_blocks(workflow)["promote-guard"]
    assert_guard_permissions(guard)
    assert "holds only `contents: read` and `pull-requests: read`" in plain, (
        "CONTRIBUTING must state the guard's permissions"
    )
    assert "empty job permissions" not in plain
    for claim, held in (
        ("without package lifecycle scripts", "npm ci --ignore-scripts " in workflow),
        ("against a pinned sha256", "sha256sum --check --strict --status" in workflow),
        ("`gke-pr.yml` on `pull_request_target`", '.path == ".github/workflows/gke-pr.yml"' in workflow),
    ):
        assert held and claim in plain, f"CONTRIBUTING and the workflow must agree: {claim}"


def test_contributing_describes_the_promotion_workflow():
    assert_contributing_describes_the_promotion_workflow(
        CONTRIBUTING.read_text(encoding="utf-8"),
        (WORKFLOWS / "promote-baseline.yml").read_text(encoding="utf-8"),
    )
