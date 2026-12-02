"""Regression checks for local, synthetic API documentation handoffs."""

import importlib
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
    workflow = importlib.import_module("api_docs_workflow")
    launcher = importlib.import_module("start_engineering")

TESTED = {"head": "a" * 40, "scope_sha256": "b" * 64}
CHANGED = {"head": TESTED["head"], "scope_sha256": "c" * 64}


def synthetic_packet() -> dict:
    ids = workflow.BASELINE_OPERATION_IDS | workflow.APPROVED_ADDITIONS
    paths = {}
    operations = []
    for route, operation_id in ids.items():
        method, path = route.split(" ", 1)
        paths[path] = {method.lower(): {"operationId": operation_id}}
        operations.append({"path": path, "method": method, "operation_id": operation_id})

    plan = {"id": "synthetic"}
    run = {"plan": plan}
    preflight = {"projection": run}
    for path, example, body in (
        (workflow.HTTP_REQUESTS["growth"][1], "half_year", workflow.GROWTH),
        (workflow.RUN, "synthetic", run),
        (workflow.PLAN_PREFLIGHT, "missing_evidence", preflight),
    ):
        paths[path]["post"]["requestBody"] = {
            "content": {"application/json": {"examples": {example: {"value": body}}}}
        }
    payloads = {
        "growth": workflow.GROWTH,
        "validate": plan,
        "run": run,
        "preflight": preflight,
        "unsupported_calculation": workflow.UNSUPPORTED_TAX,
    }
    requests = {}
    for name, (method, path) in workflow.HTTP_REQUESTS.items():
        headers = [["host", "testserver"]]
        body = ""
        if name in payloads:
            headers.append(["content-type", "application/json"])
            body = json.dumps(payloads[name])
        requests[name] = {
            "method": method,
            "url": f"http://testserver{path}",
            "headers": headers,
            "body": body,
        }
    missing = {"detail": [{"type": "missing", "loc": ["body"], "msg": "Field required"}]}
    http = {
        "passed": True,
        "docs_references_openapi": True,
        "quick_start_present": True,
        "growth": workflow.EXPECTED_GROWTH,
        "preflight_ready": False,
        "opening_evidence_blocked": True,
        "plan_valid": True,
        "run_scenario": "swagger-example",
        "run_ending_balance": "1000.00",
        **{f"{name}_status": 200 for name in workflow.SUCCESS_PROBES},
        "openapi": {
            "info": {"description": "Quick start"},
            "components": {"schemas": {"Synthetic": {"type": "object"}}},
            "paths": paths,
        },
        "operations": operations,
        "operation_id_baseline": {
            "head": workflow.BASELINE_HEAD,
            "operation_ids": workflow.BASELINE_OPERATION_IDS,
            "matches": True,
            "added_operation_ids": workflow.APPROVED_ADDITIONS,
            "approved_additions": workflow.APPROVED_ADDITIONS,
        },
        "requests": requests,
        "plan_request_validation": {
            path: {"status": 422, "body": missing}
            for path in (workflow.PLAN_VALIDATE, workflow.PLAN_PREFLIGHT)
        },
        "request_validation": {"status": 422, "loc": ["body"], "type": "missing"},
        "request_validation_body": missing,
        "calculation_rejection": {
            "status": 422,
            "code": "missing_rule_dataset",
            "year": 9998,
            "source_ids": [],
        },
        "calculation_rejection_body": {
            "detail": {
                "code": "missing_rule_dataset",
                "year": 9998,
                "source_ids": [],
                "message": "Synthetic missing dataset",
            }
        },
    }
    executable = "/synthetic/.venv/bin/python"
    return {
        "task": workflow.TASK,
        "packet_version": workflow.PACKET_VERSION,
        "candidate": TESTED,
        "status": "awaiting_browser",
        "candidate_unchanged": True,
        "python": "3.14.5",
        "python_executable": executable,
        "virtual_environment": "/synthetic/.venv",
        "commands": {
            name: {"argv": argv, "exit_code": 0}
            for name, argv in workflow.check_commands(
                executable, Path("/synthetic/coverage.json")
            ).items()
        },
        "targeted_exit": 0,
        "make_pre_exit": 0,
        "coverage_statements": {"covered": 96, "total": 100},
        "aggregate_line_coverage": 96.0,
        "http": http,
        "browser_attestation": None,
    }


class EvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.packet = Path("docs/agent-handoffs/generated/API-DOCS-01.json")
        self.enterContext(patch.object(workflow.Path, "cwd", return_value=self.root))
        self.enterContext(patch.object(workflow, "PACKET", self.root / self.packet))
        self.fingerprint = self.enterContext(
            patch.object(workflow, "candidate", return_value=TESTED)
        )
        self.launch = self.enterContext(
            patch.object(workflow, "prepare_launch", return_value=["codex-test"])
        )
        self.chat = self.enterContext(patch.object(workflow.subprocess, "call", return_value=0))
        self.record = synthetic_packet()

    def test_review_refuses_missing_and_incomplete_evidence_before_launch(self) -> None:
        with self.assertRaisesRegex(FileNotFoundError, "make verify-api-docs"):
            workflow.review()
        for field in (
            "commands",
            "python_executable",
            "virtual_environment",
            "coverage_statements",
        ):
            with self.subTest(field=field):
                workflow.save_packet(
                    {key: value for key, value in self.record.items() if key != field}
                )
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    workflow.review()
        for field in ("requests", "operation_id_baseline", "calculation_rejection_body", "openapi"):
            with self.subTest(field=field):
                http = {key: value for key, value in self.record["http"].items() if key != field}
                workflow.save_packet({**self.record, "http": http})
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    workflow.review()
        self.launch.assert_not_called()
        self.chat.assert_not_called()

    def test_review_refuses_a_missing_probe_and_a_failed_command(self) -> None:
        del self.record["http"]["requests"]["missing_preflight"]
        workflow.save_packet(self.record)
        with self.assertRaisesRegex(ValueError, "HTTP request log is incomplete"):
            workflow.review()
        self.record = synthetic_packet()
        self.record["commands"]["make_pre"]["exit_code"] = 2
        workflow.save_packet(self.record)
        with self.assertRaisesRegex(ValueError, "commands are incomplete or failed"):
            workflow.review()
        self.launch.assert_not_called()
        self.chat.assert_not_called()

    def test_owner_can_complete_a_verified_packet_without_retesting(self) -> None:
        workflow.save_packet(self.record)
        with self.assertRaisesRegex(ValueError, "needs owner browser attestation"):
            workflow.review()
        with patch.object(workflow.subprocess, "run") as run_command:
            self.assertEqual(workflow.attest(TESTED["scope_sha256"]), 0)
        run_command.assert_not_called()
        ready = workflow.read_packet()
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["commands"], self.record["commands"])
        self.assertEqual(ready["browser_attestation"]["candidate"], TESTED)
        self.assertEqual(ready["browser_attestation"]["source"], "owner")

    def test_attest_refuses_stale_packet_and_wrong_browser_fingerprint(self) -> None:
        workflow.save_packet(self.record)
        with self.assertRaisesRegex(ValueError, "must match the packet"):
            workflow.attest(CHANGED["scope_sha256"])
        workflow.attest(TESTED["scope_sha256"])
        self.fingerprint.return_value = CHANGED
        with self.assertRaisesRegex(ValueError, "evidence is stale"):
            workflow.attest(TESTED["scope_sha256"])
        blocked = workflow.read_packet()
        self.assertEqual(blocked["status"], "blocked")
        self.assertIsNone(blocked["browser_attestation"])

    def test_review_records_and_refuses_stale_candidate(self) -> None:
        workflow.save_packet(self.record)
        workflow.attest(TESTED["scope_sha256"])
        self.fingerprint.return_value = CHANGED
        with self.assertRaisesRegex(ValueError, "evidence is stale"):
            workflow.review()
        blocked = workflow.read_packet()
        self.assertEqual(blocked["status"], "blocked")
        self.assertIsNone(blocked["browser_attestation"])
        self.assertEqual(
            blocked["review_fingerprint_check"],
            {"expected": TESTED, "recomputed": CHANGED, "match": False},
        )
        self.launch.assert_not_called()
        self.chat.assert_not_called()

    def test_review_refuses_an_attestation_for_another_fingerprint(self) -> None:
        workflow.save_packet(self.record)
        workflow.attest(TESTED["scope_sha256"])
        ready = workflow.read_packet()
        ready["browser_attestation"]["candidate"] = CHANGED
        workflow.save_packet(ready)
        with self.assertRaisesRegex(ValueError, "needs owner browser attestation"):
            workflow.review()
        self.launch.assert_not_called()
        self.chat.assert_not_called()

    def test_review_checks_again_after_smoke_test_and_passes_result_to_verifier(self) -> None:
        workflow.save_packet(self.record)
        workflow.attest(TESTED["scope_sha256"])
        self.fingerprint.side_effect = [TESTED, CHANGED]
        with self.assertRaisesRegex(ValueError, "evidence is stale"):
            workflow.review()
        self.chat.assert_not_called()

        self.fingerprint.side_effect = None
        workflow.attest(TESTED["scope_sha256"])
        self.assertEqual(workflow.review(), 0)
        check = {"expected": TESTED, "recomputed": TESTED, "match": True}
        self.assertEqual(workflow.read_packet()["review_fingerprint_check"], check)
        self.launch.assert_called_with(launcher.REVIEW_PROFILE, read_only_packet=workflow.PACKET)
        self.assertIn(json.dumps(check, sort_keys=True), self.chat.call_args.args[0][-1])

    def test_verification_records_the_executed_commands_and_refreshes_attestation(self) -> None:
        workflow.save_packet(self.record)
        workflow.attest(TESTED["scope_sha256"])

        def run(argv, **kwargs):
            if argv[2:4] == ["coverage", "json"]:
                Path(argv[-1]).write_text(
                    '{"totals":{"covered_lines":96,"num_statements":100}}',
                    encoding="utf-8",
                )
            stdout = json.dumps(self.record["http"]) if argv[-1] == "probe" else ""
            return subprocess.CompletedProcess(argv, 0, stdout, "")

        with (
            chdir(self.root),
            patch.object(workflow.sys, "version_info", (3, 14, 5)),
            patch.object(workflow.sys, "prefix", self.record["virtual_environment"]),
            patch.object(workflow.sys, "executable", self.record["python_executable"]),
            patch.object(workflow.subprocess, "run", side_effect=run) as commands,
        ):
            self.assertEqual(workflow.verify(), 0)
            ready = workflow.read_packet()
            self.assertEqual(ready["status"], "ready")
            self.assertEqual(ready["python_executable"], self.record["python_executable"])
            self.assertEqual(ready["virtual_environment"], self.record["virtual_environment"])
            self.assertEqual(ready["coverage_statements"], {"covered": 96, "total": 100})
            self.assertEqual(
                [call.args[0] for call in commands.call_args_list],
                [
                    ready["commands"][name]["argv"]
                    for name in ("targeted", "make_pre", "coverage", "http_probe")
                ],
            )
            self.assertTrue(all(item["exit_code"] == 0 for item in ready["commands"].values()))

            self.fingerprint.return_value = CHANGED
            self.assertEqual(workflow.verify(), 0)
            pending = workflow.read_packet()
            self.assertEqual(pending["status"], "awaiting_browser")
            self.assertEqual(pending["candidate"], CHANGED)
            self.assertIsNone(pending["browser_attestation"])


class LauncherTests(unittest.TestCase):
    def test_resolves_the_native_executable_for_the_shim_release(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            shim = home / "codex"
            shim.write_text("#!/bin/sh\n", encoding="utf-8")
            shim.chmod(0o700)
            target = (
                home / "packages/standalone/releases/0.172.0-x86_64-unknown-linux-musl/bin/codex"
            )
            target.parent.mkdir(parents=True)
            target.write_bytes(b"\x7fELF")
            target.chmod(0o700)
            version = subprocess.CompletedProcess([], 0, "codex-cli 0.172.0\n", "")
            with (
                patch.dict(launcher.os.environ, {"CODEX_HOME": str(home)}),
                patch.object(launcher.shutil, "which", return_value=str(shim)),
                patch.object(launcher.platform, "machine", return_value="x86_64"),
                patch.object(launcher.subprocess, "run", return_value=version),
            ):
                self.assertEqual(launcher.resolve_codex(), target)
                target.unlink()
                with self.assertRaisesRegex(ValueError, "Could not resolve the WSL Codex shim"):
                    launcher.resolve_codex()

    def test_passes_the_selected_profile_with_all_inherited_definitions(self) -> None:
        binary = Path("/synthetic/codex")
        options = launcher.profile_options(ROOT, launcher.ENGINEERING_PROFILE, binary)
        config = tomllib.loads("\n".join(options[1::2]))
        self.assertEqual(config["default_permissions"], launcher.ENGINEERING_PROFILE)
        profiles = config["permissions"]
        engineer = profiles[launcher.ENGINEERING_PROFILE]
        self.assertEqual(engineer["extends"], launcher.REVIEW_PROFILE)
        self.assertFalse(profiles[launcher.REVIEW_PROFILE]["network"]["enabled"])
        self.assertEqual(engineer["filesystem"][str(binary)], "read")
        grants = engineer["filesystem"][":workspace_roots"]
        self.assertEqual(grants["Makefile"], "read")
        self.assertEqual(grants["scripts"], "write")

    def test_missing_binary_or_failed_smoke_test_prevents_opening_chat(self) -> None:
        with (
            patch.object(launcher.shutil, "which", return_value=None),
            self.assertRaisesRegex(ValueError, "Could not find"),
        ):
            launcher.prepare_launch(launcher.ENGINEERING_PROFILE)

        binary = Path("/synthetic/codex")
        with (
            patch.object(launcher.Path, "cwd", return_value=ROOT),
            patch.object(launcher, "resolve_codex", return_value=binary),
            patch.object(launcher.sys, "argv", ["start_engineering.py"]),
            patch.object(
                launcher.subprocess, "run", return_value=subprocess.CompletedProcess([], 7)
            ) as smoke,
            patch.object(launcher.subprocess, "call") as chat,
        ):
            self.assertEqual(launcher.main(), 1)
            chat.assert_not_called()
        args = smoke.call_args.args[0]
        self.assertEqual(args[0], str(binary))
        self.assertIn("sandbox", args)
        self.assertNotIn("--strict-config", args)
        self.assertIn(launcher.ENGINEERING_PROFILE, args)
        self.assertIn("--include-managed-config", args)
        self.assertIn("test ! -w Makefile", " ".join(args))


if __name__ == "__main__":
    unittest.main()
