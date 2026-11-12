"""
SPEC-STRESS-24 §24.3-24.4: benchmark de Impulso Smart bajo los límites de 3 hostings gratuitos.

Dos modos:

  inprocess   Cliente de pruebas de Django en el mismo proceso, sin límites: cuenta las consultas
              SQL de cada endpoint crítico y su latencia "a CPU completa" (línea de base).

  server      Levanta gunicorn con la aplicación real dentro de un cgroup (systemd-run --scope)
              con la RAM y la cuota de CPU del perfil, y lo ataca por HTTP: arranque en frío,
              latencias p50/p95/p99 por endpoint, CPU consumida, RSS/memoria del contenedor
              (inicial, promedio, pico), OOM, timeouts de 30 s y concurrencia de 2 a 5 cajeros.

La base de datos es siempre una copia efímera del dataset generado (nunca db.sqlite3).

Uso:
  python stress/benchmark.py inprocess --out a.json            (con STRESS_DB_PATH o STRESS_DATABASE_URL)
  python stress/benchmark.py server --profile render --out b.json
"""
import argparse
import http.cookiejar
import json
import os
import re
import signal
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'stress.settings_stress')

# Auditoría 12-11 §11: la misma que se usó en generate_dataset.py, por entorno (nunca fija en el repo)
PASSWORD = os.getenv('STRESS_PASSWORD', '')
REQUEST_TIMEOUT = 30.0  # Render corta el request a los 30 s (y gunicorn mata el worker a los 30 s)

PROFILES = {
    # Render Free Web Service + Neon/Supabase Free (Postgres administrado, ~0.25 vCPU)
    'render': {'label': 'Render Free + Neon/Supabase Postgres', 'memory': '512M', 'cpu': '10%',
               'workers': 1, 'db': 'postgres', 'rtt_ms': 2},
    # Koyeb Free Nano / Fly.io: disco efímero -> SQLite local; 2 workers sync de gunicorn
    'koyeb': {'label': 'Koyeb Nano / Fly.io (SQLite en disco efímero)', 'memory': '512M', 'cpu': '10%',
              'workers': 2, 'db': 'sqlite', 'rtt_ms': 0},
    # PythonAnywhere Free (1 worker web) / Oracle Cloud Micro (1 GB, 1/8 OCPU)
    'pythonanywhere': {'label': 'PythonAnywhere Free / Oracle Micro (1 GB, SQLite)', 'memory': '1G', 'cpu': '12%',
                       'workers': 1, 'db': 'sqlite', 'rtt_ms': 0},
}


def pct(values, p):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 1)


def summarize(ms):
    return {'n': len(ms), 'p50': pct(ms, 50), 'p95': pct(ms, 95), 'p99': pct(ms, 99),
            'max': round(max(ms), 1) if ms else None, 'mean': round(statistics.mean(ms), 1) if ms else None}


# ------------------------------------------------------------------------------------------
# Datos de prueba comunes (leídos con el ORM antes de levantar el servidor)
# ------------------------------------------------------------------------------------------

def load_fixtures():
    import django
    django.setup()
    from django.db import connections

    from core.models import ConfiguracionSistema
    from finance.models import PaymentMethod
    from products.models import Product

    hot = list(Product.objects.filter(active=True, unit='unidad').order_by('-stock').values_list('id', flat=True)[:3])
    kg = list(Product.objects.filter(active=True, unit='kg', plu__isnull=False).values_list('id', 'plu')[:5])
    varied = list(Product.objects.filter(active=True).order_by('id').values_list('id', 'unit')[:400])
    methods = dict(PaymentMethod.objects.values_list('name', 'id'))
    config = ConfiguracionSistema.get_config()
    digits = config.balanza_digitos_plu
    plu = kg[0][1]
    first12 = '20' + str(plu).zfill(digits) + str(750).zfill(10 - digits)
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(first12))
    label = first12 + str((10 - total % 10) % 10)
    connections.close_all()
    return {'hot': hot, 'kg': [k for k, _ in kg], 'varied': varied, 'methods': methods, 'scale_label': label}


def cart(fx, rng_i, hot=False, lines=3):
    items = []
    if hot:
        for pid in fx['hot']:
            items.append({'id': pid, 'qty': '1'})
    else:
        for j in range(lines):
            pid, unit = fx['varied'][(rng_i * 7 + j * 13) % len(fx['varied'])]
            q = '0.735' if unit in ('kg', 'litro', 'lt', 'm') else '1'
            items.append({'id': pid, 'qty': q, 'weight': q if unit in ('kg', 'litro', 'lt') else None})
    items.append({'id': fx['kg'][rng_i % len(fx['kg'])], 'qty': '0.480', 'weight': '0.480'})
    return items


def sync_batch(fx, n, seed, hot=False):
    return {'sales': [{
        'client_uuid': str(uuid.uuid4()), 'items': cart(fx, seed + i, hot=hot),
        'payment_method_id': fx['methods']['Efectivo'],
    } for i in range(n)]}


# ------------------------------------------------------------------------------------------
# Modo inprocess: consultas SQL y latencia sin límites
# ------------------------------------------------------------------------------------------

def endpoint_plan(fx, today):
    prev_month = (today.replace(day=1) - __import__('datetime').timedelta(days=1))
    return [
        # (clave, rol, método, url, cuerpo, repeticiones)
        ('GET /pos/', 'cashier', 'GET', '/pos/', None, 6),
        ('GET /pos/api/catalog/', 'cashier', 'GET', '/pos/api/catalog/', None, 6),
        ('GET /products/api/barcode/ (balanza)', 'cashier', 'GET', f"/products/api/barcode/?code={fx['scale_label']}", None, 8),
        ('POST /pos/ (venta 4 ítems)', 'cashier', 'POS', '/pos/', None, 8),
        ('POST /api/sales/sync/ x1', 'cashier', 'SYNC', 1, None, 6),
        ('POST /api/sales/sync/ x50', 'cashier', 'SYNC', 50, None, 3),
        ('POST /api/sales/sync/ x100', 'cashier', 'SYNC', 100, None, 2),
        ('GET /finance/close/ (arqueo ciego)', 'cashier', 'GET', '/finance/close/', None, 5),
        ('GET /finance/ (caja chica)', 'manager', 'GET', '/finance/', None, 4),
        ('GET /finance/treasury/', 'admin', 'GET', '/finance/treasury/', None, 5),
        ('GET / (dashboard)', 'admin', 'GET', '/', None, 4),
        ('GET /products/bi/?period=month', 'admin', 'GET', '/products/bi/?period=month', None, 4),
        ('GET /products/bi/?period=all', 'admin', 'GET', '/products/bi/?period=all', None, 3),
        ('GET /finance/profit/', 'admin', 'GET', '/finance/profit/', None, 3),
        ('GET /finance/fiscal-reports/ (mes actual)', 'manager', 'GET', '/finance/fiscal-reports/', None, 4),
        ('GET /finance/fiscal-reports/ (export xlsx)', 'manager', 'GET',
         f'/finance/fiscal-reports/?month={prev_month.month}&year={prev_month.year}&export=1', None, 2),
        ('GET /products/ (listado)', 'manager', 'GET', '/products/', None, 4),
        ('GET /pos/history/', 'manager', 'GET', '/pos/history/', None, 4),
    ]


def vm_status():
    out = {}
    for line in Path('/proc/self/status').read_text().splitlines():
        if line.startswith(('VmRSS', 'VmHWM')):
            k, v = line.split(':')
            out[k] = int(v.split()[0]) / 1024
    return out


def run_inprocess(args):
    fx = load_fixtures()
    from django.contrib.auth.models import User
    from django.db import connection, reset_queries
    from django.test import Client
    from django.test.utils import CaptureQueriesContext
    from django.utils import timezone

    users = {'cashier': 'stress_cashier1', 'manager': 'stress_manager1', 'admin': 'stress_admin1'}
    clients = {}
    for role, username in users.items():
        c = Client()
        c.force_login(User.objects.get(username=username))
        clients[role] = c
    rss0 = vm_status()
    clients['cashier'].post('/finance/open/', {'amount': '30000'})

    results = {}
    seed = 1000
    for key, role, method, url, _, reps in endpoint_plan(fx, timezone.localdate()):
        c = clients[role]
        times, queries, statuses = [], [], []
        for r in range(reps):
            seed += 200
            with CaptureQueriesContext(connection) as ctx:
                t0 = time.perf_counter()
                if method == 'GET':
                    resp = c.get(url)
                    if hasattr(resp, 'streaming_content'):
                        b''.join(resp.streaming_content)
                elif method == 'POS':
                    resp = c.post(url, {'cart_data': json.dumps(cart(fx, seed, lines=3)),
                                        'payment_method': fx['methods']['Efectivo'],
                                        'client_uuid': str(uuid.uuid4())}, HTTP_X_POS_AJAX='1')
                else:
                    resp = c.post('/api/sales/sync/', data=json.dumps(sync_batch(fx, url, seed)),
                                  content_type='application/json')
                times.append((time.perf_counter() - t0) * 1000)
            queries.append(len(ctx.captured_queries))
            statuses.append(resp.status_code)
            reset_queries()
        results[key] = {**summarize(times), 'queries': max(queries), 'queries_min': min(queries),
                        'status': sorted(set(statuses)), 'rss_mb_after': round(vm_status()['VmRSS'], 1)}
        print(f"{key:48s} p50 {results[key]['p50']:>9} ms  queries {results[key]['queries']:>5}", flush=True)

    # Cierre real (POST) medido una vez: termina el turno abierto
    with CaptureQueriesContext(connection) as ctx:
        t0 = time.perf_counter()
        resp = clients['cashier'].post('/finance/close/', {'declared_cash': '50000', 'declared_digital': '0',
                                                         'next_shift_float': '30000'})
        ms = (time.perf_counter() - t0) * 1000
    results['POST /finance/close/ (cierre ciego)'] = {**summarize([ms]), 'queries': len(ctx.captured_queries),
                                                       'status': [resp.status_code]}
    rss1 = vm_status()
    out = {'mode': 'inprocess', 'engine': connection.vendor, 'endpoints': results,
           'rss_mb': {'inicio': round(rss0['VmRSS'], 1), 'fin': round(rss1['VmRSS'], 1), 'pico': round(rss1['VmHWM'], 1)}}
    Path(args.out).write_text(json.dumps(out, indent=2, ensure_ascii=False))


# ------------------------------------------------------------------------------------------
# Modo server: gunicorn en un cgroup con los límites del perfil
# ------------------------------------------------------------------------------------------

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class HttpUser:
    def __init__(self, base, username):
        self.base = base
        self.username = username
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj), NoRedirect)

    def csrf(self):
        for c in self.cj:
            if c.name == 'csrftoken':
                return c.value
        return ''

    def call(self, method, path, form=None, json_body=None, ajax=False, timeout=REQUEST_TIMEOUT):
        headers = {'Referer': self.base + '/', 'X-CSRFToken': self.csrf()}
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode()
            headers['Content-Type'] = 'application/json'
        elif form is not None:
            form = dict(form, csrfmiddlewaretoken=self.csrf())
            data = urllib.parse.urlencode(form).encode()
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        if ajax:
            headers['X-POS-Ajax'] = '1'
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        t0 = time.perf_counter()
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                body = resp.read()
                status, location = resp.status, resp.headers.get('Location', '')
        except urllib.error.HTTPError as e:
            body = e.read()
            status, location = e.code, e.headers.get('Location', '')
        except (TimeoutError, OSError) as e:
            ms = (time.perf_counter() - t0) * 1000
            kind = 'timeout' if 'timed out' in str(e) or isinstance(e, TimeoutError) else 'conexión cortada'
            return {'status': kind, 'ms': ms, 'body': b'', 'location': ''}
        return {'status': status, 'ms': (time.perf_counter() - t0) * 1000, 'body': body, 'location': location}

    def login(self):
        self.call('GET', '/login/', timeout=120)
        r = self.call('POST', '/login/', form={'username': self.username, 'password': PASSWORD}, timeout=120)
        if r['status'] != 302:
            raise RuntimeError(f'Login falló para {self.username}: {r["status"]}')
        return r['ms']


class CgroupSampler(threading.Thread):
    def __init__(self, cg):
        super().__init__(daemon=True)
        self.cg = Path(cg)
        self.samples = []  # (t, memory.current MB, suma RSS MB)
        self.stop_flag = False
        self.lock = threading.Lock()

    def read(self, name):
        try:
            return (self.cg / name).read_text()
        except OSError:
            return ''

    def rss_sum(self):
        total = 0
        for pid in self.read('cgroup.procs').split():
            try:
                for line in Path(f'/proc/{pid}/status').read_text().splitlines():
                    if line.startswith('VmRSS'):
                        total += int(line.split()[1])
            except OSError:
                pass
        return total / 1024

    def cpu_usec(self):
        stat = dict(line.split() for line in self.read('cpu.stat').splitlines() if line)
        return int(stat.get('usage_usec', 0)), int(stat.get('throttled_usec', 0))

    def run(self):
        while not self.stop_flag:
            cur = self.read('memory.current')
            if cur:
                with self.lock:
                    self.samples.append((time.time(), int(cur) / 1048576, self.rss_sum()))
            time.sleep(0.2)

    def window(self, t0, t1):
        with self.lock:
            rows = [s for s in self.samples if t0 <= s[0] <= t1]
        if not rows:
            return None
        return {'mem_avg': round(statistics.mean(r[1] for r in rows), 1), 'mem_peak': round(max(r[1] for r in rows), 1),
                'rss_avg': round(statistics.mean(r[2] for r in rows), 1), 'rss_peak': round(max(r[2] for r in rows), 1)}


def prepare_database(profile, scratch):
    """Copia efímera del dataset para esta corrida."""
    env = {}
    if profile['db'] == 'postgres':
        run_db = 'impulso_run'
        psql = ['docker', 'exec', 'impulso-stress-pg', 'psql', '-U', 'stress', '-d', 'postgres', '-q', '-c']
        subprocess.run(psql + [f'DROP DATABASE IF EXISTS {run_db} WITH (FORCE)'], check=True)
        subprocess.run(psql + [f'CREATE DATABASE {run_db} TEMPLATE impulso_master'], check=True)
        # Neon Free: 0.25 vCPU de cómputo
        subprocess.run(['docker', 'update', '--cpus', '0.25', 'impulso-stress-pg'], check=True, capture_output=True)
        env['STRESS_DATABASE_URL'] = f'postgres://stress:stress@127.0.0.1:55432/{run_db}'
    else:
        src = Path(os.environ['STRESS_MASTER_SQLITE'])
        dst = Path(scratch) / 'run.sqlite3'
        for suffix in ('', '-wal', '-shm', '-journal'):
            Path(str(dst) + suffix).unlink(missing_ok=True)
        dst.write_bytes(src.read_bytes())
        env['STRESS_DB_PATH'] = str(dst)
    return env


def run_server(args):
    profile = PROFILES[args.profile]
    scratch = Path(args.scratch)
    db_env = prepare_database(profile, scratch)
    os.environ.update(db_env)
    os.environ.pop('STRESS_DATABASE_URL', None) if profile['db'] == 'sqlite' else None
    fx = load_fixtures()

    port = 8700 + list(PROFILES).index(args.profile)
    base = f'http://127.0.0.1:{port}'
    unit = f'impulso-stress-{args.profile}-{int(time.time())}'
    log_path = scratch / f'gunicorn_{args.profile}.log'
    env = dict(os.environ, **db_env, STRESS_DB_RTT_MS=str(profile['rtt_ms']),
               DJANGO_SETTINGS_MODULE='stress.settings_stress', PYTHONUNBUFFERED='1')
    cmd = ['systemd-run', '--user', '--scope', '--quiet', f'--unit={unit}',
           '-p', f"MemoryMax={profile['memory']}", '-p', 'MemorySwapMax=0', '-p', f"CPUQuota={profile['cpu']}",
           str(ROOT / '.venv/bin/gunicorn'), 'stress.wsgi_stress:application',
           '--chdir', str(ROOT), '-b', f'127.0.0.1:{port}', '--workers', str(profile['workers']),
           '--timeout', '30', '--graceful-timeout', '5']
    log = open(log_path, 'w')
    t_launch = time.time()
    proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT))

    cg = None
    for _ in range(100):
        try:
            rel = Path(f'/proc/{proc.pid}/cgroup').read_text().strip().split('::', 1)[1]
            if unit in rel:
                cg = '/sys/fs/cgroup' + rel
                break
        except (OSError, IndexError):
            pass
        time.sleep(0.05)
    sampler = CgroupSampler(cg)
    sampler.start()

    # Arranque en frío (Render "despierta" el servicio tras 15 min de inactividad)
    cold_ms = None
    probe = HttpUser(base, 'probe')
    while time.time() - t_launch < 180:
        r = probe.call('GET', '/login/', timeout=5)
        if r['status'] == 200:
            cold_ms = (time.time() - t_launch) * 1000
            break
        time.sleep(0.2)
    mem_idle = sampler.window(time.time() - 1.5, time.time())

    out = {'mode': 'server', 'profile': args.profile, 'label': profile['label'], 'limits': profile,
           'cold_start_ms': round(cold_ms or -1), 'endpoints': {}, 'concurrency': {}}
    try:
        users = {'cashier': HttpUser(base, 'stress_cashier1'), 'manager': HttpUser(base, 'stress_manager1'),
                 'admin': HttpUser(base, 'stress_admin1')}
        login_ms = [u.login() for u in users.values()]
        out['login_ms'] = summarize(login_ms)
        r = users['cashier'].call('POST', '/finance/open/', form={'amount': '30000'})
        out['open_status'] = r['status']

        cpu0, _ = sampler.cpu_usec()
        seed = 50000
        t_seq0 = time.time()
        from datetime import date
        for key, role, method, url, _, reps in endpoint_plan(fx, date.today()):
            u = users[role]
            times, statuses, cpu_ms = [], [], []
            reps = max(1, reps // 2) if args.quick else reps
            for _ in range(reps):
                seed += 200
                c0, _ = sampler.cpu_usec()
                if method == 'GET':
                    r = u.call('GET', url)
                elif method == 'POS':
                    r = u.call('POST', '/pos/', ajax=True, form={
                        'cart_data': json.dumps(cart(fx, seed, lines=3)), 'payment_method': fx['methods']['Efectivo'],
                        'client_uuid': str(uuid.uuid4())})
                else:
                    r = u.call('POST', '/api/sales/sync/', json_body=sync_batch(fx, url, seed))
                c1, _ = sampler.cpu_usec()
                times.append(r['ms'])
                statuses.append(r['status'])
                cpu_ms.append((c1 - c0) / 1000)
                if r['status'] in ('timeout', 'conexión cortada'):
                    time.sleep(2)  # gunicorn reinicia el worker que mató
            ok = [t for t, s in zip(times, statuses) if s in (200, 302)]
            out['endpoints'][key] = {
                **summarize(times), 'ok': len(ok), 'status': [str(s) for s in statuses],
                'cpu_ms_mean': round(statistics.mean(cpu_ms), 1),
                'over_30s': sum(1 for t in times if t >= 30000),
            }
            print(f"[{args.profile}] {key:48s} p50 {out['endpoints'][key]['p50']:>9} ms  "
                  f"cpu {out['endpoints'][key]['cpu_ms_mean']:>8} ms  status {sorted(set(map(str, statuses)))}", flush=True)
        t_seq1 = time.time()
        cpu1, _ = sampler.cpu_usec()
        out['sequential_window'] = {'seconds': round(t_seq1 - t_seq0, 1), 'cpu_seconds': round((cpu1 - cpu0) / 1e6, 1),
                                    **(sampler.window(t_seq0, t_seq1) or {})}

        # Cierre ciego real por HTTP (termina el turno) y reapertura para la concurrencia
        r = users['cashier'].call('POST', '/finance/close/', form={'declared_cash': '50000', 'declared_digital': '0',
                                                                   'next_shift_float': '30000'})
        out['endpoints']['POST /finance/close/ (cierre ciego)'] = {
            **summarize([r['ms']]), 'ok': int(r['status'] == 302 and not r['location'].endswith('/finance/close/')),
            'status': [str(r['status'])], 'over_30s': int(r['ms'] >= 30000)}
        users['cashier'].call('POST', '/finance/open/', form={'amount': '30000'})

        cashiers = [HttpUser(base, f'stress_cashier{i}') for i in range(1, 6)]
        for c in cashiers:
            c.login()
        for n in (2, 3, 4, 5):
            out['concurrency'][str(n)] = concurrency_round(cashiers[:n], fx, sampler, n, args.quick)
            c = out['concurrency'][str(n)]
            print(f"[{args.profile}] concurrencia {n}: éxito {c['success_rate']}%  p95 {c['latency']['p95']} ms  "
                  f"errores {c['errors']}", flush=True)
    finally:
        time.sleep(1)
        peak = sampler.read('memory.peak').strip()
        events = dict(line.split() for line in sampler.read('memory.events').splitlines() if line)
        cpu_total, throttled = sampler.cpu_usec()
        sampler.stop_flag = True
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()

    all_window = sampler.window(t_launch, time.time()) or {}
    log_text = log_path.read_text(errors='replace')
    out['memory'] = {
        'idle_after_boot': mem_idle, 'overall': all_window,
        'cgroup_peak_mb': round(int(peak) / 1048576, 1) if peak.isdigit() else None,
        'limit': profile['memory'], 'oom_kill': int(events.get('oom_kill', 0)),
    }
    out['cpu'] = {'total_seconds': round(cpu_total / 1e6, 1), 'throttled_seconds': round(throttled / 1e6, 1)}
    out['server_log'] = {
        'database_is_locked': len(re.findall(r'database is locked', log_text)),
        'worker_timeout': len(re.findall(r'WORKER TIMEOUT', log_text)),
        'worker_killed': len(re.findall(r'was sent SIGKILL|Perhaps out of memory', log_text)),
        'booting_worker': len(re.findall(r'Booting worker', log_text)),
        'tracebacks': len(re.findall(r'Traceback', log_text)),
    }
    Path(args.out).write_text(json.dumps(out, indent=2, ensure_ascii=False))
    print(json.dumps({k: out[k] for k in ('cold_start_ms', 'memory', 'cpu', 'server_log')}, indent=2))


def db_counts(shared_uuid):
    from django.db import connections

    from products.models import Product
    from sales.models import Sale
    out = {'sales': Sale.objects.count(), 'shared_uuid': Sale.objects.filter(client_uuid=shared_uuid).count(),
           'negative_stock': Product.objects.filter(stock__lt=0).count()}
    connections.close_all()
    return out


def concurrency_round(cashiers, fx, sampler, n, quick):
    """
    n cajeros disparan en el mismo instante: un lote offline de 50 ventas que comparten los mismos
    3 productos (colisión de filas) + 5 ventas online, y dos de ellos reenvían el mismo client_uuid.
    """
    barrier = threading.Barrier(n)
    results = [None] * n
    shared_uuid = str(uuid.uuid4())
    batch_size = 25 if quick else 50

    def worker(i, user):
        rows = []
        payload = sync_batch(fx, batch_size, 90000 + i * 1000, hot=True)
        if i < 2:
            payload['sales'][0]['client_uuid'] = shared_uuid  # carrera por el mismo UUID
        barrier.wait()
        r = user.call('POST', '/api/sales/sync/', json_body=payload)
        sale_status = []
        if r['status'] == 200:
            try:
                sale_status = [s['status'] for s in json.loads(r['body'])['results']]
            except ValueError:
                pass
        rows.append(('sync', r['status'], r['ms'], sale_status, len(payload['sales'])))
        for k in range(5):
            r = user.call('POST', '/pos/', ajax=True, form={
                'cart_data': json.dumps(cart(fx, 70000 + i * 100 + k, hot=True)),
                'payment_method': fx['methods']['Efectivo'], 'client_uuid': str(uuid.uuid4())})
            rows.append(('pos', r['status'], r['ms'], [], 1))
        results[i] = rows

    db_before = db_counts(shared_uuid)
    t0 = time.time()
    cpu0, thr0 = sampler.cpu_usec()
    threads = [threading.Thread(target=worker, args=(i, u)) for i, u in enumerate(cashiers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    t1 = time.time()
    cpu1, thr1 = sampler.cpu_usec()

    sales_expected = sales_created = sales_error = sales_dup = 0
    http_errors = {}
    latencies = []
    for rows in results:
        for kind, status, ms, sale_status, count in rows:
            latencies.append(ms)
            sales_expected += count
            if kind == 'sync' and status == 200:
                sales_created += sale_status.count('created')
                sales_dup += sale_status.count('duplicate')
                sales_error += sale_status.count('error')
            elif kind == 'pos' and status == 200:
                sales_created += 1
            else:
                http_errors[str(status)] = http_errors.get(str(status), 0) + 1
    db_after = db_counts(shared_uuid)
    return {
        'cashiers': n, 'wall_seconds': round(t1 - t0, 1), 'cpu_seconds': round((cpu1 - cpu0) / 1e6, 1),
        'throttled_seconds': round((thr1 - thr0) / 1e6, 1),
        'sales_sent': sales_expected, 'sales_created': sales_created, 'duplicates_detected': sales_dup,
        'sale_errors_in_batch': sales_error, 'errors': http_errors,
        'success_rate': round((sales_created + sales_dup) * 100 / max(sales_expected, 1), 1),
        # Integridad: lo que el servidor dijo crear es lo que quedó en la base, y el UUID compartido una sola vez
        'db_sales_delta': db_after['sales'] - db_before['sales'],
        'db_matches_responses': db_after['sales'] - db_before['sales'] == sales_created,
        # Ventas que quedaron grabadas aunque el cliente no recibió respuesta (timeout): se reenvían por UUID
        'persisted_rate': round((db_after['sales'] - db_before['sales']) * 100 / max(sales_expected - 1, 1), 1),
        'shared_uuid_rows': db_after['shared_uuid'],
        'negative_stock_products': db_after['negative_stock'],
        'latency': summarize(latencies), 'memory': sampler.window(t0, t1),
    }


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='mode', required=True)
    p1 = sub.add_parser('inprocess')
    p1.add_argument('--out', required=True)
    p2 = sub.add_parser('server')
    p2.add_argument('--profile', choices=PROFILES, required=True)
    p2.add_argument('--out', required=True)
    p2.add_argument('--scratch', required=True)
    p2.add_argument('--quick', action='store_true')
    args = parser.parse_args()
    if not PASSWORD:
        parser.error("Definí STRESS_PASSWORD en el entorno (la que se usó al generar el dataset).")
    run_inprocess(args) if args.mode == 'inprocess' else run_server(args)


if __name__ == '__main__':
    main()
