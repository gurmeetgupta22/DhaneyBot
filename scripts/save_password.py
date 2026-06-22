"""
DHANEYBOT — Secure Password Setup
===================================
Run this ONCE to securely store your Outlook password
in Windows Credential Manager (the same encrypted vault
your browser uses to save passwords).

After running this, your password never appears in any file.
The watchdog reads it securely from Windows at runtime.

HOW TO RUN:
  python save_password.py
"""

import sys

def save_password():
    try:
        import keyring
    except ImportError:
        print("Installing keyring (secure password storage)...")
        import subprocess
        subprocess.run([sys.executable, "-m", "pip", "install", "keyring"], check=True)
        import keyring

    print()
    print("=" * 54)
    print("  DHANEYBOT — Secure Password Setup")
    print("=" * 54)
    print()
    print("  This stores your Outlook password securely")
    print("  in Windows Credential Manager.")
    print("  It will NOT be saved in any file.")
    print()

    import getpass
    print("  Email: jitreddy@toughtechies.com")
    print()
    password = getpass.getpass("  Enter your Outlook password (hidden): ")

    if not password:
        print("\n  No password entered. Exiting.")
        return

    # Confirm
    confirm = getpass.getpass("  Confirm password (hidden): ")
    if password != confirm:
        print("\n  Passwords do not match. Run again.")
        return

    # Save to Windows Credential Manager
    keyring.set_password(
        "DhaneyBotOutlook",           # service name
        "jitreddy@toughtechies.com", # username
        password
    )

    print()
    print("  Password saved securely to Windows Credential Manager.")
    print()
    print("  To verify it saved correctly, run:")
    print("    python save_password.py verify")
    print()
    print("  You can now run the watchdog safely.")
    print("  Your password is NOT stored in any file.")
    print("=" * 54)
    print()


def verify_password():
    try:
        import keyring
    except ImportError:
        print("keyring not installed. Run: python save_password.py")
        return

    pw = keyring.get_password("DhaneyBotOutlook", "jitreddy@toughtechies.com")
    if pw:
        print()
        print("  Password found in Windows Credential Manager.")
        print(f"  Length: {len(pw)} characters")
        print(f"  Starts with: {pw[0]}{'*' * (len(pw)-2)}{pw[-1]}")
        print("  Watchdog will use this automatically.")
        print()
    else:
        print()
        print("  No password found. Run: python save_password.py")
        print()


def delete_password():
    try:
        import keyring
        keyring.delete_password("DhaneyBotOutlook", "jitreddy@toughtechies.com")
        print("  Password removed from Windows Credential Manager.")
    except Exception as e:
        print(f"  Error: {e}")


if __name__ == "__main__":
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else "save"
    if cmd == "verify":
        verify_password()
    elif cmd == "delete":
        delete_password()
    else:
        save_password()
