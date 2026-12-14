"""Importación de productos en tandas (14-12-2026).

El archivo se lee una sola vez al empezar y sus filas quedan en un ProductImportJob. El navegador pide
tandas cortas (BATCH_SECONDS o BATCH_MAX_ROWS, lo que llegue primero) hasta terminar: ninguna petición
vence el tiempo del servidor, se ve el progreso y, si se corta, se continúa desde la última fila hecha.
Cada fila se graba en su propio savepoint, igual que la importación de un solo paso.
"""
import time
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from .importers import NO_KEY_COLUMN, import_one_row, prices_skipped_warning, read_import_file
from .models import ProductImportJob
from .signals import can_change_prices, price_change_reason

BATCH_SECONDS = 8
BATCH_MAX_ROWS = 1000
LOCK_SECONDS = 120
KEEP_DAYS = 7


class ImportStartError(Exception):
    """El archivo no se puede importar (mensaje apto para mostrar)."""


def _json_value(value):
    """Las celdas de Excel pueden traer tipos que JSON no guarda: se pasan a texto o número."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def start_import(uploaded_file, user):
    """Lee el archivo y crea el trabajo sin importar nada todavía."""
    try:
        headers, rows = read_import_file(uploaded_file)
    except Exception as e:
        raise ImportStartError(f"No se pudo leer el archivo: {e}") from e
    if 'name' not in headers and 'sku' not in headers:
        raise ImportStartError(NO_KEY_COLUMN)
    ProductImportJob.objects.filter(created_at__lt=timezone.now() - timedelta(days=KEEP_DAYS)).delete()
    return ProductImportJob.objects.create(
        user=user, filename=(uploaded_file.name or 'archivo')[:255], total=len(rows),
        rows=[[line, {key: _json_value(value) for key, value in row.items()}] for line, row in rows],
    )


def _claim(job):
    """Marca el trabajo como ocupado; si otra pestaña lo está procesando, devuelve False."""
    now = timezone.now()
    free = Q(locked_until__isnull=True) | Q(locked_until__lt=now)
    claimed = ProductImportJob.objects.filter(free, pk=job.pk, status=ProductImportJob.PENDING).update(
        locked_until=now + timedelta(seconds=LOCK_SECONDS))
    return bool(claimed)


def run_batch(job):
    """Procesa la próxima tanda y guarda el avance. Devuelve el trabajo actualizado."""
    if job.status == ProductImportJob.DONE or not _claim(job):
        job.refresh_from_db()
        return job
    job.refresh_from_db()
    allow_price_changes = can_change_prices(job.user)
    started = time.monotonic()
    position = job.position
    created, updated, skipped_prices, warnings = job.created, job.updated, job.prices_skipped, list(job.warnings)
    with price_change_reason("Importación de archivo"):
        while position < job.total and position - job.position < BATCH_MAX_ROWS:
            line_number, row = job.rows[position]
            was_created, skipped, warning = import_one_row(line_number, row, allow_price_changes)
            if warning:
                warnings.append(warning)
            elif was_created:
                created += 1
            else:
                updated += 1
            skipped_prices += skipped
            position += 1
            if time.monotonic() - started >= BATCH_SECONDS:
                break

    job.position, job.created, job.updated, job.prices_skipped = position, created, updated, skipped_prices
    job.warnings = warnings
    job.locked_until = None
    fields = ['position', 'created', 'updated', 'prices_skipped', 'warnings', 'locked_until']
    if position >= job.total:
        job.status, job.finished_at, job.rows = ProductImportJob.DONE, timezone.now(), []
        if skipped_prices:
            job.warnings.append(prices_skipped_warning(skipped_prices))
        fields += ['status', 'finished_at', 'rows']
    job.save(update_fields=fields)
    return job


def omitted_count(job):
    """Filas omitidas (el aviso de precios no es una fila)."""
    return sum(1 for warning in job.warnings if warning.startswith('Fila '))


def progress(job):
    return {
        'id': job.pk, 'done': job.status == ProductImportJob.DONE, 'position': job.position,
        'total': job.total, 'created': job.created, 'updated': job.updated, 'omitted': omitted_count(job),
    }
