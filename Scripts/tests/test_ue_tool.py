"""Run with Python 3 on Windows with Git Bash installed."""

import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "ue-tool.sh"
BASH = os.environ.get(
    "UE_TOOL_TEST_BASH", r"C:\Program Files\Git\bin\bash.exe"
)


@unittest.skipUnless(os.name == "nt", "uses Git Bash and Windows process stubs")
class EditorIdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        work = Path(temp.name)
        self.project = work / "UE Profilé"
        self.project.mkdir()
        (self.project / "Fixture.uproject").write_text("{}")

        bin_dir = work / "bin"
        bin_dir.mkdir()
        for name, source in {
            "tasklist": """#!/usr/bin/env bash
[[ -f "$UE_TEST_ACTIONS" ]] || echo '"UnrealEditor.exe","4321","Console","1","0 K"'
""",
            "taskkill": r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$UE_TEST_ACTIONS"
""",
        }.items():
            stub = bin_dir / name
            stub.write_bytes(source.encode("ascii"))
            stub.chmod(0o755)

        self.actions = work / "process-actions"
        self.env = {
            **os.environ,
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "UE_TEST_ACTIONS": str(self.actions),
        }
        self.status = {
            "status": "running",
            "projectDirectory": str(self.project),
            "processId": 4321,
        }
        self.save_reply = {"success": True, "data": {"failed_count": 0}}
        self.calls = []
        case = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                case.calls.append(("GET", self.path, None))
                if self.path == "/mcp/tools":
                    self.respond({"tools": [{"name": "asset_audit", "description": "Audit assets."}]})
                else:
                    self.respond(case.status)

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                case.calls.append(("POST", self.path, self.headers.get("X-UE-Editor-Pid")))
                self.respond(case.save_reply)

            def respond(self, payload):
                body = (
                    payload
                    if isinstance(payload, bytes)
                    else json.dumps(payload, ensure_ascii=False).encode("utf-8")
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.port = str(server.server_port)

    def tool(self, *args):
        return subprocess.run(
            [BASH, SCRIPT.as_posix(), "--port", self.port, *args],
            cwd=self.project,
            env=self.env,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=12,
            check=False,
        )

    def test_save_verifies_project_and_binds_request_to_editor(self):
        self.env.update(http_proxy="http://127.0.0.1:1", no_proxy="")
        saved = self.tool("save")
        self.assertEqual(saved.returncode, 0, saved.stderr)
        self.assertEqual(self.calls[-1], ("POST", "/mcp/tool/asset", "4321"))

        self.calls.clear()
        self.status["projectDirectory"] = str(self.project / "AnotherProject")
        refused = self.tool("save")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("belongs to a different project", refused.stderr)
        self.assertTrue(all(method == "GET" for method, _, _ in self.calls))

    def test_save_rejects_a_different_project_file_in_the_same_directory(self):
        self.status["projectFile"] = str(self.project / "Other.uproject")
        refused = self.tool("save")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("belongs to a different project", refused.stderr)
        self.assertTrue(all(method == "GET" for method, _, _ in self.calls))

    def test_save_handles_project_path_case_using_the_filesystem(self):
        reported_dir = self.project.with_name(self.project.name.lower())
        try:
            reported_dir.mkdir()
        except FileExistsError:
            separate_project = False
        else:
            separate_project = True
            (reported_dir / "Fixture.uproject").write_text("{}")
        self.status["projectFile"] = str(reported_dir / "Fixture.uproject")

        result = self.tool("save")
        if separate_project:
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("belongs to a different project", result.stderr)
            self.assertTrue(all(method == "GET" for method, _, _ in self.calls))
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.calls[-1], ("POST", "/mcp/tool/asset", "4321"))

    def test_malformed_status_and_missing_pid_refuse_to_close(self):
        for status, diagnostic in [
            (b"not JSON", "Invalid toolkit status response"),
            (["wrong shape"], "Invalid toolkit status response"),
            (
                {"status": "running", "projectDirectory": str(self.project)},
                "valid editor process ID",
            ),
        ]:
            with self.subTest(diagnostic=diagnostic):
                self.status = status
                refused = self.tool("close", "--force")
                self.assertEqual(refused.returncode, 1)
                self.assertIn(diagnostic, refused.stderr)
                self.assertNotIn("Traceback", refused.stderr)
        self.assertTrue(all(method == "GET" for method, _, _ in self.calls))
        self.assertFalse(self.actions.exists())

    def test_malformed_and_partial_save_cannot_close_editor(self):
        for response, diagnostic in [
            ({"success": True}, "valid failure count"),
            ({"success": True, "data": [1]}, "valid failure count"),
            ({"success": True, "data": {"failed_count": False}}, "valid failure count"),
            ({"success": True, "data": {"failed_count": 1}}, "Save incomplete"),
        ]:
            with self.subTest(response=response):
                self.save_reply = response
                refused = self.tool("close")
                self.assertEqual(refused.returncode, 1)
                self.assertIn(diagnostic, refused.stderr)
                self.assertNotIn("Traceback", refused.stderr)
        self.assertFalse(self.actions.exists())

    def test_verified_close_targets_the_matching_process(self):
        closed = self.tool("close")
        self.assertEqual(closed.returncode, 0, closed.stderr)
        self.assertEqual(self.actions.read_text().strip(), "//PID 4321")

    def test_help_treats_tool_names_as_data(self):
        valid = self.tool("help", "asset_audit")
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertIn("Audit assets.", valid.stdout)

        unknown = self.tool("help", "editor's hypothetical tool")
        self.assertEqual(unknown.returncode, 1)
        self.assertIn("not found", unknown.stderr)
        self.assertNotIn("SyntaxError", unknown.stderr)


if __name__ == "__main__":
    unittest.main()
