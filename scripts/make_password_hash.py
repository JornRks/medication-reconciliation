"""Print a password hash to paste into your local .env file.

Usage (PowerShell, from the project folder):
    .venv\\Scripts\\python.exe scripts\\make_password_hash.py

The password is typed at a hidden prompt and is never written to disk.
"""

import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from medrec.auth import hash_password  # noqa: E402


def main():
    password = getpass.getpass("New demo password: ")
    if len(password) < 8:
        sys.exit("Use at least 8 characters.")
    if getpass.getpass("Repeat password: ") != password:
        sys.exit("Passwords did not match.")
    print(hash_password(password))


if __name__ == "__main__":
    main()
