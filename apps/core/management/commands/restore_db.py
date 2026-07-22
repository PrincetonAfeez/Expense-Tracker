"""Management command to restore the database."""

from __future__ import annotations

import subprocess
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.core.management.commands.dump_db import _dsn


class Command(BaseCommand):
    help = (
        "Restore a PostgreSQL backup produced by dump_db (pg_restore, custom "
        "format). DESTRUCTIVE: --clean drops existing objects first. Exercise "
        "this regularly against a scratch database — an untested backup is not a "
        "backup (see docs/runbooks/backup-restore.md)."
    )

    def add_arguments(self, parser):
        parser.add_argument("dump_path", help="Path to the .dump file created by dump_db.")
        parser.add_argument(
            "--clean", action="store_true", help="Drop existing objects before restoring (DESTRUCTIVE)."
        )
        parser.add_argument(
            "--yes", action="store_true", help="Skip the confirmation prompt (required for non-interactive runs)."
        )

    def handle(self, *args, **options):
        db = settings.DATABASES["default"]
        if "postgresql" not in db.get("ENGINE", ""):
            raise CommandError("restore_db targets PostgreSQL; the current DATABASE engine is not PostgreSQL.")

        dump_path = Path(options["dump_path"])
        if not dump_path.exists():
            raise CommandError(f"Dump file not found: {dump_path}")
        if not options["yes"]:
            raise CommandError(
                f"Refusing to restore into '{db.get('NAME')}' without --yes. This overwrites the target database."
            )

        cmd = ["pg_restore", "--no-owner", "--no-privileges", "--dbname", _dsn(db)]
        if options["clean"]:
            cmd += ["--clean", "--if-exists"]
        cmd.append(str(dump_path))

        self.stdout.write(f"Restoring {dump_path} into {db.get('NAME')} …")
        try:
            subprocess.run(cmd, check=True)
        except FileNotFoundError as exc:  # pragma: no cover - environment dependent
            raise CommandError("pg_restore not found on PATH. Install the PostgreSQL client tools.") from exc
        except subprocess.CalledProcessError as exc:  # pragma: no cover - environment dependent
            # pg_restore returns non-zero on ignorable warnings; surface but don't mask.
            raise CommandError(f"pg_restore exited with code {exc.returncode}; review output above.") from exc
        self.stdout.write(self.style.SUCCESS("Restore complete. Run `python manage.py migrate --check` to verify."))
