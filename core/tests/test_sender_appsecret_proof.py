from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from core.sender import WhatsAppConfig, WhatsAppSender
from core.whatsapp_auth import appsecret_proof_params


class WhatsAppAppSecretProofTests(unittest.TestCase):
    def _sender(self, appsecret_proof="appsecret-proof"):
        return WhatsAppSender(
            WhatsAppConfig(
                phone_number_id="phone-id",
                access_token="access-token",
                appsecret_proof=appsecret_proof,
            )
        )

    def test_proof_is_generated_for_each_message_and_media_request(self):
        sender = self._sender(appsecret_proof="appsecret-proof")
        response = Mock(status_code=200)
        response.json.return_value = {"id": "media-id"}

        with patch.object(sender.session, "post", return_value=response) as post, patch(
            "core.sender.appsecret_proof_params", wraps=appsecret_proof_params
        ) as proof_params:
            sender.send_text("919999999999", "hello")
            with tempfile.TemporaryDirectory() as temp_dir:
                media_file = Path(temp_dir) / "media.bin"
                media_file.write_bytes(b"media")
                sender.upload_media(str(media_file))

        self.assertEqual(post.call_count, 2)
        expected = {"appsecret_proof": "appsecret-proof"}
        self.assertEqual([call.kwargs["params"] for call in post.call_args_list], [expected, expected])
        self.assertEqual(proof_params.call_count, 2)
        sender.close()

    def test_missing_appsecret_proof_fails_before_request(self):
        sender = self._sender(appsecret_proof="")
        with patch.object(sender.session, "post") as post:
            with self.assertRaisesRegex(ValueError, "WHATSAPP_APPSECRET_PROOF"):
                sender.send_text("919999999999", "hello")
        post.assert_not_called()
        sender.close()

if __name__ == "__main__":
    unittest.main()
