import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import scripts.run_followups as run_followups


class _StubFollowUpAgent:
    def __init__(self):
        self.calls = []

    def run(self, *, dry_run: bool = False, limit: int | None = None):
        self.calls.append((dry_run, limit))
        return {
            "silence_4d": [1],
            "silence_9d": [],
            "silence_21d": [],
        }


class TestRunFollowupsScript(unittest.TestCase):
    def test_main_passes_dry_run_and_limit_through(self):
        stub = _StubFollowUpAgent()

        with patch.object(run_followups, "init_database") as init_db, patch.object(
            run_followups, "FollowUpAgent", return_value=stub
        ):
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                exit_code = run_followups.main(["--dry-run", "--limit", "25"])

        self.assertEqual(exit_code, 0)
        init_db.assert_called_once()
        self.assertEqual(stub.calls, [(True, 25)])
        output = buffer.getvalue()
        self.assertIn("dry_run: true", output)
        self.assertIn("limit: 25", output)
        self.assertIn("silence_4d: would process 1 lead(s) [1]", output)


if __name__ == "__main__":
    unittest.main(verbosity=2)
