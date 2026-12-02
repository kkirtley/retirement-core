"""Verify and independently review the approved partial-year RMD and QCD case."""

import argparse
import fcntl
import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import tomllib
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from api_docs_workflow import coverage_result
from partial_year_rmd_qcd_browser import run_browser
from partial_year_rmd_qcd_probe import REGRESSION, RUN_PATH, TASK, request_for
from start_engineering import REVIEW_PROFILE, prepare_launch, toml_value

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "856fbd898fd15269bf13b43850e8a929e38fe166"
CATALOG = "examples/synthetic_household_development_cases.json"
STORE = Path(".pytest_cache") / TASK
PACKET = STORE / "evidence.json"
CRITERIA = Path("docs/agent-handoffs/generated") / f"{TASK}-criteria.json"
EXPECTATIONS = STORE / "expectations.json"
VERDICT = STORE / "verdict.json"
VERIFIER = Path(".codex/agents/independent-verifier.toml")
PRIVATE = "scenarios/private"
VERSION = 1

CRITERIA_TEXT = {
    "opening": (
        "Derive replayed and ending balances from the statements and ledger. The projection "
        "runs through December 31 with no growth, other income, contributions or spending."
    ),
    "obligations": (
        "Derive separate IRA and workplace obligations, YTD credit, residual amounts, "
        "payment dates and the destination of the residuals. Use the household cash account."
    ),
    "tax_and_cash": (
        "Derive taxable IRA and QCD treatment, federal AGI, settlement, household cash "
        "and the requirement against posting opening activity again. Use married filing "
        "jointly and the standard deduction. Federal refunds go to the cash account."
    ),
    "rejections": "Explain why each of the three original catalog counterexamples must fail.",
    "qcd_limit": (
        "Describe how pre-start QCDs affect the remaining owner limit and annual target. "
        "Derive the expected outcomes at the owner limit and one cent above it, and when "
        "the historical gift is above or below the annual target."
    ),
    "verification": (
        "Require exact same-run line coverage of at least 95%, a passing financial "
        "regression suite and make pre, semantic HTTP checks, a real loopback browser run "
        "and matching candidate fingerprints. Flag evidence gaps."
    ),
}


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=ROOT, stderr=subprocess.DEVNULL)


def is_ignored(path: Path | str) -> bool:
    result = subprocess.run(
        ["git", "check-ignore", "--", str(path)],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode not in (0, 1):
        raise ValueError("Git could not verify ignore rules.")
    return result.returncode == 0


def catalog_case() -> dict:
    catalog = json.loads(git("show", f"{BASELINE}:{CATALOG}"))
    return next(row for row in catalog["cases"] if row["id"] == TASK)


def candidate() -> dict[str, str]:
    """Hash the revision, index and Git-visible working tree without following links."""
    head = git("rev-parse", "HEAD").strip()
    index = git("ls-files", "--cached", "--stage", "-z")
    tracked = {entry.split(b"\t", 1)[1] for entry in index.split(b"\0") if entry}
    private = os.fsencode(PRIVATE)
    if any(name == private or name.startswith(private + b"/") for name in tracked):
        raise ValueError("Git reports indexed private scenario paths.")
    if not is_ignored(PRIVATE + "/"):
        raise ValueError("Git does not confirm the private scenario directory is ignored.")
    others = git("ls-files", "--others", "--exclude-standard", f"--exclude=/{PRIVATE}", "-z")
    names = (tracked | set(others.split(b"\0"))) - {b""}
    digest = hashlib.sha256()

    def add(value: bytes) -> None:
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)

    add(head)
    add(index)
    for name in sorted(names):
        add(name)
        path = ROOT / os.fsdecode(name)
        if path.parent.resolve() != path.parent:
            raise ValueError("A Git-visible path traverses a symbolic link.")
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            add(b"missing")
            continue
        if stat.S_ISLNK(mode):
            add(b"symlink")
            add(os.fsencode(os.readlink(path)))
        elif stat.S_ISREG(mode):
            add(b"executable" if mode & stat.S_IXUSR else b"file")
            with path.open("rb") as handle:
                add(hashlib.file_digest(handle, "sha256").digest())
        else:
            raise ValueError("A Git-visible path has an unsupported file type.")
    return {"head": head.decode(), "sha256": digest.hexdigest()}


def atomic_json(path: Path, value: dict) -> None:
    if path.parent.resolve() != path.parent:
        raise ValueError("The evidence directory must use a direct filesystem path.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, encoding="utf-8", delete=False
    ) as file:
        staged = Path(file.name)
        try:
            json.dump(value, file, indent=2, sort_keys=True)
            file.write("\n")
            file.close()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def read_json(path: Path) -> dict:
    if path.resolve() != path:
        raise ValueError("Evidence must be stored locally without symbolic links.")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("The evidence has an invalid format.")
    return value


@contextmanager
def evidence_lock():
    for target in (PACKET, CRITERIA):
        if not is_ignored(target):
            raise ValueError(f"Git does not ignore {target}. Check the checkout's ignore rules.")
        if (ROOT / target).parent.resolve() != ROOT / target.parent:
            raise ValueError("The evidence directory must be local to the checkout.")
    directory = ROOT / STORE
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = directory / "lock"
    descriptor = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("A verification or review command is already running.") from error
        yield


def environment(work: Path) -> dict[str, str]:
    inherited = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
    return {
        **inherited,
        "PATH": os.pathsep.join((str(ROOT / ".venv/bin"), os.defpath, inherited.get("PATH", ""))),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(ROOT / "src"),
        "RULES_PATH": str(ROOT / "data/rules"),
        "COVERAGE_FILE": str(work / ".coverage"),
        "MYPY_CACHE_DIR": str(work / "mypy"),
        "RUFF_CACHE_DIR": str(work / "ruff"),
        "HYPOTHESIS_STORAGE_DIRECTORY": str(work / "hypothesis"),
        "PYTEST_ADDOPTS": shlex.join(
            ["-o", f"cache_dir={work / 'pytest'}", "--basetemp", str(work / "pytest-tmp")]
        ),
        "TMPDIR": str(work),
    }


def run_check(argv: list[str], env: dict[str, str]) -> dict:
    try:
        result = subprocess.run(
            argv,
            env=env,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=300,
            check=False,
        )
    except FileNotFoundError:
        return {"exit_code": None, "status": "BLOCKED", "reason": "Command unavailable"}
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "status": "BLOCKED", "reason": "Command timed out"}
    status = "PASS" if result.returncode == 0 else "FAIL"
    return {"exit_code": result.returncode, "status": status}


def coverage_passes(counts: dict[str, int]) -> bool:
    covered, total = counts["covered"], counts["total"]
    return (
        type(covered) is int
        and type(total) is int
        and 0 < covered <= total
        and 100 * covered >= 95 * total
    )


def run_suite(work: Path) -> dict:
    env = environment(work)
    python = str(ROOT / ".venv/bin/python")
    targeted = run_check(
        [python, "-m", "pytest", REGRESSION], {**env, "COVERAGE_FILE": str(work / ".targeted")}
    )
    preflight = run_check(["make", "pre"], env)
    output = work / "coverage.json"
    report = run_check([python, "-m", "coverage", "json", "-o", str(output)], env)
    counts = coverage_result(output) if report["status"] == "PASS" else None
    if counts and preflight["status"] == "PASS":
        report["status"] = "PASS" if coverage_passes(counts) else "FAIL"
    else:
        report["status"] = "BLOCKED"
        report["reason"] = "No completed full-suite run with fresh coverage counts."
    return {
        "targeted": {
            **targeted,
            "command": f".venv/bin/python -m pytest {REGRESSION}",
            "opening_qcd_limit_cases": targeted["status"] == "PASS",
        },
        "preflight": {**preflight, "command": "make pre"},
        "coverage": {
            **report,
            "command": ".venv/bin/python -m coverage json",
            "statements": counts,
            "threshold": "100 * covered >= 95 * total",
        },
    }


def ensure_environment() -> None:
    if (
        sys.platform != "linux"
        or sys.version_info[:2] != (3, 14)
        or Path(sys.prefix).resolve() != ROOT / ".venv"
        or sys.prefix == sys.base_prefix
    ):
        raise ValueError("Use the repository's .venv/bin/python with Python 3.14 on WSL/Linux.")
    if os.path.lexists(ROOT / ".env"):
        raise ValueError("Use a reviewed synthetic checkout without a local .env file.")
    if (ROOT / "data/rules").resolve() != ROOT / "data/rules":
        raise ValueError("Use the checkout's reviewed rules directory.")


def api_probe(case: dict, work: Path) -> dict:
    try:
        probe = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("partial_year_rmd_qcd_probe.py"))],
            cwd=ROOT,
            env=environment(work),
            input=json.dumps(case),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"status": "BLOCKED", "reason": "The in-process API probe timed out."}
    if probe.returncode:
        return {"status": "BLOCKED", "reason": "The in-process API probe could not complete."}
    http = json.loads(probe.stdout)
    passed = (
        http["positive"]["passed"]
        and all(row["passed"] for row in http["negative"].values())
        and all(row["passed"] for row in http["qcd_limits"]["cases"].values())
    )
    return {**http, "status": "PASS" if passed else "FAIL"}


def verify(configured: str | None) -> int:
    packet = {"version": VERSION, "task": TASK, "run_id": uuid.uuid4().hex, "status": "IN_PROGRESS"}
    atomic_json(ROOT / PACKET, packet)
    for path in (EXPECTATIONS, VERDICT):
        (ROOT / path).unlink(missing_ok=True)
    try:
        ensure_environment()
        before = candidate()
        packet["candidate"] = before
        case = catalog_case()
        payload = request_for(case)
        # Keep the browser server on the same canonical API prefix and rules as the child probes.
        os.environ.update(RULES_PATH=str(ROOT / "data/rules"), API_PREFIX="/api/v1")
        with tempfile.TemporaryDirectory(prefix="retirement-rmd-") as temp:
            work = Path(temp)
            print("Running the original financial regression and make pre.", flush=True)
            suite = run_suite(work)
            packet["suite"] = suite
            print("Checking the real projection route and headless browser.", flush=True)
            http = api_probe(case, work)
            packet["http"] = http
            browser = run_browser(case, payload, configured, work)
            packet["browser"] = browser
        if browser["status"] == http["status"] == "PASS" and browser["api"] != http["positive"]:
            browser["status"] = "FAIL"
            browser["reason"] = "The browser and direct API observations differ."
        after = candidate()
        status = overall_status(
            before == after,
            [row["status"] for row in suite.values()] + [http["status"], browser["status"]],
        )
        packet.update(
            status=status,
            baseline=BASELINE,
            python=sys.version.split()[0],
            after=after,
        )
        if before != after:
            packet["reason"] = "The candidate changed during verification."
    except (ImportError, OSError, ValueError, subprocess.SubprocessError) as error:
        packet.update(
            status="BLOCKED",
            reason=(
                str(error)
                if type(error) is ValueError
                else f"Verification unavailable ({type(error).__name__})."
            ),
        )
    atomic_json(ROOT / PACKET, packet)
    print(f"Automation {packet['status']} ({PACKET})")
    print(f"Candidate SHA-256 {packet.get('candidate', {}).get('sha256', 'unavailable')}")
    coverage = packet.get("suite", {}).get("coverage", {})
    counts = coverage.get("statements")
    lines = f"{counts['covered']}/{counts['total']} statements covered" if counts else "unavailable"
    for label, observation, detail in (
        ("API", packet.get("http", {}), ""),
        ("Browser", packet.get("browser", {}), ""),
        ("Line coverage", coverage, f" ({lines})"),
    ):
        print(f"{label} {observation.get('status', 'NOT RUN')}{detail}")
        if reason := observation.get("reason"):
            print(reason)
    if "reason" in packet:
        print(packet["reason"])
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[packet["status"]]


def overall_status(unchanged: bool, statuses: list[str]) -> str:
    if not unchanged:
        return "BLOCKED"
    if "FAIL" in statuses:
        return "FAIL"
    return "PASS" if all(status == "PASS" for status in statuses) else "BLOCKED"


def current_packet() -> dict:
    packet = read_json(ROOT / PACKET)
    if (
        packet.get("version") != VERSION
        or packet.get("task") != TASK
        or packet.get("status") != "PASS"
        or not packet.get("run_id")
        or packet.get("candidate") != packet.get("after")
    ):
        raise ValueError("Review requires a completed automation PASS.")
    require_current(packet)
    if not complete_pass(packet):
        raise ValueError("Review requires complete, passing verification evidence.")
    return packet


def complete_pass(packet: dict) -> bool:
    try:
        suite, http, browser = (packet[key] for key in ("suite", "http", "browser"))
        exchange = browser["loopback"]
        qcd_cases = http["qcd_limits"]["cases"]
        page = urlsplit(exchange["page_url"])
        return (
            all(
                suite[key]["exit_code"] == 0 and suite[key]["status"] == "PASS"
                for key in ("targeted", "preflight", "coverage")
            )
            and suite["targeted"]["opening_qcd_limit_cases"] is True
            and coverage_passes(suite["coverage"]["statements"])
            and http["status"] == browser["status"] == "PASS"
            and http["positive"]["passed"] is True
            and http["positive"] == browser["api"]
            and browser["method"] in ("linux-chromium", "windows-chromium")
            and page.port is not None
            and 0 < page.port <= 65535
            and exchange["page_url"] == f"http://127.0.0.1:{page.port}/"
            and exchange["response_url"] == f"http://127.0.0.1:{page.port}{RUN_PATH}"
            and exchange["request_method"] == "POST"
            and exchange["status"] == http["positive"]["status"] == 200
            and exchange["source"] == "Chromium-rendered DOM"
            and http["negative"].keys()
            == {
                "wrong_owner_qcd",
                "duplicate_cash_posting",
                "net_as_gross",
            }
            and all(row["passed"] is True for row in http["negative"].values())
            and qcd_cases.keys()
            == {
                "at_limit",
                "one_cent_over_limit",
                "opening_gift_reduces_limit",
                "opening_gift_reduces_target",
                "remaining_target_floored_at_zero",
            }
            and all(row["passed"] is True for row in qcd_cases.values())
        )
    except AttributeError, KeyError, TypeError, ValueError:
        return False


def require_current(packet: dict) -> None:
    if packet["candidate"] != candidate():
        raise ValueError("The candidate changed. Generate fresh evidence before review.")


def verdict_schema(expectations: bool) -> dict:
    if expectations:
        fields = {key: {"type": "string"} for key in CRITERIA_TEXT}
    else:
        fields = {
            "verdict": {"type": "string", "enum": ["PASS", "FAIL", "BLOCKED"]},
            "findings": {"type": "string"},
        }
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def phase_result(command: list[str], prompt: str, schema: dict, packet: dict) -> dict:
    # The parent handles only the structured final response. Transcripts stay out of evidence.
    with tempfile.TemporaryDirectory(prefix="retirement-rmd-review-") as temp:
        schema_path, output = Path(temp) / "schema.json", Path(temp) / "result.json"
        atomic_json(schema_path, schema)
        require_current(packet)
        try:
            launch = subprocess.run(
                [
                    *command[:5],
                    "exec",
                    *command[5:],
                    "--ephemeral",
                    "--output-schema",
                    str(schema_path),
                    "--output-last-message",
                    str(output),
                    "-",
                ],
                input=prompt,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=900,
                check=False,
            )
        except OSError, subprocess.TimeoutExpired:
            return {"launch_exit": None, "result": None, "reason": "The review did not finish."}
        try:
            require_current(packet)
        except OSError, ValueError, subprocess.SubprocessError:
            return {
                "launch_exit": launch.returncode,
                "result": None,
                "reason": "Could not confirm the same candidate after Codex returned.",
            }
        if launch.returncode:
            return {
                "launch_exit": launch.returncode,
                "result": None,
                "reason": "Codex exec failed.",
            }
        try:
            result = read_json(output)
        except OSError, ValueError:
            result = {}
        if (
            result.keys() != schema["properties"].keys()
            or not all(
                isinstance(value, str) and 0 < len(value.strip()) <= 4000
                for value in result.values()
            )
            or ("verdict" in result and result["verdict"] not in ("PASS", "FAIL", "BLOCKED"))
        ):
            return {
                "launch_exit": 0,
                "result": None,
                "reason": "No valid structured final response.",
            }
        return {"launch_exit": 0, "result": result}


def prepare_review() -> list[str]:
    role = tomllib.loads((ROOT / VERIFIER).read_text(encoding="utf-8"))
    instructions = role["developer_instructions"]
    if (
        role["name"] != "independent-verifier"
        or not isinstance(instructions, str)
        or not instructions.strip()
    ):
        raise ValueError("The independent-verifier instructions are unavailable.")

    command = prepare_launch(REVIEW_PROFILE, read_only_packet=CRITERIA)
    # Both sessions can read the criteria. Only the comparison receives observations in its prompt.
    filesystem = {
        ":root": "deny",
        ":minimal": "read",
        command[0]: "read",
        ":workspace_roots": {"AGENTS.md": "read", ".git": "deny", str(CRITERIA): "read"},
    }
    command.extend(
        [
            "-c",
            f"permissions.{REVIEW_PROFILE}.filesystem={toml_value(filesystem)}",
            "-c",
            f"developer_instructions={toml_value(instructions)}",
        ]
    )
    smoke = subprocess.run(
        [
            command[0],
            "sandbox",
            *command[5:],
            "--permission-profile",
            REVIEW_PROFILE,
            "--include-managed-config",
            "--",
            "/bin/sh",
            "-ec",
            'test -r "$1" && test ! -w "$1" && test ! -w "${1%/*}" '
            '&& test ! -r "$2" && test ! -r "${2%/*}" && test ! -r .git '
            "&& test ! -r src && test ! -r tests && test ! -r scripts",
            "retirement-verifier-check",
            str(CRITERIA),
            str(PACKET),
        ],
        cwd=ROOT,
        timeout=30,
        check=False,
    )
    if smoke.returncode:
        raise ValueError("The verifier profile did not confirm the criteria and evidence boundary.")
    return command


def review(expectations: bool) -> int:
    packet = current_packet()
    binding = {key: packet[key] for key in ("run_id", "candidate")}
    destination = ROOT / (EXPECTATIONS if expectations else VERDICT)
    (ROOT / VERDICT).unlink(missing_ok=True)
    if expectations:
        destination.unlink(missing_ok=True)
        atomic_json(
            ROOT / CRITERIA,
            {
                "task": TASK,
                "catalog_head": BASELINE,
                "catalog_case": catalog_case(),
                "criteria": CRITERIA_TEXT,
            },
        )
        prompt = (
            f"Act as Independent Verifier under retirement-review. Read only {CRITERIA}. "
            "Using only that original catalog case and acceptance criteria, derive your own "
            "expected amounts, behavior and checks. Show your calculations in the structured "
            "response. Do not read any other evidence, implementation, Git history or inputs."
        )
    else:
        atomic_json(
            destination,
            {
                "task": TASK,
                "binding": binding,
                "verdict": "BLOCKED",
                "launch_exit": None,
                "reason": "Review has not produced a verdict for this run.",
            },
        )
        if not (ROOT / EXPECTATIONS).is_file():
            raise ValueError("Record independent expectations for this candidate first.")
        derived = read_json(ROOT / EXPECTATIONS)
        if derived.get("binding") != binding or not derived.get("result"):
            raise ValueError("Record independent expectations for this candidate first.")
        prompt = (
            f"Act as Independent Verifier under retirement-review for {TASK}. Compare the "
            "previous independent derivation below with the sanitized observations. Check "
            "reconciliation and counterexamples. Give PASS only if all criteria are met. "
            "Use FAIL for a demonstrated discrepancy and BLOCKED for missing or unusable evidence. "
            "Return only the verdict and brief findings. Keep the review read-only.\n"
            + json.dumps({"independent_expectations": derived["result"], "evidence": packet})
        )

    try:
        command = prepare_review()
        outcome = phase_result(command, prompt, verdict_schema(expectations), packet)
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        outcome = {
            "launch_exit": None,
            "result": None,
            "reason": f"Could not prepare a read-only review ({type(error).__name__}).",
        }
    result = outcome["result"]
    record = {"task": TASK, "binding": binding, **outcome}
    if not expectations:
        record["verdict"] = result["verdict"] if result else "BLOCKED"
    atomic_json(destination, record)
    if "reason" in outcome:
        print(outcome["reason"])
    if expectations:
        print(f"Independent expectations {'recorded' if result else 'BLOCKED'} ({EXPECTATIONS})")
        return 0 if result else 2
    print(
        f"Independent verdict {record['verdict']} ({VERDICT}). Codex exit: {record['launch_exit']}"
    )
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[record["verdict"]]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", nargs="?", default="all", choices=("all", "verify", "expectations", "review")
    )
    parser.add_argument(
        "--browser",
        default=os.environ.get("RETIREMENT_BROWSER"),
        help="Chrome, Chromium, or Edge executable or path",
    )
    args = parser.parse_args()
    try:
        if (
            Path.cwd() != ROOT
            or Path(os.fsdecode(git("rev-parse", "--show-toplevel")).strip()) != ROOT
        ):
            raise ValueError("Run this command from the retirement-core repository root.")
        with evidence_lock():
            if args.action in ("all", "verify"):
                status = verify(args.browser)
                if status or args.action == "verify":
                    return status
            if args.action in ("all", "expectations"):
                status = review(expectations=True)
                if status or args.action == "expectations":
                    return status
            return review(expectations=False)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"{TASK} BLOCKED. {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
