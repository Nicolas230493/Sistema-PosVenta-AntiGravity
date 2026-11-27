"""
SPEC-PROD-30 §30.2.2: freno de fuerza bruta en el login.

- Por usuario desde una IP ("user:<nombre>@<ip>"): LOGIN_MAX_FAILURES (5) fallos seguidos lo bloquean
  LOGIN_LOCK_MINUTES (15) minutos, aunque después se escriba bien la contraseña.
  Auditoría 12-11 §6: antes el bloqueo era solo por usuario, y cualquiera que supiera el nombre
  "admin" podía dejar afuera al dueño con 5 intentos. Ahora quien falla desde otra IP no lo bloquea.
- Por usuario en total ("user:<nombre>"): LOGIN_USER_MAX_FAILURES (50) fallos, sumando todas las IPs,
  frenan el ataque repartido entre muchas direcciones.
- Por IP: LOGIN_IP_MAX_FAILURES (20) fallos dentro de la ventana bloquean la IP (frena a quien prueba
  muchos usuarios distintos). Un login correcto no la limpia: la ventana vence sola.
Un login correcto pone en cero los contadores del usuario.
El bloqueo lo aplica core.backends (cubre el login del sistema y el de /admin/).
"""
import ipaddress
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone


def _setting(name, default):
    return getattr(settings, name, default)


def _user_key(username):
    return f"user:{(username or '').strip().lower()}"[:140]


def _user_ip_key(username, request):
    return f"{_user_key(username)}@{client_ip(request) or '?'}"[:190]


def client_ip(request):
    """
    IP del cliente. Detrás de proxies propios se toma de X-Forwarded-For la N-ésima desde el final
    (N = LOGIN_TRUSTED_PROXIES): esas entradas las agregan nuestros proxies y no se pueden falsificar;
    las de más a la izquierda las escribe el cliente.

    Con LOGIN_TRUSTED_PROXY_CIDRS cargado, X-Forwarded-For solo se acepta si la conexión directa viene
    de una de esas redes. Vacío (Render: sus proxies no tienen IPs publicadas y el servicio solo recibe
    tráfico a través de ellos) se usa siempre X-Forwarded-For. Antes de este ajuste, vacío hacía que
    todos los clientes compartieran la IP del proxy: 20 fallos de cualquiera bloqueaban a todo el local.
    """
    if request is None:
        return ''
    value = request.META.get('REMOTE_ADDR') or ''
    try:
        peer = ipaddress.ip_address(value)
    except ValueError:
        return ''
    if _setting('LOGIN_TRUST_X_FORWARDED_FOR', False):
        networks = _setting('LOGIN_TRUSTED_PROXY_NETWORKS', ())
        if networks and not any(peer in network for network in networks):
            return str(peer)
        forwarded = [part.strip() for part in request.META.get('HTTP_X_FORWARDED_FOR', '').split(',') if part.strip()]
        proxies = max(1, int(_setting('LOGIN_TRUSTED_PROXIES', 1)))
        if len(forwarded) >= proxies:
            try:
                return str(ipaddress.ip_address(forwarded[-proxies]))
            except ValueError:
                pass
    # Solo direcciones válidas: en PostgreSQL ActivityLog.ip_address es de tipo inet
    return str(peer)


def _ip_key(request):
    ip = client_ip(request)
    return f"ip:{ip}" if ip else None


def seconds_locked(username, request):
    """Segundos que faltan para poder intentar de nuevo (0 = no hay bloqueo)."""
    from .models import LoginThrottle

    keys = [_user_ip_key(username, request), _user_key(username)]
    ip_key = _ip_key(request)
    if ip_key:
        keys.append(ip_key)
    now = timezone.now()
    until = (LoginThrottle.objects.filter(key__in=keys, locked_until__gt=now)
             .order_by('-locked_until').values_list('locked_until', flat=True).first())
    return int((until - now).total_seconds()) + 1 if until else 0


def register_failure(username, request):
    from .models import ActivityLog, LoginThrottle

    window = timedelta(minutes=_setting('LOGIN_LOCK_MINUTES', 15))
    now = timezone.now()
    targets = [
        (_user_ip_key(username, request), _setting('LOGIN_MAX_FAILURES', 5)),
        (_user_key(username), _setting('LOGIN_USER_MAX_FAILURES', 50)),
    ]
    ip_key = _ip_key(request)
    if ip_key:
        targets.append((ip_key, _setting('LOGIN_IP_MAX_FAILURES', 20)))
    with transaction.atomic():
        for key, limit in targets:
            row, _ = LoginThrottle.objects.select_for_update().get_or_create(key=key)
            if row.first_failure is None or now - row.first_failure > window:
                row.failures, row.first_failure = 0, now
            row.failures += 1
            if row.failures >= limit:
                row.locked_until = now + window
                row.failures, row.first_failure = 0, None
                ActivityLog.objects.create(
                    user=None, action=f"Login bloqueado {window.seconds // 60} min ({key})", module="Seguridad",
                    details=f"{limit} intentos fallidos. IP {client_ip(request) or 'desconocida'}",
                    ip_address=client_ip(request) or None)
            row.save()


def reset_user(username, request=None):
    """Login correcto: limpia el contador global del usuario y el de su IP (no el de otras IPs)."""
    from .models import LoginThrottle

    LoginThrottle.objects.filter(key__in=[_user_key(username), _user_ip_key(username, request)]).delete()


def lock_message(seconds):
    minutes = max(1, (seconds + 59) // 60)
    return (f"Demasiados intentos fallidos. Por seguridad el ingreso quedó bloqueado: "
            f"probá de nuevo en {minutes} minuto{'s' if minutes != 1 else ''}.")
