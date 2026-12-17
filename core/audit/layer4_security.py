"""
SPEC-AUDIT-26 Capa 4: matriz de acceso por rol (fuzzing de rutas) y cambios protegidos.
Se recorre cada URL registrada con GET como Anónimo, Cajero, Encargado y Administrador.
"""
import re
from decimal import Decimal as D

from django.urls import URLPattern, URLResolver, get_resolver

from .findings import BAJO, CRITICO, MEDIO
from .sandbox import client_for, isolated, refresh
from .utils import line_of

LAYER = 4
ROLES = ('Anónimo', 'Cajero', 'Encargado', 'Administrador')

# SPEC-38 §6.3: /health/ es público a propósito (monitor externo) y no muestra datos
PUBLIC = {'login', 'logout', 'cuenta_expirada', 'service_worker_root', 'web_manifest', 'sales:service_worker', 'health', None}
# Rutas que un Cajero nunca debe ver (SPEC-SEC-23, SPEC-FIN-22, SPEC-FIN-06)
CASHIER_FORBIDDEN = {
    'finance:treasury_dashboard', 'finance:treasury_movement_create', 'finance:treasury_supplier_payment',
    'finance:profit_report', 'finance:fiscal_reports', 'finance:cash_dashboard', 'finance:export_cash_report',
    'finance:cash_session_report', 'finance:whatsapp_report', 'finance:add_expense', 'finance:treasury_relief',
    'products:bi_dashboard', 'products:admin_tools', 'products:download_backup', 'products:supplier_ranking',
    'products:product_delete', 'products:category_delete', 'sales:sale_return', 'sales:sale_cancel',
    'sales:export_consolidated_report', 'customers:customer_delete', 'suppliers:supplier_delete',
    'suppliers:supplier_account', 'suppliers:supplier_payment',
}
# Solo Administrador (el Encargado tampoco)
ADMIN_ONLY = {
    'finance:treasury_dashboard', 'finance:treasury_movement_create', 'finance:treasury_supplier_payment',
    'finance:profit_report', 'products:bi_dashboard', 'products:admin_tools', 'products:download_backup',
}
SKIP_PREFIXES = ('admin/', 'media/')


def _walk(resolver, prefix='', namespace=None):
    for p in resolver.url_patterns:
        if isinstance(p, URLResolver):
            ns = p.namespace or namespace
            yield from _walk(p, prefix + str(p.pattern), ns)
        elif isinstance(p, URLPattern):
            name = f"{namespace}:{p.name}" if namespace and p.name else p.name
            yield prefix + str(p.pattern), name, p


def _routes(fx):
    routes, seen = [], set()
    for pattern, name, _ in _walk(get_resolver()):
        if pattern.startswith(SKIP_PREFIXES) or '(?P' in pattern or pattern.startswith('^'):
            continue
        path = '/' + re.sub(r'<int:\w+>', lambda m: str(fx.pk_for(name or '')), pattern)
        if '<' in path or path in seen:
            continue
        seen.add(path)
        routes.append((name or path, path))
    return routes


def _status(client, path):
    try:
        response = client.get(path)
    except Exception as e:  # raise_request_exception: el 500 trae su excepción
        return '500', f"{type(e).__name__}: {e}"
    code = response.status_code
    if code in (301, 302):
        target = response.get('Location', '')
        if 'login' in target:
            return '302→login', ''
        if target.rstrip('/') in ('', '/'):
            return '302→inicio', ''
        return f"302→{target[:30]}", ''
    return str(code), ''


def run(report, fx):
    check_middleware_rules(report)
    matrix_access(report, fx)
    protected_writes(report, fx)


def check_middleware_rules(report):
    """Reglas de RoleAccessMiddleware que nombran rutas inexistentes no protegen nada."""
    from .utils import base_dir, read

    names = {name for _, name, _ in _walk(get_resolver()) if name}
    path = 'core/middleware.py'
    text = read(base_dir() / path)
    dead = []
    for m in re.finditer(r"'([a-z_]+:[a-z_]+)'", text):
        if m.group(1) not in names:
            dead.append((m.group(1), text.count('\n', 0, m.start()) + 1))
    report.check(LAYER, 'Reglas de RoleAccessMiddleware contra las rutas existentes', len(names))
    grouped = {}
    for name, line in dead:
        grouped.setdefault(name, []).append(line)
    for name, lines in grouped.items():
        line = lines[0]
        report.add(LAYER, MEDIO, 'L4-REGLA-MUERTA', f"RoleAccessMiddleware restringe '{name}', que no existe",
                   detail=f"Aparece en las líneas {', '.join(map(str, lines))}. La regla nunca se aplica: la ruta real queda protegida solo por el decorador de la vista.",
                   file=path, line=line,
                   fix="Usar el nombre real de la ruta (p. ej. 'products:bi_dashboard') o quitar la regla.")


def matrix_access(report, fx):
    clients = {'Anónimo': client_for(None), **{role: client_for(user) for role, user in fx.roles.items()}}
    rows = []
    errors = []
    routes = _routes(fx)
    for name, path in routes:
        row = {'name': name, 'path': path}
        for role in ROLES:
            # Cada GET en su propia transacción revertida: un GET con efectos no contamina al siguiente
            with isolated():
                status, error = _status(clients[role], path)
            row[role] = status
            if status == '500':
                errors.append((name, path, role, error))
        rows.append(row)
    report.extras['access_matrix'] = {'roles': list(ROLES), 'rows': rows}
    report.check(LAYER, 'Matriz de acceso (rutas × 4 perfiles)', len(routes) * len(ROLES))

    for name, path, role, error in errors:
        report.add(LAYER, CRITICO, 'L4-500', f'Error 500 en {path} ({role})',
                   detail=error[:300], file=_view_file(name),
                   reproduce=f"GET {path} logueado como {role}.",
                   fix='Ninguna ruta debe responder 500: validar la entrada y devolver 400/404 o redirigir.')
    for row in rows:
        name, path = row['name'], row['path']
        if row['Anónimo'] == '200' and name not in PUBLIC:
            report.add(LAYER, CRITICO, 'L4-ANONIMO', f'{path} responde 200 sin iniciar sesión',
                       detail=f"Ruta {name}.", file=_view_file(name), reproduce=f"curl -i {path} (sin cookie de sesión).",
                       fix='Agregar @login_required.')
        if name in CASHIER_FORBIDDEN and row['Cajero'] == '200':
            report.add(LAYER, CRITICO, 'L4-FUGA-CAJERO', f'Un Cajero accede a {path}',
                       detail=f"Ruta {name} devuelve 200 OK al rol Cajero.", file=_view_file(name),
                       reproduce=f"Iniciar sesión como cajero y abrir {path}.",
                       fix='Proteger la vista con @manager_required/@admin_required o agregarla a RoleAccessMiddleware.')
        if name in ADMIN_ONLY and row['Encargado'] == '200':
            report.add(LAYER, CRITICO, 'L4-FUGA-ENCARGADO', f'Un Encargado accede a {path} (solo Administrador)',
                       detail=f"Ruta {name}.", file=_view_file(name),
                       fix='Usar @admin_required.')
        if name.startswith('users:') and row['Encargado'] == '200':
            report.add(LAYER, CRITICO, 'L4-FUGA-USUARIOS', f'Un Encargado accede a la Gestión de Usuarios ({path})',
                       file='core/middleware.py', fix='SPEC-SEC-23: /users/ solo para Administradores.')

    # El Administrador (dueño) debería poder abrir todo lo que ve un Encargado
    blocked_admin = [r['path'] for r in rows if r['Administrador'].startswith('302→') and r['Encargado'] == '200']
    if blocked_admin:
        report.add(LAYER, MEDIO, 'L4-ADMIN-BLOQUEADO', 'El Administrador es redirigido en pantallas que el Encargado sí ve',
                   detail=', '.join(blocked_admin[:15]), file='core/middleware.py',
                   fix='Revisar el orden de las reglas de rol.')
    # staff_member_required manda al login del admin de Django a los Encargados (no son is_staff)
    staff_only = [r['path'] for r in rows if r['Encargado'] == '302→login' and r['Administrador'] == '302→login']
    if staff_only:
        report.add(LAYER, MEDIO, 'L4-STAFF-ONLY', 'Pantallas que solo abre el superusuario (Encargado y Administrador van al login del admin)',
                   detail=(f"{len(staff_only)} rutas: {', '.join(staff_only[:12])}{' …' if len(staff_only) > 12 else ''}. "
                           'Usan @staff_member_required y el rol de Gestión de Usuarios no marca is_staff: el dueño y el encargado '
                           'ven la pantalla de login del panel de Django.'),
                   file='products/views.py', line=line_of('products/views.py', '@staff_member_required'),
                   reproduce='Crear un usuario Encargado desde Gestión de Usuarios y abrir Productos → Categorías.',
                   fix='Reemplazar @staff_member_required por @manager_required o @admin_required según la pantalla.')
    # Rutas de gestión que un Cajero sí abre (para revisión humana)
    # El kardex (solo lectura) queda abierto al Cajero por decisión del dueño (SPEC-27, 05-11)
    sensitive_words = ('import', 'stock_adjust', 'stock_loss', 'purchase', 'export', 'order_assistant')
    cashier_ops = [r['path'] for r in rows if r['Cajero'] == '200' and (r['name'] or '').startswith('products:')
                   and any(w in r['name'] for w in sensitive_words)]
    if cashier_ops:
        report.add(LAYER, BAJO, 'L4-CAJERO-GESTION', 'Pantallas de gestión de inventario abiertas al Cajero',
                   detail=', '.join(cashier_ops) + '. No es una fuga de dinero, pero conviene confirmar que el cajero deba importar, ajustar stock o exportar.',
                   file='products/views.py', fix='Decidir por pantalla y proteger con @manager_required si corresponde.')


def _view_file(name):
    if name and ':' in name:
        return f"{name.split(':')[0]}/views.py"
    return 'core/views.py'


def protected_writes(report, fx):
    """POST que solo el dueño puede hacer, intentados por Cajero y Encargado (con el Administrador como control)."""
    from django.contrib.auth.models import User

    from finance.models import CashExpense, TreasuryMovement
    from products.forms import ProductForm
    from products.models import Product

    def product_post(product, price):
        data = {}
        for field in ProductForm.Meta.fields:
            value = getattr(product, field + '_id' if field in ('category', 'supplier') else field)
            data[field] = '' if value is None else str(value)
        data['price'] = str(price)
        return data

    results = {}
    for role, user in (('Cajero', fx.cashier), ('Encargado', fx.manager), ('Administrador', fx.admin)):
        client = client_for(user)
        with isolated():
            p = fx.unit_product
            try:
                client.post(f'/products/{p.id}/edit/', product_post(refresh(p), D('1.00')))
            except Exception as e:
                results[(role, 'precio')] = f'500 {e}'
            else:
                results[(role, 'precio')] = refresh(p).price == D('1.00')
        with isolated():
            before = TreasuryMovement.objects.count()
            try:
                client.post('/finance/treasury/movement/', {'category': 'CAPITAL_IN', 'channel': 'CASH', 'amount': '1', 'description': 'x'})
            except Exception as e:
                results[(role, 'tesoreria')] = f'500 {e}'
            else:
                results[(role, 'tesoreria')] = TreasuryMovement.objects.count() > before
        with isolated():
            try:
                client.post('/users/create/', {'username': 'audit_nuevo', 'role': 'Administradores', 'is_active': 'on',
                                               'password': 'Xk29!pqLm0-Audit'})
            except Exception as e:
                results[(role, 'usuarios')] = f'500 {e}'
            else:
                results[(role, 'usuarios')] = User.objects.filter(username='audit_nuevo').exists()
        with isolated():
            before = CashExpense.objects.count()
            try:
                client.post('/finance/expense/', {'amount': '10', 'description': 'Gasto auditoría'})
            except Exception as e:
                results[(role, 'gasto')] = f'500 {e}'
            else:
                results[(role, 'gasto')] = CashExpense.objects.count() > before

    allowed = {'precio': {'Administrador'}, 'tesoreria': {'Administrador'}, 'usuarios': {'Administrador'},
               'gasto': {'Encargado', 'Administrador'}}
    labels = {'precio': 'cambiar el precio de venta de un producto', 'tesoreria': 'cargar un aporte de capital en Caja Grande',
              'usuarios': 'crear un usuario Administrador', 'gasto': 'cargar un gasto de caja'}
    files = {'precio': 'products/signals.py', 'tesoreria': 'finance/views.py', 'usuarios': 'users/views.py', 'gasto': 'finance/views.py'}
    report.check(LAYER, 'Escrituras protegidas por rol (precio, Caja Grande, usuarios, gastos)', len(results))
    for (role, action), done in results.items():
        if isinstance(done, str):
            report.add(LAYER, CRITICO, 'L4-500', f'Error 500 al intentar {labels[action]} ({role})', detail=done[:300],
                       file=files[action])
        elif done and role not in allowed[action]:
            report.add(LAYER, CRITICO, 'L4-ESCRITURA', f'Un {role} puede {labels[action]}',
                       file=files[action], reproduce=f"POST como {role}.",
                       fix='Validar el rol en la vista y en el servicio.')
    for action, roles in allowed.items():
        for role in roles:
            if results.get((role, action)) is False:
                report.skip(LAYER, f"Control positivo: el {role} no pudo {labels[action]} con el POST de prueba "
                                   '(el resultado negativo de los otros roles no es concluyente).')

    # Alta rápida con precio por un Cajero (decisión pendiente en IMPLEMENTADO_Y_PENDIENTE_24-10)
    with isolated():
        client = client_for(fx.cashier)
        try:
            client.post('/products/api/quick-create/', data='{"name": "Alta cajero", "barcode": "7790000099990", "price": "1"}',
                        content_type='application/json')
        except Exception:
            pass
        # SPEC-27: el alta del Cajero queda sin precio y desactivada hasta que el dueño la revise
        created = Product.objects.filter(barcode='7790000099990').exclude(price=0, active=False).exists()
    if created:
        report.add(LAYER, BAJO, 'L4-ALTA-PRECIO', 'Un Cajero puede dar de alta un producto con el precio que quiera',
                   detail='El alta rápida desde el escáner no exige rol. Cambiar precios de productos existentes sí está protegido.',
                   file='products/views.py', line=line_of('products/views.py', 'def product_quick_create'),
                   fix='Decidir si el precio inicial también es solo del dueño (pendiente del 24-10).')
