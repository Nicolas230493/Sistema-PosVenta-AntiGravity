# SPEC-001 · Seguridad e integridad

La revisión empezó con el árbol limpio en `fdeff6e`. La línea base tenía 427 pruebas y seis fallos de autenticación.

## Mapa del código

| Módulo | Entradas y dependencias |
|---|---|
| Autenticación | Login del POS y Django Admin → backend de autenticación → señales de `core` → contadores persistentes por usuario e IP. |
| Autorización | `core/access.py` reutiliza grupos y permisos de Django. Las vistas y servicios de ventas, caja y otras operaciones aplican la política. Las cuentas con el permiso directo `sales.add_sale` conservan su perfil operativo. El acceso histórico de `is_staff` conserva el perfil Encargado. Revisar la asignación de `is_staff` y de grupos antes del despliegue. |
| Ventas y caja | POS y sincronización → `sales.services` → ventas, pagos, stock, clientes y caja. Las mutaciones de venta y el cierre bloquean primero la caja activa en PostgreSQL. |
| Comprobantes | HTML, PDF térmico, PDF de venta y WhatsApp comparten comprobación de titularidad y arqueo. La emisión inmediata usa una autorización de sesión de dos minutos. |
| Offline | Service Worker y caché → `pos-offline.js` e IndexedDB → catálogo y sincronización. Esta fase conserva el formato de la cola existente. |
| Inventario | Recepción y compras → `products` y `suppliers.services` → movimiento, costo promedio y registro de precio. |

## Despliegue y verificación

- Probar la suite con SQLite y con un PostgreSQL dedicado a pruebas. Ejecutar `python manage.py test --noinput` con `DATABASE_URL` apuntando a la base de pruebas PostgreSQL. El usuario debe poder crear la base efímera de Django.
- `LOGIN_TRUSTED_PROXIES` indica el número de saltos. `LOGIN_TRUSTED_PROXY_CIDRS` es opcional: con valor, `X-Forwarded-For` solo se acepta si la conexión directa viene de esas redes; vacío (Render, cuyo proxy no tiene IPs publicadas y es el único camino al servicio) se usa siempre. Antes del ajuste del 27-11, vacío hacía que todos los clientes compartieran la IP del proxy y 20 fallos de cualquiera bloquearan el login de todo el local. Después de desplegar, verificar en el registro de actividad que la IP de un login sea la del cliente.
- En esta fase no hay migraciones de esquema. Para SQLite se admite `SQLITE_PATH` y por defecto se conserva la ruta original. En instalaciones productivas usar una carpeta privada `0700`, base y auxiliares `0600`, usuario dedicado y `umask 077`. Para cambiar la ubicación, planificar una ventana sin escrituras, generar y verificar un respaldo, configurar la ruta y comprobar la integridad y la operación antes de reabrir. Conservar el original durante la validación.
- Auditar dependencias con `python -m pip_audit --strict -r requirements.txt`. Django 6.1.3 incorpora la corrección multipart CVE-2026-108147. Bootstrap pasó a 5.3.9 con las sumas SRI oficiales. Bootstrap Icons, Chart.js y ZXing se cargan con versiones fijadas y SRI desde plantillas o scripts. El repositorio carece de lockfile npm. [Aviso de Django](https://www.djangoproject.com/weblog/2026/nov/03/security-releases/) · [Bootstrap 5.3.9](https://github.com/twbs/bootstrap/releases/tag/v5.3.9)

## Respuesta ante una exposición histórica

Gitleaks revisó 54 commits y marcó dos revisiones de la misma línea en una prueba del comando de creación de superusuario. Ambas coincidencias corresponden a valores de prueba. La base SQLite histórica se revisó por separado porque es binaria. Contenía registros de usuario y sesión.

1. Identificar qué clones, respaldos y remotos contienen la base histórica y quién tenía acceso. Mantener privado el informe del escáner. Para Git, ejecutar `gitleaks git --redact=100 --log-opts=--all .`. Revisar las bases binarias mediante inventario de tablas y registros, sin publicar valores.
2. Revocar y reemplazar en el gestor de secretos las credenciales que pudieron exponerse. Priorizar superusuarios, base de datos, correo y credenciales de servicios. Para una cuenta Django existente, cambiar la contraseña de forma interactiva con `python manage.py changepassword USUARIO`. Rotar las contraseñas reutilizadas en los demás entornos afectados.
3. Coordinar una ventana de rotación de `SECRET_KEY` e invalidación de sesiones. Si la clave se considera comprometida, excluirla de `SECRET_KEY_FALLBACKS`. Tras preservar la evidencia, verificar un respaldo y confirmar el destino, un administrador autorizado puede invalidar las sesiones de esta instalación con `python manage.py shell -c "from django.contrib.sessions.models import Session; Session.objects.all().delete()"`. Esto cierra las sesiones de todos los usuarios. `clearsessions` elimina únicamente las vencidas.
4. Verificar accesos, autenticación y registros posteriores a la rotación. Mantener el historial existente hasta que haya autorización para cualquier remediación que requiera reescribirlo.
