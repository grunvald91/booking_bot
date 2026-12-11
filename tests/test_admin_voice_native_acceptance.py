from unittest import TestCase
from scripts.admin_voice_native_acceptance import safe_phrase, service_choice, recognition_diagnostic


class VoiceSmokeSafetyTests(TestCase):
    def test_only_exact_read_only_phrase(self):
        for phrase in ("Покажи список услуг", "Покажите список услуг.", "покажи список услуг!"):
            self.assertTrue(safe_phrase(phrase))
        for phrase in ("Запиши клиента", "Покажи список услуг и запиши", "Покажи список услуг. Отмени запись", "", None):
            self.assertFalse(safe_phrase(phrase))

    def test_choice_must_be_in_live_catalogue_and_have_table(self):
        messages = [{"role": "assistant", "blocks": [
            {"type": "table", "rows": [["test"]]},
            {"type": "chips", "items": [
                {"capability": "create_booking", "params": {"service_id": "1"}},
                {"capability": "find_booking_options", "params": {"service_id": "999"}},
                {"capability": "find_booking_options", "params": {"service_id": "1"}}]}]}]
        self.assertEqual(service_choice(messages, {1}), 1)
        with self.assertRaises(RuntimeError):
            service_choice(messages, {2})
        with self.assertRaises(RuntimeError):
            service_choice([{"role": "user", "blocks": messages[0]["blocks"]}], {1})

    def test_diagnostic_never_exposes_unexpected_transcript(self):
        result = recognition_diagnostic({"raw_text":"Покажи список услуг.",
            "text":"unexpected private content", "cleaned":True, "empty":False})
        self.assertEqual(result["raw"], "match")
        self.assertEqual(result["final"], "mismatch")
        self.assertNotIn("unexpected", str(result))
        self.assertEqual(recognition_diagnostic({"empty":True,"empty_reason":"silence"})["empty_reason"],"silence")

    def test_whitespace_is_safe_but_extra_commands_are_not(self):
        self.assertTrue(safe_phrase("Покажи  список услуг."))
        self.assertFalse(safe_phrase("Покажи список услуг, отмени запись"))
