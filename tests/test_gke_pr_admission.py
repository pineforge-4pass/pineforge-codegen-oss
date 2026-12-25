"""Main-owned, stdlib-only PR admission checker and its executable controls.

The hosted workflow invokes this file with -I; pytest imports its controls.
Head workflow blobs are data. No head Python, action or shell is executed.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import textwrap


POD_JOBS = {"workflow-lint", "package-files", "pytest", "differential"}
TEST_POD_JOBS = {"workflow-lint", "package-files", "pytest"}
POD_RUNNER = "ubuntu-24.04"
PYTEST_SHARDS = 4
WORKFLOW_SHARDS = 15  # The checked-in workflows run fifteen parts; ten stays admitted.
BALANCED_SHARDS = {10, 15}
ENGINE_BUILDS = {"build-engine-main": "engine", "build-reference-engine": "reference-engine"}
SHARED_CHECKS = ".github/workflows/native-checks.yml"
PR_CHECKS_CALL = """    needs: [admit]
    if: ${{ needs.admit.outputs.allowed == 'true' && needs.admit.outputs.native_checks == 'true' }}
    permissions: {contents: read}
    uses: ./.github/workflows/native-checks.yml
    with:
      head_sha: ${{ needs.admit.outputs.head_sha }}
"""
PUSH_CHECKS_CALL = """    needs: [authz, changes]
    if: needs.changes.outputs.code == 'true'
    uses: ./.github/workflows/native-checks.yml
    with:
      head_sha: ${{ github.sha }}
"""
CHECKS_DIFF = r"""# Only a clean three-dot diff can skip native checks.
code=true
if git diff --quiet --no-ext-diff --no-textconv --no-renames --ignore-submodules=none \
  "$PR_BASE...$PR_HEAD" -- pineforge_codegen/ tests/; then
  code=false
fi
echo "code=$code" >> "$GITHUB_OUTPUT"
"""
MAIN_EVENT = ("github.ref == 'refs/heads/main' && "
              "(github.event_name == 'push' || github.event_name == 'workflow_dispatch')")
BOTS = {"dependabot[bot]", "pineforge-app[bot]"}
CHECKER = "python3 -I tests/test_gke_pr_admission.py"
PYTEST_COMMAND = "python -m pytest -q -n auto -rs --junitxml=pytest-results.xml"
# With the engine, a part compiles for an hour and fills the runner's disk with its builds.
# Main may cut Python 3.12 finer than the other versions. The finer cut also drops what a
# passed test built, and prints the disk behind the tests.
ENGINE_SHARDS = 40
ENGINE_PYTEST_COMMAND = PYTEST_COMMAND.replace(
    " --junitxml", " -o tmp_path_retention_policy=failed -o tmp_path_retention_count=1 --junitxml")
DISK_STEP = """      - name: Print the disk that is left
        if: always()
        run: df -h /
"""
TRIGGER = """on:
  pull_request_target:
    branches: [main]
    types: [opened, synchronize, reopened, ready_for_review, converted_to_draft]
"""
SHA = re.compile(r"[0-9a-f]{40}")
NATIVE_WORKFLOW = ".github/workflows/engine-main-touched.yml"
NATIVE_DRIVER = "scripts/ci_engine_main_touched.py"
APPROVED_NATIVE_DRIVER_SHA256 = "a708705d02bd80e6714e20c16310f737756b18a961a4ea435582c5c8577812f8"
NATIVE_CALL = """    needs: [admit]
    if: ${{ needs.admit.outputs.allowed == 'true' }}
    # Permission ceiling for the shared workflow's dispatch-only publisher.
    # Its changes/native execution jobs explicitly reduce to contents: read.
    permissions: {contents: read, actions: read, checks: write}
    uses: ./.github/workflows/engine-main-touched.yml
    with:
      codegen_base_ref: ${{ needs.admit.outputs.base_sha }}
      codegen_head_ref: ${{ needs.admit.outputs.head_sha }}
      definition: ${{ github.sha }}
      workers: "8"
"""
# The docs-only route: admit runs the base copy of the docs rule on the bound
# base and head (head commit as git data only) and publishes docs_only. On a
# docs-only head the four pod legs and test-check are skipped, and gate
# accepts exactly that. Without the docs output every head runs every leg.
# The step fails open: the rule writes to its own temporary file, and only its
# exit 0 with the exact line docs_only=true there publishes true; any error
# publishes false, so a code head still runs every leg.
DOCS_COMMAND = "\n".join([
    "docs_only=false",
    'if verdict="$(mktemp)" \\',
    '  && GITHUB_OUTPUT="$verdict" node .github/pineforge/ci/codegen-docs-check.mjs . "$BASE_SHA" "$HEAD_SHA" \\',
    "  && grep -qx 'docs_only=true' \"$verdict\"; then",
    "  docs_only=true",
    "fi",
    'echo "docs_only=$docs_only" >> "$GITHUB_OUTPUT"',
])
DOCS_OUTPUT = "${{ steps.docs.outputs.docs_only }}"
POD_GUARD = "${{ needs.admit.outputs.allowed == 'true' }}"
DOCS_POD_GUARD = "${{ needs.admit.outputs.allowed == 'true' && needs.admit.outputs.docs_only != 'true' }}"
DOCS_TEST_CHECK_GUARD = "${{ always() && needs.admit.outputs.docs_only != 'true' }}"
DOCS_DESCRIPTION = "docs-only preflight+docs; no sweep"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def gh_json(endpoint):
    result = subprocess.run(
        ["gh", "api", endpoint], check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def authorize(env, api=gh_json):
    repo = env["REPO"]
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "invalid repository")
    require(env["HEAD_REPO"] == repo, "head repository differs")
    require(env["HEAD_IS_FORK"] == "false", "pull request is a fork")
    require(env["DRAFT"] == "false", "pull request is a draft")
    require(env["BASE_REF"] == "main", "base is not main")
    for key in ("BASE_SHA", "HEAD_SHA"):
        require(SHA.fullmatch(env[key]), f"invalid {key} SHA")
    require(re.fullmatch(r"[1-9][0-9]*", env["PR_NUMBER"]), "invalid PR number")
    for key in ("PR_AUTHOR", "TRIGGERING_ACTOR", "ACTOR"):
        login = env[key]
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*(?:\[bot\])?", login), "invalid actor login")
        if login not in BOTS:
            permission = api(f"repos/{repo}/collaborators/{login}/permission")
            require(isinstance(permission, dict) and permission.get("permission") in {
                "admin", "maintain", "write",
            }, f"{login} does not have write permission")
    live = api(f"repos/{repo}/pulls/{env['PR_NUMBER']}")
    require(live["state"] == "open", "live pull request is not open")
    require(live["draft"] is False, "live pull request is a draft")
    require(live["head"]["sha"] == env["HEAD_SHA"], "live head differs from the event")
    require(live["base"]["ref"] == "main", "live base is not main")
    require(live["head"]["repo"]["full_name"] == repo
            and live["head"]["repo"]["fork"] is False, "live repository differs or is a fork")
    return env["BASE_SHA"], env["HEAD_SHA"]


def authorize_proof(env, api=gh_json):
    """Dispatch grants no status-writing authority and accepts public inputs only."""
    repo = env["REPO"]
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "invalid repository")
    for key in ("BASE_SHA", "HEAD_SHA", "DEFINITION_SHA"):
        require(SHA.fullmatch(env[key]), f"invalid {key} SHA")
    require(env.get("SOURCE_EVENT", "pull_request") in {"pull_request", "push_main"},
            "invalid proof source event")
    for key in ("ACTOR", "TRIGGERING_ACTOR"):
        login = env[key]
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*(?:\[bot\])?", login), "invalid actor login")
        if login not in BOTS:
            permission = api(f"repos/{repo}/collaborators/{login}/permission")
            require(isinstance(permission, dict) and permission.get("permission") in {
                "admin", "maintain", "write",
            }, f"{login} does not have write permission")
    require(api(f"repos/{repo}").get("private") is False, "proof repository is not public")
    for key in ("BASE_SHA", "HEAD_SHA"):
        if key == "BASE_SHA" and env[key] == "0" * 40 and env.get("SOURCE_EVENT") == "push_main":
            continue
        require(api(f"repos/{repo}/commits/{env[key]}").get("sha") == env[key],
                f"public {key} commit differs")


def authorize_push(env):
    """Bind the immutable event; a later main tip is deliberately not queried."""
    require(env["EVENT"] == "push" and env["REF"] == "refs/heads/main",
            "native push admission requires main")
    require(env["DELETED"] == "false", "deleted main is not a testable push")
    for key in ("BASE_SHA", "HEAD_SHA", "EVENT_SHA", "DEFINITION_SHA"):
        require(SHA.fullmatch(env[key]), f"invalid {key} SHA")
    require(env["HEAD_SHA"] != "0" * 40, "push has no tested head")
    require(env["HEAD_SHA"] == env["EVENT_SHA"] == env["DEFINITION_SHA"],
            "push event, tested head and definition differ")
    repo = env["REPO"]
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "invalid repository")
    # GitHub already authorized this protected-main push. Run every event,
    # including app/bot pushes; a later collaborator snapshot cannot suppress
    # native execution. PR and write-capable dispatch retain their actor checks.


def create_native_check(repo, payload):
    """Only the isolated publisher calls the checks write API."""
    result = subprocess.run(
        ["gh", "api", "--method", "POST", f"repos/{repo}/check-runs", "--input", "-"],
        input=json.dumps(payload), check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def report_native_check(env, api=gh_json, create=create_native_check):
    """Publish a source check from this attempt's actual completed native job."""
    require(env["EVENT"] == "workflow_dispatch", "historical publication requires dispatch")
    require(env["REF"].startswith("refs/heads/"), "proof definition must be a published branch")
    authorize_proof(env, api)
    for key in ("RUN_ID", "RUN_ATTEMPT"):
        require(re.fullmatch(r"[1-9][0-9]*", env[key]), f"invalid {key}")
    require(env["SERVER_URL"] == "https://github.com", "unexpected GitHub server")
    needs = json.loads(env["NEEDS"])
    require(isinstance(needs, dict) and set(needs) == {"changes", "native"},
            "native publication dependencies differ")
    decision, native = needs["changes"], needs["native"]
    require(isinstance(decision, dict) and decision.get("result") == "success"
            and isinstance(native, dict), "native decision did not succeed")
    outputs = decision.get("outputs", {})
    require(isinstance(outputs, dict) and outputs.get("native") == "true"
            and outputs.get("base") == env["BASE_SHA"] and outputs.get("head") == env["HEAD_SHA"]
            and outputs.get("definition") == env["DEFINITION_SHA"]
            and outputs.get("source_event") == env["SOURCE_EVENT"]
            and outputs.get("mode") == (
                "full" if env["SOURCE_EVENT"] == "push_main" else "touched"
            )
            and isinstance(outputs.get("tree"), str) and SHA.fullmatch(outputs["tree"])
            and isinstance(outputs.get("plan"), str)
            and re.fullmatch(r"[0-9a-f]{64}", outputs["plan"]),
            "native publication source/decision binding differs")
    prefix = f"repos/{env['REPO']}/actions/runs/{env['RUN_ID']}/attempts/{env['RUN_ATTEMPT']}"
    run = api(prefix)
    require(type(run.get("id")) is int and type(run.get("run_attempt")) is int
            and run.get("id") == int(env["RUN_ID"])
            and run.get("run_attempt") == int(env["RUN_ATTEMPT"])
            and run.get("event") == "workflow_dispatch"
            and run.get("head_sha") == env["DEFINITION_SHA"]
            and run.get("head_branch") == env["REF"].removeprefix("refs/heads/")
            and run.get("path") == NATIVE_WORKFLOW
            and run.get("repository", {}).get("full_name") == env["REPO"],
            "native workflow run/definition binding differs")
    jobs_seen = []
    total = None
    for page in range(1, 101):
        response = api(f"{prefix}/jobs?per_page=100&page={page}")
        require(isinstance(response.get("jobs"), list)
                and type(response.get("total_count")) is int, "unreadable native job inventory")
        if total is None:
            total = response["total_count"]
        require(response["total_count"] == total and 0 <= total <= 10000,
                "native job inventory changed or exceeds bounds")
        jobs_seen.extend(response["jobs"])
        if len(jobs_seen) >= total:
            break
        require(bool(response["jobs"]), "incomplete native job inventory")
    require(len(jobs_seen) == total, "incomplete native job inventory")
    matches = [job for job in jobs_seen if job.get("name") == "Engine main native"]
    require(len(matches) == 1, "native execution job is missing or ambiguous")
    job = matches[0]
    require(type(job.get("id")) is int and job["id"] > 0, "invalid native job ID")
    details = (f"{env['SERVER_URL']}/{env['REPO']}/actions/runs/{env['RUN_ID']}"
               f"/job/{job['id']}")
    require(type(job.get("run_id")) is int and job.get("run_id") == int(env["RUN_ID"])
            and job.get("head_sha") == env["DEFINITION_SHA"]
            and job.get("status") == "completed" and job.get("html_url") == details,
            "native job attempt/definition/details binding differs")
    state = native.get("result")
    actual = job.get("conclusion")
    require((state == actual and state in {"success", "failure", "cancelled"})
            or (state == "failure" and actual in {"timed_out", "startup_failure", "action_required"}),
            "native job result differs from completed GitHub job")
    execution = native.get("outputs", {})
    require(isinstance(execution, dict), "malformed native execution outputs")
    expected_mode = outputs["mode"]
    ordinary = (
        execution.get("completed_plan") == outputs["plan"]
        and execution.get("audit_errors") == "0"
        and execution.get("execution_mode") == expected_mode
        and isinstance(execution.get("inventory"), str)
        and re.fullmatch(r"[0-9a-f]{64}", execution["inventory"]) is not None
        and all(isinstance(execution.get(key), str) and SHA.fullmatch(execution[key])
                for key in ("engine_sha", "engine_tree"))
        and execution.get("pytest_exit") in {"0", "1", "2", "3", "4", "5"}
        and all(execution.get(f"construction_{legacy}") in {"passed", "failed"}
                for legacy in ("false", "true"))
    )
    if state == "success":
        require(ordinary and execution.get("pytest_exit") == "0"
                and execution.get("audit_errors") == "0"
                and execution.get("coverage_complete") == "true"
                and execution.get("executed_plan") == outputs["plan"]
                and (expected_mode != "full" or (
                    execution.get("full_success") == "true"
                    and execution.get("full_executed_plan") == outputs["plan"]
                ))
                and all(execution[f"construction_{legacy}"] == "passed"
                        for legacy in ("false", "true")),
                "successful native job lacks bound ordinary execution")
        conclusion = "success"
    elif state == "cancelled":
        conclusion = "cancelled"
    else:
        conclusion = "failure" if ordinary else "action_required"
    # Failure summaries report observed outcomes; they never label setup failure
    # as assertion RED or infer the expected result from the selected source SHA.
    observed = {
        "definition_sha": env["DEFINITION_SHA"], "source_event": env["SOURCE_EVENT"],
        "codegen_before": env["BASE_SHA"], "codegen_sha": env["HEAD_SHA"],
        "codegen_tree": outputs["tree"], "plan": outputs["plan"],
        "mode": expected_mode, "inventory": execution.get("inventory"),
        "engine_sha": execution.get("engine_sha"), "engine_tree": execution.get("engine_tree"),
        "coverage_complete": execution.get("coverage_complete"),
        "full_success": execution.get("full_success"),
        "full_executed_plan": execution.get("full_executed_plan"),
        "audit_errors": execution.get("audit_errors"),
        "native_job_result": actual, "ordinary_execution": ordinary,
        "pytest_exit": execution.get("pytest_exit"),
        "construction_false": execution.get("construction_false"),
        "construction_true": execution.get("construction_true"),
        "note": "Read native identity/build/audit logs; setup or incomplete execution is not assertion evidence.",
    }
    payload = {
        "name": "engine-main-native-source", "head_sha": env["HEAD_SHA"],
        "status": "completed", "conclusion": conclusion, "details_url": details,
        "external_id": f"native:{env['RUN_ID']}:{env['RUN_ATTEMPT']}:{job['id']}",
        "output": {"title": "Engine main native source execution",
                   "summary": "```json\n" + json.dumps(observed, indent=2) + "\n```"},
    }
    posted = create(env["REPO"], payload)
    require(type(posted.get("id")) is int, "native check creation returned no ID")
    check = api(f"repos/{env['REPO']}/check-runs/{posted['id']}")
    require(all(check.get(key) == payload[key] for key in (
        "name", "head_sha", "status", "conclusion", "details_url", "external_id",
    )), "created native check does not bind the requested source/result")
    print(json.dumps({key: check.get(key) for key in (
        "id", "head_sha", "conclusion", "details_url", "html_url",
    )}, sort_keys=True), flush=True)
    return check


def safe_path(path):
    """Reject credential names and symlinks before following any local input."""
    path = Path(path)
    parts = path.parts
    name = "/".join(parts)
    require(not any(part in {".ssh", ".aws", ".codex"} or part.endswith(".env")
                    for part in parts)
            and ".config/zsh/keys" not in name
            and ".config/pineforge" not in name, f"protected path refused: {path}")
    require(".." not in parts, f"unsafe path refused: {path}")
    for parent in reversed((path, *path.parents)):
        require(not parent.is_symlink(), f"symlink path refused: {parent}")
    return path


def read_sources(root, paths):
    paths = list(paths)
    print("Files to read: " + json.dumps([str(Path(root) / p) for p in paths]), flush=True)
    checked = [(p, safe_path(Path(root) / p)) for p in paths]
    return {p: workflow_text(path.read_bytes()) for p, path in checked}


def workflow_paths(root):
    root = Path(root)
    directory = safe_path(Path(root) / ".github/workflows")
    print(f"Directory to list: {directory}", flush=True)
    paths = [str(p.relative_to(root)) for p in sorted(directory.iterdir())
             if p.suffix in {".yml", ".yaml"}]
    pending = [safe_path(root / ".github/actions")]
    while pending:
        directory = pending.pop()
        print(f"Directory to inspect: {directory}", flush=True)
        if not directory.exists():
            continue
        for child in sorted(directory.iterdir()):
            child = safe_path(child)
            if child.is_dir():
                pending.append(child)
            else:
                paths.append(str(child.relative_to(root)))
    paths.extend([".github/actionlint.yaml", "package.json", NATIVE_DRIVER])
    print("Files to read: " + json.dumps([str(root / p) for p in paths]), flush=True)
    return paths


def select_blobs(tree):
    require(isinstance(tree, dict) and tree.get("truncated") is False, "head tree is truncated or unreadable")
    require(isinstance(tree.get("tree"), list), "head tree entries are unreadable")
    kept = []
    for entry in tree["tree"]:
        require(isinstance(entry, dict) and isinstance(entry.get("path"), str), "unreadable tree path")
        path = entry["path"]
        if not (path in {".github/actionlint.yaml", "package.json", NATIVE_DRIVER} or path.startswith((
                ".github/workflows/", ".github/actions/"))):
            continue
        if entry.get("type") == "tree":
            continue
        require(entry.get("type") == "blob", f"unsupported entry type: {path!r}")
        require(entry.get("mode") in {"100644", "100755"}, f"unsupported mode: {path!r}")
        parts = path.split("/")
        require(all(re.fullmatch(r"[A-Za-z0-9._-]+", p) and p not in {".", ".."}
                    for p in parts), f"unsafe tree path: {path!r}")
        # This checks names only; no path from the API is opened here.
        require(not any(p in {".ssh", ".aws", ".codex"} or p.endswith(".env") for p in parts)
                and ".config/zsh/keys" not in path
                and ".config/pineforge" not in path, f"protected path refused: {path!r}")
        size = entry.get("size")
        require(type(size) is int and size >= 0, f"unreadable tree size: {path!r}")
        require(size <= 1024 * 1024, f"file exceeds 1 MiB: {path!r}")
        require(isinstance(entry.get("sha"), str) and SHA.fullmatch(entry["sha"]), "invalid blob SHA")
        kept.append(entry)
    require(len(kept) <= 100, "head workflow count exceeds 100")
    require(sum(e["size"] for e in kept) <= 4 * 1024 * 1024, "head workflows exceed 4 MiB")
    return kept


def decode_blob(entry, response):
    require(response.get("encoding") == "base64" and isinstance(response.get("content"), str),
            "unreadable blob encoding")
    data = base64.b64decode("".join(response["content"].split()), validate=True)
    require(len(data) == entry["size"], "blob length differs from tree")
    return data


def workflow_text(data):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("workflow is not UTF-8") from error
    require(len(data) <= 1024 * 1024, "workflow exceeds 1 MiB")
    return text


def strip_comment(value):
    quote = None
    index = 0
    while index < len(value):
        if value.startswith("${{", index) and quote is None:
            end = value.find("}}", index + 3)
            index = len(value) if end < 0 else end + 2
            continue
        char = value[index]
        if quote:
            if quote == '"' and char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or value[index - 1].isspace()):
            return value[:index].rstrip()
        index += 1
    return value.rstrip()


def yaml_records(text):
    """Conservative YAML structure scanner; actionlint is the syntax parser.

    Refuse unsupported structure instead of interpreting it differently from
    GitHub. Block scalar contents are code/data, not YAML routing keys.
    """
    require(len(text.split("\n")) <= 20001, "workflow line count exceeds 20000")
    require(not any(
        c in "\ufeff\u0085\u2028\u2029" or "\u202a" <= c <= "\u202e"
        or "\u2066" <= c <= "\u2069" or (ord(c) < 32 and c not in "\n\t")
        for c in text.replace("\r\n", "\n")
    ), "unsupported control character")
    records, stack, seen = [], [], set()
    scalar_indent = None
    for number, raw in enumerate(text.replace("\r\n", "\n").split("\n"), 1):
        require(len(raw) <= 4096, "workflow line length exceeds 4096")
        leading = re.match(r"[ \t]*", raw)[0]
        require("\t" not in leading, "tab indentation is refused")
        indent, line = len(leading), raw[len(leading):]
        if scalar_indent is not None:
            if line and indent <= scalar_indent:
                scalar_indent = None
            else:
                continue
        if not line or line.startswith("#"):
            continue
        require(indent // 2 <= 40, "workflow structure depth exceeds 40")
        require(not line.startswith(("---", "...")), "YAML document marker refused")
        require(not line.startswith(("?", "- ?")), "explicit YAML key refused")
        match = re.fullmatch(
            r"""(?P<item>-\s+)?(?P<key>"(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[A-Za-z_][A-Za-z0-9_-]*|<<)\s*:(?P<value>.*)""",
            line,
        )
        if not match:
            # Only scalar sequence items are allowed outside key:value lines.
            require(line.startswith("- ") and not any(c in line[2:] for c in "{}"),
                    "unsupported YAML structure")
            value = strip_comment(line[2:]).strip()
            while stack and stack[-1][0] >= indent:
                stack.pop()
            stack.append((indent, f"@item{number}"))
            key = ""
        else:
            key = match["key"].strip("'\"")
            require("\\" not in match["key"], "escaped YAML key refused")
            require(key != "<<", "YAML merge key refused")
            if match["item"]:
                while stack and stack[-1][0] >= indent:
                    stack.pop()
                stack.append((indent, f"@item{number}"))
            else:
                while stack and stack[-1][0] >= indent:
                    stack.pop()
            scope = tuple(item[1] for item in stack)
            require((scope, key) not in seen, f"duplicate YAML key: {key}")
            seen.add((scope, key))
            stack.append((indent + (2 if match["item"] else 0), key))
            value = strip_comment(match["value"]).strip()
            records.append((indent, key, value))
        visible = re.sub(r"\$\{\{.*?\}\}", "", value)
        visible = re.sub(r""""(?:\\.|[^"\\])*"|'(?:''|[^'])*'""", "", visible)
        require(not re.search(r"(?:^|[\[{,:])\s*[&*!]", visible),
                "YAML anchor, alias or tag refused")
        flow_depth = 0
        for char in visible:
            if char in "[{":
                flow_depth += 1
            elif char in "]}":
                flow_depth -= 1
            require(indent // 2 + flow_depth <= 40, "workflow flow depth exceeds 40")
        if key == "permissions" and value.startswith(("{", "[")):
            require(re.fullmatch(r"\{\s*(?:[a-z-]+:\s*[a-z]+(?:,\s*[a-z-]+:\s*[a-z]+)*)?\s*\}", value),
                    "permissions must be a plain flow mapping")
            names = re.findall(r"([a-z-]+):", value)
            require(len(names) == len(set(names)), "duplicate permissions")
        elif key == "runs-on":
            require(re.fullmatch(r"(?:ubuntu-(?:latest|24\.04)|gke-[0-9]+cpu-[0-9]+gb-amd64)", value),
                    "every runner must be a bare literal scalar")
        elif key in {"uses", "environment", "secrets", "container"}:
            require(not value.startswith(("[", "{")), f"{key} flow value refused")
        if key == "uses":
            require(re.fullmatch(r"[A-Za-z0-9_./@-]+", value), "uses must be a plain literal reference")
            if value.startswith("./"):
                parts = value[2:].split("/")
                require(value.startswith(("./.github/actions/", "./.github/workflows/"))
                        and all(p not in {"", ".", "..", ".ssh", ".aws", ".codex"}
                                and not p.endswith(".env") for p in parts)
                        and ".config/zsh/keys" not in value
                        and ".config/pineforge" not in value,
                        "protected or unsafe local action reference")
        if value.startswith(("|", ">")):
            scalar_indent = indent + (2 if match and match["item"] else 0)
    return records


def jobs(text):
    require("\njobs:\n" in text, "workflow has no block jobs")
    body = text.split("\njobs:\n", 1)[1]
    matches = list(re.finditer(r"^  ([A-Za-z0-9_-]+):\s*$", body, re.M))
    require(bool(matches) and len(matches) == len(re.findall(r"^  [^\s#][^\n]*$", body, re.M)),
            "workflow jobs must all use plain block structure")
    return {m[1]: body[m.end():matches[i + 1].start() if i + 1 < len(matches) else len(body)]
            for i, m in enumerate(matches)}


def value_at(text, indent, key):
    values = [v for depth, k, v in yaml_records(text) if depth == indent and k == key]
    require(len(values) == 1, f"expected one {key}")
    return values[0]


def runs(body, key="run"):
    result = []
    lines = body.splitlines()
    index = 0
    while index < len(lines):
        match = re.match(r"^( *)(- )?" + re.escape(key) + r": (.*)$", lines[index])
        if not match:
            index += 1
            continue
        key_indent = len(match[1]) + (2 if match[2] else 0)
        if match[3] == "|":
            end = index + 1
            while end < len(lines) and (
                not lines[end] or len(lines[end]) - len(lines[end].lstrip(" ")) > key_indent
            ):
                end += 1
            result.append(textwrap.dedent("\n".join(lines[index + 1:end])).strip())
            index = end
        else:
            result.append(match[3])
            index += 1
    return result


def is_pytest_junit_upload(step):
    """Recognize the complete upload schema and refuse unrecorded YAML lines."""
    records = yaml_records(step)
    content = [line for line in step.splitlines()
               if line.strip() and not line.lstrip().startswith("#")]
    return len(content) == len(records) and records == [
        (6, "name", "Retain pytest diagnostics"),
        (8, "if", "always()"),
        (8, "uses", "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"),
        (8, "with", ""),
        (10, "name", "pytest-${{ matrix.python-version }}-shard-${{ matrix.shard }}-${{ github.run_attempt }}"),
        (10, "path", "pytest-results.xml"),
        (10, "if-no-files-found", "error"),
    ]


def engine_cache_steps(directory):
    """The cache identity is the checkout action's full resolved commit, never a ref."""
    main = directory == "engine"
    ref = "main" if main else "5718c5dc05086fc5b66b4cb565617efe837131e3"
    checkout = f"""      - id: engine
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          repository: pineforge-4pass/pineforge-engine
          ref: {ref}
          fetch-depth: {1 if main else 0}
          path: {directory}
          persist-credentials: false
"""
    inputs = (
        "        with:\n"
        f"          path: {directory}.tar.zst\n"
        f"          key: linux-x64-release-{directory}-v1-" + "${{ steps.engine.outputs.commit }}\n"
    )
    restore = (
        "      - id: restore\n"
        "        uses: actions/cache/restore@5a3ec84eff668545956fd18022155c47e93e2684\n"
    ) + inputs
    save = (
        "      - uses: actions/cache/save@5a3ec84eff668545956fd18022155c47e93e2684\n"
        f"        if: steps.restore.outputs.cache-hit != 'true' && {MAIN_EVENT}\n"
    ) + inputs
    return checkout, restore, save


# The engine tests replay prices that the corpus's own script loads from the exchange. One run of main
# loads them and keeps the finished files, the other jobs take that copy. The script knows the sum of
# each file. So the copy goes by the sum of the script, and the script runs right behind each restore:
# it stops at a file that differs and loads one that is missing. No step reads a price before that.
PRICE_FILES = "ohlcv_ETH-USDT-USDT_1m.csv binance_btcusdt_1h_2024_jan_feb.csv"
PRICES_NOT_KEPT = f"        if: steps.prices.outputs.cache-hit != 'true' && {MAIN_EVENT}\n"


def price_cache_inputs(script):
    return ("        with:\n"
            "          path: .native/prices\n"
            "          key: corpus-prices-v1-${{ hashFiles('" + script + "') }}\n")


PRICE_BUILD_STEPS = (
    "      - id: prices\n"
    "        uses: actions/cache/restore@5a3ec84eff668545956fd18022155c47e93e2684\n"
    + price_cache_inputs("fetch_prices.py")
    + "          lookup-only: true\n"
    "      - name: Load the prices once for every part\n"
    + PRICES_NOT_KEPT
    + "        run: |\n"
    f"          python3 -I fetch_prices.py .native/prices {PRICE_FILES}\n"
    "          rm -r .native/prices/archive\n"
    "      - uses: actions/cache/save@5a3ec84eff668545956fd18022155c47e93e2684\n"
    + PRICES_NOT_KEPT + price_cache_inputs("fetch_prices.py")
)
PRICE_CHECK_STEPS = (
    "      - uses: actions/cache/restore@5a3ec84eff668545956fd18022155c47e93e2684\n"
    + price_cache_inputs("fetch_prices.py")
    + f"""      - name: Check the prices and put them where the tests read them
        shell: bash
        run: |
          set -euo pipefail
          python -I fetch_prices.py .native/prices {PRICE_FILES}
          mkdir -p engine/corpus/data
          mv .native/prices/ohlcv_ETH-USDT-USDT_1m.csv engine/corpus/data/
          mv .native/prices/binance_btcusdt_1h_2024_jan_feb.csv candidate/tests/fixtures/
""")


def has_steps(body, expected):
    """Whether the job has these steps one behind the other, with nothing else in or between them."""
    steps, wanted = ([step.rstrip() for step in step_blocks(text)] for text in (body, expected))
    return any(steps[start:start + len(wanted)] == wanted for start in range(len(steps)))


def cache_uses(records):
    return [v for _, k, v in records if k == "uses" and v.startswith("actions/cache")]


def check_engine_caches(path, text, records):
    uses = cache_uses(records)
    if not uses:
        return
    bodies = jobs(text)
    if path == ".github/workflows/test.yml" and set(bodies).isdisjoint(ENGINE_BUILDS):
        # The shared checks build and keep. Main's matrix may only take the kept prices.
        for name, body in bodies.items():
            count = len(cache_uses(yaml_records(body)))
            require(not count or (count == 1 and name in {"pytest", "pytest-collect"} and takes_kept_prices(body)),
                    f"{path} {name}: Actions cache other than the kept prices with their check behind them")
        return
    prices = path == SHARED_CHECKS and len(uses) == 7
    require(path in {".github/workflows/test.yml", SHARED_CHECKS} and (prices or len(uses) == 4),
            f"{path}: Actions cache outside the two engine builds")
    for name, directory in ENGINE_BUILDS.items():
        body = bodies.get(name, "")
        steps = step_blocks(body)
        checkout, restore, save = engine_cache_steps(directory)
        # Pin the producer too: an arbitrary step id is not a commit.
        ids = [v for _, k, v in yaml_records(body) if k.lower() == "id"]
        expected = ["engine", "restore"] + ["prices"] * (prices and directory == "engine")
        require(ids == expected and len(steps) >= 4
                and steps[0] == checkout and steps[1] == restore
                and any(step.rstrip() == save.rstrip() for step in steps[3:]),
                f"{name}: engine cache checkout, key or main-only save differs")
    require(not prices or (has_steps(bodies["build-engine-main"], PRICE_BUILD_STEPS)
                           and has_steps(bodies.get("native-check", ""), PRICE_CHECK_STEPS)),
            f"{path}: the cache of the prices has another key, save or check")


MATRIX_ENGINE_NEEDS = "[authz, changes, native-checks]"
MATRIX_ENGINE_STEPS = """      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        if: matrix.python-version == '3.12'
        with:
          repository: pineforge-4pass/pineforge-engine
          ref: ${{ needs.native-checks.outputs.engine_sha }}
          path: .native/engine
          persist-credentials: false
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        if: matrix.python-version == '3.12'
        with:
          repository: pineforge-4pass/pineforge-engine
          ref: ${{ needs.native-checks.outputs.reference_sha }}
          fetch-depth: 0
          path: .native/reference-engine
          persist-credentials: false
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093
        if: matrix.python-version == '3.12'
        with:
          pattern: native-build-{main,reference}-${{ github.run_attempt }}
          merge-multiple: true
          path: .native
      - name: Set up the engine test inputs
        if: matrix.python-version == '3.12'
        run: python -I scripts/ci_pytest.py engine-env
"""
# The same with the kept prices. engine-env runs the corpus's script on them before it hands them out.
_SETUP = "      - name: Set up the engine test inputs\n"
MATRIX_ENGINE_PRICE_STEPS = MATRIX_ENGINE_STEPS.replace(
    _SETUP,
    "      - uses: actions/cache/restore@5a3ec84eff668545956fd18022155c47e93e2684\n"
    "        if: matrix.python-version == '3.12'\n"
    + price_cache_inputs(".native/fetch_prices.py") + _SETUP)


def common_pytest_steps(body):
    """Validate the optional 3.12 setup separately from the steps run by every version."""
    steps = step_blocks(body)
    if value_at(body, 4, "needs") == MATRIX_ENGINE_NEEDS:
        end = 7 if takes_kept_prices(body) else 6
        require("".join(steps[2:end]) in (MATRIX_ENGINE_STEPS, MATRIX_ENGINE_PRICE_STEPS),
                "test.yml pytest: expected the shared builds before installation")
        return steps[:2] + steps[end:]
    return steps


def takes_kept_prices(body):
    return has_steps(body, MATRIX_ENGINE_PRICE_STEPS)


def collection_job(*, pr, docs, versions='["3.11", "3.12", "3.13", "3.14"]', engine=False, prices=False):
    """One unsharded collection on each interpreter, with the pytest job's inputs."""
    if pr:
        header = (
            "    needs: [admit]\n"
            f"    if: {DOCS_POD_GUARD if docs else POD_GUARD}\n"
            "    runs-on: ubuntu-24.04\n"
            "    permissions: {contents: read}\n"
        )
        source = ("          repository: ${{ github.repository }}\n"
                  "          ref: ${{ needs.admit.outputs.head_sha }}\n")
    else:
        needs = MATRIX_ENGINE_NEEDS if engine else "[authz, changes]"
        header = (f"    needs: {needs}\n"
                  "    if: needs.changes.outputs.code == 'true'\n"
                  "    runs-on: ubuntu-24.04\n")
        source = '          ref: "${{ github.event.pull_request.head.sha || github.sha }}"\n'
    return header + """    strategy:
      fail-fast: false
      matrix:
        python-version: """ + versions + """
    env:
      PF_CI_LABELS: '["ubuntu-24.04"]'
      PYTHONHASHSEED: "0"
      PF_RECORD_COLLECTION: "1"
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
""" + source + """          fetch-depth: 0
          persist-credentials: false
      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0
        with:
          python-version: ${{ matrix.python-version }}
""" + ((MATRIX_ENGINE_PRICE_STEPS if prices else MATRIX_ENGINE_STEPS) if engine else "") + """      - run: python -m pip install -e ".[dev]"
      - run: python -m pytest --collect-only -q > collection.log
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9
        with:
          name: pytest-${{ matrix.python-version }}-collection-${{ github.run_attempt }}
          path: collected.txt
          if-no-files-found: error
"""


def count_steps(*, pr):
    checkout = """      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          repository: ${{ github.repository }}
          ref: ${{ github.sha }}
          persist-credentials: false
""" if pr else ""
    guard = "" if pr else "        if: needs.authz.result == 'success' && needs.changes.outputs.code == 'true'\n"
    return (checkout
            + "      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093\n"
            + guard + "        with:\n"
            "          pattern: pytest-*-${{ github.run_attempt }}\n"
            "          path: reports\n"
            "      - name: Compare collected tests per Python version\n"
            + guard + "        run: python3 -I scripts/ci_pytest.py count\n")


REFRESH_INPUTS = """      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093
        with:
          pattern: pytest-3.12-shard-*-${{ github.run_attempt }}
          path: reports
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093
        with:
          pattern: pytest-3.12-collection-${{ github.run_attempt }}
          path: reports
      - run: python3 -I scripts/ci_pytest.py refresh
"""


def engine_shard_values(parts):
    """The extra Python 3.12 parts beside the common ones, and the divisor of each version."""
    extra = ", ".join(f'{{python-version: "3.12", shard: {part}}}' for part in range(parts + 1, ENGINE_SHARDS + 1))
    divisor = "${{ matrix.python-version == '3.12' && " + f"{ENGINE_SHARDS} || {parts}" + " }}"
    return f"[{extra}]", '"${{ matrix.shard }}/' + divisor + '"'


def pytest_shard_values(parts):
    """Exact matrix axis and quoted environment value for the same split."""
    return str(list(range(1, parts + 1))), '"${{ matrix.shard }}/' + str(parts) + '"'


def check_workflows(sources):
    driver = sources.get(NATIVE_DRIVER)
    require(isinstance(driver, str),
            f"{NATIVE_DRIVER}: native implementation differs from base")
    require(len(sources) <= 100 and sum(len(v.encode()) for v in sources.values()) <= 4 * 1024 * 1024,
            "workflow file set exceeds bounds")
    manifest = json.loads(sources["package.json"])
    require(isinstance(manifest, dict), "package cache manifest must be an object")
    engines = manifest.get("devEngines", {})
    require(isinstance(engines, dict), "package cache devEngines must be an object")
    require("packageManager" not in manifest and "packageManager" not in engines,
            "package-manager cache metadata requires disabling the remaining trusted setup-node default first")
    for path, text in sources.items():
        if not path.endswith((".yml", ".yaml")):
            continue
        records = yaml_records(text)
        check_engine_caches(path, text, records)
        if path == ".github/workflows/test.yml":
            require({key for depth, key, _ in records if depth == 0}
                    == {"name", "on", "permissions", "concurrency", "jobs"},
                    "test.yml top-level keys must be exactly name, on, permissions, concurrency and jobs")
        if path.startswith(".github/workflows/"):
            header = text.split("\njobs:\n", 1)[0]
            if path == ".github/workflows/test.yml":
                require(not any(
                    (depth == 2 and k == "pull_request")
                    or (depth == 0 and k == "on" and re.search(r"\bpull_request\b", value))
                    for depth, k, value in yaml_records(header)
                ), "test.yml must not have a pull_request trigger")
                for name, body in jobs(text).items():
                    if name == "native-checks":
                        require(body.strip() == PUSH_CHECKS_CALL.strip(),
                                "test.yml native-checks must call the shared checks on the event SHA")
                        continue
                    require(value_at(body, 4, "runs-on")
                            == (POD_RUNNER if name in TEST_POD_JOBS else "ubuntu-24.04"),
                            f"test.yml {name}: runner differs")
            if any((depth == 2 and k == "pull_request_target")
                   or (depth == 0 and k == "on" and re.search(r"\bpull_request_target\b", value))
                   for depth, k, value in yaml_records(header)):
                require(path == ".github/workflows/gke-pr.yml",
                        f"{path}: target trigger outside admission")
            for body in jobs(text).values():
                require(body.startswith("\n"), "workflow jobs must use plain block structure")
                for step in step_blocks(body):
                    node = [v for _, k, v in yaml_records(step)
                            if k == "uses" and v.startswith("actions/setup-node@")]
                    if not node:
                        continue
                    # The older release/publish pin has no implicit cache.
                    # The unchanged promotion pin is safe only while the
                    # package manifest above cannot opt it into a cache.
                    old_pin = "actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020"
                    promotion_pin = "actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1"
                    require(node == [old_pin]
                            or (path == ".github/workflows/promote-baseline.yml"
                                and node == [promotion_pin])
                            or step_mapping(step, "with").get("package-manager-cache") == "false",
                            f"{path}: automatic package-manager cache must be disabled")
        for depth, key, value in records:
            require(key != "cache",
                    f"{path}: Actions cache restore/save/input refused")
            test_runner = (path == ".github/workflows/test.yml" and depth == 4
                           and key == "runs-on" and value == POD_RUNNER)
            if key == "runs-on" and value.startswith("gke-"):
                require(path == ".github/workflows/gke-pr.yml" or test_runner,
                        f"{path}: GKE routing outside admission")
            if path != ".github/workflows/gke-pr.yml" and not test_runner:
                require("gke-" not in value and "GKE PR" not in value,
                        f"{path}: GKE routing outside admission")
            require(key not in {"jobs", "steps"} or not value, "jobs and steps must use block structure")
            if key == "uses" and not value.startswith("./"):
                require(re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", value),
                        f"{path}: action must be SHA pinned")
            if key == "uses":
                require("gke-pr.yml" not in value, "admission workflow must not be reusable")
                if "engine-main-touched.yml" in value:
                    require(path == ".github/workflows/gke-pr.yml" and depth == 4
                            and value == "./" + NATIVE_WORKFLOW,
                            "native workflow call outside the admitted route")
        if path != ".github/workflows/gke-pr.yml":
            require(not re.search(r"^\s*(?:group:\s*gke-|workflows:.*GKE PR)", text, re.M),
                    f"{path}: GKE routing outside admission")
    legacy_lint = jobs(sources[".github/workflows/test.yml"])["workflow-lint"]
    require(value_at(legacy_lint, 4, "needs") == "[authz]",
            "authorized workflow lint dependency differs")
    require(not any(depth == 4 and k == "if" for depth, k, _ in yaml_records(legacy_lint)),
            "canonical workflow lint must remain unconditional")
    lint_steps = step_blocks(legacy_lint)
    lint_checkout = next(
        step for step in lint_steps if any(
            k == "uses" and v.startswith("actions/checkout@") for _, k, v in yaml_records(step)
        )
    )
    require(step_mapping(lint_checkout, "with").get("ref")
            == '"${{ github.event.pull_request.head.sha || github.sha }}"',
            "workflow lint must check out the exact head")
    require(any("python3 scripts/check_workflow_app_environments.py" in script
                for script in runs(legacy_lint)), "hosted App environment guard is missing")
    require(any("-config-file .github/actionlint.yaml" in script
                for script in runs(legacy_lint)),
            "workflow lint must use the repository actionlint config")
    # A single, exact base-owned reusable implementation is admitted. Candidate
    # changes to this implementation need a separate base-policy adoption first.
    root = Path(__file__).resolve().parents[1]
    installed = read_sources(root, [NATIVE_WORKFLOW, NATIVE_DRIVER])
    workflow = sources[".github/workflows/gke-pr.yml"]
    bootstrap_jobs = set(jobs(workflow))
    balanced = "pytest-collect" in bootstrap_jobs
    bootstrap_old = POD_JOBS | {"admit", "test-check", "result"}
    if balanced:
        bootstrap_old.add("pytest-collect")
    shared = SHARED_CHECKS in sources
    if shared:
        require(balanced, "shared native checks require the balanced jobs")
        bootstrap_old.add("native-checks")
    bootstrap_new = bootstrap_old | {"engine-main"}
    require(bootstrap_jobs in (bootstrap_old, bootstrap_new),
            "admission job inventory differs")
    has_native = bootstrap_jobs == bootstrap_new
    # TEMPORARY STAGE A ONLY. Two complete caller graphs, and only the
    # exact push-header activation paired with the new graph, are admitted.
    # The shared workflow body stays pinned. Bootstrap keeps the installed
    # driver; activation requires one base-owned digest of its complete bytes.
    push = "  push:\n    branches: [main]\n"
    trusted = installed[NATIVE_WORKFLOW]
    require(trusted.count(push) <= 1, "installed native push header differs")
    inactive = trusted.replace(push, "", 1)
    expected_native = (inactive.replace("\non:\n", "\non:\n" + push, 1)
                       if has_native else inactive)
    require(sources.get(NATIVE_WORKFLOW) == expected_native,
            f"{NATIVE_WORKFLOW}: native implementation differs from base")
    require((hashlib.sha256(driver.encode("utf-8")).hexdigest() == APPROVED_NATIVE_DRIVER_SHA256
             if has_native else driver == installed[NATIVE_DRIVER]),
            f"{NATIVE_DRIVER}: native implementation differs from base")
    require(TRIGGER in workflow, "admission trigger differs")
    header = workflow.split("\njobs:\n", 1)[0]
    require(header.split("\non:\n", 1)[1].split("\nrun-name:", 1)[0].strip()
            == TRIGGER.split("on:\n", 1)[1].strip(), "admission trigger has extra events")
    require({k for depth, k, _ in yaml_records(header) if depth == 0}
            == {"name", "on", "run-name", "permissions", "concurrency"},
            "admission header must not inherit env or defaults")
    require(value_at(header, 0, "permissions") == "{}", "workflow permissions must be empty")
    require('run-name: "gke-pr #${{ github.event.pull_request.number }} ${{ github.event.pull_request.head.sha }}"'
            in header, "admission run binding differs")
    require("  group: gke-pr-${{ github.event.pull_request.number }}\n  cancel-in-progress: true"
            in header, "admission concurrency differs")
    all_records = yaml_records(workflow)
    require(not any(k == "id-token" or "id-token" in v for _, k, v in all_records), "id-token refused")
    require(not any(re.search(r"\bsecrets\b", part.partition("}}")[0])
                    for part in workflow.split("${{")[1:]),
            "secret reference refused")
    require(not any(k == "environment" for _, k, _ in all_records), "environment refused")
    require(not any(k in {"timeout-minutes", "continue-on-error"} for _, k, _ in all_records),
            "admission must fail closed without a time limit")
    require(not any(k in {"defaults", "container", "services", "working-directory"}
                    for _, k, _ in all_records), "admission must not override the execution context")
    require(not any(k in {"include", "exclude"} for _, k, _ in all_records),
            "admission matrix must not add or exclude rows")
    require(not any(k in {"env", "with"} and v for _, k, v in all_records),
            "admission env and with must use block mappings")
    bodies = jobs(workflow)
    require(set(bodies) == (bootstrap_new if has_native else bootstrap_old),
            "admission job inventory differs")
    has_docs = "docs_only" in mapping_at(bodies["admit"], "outputs", 4)
    for name, body in bodies.items():
        if name == "pytest-collect":
            require(body.strip() == collection_job(pr=True, docs=has_docs).strip(),
                    "pytest-collect: unsharded collection differs")
            continue
        if name == "engine-main":
            require(body.strip() == NATIVE_CALL.strip(),
                    "native workflow call must bind the exact admitted route and identities")
            continue
        if name == "native-checks":
            require(body.strip() == PR_CHECKS_CALL.strip(),
                    "native-checks must call the shared checks on the admitted head")
            continue
        is_pod = name in POD_JOBS
        require(value_at(body, 4, "runs-on") == (POD_RUNNER if is_pod else "ubuntu-24.04"),
                f"{name}: runner differs")
        expected_permissions = (
            "{contents: read, statuses: write}" if name == "result"
            else "{}" if name == "test-check" and not balanced else "{contents: read}"
        )
        require(value_at(body, 4, "permissions") == expected_permissions, f"{name}: permissions differ")
        require(not any(depth == 4 and key == "name" for depth, key, _ in yaml_records(body))
                or (name == "result" and value_at(body, 4, "name") == "gate"),
                f"{name}: check name differs")
        if is_pod:
            require(value_at(body, 4, "needs") == "[admit]", f"{name}: admission dependency differs")
            require(value_at(body, 4, "if") == (DOCS_POD_GUARD if has_docs else POD_GUARD),
                    f"{name}: allowed guard differs")
            require(not re.search(r"github\s*(?:\[\s*['\"]token|[.]\s*token)", body)
                    and "GH_TOKEN:" not in body, f"{name}: credential refused")
            expected_env = ({
                "PF_CI_LABELS": "'[\"ubuntu-24.04\"]'",
                "PYTHONHASHSEED": '"0"',
            } if name in {"pytest", "differential"} else {})
            if name == "pytest":
                counts = BALANCED_SHARDS if balanced else {PYTEST_SHARDS}
                allowed = dict(pytest_shard_values(parts) for parts in sorted(counts))
                # The refusal names every admitted split, so it holds for ten and fifteen.
                shapes = " or ".join(f"shard: {axis} and PF_TEST_SHARD: {variable}"
                                     for axis, variable in allowed.items())
                matrix = mapping_at(body, "matrix", 6)
                pod_env = mapping_at(body, "env", 4)
                require((not balanced and set(matrix) == {"python-version"} and pod_env == expected_env)
                        or (set(matrix) == {"python-version", "shard"}
                            and matrix["shard"] in allowed
                            and pod_env == {**expected_env, "PF_TEST_SHARD": allowed[matrix["shard"]]}),
                        f"{name}: pod environment differs: the matrix keys must be exactly "
                        f"python-version, or exactly python-version and shard; matrix shard axis "
                        f"and PF_TEST_SHARD must be absent together or be {shapes}")
            else:
                require(mapping_at(body, "env", 4) == expected_env, f"{name}: pod environment differs")
            for step in step_blocks(body):
                require(not step_env(step), f"{name}: step environment refused")
                for depth, key, value in yaml_records(step):
                    if key == "if":
                        require((name == "pytest" and is_pytest_junit_upload(step))
                                or (name == "differential" and value == "always()"
                                    and any(k == "uses" and v.startswith("actions/upload-artifact@")
                                            for _, k, v in yaml_records(step))),
                                f"{name}: proof steps must not be skipped")
        if name in {"admit", "result"}:
            require(not any(k in {"if", "shell"} and depth >= 6
                            for depth, k, _ in yaml_records(body)),
                    f"{name}: hosted checks must not be skipped or change shell")
            require(not any(k == "env" and depth == 4 for depth, k, _ in yaml_records(body)),
                    f"{name}: hosted job environment must not be overridden")
        for script in [*runs(body), *runs(body, "script")]:
            require("${{" not in script, "PR interpolation in code refused")
            require(not re.search(r"(^|[;&|\s])timeout(?:\s|$)", script), "time limit refused")
        require(not any(k == "uses" and v.startswith("./")
                        for _, k, v in yaml_records(body)), "local workflow/action use refused")
        checkouts = [step for step in step_blocks(body)
                     if any(k == "uses" and v.startswith("actions/checkout@")
                            for _, k, v in yaml_records(step))]
        if checkouts:
            require(len(checkouts) == 1, f"{name}: checkout count differs")
            inputs = step_mapping(checkouts[0], "with")
            require(inputs.get("repository") == "${{ github.repository }}"
                    and inputs.get("ref") == ("${{ needs.admit.outputs.head_sha }}" if is_pod else "${{ github.sha }}")
                    and inputs.get("persist-credentials") == "false"
                    and set(inputs) <= {"repository", "ref", "persist-credentials", "fetch-depth"},
                    f"{name}: checkout must bind trusted base or admitted head without credentials")
        else:
            require(name == "test-check", f"{name}: checkout missing")
        if name in {"test-check", "result"}:
            require(value_at(body, 4, "if")
                    == (DOCS_TEST_CHECK_GUARD if has_docs and name == "test-check" else "always()"),
                    f"{name}: always() required")
    require(runs(bodies["admit"]) == [
        CHECKER + " --identity", CHECKER + " --workflows",
        *([CHECKS_DIFF.strip()] if shared else []),
        *([DOCS_COMMAND] if has_docs else []),
        'echo "allowed=true" >> "$GITHUB_OUTPUT"',
    ], "identity, workflow checks and last admission output must be ordered and exact")
    require("        id: allowed\n        run: echo \"allowed=true\" >> \"$GITHUB_OUTPUT\""
            in bodies["admit"], "last admission output differs")
    require(value_at(bodies["admit"], 6, "allowed") == "${{ steps.allowed.outputs.allowed }}"
            and value_at(bodies["admit"], 6, "head_sha") == "${{ steps.identity.outputs.head_sha }}"
            and value_at(bodies["admit"], 6, "base_sha") == "${{ steps.identity.outputs.base_sha }}",
            "admission output binding differs")
    admit_steps = step_blocks(bodies["admit"])
    require(len(admit_steps) == 4 + shared + has_docs and value_at(admit_steps[1], 8, "id") == "identity",
            "identity step order differs")
    if shared:
        require(value_at(bodies["admit"], 6, "native_checks") == "${{ steps.changes.outputs.code }}"
                and step_mapping(admit_steps[0], "with").get("fetch-depth") == "0"
                and value_at(admit_steps[3], 8, "id") == "changes"
                and step_env(admit_steps[3]) == {
                    "PR_BASE": "${{ steps.identity.outputs.base_sha }}",
                    "PR_HEAD": "${{ steps.identity.outputs.head_sha }}",
                }, "native checks must compare the admitted base and head")
    if has_docs:
        require(mapping_at(bodies["admit"], "outputs", 4)["docs_only"] == DOCS_OUTPUT
                and value_at(admit_steps[-2], 8, "id") == "docs"
                and step_env(admit_steps[-2]) == {
                    "BASE_SHA": "${{ steps.identity.outputs.base_sha }}",
                    "HEAD_SHA": "${{ steps.identity.outputs.head_sha }}",
                },
                "docs-only classification must run the base rule on the identity base and head")
    require(step_env(admit_steps[1]) == identity_env(), "identity environment binding differs")
    require(step_env(admit_steps[2]) == {
        "REPO": "${{ github.repository }}",
        "HEAD_SHA": "${{ steps.identity.outputs.head_sha }}",
        "GH_TOKEN": "${{ github.token }}",
    }, "workflow check must use the identity head")
    require(not step_env(admit_steps[0]) and not step_env(admit_steps[-1]),
            "admission checkout and last output must not override env")
    require(runs(bodies["result"]) == [CHECKER + " --result"], "result must use the base checker")
    result_steps = step_blocks(bodies["result"])
    require(len(result_steps) == 2 and not step_env(result_steps[0])
            and step_env(result_steps[1]) == {
                **identity_env(), "NEEDS": "${{ toJSON(needs) }}",
                **({"DEFINITION_SHA": "${{ github.sha }}"} if has_native else {}),
            },
            "result environment binding differs")
    check_needs = ("[admit, workflow-lint, package-files, pytest, pytest-collect]" if balanced
                   else "[admit, workflow-lint, package-files, pytest]")
    require(value_at(bodies["test-check"], 4, "needs") == check_needs,
            "test-check dependencies differ")
    result_needs = ["admit", "workflow-lint", "package-files", "pytest", "differential", "test-check"]
    if shared:
        result_needs.append("native-checks")
    if has_native:
        result_needs.append("engine-main")
    require(value_at(bodies["result"], 4, "needs") == "[" + ", ".join(result_needs) + "]",
            "result dependencies differ")
    require(value_at(bodies["result"], 4, "name") == "gate", "gate check name differs")
    test_check_steps = step_blocks(bodies["test-check"])
    if balanced:
        require("".join(test_check_steps[:3]) == count_steps(pr=True)
                and 'expected = {"admit", "workflow-lint", "package-files", "pytest", "pytest-collect"}'
                in bodies["test-check"], "test-check count steps differ")
        test_check_steps = test_check_steps[3:]
    require(len(test_check_steps) == 1
            and step_env(test_check_steps[0]) == {"NEEDS": "${{ toJSON(needs) }}"}
            and value_at(test_check_steps[0], 8, "shell") == "python3 {0}",
            "test-check must consume the actual dependency results")
    expected_commands = {
        "workflow-lint": [CHECKER + " --lint"],
        "package-files": [
            "set -euo pipefail\ntest -f LICENSE\ntest -f README.md",
            'python -m pip install -e ".[dev]"',
            "python -m pytest -q tests/test_license_entity.py",
        ],
        "pytest": ['python -m pip install -e ".[dev]"', PYTEST_COMMAND],
        "differential": [
            "set -euo pipefail\npython -m pip install -e .\nnpm ci",
            "npm run gate:selftest", "npm audit --audit-level=high", "npm run gate:full",
        ],
    }
    for name, commands in expected_commands.items():
        require(runs(bodies[name]) == commands, f"{name}: proof commands differ")
    require(value_at(bodies["pytest"], 8, "python-version") == '["3.11", "3.12", "3.13", "3.14"]',
            "pytest matrix versions differ")
    pr_steps = step_blocks(bodies["pytest"])
    require(len(pr_steps) == 5 and runs(pr_steps[3]) == [PYTEST_COMMAND]
            and is_pytest_junit_upload(pr_steps[4]),
            "pytest: exact JUnit upload must immediately follow pytest")
    # The pytest job of the push and dispatch workflow runs on every push to main with no
    # admission step in front of it, so it is judged here, after the pull request job above,
    # whose parts it must cover across the ordinary and engine jobs. Refuse changes
    # to the ordinary job such as an env or an if on an executable step, a shell, a working directory,
    # continue-on-error, another cut, other commands, another step, another checkout. The
    # checkout and setup pins are compared with those of the pull request job, so that one
    # pull request can bump both files together. The new upload has its own exact pin.
    push_jobs = jobs(sources[".github/workflows/test.yml"])
    require("pytest" in push_jobs, "test.yml pytest: the job is missing")
    push_body = push_jobs["pytest"]
    push_records = yaml_records(push_body)
    # The scanner gives no record to a line without a key, such as a deeper line that starts
    # with a dash, which the YAML reader joins to the value above it, and runs() reads the
    # first line of a command only. So a pinned pytest command with a line
    # "- || true" under it would read as the pinned command and run as another one. Every
    # line of the job must therefore give one record, and the records below are the job.
    content = [line for line in push_body.splitlines()
               if line.strip() and not line.lstrip().startswith("#")]
    require(len(content) == len(push_records),
            "test.yml pytest: every line of the job must be a comment, a blank line or a key with its value")
    # First of the rules on keys, so that continue-on-error on the job itself is refused for
    # this reason and not as one more job key. A key in another letter case is refused the
    # same way.
    require(not any(key.lower() in {"continue-on-error", "timeout-minutes", "shell", "working-directory"}
                    for _, key, _ in push_records),
            "test.yml pytest: continue-on-error, timeout-minutes, shell and working-directory are refused")
    require(sorted(key for depth, key, _ in push_records if depth == 4)
            == sorted(["needs", "if", "runs-on", "strategy", "env", "steps"]),
            "test.yml pytest: the job keys must be exactly needs, if, runs-on, strategy, env and steps")
    dependencies = value_at(push_body, 4, "needs")
    matrix_engine = balanced and shared and dependencies == MATRIX_ENGINE_NEEDS
    require((dependencies == "[authz, changes]" or matrix_engine)
            and value_at(push_body, 4, "if") == "needs.changes.outputs.code == 'true'",
            "test.yml pytest: needs must be [authz, changes] and if must be needs.changes.outputs.code == 'true'")
    require(mapping_at(push_body, "strategy", 4) == {"fail-fast": "false", "matrix": ""},
            "test.yml pytest: strategy must be exactly fail-fast: false and a matrix")
    # The pull request job was judged above: its matrix has python-version and its env has
    # PF_CI_LABELS and PYTHONHASHSEED. Both are still required to be non-empty here, so two
    # empty mappings can never count as equal.
    pr_body = bodies["pytest"]
    pr_matrix, pr_env = mapping_at(pr_body, "matrix", 6), mapping_at(pr_body, "env", 4)
    # Until the switch, main must also admit its installed four-version job.
    has_engine = "pytest-engine" in push_jobs
    require(not has_engine or balanced, "test.yml pytest-engine needs the collection job")
    expected_matrix = pr_matrix.copy()
    if has_engine:
        versions = json.loads(pr_matrix["python-version"])
        versions.remove("3.12")
        expected_matrix["python-version"] = json.dumps(versions)
    expected_env, push_commands = pr_env, expected_commands["pytest"]
    # The finer engine turn comes whole or not at all: parts, command and disk step together.
    finer = matrix_engine and "include" in mapping_at(push_body, "matrix", 6)
    if finer:
        extra, variable = engine_shard_values(len(json.loads(pr_matrix["shard"])))
        expected_matrix["include"] = extra
        expected_env = {**pr_env, "PF_TEST_SHARD": variable}
        push_commands = [ENGINE_PYTEST_COMMAND if command == PYTEST_COMMAND else command
                         for command in push_commands]
    require(bool(pr_matrix) and mapping_at(push_body, "matrix", 6) == expected_matrix,
            "test.yml pytest: the matrix differs from that of the pytest job of gke-pr.yml")
    require(bool(pr_env) and mapping_at(push_body, "env", 4) == expected_env,
            "test.yml pytest: the env differs from that of the pytest job of gke-pr.yml")
    # The shape comes first: checkout, setup, install, pytest, then the one exact upload.
    # The actions and the commands themselves are judged after it.
    push_steps = common_pytest_steps(push_body)
    if finer:
        require(len(push_steps) == 6 and push_steps[4] == DISK_STEP,
                "test.yml pytest: the finer engine turn must print the disk behind the tests")
        push_steps = push_steps[:4] + push_steps[5:]
    step_actions = [[value for _, key, value in yaml_records(step) if key == "uses"]
                    for step in push_steps]
    step_commands = [runs(step) for step in push_steps]
    require(len(push_steps) == 5
            and [len(found) for found in step_actions] == [1, 1, 0, 0, 1]
            and [len(found) for found in step_commands] == [0, 0, 1, 1, 0]
            and step_actions[0][0].startswith("actions/checkout@")
            and step_actions[1][0].startswith("actions/setup-python@"),
            "test.yml pytest: the steps must be the checkout, the Python setup, the install line, the test line and the JUnit upload")
    require(is_pytest_junit_upload(push_steps[4]), "test.yml pytest: JUnit upload differs")
    # All three actions are non-empty references. Comparing the whole ordered list
    # also refuses extra actions on the pull request side.
    require([found[0] for found in step_actions if found]
            == [value for _, key, value in yaml_records(pr_body) if key == "uses"],
            "test.yml pytest: the actions differ from those of the pytest job of gke-pr.yml")
    require(step_mapping(push_steps[0], "with") == {
                "ref": '"${{ github.event.pull_request.head.sha || github.sha }}"',
                "fetch-depth": "0", "persist-credentials": "false",
            },
            "test.yml pytest: the checkout must take exactly ref, fetch-depth: 0 and persist-credentials: false")
    require(step_mapping(push_steps[1], "with") == {"python-version": "${{ matrix.python-version }}"},
            "test.yml pytest: the Python setup must take exactly python-version: ${{ matrix.python-version }}")
    require([cmd for commands in step_commands for cmd in commands] == push_commands,
            "test.yml pytest: the run lines differ from the pinned commands of the pytest job")
    # The first key of a step sits next to its dash, one level above the others, so the
    # keys of a step are read from depth 6 on.
    require(not any(key.lower() == "env" and depth >= 6
                    for step in push_steps for depth, key, _ in yaml_records(step)),
            "test.yml pytest: no step may have an env")
    require(not any(key.lower() == "if" and depth >= 6
                    for step in push_steps[:4] for depth, key, _ in yaml_records(step)),
            "test.yml pytest: executable steps must not have an if")
    require(("pytest-collect" in push_jobs) == balanced, "collection jobs must match")
    if balanced:
        check_balanced_jobs(push_jobs, expected_matrix, has_engine, sources.get(SHARED_CHECKS),
                            matrix_engine)
    else:
        require(not any(k == "uses" and v.startswith("actions/cache")
                        for _, k, v in yaml_records(sources[".github/workflows/test.yml"])),
                "engine cache requires the balanced jobs")


def check_balanced_jobs(push_jobs, matrix, has_engine, shared, matrix_engine):
    expected_jobs = {
        "authz", "changes", "workflow-lint", "package-files", "pytest", "pytest-collect",
        "refresh-durations", "test-check",
    }
    checks = {*ENGINE_BUILDS, "native-check", "reference-engine"}
    if shared is None:
        # The installed push-only layout and its staged pytest-engine variant.
        expected_jobs.update(checks)
        engine_jobs = push_jobs
    else:
        expected_jobs.add("native-checks")
        engine_jobs = jobs(shared)
        require(set(engine_jobs) == checks and not has_engine,
                "shared native job inventory differs")
        outputs = [
            (4, "outputs", ""),
            (6, "engine_sha", ""), (8, "value", "${{ jobs.build-engine-main.outputs.commit }}"),
            (6, "reference_sha", ""), (8, "value", "${{ jobs.build-reference-engine.outputs.commit }}"),
        ] if matrix_engine else []
        require(yaml_records(shared.split("\njobs:\n", 1)[0]) == [
            (0, "name", "Native checks"), (0, "on", ""), (2, "workflow_call", ""),
            (4, "inputs", ""), (6, "head_sha", ""), (8, "required", "true"),
            (8, "type", "string"), *outputs, (0, "permissions", ""), (2, "contents", "read"),
        ], "shared native checks must be callable only with a head SHA")
        for name, body in engine_jobs.items():
            require(value_at(body, 4, "runs-on") == "ubuntu-24.04", f"{name}: runner differs")
            if name not in ENGINE_BUILDS:
                checkout = next(step for step in step_blocks(body) if "uses: actions/checkout@" in step)
                inputs = step_mapping(checkout, "with")
                require(inputs.get("ref") == "${{ inputs.head_sha }}"
                        and inputs.get("repository") == "${{ github.repository }}"
                        and inputs.get("persist-credentials") == "false",
                        f"{name}: checkout must use the caller's head")
    heavy = ["pytest", "pytest-collect"]
    report_steps = count_steps(pr=False)
    refresh_needs = "[pytest, pytest-collect]"
    if matrix_engine:
        # Both matrix jobs already depend on the shared report producer.
        report_steps += ENGINE_SKIP_STEPS
    if has_engine:
        expected_jobs.add("pytest-engine")
        parts = len(json.loads(matrix["shard"]))
        require(push_jobs["pytest-engine"].strip() == pytest_engine_job(parts).strip(),
                "test.yml pytest-engine: expected the complete Python 3.12 job with matching parts")
        heavy.extend(["pytest-engine", "native-check"])
        report_steps += ENGINE_SKIP_STEPS
        # Both the 3.12 collection and its JUnit parts move to this matrix.
        refresh_needs = "[pytest-engine]"
    require(set(push_jobs) == expected_jobs, "test.yml balanced job inventory differs")
    prices = matrix_engine and takes_kept_prices(push_jobs["pytest"])
    collection = collection_job(pr=False, docs=False, versions=matrix["python-version"],
                                engine=matrix_engine, prices=prices)
    require(push_jobs["pytest-collect"].strip() == collection.strip(), "test.yml pytest-collect differs")
    require(not matrix_engine or prices == has_steps(engine_jobs["build-engine-main"], PRICE_BUILD_STEPS),
            "test.yml takes the kept prices exactly if the shared checks keep them")
    check = push_jobs["test-check"]
    needs = ["authz", "changes", "workflow-lint", "package-files", *heavy]
    # HEAVY_JOBS is a quoted YAML scalar containing a compact JSON list.
    heavy_json = json.dumps(heavy, separators=(",", ":"))
    require(value_at(check, 4, "needs") == "[" + ", ".join(needs) + "]"
            and "".join(step_blocks(check)[3:-1]) == report_steps
            and value_at(check, 10, "HEAVY_JOBS") == json.dumps(heavy_json),
            "test.yml test-check count dependencies differ")
    refresh = push_jobs["refresh-durations"]
    require(value_at(refresh, 4, "if") == MAIN_EVENT, "duration refresh must run only on main")
    require(value_at(refresh, 4, "needs") == refresh_needs and REFRESH_INPUTS in refresh,
            "duration refresh needs the 3.12 parts and collection from this attempt")
    for name in ENGINE_BUILDS:
        if shared is None:
            require(value_at(engine_jobs[name], 4, "needs") == "[authz, changes]"
                    and value_at(engine_jobs[name], 4, "if") == "needs.changes.outputs.code == 'true'",
                    f"{name}: engine build guard differs")
        require("actions/cache/restore@" in engine_jobs[name], f"{name}: engine cache missing")
    native = engine_jobs["native-check"]
    require(value_at(native, 4, "needs") == "[build-engine-main, build-reference-engine]"
            and mapping_at(native, "strategy", 4) == {"fail-fast": "false", "matrix": ""}
            and mapping_at(native, "matrix", 6) == {"shard": "[1, 2, 3]"}
            and mapping_at(native, "env", 4).get("PF_TEST_SHARD") == '"${{ matrix.shard }}/3"',
            "native-check parts differ")
    aggregate = engine_jobs["reference-engine"]
    require(value_at(aggregate, 4, "name") == "reference-engine"
            and value_at(aggregate, 4, "needs") == "[native-check]"
            and value_at(aggregate, 4, "if") == "always()",
            "reference-engine aggregate differs")


def step_blocks(body):
    lines = body.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.startswith("      - ")]
    return ["".join(lines[start:starts[i + 1] if i + 1 < len(starts) else len(lines)])
            for i, start in enumerate(starts)]


def step_env(step):
    return step_mapping(step, "env")


def step_mapping(step, field):
    return mapping_at(step, field, 8)


def mapping_at(text, field, indent):
    result, in_env = {}, False
    for depth, key, value in yaml_records(text):
        if depth <= indent:
            in_env = depth == indent and key == field and value == ""
        elif in_env and depth == indent + 2:
            result[key] = value
    return result


def identity_env():
    return {
        "REPO": "${{ github.repository }}",
        "HEAD_REPO": "${{ github.event.pull_request.head.repo.full_name || '' }}",
        "HEAD_IS_FORK": "${{ toJSON(github.event.pull_request.head.repo.fork) }}",
        "DRAFT": "${{ toJSON(github.event.pull_request.draft) }}",
        "BASE_REF": "${{ github.event.pull_request.base.ref || '' }}",
        "BASE_SHA": "${{ github.event.pull_request.base.sha || '' }}",
        "HEAD_SHA": "${{ github.event.pull_request.head.sha || '' }}",
        "PR_NUMBER": "${{ github.event.pull_request.number }}",
        "PR_AUTHOR": "${{ github.event.pull_request.user.login || '' }}",
        "TRIGGERING_ACTOR": "${{ github.triggering_actor || '' }}",
        "ACTOR": "${{ github.actor || '' }}",
        "GH_TOKEN": "${{ github.token }}",
    }


def install_actionlint(directory):
    directory = safe_path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    archive = safe_path(directory / "actionlint.tar.gz")
    print(f"Files to read: {json.dumps([str(archive)])}", flush=True)
    subprocess.run([
        "curl", "--fail", "--silent", "--show-error", "--location",
        "--proto", "=https", "--tlsv1.2", "--output", str(archive),
        "https://github.com/rhysd/actionlint/releases/download/v1.7.12/actionlint_1.7.12_linux_amd64.tar.gz",
    ], check=True)
    require(hashlib.sha256(archive.read_bytes()).hexdigest()
            == "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8",
            "actionlint archive checksum differs")
    with tarfile.open(archive) as package:
        print("Archive member to read: actionlint", flush=True)
        member = package.getmember("actionlint")
        require(member.isfile(), "actionlint archive member is not a regular file")
        binary = safe_path(directory / "actionlint")
        binary.write_bytes(package.extractfile(member).read())
    binary.chmod(0o700)
    return binary


def admit_workflows(env, api=gh_json):
    repo, head = env["REPO"], env["HEAD_SHA"]
    require(SHA.fullmatch(head), "invalid head SHA")
    entries = select_blobs(api(f"repos/{repo}/git/trees/{head}?recursive=1"))
    print("Head files fetched as data: " + json.dumps([e["path"] for e in entries]), flush=True)
    sources = {
        e["path"]: workflow_text(decode_blob(e, api(f"repos/{repo}/git/blobs/{e['sha']}")))
        for e in entries
    }
    # Shape checks precede actionlint; semantic rules follow its syntax parse.
    for path, text in sources.items():
        if path.endswith((".yml", ".yaml")):
            yaml_records(text)
    root = safe_path(Path(env["RUNNER_TEMP"]) / "gke-pr-data")
    root.mkdir()
    for path, text in sources.items():
        destination = safe_path(root.joinpath(*path.split("/")))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text, encoding="utf-8")
    config = safe_path(Path.cwd() / ".github/actionlint.yaml")
    print("Files to read: " + json.dumps([str(config), *[
        str(root / p) for p in sources
    ]]), flush=True)
    binary = install_actionlint(Path(env["RUNNER_TEMP"]) / "gke-pr-tools")
    workflows = [str(root / p) for p in sources
                 if p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml"))]
    require(bool(workflows), "no workflow files fetched")
    subprocess.run([str(binary), "-config-file", str(config), "-shellcheck=", "-pyflakes=", *workflows],
                   cwd=root, check=True)
    check_workflows(sources)


def proof_success(needs, expected, skipped=frozenset()):
    return (isinstance(needs, dict) and set(needs) == set(expected)
            and all(isinstance(row, dict)
                    and row.get("result") == ("skipped" if name in skipped else "success")
                    for name, row in needs.items())
            and isinstance(needs["admit"].get("outputs"), dict)
            and needs["admit"].get("outputs", {}).get("allowed") == "true")


def report_result(env, api=gh_json):
    docs_only = False
    try:
        # Decide from the installed base caller, never from supplied NEEDS.
        # A new installed caller cannot accept old NEEDS.
        root = Path(__file__).resolve().parents[1]
        installed = read_sources(root, [".github/workflows/gke-pr.yml"])
        installed_jobs = jobs(installed[".github/workflows/gke-pr.yml"])
        expected = set(installed_jobs)
        # Collection is a direct prerequisite of test-check, not of result.
        if "pytest-collect" in expected:
            require(value_at(installed_jobs["test-check"], 4, "needs") ==
                    "[admit, workflow-lint, package-files, pytest, pytest-collect]",
                    "installed collection dependency differs")
            expected.remove("pytest-collect")
        old = POD_JOBS | {"admit", "test-check", "result"}
        if "native-checks" in installed_jobs:
            old.add("native-checks")
        require(expected in (old, old | {"engine-main"}), "installed caller inventory differs")
        has_native = "engine-main" in expected
        # Only an installed caller whose admit publishes the docs verdict may
        # skip legs, and then exactly the pod legs and test-check are skipped.
        has_docs = "docs_only" in mapping_at(installed_jobs["admit"], "outputs", 4)
        expected -= {"result"}
        needs = json.loads(env["NEEDS"])
        admit = needs.get("admit") if isinstance(needs, dict) else None
        outputs = admit.get("outputs") if isinstance(admit, dict) else None
        docs_only = has_docs and isinstance(outputs, dict) and outputs.get("docs_only") == "true"
        skipped = POD_JOBS | {"test-check"} if docs_only else set()
        if "native-checks" in expected:
            require(isinstance(outputs, dict) and outputs.get("native_checks") in ("true", "false"),
                    "native checks decision missing")
            if outputs["native_checks"] == "false":
                skipped.add("native-checks")
        passed = (proof_success(needs, expected, skipped)
                  and needs["admit"]["outputs"].get("head_sha") == env["HEAD_SHA"]
                  and needs["admit"]["outputs"].get("base_sha") == env["BASE_SHA"]
                  and (not has_native
                       or native_success(needs["engine-main"].get("outputs"), env)))
    except (ValueError, KeyError, TypeError):
        passed = False
    # Refusals still publish failure on the immutable event head. No artifact
    # or head checkout is used. A stale run cannot publish success.
    try:
        authorize(env, api)
    except (ValueError, KeyError, TypeError, subprocess.CalledProcessError):
        passed = False
    require(SHA.fullmatch(env["HEAD_SHA"]), "invalid status head SHA")
    state = "success" if passed else "failure"
    description = ((DOCS_DESCRIPTION if docs_only else "Full PR checks passed") if passed
                   else "PR admission or checks failed")
    subprocess.run([
        "gh", "api", "--method", "POST", f"repos/{env['REPO']}/statuses/{env['HEAD_SHA']}",
        "-f", "context=gate", "-f", f"state={state}",
        "-f", f"description={description}",
        "-f", f"target_url={env['GITHUB_SERVER_URL']}/{env['REPO']}/actions/runs/{env['GITHUB_RUN_ID']}",
    ], check=True)
    require(passed, "PR admission or checks failed")


def native_success(outputs, env):
    if not isinstance(outputs, dict):
        return False
    if not all(isinstance(value, str) for value in outputs.values()):
        return False
    if not (
        outputs.get("decision_result") == "success"
        and outputs.get("source_event") == "pull_request"
        and outputs.get("base") == env["BASE_SHA"]
        and outputs.get("head") == env["HEAD_SHA"]
        and outputs.get("definition") == env["DEFINITION_SHA"]
        and SHA.fullmatch(outputs.get("tree", ""))
        and re.fullmatch(r"[0-9a-f]{64}", outputs.get("plan", ""))
    ):
        return False
    return (
        outputs.get("native") == "true" and outputs.get("native_result") == "success"
        and outputs.get("mode") == outputs.get("execution_mode") == "touched"
        and outputs.get("coverage_complete") == "true"
        and re.fullmatch(r"[0-9a-f]{64}", outputs.get("inventory", ""))
        and outputs.get("executed_plan") == outputs["plan"]
    ) or (
        outputs.get("native") == "false" and outputs.get("native_result") == "skipped"
        and outputs.get("mode") == "skip"
        and outputs.get("execution_mode", "") == ""
        and outputs.get("inventory", "") == ""
        and outputs.get("coverage_complete", "") == ""
        and outputs.get("executed_plan", "") == ""
    )


def main():
    require(len(sys.argv) == 2, "expected one admission mode")
    env = dict(os.environ)
    if sys.argv[1] == "--identity":
        base, head = authorize(env)
        output = safe_path(env["GITHUB_OUTPUT"])
        print(f"File to append: {output}", flush=True)
        with output.open("a", encoding="utf-8") as stream:
            stream.write(f"base_sha={base}\nhead_sha={head}\n")
    elif sys.argv[1] == "--workflows":
        admit_workflows(env)
    elif sys.argv[1] == "--result":
        report_result(env)
    elif sys.argv[1] == "--proof-identity":
        authorize_proof(env)
    elif sys.argv[1] == "--push-identity":
        authorize_push(env)
    elif sys.argv[1] == "--native-check":
        report_native_check(env)
    elif sys.argv[1] == "--lint":
        root = Path.cwd()
        paths = workflow_paths(root)
        sources = read_sources(root, paths)
        check_workflows(sources)
        config = safe_path(root / ".github/actionlint.yaml")
        script = safe_path(root / "scripts/check_workflow_app_environments.py")
        print("Files to read: " + json.dumps([str(config), str(script)]), flush=True)
        binary = install_actionlint(Path(env["RUNNER_TEMP"]) / "gke-pr-tools")
        workflow_files = [p for p in paths if p.startswith(".github/workflows/")]
        subprocess.run([str(binary), "-config-file", str(config), "-shellcheck=", "-pyflakes=", *workflow_files],
                       check=True)
        subprocess.run(["python3", str(script)], check=True)
    else:
        raise ValueError("unknown admission mode")
    return 0


def identity_fixture():
    env = {
        "REPO": "owner/project", "HEAD_REPO": "owner/project", "HEAD_IS_FORK": "false",
        "DRAFT": "false", "BASE_REF": "main", "BASE_SHA": "a" * 40,
        "HEAD_SHA": "b" * 40, "PR_NUMBER": "7", "PR_AUTHOR": "author",
        "TRIGGERING_ACTOR": "rerunner", "ACTOR": "actor",
    }
    responses = {f"repos/owner/project/collaborators/{name}/permission": {"permission": "write"}
                 for name in ("author", "rerunner", "actor")}
    responses["repos/owner/project/pulls/7"] = {
        "state": "open", "draft": False, "base": {"ref": "main"},
        "head": {"sha": env["HEAD_SHA"], "repo": {"full_name": env["REPO"], "fork": False}},
    }
    return env, responses


def test_identity_accepts_only_write_actors():
    env, responses = identity_fixture()
    calls = []

    def api(endpoint):
        calls.append(endpoint)
        return responses[endpoint]

    assert authorize(env, api) == (env["BASE_SHA"], env["HEAD_SHA"])
    assert calls == [
        "repos/owner/project/collaborators/author/permission",
        "repos/owner/project/collaborators/rerunner/permission",
        "repos/owner/project/collaborators/actor/permission",
        "repos/owner/project/pulls/7",
    ]


def test_identity_refusals():
    import copy
    import pytest

    for name, change, message in [
        ("fork", {"HEAD_IS_FORK": "true"}, "fork"),
        ("foreign", {"HEAD_REPO": "outside/project"}, "repository"),
        ("draft", {"DRAFT": "true"}, "draft"),
        ("base", {"BASE_REF": "other"}, "base"),
        ("bad-base-sha", {"BASE_SHA": "bad"}, "SHA"),
        ("bad-head-sha", {"HEAD_SHA": "bad"}, "SHA"),
        ("empty-actor", {"ACTOR": ""}, "login"),
    ]:
        env, responses = identity_fixture()
        env.update(change)
        with pytest.raises(ValueError, match=message):
            authorize(env, lambda endpoint: responses[endpoint])
    for login in ("author", "rerunner", "actor"):
        for permission in ("read", "triage", "none", "", "write\nnone"):
            env, responses = identity_fixture()
            responses[f"repos/owner/project/collaborators/{login}/permission"] = {
                "permission": permission,
            }
            with pytest.raises(ValueError, match=f"{login}.*write permission"):
                authorize(env, lambda endpoint: responses[endpoint])
    env, responses = identity_fixture()
    live = responses["repos/owner/project/pulls/7"]
    for field, value, message in [
        ("state", "closed", "open"),
        ("draft", True, "draft"),
        ("head", {**live["head"], "sha": "c" * 40}, "live head"),
        ("head", {**live["head"], "repo": {"full_name": "outside/project", "fork": False}}, "live repository"),
        ("head", {**live["head"], "repo": {"full_name": env["REPO"], "fork": True}}, "live repository"),
        ("base", {"ref": "other"}, "live base"),
    ]:
        changed = copy.deepcopy(responses)
        changed["repos/owner/project/pulls/7"][field] = value
        with pytest.raises(ValueError, match=message):
            authorize(env, lambda endpoint: changed[endpoint])
    with pytest.raises(RuntimeError, match="API unavailable"):
        authorize(env, lambda endpoint: (_ for _ in ()).throw(RuntimeError("API unavailable")))


def test_tree_refusals_and_nested_action():
    import pytest

    entry = {
        "path": ".github/actions/nested/action.yml", "type": "blob",
        "mode": "100644", "size": 1, "sha": "d" * 40,
    }
    tree = {"truncated": False, "tree": [
        {"path": ".github/actions/nested", "type": "tree", "mode": "040000"},
        entry,
    ]}
    assert select_blobs(tree) == [entry]
    for changes, message in [
        ({"type": "commit"}, "entry type"),
        ({"mode": "120000"}, "mode"),
        ({"path": ".github/workflows/evil.yml\n"}, "path"),
        ({"path": ".github/actions/../evil.yml"}, "path"),
        ({"path": ".github/actions/token.env"}, "protected"),
        ({"path": ".github/actions/.ssh/key"}, "protected"),
        ({"size": 1024 * 1024 + 1}, "1 MiB"),
        ({"size": True}, "size"),
    ]:
        with pytest.raises(ValueError, match=message):
            select_blobs({"truncated": False, "tree": [{**entry, **changes}]})
    with pytest.raises(ValueError, match="truncated"):
        select_blobs({**tree, "truncated": True})
    with pytest.raises(ValueError, match="100"):
        select_blobs({"truncated": False, "tree": [
            {**entry, "path": f".github/actions/item{i}.yml"} for i in range(101)
        ]})
    with pytest.raises(ValueError, match="4 MiB"):
        select_blobs({"truncated": False, "tree": [
            {**entry, "path": f".github/actions/item{i}.yml", "size": 1024 * 1024}
            for i in range(5)
        ]})
    with pytest.raises(ValueError, match="blob length"):
        decode_blob(entry, {"encoding": "base64", "content": "YWI="})


def test_yaml_refusals_and_real_workflow_positive_control():
    import pytest

    for text, message in [
        ("a: &route value\n", "anchor"),
        ("a: *route\n", "alias"),
        ("a: !tag value\n", "tag"),
        ("a:\n  <<: *route\n", "merge"),
        ("a: 1\na: 2\n", "duplicate"),
        ('"runs\\x2don": x\n', "escaped"),
        ("a: 1\n---\nb: 2\n", "document"),
        ("? runs-on\n: x\n", "explicit"),
        ("a:\n\tb: 1\n", "tab"),
        ("a: 1\rb: 2\n", "control"),
        ("\ufeffa: 1\n", "control"),
        ("a: \u202ehello\n", "control"),
        ("a: \x00\n", "control"),
        ('"runs-\n on": x\n', "structure"),
        ("runs-on: {group: gke-runners}\n", "literal"),
        ("runs-on: ${{ fromJSON(inputs.runner) }}\n", "literal"),
        ("permissions: {contents: read, contents: write}\n", "permissions"),
        ("uses: [actions/checkout@main]\n", "flow"),
        ("uses: ./.github/actions/../../.ssh/key\n", "protected"),
        ('uses: "./.github/actions/\\x2e\\x2e/key"\n', "plain literal"),
        ("uses: ./.github/actions/token.env\n", "protected"),
        ("a: [*route]\n", "anchor"),
        ("a: " + "x" * 4096 + "\n", "line length"),
        ("a:\n" + "  # row\n" * 20000, "line count"),
        ("  " * 41 + "a: 1\n", "depth"),
    ]:
        with pytest.raises(ValueError, match=message):
            yaml_records(text)
    with pytest.raises(ValueError, match="UTF-8"):
        workflow_text(b"\xff")
    yaml_records(
        "permissions: {contents: read}\n"
        "a: ${{ success() && github.actor != '' }}\n"
        "run: |\n  echo '*.yml ${{ env.VALUE }}'\n  echo '&text'\n"
    )
    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    check_workflows(sources)


def test_plain_if_boolean_operators_are_not_yaml_anchor_tokens():
    # Raw if conditions are expressions too. Anchor syntax is positional;
    # rejecting every ampersand would refuse a real workflow condition.
    records = yaml_records(
        "if: needs.changes.outputs.code == 'true' && github.ref == 'refs/heads/main'\n"
        "permissions: {}\n"
    )
    assert records[0] == (
        0, "if", "needs.changes.outputs.code == 'true' && github.ref == 'refs/heads/main'",
    )
    inline = yaml_records(
        "steps:\n"
        "  - run: |\n"
        "      echo script\n"
        "    env:\n"
        "      AUTH: value\n"
    )
    assert (4, "env", "") in inline
    assert (6, "AUTH", "value") in inline


def test_pytest_evidence_admission_requires_the_exact_upload():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    # This is the real candidate, judged by the actual admission entry point.
    check_workflows(sources)
    push = ".github/workflows/test.yml"
    sources[push] = common_engine_turn(sources[push])
    for path in (".github/workflows/gke-pr.yml", ".github/workflows/test.yml"):
        real = sources[path]
        body = jobs(real)["pytest"]
        steps = common_pytest_steps(body)
        assert len(steps) == 5
        suite, upload = steps[3:]
        command = runs(suite)[0]
        assert command == "python -m pytest -q -n auto -rs --junitxml=pytest-results.xml"
        action = value_at(upload, 8, "uses")
        inputs = step_mapping(upload, "with")
        is_pr = path.endswith("/gke-pr.yml")
        proof = ("pytest: proof commands differ" if is_pr else
                 "test.yml pytest: the run lines differ from the pinned commands of the pytest job")
        conditional = ("pytest: proof steps must not be skipped" if is_pr else
                       "test.yml pytest: JUnit upload differs")
        shape = ("pytest: exact JUnit upload must immediately follow pytest" if is_pr else
                 "test.yml pytest: the steps must be the checkout, the Python setup, "
                 "the install line, the test line and the JUnit upload")
        absent_condition = ("pytest: exact JUnit upload must immediately follow pytest"
                            if is_pr else conditional)
        rows = [
            ("no skip reasons", suite, " -rs", "", proof),
            ("no JUnit output", suite, " --junitxml=pytest-results.xml", "", proof),
            ("empty JUnit destination", suite, "--junitxml=pytest-results.xml",
             "--junitxml=", proof),
            ("another JUnit destination", suite, "--junitxml=pytest-results.xml",
             "--junitxml=other-results.xml", proof),
            ("flags in a comment", suite, command,
             "python -m pytest -q -n auto # -rs --junitxml=pytest-results.xml", proof),
            ("echoed pytest", suite, command, "echo " + command, proof),
            ("missing upload", upload, upload, "", shape),
            ("duplicate upload", upload, upload, upload + upload, shape),
            ("no failure condition", upload, "        if: always()\n", "", absent_condition),
            ("success-only upload", upload, "if: always()", "if: success()", conditional),
            ("conditional always", upload, "if: always()",
             "if: always() && matrix.shard != 4", conditional),
            ("another pinned action", upload, action, action.split("@")[0] + "@" + "e" * 40,
             conditional),
            ("another action", upload, action, "actions/download-artifact@" + "e" * 40,
             conditional),
            ("no artifact name", upload, "          name: " + inputs["name"] + "\n", "",
             conditional),
            ("fixed Python version", upload, "${{ matrix.python-version }}", "3.11", conditional),
            ("fixed shard", upload, "${{ matrix.shard }}", "1", conditional),
            ("missing run attempt", upload, "-${{ github.run_attempt }}", "", conditional),
            ("fixed run attempt", upload, "${{ github.run_attempt }}", "1", conditional),
            ("run attempt only in a comment", upload, "-${{ github.run_attempt }}",
             " # ${{ github.run_attempt }}", conditional),
            ("no upload path", upload, "          path: " + inputs["path"] + "\n", "", conditional),
            ("wrong upload path", upload, "path: " + inputs["path"], "path: other-results.xml",
             conditional),
            ("wildcard upload path", upload, "path: " + inputs["path"], "path: '*.xml'", conditional),
            ("no missing-file policy", upload, "          if-no-files-found: error\n", "",
             conditional),
            ("ignored missing XML", upload, "if-no-files-found: error", "if-no-files-found: ignore",
             conditional),
            ("extra upload input", upload, "          if-no-files-found: error\n",
             "          if-no-files-found: error\n          overwrite: true\n", conditional),
            ("extra upload command", upload, "        with:\n",
             "        run: echo done\n        with:\n", conditional if is_pr else shape),
            ("unrecorded path continuation", upload, "          path: " + inputs["path"] + "\n",
             "          path: " + inputs["path"] + "\n            - other-results.xml\n",
             conditional if is_pr else
             "test.yml pytest: every line of the job must be a comment, a blank line or a key with its value"),
        ]
        for label, step, before, after, message in rows:
            changed = replace_once(step, before, after)
            mutant = replace_once(real, body, replace_once(body, step, changed))
            assert mutant != real, label
            with pytest.raises(ValueError, match=re.escape(message)):
                check_workflows({**sources, path: mutant})
        # The upload is permitted only after the real pytest invocation.
        moved = replace_once(body, suite + upload, upload.rstrip("\n") + "\n" + suite + "\n")
        with pytest.raises(ValueError, match=re.escape(shape)):
            check_workflows({**sources, path: replace_once(real, body, moved)})
        for step in steps[:4]:
            lines = step.splitlines(keepends=True)
            changed = lines[0] + "        if: always()\n" + "".join(lines[1:])
            mutant = replace_once(real, body, replace_once(body, step, changed))
            message = ("pytest: proof steps must not be skipped" if is_pr else
                       "test.yml pytest: executable steps must not have an if")
            with pytest.raises(ValueError, match=re.escape(message)):
                check_workflows({**sources, path: mutant})


def test_matching_pytest_upload_mutations_do_not_expand_trusted_policy():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    check_workflows(sources)
    paths = (".github/workflows/gke-pr.yml", ".github/workflows/test.yml")
    sources[paths[1]] = common_engine_turn(sources[paths[1]])
    for before, after in [
        ("actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
         "actions/upload-artifact@" + "e" * 40),
        ("${{ matrix.python-version }}", "3.11"),
        ("${{ matrix.shard }}", "1"),
        ("-${{ github.run_attempt }}", ""),
        ("${{ github.run_attempt }}", "1"),
        ("-${{ github.run_attempt }}", " # ${{ github.run_attempt }}"),
        ("path: pytest-results.xml", "path: release.json"),
        ("if-no-files-found: error", "if-no-files-found: ignore"),
    ]:
        mutant = dict(sources)
        for path in paths:
            real = sources[path]
            body = jobs(real)["pytest"]
            upload = common_pytest_steps(body)[4]
            changed = replace_once(upload, before, after)
            mutant[path] = replace_once(real, body, replace_once(body, upload, changed))
        # Equal action lists and inputs are insufficient: the trusted pin and fields
        # must still be checked when both workflows carry the same unapproved value.
        with pytest.raises(ValueError, match="pytest: proof steps must not be skipped"):
            check_workflows(mutant)


def test_pytest_upload_condition_does_not_apply_to_other_pod_jobs():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    check_workflows(sources)
    path = ".github/workflows/gke-pr.yml"
    real = sources[path]
    bodies = jobs(real)
    upload = step_blocks(bodies["pytest"])[4]
    for name in ("workflow-lint", "package-files"):
        body = bodies[name]
        changed = body.rstrip("\n") + "\n" + upload
        mutant = replace_once(real, body, changed)
        with pytest.raises(ValueError, match=name + ": proof steps must not be skipped"):
            check_workflows({**sources, path: mutant})


def test_pytest_admission_rejects_the_real_parent_without_evidence():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    check_workflows(sources)
    parent_sources = dict(sources)
    parent_sources.pop(SHARED_CHECKS, None)
    for path in (".github/workflows/gke-pr.yml", ".github/workflows/test.yml"):
        parent = subprocess.run(
            ["git", "show", "ecbbfe392f993e8ce6d4cf12067f44b1b95dcf51:" + path],
            cwd=root, capture_output=True, text=True,
        )
        assert parent.returncode == 0, parent.stdout + parent.stderr
        parent_sources[path] = parent.stdout
    with pytest.raises(ValueError, match="pytest: proof commands differ"):
        check_workflows(parent_sources)


def test_real_workflow_mutations():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    original = sources[".github/workflows/gke-pr.yml"]
    for before, after, message in [
        ("pull_request_target:", "pull_request:", "trigger"),
        ("permissions: {}", "permissions: {contents: write}", "permissions"),
        ("runs-on: ubuntu-24.04", "runs-on: gke-8cpu-16gb-amd64", "runner"),
        ("persist-credentials: false", "persist-credentials: true", "checkout"),
        ("ref: ${{ github.sha }}", "ref: ${{ github.event.pull_request.head.sha }}", "checkout"),
        ("--identity", "--workflows", "identity"),
        ('echo "allowed=true"', 'echo "allowed=false"', "last admission"),
        ("\n    if: always()\n", "\n    if: success()\n", "always"),
        ("npm ci", "npm ci\n          echo '${{ github.event.pull_request.title }}'", "interpolation"),
        ("permissions: {contents: read}", "permissions: {contents: read, id-token: write}", "id-token"),
        ("    runs-on: ubuntu-24.04", "    environment: release\n    runs-on: ubuntu-24.04", "environment"),
        ("        run: npm run gate:full", "        run: echo '${{ secrets.TOKEN }}'", "secret"),
        ("        run: npm run gate:full", "        run: echo \"${{ secrets['TOKEN'] }}\"", "secret"),
        ("        run: npm run gate:full", "        run: echo '${{ toJSON(secrets) }}'", "secret"),
        ('          node-version: "22"', '          node-version: "22"\n          cache: npm', "cache"),
        ("          package-manager-cache: false", "          package-manager-cache: true", "automatic package-manager cache"),
        ("        id: allowed\n", "        id: allowed\n        if: always()\n", "hosted checks"),
        ("      allowed: ${{ steps.allowed.outputs.allowed }}", "      allowed: 'true'", "output binding"),
        ("          HEAD_SHA: ${{ steps.identity.outputs.head_sha }}", "          HEAD_SHA: ${{ github.sha }}", "identity head"),
        ("    types: [opened, synchronize, reopened, ready_for_review, converted_to_draft]",
         "    types: [opened, synchronize, reopened, ready_for_review, converted_to_draft]\n  workflow_dispatch:",
         "extra events"),
        ("        run: npm run gate:full", "        run: timeout 30 npm run gate:full", "time limit"),
        ("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-24.04\n    timeout-minutes: 15", "time limit"),
        ("        run: npm run gate:full", "        run: true", "proof commands"),
        ("        run: python -m pytest -q -n auto -rs --junitxml=pytest-results.xml\n",
         "        run: echo pytest\n", "proof commands"),
        ('      PYTHONHASHSEED: "0"', '      PYTHONHASHSEED: ${{ toJSON(github) }}', "pod environment"),
        ("      - name: Run the test suite\n", "      - name: Run the test suite\n"
         "        env:\n          AUTH: ${{ toJSON(github) }}\n", "step environment"),
    ]:
        assert before in original, before
        with pytest.raises(ValueError, match=message):
            check_workflows({**sources, ".github/workflows/gke-pr.yml": original.replace(before, after, 1)})
    with pytest.raises(ValueError, match="GKE routing"):
        check_workflows({**sources, ".github/workflows/extra.yml":
                         "on: pull_request\njobs:\n  evil:\n    runs-on: gke-8cpu-16gb-amd64\n"})
    with pytest.raises(ValueError, match="cache"):
        check_workflows({**sources, ".github/workflows/extra.yml":
                         "on: push\njobs:\n  evil:\n    runs-on: ubuntu-24.04\n"
                         "    steps:\n      - uses: actions/cache/restore@" + "e" * 40 + "\n"})
    with pytest.raises(ValueError, match="block structure"):
        check_workflows({**sources, ".github/workflows/extra.yml":
                         "on: push\njobs:\n  hidden: {runs-on: '${{ inputs.runner }}'}\n"
                         "  visible:\n    runs-on: ubuntu-24.04\n"})
    for manifest in (
        '{"packageManager":"npm@11"}',
        '{"devEngines":{"packageManager":{"name":"npm","version":"11"}}}',
    ):
        with pytest.raises(ValueError, match="remaining trusted setup-node default"):
            check_workflows({**sources, "package.json": manifest})
    for path in (".github/workflows/gate.yml", ".github/workflows/extra.yml"):
        text = sources.get(path, "on:\n  workflow_dispatch:\njobs:\n  hosted:\n    runs-on: ubuntu-24.04\n")
        mutant = text.replace("on:\n", "on:\n  pull_request_target:\n", 1)
        with pytest.raises(ValueError, match="target trigger outside admission"):
            check_workflows({**sources, path: mutant})
    for trigger in (
        "on: pull_request_target",
        "on: [push, pull_request_target]",
        "on: {pull_request_target: {types: [opened]}}",
    ):
        with pytest.raises(ValueError, match="target trigger outside admission"):
            check_workflows({**sources, ".github/workflows/extra.yml":
                             trigger + "\njobs:\n  hosted:\n    runs-on: ubuntu-24.04\n"})


def replace_once(text, before, after):
    """Replace a text that must occur exactly once, so no replacement is a silent no-op."""
    assert text.count(before) == 1, before
    return text.replace(before, after, 1)


def balanced_fixture():
    """Candidate workflow data for the base checker, before the YAML is installed."""
    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    pr, push = ".github/workflows/gke-pr.yml", ".github/workflows/test.yml"
    if "pytest-collect" in jobs(sources[pr]):
        return {**sources, push: common_engine_turn(sources[push])}
    for path in (pr, push):
        text = balanced_part_workflow(sources[path], WORKFLOW_SHARDS)
        count = collection_job(pr=path == pr, docs=False)
        text = replace_once(text, "  test-check:\n",
                            "  pytest-collect:\n" + count + "\n  test-check:\n")
        body = jobs(text)["test-check"]
        updated = replace_once(body, "package-files, pytest]", "package-files, pytest, pytest-collect]")
        if path == pr:
            updated = replace_once(updated, "    permissions: {}", "    permissions: {contents: read}")
            updated = replace_once(updated, '", "pytest"}', '", "pytest", "pytest-collect"}')
            start = "      - name: Require actual successful test legs"
        else:
            updated = replace_once(updated, r'[\"pytest\"]', r'[\"pytest\",\"pytest-collect\"]')
            start = '      - name: "Require success or independently proven cheap skips"'
        updated = replace_once(updated, start, count_steps(pr=path == pr) + start)
        sources[path] = replace_once(text, body, updated)

    # Keep the real native selection in the part job. Only its scheduling,
    # build and cache records are relevant to admission.
    text = sources[push]
    native = jobs(text)["reference-engine"]
    checks = native[native.index('      - name: "Run native host'):]
    builds = ""
    for job, directory in ENGINE_BUILDS.items():
        checkout, restore, save = engine_cache_steps(directory)
        builds += (
            f"  {job}:\n    needs: [authz, changes]\n"
            "    if: needs.changes.outputs.code == 'true'\n"
            "    runs-on: ubuntu-24.04\n    steps:\n" + checkout + restore
            + "      - name: Build archive\n"
            "        if: steps.restore.outputs.cache-hit != 'true'\n"
            "        run: cmake --build engine/build\n" + save + "\n"
        )
    additions = builds + """  refresh-durations:
    needs: [pytest, pytest-collect]
    if: github.ref == 'refs/heads/main' && (github.event_name == 'push' || github.event_name == 'workflow_dispatch')
    runs-on: ubuntu-24.04
    steps:
""" + REFRESH_INPUTS + """

  native-check:
    needs: [build-engine-main, build-reference-engine]
    runs-on: ubuntu-24.04
    strategy:
      fail-fast: false
      matrix:
        shard: [1, 2, 3]
    env:
      PF_TEST_SHARD: "${{ matrix.shard }}/3"
    steps:
""" + checks + """  reference-engine:
    name: reference-engine
    needs: [native-check]
    if: always()
    runs-on: ubuntu-24.04
    steps:
      - run: python3 -I scripts/ci_pytest.py merge

"""
    sources[push] = replace_once(text, "  reference-engine:" + native, additions)
    return sources


def pytest_engine_job(parts):
    """Proposed push job. Collection sees the same corpus and reference as every part."""
    axis = json.dumps(["collection", *map(str, range(1, parts + 1))])
    return r"""    name: pytest (3.12, ${{ matrix.shard }})
    needs: [build-engine-main, build-reference-engine]
    runs-on: ubuntu-24.04
    strategy:
      fail-fast: false
      matrix:
        shard: @axis@
    env:
      PF_CI_LABELS: '["ubuntu-24.04"]'
      PYTHONHASHSEED: "0"
      CXX: /usr/bin/g++
      ENGINE_SHA: ${{ needs.build-engine-main.outputs.commit }}
      REFERENCE_ENGINE_SHA: ${{ needs.build-reference-engine.outputs.commit }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          ref: "${{ github.event.pull_request.head.sha || github.sha }}"
          fetch-depth: 0
          path: candidate
          persist-credentials: false
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          repository: pineforge-4pass/pineforge-engine
          ref: ${{ needs.build-engine-main.outputs.commit }}
          path: engine
          persist-credentials: false
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          repository: pineforge-4pass/pineforge-engine
          ref: ${{ needs.build-reference-engine.outputs.commit }}
          fetch-depth: 0
          path: reference-engine
          persist-credentials: false
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093
        with:
          pattern: native-build-*-${{ github.run_attempt }}
          merge-multiple: true
      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0
        with:
          python-version: "3.12"
      - name: Unpack the resolved builds and set the test inputs
        shell: bash
        run: |
          set -euo pipefail
          for dir in engine reference-engine; do
            tar --zstd -xf "$dir.tar.zst"
            expected="$ENGINE_SHA"
            if [[ "$dir" == reference-engine ]]; then expected="$REFERENCE_ENGINE_SHA"; fi
            actual=$(cat "$dir/build/commit")
            if [[ ! "$expected" =~ ^[0-9a-f]{40}$ || "$actual" != "$expected" ]]; then
              echo "::error::NOT COMPARED: $dir archive $actual, checkout $expected"
              exit 1
            fi
          done
          work="$GITHUB_WORKSPACE"
          eigen="$work/engine/build/_deps/eigen-src"
          if [[ ! -f "$eigen/Eigen/Dense" ]]; then eigen=/usr/include/eigen3; fi
          feed="$work/engine/corpus/data/ohlcv_ETH-USDT-USDT_1m.csv"
          hourly="$work/candidate/tests/fixtures/binance_btcusdt_1h_2024_jan_feb.csv"
          for path in "$CXX" "$eigen/Eigen/Dense" "$feed" "$hourly" \
                      "$work/engine/include/pineforge/engine.hpp" \
                      "$work/engine/build/include/pineforge/version.h" \
                      "$work/engine/build/lib/libpineforge.a" \
                      "$work/engine/scripts/run_strategy.py" \
                      "$work/reference-engine/build/lib/libpineforge.a" \
                      "$work/reference-engine/scripts/run_strategy.py"; do
            if [[ ! -s "$path" ]]; then
              echo "::error::NOT COMPARED: expected nonempty native input, missing or empty: $path"
              exit 1
            fi
          done
          size=$(stat -c %s "$feed")
          if [[ "$size" -lt 1000000 ]]; then
            echo "::error::NOT COMPARED: expected corpus feed of at least 1000000 bytes, got $size"
            exit 1
          fi
          # Leave PINEFORGE_REQUIRE_NATIVE unset to keep duration-based sharding.
          {
            echo "PINEFORGE_ENGINE_INCLUDE=$work/engine/include"
            echo "PINEFORGE_GENERATED_INCLUDE=$work/engine/build/include"
            echo "PINEFORGE_ENGINE_LIB=$work/engine/build/lib/libpineforge.a"
            echo "PINEFORGE_EIGEN_INCLUDE=$eigen"
            echo "PINEFORGE_ENGINE_CORPUS=$work/engine/corpus"
            echo "PINEFORGE_REFERENCE_ENGINE=$work/reference-engine"
            echo "PINEFORGE_416_BTCUSDT_1H_FEED=$hourly"
            echo "PINEFORGE_BTCUSDT_1H_FEED=$hourly"
          } >> "$GITHUB_ENV"
          sudo apt-get update
          sudo apt-get install -y clang
          cd candidate
          python -m pip install -e ".[dev]"
      - name: Collect the engine suite
        if: matrix.shard == 'collection'
        working-directory: candidate
        env:
          PF_RECORD_COLLECTION: "1"
        run: python -m pytest --collect-only -q > collection.log
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9
        if: matrix.shard == 'collection'
        with:
          name: pytest-3.12-collection-${{ github.run_attempt }}
          path: candidate/collected.txt
          if-no-files-found: error
      - name: Run the engine suite
        if: matrix.shard != 'collection'
        working-directory: candidate
        env:
          PF_TEST_SHARD: "${{ matrix.shard }}/@parts@"
        run: python -m pytest -q -n auto -rs --junitxml=pytest-results.xml
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9
        if: always() && matrix.shard != 'collection'
        with:
          name: pytest-3.12-shard-${{ matrix.shard }}-${{ github.run_attempt }}
          path: candidate/pytest-results.xml
          if-no-files-found: error
""".replace("@axis@", axis).replace("@parts@", str(parts))


ENGINE_SKIP_STEPS = """      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093
        if: needs.authz.result == 'success' && needs.changes.outputs.code == 'true'
        with:
          pattern: native-part-[1-3]-${{ github.run_attempt }}
          path: reports
      - name: Check for engine inputs missing in every collecting job
        if: needs.authz.result == 'success' && needs.changes.outputs.code == 'true'
        run: python3 -I scripts/ci_pytest.py engine-skips
"""


def engine_layout_fixture():
    """Build the proposed layout in memory, before the push workflow changes."""
    sources = balanced_fixture()
    if SHARED_CHECKS in sources:
        # This proposal consumes the two build outputs directly in test.yml.
        sources = legacy_fixture(sources, revision="eb30e19d29d9f11ea8792a117ab8e0ed31e2bec6")
    path = ".github/workflows/test.yml"
    text = sources[path]
    for name in ("pytest", "pytest-collect"):
        body = jobs(text)[name]
        text = replace_once(text, body, replace_once(body, '"3.12", ', ""))
    text = replace_once(text, "  refresh-durations:\n    needs: [pytest, pytest-collect]\n",
                        "  pytest-engine:\n" + pytest_engine_job(WORKFLOW_SHARDS)
                        + "\n  refresh-durations:\n    needs: [pytest-engine]\n")
    text = replace_once(text, "package-files, pytest, pytest-collect]",
                        "package-files, pytest, pytest-collect, pytest-engine, native-check]")
    text = replace_once(text, r'[\"pytest\",\"pytest-collect\"]',
                        r'[\"pytest\",\"pytest-collect\",\"pytest-engine\",\"native-check\"]')
    counts = count_steps(pr=False)
    sources[path] = replace_once(text, counts, counts + ENGINE_SKIP_STEPS)
    return sources


def common_engine_turn(text):
    """The push workflow without the finer cut of Python 3.12: what every version shares."""
    if "        include: " not in text:
        return text
    _, variable = balanced_shard_lines(WORKFLOW_SHARDS)
    extra, divisor = engine_shard_values(WORKFLOW_SHARDS)
    text = replace_once(text, f"        include: {extra}\n", "")
    text = replace_once(text, f"      PF_TEST_SHARD: {divisor}\n", variable)
    return replace_once(text, f"        run: {ENGINE_PYTEST_COMMAND}\n" + DISK_STEP,
                        f"        run: {PYTEST_COMMAND}\n")


def shared_engine_fixture(finer=False):
    """The installed files with both builds in the Python 3.12 rows of main's matrix.

    Main judges a request by the rules it already has, so they admit this form before
    a request brings it.
    """
    sources = balanced_fixture()
    push = ".github/workflows/test.yml"
    text = sources[push]
    if value_at(jobs(text)["pytest"], 4, "needs") != MATRIX_ENGINE_NEEDS:
        for name in ("pytest", "pytest-collect"):
            body = jobs(text)[name]
            changed = replace_once(body, "    needs: [authz, changes]\n", f"    needs: {MATRIX_ENGINE_NEEDS}\n")
            setup = step_blocks(changed)[1]
            text = replace_once(text, body, replace_once(changed, setup, setup + MATRIX_ENGINE_STEPS))
        counts = count_steps(pr=False)
        text = replace_once(text, counts, counts + ENGINE_SKIP_STEPS)
        sources[SHARED_CHECKS] = replace_once(
            sources[SHARED_CHECKS], "        type: string\n", "        type: string\n" + SHARED_OUTPUTS)
    if finer and "        include: " not in text:
        parts = len(json.loads(mapping_at(jobs(text)["pytest"], "matrix", 6)["shard"]))
        axis, variable = balanced_shard_lines(parts)
        extra, divisor = engine_shard_values(parts)
        text = replace_once(text, axis, axis + f"        include: {extra}\n")
        text = replace_once(text, variable, f"      PF_TEST_SHARD: {divisor}\n")
        command = f"        run: {PYTEST_COMMAND}\n"
        text = replace_once(text, command, f"        run: {ENGINE_PYTEST_COMMAND}\n" + DISK_STEP)
    return {**sources, push: text}


SHARED_OUTPUTS = """    outputs:
      engine_sha:
        value: ${{ jobs.build-engine-main.outputs.commit }}
      reference_sha:
        value: ${{ jobs.build-reference-engine.outputs.commit }}
"""


def test_finer_engine_turn_is_admitted_whole_or_not_at_all():
    import pytest

    push, pr = ".github/workflows/test.yml", ".github/workflows/gke-pr.yml"
    check_workflows(shared_engine_fixture())
    sources = shared_engine_fixture(finer=True)
    check_workflows(sources)
    text = sources[push]
    last = f', {{python-version: "3.12", shard: {ENGINE_SHARDS}}}]'
    for before, after, reason in (
        (last, "]", "matrix differs"),
        (f"&& {ENGINE_SHARDS} ||", f"&& {ENGINE_SHARDS - 1} ||", "env differs"),
        (ENGINE_PYTEST_COMMAND, PYTEST_COMMAND, "run lines differ"),
        (DISK_STEP, "", "must print the disk"),
    ):
        with pytest.raises(ValueError, match=reason):
            check_workflows({**sources, push: replace_once(text, before, after)})
    # Neither lever alone, and none of them on the pull request side.
    common = shared_engine_fixture()
    if "        include: " not in common[push]:
        for before, after in ((PYTEST_COMMAND, ENGINE_PYTEST_COMMAND),
                              (f"        run: {PYTEST_COMMAND}\n", f"        run: {PYTEST_COMMAND}\n" + DISK_STEP)):
            with pytest.raises(ValueError, match="test.yml pytest: the (run lines|steps)"):
                check_workflows({**common, push: replace_once(common[push], before, after)})
    with pytest.raises(ValueError, match="pytest: proof commands differ"):
        check_workflows({**sources, pr: replace_once(sources[pr], PYTEST_COMMAND, ENGINE_PYTEST_COMMAND)})


def test_admit_engine_pytest_layout():
    check_workflows(engine_layout_fixture())


def test_shared_builds_require_matching_collection_and_execution():
    import pytest

    sources = shared_engine_fixture()
    push = ".github/workflows/test.yml"
    text = sources[push]
    collection = jobs(text)["pytest-collect"]
    setup = MATRIX_ENGINE_PRICE_STEPS if takes_kept_prices(collection) else MATRIX_ENGINE_STEPS
    # An older branch can still use the shared workflow for native checks
    # alone, but its collection cannot be paired with engine-enabled shards.
    plain = replace_once(collection, setup, "")
    plain = replace_once(plain, MATRIX_ENGINE_NEEDS, "[authz, changes]")
    mixed = replace_once(text, collection, plain)
    with pytest.raises(ValueError, match="test.yml pytest-collect differs|Actions cache outside"):
        check_workflows({**sources, push: mixed})

    previous = replace_once(mixed, setup, "")
    previous = replace_once(previous, MATRIX_ENGINE_NEEDS, "[authz, changes]")
    previous = replace_once(previous, ENGINE_SKIP_STEPS, "")
    shared = sources[SHARED_CHECKS]
    outputs = shared[shared.index("    outputs:\n"):shared.index("\npermissions:\n")]
    check_workflows({**sources, push: previous, SHARED_CHECKS: replace_once(shared, outputs, "")})


def test_guard_python_312_cannot_disappear_from_both_jobs():
    """Guard: the ordinary matrix has lost 3.12, so the engine job must run it."""
    import pytest

    sources = engine_layout_fixture()
    path = ".github/workflows/test.yml"
    body = jobs(sources[path])["pytest-engine"]
    changed = replace_once(body, 'python-version: "3.12"', 'python-version: "3.11"')
    sources[path] = replace_once(sources[path], body, changed)
    with pytest.raises(ValueError, match="test.yml pytest-engine:"):
        check_workflows(sources)


def test_guard_engine_pytest_must_match_the_other_part_counts():
    """Guard: ten is a valid split by itself, but not beside fifteen."""
    import pytest

    sources = engine_layout_fixture()
    path = ".github/workflows/test.yml"
    sources[path] = replace_once(sources[path], pytest_engine_job(15), pytest_engine_job(10))
    with pytest.raises(ValueError, match="test.yml pytest-engine:"):
        check_workflows(sources)


def test_guard_test_check_must_wait_for_engine_pytest():
    """Guard: downloading the reports must wait for their producer."""
    import pytest

    sources = engine_layout_fixture()
    path = ".github/workflows/test.yml"
    sources[path] = replace_once(sources[path], ", pytest-engine, native-check]", ", native-check]")
    with pytest.raises(ValueError, match="test.yml test-check count dependencies differ"):
        check_workflows(sources)


def base_admission():
    """Exercise the actual predecessor policy with the same candidate data."""
    path = "tests/test_gke_pr_admission.py"
    previous = subprocess.run(
        ["git", "show", "a89a1fd2b2fdf1e49473f6f8a2e1090407ac2310:" + path],
        cwd=Path(__file__).resolve().parents[1], check=True, capture_output=True,
    )
    policy = {"__name__": "pre_split_admission", "__file__": __file__}
    exec(compile(workflow_text(previous.stdout), path, "exec"), policy)
    return policy["check_workflows"]


def test_balanced_pytest_and_native_jobs_are_admitted():
    import pytest

    candidate = balanced_fixture()
    for name in ("gke-pr.yml", "test.yml"):
        bodies = jobs(candidate[".github/workflows/" + name])
        assert mapping_at(bodies["pytest"], "matrix", 6)["shard"] == (
            "[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]")
        assert mapping_at(bodies["pytest"], "env", 4)["PF_TEST_SHARD"] == '"${{ matrix.shard }}/15"'
        assert "pytest-collect" in bodies["test-check"]
    # Isolate the matrix refusal from the independent cache refusal below.
    old = legacy_fixture(candidate)
    paths = (".github/workflows/gke-pr.yml", ".github/workflows/test.yml")
    new_axes = {path: balanced_part_workflow(old[path], WORKFLOW_SHARDS) for path in paths}
    with pytest.raises(ValueError, match="matrix shard axis and PF_TEST_SHARD"):
        base_admission()({**old, **new_axes})
    check_workflows(candidate)
    with pytest.raises(ValueError, match="matrix shard axis and PF_TEST_SHARD"):
        check_workflows({**candidate, paths[0]: four_part_workflow(candidate[paths[0]])})
    with pytest.raises(ValueError, match="test.yml pytest: the matrix differs"):
        check_workflows({**candidate, paths[1]: four_part_workflow(candidate[paths[1]])})


def test_duration_refresh_waits_for_the_collection():
    import pytest

    push = ".github/workflows/test.yml"
    for candidate, producers in (
        (balanced_fixture(), "[pytest, pytest-collect]"),
        (engine_layout_fixture(), "[pytest-engine]"),
    ):
        text = candidate[push]
        refresh = jobs(text)["refresh-durations"]
        check_workflows(candidate)
        for needs in ("[pytest]", "[pytest-collect]", "[pytest, pytest-engine]"):
            changed = replace_once(refresh, "needs: " + producers, "needs: " + needs)
            with pytest.raises(ValueError, match="duration refresh needs the 3.12 parts and collection"):
                check_workflows({**candidate, push: replace_once(text, refresh, changed)})
        for artifact in ("shard-*", "collection"):
            pattern = f"pytest-3.12-{artifact}-" + "${{ github.run_attempt }}"
            changed = replace_once(refresh, pattern, "pytest-3.12-other-attempt")
            with pytest.raises(ValueError, match="duration refresh needs the 3.12 parts and collection"):
                check_workflows({**candidate, push: replace_once(text, refresh, changed)})


def test_balanced_pytest_requires_matching_allowed_part_counts():
    import pytest

    sources = balanced_fixture()
    pr, push = ".github/workflows/gke-pr.yml", ".github/workflows/test.yml"

    # Build the candidate independently of the counts admitted by the checker.
    def candidate(parts, divisor):
        result = dict(sources)
        for path in (pr, push):
            text = four_part_workflow(sources[path])
            axis = f"        shard: {list(range(1, parts + 1))}\n"
            variable = '      PF_TEST_SHARD: "${{ matrix.shard }}/' + str(divisor) + '"\n'
            text = replace_once(text, SHARD_AXIS_LINE, axis)
            result[path] = replace_once(text, SHARD_VARIABLE_LINE, variable)
        return result

    ten = candidate(10, 10)
    fifteen = candidate(15, 15)
    check_workflows(ten)
    check_workflows(fifteen)
    for parts, divisor in ((12, 12), (10, 15), (15, 10)):
        with pytest.raises(ValueError, match="matrix shard axis and PF_TEST_SHARD"):
            check_workflows(candidate(parts, divisor))
    with pytest.raises(ValueError, match="test.yml pytest: the matrix differs"):
        check_workflows({**ten, push: fifteen[push]})


def test_engine_cache_uses_the_checkout_commit_and_saves_only_on_main():
    import pytest

    candidate = balanced_fixture()
    path = SHARED_CHECKS if SHARED_CHECKS in candidate else ".github/workflows/test.yml"
    text = candidate[path]
    with pytest.raises(ValueError, match="Actions cache restore/save/input refused"):
        base_admission()(candidate)
    check_workflows(candidate)
    for name in ("build-engine-main", "build-reference-engine"):
        body = jobs(text)[name]
        assert body.count("key: linux-x64-release-") == 2
        key_end = "-v1-${{ steps.engine.outputs.commit }}"
        assert body.count(key_end) == 2
        for before, after in (
            ("          key: ", "          restore-keys: engine-\n          key: "),
            (key_end, "-v1-${{ github.sha }}"),
            (key_end, "-v1-abcd"),
            ("github.event_name == 'push'", "github.event_name == 'pull_request'"),
            ("github.ref == 'refs/heads/main'", "true"),
            ("actions/cache/restore@", "actions/cache@"),
            ("actions/cache/save@", "actions/cache/restore@"),
        ):
            changed = body.replace(before, after, 1)
            assert changed != body
            with pytest.raises(ValueError, match="cache"):
                check_workflows({**candidate, path: replace_once(text, body, changed)})


def kept_prices_fixture():
    """The installed files with the prices' cache: one run of main keeps the copy, each engine part takes it.

    Main judges a request by the rules it already has, so they admit this form before
    a request brings it.
    """
    sources = shared_engine_fixture(finer=True)
    push = ".github/workflows/test.yml"
    shared = sources[SHARED_CHECKS]
    if "corpus-prices-" not in shared:
        build, check = jobs(shared)["build-engine-main"], jobs(shared)["native-check"]
        save = engine_cache_steps("engine")[2]
        install = '      - name: "Install Clang and Python test dependencies"\n'
        shared = replace_once(shared, build, replace_once(build, save, save + PRICE_BUILD_STEPS))
        shared = replace_once(shared, check, replace_once(check, install, PRICE_CHECK_STEPS + install))
        assert sources[push].count(MATRIX_ENGINE_STEPS) == 2
        return {**sources, SHARED_CHECKS: shared,
                push: sources[push].replace(MATRIX_ENGINE_STEPS, MATRIX_ENGINE_PRICE_STEPS)}
    return sources


def refuse_each_change(sources, path, name, changes):
    """Every one of these changes to a job must be refused for the cache."""
    import pytest

    text = sources[path]
    body = jobs(text)[name]
    for before, after in changes:
        changed = body.replace(before, after, 1)
        assert changed != body, before
        with pytest.raises(ValueError, match="cache"):
            check_workflows({**sources, path: replace_once(text, body, changed)})


def test_kept_prices_need_the_sum_of_their_script_and_its_check():
    sources = kept_prices_fixture()
    check_workflows(sources)
    copy = price_cache_inputs("fetch_prices.py")
    check = "      - name: Check the prices and put them where the tests read them\n"
    run = f"          python -I fetch_prices.py .native/prices {PRICE_FILES}\n"
    refuse_each_change(sources, SHARED_CHECKS, "native-check", (
        ("key: corpus-prices-v1-", "key: other-prices-v1-"),
        (copy, copy.replace("${{ hashFiles('fetch_prices.py') }}", "latest")),
        (copy, copy + "          restore-keys: corpus-prices-\n"),
        (copy, copy.replace(".native/prices", "engine/corpus/data")),
        # Without the check, with one that can't stop, and with a reader in front of it.
        (run, ""),
        (run, run.replace("\n", " || true\n")),
        (check, "      - run: cp .native/prices/* engine/corpus/data/\n" + check),
    ))
    load = "      - name: Load the prices once for every part\n"
    refuse_each_change(sources, SHARED_CHECKS, "build-engine-main", (
        ("key: corpus-prices-v1-", "key: other-prices-v1-"),
        # Only a run of main loads them for the others and keeps them.
        (load + PRICES_NOT_KEPT, load),
        (PRICES_NOT_KEPT + copy, "        if: steps.prices.outputs.cache-hit != 'true'\n" + copy),
        (PRICES_NOT_KEPT + copy, PRICES_NOT_KEPT.replace("'push'", "'pull_request_target'") + copy),
    ))
    setup = "      - name: Set up the engine test inputs\n"
    push = ".github/workflows/test.yml"
    taken = next(step for step in step_blocks(MATRIX_ENGINE_PRICE_STEPS) if "actions/cache/restore@" in step)
    for name in ("pytest", "pytest-collect"):
        refuse_each_change(sources, push, name, (
            ("key: corpus-prices-v1-", "key: other-prices-v1-"),
            ("          path: .native/prices\n", "          path: .native/engine/corpus/data\n"),
            (setup, "      - run: cat .native/prices/*\n" + setup),
            (taken, taken + taken),
        ))
    authz = jobs(sources[push])["authz"]
    refuse_each_change(sources, push, "authz", ((authz, authz.rstrip("\n") + "\n" + taken + "\n"),))


def test_kept_prices_come_whole_or_not_at_all():
    import pytest

    push = ".github/workflows/test.yml"
    sources = kept_prices_fixture()
    text, shared = sources[push], sources[SHARED_CHECKS]
    assert text.count(MATRIX_ENGINE_PRICE_STEPS) == 2
    unkept = replace_once(replace_once(shared, PRICE_BUILD_STEPS, ""), PRICE_CHECK_STEPS, "")
    untaken = text.replace(MATRIX_ENGINE_PRICE_STEPS, MATRIX_ENGINE_STEPS)
    check_workflows({**sources, push: untaken, SHARED_CHECKS: unkept})
    for halves in ({push: untaken}, {SHARED_CHECKS: unkept}):
        with pytest.raises(ValueError, match="takes the kept prices exactly if the shared checks keep them"):
            check_workflows({**sources, **halves})
    # Nor may one of main's two jobs load them for itself.
    for name in ("pytest", "pytest-collect"):
        body = jobs(text)[name]
        alone = replace_once(text, body, replace_once(body, MATRIX_ENGINE_PRICE_STEPS, MATRIX_ENGINE_STEPS))
        with pytest.raises(ValueError, match="test.yml pytest-collect differs"):
            check_workflows({**sources, push: alone})


# The two lines that cut the pytest job into four parts, spelled as the rule above
# reads them: it compares the written text of the list and of the value.
SHARD_AXIS_LINE = "        shard: [1, 2, 3, 4]\n"
SHARD_VARIABLE_LINE = '      PF_TEST_SHARD: "${{ matrix.shard }}/4"\n'


def balanced_shard_lines(parts):
    axis, variable = pytest_shard_values(parts)
    return f"        shard: {axis}\n", f"      PF_TEST_SHARD: {variable}\n"


def legacy_fixture(sources, revision="a89a1fd2b2fdf1e49473f6f8a2e1090407ac2310"):
    """Use a historical pair with inline engine jobs, by default before collection."""
    if "pytest-collect" not in jobs(sources[".github/workflows/gke-pr.yml"]):
        return sources
    root = Path(__file__).resolve().parents[1]
    result = dict(sources)
    result.pop(SHARED_CHECKS, None)
    for path in (".github/workflows/gke-pr.yml", ".github/workflows/test.yml"):
        result[path] = subprocess.run(
            ["git", "show", revision + ":" + path],
            cwd=root, check=True, capture_output=True, text=True,
        ).stdout
    return result


def one_part_workflow(original):
    """Remove exactly one matching pair of shard lines, or leave a plain job."""
    body = jobs(original)["pytest"]
    pair = tuple(line for line in body.splitlines(keepends=True)
                 if line.startswith(("        shard:", "      PF_TEST_SHARD:")))
    assert pair in ((), (SHARD_AXIS_LINE, SHARD_VARIABLE_LINE)) or any(
        pair == balanced_shard_lines(parts) for parts in BALANCED_SHARDS
    ), (
        "the shard axis and divisor must be both absent or both present exactly once"
    )
    if not pair:
        return original
    plain = replace_once(body, pair[0], "")
    plain = replace_once(plain, pair[1], "")
    return replace_once(original, body, plain)


def four_part_workflow(original):
    """The real workflow with its pytest job cut into four parts, whichever shape it has.

    It starts from the one-part text, which also decides the shape of the given text,
    so the two lines are inserted by the same exact replacements whether the real
    workflow has them yet or not, and they land where the rule expects them.
    """
    plain = one_part_workflow(original)
    body = jobs(plain)["pytest"]
    cut = replace_once(
        body, '        python-version: ["3.11", "3.12", "3.13", "3.14"]\n',
        '        python-version: ["3.11", "3.12", "3.13", "3.14"]\n' + SHARD_AXIS_LINE,
    )
    cut = replace_once(
        cut, '      PYTHONHASHSEED: "0"\n', '      PYTHONHASHSEED: "0"\n' + SHARD_VARIABLE_LINE,
    )
    return replace_once(plain, body, cut)


def balanced_part_workflow(original, parts):
    assert parts in BALANCED_SHARDS
    axis, variable = balanced_shard_lines(parts)
    four = four_part_workflow(original)
    body = jobs(four)["pytest"]
    cut = replace_once(body, SHARD_AXIS_LINE, axis)
    cut = replace_once(cut, SHARD_VARIABLE_LINE, variable)
    return replace_once(four, body, cut)


def test_four_part_pytest_job_is_accepted():
    root = Path(__file__).resolve().parents[1]
    sources = legacy_fixture(read_sources(root, workflow_paths(root)))
    path = ".github/workflows/gke-pr.yml"
    push_path = ".github/workflows/test.yml"
    four_part = four_part_workflow(sources[path])
    assert four_part != one_part_workflow(sources[path])
    # The pytest job of the push workflow is held to the cut of this one, so the push
    # workflow is given in four parts too, whatever its real text is today.
    check_workflows({**sources, path: four_part, push_path: four_part_workflow(sources[push_path])})


def test_real_pr_workflow_has_exactly_one_admitted_pytest_shape():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    path = ".github/workflows/gke-pr.yml"
    push_path = ".github/workflows/test.yml"
    check_workflows(sources)
    sources[push_path] = common_engine_turn(sources[push_path])
    for filename in (path, push_path):
        current = sources[filename]
        if "pytest-collect" in jobs(current):
            shapes = [balanced_part_workflow(current, parts) for parts in BALANCED_SHARDS]
        else:
            shapes = [one_part_workflow(current), four_part_workflow(current)]
        assert shapes.count(current) == 1
    sources = legacy_fixture(sources)
    real = sources[path]
    one_part, four_part = one_part_workflow(real), four_part_workflow(real)
    assert one_part != four_part
    # The pytest job of the push workflow is held to the cut of this one, so each shape
    # of the pull request workflow is given together with the same shape of the other.
    for shape, push_shape in (
        (one_part, one_part_workflow(sources[push_path])),
        (four_part, four_part_workflow(sources[push_path])),
    ):
        check_workflows({**sources, path: shape, push_path: push_shape})
    assert [real == one_part, real == four_part].count(True) == 1

    def in_pytest_job(workflow, before, after):
        body = jobs(workflow)["pytest"]
        return replace_once(workflow, body, replace_once(body, before, after))

    # The shape decision of both helpers refuses every other count of the two lines.
    versions = '        python-version: ["3.11", "3.12", "3.13", "3.14"]\n'
    hashseed = '      PYTHONHASHSEED: "0"\n'
    for half_cut in (
        in_pytest_job(one_part, versions, versions + SHARD_AXIS_LINE),
        in_pytest_job(one_part, hashseed, hashseed + SHARD_VARIABLE_LINE),
        in_pytest_job(four_part, SHARD_AXIS_LINE, SHARD_AXIS_LINE * 2),
        in_pytest_job(four_part, SHARD_VARIABLE_LINE, SHARD_VARIABLE_LINE * 2),
    ):
        for helper in (one_part_workflow, four_part_workflow):
            with pytest.raises(AssertionError, match="both absent or both present exactly once"):
                helper(half_cut)


def test_every_other_pytest_shard_shape_is_refused_with_one_message():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = legacy_fixture(read_sources(root, workflow_paths(root)))
    path = ".github/workflows/gke-pr.yml"
    four_part = four_part_workflow(sources[path])
    axis, variable = "        shard: [1, 2, 3, 4]\n", '"${{ matrix.shard }}/4"'
    messages = set()
    for before, after in [
        (axis, "        shard: [1, 2, 3]\n"),
        (axis, "        shard: [1, 2, 3, 4, 5]\n"),
        (variable, '"${{ matrix.shard }}/5"'),
        (variable, '"${{ matrix.shard }}/3"'),
        ("      PF_TEST_SHARD: " + variable + "\n", ""),
        (axis, ""),
        ("PF_TEST_SHARD:", "PF_TEST_PART:"),
        (variable, '"1/4"'),
        # A second axis that differs only by case counts as a second shard entry.
        (axis, axis + "        Shard: [1, 1, 1, 1]\n"),
    ]:
        mutant = replace_once(four_part, before, after)
        with pytest.raises(ValueError, match="matrix shard axis and PF_TEST_SHARD") as error:
            check_workflows({**sources, path: mutant})
        messages.add(str(error.value))
    assert len(messages) == 1


def test_differential_job_never_accepts_the_shard_variable():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    path = ".github/workflows/gke-pr.yml"
    original = sources[path]
    variants = ((original,) if "pytest-collect" in jobs(original)
                else (one_part_workflow(original), four_part_workflow(original)))
    for workflow in variants:
        body = jobs(workflow)["differential"]
        changed = replace_once(
            body, '      PYTHONHASHSEED: "0"\n',
            '      PYTHONHASHSEED: "0"\n      PF_TEST_SHARD: "${{ matrix.shard }}/4"\n',
        )
        with pytest.raises(ValueError, match="differential: pod environment differs"):
            check_workflows({**sources, path: replace_once(workflow, body, changed)})


def test_pytest_matrix_has_exactly_its_known_keys():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = legacy_fixture(read_sources(root, workflow_paths(root)))
    path = ".github/workflows/gke-pr.yml"
    one_part = one_part_workflow(sources[path])
    four_part = four_part_workflow(sources[path])
    # The message that a wrong shard axis is already refused with: the refusals below
    # must give that very message.
    with pytest.raises(ValueError, match="matrix shard axis and PF_TEST_SHARD") as known:
        check_workflows({**sources, path: replace_once(
            four_part, "        shard: [1, 2, 3, 4]\n", "        shard: [1, 2, 3]\n")})
    messages = set()
    for workflow, last_key in (
        (one_part, '        python-version: ["3.11", "3.12", "3.13", "3.14"]\n'),
        (four_part, "        shard: [1, 2, 3, 4]\n"),
    ):
        body = jobs(workflow)["pytest"]
        for added in (
            # A capitalised Exclude is not one of the keys that the rule on matrix rows
            # refuses, and another axis adds jobs: no key beyond the known ones is allowed.
            '        Exclude:\n          - python-version: "3.14"\n',
            "        os: [ubuntu-24.04, ubuntu-22.04]\n",
        ):
            mutant = replace_once(workflow, body, replace_once(body, last_key, last_key + added))
            with pytest.raises(ValueError, match="matrix keys must be exactly python-version") as error:
                check_workflows({**sources, path: mutant})
            messages.add(str(error.value))
    assert messages == {str(known.value)}


def test_native_admission_pins_the_only_call_callee_driver_and_result_dependency():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = bootstrap_fixture(read_sources(root, workflow_paths(root)), native=True)
    path = ".github/workflows/gke-pr.yml"
    original = sources[path]
    call = jobs(original)["engine-main"]
    for before, after in [
        ("needs: [admit]", "needs: []"),
        ("outputs.allowed == 'true'", "outputs.allowed != 'false'"),
        ("outputs.base_sha", "outputs.head_sha"),
        ("outputs.head_sha", "outputs.base_sha"),
        ("definition: ${{ github.sha }}", "definition: ${{ needs.admit.outputs.head_sha }}"),
        ('workers: "8"', 'workers: "auto"'),
        ("./.github/workflows/engine-main-touched.yml", "./.github/workflows/other.yml"),
    ]:
        assert call.count(before) == 1
        mutant = original.replace(call, call.replace(before, after, 1), 1)
        with pytest.raises(ValueError, match="native workflow call"):
            check_workflows({**sources, path: mutant})
    with pytest.raises(ValueError, match="native implementation differs"):
        check_workflows({**sources, path: original.replace("  engine-main:" + call, "", 1)})
    dependency = value_at(jobs(original)["result"], 4, "needs")
    assert dependency.endswith(", engine-main]")
    with pytest.raises(ValueError, match="result dependencies"):
        check_workflows({
            **sources, path: original.replace(dependency, dependency.replace(", engine-main]", "]"), 1),
        })
    for source_path, before, after in [
        (NATIVE_WORKFLOW, "  push:\n    branches: [main]\n", ""),
        (NATIVE_WORKFLOW, "    branches: [main]", "    branches: [main]\n    paths: ['docs/**']"),
        (NATIVE_WORKFLOW, "permissions: {}",
         "permissions: {}\n\nconcurrency:\n  group: native-main\n  cancel-in-progress: true"),
        (NATIVE_WORKFLOW, "ref: main", "ref: stale-engine"),
        (NATIVE_WORKFLOW, "needs.changes.outputs.native == 'true'", "true"),
        (NATIVE_WORKFLOW, "--expected-plan", "--ignored-plan"),
        (NATIVE_WORKFLOW, "jobs.outcomes.outputs.decision_result", "jobs.changes.result"),
        (NATIVE_WORKFLOW, "jobs.outcomes.outputs.native_result", "jobs.native.result"),
        (NATIVE_WORKFLOW, "steps.forward.outputs.native_result", "'success'"),
        (NATIVE_WORKFLOW, "    if: always()\n    runs-on: ubuntu-24.04\n    permissions: {}",
         "    if: success()\n    runs-on: ubuntu-24.04\n    permissions: {}"),
        (NATIVE_WORKFLOW, 'needs = json.loads(os.environ["NEEDS"])',
         'needs = {"changes": {"result": "success"}, "native": {"result": "success"}}'),
        (NATIVE_WORKFLOW, 'results[job] = row["result"]', 'results[job] = "success"'),
        (NATIVE_DRIVER, "selection differs from the changes job", "ignored identity"),
    ]:
        assert before in sources[source_path]
        with pytest.raises(ValueError, match="native implementation differs"):
            check_workflows({
                **sources, source_path: sources[source_path].replace(before, after, 1),
            })
    for missing in (NATIVE_WORKFLOW, NATIVE_DRIVER):
        with pytest.raises(ValueError, match="native implementation differs"):
            check_workflows({key: value for key, value in sources.items() if key != missing})
    with pytest.raises(ValueError, match="outside the admitted route"):
        check_workflows({
            **sources, ".github/workflows/other.yml":
            "on:\n  workflow_dispatch:\njobs:\n  other:\n"
            "    uses: ./.github/workflows/engine-main-touched.yml\n",
        })


def test_proof_dispatch_requires_both_writers_and_real_public_commits():
    import copy
    import pytest

    env, responses = identity_fixture()
    env["DEFINITION_SHA"] = "d" * 40
    responses[f"repos/{env['REPO']}"] = {"private": False}
    for key in ("BASE_SHA", "HEAD_SHA"):
        responses[f"repos/{env['REPO']}/commits/{env[key]}"] = {"sha": env[key]}
    authorize_proof(env, lambda endpoint: responses[endpoint])
    for identity in ("ACTOR", "TRIGGERING_ACTOR"):
        changed = copy.deepcopy(responses)
        changed[f"repos/{env['REPO']}/collaborators/{env[identity]}/permission"] = {
            "permission": "read",
        }
        with pytest.raises(ValueError, match="write permission"):
            authorize_proof(env, lambda endpoint: changed[endpoint])
    for endpoint, response, message in [
        (f"repos/{env['REPO']}", {"private": True}, "not public"),
        (f"repos/{env['REPO']}/commits/{env['HEAD_SHA']}", {"sha": "c" * 40}, "differs"),
    ]:
        changed = {**responses, endpoint: response}
        with pytest.raises(ValueError, match=message):
            authorize_proof(env, lambda endpoint: changed[endpoint])
    with pytest.raises(ValueError, match="SHA"):
        authorize_proof({**env, "BASE_SHA": "main"}, lambda endpoint: responses[endpoint])


def test_admission_refuses_the_closed_promotion_target_trigger():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    path = ".github/workflows/promote-baseline.yml"
    original = sources[path]
    # Replace the event block so this is valid YAML even on the old base,
    # which already contains the closed target trigger being retired.
    mutant, count = re.subn(
        r"^on:\n.*?(?=^[^\s#])",
        "on:\n  pull_request_target:\n    types: [closed]\n\n",
        original, count=1, flags=re.M | re.S,
    )
    assert count == 1, "mutation must replace the actual promotion event block"
    with pytest.raises(ValueError, match="target trigger outside admission"):
        check_workflows({**sources, path: mutant})


def test_test_workflow_pull_request_trigger_mutation_is_refused():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    path = ".github/workflows/test.yml"
    original = sources[path]
    marker = "  workflow_dispatch:\n"
    assert original.count(marker) == 1
    mutant = original.replace(marker, "  pull_request:\n" + marker, 1)
    assert mutant != original
    with pytest.raises(ValueError, match="test.yml must not have a pull_request trigger"):
        check_workflows({**sources, path: mutant})


def test_test_workflow_top_level_keys_are_exact():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    path = ".github/workflows/test.yml"
    original = sources[path]
    refusal = "test.yml top-level keys must be exactly name, on, permissions, concurrency and jobs"

    # The real workflow remains the positive control; every row below mutates that text.
    check_workflows(sources)
    rows = [
        ("added top-level env", replace_once(
            original, "\njobs:\n", "\nenv:\n  CI: true\n\njobs:\n")),
        ("added top-level defaults", replace_once(
            original, "\njobs:\n", "\ndefaults:\n  run:\n    shell: bash\n\njobs:\n")),
        ("missing required permissions key", replace_once(
            original, "permissions:\n  contents: read\n\n", "")),
        ("unrelated extra top-level key", replace_once(
            original, "name: Test\n", "name: Test\nx-extra: true\n")),
    ]
    for label, mutant in rows:
        assert mutant != original, label
        with pytest.raises(ValueError) as error:
            check_workflows({**sources, path: mutant})
        assert str(error.value) == refusal, label


def test_test_workflow_hosted_runner_admission_and_mutations():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    path = ".github/workflows/test.yml"

    def with_runner(workflow, name, runner):
        body = jobs(workflow)[name]
        original = f"    runs-on: {value_at(body, 4, 'runs-on')}\n"
        assert body.count(original) == 1
        assert workflow.count(body) == 1
        changed = body.replace(original, f"    runs-on: {runner}\n", 1)
        return workflow.replace(body, changed, 1)

    candidate = sources[path]
    expected = {
        "authz": "ubuntu-24.04",
        "changes": "ubuntu-24.04",
        "workflow-lint": "ubuntu-24.04",
        "package-files": "ubuntu-24.04",
        "pytest": "ubuntu-24.04",
        "reference-engine": "ubuntu-24.04",
        "test-check": "ubuntu-24.04",
    }
    if "pytest-collect" in jobs(candidate):
        expected.update({
            "pytest-collect": "ubuntu-24.04",
            "refresh-durations": "ubuntu-24.04",
            "build-engine-main": "ubuntu-24.04",
            "build-reference-engine": "ubuntu-24.04",
            "native-check": "ubuntu-24.04",
        })
    hosted = jobs(candidate)
    if SHARED_CHECKS in sources:
        assert value_at(hosted.pop("native-checks"), 4, "uses") == "./" + SHARED_CHECKS
        hosted.update(jobs(sources[SHARED_CHECKS]))
    assert {name: value_at(body, 4, "runs-on") for name, body in hosted.items()} == expected
    check_workflows({**sources, path: candidate})

    for name, runner in (
        ("authz", "gke-8cpu-16gb-amd64"),
        ("changes", "gke-8cpu-16gb-amd64"),
        ("test-check", "gke-8cpu-16gb-amd64"),
        ("workflow-lint", "gke-8cpu-16gb-amd64"),
        ("package-files", "gke-8cpu-16gb-amd64"),
        ("pytest", "gke-8cpu-16gb-amd64"),
        ("pytest", "gke-4cpu-8gb-amd64"),
    ):
        mutant = with_runner(candidate, name, runner)
        assert mutant != candidate
        with pytest.raises(ValueError) as error:
            check_workflows({**sources, path: mutant})
        assert str(error.value) == f"test.yml {name}: runner differs"

    marker = "  workflow_dispatch:\n"
    assert candidate.count(marker) == 1
    pr_workflow = candidate.replace(marker, "  pull_request:\n" + marker, 1)
    for name in ("authz", "changes", "workflow-lint", "package-files", "pytest", "test-check"):
        mutant = with_runner(pr_workflow, name, "gke-8cpu-16gb-amd64")
        assert mutant != pr_workflow
        with pytest.raises(ValueError) as error:
            check_workflows({**sources, path: mutant})
        assert str(error.value) == "test.yml must not have a pull_request trigger"


def test_test_workflow_pytest_job_is_held_to_the_admitted_shape():
    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    path = ".github/workflows/test.yml"
    # Every control starts from an accepted text: the real files pass as they are.
    check_workflows(sources)
    sources[path] = common_engine_turn(sources[path])
    real = sources[path]
    body = jobs(real)["pytest"]
    assert real.count(body) == 1
    steps = common_pytest_steps(body)
    assert len(steps) == 5
    checkout_action, setup_action, upload_action = [
        value for step in steps for _, key, value in yaml_records(step) if key == "uses"
    ]
    assert upload_action == "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"

    def in_job(before, after):
        """Target the codegen checkout when the engine checkouts share its fields."""
        if before in steps[0]:
            after = replace_once(steps[0], before, after)
            before = steps[0]
        return replace_once(real, body, replace_once(body, before, after))

    # What each refusal says, complete. A row below is held to the message of the one rule
    # that it targets, so that no row passes because another rule refused it first.
    refusal = {
        "missing": "test.yml pytest: the job is missing",
        "lines": "test.yml pytest: every line of the job must be a comment, a blank line or a key with its value",
        "forbidden": "test.yml pytest: continue-on-error, timeout-minutes, shell and working-directory are refused",
        "job keys": "test.yml pytest: the job keys must be exactly needs, if, runs-on, strategy, env and steps",
        "needs": "test.yml pytest: needs must be [authz, changes] and if must be needs.changes.outputs.code == 'true'",
        "strategy": "test.yml pytest: strategy must be exactly fail-fast: false and a matrix",
        "matrix": "test.yml pytest: the matrix differs from that of the pytest job of gke-pr.yml",
        "env": "test.yml pytest: the env differs from that of the pytest job of gke-pr.yml",
        "steps": "test.yml pytest: the steps must be the checkout, the Python setup, the install line, the test line and the JUnit upload",
        "actions": "test.yml pytest: the actions differ from those of the pytest job of gke-pr.yml",
        "checkout": "test.yml pytest: the checkout must take exactly ref, fetch-depth: 0 and persist-credentials: false",
        "python": "test.yml pytest: the Python setup must take exactly python-version: ${{ matrix.python-version }}",
        "runs": "test.yml pytest: the run lines differ from the pinned commands of the pytest job",
        "step env": "test.yml pytest: no step may have an env",
        "step if": "test.yml pytest: executable steps must not have an if",
    }
    runs_on = "    runs-on: ubuntu-24.04\n"
    needs_line = f"    needs: {value_at(body, 4, 'needs')}\n"
    if_line = "    if: needs.changes.outputs.code == 'true'\n"
    fail_fast_line = "      fail-fast: false\n"
    versions_line = '        python-version: ["3.11", "3.12", "3.13", "3.14"]\n'
    axis, variable = (balanced_shard_lines(WORKFLOW_SHARDS) if "pytest-collect" in jobs(real)
                      else (SHARD_AXIS_LINE, SHARD_VARIABLE_LINE))
    env_lines = (
        "      PF_CI_LABELS: '[\"ubuntu-24.04\"]'\n"
        '      PYTHONHASHSEED: "0"\n' + variable
    )
    ref_line = '          ref: "${{ github.event.pull_request.head.sha || github.sha }}"\n'
    depth_line = "          fetch-depth: 0\n"
    credentials_line = "          persist-credentials: false\n"
    setup_input = "          python-version: ${{ matrix.python-version }}\n"
    install_line = '        run: python -m pip install -e ".[dev]"\n'
    test_command = "python -m pytest -q -n auto -rs --junitxml=pytest-results.xml"
    test_line = "        run: " + test_command + "\n"
    another_commit = "e" * 40
    rows = [
        ("the pytest job removed", replace_once(real, "  pytest:" + body, ""), refusal["missing"]),
        # A line without a key, such as a deeper line that starts with a dash, goes on the
        # value of the line above it for the YAML reader, while the check of the run lines
        # reads the first line of a command only. The shell then runs "-n auto - || true".
        ("a line after the test line that goes on its command",
         in_job(test_line, test_line + "          - || true\n"), refusal["lines"]),
        ("a line after the install line that goes on its command",
         in_job(install_line, install_line + "          - || true\n"), refusal["lines"]),
        # Keys that can make a green job run less, anywhere in the job. They are judged
        # before the job keys, so that continue-on-error on the job itself is refused for
        # this reason and not as one more job key.
        ("continue-on-error on the job",
         in_job(runs_on, runs_on + "    continue-on-error: true\n"), refusal["forbidden"]),
        ("timeout-minutes on the job",
         in_job(runs_on, runs_on + "    timeout-minutes: 1\n"), refusal["forbidden"]),
        ("a default shell for the whole job",
         in_job(runs_on, runs_on + "    defaults:\n      run:\n        shell: bash\n"),
         refusal["forbidden"]),
        ("continue-on-error on the test step",
         in_job(test_line, test_line + "        continue-on-error: true\n"), refusal["forbidden"]),
        ("continue-on-error in another letter case on the test step",
         in_job(test_line, test_line + "        Continue-On-Error: true\n"), refusal["forbidden"]),
        ("timeout-minutes on the test step",
         in_job(test_line, test_line + "        timeout-minutes: 1\n"), refusal["forbidden"]),
        ("a shell that runs nothing on the test step",
         in_job(test_line, test_line + '        shell: "true {0}"\n'), refusal["forbidden"]),
        ("working-directory on the test step",
         in_job(test_line, test_line + "        working-directory: docs\n"), refusal["forbidden"]),
        # The keys of the job
        ("an extra job key: permissions",
         in_job(runs_on, runs_on + "    permissions: {contents: read}\n"), refusal["job keys"]),
        ("the job condition removed", in_job(if_line, ""), refusal["job keys"]),
        # needs and the job condition
        ("needs without changes", in_job(needs_line, "    needs: [authz]\n"), refusal["needs"]),
        ("another job condition", in_job(if_line, "    if: always()\n"), refusal["needs"]),
        # strategy
        ("fail-fast true", in_job(fail_fast_line, "      fail-fast: true\n"), refusal["strategy"]),
        ("max-parallel under strategy",
         in_job(fail_fast_line, fail_fast_line + "      max-parallel: 1\n"), refusal["strategy"]),
        # The matrix against the matrix of the pull request job
        ("the shard list 1 to 3",
         in_job(axis, "        shard: [1, 2, 3]\n"), refusal["matrix"]),
        ("the shard list 1 to 5",
         in_job(axis, "        shard: [1, 2, 3, 4, 5]\n"), refusal["matrix"]),
        ("the shard line removed", in_job(axis, ""), refusal["matrix"]),
        ("an exclude entry under matrix",
         in_job(axis, axis + "        exclude:\n          - shard: 4\n"),
         refusal["matrix"]),
        ("another matrix axis",
         in_job(axis, axis + "        os: [ubuntu-24.04]\n"), refusal["matrix"]),
        ("one Python version removed",
         in_job(versions_line, '        python-version: ["3.11", "3.12", "3.13"]\n'),
         refusal["matrix"]),
        # An empty matrix must not equal the matrix of the pull request job either.
        ("a matrix without entries", in_job(versions_line + axis, ""), refusal["matrix"]),
        # The env against the env of the pull request job
        ("the divisor 5",
         in_job(variable, '      PF_TEST_SHARD: "${{ matrix.shard }}/5"\n'), refusal["env"]),
        ("PF_TEST_SHARD fixed to one part",
         in_job(variable, '      PF_TEST_SHARD: "1/4"\n'), refusal["env"]),
        ("the PF_TEST_SHARD line removed", in_job(variable, ""), refusal["env"]),
        ("an extra env entry",
         in_job(variable, variable + '      PF_EXTRA_ENTRY: "1"\n'),
         refusal["env"]),
        ("pytest options in the env",
         in_job(variable, variable + '      PYTEST_ADDOPTS: "-k never_matches"\n'),
         refusal["env"]),
        ("PYTHONHASHSEED changed",
         in_job('      PYTHONHASHSEED: "0"\n', '      PYTHONHASHSEED: "1"\n'), refusal["env"]),
        ("an env without entries", in_job(env_lines, ""), refusal["env"]),
        # The steps
        ("an extra execution step before the test line",
         in_job(steps[3], "      - name: Show the environment\n        run: env\n" + steps[3]),
         refusal["steps"]),
        ("an extra execution step after the test line",
         in_job(test_line, test_line + "      - name: Report\n        run: echo done\n"),
         refusal["steps"]),
        ("the install step removed", in_job(steps[2], ""), refusal["steps"]),
        ("the test step removed", in_job(steps[3], ""), refusal["steps"]),
        ("the checkout and the Python setup swapped",
         in_job(steps[0] + steps[1], steps[1] + steps[0]), refusal["steps"]),
        ("another action in place of the Python setup",
         in_job(setup_action, "actions/upload-artifact@" + another_commit), refusal["steps"]),
        # The shape of the steps counts the actions and the commands of each step.
        ("a second action in the inputs of the checkout step",
         in_job(credentials_line, credentials_line + "          uses: actions/checkout@" + another_commit + "\n"),
         refusal["steps"]),
        ("a command in the Python setup step",
         in_job(setup_input, setup_input + "        run: echo done\n"), refusal["steps"]),
        # The actions against those of the pull request job, with no commit id pinned
        ("the checkout at another commit",
         in_job(checkout_action, checkout_action.split("@")[0] + "@" + another_commit),
         refusal["actions"]),
        ("the Python setup at another commit",
         in_job(setup_action, setup_action.split("@")[0] + "@" + another_commit),
         refusal["actions"]),
        # The checkout
        ("the ref changed to a fixed commit id",
         in_job(ref_line, '          ref: "' + another_commit + '"\n'), refusal["checkout"]),
        ("the ref line removed", in_job(ref_line, ""), refusal["checkout"]),
        ("persist-credentials true",
         in_job(credentials_line, "          persist-credentials: true\n"), refusal["checkout"]),
        ("a shallow checkout", in_job(depth_line, "          fetch-depth: 1\n"), refusal["checkout"]),
        ("an extra checkout input",
         in_job(depth_line, depth_line + "          sparse-checkout: tests\n"), refusal["checkout"]),
        # The Python setup
        ("a fixed Python version",
         in_job(setup_input, '          python-version: "3.11"\n'), refusal["python"]),
        ("an extra Python setup input",
         in_job(setup_input, setup_input + "          allow-prereleases: true\n"), refusal["python"]),
        ("the Python version input removed",
         in_job("        with:\n" + setup_input, ""), refusal["python"]),
        # The run lines
        ("-n auto changed to -n 2", in_job("-n auto", "-n 2"), refusal["runs"]),
        ("the install line changed",
         in_job('python -m pip install -e ".[dev]"', "python -m pip install -e ."), refusal["runs"]),
        ("a deselect option",
         in_job(test_command, test_command + " --deselect tests/test_parser.py"), refusal["runs"]),
        ("the test line made to pass",
         in_job(test_command, test_command + " || true"), refusal["runs"]),
        ("the install and test steps swapped",
         in_job(steps[2] + steps[3], steps[3].rstrip("\n") + "\n" + steps[2] + "\n"), refusal["runs"]),
        # No step has an env: the hole that a step env on the test step opens, in block form
        # and in flow form, on the first step and on a later one.
        ("an env with PF_TEST_SHARD on the test step",
         in_job(test_line, test_line + '        env:\n          PF_TEST_SHARD: "1/4"\n'),
         refusal["step env"]),
        ("an env on the checkout step",
         in_job(credentials_line,
                credentials_line + '        env:\n          PYTEST_ADDOPTS: "-k never_matches"\n'),
         refusal["step env"]),
        ("a flow-style env on the install step",
         in_job(install_line, install_line + '        env: {PYTEST_ADDOPTS: "-k never_matches"}\n'),
         refusal["step env"]),
        # No executable step has an if: the hole that an if on the test step opens,
        # also as the first key of a step, next to its dash.
        ("an if with matrix.shard != 4 on the test step",
         in_job(test_line, test_line + "        if: matrix.shard != 4\n"), refusal["step if"]),
        ("an if on the checkout step",
         in_job(credentials_line, credentials_line + "        if: always()\n"), refusal["step if"]),
        ("an if as the first key of the test step",
         in_job(steps[3], "      - if: matrix.shard != 4\n        " + steps[3][len("      - "):]),
         refusal["step if"]),
    ]
    assert len(set(refusal.values())) == len(refusal)
    assert {message for _, _, message in rows} == set(refusal.values())

    def refusal_of(workflow):
        """The message that the rules refuse the workflow with, or None when they accept it."""
        try:
            check_workflows({**sources, path: workflow})
        except ValueError as error:
            return str(error)
        except Exception as error:  # a crash fails its row too, and the row is named below
            return f"{type(error).__name__}: {error}"
        return None

    problems = []
    for label, mutant, message in rows:
        refused_with = refusal_of(mutant)
        if refused_with != message:
            problems.append(
                f"{label}: " + ("accepted" if refused_with is None else f"refused with {refused_with!r}")
            )
    assert not problems, "\n" + "\n".join(problems)


def test_test_workflow_pytest_job_must_be_cut_like_the_pull_request_job():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = legacy_fixture(read_sources(root, workflow_paths(root)))
    pr_path, push_path = ".github/workflows/gke-pr.yml", ".github/workflows/test.yml"
    # The other direction of the comparison: the pull request workflow is the one that
    # changes, so the push workflow has to differ from it, and not from a fixed text.
    for label, pr_cut, push_cut in (
        ("the pull request workflow in one part, the push workflow cut in four",
         one_part_workflow, four_part_workflow),
        ("the pull request workflow cut in four, the push workflow in one part",
         four_part_workflow, one_part_workflow),
    ):
        mutant = {
            **sources,
            pr_path: pr_cut(sources[pr_path]), push_path: push_cut(sources[push_path]),
        }
        try:
            check_workflows(mutant)
        except ValueError as error:
            assert str(error) == (
                "test.yml pytest: the matrix differs from that of the pytest job of gke-pr.yml"
            ), label
        else:
            pytest.fail(f"{label}: accepted")


def test_workflow_lint_guard_cannot_be_removed_or_pointed_at_candidate():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    original = sources[".github/workflows/test.yml"]
    body = jobs(original)["workflow-lint"]
    for before, after, message in (
        ('ref: "${{ github.event.pull_request.head.sha || github.sha }}"',
         'ref: "${{ github.event.pull_request.base.sha || github.sha }}"', "exact head"),
        ("    needs: [authz]\n", "    needs: []\n", "authorized workflow lint"),
        ("  workflow-lint:\n", "  workflow-lint:\n    if: false\n", "unconditional"),
        ("python3 scripts/check_workflow_app_environments.py", "echo skipped", "App environment"),
        ("-config-file .github/actionlint.yaml", '-config-file "$lint_config"',
         "repository actionlint config"),
    ):
        target = original if before.startswith("  workflow-lint:") else body
        assert target.count(before) == 1
        changed = target.replace(before, after, 1)
        mutant = changed if target is original else original.replace(body, changed, 1)
        with pytest.raises(ValueError, match=message):
            check_workflows({**sources, ".github/workflows/test.yml": mutant})


def test_path_reader_refuses_links_and_credentials_before_open(tmp_path, capsys):
    import pytest

    for relative in (
        ".ssh/key", ".aws/config", ".codex/auth.json",
        ".config/zsh/keys/key", ".config/pineforge/config", "foo.env",
    ):
        with pytest.raises(ValueError, match="protected"):
            read_sources(tmp_path, [relative])
    target = tmp_path / "unopened"
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(ValueError, match="symlink"):
        read_sources(tmp_path, ["link"])
    assert not target.exists()
    assert "Files to read:" in capsys.readouterr().out


def test_lint_lists_local_action_inputs_and_refuses_linked_actions(tmp_path, capsys):
    import pytest

    (tmp_path / ".github/workflows").mkdir(parents=True)
    directory = tmp_path / ".github/actions/nested"
    directory.mkdir(parents=True)
    action = directory / "action.yml"
    action.write_text("name: data\n", encoding="utf-8")
    assert ".github/actions/nested/action.yml" in workflow_paths(tmp_path)
    # Listing must name the action before any later actionlint invocation.
    assert ".github/actions/nested/action.yml" in capsys.readouterr().out
    (directory / "linked").symlink_to(tmp_path / "unopened")
    with pytest.raises(ValueError, match="symlink"):
        workflow_paths(tmp_path)


def test_admission_cli_crash_is_nonzero(tmp_path):
    # Deliberately missing REPO crashes the real entry point before any API or
    # file read. Inspect the child's exit and traceback, not a wrapper marker.
    script = safe_path(Path(__file__).absolute())
    print("Files to read: " + json.dumps([str(script)]), flush=True)
    result = subprocess.run(
        [sys.executable, "-I", str(script), "--identity"],
        cwd=tmp_path, env={}, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "KeyError: 'REPO'" in result.stderr


def test_result_refuses_every_incomplete_leg_and_stale_head(monkeypatch):
    import copy
    import pytest

    root = Path(__file__).resolve().parents[1]
    original_read = read_sources
    installed = bootstrap_fixture(original_read(root, workflow_paths(root)), native=True)
    monkeypatch.setattr(sys.modules[__name__], "read_sources",
                        lambda root, paths: ({".github/workflows/gke-pr.yml":
                                             installed[".github/workflows/gke-pr.yml"]}
                                            if paths == [".github/workflows/gke-pr.yml"]
                                            else original_read(root, paths)))
    env, responses = identity_fixture()
    env.update(GITHUB_SERVER_URL="https://github.com", GITHUB_RUN_ID="1", DEFINITION_SHA="d" * 40)
    expected = {"admit", "workflow-lint", "package-files", "pytest", "differential", "test-check",
                "engine-main"}
    needs = {name: {"result": "success"} for name in expected}
    needs["admit"]["outputs"] = {
        "allowed": "true", "head_sha": env["HEAD_SHA"], "base_sha": env["BASE_SHA"],
    }
    if SHARED_CHECKS in installed:
        needs["native-checks"] = {"result": "success"}
        needs["admit"]["outputs"]["native_checks"] = "true"
    needs["engine-main"]["outputs"] = {
        "source_event": "pull_request",
        "decision_result": "success", "native_result": "success", "native": "true",
        "mode": "touched", "execution_mode": "touched", "inventory": "a" * 64,
        "coverage_complete": "true",
        "base": env["BASE_SHA"], "head": env["HEAD_SHA"], "definition": env["DEFINITION_SHA"],
        "tree": "e" * 40, "plan": "f" * 64, "executed_plan": "f" * 64,
    }
    calls = []
    # Only the external status transport is replaced. The actual result and
    # live identity decisions execute, and their full outgoing payload is read.
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    env["NEEDS"] = json.dumps(needs)
    report_result(env, lambda endpoint: responses[endpoint])
    assert "state=success" in calls.pop()
    for name in needs:
        for result in ("failure", "cancelled", "skipped", None):
            changed = copy.deepcopy(needs)
            changed[name]["result"] = result
            env["NEEDS"] = json.dumps(changed)
            with pytest.raises(ValueError, match="PR admission or checks failed"):
                report_result(env, lambda endpoint: responses[endpoint])
            posted = calls.pop()
            assert "state=failure" in posted
            assert f"repos/owner/project/statuses/{env['HEAD_SHA']}" in posted
        env["NEEDS"] = json.dumps({key: row for key, row in needs.items() if key != name})
        with pytest.raises(ValueError, match="PR admission or checks failed"):
            report_result(env, lambda endpoint: responses[endpoint])
        assert "state=failure" in calls.pop()
    for output in needs["admit"]["outputs"]:
        changed = copy.deepcopy(needs)
        changed["admit"]["outputs"][output] = "wrong"
        env["NEEDS"] = json.dumps(changed)
        with pytest.raises(ValueError, match="PR admission or checks failed"):
            report_result(env, lambda endpoint: responses[endpoint])
        assert "state=failure" in calls.pop()
    for output, value in [
        ("source_event", "push_main"),
        ("decision_result", "failure"), ("decision_result", "cancelled"),
        ("decision_result", "skipped"), ("native_result", "failure"),
        ("native_result", "cancelled"), ("native_result", "skipped"),
        ("native_result", ""), ("native", "false"), ("native", "maybe"),
        ("base", "c" * 40), ("head", "c" * 40), ("definition", "c" * 40),
        ("tree", ""), ("plan", ""), ("executed_plan", "a" * 64),
        ("executed_plan", None),
        ("mode", "full"), ("execution_mode", "full"), ("inventory", ""),
        ("coverage_complete", "false"),
    ]:
        changed = copy.deepcopy(needs)
        changed["engine-main"]["outputs"][output] = value
        env["NEEDS"] = json.dumps(changed)
        with pytest.raises(ValueError, match="PR admission or checks failed"):
            report_result(env, lambda endpoint: responses[endpoint])
        assert "state=failure" in calls.pop()
    docs = copy.deepcopy(needs)
    docs["engine-main"]["outputs"].update(
        native="false", native_result="skipped", executed_plan="",
        mode="skip", execution_mode="", inventory="", coverage_complete="",
    )
    env["NEEDS"] = json.dumps(docs)
    report_result(env, lambda endpoint: responses[endpoint])
    assert "state=success" in calls.pop()
    # An intended native skip still needs a successful, identity-bound decision.
    for output, value in [
        ("source_event", "push_main"),
        ("decision_result", "skipped"), ("head", "c" * 40),
        ("base", "c" * 40), ("definition", "c" * 40),
        ("native_result", "success"), ("executed_plan", "f" * 64),
        ("mode", "full"), ("execution_mode", "touched"), ("inventory", "a" * 64),
    ]:
        changed = copy.deepcopy(docs)
        changed["engine-main"]["outputs"][output] = value
        env["NEEDS"] = json.dumps(changed)
        with pytest.raises(ValueError, match="PR admission or checks failed"):
            report_result(env, lambda endpoint: responses[endpoint])
        assert "state=failure" in calls.pop()
    for malformed in ("{", "null", "[]", '{"engine-main": null}'):
        env["NEEDS"] = malformed
        with pytest.raises(ValueError, match="PR admission or checks failed"):
            report_result(env, lambda endpoint: responses[endpoint])
        assert "state=failure" in calls.pop()
    env["NEEDS"] = json.dumps(needs)
    responses["repos/owner/project/pulls/7"]["head"]["sha"] = "c" * 40
    with pytest.raises(ValueError, match="PR admission or checks failed"):
        report_result(env, lambda endpoint: responses[endpoint])
    assert "state=failure" in calls.pop()


def test_push_admission_binds_before_after_and_never_queries_a_later_main(monkeypatch):
    import pytest

    env, responses = identity_fixture()
    env.update(
        EVENT="push", REF="refs/heads/main", DELETED="false",
        EVENT_SHA=env["HEAD_SHA"], DEFINITION_SHA=env["HEAD_SHA"],
    )
    calls = []

    def api(endpoint):
        calls.append(endpoint)
        return responses[endpoint]

    monkeypatch.setitem(globals(), "gh_json", api)
    authorize_push(env)
    assert calls == []
    authorize_push({**env, "BASE_SHA": "0" * 40})
    authorize_push({**env, "ACTOR": "github-actions[bot]"})
    assert calls == []
    for changes in [
        {"EVENT": "workflow_dispatch"}, {"REF": "refs/heads/topic"},
        {"DELETED": "true"}, {"BASE_SHA": "main"},
        {"HEAD_SHA": "c" * 40}, {"EVENT_SHA": "c" * 40},
        {"DEFINITION_SHA": "c" * 40}, {"HEAD_SHA": "0" * 40},
    ]:
        with pytest.raises(ValueError):
            authorize_push({**env, **changes})


def native_publication_fixture():
    env, responses = identity_fixture()
    env.update(
        EVENT="workflow_dispatch", REF="refs/heads/proof", SOURCE_EVENT="push_main",
        DEFINITION_SHA="d" * 40, RUN_ID="1", RUN_ATTEMPT="2", SERVER_URL="https://github.com",
    )
    responses[f"repos/{env['REPO']}"] = {"private": False}
    for key in ("BASE_SHA", "HEAD_SHA"):
        responses[f"repos/{env['REPO']}/commits/{env[key]}"] = {"sha": env[key]}
    prefix = f"repos/{env['REPO']}/actions/runs/1/attempts/2"
    responses[prefix] = {
        "id": 1, "run_attempt": 2, "event": "workflow_dispatch",
        "head_sha": env["DEFINITION_SHA"], "head_branch": "proof", "path": NATIVE_WORKFLOW,
        "repository": {"full_name": env["REPO"]},
    }
    job = {
        "id": 3, "run_id": 1, "head_sha": env["DEFINITION_SHA"], "status": "completed",
        "name": "Engine main native", "conclusion": "success",
        "html_url": f"https://github.com/{env['REPO']}/actions/runs/1/job/3",
    }
    responses[f"{prefix}/jobs?per_page=100&page=1"] = {"total_count": 1, "jobs": [job]}
    needs = {
        "changes": {"result": "success", "outputs": {
            "native": "true", "source_event": "push_main", "base": env["BASE_SHA"],
            "mode": "full",
            "head": env["HEAD_SHA"], "definition": env["DEFINITION_SHA"],
            "tree": "e" * 40, "plan": "f" * 64,
        }},
        "native": {"result": "success", "outputs": {
            "completed_plan": "f" * 64, "executed_plan": "f" * 64,
            "pytest_exit": "0", "audit_errors": "0",
            "execution_mode": "full", "inventory": "a" * 64, "coverage_complete": "true",
            "full_success": "true", "full_executed_plan": "f" * 64,
            "engine_sha": "b" * 40, "engine_tree": "c" * 40,
            "construction_false": "passed", "construction_true": "passed",
        }},
    }
    return env, responses, needs, job


def test_historical_check_uses_source_sha_actual_job_and_observed_outcomes():
    env, responses, needs, job = native_publication_fixture()
    posted = []

    def create(repo, payload):
        assert repo == env["REPO"]
        posted.append(payload)
        responses[f"repos/{repo}/check-runs/9"] = {**payload, "id": 9}
        return {"id": 9}

    for state, outputs, conclusion in [
        ("success", needs["native"]["outputs"].copy(), "success"),
        ("failure", {
            "completed_plan": "f" * 64, "pytest_exit": "1", "audit_errors": "0",
            "execution_mode": "full", "inventory": "a" * 64, "coverage_complete": "true",
            "full_success": "false", "engine_sha": "b" * 40, "engine_tree": "c" * 40,
            "construction_false": "failed", "construction_true": "failed",
        }, "failure"),
        ("failure", {}, "action_required"),
        ("cancelled", {}, "cancelled"),
    ]:
        needs["native"].update(result=state, outputs=outputs)
        job["conclusion"] = state
        env["NEEDS"] = json.dumps(needs)
        check = report_native_check(env, lambda endpoint: responses[endpoint], create)
        assert check["head_sha"] == env["HEAD_SHA"] != env["DEFINITION_SHA"]
        assert check["conclusion"] == conclusion and check["details_url"] == job["html_url"]
        assert posted[-1]["external_id"] == "native:1:2:3"
        assert "context" not in posted[-1] and posted[-1]["name"] != "gate"


def test_historical_check_refuses_missing_or_wrong_run_source_execution_binding():
    import copy
    import pytest

    for mutation in (
        "missing-native", "wrong-source", "wrong-scope", "wrong-plan", "no-execution",
        "skip", "wrong-definition", "wrong-attempt", "not-completed", "wrong-details",
        "wrong-job-head", "wrong-job-result", "missing-job",
    ):
        env, responses, needs, job = native_publication_fixture()
        prefix = f"repos/{env['REPO']}/actions/runs/1/attempts/2"
        if mutation == "missing-native":
            del needs["native"]
        elif mutation == "wrong-source":
            needs["changes"]["outputs"]["head"] = env["DEFINITION_SHA"]
        elif mutation == "wrong-scope":
            needs["changes"]["outputs"]["source_event"] = "pull_request"
        elif mutation == "wrong-plan":
            needs["native"]["outputs"]["completed_plan"] = "a" * 64
        elif mutation == "no-execution":
            needs["native"]["outputs"] = {}
        elif mutation == "skip":
            needs["native"]["result"] = job["conclusion"] = "skipped"
        elif mutation == "wrong-definition":
            responses[prefix]["head_sha"] = env["HEAD_SHA"]
        elif mutation == "wrong-attempt":
            responses[prefix]["run_attempt"] = 3
        elif mutation == "not-completed":
            job["status"] = "in_progress"
        elif mutation == "wrong-details":
            job["html_url"] = "https://github.com/other/run"
        elif mutation == "wrong-job-head":
            job["head_sha"] = env["HEAD_SHA"]
        elif mutation == "wrong-job-result":
            job["conclusion"] = "failure"
        else:
            responses[f"{prefix}/jobs?per_page=100&page=1"] = {"total_count": 0, "jobs": []}
        env["NEEDS"] = json.dumps(needs)
        creates = []
        with pytest.raises(ValueError):
            report_native_check(env, lambda endpoint: responses[endpoint],
                                lambda repo, payload: creates.append(payload))
        assert creates == [], mutation
    env, responses, needs, job = native_publication_fixture()
    env["NEEDS"] = json.dumps(needs)

    def wrong_association(repo, payload):
        responses[f"repos/{repo}/check-runs/9"] = {
            **copy.deepcopy(payload), "id": 9, "head_sha": env["DEFINITION_SHA"],
        }
        return {"id": 9}

    with pytest.raises(ValueError, match="does not bind"):
        report_native_check(env, lambda endpoint: responses[endpoint], wrong_association)


def test_main_publication_requires_full_completion_beyond_passing_construction():
    import pytest

    for key, value in [
        ("execution_mode", "touched"), ("inventory", ""),
        ("coverage_complete", "false"), ("audit_errors", "1"),
        ("full_success", "false"), ("full_executed_plan", ""),
        ("full_executed_plan", "b" * 64), ("engine_sha", ""),
    ]:
        env, responses, needs, job = native_publication_fixture()
        needs["native"]["outputs"][key] = value
        env["NEEDS"] = json.dumps(needs)
        creates = []
        with pytest.raises(ValueError, match="lacks bound ordinary execution"):
            report_native_check(env, lambda endpoint: responses[endpoint],
                                lambda repo, payload: creates.append(payload))
        assert creates == [], key


def test_test_check_executes_real_workflow_script(tmp_path):
    import pytest

    root = Path(__file__).resolve().parents[1]
    workflow = read_sources(root, [".github/workflows/gke-pr.yml"])[".github/workflows/gke-pr.yml"]
    scripts = runs(jobs(workflow)["test-check"])
    expected = {"admit", "workflow-lint", "package-files", "pytest"}
    if "pytest-collect" in jobs(workflow):
        assert scripts.pop(0) == "python3 -I scripts/ci_pytest.py count"
        expected.add("pytest-collect")
    assert len(scripts) == 1
    needs = {name: {"result": "success"} for name in expected}
    needs["admit"]["outputs"] = {"allowed": "true"}

    def run_case(script, rows, expected_exit):
        result = subprocess.run(
            [sys.executable, "-I", "-c", script], cwd=tmp_path,
            env={"NEEDS": json.dumps(rows)}, capture_output=True, text=True,
        )
        assert result.returncode == expected_exit, result.stderr
        assert result.stderr == ""
        assert result.stdout == ("" if expected_exit == 0 else
                                 "::error::PR admission or a test leg did not succeed\n")

    run_case(scripts[0], needs, 0)
    for name in expected:
        for verdict in ("failure", "skipped", "cancelled"):
            changed = {key: {**row} for key, row in needs.items()}
            changed[name]["result"] = verdict
            run_case(scripts[0], changed, 1)
    changed = {key: row for key, row in needs.items() if key != "package-files"}
    run_case(scripts[0], changed, 1)
    with pytest.raises(AssertionError):
        run_case("pass", changed, 1)


def bootstrap_fixture(sources, *, native):
    """Temporary controls use both real canonical shapes, with exact deltas."""
    result = dict(sources)
    root = Path(__file__).resolve().parents[1]
    driver_path = ("tests/fixtures/ci_engine_main_touched_approved.txt" if native else NATIVE_DRIVER)
    driver_file = safe_path(root / driver_path)
    print("Files to read: " + json.dumps([str(driver_file)]), flush=True)
    driver = workflow_text(driver_file.read_bytes())
    if native:
        assert hashlib.sha256(driver.encode("utf-8")).hexdigest() == APPROVED_NATIVE_DRIVER_SHA256
    result[NATIVE_DRIVER] = driver
    path = ".github/workflows/gke-pr.yml"
    text = result[path]
    body = jobs(text).get("engine-main")
    if body is not None:
        text = text.replace("  engine-main:" + body, "", 1)
    old_needs = value_at(jobs(text)["result"], 4, "needs").replace(", engine-main]", "]")
    new_needs = old_needs[:-1] + ", engine-main]"
    text = text.replace(new_needs, old_needs, 1)
    definition = "          DEFINITION_SHA: ${{ github.sha }}\n"
    text = text.replace(definition, "", 1)
    if native:
        text = text.replace("  test-check:\n", "  engine-main:\n" + NATIVE_CALL + "\n  test-check:\n", 1)
        text = text.replace(old_needs, new_needs, 1)
        # Only the result step has this exact NEEDS line in block env.
        marker = "          NEEDS: ${{ toJSON(needs) }}\n          REPO:"
        require(text.count(marker) == 1, "bootstrap result fixture binding differs")
        text = text.replace(marker, "          NEEDS: ${{ toJSON(needs) }}\n"
                            + definition + "          REPO:", 1)
    result[path] = text
    push = "  push:\n    branches: [main]\n"
    callee = result[NATIVE_WORKFLOW].replace(push, "", 1)
    result[NATIVE_WORKFLOW] = callee.replace("\non:\n", "\non:\n" + push, 1) if native else callee
    return result


def test_bootstrap_accepts_only_complete_graph_and_push_activation_pairs():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    old = bootstrap_fixture(sources, native=False)
    new = bootstrap_fixture(sources, native=True)
    check_workflows(old)
    check_workflows(new)
    for caller, callee in ((old, new), (new, old)):
        with pytest.raises(ValueError, match="native implementation differs"):
            check_workflows({**caller, NATIVE_WORKFLOW: callee[NATIVE_WORKFLOW]})
        with pytest.raises(ValueError, match="native implementation differs"):
            check_workflows({**caller, NATIVE_DRIVER: callee[NATIVE_DRIVER]})
    for native_sources in (old, new):
        for path, before, after in (
            (NATIVE_WORKFLOW, "ref: main", "ref: stale-engine"),
            (NATIVE_DRIVER, "selection differs from the changes job", "ignored identity"),
        ):
            with pytest.raises(ValueError, match="native implementation differs"):
                check_workflows({**native_sources,
                                 path: native_sources[path].replace(before, after, 1)})


def test_native_driver_pin_uses_complete_bytes_against_the_real_base_policy():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = legacy_fixture(read_sources(root, workflow_paths(root)))
    # Both policies accept one-part pytest graphs. The pinned policy also predates
    # JUnit retention, so each policy needs its own canonical pytest metadata. Only
    # that unrelated context differs: both still judge identical native graphs,
    # installed/approved driver bytes and every byte/pin mutant below.
    pr_workflow = ".github/workflows/gke-pr.yml"
    push_workflow = ".github/workflows/test.yml"
    sources = {
        **sources,
        pr_workflow: one_part_workflow(sources[pr_workflow]),
        push_workflow: one_part_workflow(sources[push_workflow]),
    }
    old = bootstrap_fixture(sources, native=False)
    new = bootstrap_fixture(sources, native=True)
    installed_driver = old[NATIVE_DRIVER]
    approved_driver = new[NATIVE_DRIVER]
    assert installed_driver != approved_driver
    baseline = subprocess.run(
        ["git", "show",
         "e6dc2c01cc719bcd88b4416a085f5a07873da2fd:tests/test_gke_pr_admission.py"],
        cwd=root, check=True, capture_output=True,
    )
    # Execute the genuine pinned policy, never the approved driver fixture.
    # Both policy and candidate contexts resolve the real installed base files.
    policy = {"__name__": "baseline_gke_pr_admission", "__file__": __file__}
    exec(compile(workflow_text(baseline.stdout), __file__, "exec"), policy)
    # Fixture projection must not imply that the real old policy admits new uploads.
    with pytest.raises(ValueError, match="^pytest: proof steps must not be skipped$"):
        policy["check_workflows"](old)

    def without_action_pins(text):
        # An action pin bump keeps the historical comparison: each action keeps
        # its name, while its 40-hex pin and the version comment after it become
        # one fixed token. Any other change in the compared text still fails.
        return re.sub(r"(uses: [^\s@]+)@[0-9a-f]{40}(?: +#[^\n]*)?", r"\1@<pin>", text)

    historical_old, historical_new = dict(old), dict(new)
    for path in (pr_workflow, push_workflow):
        historical = subprocess.run(
            ["git", "show", "e6dc2c01cc719bcd88b4416a085f5a07873da2fd:" + path],
            cwd=root, check=True, capture_output=True,
        )
        historical_body = jobs(workflow_text(historical.stdout))["pytest"]
        current_body = jobs(sources[path])["pytest"]
        historical_steps, current_steps = step_blocks(historical_body), step_blocks(current_body)
        assert len(historical_steps) == 4 and len(current_steps) == 5
        assert [without_action_pins(step) for step in historical_steps[:3]] == [
            without_action_pins(step) for step in current_steps[:3]
        ]
        assert is_pytest_junit_upload(current_steps[4])
        historical_run, current_run = runs(historical_steps[3]), runs(current_steps[3])
        assert historical_run == ["python -m pytest -q -n auto"]
        assert current_run == ["python -m pytest -q -n auto -rs --junitxml=pytest-results.xml"]
        # The historical final step includes the blank line before the next job.
        # Validate the entire suite step before replacing just it and the exact upload.
        assert current_steps[3] + "\n" == replace_once(
            historical_steps[3], historical_run[0], current_run[0],
        )
        projected = replace_once(
            current_body, current_steps[3] + current_steps[4], historical_steps[3],
        )
        assert without_action_pins(projected) == without_action_pins(historical_body)
        for original, fixture in ((old, historical_old), (new, historical_new)):
            assert jobs(original[path])["pytest"] == current_body
            fixture[path] = replace_once(original[path], current_body, projected)
            # Nothing outside the pytest job, including the native caller, may move.
            assert replace_once(fixture[path], projected, current_body) == original[path]
    for original, fixture in ((old, historical_old), (new, historical_new)):
        assert {path for path in original if fixture[path] != original[path]} == {
            pr_workflow, push_workflow,
        }

    for checker, checker_old, checker_new, admitted_driver, refused_driver in (
        (policy["check_workflows"], historical_old, historical_new, installed_driver, approved_driver),
        (check_workflows, old, new, approved_driver, installed_driver),
    ):
        checker(checker_old)
        checker({**checker_new, NATIVE_DRIVER: admitted_driver})
        with pytest.raises(ValueError, match="native implementation differs"):
            checker({**checker_new, NATIVE_DRIVER: refused_driver})
        with pytest.raises(ValueError, match="native implementation differs"):
            checker({**checker_old, NATIVE_DRIVER: approved_driver})
        for graph in (checker_old, checker_new):
            with pytest.raises(ValueError, match="native implementation differs"):
                checker({path: text for path, text in graph.items() if path != NATIVE_DRIVER})

        semantic_guard = 'if args.expected_plan != selection["plan_sha256"]:'
        assert approved_driver.count(semantic_guard) == 1
        assert approved_driver.endswith("\n")
        for mutant in (
            approved_driver[:-1],
            approved_driver.replace(semantic_guard, semantic_guard.replace("!=", "=="), 1),
            approved_driver + "# changed driver comment\n",
            approved_driver + " ",
            approved_driver.replace("\n", "\r\n"),
            "raise SystemExit(0)\n",
        ):
            assert mutant != approved_driver
            with pytest.raises(ValueError, match="native implementation differs"):
                checker({**checker_new, NATIVE_DRIVER: mutant})

    # Invalid direct-call types must retain the native-implementation refusal,
    # rather than failing in size accounting or treating metadata as authority.
    for graph in (old, new):
        for invalid in (
            None, approved_driver.encode("utf-8"), 0,
            {"sha256": APPROVED_NATIVE_DRIVER_SHA256},
        ):
            with pytest.raises(ValueError, match="native implementation differs"):
                check_workflows({**graph, NATIVE_DRIVER: invalid})


def test_bootstrap_reporter_keeps_old_results_only_for_installed_old_caller(monkeypatch):
    import pytest

    root = Path(__file__).resolve().parents[1]
    original_read = read_sources
    sources = original_read(root, workflow_paths(root))
    env, responses = identity_fixture()
    env.update(GITHUB_SERVER_URL="https://github.com", GITHUB_RUN_ID="1")
    expected = {"admit", "workflow-lint", "package-files", "pytest", "differential", "test-check"}
    needs = {name: {"result": "success"} for name in expected}
    needs["admit"]["outputs"] = {
        "allowed": "true", "head_sha": env["HEAD_SHA"], "base_sha": env["BASE_SHA"],
    }
    if SHARED_CHECKS in sources:
        # An unrelated diff skips only the shared call, independent of the docs route.
        needs["native-checks"] = {"result": "skipped"}
        needs["admit"]["outputs"]["native_checks"] = "false"
    env["NEEDS"] = json.dumps(needs)
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    for native in (False, True):
        fixture = bootstrap_fixture(sources, native=native)
        monkeypatch.setattr(sys.modules[__name__], "read_sources",
                            lambda root, paths: {".github/workflows/gke-pr.yml":
                                                 fixture[".github/workflows/gke-pr.yml"]})
        if native:
            with pytest.raises(ValueError, match="PR admission or checks failed"):
                report_result(env, lambda endpoint: responses[endpoint])
            assert "state=failure" in calls.pop()
        else:
            report_result(env, lambda endpoint: responses[endpoint])
            assert "state=success" in calls.pop()


# The docs step's run block as the workflow spells it: the fail-open command.
DOCS_RUN_BLOCK = "        run: |\n" + textwrap.indent(DOCS_COMMAND, " " * 10) + "\n"
# A bare call of the rule: it fails admit, and with it gate, on any classifier error.
FAIL_CLOSED_RUN = '        run: node .github/pineforge/ci/codegen-docs-check.mjs . "$BASE_SHA" "$HEAD_SHA"\n'


def docs_route_workflow(original):
    """The real workflow with the docs-only route, whichever shape it has.

    A text whose admit already runs the docs rule is returned as it is; one that
    does not gets the docs step, its output and the docs-aware guards by exact
    replacements, where the rule expects them.
    """
    if "docs_only" in mapping_at(jobs(original)["admit"], "outputs", 4):
        return original
    head = "      head_sha: ${{ steps.identity.outputs.head_sha }}\n"
    text = replace_once(original, head, head + "      docs_only: " + DOCS_OUTPUT + "\n")
    last = "      - name: Admit the checked immutable head\n"
    text = replace_once(text, last, (
        "      - name: Classify the head diff with the base docs rule\n"
        "        id: docs\n"
        "        env:\n"
        "          BASE_SHA: ${{ steps.identity.outputs.base_sha }}\n"
        "          HEAD_SHA: ${{ steps.identity.outputs.head_sha }}\n") + DOCS_RUN_BLOCK + last)
    payloads = POD_JOBS | ({"pytest-collect"} if "pytest-collect" in jobs(text) else set())
    for name, before, after in [
        *[(pod, POD_GUARD, DOCS_POD_GUARD) for pod in sorted(payloads)],
        ("test-check", "always()", DOCS_TEST_CHECK_GUARD),
    ]:
        body = jobs(text)[name]
        text = replace_once(text, body, replace_once(body, f"    if: {before}\n", f"    if: {after}\n"))
    return text


def test_docs_route_is_admitted_and_every_pod_job_keeps_its_allowed_guard():
    import pytest

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    path = ".github/workflows/gke-pr.yml"
    docs = docs_route_workflow(sources[path])
    # The fail-open docs step is admitted.
    check_workflows({**sources, path: docs})
    # The fail-closed bare command, and one that lets the rule write the job's
    # outputs itself and then hides its exit, are refused.
    for run in (FAIL_CLOSED_RUN, FAIL_CLOSED_RUN.replace('"\n', '" || true\n')):
        with pytest.raises(ValueError, match="ordered and exact"):
            check_workflows({**sources, path: replace_once(docs, DOCS_RUN_BLOCK, run)})
    for name in sorted(POD_JOBS):
        body = jobs(docs)[name]
        for guard in ("${{ needs.admit.outputs.docs_only != 'true' }}", POD_GUARD):
            changed = replace_once(body, f"    if: {DOCS_POD_GUARD}\n", f"    if: {guard}\n")
            with pytest.raises(ValueError, match=f"{name}: allowed guard differs"):
                check_workflows({**sources, path: replace_once(docs, body, changed)})
    for before, after in (
        ("          HEAD_SHA: ${{ steps.identity.outputs.head_sha }}\n        run: |",
         "          HEAD_SHA: ${{ github.event.pull_request.head.sha }}\n        run: |"),
        ("          BASE_SHA: ${{ steps.identity.outputs.base_sha }}\n"
         "          HEAD_SHA: ${{ steps.identity.outputs.head_sha }}\n        run: |",
         "          BASE_SHA: ${{ github.event.pull_request.base.sha }}\n"
         "          HEAD_SHA: ${{ steps.identity.outputs.head_sha }}\n        run: |"),
        ("      docs_only: " + DOCS_OUTPUT + "\n", "      docs_only: 'true'\n"),
    ):
        with pytest.raises(ValueError, match="docs-only classification"):
            check_workflows({**sources, path: replace_once(docs, before, after)})
    # test-check keeping always() under the docs route is refused.
    body = jobs(docs)["test-check"]
    changed = replace_once(body, f"    if: {DOCS_TEST_CHECK_GUARD}\n", "    if: always()\n")
    with pytest.raises(ValueError, match=re.escape("test-check: always() required")):
        check_workflows({**sources, path: replace_once(docs, body, changed)})
    # The docs step placed after the allowed output is refused.
    *_, docs_step, allowed_step = step_blocks(jobs(docs)["admit"])
    with pytest.raises(ValueError, match="ordered and exact"):
        check_workflows({**sources, path: replace_once(
            docs, docs_step + allowed_step, allowed_step + docs_step)})


def test_result_reports_docs_only_success_only_with_exactly_the_legs_skipped(monkeypatch):
    import copy

    root = Path(__file__).resolve().parents[1]
    sources = read_sources(root, workflow_paths(root))
    path = ".github/workflows/gke-pr.yml"
    docs_caller = docs_route_workflow(bootstrap_fixture(sources, native=False)[path])
    installed = {}
    monkeypatch.setattr(sys.modules[__name__], "read_sources",
                        lambda root, paths: {path: installed[path]})
    env, responses = identity_fixture()
    env.update(GITHUB_SERVER_URL="https://github.com", GITHUB_RUN_ID="1")
    legs = POD_JOBS | {"test-check"}
    docs = {name: {"result": "skipped"} for name in legs}
    docs["admit"] = {"result": "success", "outputs": {
        "allowed": "true", "head_sha": env["HEAD_SHA"], "base_sha": env["BASE_SHA"],
        "docs_only": "true", "native_checks": "false",
    }}
    if SHARED_CHECKS in sources:
        docs["native-checks"] = {"result": "skipped"}
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: calls.append(argv))

    def outcome(rows):
        env["NEEDS"] = json.dumps(rows)
        try:
            report_result(env, lambda endpoint: responses[endpoint])
        except ValueError as error:
            assert "PR admission or checks failed" in str(error)
        posted = calls.pop()
        state = "success" if "state=success" in posted else "failure"
        return state, next(arg for arg in posted if arg.startswith("description="))

    installed[path] = docs_caller
    assert outcome(docs) == ("success", f"description={DOCS_DESCRIPTION}")
    # A docs-only verdict with any leg not skipped is a failure.
    for name in sorted(legs):
        for result in ("success", "failure", "cancelled", None):
            changed = copy.deepcopy(docs)
            changed[name]["result"] = result
            assert outcome(changed) == ("failure", "description=PR admission or checks failed")
    # Without a docs-only verdict a skipped leg is a failure; all legs green is today's success.
    full = {name: {"result": "success"} for name in legs}
    full["admit"] = copy.deepcopy(docs["admit"])
    if SHARED_CHECKS in sources:
        full["native-checks"] = {"result": "success"}
        full["admit"]["outputs"]["native_checks"] = "true"
    for verdict in ("false", "", None):
        changed = copy.deepcopy(docs)
        changed["admit"]["outputs"]["docs_only"] = verdict
        assert outcome(changed) == ("failure", "description=PR admission or checks failed")
        green = copy.deepcopy(full)
        green["admit"]["outputs"]["docs_only"] = verdict
        assert outcome(green) == ("success", "description=Full PR checks passed")
        for name in sorted(legs):
            changed = copy.deepcopy(green)
            changed[name]["result"] = "skipped"
            assert outcome(changed) == ("failure", "description=PR admission or checks failed")
    # An installed caller whose admit has no docs output never honours a docs_only verdict.
    installed[path] = replace_once(docs_caller, "      docs_only: " + DOCS_OUTPUT + "\n", "")
    assert outcome(docs) == ("failure", "description=PR admission or checks failed")
    assert outcome(full) == ("success", "description=Full PR checks passed")


if __name__ == "__main__":
    sys.exit(main())
