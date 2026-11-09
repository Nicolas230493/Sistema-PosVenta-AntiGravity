"""
SPEC-PROD-30 §30.1.1: respaldo de la base, sirva con SQLite o PostgreSQL.

    python manage.py backup_database                        # formato según el motor, en ./backups
    python manage.py backup_database --output-dir /ruta --keep 14
    python manage.py backup_database --format json          # JSON también con SQLite

Ver core/backup.py para restaurar.
"""
from django.core.management.base import BaseCommand, CommandError

from core.backup import FORMAT_JSON, FORMAT_SQLITE, create_backup, default_format, prune_backups


class Command(BaseCommand):
    help = "Respalda la base (SQLite: copia comprimida; PostgreSQL u otro: volcado JSON comprimido)."

    def add_arguments(self, parser):
        parser.add_argument('--output-dir', default='backups', help="Carpeta destino (por defecto ./backups).")
        parser.add_argument('--format', choices=['auto', FORMAT_SQLITE, FORMAT_JSON], default='auto')
        parser.add_argument('--keep', type=int, default=0,
                            help="Conservar solo los N respaldos más nuevos de la carpeta (0 = todos).")

    def handle(self, *args, output_dir, format, keep, **options):
        fmt = default_format() if format == 'auto' else format
        try:
            path = create_backup(output_dir, fmt)
        except ValueError as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(f"Backup creado: {path}"))
        for name in prune_backups(output_dir, keep):
            self.stdout.write(f"  Borrado por rotación: {name}")
