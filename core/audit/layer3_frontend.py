"""
SPEC-AUDIT-26 Capa 3: integridad del frontend tras el rediseño (SPEC-UX-21).
- Números de Django que llegan a JS/atributos sin |unlocalize (es-ar usa coma decimal).
- Selectores JS (getElementById / querySelector) sin elemento en el HTML.
- fetch() a rutas literales y {% url %} que no resuelven.
"""
import re
from collections import defaultdict

from django.urls import NoReverseMatch, Resolver404, resolve, reverse

from .findings import ALTO, BAJO, MEDIO
from .utils import line_at, project_files, read, rel, template_files, template_name

LAYER = 3

NUMERIC = re.compile(
    r'(?:^|[._])(?:price|prices|amount|total|totals|stock|qty|quantity|cost|balance|cash|digital|percent|percentage|'
    r'rate|weight|peso|limit|limite|limite_credito|points|initial|expected|declared|difference|float|subtotal|discount|'
    r'surcharge|monto|saldo|precio|cantidad|margin|pct|avg|sum|kg|tax|due|paid|debt|profit|revenue|sales)'
    r'(?:_[a-z_]+)?$', re.I)
SAFE_FILTERS = re.compile(r'\|\s*(?:unlocalize|stringformat|escapejs|json_script|length|yesno|date|time|urlencode|slugify)'
                          r'|floatformat:"?-?\d*u"?|\|safe', re.I)
VAR = re.compile(r'\{\{\s*(.*?)\s*\}\}', re.S)


def run(report):
    templates = {template_name(p): (p, read(p)) for p in template_files()}
    check_unlocalize(report, templates)
    check_dom(report, templates)
    check_urls(report, templates)


# ---------------------------------------------------------------- |unlocalize
def _localize_off_ranges(text):
    return [(m.start(), m.end()) for m in re.finditer(r'\{%\s*localize\s+off\s*%\}.*?\{%\s*endlocalize\s*%\}', text, re.S)]


def _contexts(text):
    """(inicio, fin, tipo) de zonas donde un número localizado rompe: <script>, data-*, value de number, on*, style."""
    zones = []
    for m in re.finditer(r'<script\b[^>]*>(.*?)</script>', text, re.S | re.I):
        zones.append((m.start(1), m.end(1), 'script'))
    for m in re.finditer(r'<[a-zA-Z][^<>]*?>', text, re.S):
        tag = m.group(0)
        for a in re.finditer(r'\s(data-[\w-]+|on\w+|style|value|max|min|step)\s*=\s*"([^"]*)"', tag):
            name = a.group(1).lower()
            if name in ('value', 'max', 'min', 'step') and not re.search(r'type\s*=\s*"(?:number|range)"', tag):
                continue
            kind = 'data-*' if name.startswith('data-') else ('on*' if name.startswith('on') else name)
            zones.append((m.start() + a.start(2), m.start() + a.end(2), kind))
    return zones


def check_unlocalize(report, templates):
    count = 0
    for name, (path, text) in templates.items():
        off = _localize_off_ranges(text)
        for start, end, kind in _contexts(text):
            for m in VAR.finditer(text, start, end):
                expr = m.group(1)
                count += 1
                if any(a <= m.start() < b for a, b in off) or SAFE_FILTERS.search(expr):
                    continue
                variable = re.split(r'\|', expr)[0].strip()
                if not NUMERIC.search(variable) or variable.endswith(('.id', '_id', '.pk')):
                    continue
                severity = ALTO if kind in ('script', 'on*') else MEDIO
                report.add(LAYER, severity, 'L3-UNLOCALIZE', f'Número sin |unlocalize en {kind}',
                           detail=f"`{{{{ {expr} }}}}` en {name}. Con es-ar un decimal sale como \"1234,50\" y JS lo lee como 1234 o falla.",
                           file=rel(path), line=line_at(text, m.start()),
                           reproduce='Abrir la pantalla con un valor con centavos y revisar el HTML generado.',
                           fix=f"Usar {{{{ {variable}|unlocalize }}}} (o floatformat:\"2u\").")
    report.check(LAYER, 'Variables Django en <script>, data-*, on* y inputs numéricos', count)


# ---------------------------------------------------------------- DOM
ID_ATTR = re.compile(r'\bid\s*=\s*"([^"]+)"')
CLASS_ATTR = re.compile(r'\bclass\s*=\s*"([^"]+)"')
JS_ID_CREATE = re.compile(r"""\.id\s*=\s*['"`]([\w-]+)['"`]|\bid\s*=\s*\\?['"]([\w-]+)""")
GET_BY_ID = re.compile(r"""getElementById\(\s*(['"`])([^'"`$]+)\1\s*\)""")
QUERY = re.compile(r"""querySelector(?:All)?\(\s*(['"`])([^'"`]+)\1\s*\)""")
FETCH = re.compile(r"""fetch\(\s*(['"`])(/[^'"`$]*)\1""")
EXTENDS = re.compile(r"""\{%\s*extends\s+['"]([^'"]+)['"]""")
INCLUDE = re.compile(r"""\{%\s*include\s+['"]([^'"]+)['"]""")
STATIC_JS = re.compile(r"""\{%\s*static\s+['"]js/([\w.-]+\.js)['"]""")


def _family(name, templates, seen=None):
    seen = seen if seen is not None else set()
    if name in seen or name not in templates:
        return seen
    seen.add(name)
    text = templates[name][1]
    for ref in EXTENDS.findall(text) + INCLUDE.findall(text):
        _family(ref, templates, seen)
    # Las plantillas que extienden a esta también comparten el DOM (bloques)
    return seen


def _ids_and_classes(text):
    ids, prefixes = set(), set()
    for raw in ID_ATTR.findall(text):
        if '{' in raw:
            prefixes.add(re.split(r'\{', raw)[0])
        else:
            ids.add(raw)
    for a, b in JS_ID_CREATE.findall(text):
        ids.add(a or b)
    classes = set()
    for raw in CLASS_ATTR.findall(text):
        classes.update(c for c in re.sub(r'\{[{%].*?[}%]\}', ' ', raw).split() if c)
    for m in re.finditer(r"""(?:classList\.(?:add|toggle|contains)|className\s*[+]?=)\s*\(?\s*['"`]([^'"`]+)""", text):
        classes.update(m.group(1).split())
    for m in re.finditer(r"""['"`]\s*\+?\s*['"]\s*(is-[\w-]+|[\w-]+)['"]""", text):
        classes.add(m.group(1))
    return ids, prefixes, classes


def check_dom(report, templates):
    from django.conf import settings

    info = {name: _ids_and_classes(text) for name, (_, text) in templates.items()}
    js_files = {p.name: (p, read(p)) for p in project_files('.js')}
    js_info = {n: _ids_and_classes(t) for n, (_, t) in js_files.items()}
    # Clases de estado que agrega Bootstrap en tiempo de ejecución
    all_classes = {'show', 'active', 'fade', 'collapsing', 'disabled', 'was-validated', 'is-invalid', 'is-valid', 'modal-open'}
    all_classes |= set().union(*(c for _, _, c in info.values()), *(c for _, _, c in js_info.values()))
    css_dir = settings.BASE_DIR / 'static' / 'css'
    for css in css_dir.glob('*.css') if css_dir.exists() else []:
        all_classes.update(re.findall(r'\.([a-zA-Z][\w-]*)', read(css)))

    js_users = defaultdict(set)
    for name, (_, text) in templates.items():
        for js in STATIC_JS.findall(text):
            js_users[js].add(name)

    def family_ids(names):
        ids, prefixes = set(), set()
        for n in names:
            for member in _family(n, templates):
                i, p, _ = info[member]
                ids |= i
                prefixes |= p
        # Hijas que extienden alguna plantilla de la familia (los bloques llenan el DOM de base.html)
        for child, (_, ctext) in templates.items():
            if any(EXTENDS.findall(ctext) == [n] for n in names):
                i, p, _ = info[child]
                ids |= i
                prefixes |= p
        return ids, prefixes

    def check_source(origin_file, text, base_line, ids, prefixes, extra_ids, context):
        count = 0
        for m in GET_BY_ID.finditer(text):
            count += 1
            target = m.group(2)
            if target in ids or target in extra_ids or any(target.startswith(p) for p in prefixes if p):
                continue
            _orphan(origin_file, base_line + line_at(text, m.start()), f"#{target}", context)
        for m in QUERY.finditer(text):
            selector = m.group(2)
            if '${' in selector:
                continue
            count += 1
            stripped = re.sub(r'\[[^\]]*\]', '', selector)
            for ident in re.findall(r'#([\w-]+)', stripped):
                if ident not in ids and ident not in extra_ids and not any(ident.startswith(p) for p in prefixes if p):
                    _orphan(origin_file, base_line + line_at(text, m.start()), f"#{ident} (en '{selector}')", context)
            for cls in re.findall(r'\.([a-zA-Z][\w-]*)', stripped):
                if cls not in all_classes:
                    _orphan(origin_file, base_line + line_at(text, m.start()), f".{cls} (en '{selector}')", context, BAJO)
        for m in FETCH.finditer(text):
            count += 1
            url = m.group(2).split('?')[0]
            try:
                resolve(url)
            except Resolver404:
                report.add(LAYER, ALTO, 'L3-FETCH', 'fetch() a una ruta que no existe',
                           detail=f"`{url}` no resuelve en las urls de Django.", file=origin_file,
                           line=base_line + line_at(text, m.start()),
                           fix='Usar {% url %} o una ruta registrada.')
        return count

    def _orphan(file, line, selector, context, severity=MEDIO):
        report.add(LAYER, severity, 'L3-DOM', f'Selector JS sin elemento en el HTML: {selector}',
                   detail=f"No aparece en {context}. Si el elemento se quitó en el rediseño, el script falla o no hace nada.",
                   file=file, line=line,
                   reproduce='Abrir la pantalla con la consola del navegador: "Cannot read properties of null".',
                   fix='Restaurar el id/clase en la plantilla o quitar el código que lo usa.')

    count = 0
    for name, (path, text) in templates.items():
        ids, prefixes = family_ids([name])
        for m in re.finditer(r'<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>', text, re.S | re.I):
            block = m.group(1)
            count += check_source(rel(path), block, text.count('\n', 0, m.start(1)), ids, prefixes, set(),
                                  f"{name} ni en las plantillas que extiende o incluye")
    for js, (path, text) in js_files.items():
        users = js_users.get(js, set())
        if not users:
            if js != 'pos-sw.js':
                report.add(LAYER, BAJO, 'L3-JS-SIN-USO', f'static/js/{js} no se carga en ninguna plantilla',
                           file=rel(path), fix='Borrarlo o incluirlo donde corresponda.')
            continue
        ids, prefixes = family_ids(sorted(users))
        count += check_source(rel(path), text, 0, ids, prefixes, js_info[js][0],
                              f"las plantillas que lo cargan ({', '.join(sorted(users))})")
    report.check(LAYER, 'Selectores JS y fetch() contra el HTML', count)


# ---------------------------------------------------------------- {% url %}
URL_TAG = re.compile(r"""\{%\s*url\s+(['"])([^'"]+)\1(.*?)%\}""", re.S)


def check_urls(report, templates):
    count = 0
    for name, (path, text) in templates.items():
        for m in URL_TAG.finditer(text):
            count += 1
            url_name = m.group(2)
            rest = re.sub(r'\s+as\s+\w+\s*$', '', m.group(3)).strip()
            tokens = [t for t in re.findall(r"""(?:[^\s'"]|'[^']*'|"[^"]*")+""", rest)]
            kwargs = {t.split('=', 1)[0]: '1' for t in tokens if '=' in t}
            args = ['1' for t in tokens if '=' not in t]
            try:
                reverse(url_name, args=args or None, kwargs=kwargs or None)
            except NoReverseMatch:
                exists = True
                try:
                    reverse(url_name, args=['1'])
                except NoReverseMatch:
                    try:
                        reverse(url_name)
                    except NoReverseMatch:
                        exists = False
                report.add(LAYER, ALTO if not exists else MEDIO, 'L3-URL',
                           f"{{% url '{url_name}' %}} no resuelve" if not exists else f"{{% url '{url_name}' %}} con argumentos incorrectos",
                           detail=f"En {name}: `{m.group(0).strip()}`. La pantalla da error 500 (NoReverseMatch) al renderizar.",
                           file=rel(path), line=line_at(text, m.start()),
                           fix='Corregir el nombre de la ruta o sus argumentos.')
    report.check(LAYER, '{% url %} en las plantillas', count)
