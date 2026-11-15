"""Run three real symlink boundaries in the existing Linux Agent2 image.

Uses production Workspace, SandboxSearchBackend and worker implementations.
No model or nested Docker daemon is needed; the executor must never be called.
"""
from pathlib import Path
from types import SimpleNamespace
import os
import tempfile
import unittest

from agent2 import worker
from mas.sandbox import LocalExecutor, Policy, SandboxPolicy, SandboxViolation, Workspace
from mas.tools.search_sandbox import SandboxSearchBackend


class LinuxSymlinkBoundaries(unittest.TestCase):
    def test_workspace_blocks_sibling_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sibling, workspace = Workspace("coder", root), Workspace("filer", root)
            sibling.write_text("secret.txt", "private")
            (workspace.root / "link").symlink_to(sibling.root, target_is_directory=True)
            with self.assertRaises(SandboxViolation):
                workspace.read_text("link/secret.txt")
            self.assertEqual(sibling.read_text("secret.txt"), "private")

    def test_search_request_directory_cannot_follow_sibling_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, sibling = Workspace("searcher", root), Workspace("filer", root)
            sibling.write_text("private.txt", "preserve")
            (workspace.root / "agent2_requests").symlink_to(sibling.root, target_is_directory=True)
            policy = Policy(SandboxPolicy("searcher", network=True))
            executor = LocalExecutor(workspace, policy)
            calls = []
            def forbidden(*args, **kwargs):
                calls.append(args)
                raise AssertionError("worker must not run")
            executor.run_argv = forbidden
            runtime = SimpleNamespace(workspace=workspace, config=SimpleNamespace(network=True),
                                      policy=policy, executor=executor, backend="local")
            response = SandboxSearchBackend(runtime).run({"query": "Mars"})
            self.assertEqual(response["status"], "error")
            self.assertEqual(response["errors"][0]["code"], "SANDBOX_UNAVAILABLE")
            self.assertEqual(calls, [])
            self.assertEqual(sorted(p.name for p in sibling.root.iterdir()), ["private.txt"])
            self.assertEqual(sibling.read_text("private.txt"), "preserve")

    def test_worker_rejects_linked_request_file(self):
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job = root / "agent2_requests" / ("a" * 32)
            job.mkdir(parents=True)
            private = root / "private.json"
            private.write_text('{"secret":"fixture"}')
            (job / "request.json").symlink_to(private)
            try:
                os.chdir(root)
                with self.assertRaises((ValueError, OSError)):
                    worker._request_file(f"agent2_requests/{'a' * 32}/request.json")
                self.assertEqual(private.read_text(), '{"secret":"fixture"}')
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main(verbosity=2)
