import importlib
import json
import os
import subprocess
import sys
import tomllib
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def workflow(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("partial_year_rmd_qcd_workflow")


@pytest.mark.parametrize(
    ("action", "stages", "exit_code"),
    [
        ([], [("verify", 0), ("expectations", 0), ("review", 0)], 0),
        ([], [("verify", 1)], 1),
        ([], [("verify", 0), ("expectations", 2)], 2),
        ([], [("verify", 0), ("expectations", 0), ("review", 1)], 1),
        (["verify"], [("verify", 0)], 0),
        (["expectations"], [("expectations", 0)], 0),
        (["review"], [("review", 0)], 0),
    ],
)
def test_dispatch_holds_one_lock_and_stops_on_failure(
    workflow, monkeypatch, action, stages, exit_code
):
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(workflow, "git", lambda *args: os.fsencode(ROOT))
    monkeypatch.setattr(sys, "argv", ["workflow", *action, "--browser", "chromium"])
    calls = []
    pending = iter(stages)

    @contextmanager
    def lock():
        calls.append("lock acquired")
        yield
        calls.append("lock released")

    def run(stage):
        expected, status = next(pending)
        assert stage == expected
        calls.append(stage)
        return status

    def verify(browser):
        assert browser == "chromium"
        return run("verify")

    monkeypatch.setattr(workflow, "evidence_lock", lock)
    monkeypatch.setattr(workflow, "verify", verify)
    monkeypatch.setattr(
        workflow, "review", lambda expectations: run("expectations" if expectations else "review")
    )
    assert workflow.main() == exit_code
    assert calls == ["lock acquired", *(stage for stage, _ in stages), "lock released"]


def test_coverage_checks_exact_integer_threshold(workflow):
    assert workflow.coverage_passes({"covered": 1900, "total": 2000})
    assert not workflow.coverage_passes({"covered": 189999, "total": 200000})
    assert not workflow.coverage_passes({"covered": 0, "total": 0})
    assert not workflow.coverage_passes({"covered": True, "total": 1})


def test_verify_prints_fingerprint_and_check_statuses(workflow, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(workflow, "ROOT", tmp_path)
    monkeypatch.setenv("RULES_PATH", "")
    monkeypatch.setenv("API_PREFIX", "")
    monkeypatch.setattr(workflow, "ensure_environment", lambda: None)
    fingerprint = "b" * 64
    monkeypatch.setattr(workflow, "candidate", lambda: {"head": "a" * 40, "sha256": fingerprint})
    monkeypatch.setattr(workflow, "catalog_case", dict)
    monkeypatch.setattr(workflow, "request_for", lambda _: {})
    monkeypatch.setattr(
        workflow,
        "run_suite",
        lambda _: {"coverage": {"status": "FAIL", "statements": {"covered": 94, "total": 100}}},
    )
    monkeypatch.setattr(workflow, "api_probe", lambda *_: {"status": "PASS"})
    monkeypatch.setattr(workflow, "run_browser", lambda *_: {"status": "BLOCKED"})

    assert workflow.verify(None) == 1
    lines = capsys.readouterr().out.splitlines()
    assert f"Candidate SHA-256 {fingerprint}" in lines
    assert "API PASS" in lines
    assert "Browser BLOCKED" in lines
    assert "Line coverage FAIL (94/100 statements covered)" in lines


def test_fingerprint_binds_head_index_and_git_visible_files(workflow, monkeypatch, tmp_path):
    monkeypatch.setattr(workflow, "ROOT", tmp_path)

    def git(*args):
        subprocess.run(
            ["git", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
        )

    git("init", "-q")
    rules = tmp_path / ".gitignore"
    rules.write_text("scenarios/private/\n.gitignored\n", encoding="utf-8")
    tracked = tmp_path / "tracked"
    tracked.write_text("initial", encoding="utf-8")
    git("add", ".gitignore", "tracked")
    git(
        "-c",
        "user.name=Synthetic",
        "-c",
        "user.email=synthetic@example.invalid",
        "commit",
        "-qm",
        "synthetic baseline",
    )
    initial = workflow.candidate()

    (tmp_path / ".gitignored").write_text("ignored", encoding="utf-8")
    assert workflow.candidate() == initial

    tracked.write_text("unstaged", encoding="utf-8")
    unstaged = workflow.candidate()
    assert unstaged != initial
    git("add", "tracked")
    assert workflow.candidate() != unstaged

    untracked = tmp_path / "new"
    untracked.write_text("first", encoding="utf-8")
    first = workflow.candidate()
    untracked.write_text("second", encoding="utf-8")
    assert workflow.candidate() != first
    untracked.unlink()
    untracked.symlink_to("tracked")
    first_link = workflow.candidate()
    untracked.unlink()
    untracked.symlink_to(".gitignored")
    second_link = workflow.candidate()
    assert first_link != second_link
    (tmp_path / ".gitignored").write_text("changed ignored target", encoding="utf-8")
    assert workflow.candidate() == second_link


def test_review_rejects_incomplete_and_stale_evidence(workflow, monkeypatch, tmp_path):
    monkeypatch.setattr(workflow, "ROOT", tmp_path)
    tested = {"head": "a" * 40, "sha256": "b" * 64}
    packet = {
        "version": workflow.VERSION,
        "task": workflow.TASK,
        "run_id": "synthetic-run",
        "status": "IN_PROGRESS",
        "candidate": tested,
        "after": tested,
    }
    workflow.atomic_json(tmp_path / workflow.PACKET, packet)
    with pytest.raises(ValueError, match="completed automation PASS"):
        workflow.current_packet()

    monkeypatch.setattr(workflow, "candidate", lambda: {**tested, "sha256": "c" * 64})
    workflow.atomic_json(tmp_path / workflow.PACKET, {**packet, "status": "PASS"})
    with pytest.raises(ValueError, match="candidate changed"):
        workflow.current_packet()

    monkeypatch.setattr(workflow, "candidate", lambda: tested)
    with pytest.raises(ValueError, match="complete, passing verification evidence"):
        workflow.current_packet()


def test_codex_exit_zero_does_not_supply_a_verdict(workflow, monkeypatch, tmp_path):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(workflow, "require_current", lambda _: None)
    command = ["codex-test", "--no-daemon", "--strict-config", "-a", "never", "-C", str(ROOT)]

    def run(argv, **kwargs):
        assert argv[:9] == [*command[:5], "exec", *command[5:], "--ephemeral"]
        assert kwargs["input"] == "prompt"
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(workflow.subprocess, "run", run)
    result = workflow.phase_result(command, "prompt", workflow.verdict_schema(False), {})
    assert result["launch_exit"] == 0
    assert result["result"] is None


def test_review_releases_observations_only_after_expectations(workflow, monkeypatch, tmp_path):
    monkeypatch.setattr(workflow, "ROOT", tmp_path)
    packet = {"run_id": "synthetic", "candidate": {"sha256": "tested"}, "http": "observed result"}
    monkeypatch.setattr(workflow, "current_packet", lambda: packet)
    monkeypatch.setattr(workflow, "catalog_case", lambda: {"case": "original"})
    monkeypatch.setattr(workflow, "prepare_review", lambda: ["codex-test"])
    prompts = []

    def phase_result(command, prompt, schema, packet):
        prompts.append(prompt)
        fields = schema["properties"]
        result = {"verdict": "FAIL", "findings": "independent finding"}
        if "verdict" not in fields:
            result = dict.fromkeys(fields, "derived expectation")
        return {"launch_exit": 0, "result": result}

    monkeypatch.setattr(workflow, "phase_result", phase_result)
    with pytest.raises(ValueError, match="Record independent expectations"):
        workflow.review(False)
    assert not prompts
    assert workflow.review(True) == 0
    assert "observed result" not in prompts[0]
    assert "observed result" not in (tmp_path / workflow.CRITERIA).read_text(encoding="utf-8")
    assert workflow.review(False) == 1
    assert "derived expectation" in prompts[1] and "observed result" in prompts[1]
    verdict = workflow.read_json(tmp_path / workflow.VERDICT)
    assert verdict["verdict"] == "FAIL"
    assert verdict["launch_exit"] == 0


def test_verifier_uses_named_instructions_and_scoped_sandbox(workflow, monkeypatch):
    base = ["codex-test", "--no-daemon", "--strict-config", "-a", "never", "-C", str(ROOT)]
    role = tomllib.loads((ROOT / workflow.VERIFIER).read_text(encoding="utf-8"))

    def prepare(profile, read_only_packet):
        assert profile == "retirement-review"
        assert read_only_packet == workflow.CRITERIA
        return base.copy()

    def smoke(argv, **kwargs):
        assert argv[:4] == [base[0], "sandbox", *base[5:]]
        assert "--strict-config" not in argv
        assert argv[8:12] == [
            "--permission-profile",
            "retirement-review",
            "--include-managed-config",
            "--",
        ]
        assert argv[-2:] == [str(workflow.CRITERIA), str(workflow.PACKET)]
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(workflow, "prepare_launch", prepare)
    monkeypatch.setattr(workflow.subprocess, "run", smoke)
    command = workflow.prepare_review()
    config = tomllib.loads("\n".join(command[8::2]))
    assert config["developer_instructions"] == role["developer_instructions"]
    filesystem = config["permissions"]["retirement-review"]["filesystem"]
    assert filesystem[":root"] == "deny"
    assert filesystem[":workspace_roots"] == {
        "AGENTS.md": "read",
        ".git": "deny",
        str(workflow.CRITERIA): "read",
    }


def test_headless_command_reads_projection_from_rendered_dom(workflow, monkeypatch, tmp_path):
    browser = importlib.import_module("partial_year_rmd_qcd_browser")
    response = {
        "status": 200,
        "page_url": "http://127.0.0.1:12345/",
        "response_url": "http://127.0.0.1:12345/api/v1/runs",
        "body": {"value": "<synthetic>"},
    }
    rendered = (
        '<pre id="api-result">'
        + json.dumps(response).replace("<", "&lt;").replace(">", "&gt;")
        + "</pre>"
    )

    def run(args, **kwargs):
        assert "--headless=new" in args and "--dump-dom" in args
        assert f"--user-data-dir={tmp_path}" in args
        assert args[-1] == "http://127.0.0.1:12345/"
        assert any(arg.startswith("--proxy-server=http://127.0.0.1:") for arg in args)
        assert kwargs["timeout"] > 0
        return SimpleNamespace(stdout=rendered, returncode=0)

    monkeypatch.setattr(browser.subprocess, "run", run)
    assert browser.visit(Path("chrome"), str(tmp_path), "http://127.0.0.1:12345/") == response

    rendered = rendered.replace("127.0.0.1:12345/api/v1/runs", "127.0.0.1:12346/api/v1/runs")
    with pytest.raises(ValueError, match="expected loopback exchange"):
        browser.visit(Path("chrome"), str(tmp_path), "http://127.0.0.1:12345/")
