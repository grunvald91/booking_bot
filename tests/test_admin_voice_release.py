"""Only the reviewed registration may be added to the live API entrypoint."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts.deploy_admin_schedule_voice import MAIN, ROUTE, REGISTRATION, DROPIN_DATA, plan_main, plan_route, reviewed_route_versions

ROOT = Path(__file__).resolve().parents[1]


class VoiceReleaseTests(unittest.TestCase):
    def test_exact_baseline_and_already_active(self):
        desired = (ROOT / MAIN).read_bytes()
        baseline = desired.replace(REGISTRATION, b"", 1)
        self.assertNotEqual(baseline, desired)
        self.assertEqual(plan_main(baseline, desired), desired)
        self.assertEqual(plan_main(desired, desired), desired)

    def test_unknown_drift_and_partial_registration_are_refused(self):
        desired = (ROOT / MAIN).read_bytes()
        for live in (b"", desired + b"\nother_router()\n",
                     desired.replace(b"app.include_router(admin_voice.router)\n", b"")):
            with self.subTest(live_length=len(live)):
                with self.assertRaises(ValueError):
                    plan_main(live, desired)
        with self.assertRaises(ValueError):
            plan_main(desired, desired + REGISTRATION)

    def test_route_install_upgrade_and_idempotence(self):
        old, desired = b"old reviewed route", b"new reviewed route"
        for live in (None, old, desired):
            self.assertEqual(plan_route(live, desired, (old, desired)), desired)
        for live in (b"", old + b"\nmanual edit", b"future route"):
            with self.assertRaises(ValueError):
                plan_route(live, desired, (old, desired))
        with self.assertRaises(ValueError):
            plan_route(old, b"unreviewed candidate", (old, desired))

    def test_history_includes_only_first_parent_release_versions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root,
                                               stderr=subprocess.STDOUT).strip()
            git("init", "-b", "main")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "Release fixture")
            route = root / ROUTE
            route.parent.mkdir(parents=True)
            def commit_route(data, message):
                route.write_bytes(data)
                git("add", ROUTE)
                git("commit", "-m", message)
            old, intermediate, desired = b"old route", b"unmerged intermediate", b"new route"
            commit_route(old, "initial release")
            git("checkout", "-b", "feature")
            commit_route(intermediate, "intermediate feature")
            commit_route(desired, "final feature")
            git("checkout", "main")
            git("merge", "--no-ff", "feature", "-m", "approved release")
            versions = reviewed_route_versions(root, desired)
            self.assertEqual(set(versions), {old, desired})
            self.assertEqual(plan_route(old, desired, versions), desired)
            with self.assertRaises(ValueError):
                plan_route(intermediate, desired, versions)
            with self.assertRaises(RuntimeError):
                reviewed_route_versions(root, b"dirty candidate")

    def test_current_main_history_supports_previous_route(self):
        desired = (ROOT / ROUTE).read_bytes()
        versions = reviewed_route_versions(ROOT, desired)
        previous = subprocess.check_output(
            ["git", "show", "bd0c5ed83e52364c491578039a2d9f128c0c728c:" + ROUTE], cwd=ROOT)
        self.assertIn(previous, versions)
        self.assertEqual(plan_route(previous, desired, versions), desired)

    def test_only_existing_root_owned_voice_handoff_is_referenced(self):
        self.assertEqual(DROPIN_DATA, b"[Service]\nEnvironmentFile=/opt/ai_growth_os/deploy/voice_api_key.env\n")
        self.assertNotIn(b"VOICE_API_KEY=", DROPIN_DATA)


if __name__ == "__main__":
    unittest.main()
