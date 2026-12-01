from typing import Dict


def appsecret_proof_params(
    access_token: str,
    app_secret: str = "",
    appsecret_proof: str = "",
) -> Dict[str, str]:
    appsecret_proof = appsecret_proof.strip()
    if not appsecret_proof:
        raise ValueError("WHATSAPP_APPSECRET_PROOF must be configured to call the Meta Graph API.")
    return {"appsecret_proof": appsecret_proof}
