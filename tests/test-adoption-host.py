"""Host eligibility is read-only and does not replace actual message binding."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills/pipeline/scripts"))
import progress_host as H

SESSION = "00000000-0000-0000-0000-000000000001"


class AdoptionHostTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.home = self.base / "home"
        self.root = self.base / "project"
        self.root.mkdir()
        self.source = self.home / ".codex/sessions" / f"rollout-trial-{SESSION}.jsonl"
        self.source.parent.mkdir(parents=True)
        self.environment = {**os.environ, "HOME": str(self.home), "CODEX_THREAD_ID": SESSION,
                            "PIPELINE_CLAUDE_SESSION_ID": ""}
        self.enterContext(patch.dict(os.environ, self.environment))
        self.enterContext(patch.object(H.Path, "home", return_value=self.home))
        self.write_session()

    def record(self, kind, payload):
        return json.dumps({"timestamp": "2026-12-11T01:00:00Z", "type": kind, "payload": payload}) + "\n"

    def write_session(self, **changes):
        self.source.write_text(self.record("session_meta", {"id": SESSION, "cwd": str(self.root), **changes}))

    def append(self, kind, payload):
        with self.source.open("a") as stream:
            stream.write(self.record(kind, payload))

    def message(self):
        self.append("response_item", {"id": "visible-message", "type": "message", "role": "assistant",
                    "phase": "commentary", "content": [{"type": "output_text", "text": "PRIVATE-BODY"}]})

    def bound_message(self):
        return H.read_message(self.root, {"transcript": str(self.source), "message_id": "visible-message"})

    def test_eligible_metadata_does_not_prove_a_message_and_never_writes_state(self):
        before = self.source.read_bytes()
        result = H.codex_preflight(self.root)
        self.assertTrue(result["ready"])
        self.assertFalse(result["message_verified"])
        with self.assertRaises(ValueError):
            self.bound_message()
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [])
        self.message()
        self.assertEqual(self.bound_message()[0], "PRIVATE-BODY")

    def test_subagent_is_rejected_even_in_the_correct_project(self):
        self.write_session(agent_path="/root/trial")
        self.message()
        self.assertEqual(H.codex_preflight(self.root)["reason_code"], "host_subagent_unsupported")
        with self.assertRaises(ValueError):
            self.bound_message()

    def test_latest_host_turn_directory_matches_binding_semantics(self):
        self.write_session(cwd=str(self.base / "other"))
        self.assertEqual(H.codex_preflight(self.root)["reason_code"], "host_project_mismatch")
        self.append("turn_context", {"cwd": str(self.root)})
        self.assertTrue(H.codex_preflight(self.root)["ready"])
        self.message()
        self.assertEqual(self.bound_message()[0], "PRIVATE-BODY")
        self.append("turn_context", {"cwd": str(self.base / "other")})
        self.assertEqual(H.codex_preflight(self.root)["reason_code"], "host_project_mismatch")

    def test_session_identity_and_current_environment_must_agree(self):
        self.write_session(id="different")
        self.assertEqual(H.codex_preflight(self.root)["reason_code"], "host_session_mismatch")
        self.write_session()
        with patch.dict(os.environ, {"CODEX_THREAD_ID": "00000000-0000-0000-0000-000000000002"}):
            self.assertEqual(H.codex_preflight(self.root, str(self.source))["reason_code"], "host_session_mismatch")

    def test_missing_ambiguous_and_unsafe_transcripts_fail_closed(self):
        copy = self.source.parent / f"rollout-duplicate-{SESSION}.jsonl"
        copy.write_bytes(self.source.read_bytes())
        self.assertEqual(H.codex_preflight(self.root)["reason_code"], "host_transcript_unavailable")
        copy.unlink()
        outside = self.home / "outside.jsonl"
        self.source.rename(outside)
        self.assertFalse(H.codex_preflight(self.root)["ready"])
        self.source.symlink_to(outside)
        self.assertFalse(H.codex_preflight(self.root)["ready"])

    def test_invalid_metadata_and_unsupported_host_are_not_reported_ready(self):
        self.source.write_text('PRIVATE malformed metadata\n')
        result = H.codex_preflight(self.root)
        self.assertEqual(result["reason_code"], "host_metadata_unavailable")
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.write_session()
        with patch.dict(os.environ, {"PIPELINE_CLAUDE_SESSION_ID": SESSION}):
            self.assertEqual(H.codex_preflight(self.root)["reason_code"], "host_runtime_unsupported")
        self.assertEqual(H.codex_preflight(self.base / "missing")["reason_code"], "host_project_unavailable")

    def test_cli_autolocates_only_current_session_and_outputs_safe_summary(self):
        self.message()
        (self.source.parent / "unrelated.jsonl").write_text("PRIVATE unrelated transcript")
        command = [sys.executable, "-B", str(REPO / "tools/check-adoption-host.py"), "--project", str(self.root)]
        result = subprocess.run(command, env=self.environment, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["ready"])
        self.assertNotIn("PRIVATE", result.stdout + result.stderr)
        self.assertNotIn(str(self.home), result.stdout + result.stderr)
        self.write_session(agent_path="/root/trial")
        result = subprocess.run(command, env=self.environment, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["next_action"], "stop_trial")


if __name__ == "__main__":
    unittest.main()
