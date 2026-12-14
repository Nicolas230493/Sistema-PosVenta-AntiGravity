# Auditoría de seguridad del POS

**14 de diciembre de 2026 · Revisión 14b1d75 · Alcance local**

**Recomiendo postergar el despliegue.** La versión instalada de Django tiene siete avisos de seguridad. Hay una base en el historial del repositorio y la configuración local mantiene el modo offline clásico. Primero actualizaría el framework, revisaría la exposición histórica y confirmaría cómo se separan los operadores en cada equipo compartido.

La prioridad indica el orden de intervención. Los hallazgos distinguen lo comprobado en el proyecto de lo que requiere revisar infraestructura. Esta revisión defensiva no certifica un servidor en producción ni demuestra intrusiones. No se hicieron pruebas contra servicios de terceros ni se leyeron las bases antiguas.

## S1 · Alta · Django requiere actualización

**Comprobado.** Las 19 versiones exactas de `requirements.txt` coinciden con el entorno virtual. `pip check` pasó. `pip-audit` 2.10.1, con `--strict --no-deps --disable-pip -r requirements.txt`, devolvió código 1 por siete avisos para Django 6.1.3, fijado en la línea 6. Se consultaron las versiones declaradas, sin resolver dependencias adicionales. El [boletín oficial del 2 de diciembre](https://www.djangoproject.com/weblog/2026/dec/02/security-releases/) confirma los siete identificadores y la corrección en 6.1.4.

| Identificadores confirmados | Versión corregida de la rama |
|---|---|
| CVE-2026-124827, CVE-2026-115868, CVE-2026-125673, CVE-2026-119642 | 6.1.4 |
| CVE-2026-127929, CVE-2026-132809, CVE-2026-132092 | 6.1.4 |

La coincidencia por versión no implica que el POS use cada funcionalidad afectada. Actualizar como mínimo a 6.1.4 en un entorno de prueba, reconstruir desde cero, repetir la auditoría completa de dependencias del flujo de integración y correr la suite en ambos motores. Registrar la versión que efectivamente arranca en producción. No se cambiaron las dependencias.

## S2 · Alta hasta aclarar el alcance · Base en el historial

**Comprobado.** Hay 18 commits locales que afectan a `db.sqlite3`, entre el 06/02 y el 26/10. El archivo y `.env` están excluidos de la revisión actual. La consulta del historial para la ruta exacta `.env` devolvió cero commits. El comentario de `core/management/commands/ensure_superuser.py:20–22` documenta una cuenta histórica con clave débil. No se verificó su contenido ni si se reutilizó alguna credencial. Se desconoce quién tuvo acceso al repositorio, sus copias o sus artefactos.

1. Restringir acceso a las copias y determinar si contenían información real, sesiones o cuentas aún vigentes. Conservar evidencia de la revisión y evitar distribuir el archivo.
2. Si hubo reutilización o no se puede descartar, rotar las credenciales afectadas e invalidar las sesiones correspondientes. Verificar también las cuentas administrativas.
3. Acordar el saneamiento del historial con los responsables de copias y remotos. Activar un control de integración que rechace bases y respaldos versionados. No se reescribió Git.

**Importante para la rotación.** En `ensure_superuser.py:37–57`, una cuenta existente cuya contraseña queda fuera de la lista débil mantiene la clave anterior. Cambiar únicamente la variable de despliegue no garantiza la rotación. El comando tampoco comprueba que esa cuenta existente sea un superusuario activo. Verificar explícitamente el estado de la cuenta y la rotación mediante el mecanismo administrativo.

## S3 · Alta en terminales compartidas · Privacidad offline

**Configuración confirmada, exposición condicionada al uso.** El valor local y el predeterminado dejan desactivado `SECURE_OFFLINE_ENABLED` (`pos_system/settings.py:311`). La página normal incluye clientes, deudas y puntos (`sales/views.py:206–277`, `templates/sales/pos.html:128–135`). La ruta clásica admite guardar esa página en caché y recuperarla si falla o tarda la red (`static/js/pos-sw.js:49–74`). El controlador de cambio de identidad limpia el contexto de sesión, sin purgar por sí solo la página clásica (`static/js/pos-offline-identity.js:5–21`). No se comprobó que alguien haya visto datos ajenos.

Antes de compartir un navegador, conciliar las colas existentes, respaldar las operaciones pendientes y migrar por terminal según [SEC-006](../SEC-006.md). Registrar cada terminal, verificar que recibe la pantalla sin clientes, controlar la renovación de la caché y probar cierre de sesión, cambio de operador, desconexión y recuperación de la venta original una sola vez. **No borrar IndexedDB con ventas pendientes.** Hasta validar la transición, usar perfiles de navegador separados y equipos controlados.

## S4 · Alta si se publica con ajustes locales · Configuración y proxy

**Local.** El archivo de entorno habilita `DEBUG`. La base local usa SQLite. Es una configuración de desarrollo. En la simulación aislada con `DEBUG=False`, secreto temporal y host explícito, `check --deploy` pasó. El proyecto configura redirección HTTPS, cookies seguras, HSTS, CSRF, CSP con nonce y protección contra marcos. La [lista de despliegue de Django](https://docs.djangoproject.com/en/6.0/howto/deployment/checklist/) explica los controles que requieren verificar el entorno real.

**Pendiente en infraestructura.** Revisar `pos_system/settings.py:52–81` y `core/throttle.py:35–65`. El modo de producción presupone que el proxy establece el protocolo y, por defecto, acepta la IP reenviada. Confirmar que solo el proxy llega a la aplicación, que normaliza las cabeceras entrantes y que el número de saltos coincide con la topología. Configurar redes confiables cuando estén disponibles. Validar el dominio, los subdominios antes de HSTS, el certificado y las cookies en la respuesta pública. Ver [condiciones de Django para confiar en el proxy](https://docs.djangoproject.com/en/6.0/ref/settings/#secure-proxy-ssl-header).

## S5 · Media · Custodia y recuperación de respaldos

**Comprobado.** `core/backup.py:53–96` usa un temporal, compresión y reemplazo atómico. En la prueba los archivos tuvieron permisos 0600 y el directorio 0700. La descarga web exige superusuario y registra actividad (`products/views.py:220–244`). La aplicación comprime sin cifrar. SQLite incluye el contenido completo de la base. El JSON excluye sesiones y otros datos transitorios, pero conserva cuentas y datos comerciales. No se inspeccionó el almacenamiento externo.

Cifrar el destino, separar la custodia de las claves, limitar la retención y ensayar restauraciones fuera del equipo. Respaldar también los archivos de `media/` y custodiar separadamente la configuración. El JSON usa `dumpdata` sin una instantánea consistente explícita de todas las tablas. Para PostgreSQL, agregar una copia consistente del motor y verificarla con escrituras concurrentes. El ensayo realizado en SQLite se detalla en el [informe general](GENERAL.md).

## Controles que dieron buen resultado y límites

- El auditor integrado recorrió 114 rutas con cuatro perfiles y 12 casos de escritura protegida. No registró hallazgos nuevos en esas comprobaciones. La [matriz](MATRIZ.md) muestra los resultados. Un GET con 405 indica que ese método no se admite y no certifica el permiso de escritura. La matriz excluye el administrador de Django y archivos multimedia.
- Hay validadores de contraseña, limitación de intentos en el backend, control de capacidades en servicios y protección de superusuarios. El cierre excepcional seguro exige motivo. La revisión no verificó los permisos efectivos de cuentas de producción.
- `.github/workflows/security.yml` define controles de dependencias y pruebas SQLite/PostgreSQL. Agregar la prueba de navegador a integración con Chrome y Node compatibles y guardar evidencia de cada ejecución. Revisar también los recursos JavaScript servidos por CDN, fuera de `pip-audit`.
- Para aprobar el despliegue, cerrar S1, determinar el alcance de S2, verificar S3 según las terminales y S4 en el servidor real. Registrar fecha, responsable y evidencia de recuperación para S5.
