from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import asyncio
import base64
import json
from types import SimpleNamespace
import unittest

spec = spec_from_file_location("intake_guard_under_test", Path(__file__).resolve().parents[1] / "webapp" / "intake_guard.py")
mod = module_from_spec(spec)
spec.loader.exec_module(mod)


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.guard = mod.IntakeGuard()
        self.req = SimpleNamespace(query={"scope": "lead"}, headers={"Origin": "https://promo.servgo.ru"})

    def solved_fixture(self):
        response = asyncio.run(self.guard.challenge(self.req))
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        result = json.loads(response.body)
        self.assertEqual(result["algorithm"], "SHA-256")
        # In-process fixture reads the generated solution. This is not a network solver.
        result["number"] = self.guard.pending[result["salt"]][2]
        return base64.b64encode(json.dumps(result).encode()).decode()

    def test_valid_contact_and_checkbox_allow_one_normal_submission(self):
        result = self.guard.verify(self.req, self.solved_fixture(), "lead", "demo@example.org")
        self.assertIsNone(result)
        self.assertEqual(len(self.guard.pending), 0)

    def test_missing_checkbox_and_per_contact_limits(self):
        self.assertEqual(self.guard.verify(self.req, None, "lead", "demo@example.org").status, 400)
        self.assertIsNone(self.guard.verify(self.req, self.solved_fixture(), "lead", "demo@example.org"))
        self.assertEqual(self.guard.verify(self.req, self.solved_fixture(), "lead", "demo@example.org").status, 429)

    def test_contact_formats_and_routing(self):
        self.assertTrue(mod.phone_contact("+375 (29) 123-45-67"))
        self.assertTrue(mod.email_contact("demo@example.org"))
        self.assertFalse(mod.phone_contact("нет"))
        self.assertFalse(mod.email_contact("нет адреса"))
        self.assertEqual(mod.preferred_contact({"Телефон для клиентов": "+375291234567"}), "+375291234567")
        self.assertEqual(mod.DEFAULT_RECIPIENT, "grunvaldlab@gmail.com")
