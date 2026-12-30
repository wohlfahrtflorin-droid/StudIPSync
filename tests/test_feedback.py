import unittest
from unittest.mock import MagicMock, patch

import requests

from studipsync.feedback import (
    DEFAULT_FEEDBACK_ENDPOINT,
    FeedbackError,
    build_feedback_payload,
    resolve_feedback_endpoint,
    sanitize_log_excerpt,
    submit_feedback,
)


class FeedbackPayloadTests(unittest.TestCase):
    def test_rejects_short_message(self):
        with self.assertRaises(FeedbackError):
            build_feedback_payload("hi")

    def test_builds_payload_with_selection_and_sanitized_log(self):
        payload = build_feedback_payload(
            message="Sync bleibt nach VPN-Wechsel hängen",
            category="bug",
            selection={
                "rect": {"x": 10, "y": 20, "w": 300, "h": 120},
                "elements": ["Übersicht", "Jetzt synchronisieren"],
                "textExcerpt": "Jetzt synchronisieren",
            },
            log_excerpt=(
                "2026-12-30 INFO Pfad C:\\Users\\maxmuster\\StudIPSync\\sync.log\n"
                "2026-12-30 ERROR Bearer secret_abc123 password=geheim\n"
            ),
            meta={"appVersion": "1.6", "view": "overview"},
        )
        self.assertEqual(payload["category"], "bug")
        self.assertEqual(payload["website"], "")
        self.assertEqual(payload["meta"]["appVersion"], "1.6")
        self.assertIn("selection", payload)
        self.assertIn("C:\\Users\\<user>\\StudIPSync\\sync.log", payload["logExcerpt"])
        self.assertNotIn("maxmuster", payload["logExcerpt"])
        self.assertNotIn("secret_abc123", payload["logExcerpt"])
        self.assertNotIn("geheim", payload["logExcerpt"])

    def test_falls_back_to_feedback_category_for_unknown_value(self):
        payload = build_feedback_payload("Allgemeiner Hinweis zur App", category="unknown")
        self.assertEqual(payload["category"], "feedback")

    def test_sanitize_log_excerpt_limits_lines(self):
        raw = "\n".join(f"line {i}" for i in range(40))
        cleaned = sanitize_log_excerpt(raw, max_lines=5)
        self.assertEqual(cleaned.splitlines(), ["line 35", "line 36", "line 37", "line 38", "line 39"])


class FeedbackSubmissionTests(unittest.TestCase):
    def test_resolve_endpoint_uses_default_or_env_override(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(resolve_feedback_endpoint(), DEFAULT_FEEDBACK_ENDPOINT)
        with patch.dict("os.environ", {"STUDIPSYNC_FEEDBACK_URL": "https://example.test/api/feedback"}):
            self.assertEqual(resolve_feedback_endpoint(), "https://example.test/api/feedback")

    @patch("studipsync.feedback.requests.post")
    def test_submit_feedback_success(self, mock_post):
        response = MagicMock()
        response.ok = True
        response.json.return_value = {"ok": True, "issueNumber": 42}
        mock_post.return_value = response

        result = submit_feedback(
            message="Das neue Dark-Theme sieht super aus!",
            category="feedback",
            meta={"appVersion": "1.6", "view": "overview"},
        )
        self.assertEqual(result, {"ok": True, "issueNumber": 42})
        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], DEFAULT_FEEDBACK_ENDPOINT)
        self.assertEqual(kwargs["json"]["category"], "feedback")

    @patch("studipsync.feedback.requests.post")
    def test_submit_feedback_surfaces_server_error(self, mock_post):
        response = MagicMock()
        response.ok = False
        response.json.return_value = {"ok": False, "error": "Zu viele Meldungen"}
        mock_post.return_value = response

        with self.assertRaisesRegex(FeedbackError, "Zu viele Meldungen"):
            submit_feedback(message="Noch eine Testmeldung")

    @patch("studipsync.feedback.requests.post")
    def test_submit_feedback_handles_network_error(self, mock_post):
        mock_post.side_effect = requests.ConnectionError("offline")

        with self.assertRaisesRegex(FeedbackError, "Bist du online"):
            submit_feedback(message="Offline-Testmeldung")


if __name__ == "__main__":
    unittest.main()
