"""
SPEC-38 §3.1: sanitizador de lo que se guarda o se copia en un reporte técnico.

Saca contraseñas, tokens, CSRF, cookies, claves del certificado de ARCA y números completos de
documento o tarjeta. Mejor de más que de menos: un número largo de una etiqueta de balanza también
se enmascara, y para depurar alcanza con los últimos dígitos.
"""
import re

REDACTED = '[REDACTED]'

SENSITIVE_KEY = re.compile(
    r'pass|pwd|secret|token|csrf|cookie|session|auth|api[_-]?key|private|cert|clave|credential|signature|'
    r'dni|cuit|cuil|documento|card|tarjeta|cvv|cvc|phone|telefono|email|full_name|nombre',
    re.IGNORECASE)

_PATTERNS = [
    # Bloques PEM (clave privada o certificado de ARCA)
    (re.compile(r'-----BEGIN [A-Z0-9 ]+-----.*?(-----END [A-Z0-9 ]+-----|$)', re.DOTALL), REDACTED),
    # Cabeceras y pares clave=valor sensibles
    (re.compile(r'(?i)(authorization\s*[:=]\s*)(bearer|basic|token)?\s*[^\s,;\'"]+'), r'\1' + REDACTED),
    (re.compile(r'(?i)\b(bearer)\s+[A-Za-z0-9\-._~+/]+=*'), r'\1 ' + REDACTED),
    (re.compile(r'(?i)\b(sessionid|csrftoken|csrfmiddlewaretoken|password|passwd|token|secret|api_key|apikey|'
                r'access_token|refresh_token)(["\']?\s*[:=]\s*["\']?)[^\s&,;\'"}]+'), r'\1\2' + REDACTED),
    # Correos electrónicos
    (re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+'), REDACTED),
    # Tarjetas (13 a 19 dígitos, con espacios o guiones)
    (re.compile(r'\b\d(?:[ -]?\d){12,18}\b'), lambda m: _mask_digits(m.group(0))),
    # CUIT con guiones (20-12345678-3)
    (re.compile(r'\b\d{2}-\d{7,8}-\d\b'), lambda m: _mask_digits(m.group(0))),
    # DNI, CUIT y teléfonos: 7 o más dígitos seguidos (con puntos de miles opcionales: 30.111.222)
    (re.compile(r'\b\d{1,3}(?:\.\d{3}){2,}\b|\b\d{7,}\b'), lambda m: _mask_digits(m.group(0))),
]


def _mask_digits(text):
    digits = re.sub(r'\D', '', text)
    return f"***{digits[-2:]}" if len(digits) > 2 else REDACTED


def sanitize_text(text, limit=None):
    if not text:
        return ''
    text = str(text)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    if limit and len(text) > limit:
        text = text[:limit - 1] + '…'
    return text


def sanitize_mapping(data, depth=0):
    """Copia de un dict/lista con los valores sensibles reemplazados (por nombre de clave y por contenido)."""
    if depth > 5:
        return REDACTED
    if isinstance(data, dict):
        clean = {}
        for key, value in list(data.items())[:50]:
            key = str(key)[:60]
            clean[key] = REDACTED if SENSITIVE_KEY.search(key) else sanitize_mapping(value, depth + 1)
        return clean
    if isinstance(data, (list, tuple)):
        return [sanitize_mapping(item, depth + 1) for item in list(data)[:20]]
    if isinstance(data, (int, float, bool)) or data is None:
        return data
    return sanitize_text(data, limit=300)


def sanitize_querydict(querydict):
    """POST/GET de Django: solo los nombres de campo y valores no sensibles, recortados."""
    if not querydict:
        return {}
    return sanitize_mapping({key: querydict.get(key) for key in list(querydict.keys())[:50]})
