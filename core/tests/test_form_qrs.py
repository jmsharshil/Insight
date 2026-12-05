"""
Tests for Inquiry Form and Admission Form QR code utilities, API endpoints,
and generated static QR image decoding.
"""
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase
from rest_framework.test import APIClient

from core.qr_utils import build_form_url, generate_qr_png_bytes, generate_qr_svg_bytes


INQUIRY_URL = "https://crm.insightinstitute.co/insight/public/lead-inquiry-form"
ADMISSION_URL = "https://crm.insightinstitute.co/insight/student/admission-form"


def _decode_qr_png(png_bytes: bytes) -> str:
    arr = np.frombuffer(png_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    detector = cv2.QRCodeDetector()
    data, _, _ = detector.detectAndDecode(img)
    return data


class FormQRUtilsTests(SimpleTestCase):
    def test_build_form_urls(self):
        self.assertEqual(build_form_url("inquiry"), INQUIRY_URL)
        self.assertEqual(build_form_url("admission"), ADMISSION_URL)

    def test_build_form_url_with_allowed_query_params(self):
        url = build_form_url(
            "admission",
            query_params={"id": "IIPS-000123", "branch": "mumbai", "ignored": "secret"},
        )
        self.assertEqual(url, f"{ADMISSION_URL}?id=IIPS-000123&branch=mumbai")

    def test_build_form_url_rejects_unknown_type(self):
        with self.assertRaises(ValueError):
            build_form_url("unknown")

    def test_generated_plain_and_labeled_pngs_decode_to_exact_urls(self):
        for expected_url, title in [
            (INQUIRY_URL, "Inquiry Form"),
            (ADMISSION_URL, "Admission Form"),
        ]:
            plain = generate_qr_png_bytes(expected_url)
            self.assertEqual(_decode_qr_png(plain), expected_url)

            labeled = generate_qr_png_bytes(
                expected_url,
                title=title,
                subtitle="Scan to open",
            )
            self.assertEqual(_decode_qr_png(labeled), expected_url)

    def test_generated_svg_is_valid_xml(self):
        svg_bytes = generate_qr_svg_bytes(INQUIRY_URL)
        text = svg_bytes.decode("utf-8")
        self.assertIn("<svg", text)
        self.assertIn("</svg>", text)


@patch("auditlog.middleware.AuditLogMiddleware._create_log_entry")
class FormQRAPITests(SimpleTestCase):
    def setUp(self):
        self.client = APIClient()

    def test_list_endpoint_returns_both_forms(self, _mock_audit):
        res = self.client.get("/api/v1/qr-codes/forms/")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertIn("inquiry", body["data"])
        self.assertIn("admission", body["data"])
        self.assertEqual(body["data"]["inquiry"]["target_url"], INQUIRY_URL)
        self.assertEqual(body["data"]["admission"]["target_url"], ADMISSION_URL)
        self.assertTrue(body["data"]["inquiry"]["qr_base64"].startswith("data:image/png;base64,"))
        self.assertTrue(body["data"]["admission"]["qr_base64"].startswith("data:image/png;base64,"))

    def test_detail_png_default_and_download(self, _mock_audit):
        res = self.client.get("/api/v1/qr-codes/forms/inquiry/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Content-Type"], "image/png")
        self.assertIn("inline", res["Content-Disposition"])
        self.assertEqual(_decode_qr_png(res.content), INQUIRY_URL)

        res_dl = self.client.get("/api/v1/qr-codes/forms/admission/?download=true&labeled=true")
        self.assertEqual(res_dl.status_code, 200)
        self.assertEqual(res_dl["Content-Type"], "image/png")
        self.assertIn("attachment", res_dl["Content-Disposition"])
        self.assertIn("admission_form_qr_labeled.png", res_dl["Content-Disposition"])
        self.assertEqual(_decode_qr_png(res_dl.content), ADMISSION_URL)

    def test_detail_with_forwarded_admission_id(self, _mock_audit):
        res = self.client.get("/api/v1/qr-codes/forms/admission/?id=IIPS-000042")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(_decode_qr_png(res.content), f"{ADMISSION_URL}?id=IIPS-000042")

    def test_detail_svg_format(self, _mock_audit):
        res = self.client.get("/api/v1/qr-codes/forms/inquiry/?format=svg")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Content-Type"], "image/svg+xml")
        self.assertIn(b"<svg", res.content)

    def test_detail_json_format(self, _mock_audit):
        res = self.client.get("/api/v1/qr-codes/forms/admission/?format=json&id=IIPS-000099")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["data"]["target_url"], f"{ADMISSION_URL}?id=IIPS-000099")
        self.assertTrue(body["data"]["qr_base64"].startswith("data:image/png;base64,"))

    def test_detail_invalid_form_type_returns_404(self, _mock_audit):
        res = self.client.get("/api/v1/qr-codes/forms/nonexistent/")
        self.assertEqual(res.status_code, 404)
        self.assertFalse(res.json()["success"])

    def test_detail_invalid_output_format_returns_400(self, _mock_audit):
        res = self.client.get("/api/v1/qr-codes/forms/inquiry/?output=bmp")
        self.assertEqual(res.status_code, 400)
        self.assertFalse(res.json()["success"])

    def test_management_command_creates_decodable_files(self, _mock_audit):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            out = StringIO()
            call_command("generate_form_qrs", output_dir=tmpdir, stdout=out)
            tmp_path = Path(tmpdir)
            for prefix, expected_url in [
                ("inquiry_form_qr", INQUIRY_URL),
                ("admission_form_qr", ADMISSION_URL),
            ]:
                self.assertEqual(
                    _decode_qr_png((tmp_path / f"{prefix}.png").read_bytes()),
                    expected_url,
                )
                self.assertEqual(
                    _decode_qr_png((tmp_path / f"{prefix}_labeled.png").read_bytes()),
                    expected_url,
                )
                self.assertIn("<svg", (tmp_path / f"{prefix}.svg").read_text(encoding="utf-8"))

    def test_generated_static_media_files_decode_correctly(self, _mock_audit):
        qr_dir = Path(settings.BASE_DIR) / "media" / "qr" / "forms"
        for prefix, expected_url in [
            ("inquiry_form_qr", INQUIRY_URL),
            ("admission_form_qr", ADMISSION_URL),
        ]:
            self.assertEqual(
                _decode_qr_png((qr_dir / f"{prefix}.png").read_bytes()),
                expected_url,
            )
            self.assertEqual(
                _decode_qr_png((qr_dir / f"{prefix}_labeled.png").read_bytes()),
                expected_url,
            )
            self.assertIn("<svg", (qr_dir / f"{prefix}.svg").read_text(encoding="utf-8"))
