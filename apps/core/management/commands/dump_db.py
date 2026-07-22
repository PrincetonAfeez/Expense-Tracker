"""Management command to dump the database."""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = (
        "Create a compressed PostgreSQL backup with pg_dump (custom format). "
        "Pair with restore_db. Schedule on a worker/cron; ship the file to "
        "off-host object storage for durability."
    )

    def add_arguments(self, parser):
        parser.add_argument("--out-dir", default="backups", help="Directory to write the dump into.")
        parser.add_argument("--label", default="", help="Optional label appended to the filename.")

    def handle(self, *args, **options):
        db = settings.DATABASES["default"]
        if "postgresql" not in db.get("ENGINE", ""):
            raise CommandError("dump_db targets PostgreSQL; the current DATABASE engine is not PostgreSQL.")

        out_dir = Path(options["out_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        label = f"-{options['label']}" if options["label"] else ""
        out_path = out_dir / f"{db.get('NAME', 'db')}-{stamp}{label}.dump"

        cmd = [
            "pg_dump",
            "--format=custom",
            "--no-owner",
            "--no-privileges",
            f"--file={out_path}",
            "--dbname",
            _dsn(db),
        ]
        self.stdout.write(f"Backing up to {out_path} …")
        try:
            subprocess.run(cmd, check=True)
        except FileNotFoundError as exc:  # pragma: no cover - environment dependent
            raise CommandError("pg_dump not found on PATH. Install the PostgreSQL client tools.") from exc
        except subprocess.CalledProcessError as exc:  # pragma: no cover - environment dependent
            raise CommandError(f"pg_dump failed with exit code {exc.returncode}.") from exc
        self.stdout.write(self.style.SUCCESS(f"Backup complete: {out_path} ({out_path.stat().st_size} bytes)."))


def _dsn(db: dict) -> str:
    """Build a libpq connection string from the Django DATABASES entry."""
    parts = {
        "host": db.get("HOST") or "localhost",
        "port": str(db.get("PORT") or 5432),
        "dbname": db.get("NAME", ""),
        "user": db.get("USER", ""),
        "password": db.get("PASSWORD", ""),
    }
    return " ".join(f"{k}={v}" for k, v in parts.items() if v)
