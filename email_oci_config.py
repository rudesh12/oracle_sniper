"""
Email yourself a ready-to-use OCI CLI config, built from this repo's secrets.

The email holds only IDs (user OCID, tenancy OCID, API key fingerprint, region),
never the private key: keep using the .pem you downloaded when you created the
API key, saved as ~/.oci/oci_api_key.pem. Nothing is printed to the (public)
Actions log. See oci_config.example for the format.
"""

import os
import smtplib
import sys
from email.message import EmailMessage


def need(name):
    value = os.environ.get(name, "").strip()
    if not value:
        print(f"Missing secret: {name}", flush=True)
        sys.exit(1)
    return value


def main():
    config = (
        "[DEFAULT]\n"
        f"user={need('OCI_USER_OCID')}\n"
        f"fingerprint={need('OCI_FINGERPRINT')}\n"
        f"tenancy={need('OCI_TENANCY_OCID')}\n"
        f"region={os.environ.get('OCI_REGION', '').strip() or 'ap-mumbai-1'}\n"
        "key_file=~/.oci/oci_api_key.pem\n"
    )
    smtp_user = need("SMTP_USER")
    smtp_pass = need("SMTP_PASS")
    email_to = os.environ.get("EMAIL_TO", "").strip() or smtp_user
    host = os.environ.get("SMTP_HOST", "").strip() or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT", "").strip() or "465")

    msg = EmailMessage()
    msg["Subject"] = "Your OCI CLI config"
    msg["From"] = smtp_user
    msg["To"] = email_to
    msg.set_content(
        "Attached is your OCI CLI config file (IDs only, no private key).\n\n"
        "1. Save the attachment as  ~/.oci/config\n"
        "   (Windows: C:\\Users\\<you>\\.oci\\config, no file extension)\n"
        "2. Copy the API private key .pem you downloaded from the OCI console to\n"
        "   ~/.oci/oci_api_key.pem  (its fingerprint must match the one in the config)\n"
        "3. Test:  oci iam region list\n"
    )
    msg.add_attachment(config.encode(), maintype="text", subtype="plain", filename="config")

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30) as s:
            s.login(smtp_user, smtp_pass)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls()
            s.login(smtp_user, smtp_pass)
            s.send_message(msg)
    print("Config emailed.", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # keep tracebacks (which may hold values) out of the log
        print(f"Failed: {type(exc).__name__}", flush=True)
        sys.exit(1)
