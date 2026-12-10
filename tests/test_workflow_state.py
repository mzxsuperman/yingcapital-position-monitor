from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/monitor-state.sh"


class WorkflowStateTests(unittest.TestCase):
    def test_restore_and_fast_forward_with_conflict_protection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote = root / "remote.git"

            def run(cwd, *args, check=True):
                result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
                if check:
                    self.assertEqual(result.returncode, 0, f"{args}: {result.stderr}")
                return result

            run(root, "git", "init", "--bare", str(remote))
            a, b = root / "runner-a", root / "runner-b"
            for runner in (a, b):
                run(root, "git", "init", str(runner))
                run(runner, "git", "remote", "add", "origin", str(remote))
                run(runner, "bash", str(SCRIPT), "restore")
            path = Path(".runtime/123.json")
            (a / path).write_text('{"pending":[1]}', encoding="utf-8")
            run(a, "bash", str(SCRIPT), "persist")
            (b / path).write_text('{"pending":[2]}', encoding="utf-8")
            conflict = run(b, "bash", str(SCRIPT), "persist", check=False)
            self.assertNotEqual(conflict.returncode, 0)
            self.assertIn("changed since restore", conflict.stderr)
            run(b, "bash", str(SCRIPT), "restore")
            self.assertEqual((b / path).read_text(), '{"pending":[1]}')
            (b / path).write_text('{"pending":[]}', encoding="utf-8")
            run(b, "bash", str(SCRIPT), "persist")
            run(b, "bash", str(SCRIPT), "persist")
            history = run(root, "git", "--git-dir", str(remote), "rev-list", "--count", "monitor-state")
            self.assertEqual(history.stdout.strip(), "2")
            run(a, "bash", str(SCRIPT), "restore")
            self.assertEqual((a / path).read_text(), '{"pending":[]}')
