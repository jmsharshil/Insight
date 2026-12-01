import unittest

from core.whatsapp_auth import appsecret_proof_params


class WhatsAppAuthTests(unittest.TestCase):
    def test_configured_appsecret_proof_is_used_directly(self):
        self.assertEqual(
            appsecret_proof_params("access-token", "", "configured-proof"),
            {"appsecret_proof": "configured-proof"},
        )

    def test_proof_requires_direct_configuration(self):
        with self.assertRaisesRegex(ValueError, "WHATSAPP_APPSECRET_PROOF"):
            appsecret_proof_params("access-token", "")


if __name__ == "__main__":
    unittest.main()
