"""Vercel runs this on every deployment: update the online database."""
import os
import subprocess
import sys


def manage(*args):
    subprocess.run([sys.executable, "manage.py", *args], check=True)


if __name__ == "__main__":
    if not os.environ.get("DATABASE_URL"):
        sys.exit("DATABASE_URL is missing. Connect a PostgreSQL database to the Vercel project, then redeploy.")
    manage("migrate", "--noinput")
    manage("setup_live")
