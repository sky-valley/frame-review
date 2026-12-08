from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from frame_review import identity
from frame_review.storage import RequestError


class IdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_external_account_can_sign_in_to_browser_and_mcp(self):
        claims = {"sub": "creator-account", "email": "creator@gmail.com", "email_verified": True}
        request = SimpleNamespace(session={"previous": "session"})
        google = SimpleNamespace(authorize_access_token=AsyncMock(return_value={"userinfo": claims}))

        with (patch.multiple(identity, WORKSPACE="", browser_google=google, mcp_provider=object()),
              patch.object(identity, "get_access_token", return_value=SimpleNamespace(claims=claims))):
            response = await identity.browser_callback(request)
            self.assertEqual(response.status_code, 303)
            self.assertEqual(request.session, {"subject": "creator-account"})
            self.assertEqual(await identity.mcp_actor(), "creator-account")

    def test_external_mode_requires_a_verified_google_identity(self):
        with patch.object(identity, "WORKSPACE", ""):
            for sub, email, verified in [("creator", "creator@gmail.com", False), ("creator", "", True),
                                         ("", "creator@gmail.com", True)]:
                with self.subTest(sub=sub, email=email, verified=verified), self.assertRaises(RequestError) as error:
                    identity.verified_identity(sub, email, verified, None)
                self.assertEqual(error.exception.status, 403)

    def test_configured_workspace_still_requires_matching_email_and_hosted_domain(self):
        with patch.object(identity, "WORKSPACE", "example.com"):
            self.assertEqual(identity.verified_identity("staff", "staff@example.com", "true", "example.com"), "staff")
            for email, domain in [("staff@example.com", None), ("creator@gmail.com", "example.com")]:
                with self.subTest(email=email, domain=domain), self.assertRaises(RequestError) as error:
                    identity.verified_identity("creator", email, True, domain)
                self.assertEqual(error.exception.status, 403)
