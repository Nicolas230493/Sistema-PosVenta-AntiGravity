"""
SPEC-FIX-25 R4: rangos de fecha "sargables". Filtrar por `campo__date=` o `campo__month=` obliga a
SQLite a convertir la fecha de cada fila (sin índice); un rango [inicio, fin) usa el índice.
"""
from datetime import datetime, time, timedelta

from django.utils import timezone


def day_start(day):
    """Inicio (aware, hora local) del día `day`."""
    return timezone.make_aware(datetime.combine(day, time.min))


def day_range(day):
    """(inicio, fin) del día local `day`, para filtrar con __gte / __lt."""
    return day_start(day), day_start(day + timedelta(days=1))


def month_range(year, month):
    """(inicio, fin) del mes local, para filtrar con __gte / __lt."""
    start = day_start(datetime(year, month, 1).date())
    next_month = datetime(year + month // 12, month % 12 + 1, 1).date()
    return start, day_start(next_month)


PAGE_SIZE = 50


def paginate(request, queryset, per_page=PAGE_SIZE):
    """
    SPEC-FIX-25 R1/R5: devuelve (page_obj, query_string) para templates/includes/pagination.html.
    `query_string` conserva los filtros del GET sin el número de página.
    """
    from django.core.paginator import Paginator

    page_obj = Paginator(queryset, per_page).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    return page_obj, params.urlencode()
