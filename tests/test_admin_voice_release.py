"""Only the reviewed registration may be added to the live API entrypoint."""
from pathlib import Path
import unittest

from scripts.deploy_admin_schedule_voice import MAIN, REGISTRATION, DROPIN_DATA, plan_main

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

    def test_only_existing_root_owned_voice_handoff_is_referenced(self):
        self.assertEqual(DROPIN_DATA, b"[Service]\nEnvironmentFile=/opt/ai_growth_os/deploy/voice_api_key.env\n")
        self.assertNotIn(b"VOICE_API_KEY=", DROPIN_DATA)


if __name__ == "__main__":
    unittest.main()
