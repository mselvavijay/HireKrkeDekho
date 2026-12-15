import os
import unittest
from fastapi.testclient import TestClient
from app import app
from services.auth_token_service import verify_access_token


class TestConsultationPage(unittest.TestCase):
    def test_consultation_html_seo_a11y_and_no_dev_login(self):
        client = TestClient(app)
        res = client.get("/consultation")
        self.assertEqual(res.status_code, 200)
        html = res.text

        self.assertIn('<link rel="canonical" href="https://www.hirekrkedekho.in/consultation" />', html)
        self.assertIn('<meta property="og:url" content="https://www.hirekrkedekho.in/consultation" />', html)
        self.assertEqual(html.count("<h1 "), 1)
        self.assertNotIn("daily contest", html.lower().split("<title>")[1].split("</title>")[0])
        self.assertNotIn('consultation-shell" aria-hidden="true"', html)
        self.assertNotIn("mobile-context-btn", html)
        self.assertNotIn("context_backdrop_overlay", html)
        self.assertNotIn("dev_mock_login_box", html)
        self.assertNotIn("accounts.google.com/gsi/client", html)
        self.assertIn('id="toast_container" aria-live="polite"', html)
        self.assertIn('id="profile_modal_overlay"', html)
        self.assertIn('role="dialog" aria-modal="true" aria-labelledby="profile_modal_title"', html)
        self.assertIn('id="user_input_field"', html)
        self.assertIn('aria-label="Describe your background or role"', html)

    def test_mock_token_requires_dev_mode(self):
        token = "test-user-id:tester@example.com:9999999999:mock_sig"
        old = os.environ.pop("DEV_MODE", None)
        try:
            self.assertIsNone(verify_access_token(token))
            os.environ["DEV_MODE"] = "1"
            self.assertEqual(verify_access_token(token), {"user_id": "test-user-id", "email": "tester@example.com"})
        finally:
            if old is None:
                os.environ.pop("DEV_MODE", None)
            else:
                os.environ["DEV_MODE"] = old


if __name__ == "__main__":
    unittest.main()
