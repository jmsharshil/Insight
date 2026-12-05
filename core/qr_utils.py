"""
Utilities for generating QR codes for public Insight Institute forms
(Lead Inquiry Form & Student Admission Form).
"""
import base64
import io
from typing import Dict, Optional
from urllib.parse import urlencode

import qrcode
import qrcode.image.svg
from django.conf import settings
from PIL import Image, ImageDraw, ImageFont


DEFAULT_PUBLIC_FORMS_BASE_URL = "https://crm.insightinstitute.co"

FORM_DEFINITIONS: Dict[str, Dict[str, str]] = {
    "inquiry": {
        "key": "inquiry",
        "title": "Inquiry Form",
        "subtitle": "Scan to submit your inquiry",
        "path": "/insight/public/lead-inquiry-form",
        "filename_prefix": "inquiry_form_qr",
    },
    "admission": {
        "key": "admission",
        "title": "Admission Form",
        "subtitle": "Scan to fill your admission form",
        "path": "/insight/student/admission-form",
        "filename_prefix": "admission_form_qr",
    },
}

# Whitelisted optional query params that may be appended to the encoded form URL
ALLOWED_URL_QUERY_PARAMS = ("id", "branch", "source", "course", "ref")


def get_public_forms_base_url() -> str:
    base = getattr(settings, "PUBLIC_FORMS_BASE_URL", DEFAULT_PUBLIC_FORMS_BASE_URL)
    return (base or DEFAULT_PUBLIC_FORMS_BASE_URL).rstrip("/")


def build_form_url(
    form_type: str,
    query_params: Optional[Dict[str, str]] = None,
    base_url: Optional[str] = None,
) -> str:
    """
    Build the full URL for a supported form type (`inquiry` or `admission`).
    """
    if form_type not in FORM_DEFINITIONS:
        raise ValueError(
            f"Unsupported form_type '{form_type}'. "
            f"Valid options: {', '.join(FORM_DEFINITIONS.keys())}."
        )

    base = (base_url or get_public_forms_base_url()).rstrip("/")
    url = f"{base}{FORM_DEFINITIONS[form_type]['path']}"

    if query_params:
        cleaned = {
            k: str(v).strip()
            for k, v in query_params.items()
            if k in ALLOWED_URL_QUERY_PARAMS and v is not None and str(v).strip() != ""
        }
        if cleaned:
            url = f"{url}?{urlencode(cleaned)}"

    return url


def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    """
    Best-effort TrueType font loader across Windows and Linux, falling back to
    Pillow's built-in font if system fonts are unavailable.
    """
    candidates = (
        ["arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"]
        if bold
        else ["arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"]
    )
    for font_name in candidates:
        try:
            return ImageFont.truetype(font_name, size=size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def generate_qr_png_bytes(
    url: str,
    box_size: int = 12,
    border: int = 4,
    fill_color: str = "black",
    back_color: str = "white",
    title: Optional[str] = None,
    subtitle: Optional[str] = None,
) -> bytes:
    """
    Generate a high-resolution PNG QR code for `url`.
    When `title` is provided, renders a clean printable card with a header and footer.
    """
    box_size = max(4, min(int(box_size), 30))
    border = max(1, min(int(border), 10))

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=box_size,
        border=border,
    )
    qr.add_data(url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color=fill_color, back_color=back_color).convert("RGB")

    if not title:
        buf = io.BytesIO()
        qr_img.save(buf, format="PNG")
        return buf.getvalue()

    qr_w, qr_h = qr_img.size
    padding_x = max(40, int(qr_w * 0.1))
    header_h = max(90, int(qr_h * 0.2))
    footer_h = max(75, int(qr_h * 0.16))

    canvas_w = qr_w + padding_x * 2
    canvas_h = header_h + qr_h + footer_h
    canvas = Image.new("RGB", (canvas_w, canvas_h), "white")
    draw = ImageDraw.Draw(canvas)

    # Outer subtle border
    draw.rectangle(
        [(8, 8), (canvas_w - 9, canvas_h - 9)],
        outline="#D0D7DE",
        width=2,
    )

    title_font = _load_font(size=max(24, int(qr_w * 0.065)), bold=True)
    subtitle_font = _load_font(size=max(14, int(qr_w * 0.036)), bold=False)
    url_font = _load_font(size=max(12, int(qr_w * 0.026)), bold=False)

    # Centered title
    title_bbox = draw.textbbox((0, 0), title, font=title_font)
    title_w = title_bbox[2] - title_bbox[0]
    title_h = title_bbox[3] - title_bbox[1]
    title_y = int((header_h - title_h) * 0.28)
    draw.text(
        ((canvas_w - title_w) / 2, title_y),
        title,
        fill="#111827",
        font=title_font,
    )

    # Centered subtitle
    if subtitle:
        sub_bbox = draw.textbbox((0, 0), subtitle, font=subtitle_font)
        sub_w = sub_bbox[2] - sub_bbox[0]
        sub_y = title_y + title_bbox[3] + max(14, int(qr_w * 0.02))
        draw.text(
            ((canvas_w - sub_w) / 2, sub_y),
            subtitle,
            fill="#4B5563",
            font=subtitle_font,
        )

    # Paste QR code
    canvas.paste(qr_img, (padding_x, header_h))

    # Centered footer URL (truncate gracefully if very long)
    display_url = url if len(url) <= 64 else f"{url[:61]}..."
    url_bbox = draw.textbbox((0, 0), display_url, font=url_font)
    url_w = url_bbox[2] - url_bbox[0]
    url_h = url_bbox[3] - url_bbox[1]
    url_y = header_h + qr_h + int((footer_h - url_h) * 0.45)
    draw.text(
        ((canvas_w - url_w) / 2, url_y),
        display_url,
        fill="#6B7280",
        font=url_font,
    )

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def generate_qr_svg_bytes(
    url: str,
    box_size: int = 12,
    border: int = 4,
) -> bytes:
    """
    Generate a scalable SVG QR code for `url`.
    """
    box_size = max(4, min(int(box_size), 30))
    border = max(1, min(int(border), 10))

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=box_size,
        border=border,
        image_factory=qrcode.image.svg.SvgPathImage,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image()

    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue()


def generate_qr_base64(
    url: str,
    box_size: int = 12,
    border: int = 4,
    title: Optional[str] = None,
    subtitle: Optional[str] = None,
) -> str:
    """
    Return a data URI (`data:image/png;base64,...`) for direct embedding in JSON/HTML.
    """
    png_bytes = generate_qr_png_bytes(
        url=url,
        box_size=box_size,
        border=border,
        title=title,
        subtitle=subtitle,
    )
    encoded = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{encoded}"
