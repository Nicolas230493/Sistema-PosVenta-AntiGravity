"""Arma las tablas del informe SPEC-STRESS-24 a partir de los JSON de resultados."""
import json
import sys
from pathlib import Path

PROFILES = ['render', 'koyeb', 'pythonanywhere']
KEY_ENDPOINTS = [
    'GET /pos/', 'GET /pos/api/catalog/', 'POST /pos/ (venta 4 ítems)', 'POST /api/sales/sync/ x1',
    'POST /api/sales/sync/ x50', 'POST /api/sales/sync/ x100', 'GET /finance/close/ (arqueo ciego)',
    'POST /finance/close/ (cierre ciego)', 'GET /finance/treasury/', 'GET /products/bi/?period=month',
    'GET /products/bi/?period=all', 'GET /finance/fiscal-reports/ (mes actual)',
    'GET /finance/fiscal-reports/ (export xlsx)', 'GET / (dashboard)', 'GET /finance/profit/',
    'GET /products/ (listado)', 'GET /pos/history/', 'GET /products/api/barcode/ (balanza)', 'GET /finance/ (caja chica)',
]


def load(d, name):
    p = Path(d) / name
    return json.loads(p.read_text()) if p.exists() else None


def fmt(v, unit=''):
    if v is None:
        return '—'
    if isinstance(v, float):
        # Sin separador de miles: "9581" no se confunde con 9,581
        v = f'{v:.0f}' if abs(v) >= 100 else f'{v:.1f}'.replace('.', ',')
    return f'{v}{unit}'


def main(d):
    out = []
    w = out.append
    inp = {e: load(d, f'inprocess_{e}.json') for e in ('sqlite', 'postgres')}
    srv = {p: load(d, f'server_{p}.json') for p in PROFILES}

    w('### Consultas SQL y latencia a CPU completa (línea de base, sin límites)\n')
    w('| Endpoint | Queries | p50 SQLite (ms) | p95 SQLite (ms) | p50 Postgres (ms) | p95 Postgres (ms) |')
    w('|---|---:|---:|---:|---:|---:|')
    for k in KEY_ENDPOINTS:
        a = (inp['sqlite'] or {}).get('endpoints', {}).get(k, {})
        b = (inp['postgres'] or {}).get('endpoints', {}).get(k, {})
        q = a.get('queries') or b.get('queries')
        w(f"| `{k}` | {fmt(q)} | {fmt(a.get('p50'))} | {fmt(a.get('p95'))} | {fmt(b.get('p50'))} | {fmt(b.get('p95'))} |")

    w('\n### Latencia bajo los límites de cada servidor (ms, HTTP real contra gunicorn)\n')
    head = '| Endpoint | ' + ' | '.join(f'{p} p50 / p95 / p99' for p in PROFILES) + ' |'
    w(head)
    w('|---|' + '---:|' * len(PROFILES))
    for k in KEY_ENDPOINTS:
        cells = []
        for p in PROFILES:
            e = (srv[p] or {}).get('endpoints', {}).get(k)
            if not e:
                cells.append('—')
                continue
            bad = e['n'] - e.get('ok', e['n'])
            flag = f" ⚠ {bad}/{e['n']} fallas" if bad else ''
            cells.append(f"{fmt(e['p50'])} / {fmt(e['p95'])} / {fmt(e['p99'])}{flag}")
        w(f'| `{k}` | ' + ' | '.join(cells) + ' |')

    w('\n### CPU consumida por request (ms de CPU dentro del cgroup)\n')
    w('| Endpoint | ' + ' | '.join(PROFILES) + ' |')
    w('|---|' + '---:|' * len(PROFILES))
    for k in KEY_ENDPOINTS:
        w(f'| `{k}` | ' + ' | '.join(fmt(((srv[p] or {}).get('endpoints', {}).get(k) or {}).get('cpu_ms_mean')) for p in PROFILES) + ' |')

    w('\n### Memoria del contenedor (MB)\n')
    w('| Perfil | Límite | Inicial (ocioso) | Promedio | Pico (cgroup) | Pico RSS sumado | OOM kills | Arranque en frío | Login (PBKDF2) p50 |')
    w('|---|---|---:|---:|---:|---:|---:|---:|---:|')
    for p in PROFILES:
        s = srv[p]
        if not s:
            continue
        m = s['memory']
        w(f"| {s['label']} | {m['limit']} | {fmt(m['idle_after_boot']['mem_avg'])} | {fmt(m['overall']['mem_avg'])} | "
          f"{fmt(m['cgroup_peak_mb'])} | {fmt(m['overall']['rss_peak'])} | {m['oom_kill']} | "
          f"{fmt(s['cold_start_ms'] / 1000)} s | {fmt(s['login_ms']['p50'])} ms |")

    w('\n### Concurrencia: 2 a 5 cajeros sincronizando y vendiendo en el mismo segundo\n')
    w('| Perfil | Cajeros | Ventas enviadas | Confirmadas al cliente | Grabadas en la base | p95 (ms) | Errores HTTP | UUID compartido (filas) | Stock negativo |')
    w('|---|---:|---:|---:|---:|---:|---|---:|---:|')
    for p in PROFILES:
        s = srv[p]
        if not s:
            continue
        for n, c in s['concurrency'].items():
            errs = ', '.join(f'{k}: {v}' for k, v in c['errors'].items()) or '0'
            w(f"| {p} | {n} | {c['sales_sent']} | {c['success_rate']}% | {c.get('persisted_rate', '—')}% | {fmt(c['latency']['p95'])} | "
              f"{errs} | {c['shared_uuid_rows']} | {c['negative_stock_products']} |")

    w('\n### Registro del servidor\n')
    w('| Perfil | `database is locked` | WORKER TIMEOUT | Workers reiniciados | CPU total (s) | CPU estrangulada (s) |')
    w('|---|---:|---:|---:|---:|---:|')
    for p in PROFILES:
        s = srv[p]
        if not s:
            continue
        lg = s['server_log']
        w(f"| {p} | {lg['database_is_locked']} | {lg['worker_timeout']} | {max(0, lg['booting_worker'] - s['limits']['workers'])} | "
          f"{s['cpu']['total_seconds']} | {s['cpu']['throttled_seconds']} |")
    print('\n'.join(out))


if __name__ == '__main__':
    main(sys.argv[1])
