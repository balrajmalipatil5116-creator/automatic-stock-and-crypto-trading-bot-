"""Add a dashboard user from the terminal (useful when ALLOW_SIGNUP=false).
    python add_user.py <username>            (asks for the password; won't show it)
    python add_user.py <username> --admin
"""
import getpass
import sys

import auth

if len(sys.argv) < 2:
    sys.exit(__doc__)
pw = getpass.getpass("Password (min 8 characters): ")
if pw != getpass.getpass("Again: "):
    sys.exit("Passwords did not match.")
try:
    u = auth.create_user(sys.argv[1], pw, admin="--admin" in sys.argv)
    print("Created user", u["username"])
except auth.AuthError as e:
    sys.exit(str(e))
