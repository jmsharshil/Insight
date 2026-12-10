import os
import sys

import requests

from core.whatsapp_auth import appsecret_proof_params


# Replace with the actual recipient's WhatsApp number (with country code, e.g., 918401611072)
RECIPIENT_NUMBER = os.getenv("WHATSAPP_TEST_RECIPIENT", "918401611072")


def _get_whatsapp_credentials():
    """Load WhatsApp credentials from environment variables, .env, or Django settings."""
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass

    phone_number_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    access_token = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
    if phone_number_id and access_token:
        return phone_number_id, access_token

    try:
        import django
        from django.conf import settings

        if not settings.configured:
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "insight.settings")
            django.setup()
        phone_number_id = getattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "") or phone_number_id
        access_token = getattr(settings, "WHATSAPP_ACCESS_TOKEN", "") or access_token
    except Exception:
        pass

    return phone_number_id, access_token


def main():
    phone_number_id, access_token = _get_whatsapp_credentials()
    if not phone_number_id or not access_token:
        print("Missing WHATSAPP_PHONE_NUMBER_ID or WHATSAPP_ACCESS_TOKEN in environment/.env.")
        sys.exit(1)

    url = f"https://graph.facebook.com/v19.0/{phone_number_id}/messages"
    params = appsecret_proof_params(
        access_token,
        os.getenv("WHATSAPP_APP_SECRET", ""),
        os.getenv("WHATSAPP_APPSECRET_PROOF", ""),
    )
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }
    data = {
        "messaging_product": "whatsapp",
        "to": RECIPIENT_NUMBER,
        "type": "template",
        "template": {
            "name": "admission_process",
            "language": {
                "code": "en",
            },
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {
                            "type": "text",
                            "text": "Rahul Mehta",
                        },
                        {
                            "type": "text",
                            "text": "Insight Institute of Professional Studies",
                        },
                        {
                            "type": "text",
                            "text": "IIPS-000251",
                        },
                    ],
                },
                {
                    "type": "button",
                    "sub_type": "url",
                    "index": 0,
                    "parameters": [
                        {
                            "type": "text",
                            "text": "IIPS-000251",
                        }
                    ],
                },
            ],
        },
    }

    response = requests.post(url, headers=headers, json=data, params=params, timeout=15)

    print(f"Status Code: {response.status_code}")
    try:
        print(f"Response: {response.json()}")
    except ValueError:
        print(f"Response: {response.text}")


if __name__ == "__main__":
    main()
