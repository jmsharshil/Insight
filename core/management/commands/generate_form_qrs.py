"""
Management command to generate static PNG (plain & labeled) and SVG QR code
files for the public Inquiry Form and Admission Form.

Usage:
    python manage.py generate_form_qrs
    python manage.py generate_form_qrs --output-dir media/qr/forms --box-size 14
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from core.qr_utils import (
    FORM_DEFINITIONS,
    build_form_url,
    generate_qr_png_bytes,
    generate_qr_svg_bytes,
)


class Command(BaseCommand):
    help = "Generate static PNG (plain & labeled) and SVG QR codes for Inquiry and Admission forms."

    def add_arguments(self, parser):
        media_root = getattr(settings, "MEDIA_ROOT", "") or (Path(settings.BASE_DIR) / "media")
        default_dir = Path(media_root) / "qr" / "forms"
        parser.add_argument(
            "--output-dir",
            type=str,
            default=str(default_dir),
            help="Directory where QR files will be written (default: <MEDIA_ROOT>/qr/forms).",
        )
        parser.add_argument(
            "--box-size",
            type=int,
            default=14,
            help="QR module size in pixels (default: 14).",
        )
        parser.add_argument(
            "--base-url",
            type=str,
            default=None,
            help="Override base URL (defaults to settings.PUBLIC_FORMS_BASE_URL).",
        )

    def handle(self, *args, **options):
        output_dir = Path(options["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        box_size = options["box_size"]
        base_url = options["base_url"]

        for form_key, meta in FORM_DEFINITIONS.items():
            url = build_form_url(form_key, base_url=base_url)
            prefix = meta["filename_prefix"]

            plain_png_path = output_dir / f"{prefix}.png"
            labeled_png_path = output_dir / f"{prefix}_labeled.png"
            svg_path = output_dir / f"{prefix}.svg"

            plain_png_path.write_bytes(
                generate_qr_png_bytes(url=url, box_size=box_size)
            )
            labeled_png_path.write_bytes(
                generate_qr_png_bytes(
                    url=url,
                    box_size=box_size,
                    title=meta["title"],
                    subtitle=meta["subtitle"],
                )
            )
            svg_path.write_bytes(
                generate_qr_svg_bytes(url=url, box_size=box_size)
            )

            self.stdout.write(
                self.style.SUCCESS(
                    f"[{form_key}] {url}\n"
                    f"  - {plain_png_path}\n"
                    f"  - {labeled_png_path}\n"
                    f"  - {svg_path}"
                )
            )
