"""
DHANEYBOT — Outlook SMTP Tester
Finds the correct SMTP settings for jit.adapa@outlook.com
Run: python test_email.py
"""
import smtplib, getpass, sys

EMAIL = "jit.adapa@outlook.com"

print()
print("=" * 54)
print("  Outlook SMTP Connection Tester")
print("=" * 54)
print()
print("  Enter your NEW App Password (the one you just created)")
print("  Do NOT use the old one — create a fresh one first")
print()
pw = getpass.getpass("  App Password: ")
if not pw:
    print("  No password entered.")
    sys.exit(1)

# Settings to try — personal Outlook uses different servers
configs = [
    ("smtp-mail.outlook.com",  587, "TLS",  "Personal Outlook (primary)"),
    ("smtp.office365.com",     587, "TLS",  "Office 365"),
    ("smtp-mail.outlook.com",  587, "TTLS", "Personal Outlook (alt)"),
    ("smtp.live.com",          587, "TLS",  "Outlook Live"),
]

print()
working = None

for host, port, mode, label in configs:
    print(f"  Testing {label}...")
    print(f"    {host}:{port}")
    try:
        with smtplib.SMTP(host, port, timeout=10) as s:
            s.ehlo()
            s.starttls()
            s.ehlo()
            s.login(EMAIL, pw)
            print(f"    SUCCESS")
            working = (host, port, label)
            break
    except smtplib.SMTPAuthenticationError:
        print(f"    FAILED — authentication rejected")
    except smtplib.SMTPConnectError as e:
        print(f"    FAILED — cannot connect: {e}")
    except Exception as e:
        print(f"    FAILED — {e}")

print()
print("=" * 54)

if working:
    host, port, label = working
    print(f"  WORKING CONFIG FOUND: {label}")
    print(f"  Host: {host}")
    print(f"  Port: {port}")
    print()

    # Send a real test email
    print("  Sending test email to jit.adapa@outlook.com...")
    try:
        import email.mime.text, email.mime.multipart
        msg = email.mime.multipart.MIMEMultipart()
        msg["Subject"] = "DHANEYBOT — Email test successful"
        msg["From"]    = EMAIL
        msg["To"]      = EMAIL
        msg.attach(email.mime.text.MIMEText(
            "Your DhaneyBot watchdog email is working correctly.\n\n"
            "SMTP server: " + host + "\n"
            "This email confirms alerts will reach you when the agent crashes.",
            "plain"
        ))
        with smtplib.SMTP(host, port, timeout=10) as s:
            s.ehlo(); s.starttls(); s.ehlo()
            s.login(EMAIL, pw)
            s.sendmail(EMAIL, EMAIL, msg.as_string())
        print("  Test email sent! Check your inbox.")
    except Exception as e:
        print(f"  Could not send test email: {e}")

    # Save the password and update config
    print()
    print("  Saving password and updating watchdog config...")
    try:
        import keyring
        keyring.set_password("DhaneyBotOutlook", EMAIL, pw)
        print("  Password saved to Windows Credential Manager")
    except Exception as e:
        print(f"  keyring save: {e}")

    # Write the corrected watchdog config patch
    patch = f"""
# ── CORRECT SMTP SETTINGS for {EMAIL} ──
# Add these to watchdog_fixed.py in the CONFIG section:
"smtp_host": "{host}",
"smtp_port": {port},
"""
    print()
    print("  Update watchdog_fixed.py CONFIG with:")
    print(patch)

    # Auto-patch watchdog_fixed.py
    try:
        with open(r"c:\trading_agent\watchdog_fixed.py", "r", encoding="utf-8") as f:
            code = f.read()

        code = code.replace(
            '"smtp_host":   "smtp.office365.com"',
            f'"smtp_host":   "{host}"'
        ).replace(
            '"smtp_host": "smtp.office365.com"',
            f'"smtp_host": "{host}"'
        ).replace(
            '"smtp_host":   "smtp-mail.outlook.com"',
            f'"smtp_host":   "{host}"'
        )

        with open(r"c:\trading_agent\watchdog_fixed.py", "w", encoding="utf-8") as f:
            f.write(code)

        print("  watchdog_fixed.py updated automatically")
    except Exception as e:
        print(f"  Could not auto-patch watchdog_fixed.py: {e}")
        print(f"  Manually change smtp_host to: {host}")

    print()
    print("  All done. Now run:")
    print("    python watchdog_fixed.py")

else:
    print("  NO WORKING CONFIG FOUND")
    print()
    print("  Most likely causes:")
    print("  1. App Password is wrong — create a fresh one at:")
    print("     account.microsoft.com/security -> App passwords")
    print("  2. SMTP AUTH is disabled on your account")
    print("     Microsoft has been disabling this for some accounts.")
    print()
    print("  Alternative: use Gmail instead")
    print("  Create a free Gmail, enable App Password, update watchdog.")

print("=" * 54)
print()
