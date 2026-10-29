# Informe SPEC-STRESS-24 — Prueba de estrés y benchmark en 3 servidores gratuitos

**Fecha:** 28-10-2026 · **Rama:** `spec-24-stress` · **Código del sistema modificado:** ninguno · **`db.sqlite3`:** intacta (md5 verificado antes y después)

---

## 1. Resumen ejecutivo

| Servidor | Veredicto | Motivo principal |
|---|---|---|
| **1. Render Free + Neon/Supabase (PostgreSQL)** | 🟡 **Viable para 1 caja y uso liviano, solo con correcciones** | La RAM sobra (pico 202 MB de 512). El límite es la CPU de 0,1: cada venta sincronizada cuesta ~150 ms de CPU, así que **un lote offline de 50 ventas (el tamaño que manda el POS) nunca termina en 30 s**. gunicorn mata el worker a mitad de lote y todo el sistema queda caído ~15 s mientras reinicia. |
| **2. Koyeb Nano / Fly.io (SQLite en disco efímero)** | 🔴 **No viable** | Hubo **384 errores `database is locked`** con 2 workers. También fue el perfil que menos ventas grabó bajo concurrencia (19–27 %). Además el disco es efímero: **un redeploy o reinicio borra la base SQLite**, o sea todas las ventas. |
| **3. PythonAnywhere Free / Oracle Micro (1 GB, SQLite, 1 worker)** | 🟢/🟡 **El mejor de los tres; viable para 1–2 cajas con correcciones** | Fue el único que **grabó el 100 % de las ventas** con 5 cajeros a la vez, sin bloqueos de SQLite y sin OOM. La latencia igual es alta y `/pos/history/` falla siempre. En Oracle Micro el disco es persistente; en PythonAnywhere Free hay que confirmar las condiciones vigentes del plan. |

**Hallazgos transversales, iguales en los 3 servidores:**

1. **La memoria no es el problema.** El pico máximo fue 247 MB, en Koyeb con 2 workers. No hubo ningún OOM. El riesgo de pasar los 512 MB es bajo con 1–2 workers sync.
2. **La CPU sí es el problema.** Con 0,1 vCPU todo tarda unas 10 veces más que en una PC. Cualquier request que use más de 3 s de CPU supera el corte de 30 s.
3. **`/pos/history/` falla en los 3 servidores (4/4 timeouts).** La vista no pagina: arma un HTML de **25 MB con las 9.998 ventas**. Tarda 15–17 s incluso sin límites, y empeora a medida que se acumulan ventas.
4. **La sincronización offline es cara: ~68–75 consultas SQL por venta.** Un lote de 100 no entra en 30 s en ningún servidor. Uno de 50 entra raspando en SQLite (22–29 s) y nunca en Render.
5. **No hubo corrupción de datos en ningún escenario.** El `client_uuid` compartido quedó grabado una sola vez en todas las rondas. Ningún producto terminó con stock negativo. Las ventas que el worker alcanzó a grabar antes de morir no se duplican al reintentar.
6. **El login tarda 10–12 s.** Es el hash PBKDF2 de Django corriendo con el 10 % de una CPU. No es grave (se hace una vez por turno), pero se nota.
7. **Arranque en frío de la aplicación: 12–28 s.** Eso se suma al spin-down de Render (15 min sin uso) y a cada reinicio de worker tras un timeout.

---

## 2. Metodología

### 2.1 Cero cambios al sistema (§24.1)

- Todo vive en `stress/`. No se tocó ningún archivo de `core/`, `sales/`, `finance/`, `products/`, `customers/`, `suppliers/`, `users/`, `templates/`, `static/` ni `pos_system/`.
- **`stress/settings_stress.py`** importa los settings reales y cambia solo la base de datos. **Se niega a arrancar** si la ruta de la base apunta a `db.sqlite3` o a cualquier archivo dentro del repositorio. Las bases se crearon en el directorio temporal de la sesión, fuera del repo.
- **`stress/generate_dataset.py`** opera a través de las **vistas y servicios reales**:
  - POST `/pos/` y `/api/sales/sync/`;
  - `/finance/open/`, `/finance/relief/`, `/finance/expense/` y `/finance/close/` (cierre ciego);
  - recepción y pago de órdenes de compra (`/products/purchase-orders/<id>/status/`), que dispara el CPP real de `suppliers/services.py`;
  - `/finance/treasury/movement/` y `/finance/treasury/supplier-payment/`;
  - cobros de cuenta corriente, entregas de apartados, anulaciones y desactivación de productos.

  Solo los datos maestros se cargaron directo con el ORM, como lo haría un importador: catálogo, clientes, listas de precios y promociones.
- **Reloj simulado.** Se reemplazó `django.utils.timezone.now` desde afuera, así que `auto_now_add`, los filtros por fecha, la ventana offline de 7 días y el vencimiento de sesiones se comportan como en 6 meses reales.
- **Límites de hardware.** El servidor real (gunicorn + `pos_system` sin modificar) corrió dentro de un **cgroup v2** (`systemd-run --scope`) con `MemoryMax`, `MemorySwapMax=0` y `CPUQuota` según cada plan:

| Perfil | RAM | CPU | Workers gunicorn | Base de datos | Extra |
|---|---|---|---|---|---|
| render | 512 MB | 10 % de 1 núcleo | 1 sync (default de gunicorn) | PostgreSQL 16 en Docker limitado a **0,25 vCPU / 1 GB** (≈ Neon Free) | +2 ms por consulta para emular la red app→Neon en la misma región |
| koyeb | 512 MB | 10 % | 2 sync | SQLite | — |
| pythonanywhere | 1 GB | 12 % (≈ 1/8 OCPU de Oracle Micro) | 1 sync | SQLite | — |

En los tres perfiles gunicorn usa `--timeout 30`, que es el corte de 30 s por request que pide el spec. El cliente HTTP también corta a los 30 s.

### 2.2 Qué mide cada fase

1. **Línea de base (`benchmark.py inprocess`):** el cliente de pruebas de Django, sin límites, cuenta las **consultas SQL** de cada endpoint y su latencia a CPU completa, en SQLite y en PostgreSQL.
2. **Servidor con límites (`benchmark.py server`):** mide arranque en frío, login, entre 2 y 8 repeticiones por endpoint (p50/p95/p99), **CPU consumida por request** (leída de `cpu.stat` del cgroup) y memoria del contenedor cada 200 ms (`memory.current` y suma de RSS de los procesos). El pico sale de `memory.peak` y los OOM de `memory.events`.
3. **Concurrencia:** de 2 a 5 cajeros disparan **en el mismo instante** (con `threading.Barrier`):
   - un lote offline de 50 ventas cada uno, todas con los **mismos 3 productos** para forzar colisión de filas;
   - 5 ventas online seguidas.

   Dos de los cajeros mandan además **el mismo `client_uuid`**, para probar la idempotencia bajo carrera. Al terminar se cuentan las ventas **en la base** y se comparan con las que el servidor dijo haber creado.

### 2.3 Correspondencia de endpoints del spec

| Spec | Ruta real del proyecto |
|---|---|
| `/sales/api/sync/` | **`/api/sales/sync/`** (`pos_system/urls.py`) |
| `/finance/tax-report/` | **`/finance/fiscal-reports/`** |
| `/pos/`, `/finance/close/`, `/finance/treasury/`, `/products/bi/` | iguales |

Además se midieron `/pos/api/catalog/` (catálogo offline), `/products/api/barcode/` con una etiqueta de balanza `20…`, `/`, `/finance/`, `/finance/profit/`, `/products/` y `/pos/history/`.

---

## 3. Dataset generado (§24.2)

Se generaron dos datasets con la misma semilla, uno en SQLite y otro en PostgreSQL.

| Elemento | Pedido por el spec | SQLite | PostgreSQL |
|---|---|---:|---:|
| Usuarios | 2 admin + 2 encargados + 6 cajeros | 10 | 10 |
| Proveedores / categorías | 15 / 12 | 15 / 12 | 15 / 12 |
| Productos (activos / inactivos) | 500 (450 / 50) | 500 (450 / 50) | 500 (450 / 50) |
| — pesables con PLU de balanza (etiqueta EAN-13 `20…`) | sí | 137 | 137 |
| — fraccionables (kg, litro, metro; 3 decimales) | sí | 154 | 154 |
| — con vencimiento (algunos dentro de los 7 días de alerta) | sí | 232 | 232 |
| — combos (unidad `paquete`) y promociones 2x1, 3x2, % por día y % por rubro | sí | 5 combos + 4 promos | idem |
| — bajo stock mínimo al final | sí | 286 | — |
| Clientes (minoristas, mayoristas, comercios; 2 listas de precios) | 200 | 200 + Consumidor Final | idem |
| Órdenes de compra recibidas (CPP real, cantidades como `245.650`) | 300 | 300 (203 pagadas, 97 en cuenta corriente) | 300 |
| Ventas | 10.000 | **9.998** | **9.994** |
| Turnos de Caja Chica (apertura + cierre ciego) | 180 | 180 (0 quedan abiertos) | 180 |
| Ventas con `AUTO_ADJUST_IN` | ≥ 15 % | **57,1 %** | 54,6 % |
| Ráfagas offline a `/api/sales/sync/` | lotes de 50–100 | 36 ráfagas de 29–77 ventas: 1.784 creadas y 72 duplicados detectados | idem |
| Tesorería | alivios, rendiciones, sueldos, gastos y proveedores | 152 alivios, 180+180 rendiciones, 12 sueldos, 24 gastos fijos/adm., 6 retiros del dueño, 241 pagos a proveedores | idem |
| Tamaño de la base | — | 13,2 MB | 32,3 MB |

**Mezcla de ventas (SQLite):**
- 5.455 en efectivo
- 2.211 digitales (transferencia, Mercado Pago, tarjeta con recargo)
- 1.838 mixtas (`SalePayment`)
- 253 en cuenta corriente, de las cuales 99 combinaron cuenta corriente con efectivo
- 243 apartados con seña; al final quedaron 2 pendientes y 67 ventas anuladas

**Observaciones honestas sobre el dataset:**

- **Ventas que no llegan a 10.000.** Faltan 2 en SQLite y 6 en PostgreSQL. **El propio sistema las rechazó, y estuvo bien hacerlo:** fueron límites de crédito excedidos y un total negativo por canje de puntos.
  - El generador también registró otros "errores" en `cierre_form`, `cobro_cuenta_corriente`, `apertura_caja` y `entrega_apartado`. **No son errores reales:** son el mensaje de la venta rechazada que quedó guardado en la sesión y se mostró en el request siguiente.
- **Auto-ajustes por encima de lo pedido.** Salieron 57 % contra el ≥ 15 % pedido. Además del 17 % forzado a propósito, los quiebres naturales de stock entre reposiciones generaron más. El inventario quedó **más** estresado de lo pedido.
- **Ráfagas más chicas que el rango pedido.** Las de la generación fueron de 29–77 ventas porque se limitaron a la cantidad de ventas del turno (~55 por día). Los lotes de **50 y 100** se midieron explícitamente en el benchmark (secciones 4 y 5).

---

## 4. Resultados

### Consultas SQL y latencia a CPU completa (línea de base, sin límites)

| Endpoint | Queries | p50 SQLite (ms) | p95 SQLite (ms) | p50 Postgres (ms) | p95 Postgres (ms) |
|---|---:|---:|---:|---:|---:|
| `GET /pos/` | 26 | 255 | 297 | 268 | 325 |
| `GET /pos/api/catalog/` | 5 | 36,4 | 95,3 | 27,9 | 89,6 |
| `POST /pos/ (venta 4 ítems)` | 78 | 107 | 147 | 136 | 159 |
| `POST /api/sales/sync/ x1` | 75 | 90,5 | 93,2 | 120 | 132 |
| `POST /api/sales/sync/ x50` | 3407 | 4275 | 4340 | 5550 | 6006 |
| `POST /api/sales/sync/ x100` | 6805 | 8487 | 8832 | 11341 | 11441 |
| `GET /finance/close/ (arqueo ciego)` | 16 | 379 | 436 | 388 | 432 |
| `POST /finance/close/ (cierre ciego)` | 28 | 64,3 | 64,3 | 65,5 | 65,5 |
| `GET /finance/treasury/` | 30 | 376 | 393 | 375 | 479 |
| `GET /products/bi/?period=month` | 25 | 156 | 164 | 210 | 230 |
| `GET /products/bi/?period=all` | 25 | 352 | 352 | 289 | 303 |
| `GET /finance/fiscal-reports/ (mes actual)` | 13 | 986 | 1066 | 793 | 867 |
| `GET /finance/fiscal-reports/ (export xlsx)` | 7 | 1016 | 1102 | 780 | 896 |
| `GET / (dashboard)` | 29 | 1640 | 1648 | 316 | 365 |
| `GET /finance/profit/` | 18 | 60,3 | 60,5 | 82,8 | 83,0 |
| `GET /products/ (listado)` | 13 | 489 | 600 | 462 | 550 |
| `GET /pos/history/` | 13 | 16717 | 17258 | 15082 | 15234 |
| `GET /products/api/barcode/ (balanza)` | 7 | 8,3 | 8,9 | 16,5 | 18,1 |
| `GET /finance/ (caja chica)` | 37 | 745 | 754 | 324 | 330 |

### Latencia bajo los límites de cada servidor (ms, HTTP real contra gunicorn)

| Endpoint | render p50 / p95 / p99 | koyeb p50 / p95 / p99 | pythonanywhere p50 / p95 / p99 |
|---|---:|---:|---:|
| `GET /pos/` | 2692 / 3292 / 3449 | 2799 / 3556 / 3653 | 2248 / 2515 / 2573 |
| `GET /pos/api/catalog/` | 248 / 825 / 966 | 402 / 694 / 772 | 348 / 847 / 968 |
| `POST /pos/ (venta 4 ítems)` | 1442 / 1746 / 1803 | 753 / 935 / 988 | 636 / 679 / 681 |
| `POST /api/sales/sync/ x1` | 1397 / 1821 / 1880 | 658 / 841 / 879 | 510 / 554 / 562 |
| `POST /api/sales/sync/ x50` | 30031 / 30032 / 30032 ⚠ 3/3 fallas | 28709 / 28869 / 28883 | 22213 / 22286 / 22293 |
| `POST /api/sales/sync/ x100` | 30031 / 30031 / 30031 ⚠ 2/2 fallas | 30031 / 30031 / 30031 ⚠ 2/2 fallas | 30032 / 30032 / 30032 ⚠ 2/2 fallas |
| `GET /finance/close/ (arqueo ciego)` | 1100 / 24279 / 28881 ⚠ 1/5 fallas | 3102 / 14427 / 14993 | 2799 / 13460 / 15572 |
| `POST /finance/close/ (cierre ciego)` | 26656 / 26656 / 26656 | 12963 / 12963 / 12963 | 20560 / 20560 / 20560 |
| `GET /finance/treasury/` | 3093 / 3340 / 3387 | 3593 / 3680 / 3695 | 2798 / 2897 / 2897 |
| `GET /products/bi/?period=month` | 686 / 885 / 911 | 1750 / 1798 / 1799 | 1445 / 1494 / 1495 |
| `GET /products/bi/?period=all` | 1027 / 1095 / 1101 | 3703 / 3786 / 3794 | 3100 / 3189 / 3197 |
| `GET /finance/fiscal-reports/ (mes actual)` | 7056 / 8021 / 8150 | 10555 / 10984 / 10994 | 8200 / 9065 / 9173 |
| `GET /finance/fiscal-reports/ (export xlsx)` | 8298 / 8837 / 8885 | 10448 / 10669 / 10688 | 9001 / 9455 / 9495 |
| `GET / (dashboard)` | 1349 / 1403 / 1404 | 16997 / 17084 / 17095 | 14001 / 14187 / 14199 |
| `GET /finance/profit/` | 504 / 564 / 570 | 697 / 787 / 795 | 598 / 599 / 599 |
| `GET /products/ (listado)` | 4702 / 4875 / 4899 | 5251 / 6067 / 6176 | 4000 / 4182 / 4194 |
| `GET /pos/history/` | 30031 / 30033 / 30033 ⚠ 4/4 fallas | 30031 / 30032 / 30032 ⚠ 4/4 fallas | 30031 / 30033 / 30033 ⚠ 4/4 fallas |
| `GET /products/api/barcode/ (balanza)` | 149 / 198 / 198 | 194 / 264 / 291 | 99,9 / 101 / 102 |
| `GET /finance/ (caja chica)` | 1247 / 1635 / 1684 | 6348 / 6502 / 6502 | 5497 / 5939 / 5988 |

### CPU consumida por request (ms de CPU dentro del cgroup)

| Endpoint | render | koyeb | pythonanywhere |
|---|---:|---:|---:|
| `GET /pos/` | 280 | 298 | 276 |
| `GET /pos/api/catalog/` | 37,0 | 46,7 | 53,4 |
| `POST /pos/ (venta 4 ítems)` | 150 | 77,2 | 75,3 |
| `POST /api/sales/sync/ x1` | 148 | 68,0 | 61,7 |
| `POST /api/sales/sync/ x50` | 3004 | 2776 | 2654 |
| `POST /api/sales/sync/ x100` | 3001 | 2960 | 3606 |
| `GET /finance/close/ (arqueo ciego)` | 693 | 718 | 652 |
| `POST /finance/close/ (cierre ciego)` | — | — | — |
| `GET /finance/treasury/` | 308 | 356 | 337 |
| `GET /products/bi/?period=month` | 65,5 | 174 | 170 |
| `GET /products/bi/?period=all` | 64,6 | 374 | 373 |
| `GET /finance/fiscal-reports/ (mes actual)` | 729 | 1048 | 1011 |
| `GET /finance/fiscal-reports/ (export xlsx)` | 829 | 1045 | 1080 |
| `GET / (dashboard)` | 119 | 1698 | 1682 |
| `GET /finance/profit/` | 51,2 | 69,9 | 69,7 |
| `GET /products/ (listado)` | 476 | 548 | 482 |
| `GET /pos/history/` | 2960 | 2995 | 3605 |
| `GET /products/api/barcode/ (balanza)` | 15,5 | 16,6 | 12,1 |
| `GET /finance/ (caja chica)` | 131 | 632 | 671 |

### Memoria del contenedor (MB)

| Perfil | Límite | Inicial (ocioso) | Promedio | Pico (cgroup) | Pico RSS sumado | OOM kills | Arranque en frío | Login (PBKDF2) p50 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Render Free + Neon/Supabase Postgres | 512M | 85,7 | 87,4 | 202 | 246 | 0 | 14,8 s | 11696 ms |
| Koyeb Nano / Fly.io (SQLite en disco efímero) | 512M | 153 | 148 | 247 | 317 | 0 | 27,9 s | 11605 ms |
| PythonAnywhere Free / Oracle Micro (1 GB, SQLite) | 1G | 83,6 | 94,2 | 168 | 207 | 0 | 12,3 s | 9715 ms |

### Concurrencia: 2 a 5 cajeros sincronizando y vendiendo en el mismo segundo

| Perfil | Cajeros | Ventas enviadas | Confirmadas al cliente | Grabadas en la base | p95 (ms) | Errores HTTP | UUID compartido (filas) | Stock negativo |
|---|---:|---:|---:|---:|---:|---|---:|---:|
| render | 2 | 110 | 7.3% | 48.6% | 30032 | timeout: 4 | 1 | 0 |
| render | 3 | 165 | 3.6% | 43.3% | 30036 | timeout: 12 | 1 | 0 |
| render | 4 | 220 | 0.5% | 41.1% | 30034 | timeout: 23 | 1 | 0 |
| render | 5 | 275 | 0.0% | 31.8% | 30037 | timeout: 30 | 1 | 0 |
| koyeb | 2 | 110 | 4.5% | 26.6% | 30036 | timeout: 4, 500: 3 | 1 | 0 |
| koyeb | 3 | 165 | 4.8% | 23.2% | 30032 | timeout: 5, 500: 5 | 1 | 0 |
| koyeb | 4 | 220 | 2.7% | 19.2% | 30034 | timeout: 12, 500: 6 | 1 | 0 |
| koyeb | 5 | 275 | 4.4% | 21.2% | 30038 | timeout: 18 | 1 | 0 |
| pythonanywhere | 2 | 110 | 54.5% | 100.0% | 25215 | timeout: 1 | 1 | 0 |
| pythonanywhere | 3 | 165 | 37.6% | 100.0% | 30032 | timeout: 5 | 1 | 0 |
| pythonanywhere | 4 | 220 | 28.2% | 100.0% | 30032 | timeout: 11 | 1 | 0 |
| pythonanywhere | 5 | 275 | 23.3% | 100.0% | 30036 | timeout: 15 | 1 | 0 |

### Registro del servidor

| Perfil | `database is locked` | WORKER TIMEOUT | Workers reiniciados | CPU total (s) | CPU estrangulada (s) |
|---|---:|---:|---:|---:|---:|
| render | 0 | 23 | 22 | 118.6 | 958.3 |
| koyeb | 384 | 20 | 20 | 111.3 | 1375.5 |
| pythonanywhere | 0 | 6 | 6 | 113.3 | 793.3 |


**Cómo leer las tablas:**
- "⚠ n/m fallas" = de m intentos, n terminaron en timeout de 30 s o con la conexión cortada por gunicorn al matar el worker.
- "Confirmadas al cliente" = ventas cuya respuesta llegó al cajero. "Grabadas en la base" = ventas que realmente quedaron registradas.
- La memoria del cgroup (`memory.current`) es la que cuenta para el OOM killer. La "suma de RSS" cuenta dos veces las páginas compartidas entre el proceso master de gunicorn y sus workers.
- `POST /finance/close/` se midió una sola vez, justo después de los timeouts de `/pos/history/`. Su latencia (13–27 s) **incluye esperar el reinicio del worker**. Su costo real es de 28 consultas y 64 ms a CPU completa, unos 0,6–0,7 s con 0,1 de CPU. Lo mismo explica el p95 de 14–24 s de `GET /finance/close/`: su p50 (1,1–3,1 s) es el valor representativo.

---

## 5. Análisis por servidor

### 5.1 Render Free + Neon/Supabase (PostgreSQL) — 🟡

**RAM:** 86 MB en reposo, 87 MB de promedio y **202 MB de pico** (de 512). Margen amplio: entraría un segundo worker.

**CPU:** **es el cuello de botella.** Con PostgreSQL cada venta cuesta el doble de CPU que con SQLite: **~148 ms contra ~68 ms**. Son ~75 consultas y cada una pasa por psycopg y la red, y con 0,1 de CPU ese tiempo de cliente pesa. Una venta online tarda 1,4 s (p50), aceptable para un cajero. Pero:

- **Lote de 50 (el `SYNC_BATCH_SIZE` real de `static/js/pos-offline.js:19`): 3/3 timeouts.** Hacen falta ~7,5 s de CPU y el worker solo dispone de 3 s en 30 s. **La sincronización offline, tal como está, nunca completa un lote en Render Free.**
- **Concurrencia de 2 a 5 cajeros:** solo el 0–7 % de las ventas recibió confirmación y se **grabó el 32–49 %**. Cada vez que gunicorn mata el worker (23 veces en la corrida) se pierde el resto del lote. Durante unos 15 s de reinicio **nadie puede vender**, y el POS online pasa las ventas a la cola offline porque corta a los 10 s (`SALE_TIMEOUT_MS`). Esa cola vuelve a sincronizar en lotes de 50, que vuelven a fallar: es un **círculo vicioso**.
- **No se pierde nada:** lo grabado no se duplica (el `client_uuid` responde `duplicate`) y lo pendiente se reintenta cada 30 s. Pero el sistema queda atascado mientras haya cola.
- **Lo que anda bien:** el BI (0,7–1 s), el Dashboard (1,3 s) y Caja Chica (1,2 s) son **mucho más rápidos que en SQLite**. PostgreSQL resuelve en forma nativa los filtros `__date` que en SQLite van por una función Python (ver 6.4).
- **Spin-down:** tras 15 min sin uso, el primer request paga el arranque de la plataforma más **14,8 s de arranque de Django**. Más 11,7 s de login si la sesión venció.
- **Red:** se emularon 2 ms por consulta (Neon en la misma región). Si Neon queda en otra región (20–40 ms), cada venta suma **1,5–3 s solo de red**, por sus ~75 consultas.

### 5.2 Koyeb Nano / Fly.io (SQLite en disco efímero) — 🔴

- **RAM:** 153 MB en reposo y **247 MB de pico** (2 workers). Entra en 512 MB.
- **`database is locked`: 384.** Con 2 procesos escribiendo, SQLite bloquea la base entera. Uno espera los 5 s del timeout por defecto mientras el otro (con 0,1 de CPU) no termina su transacción. El resultado:
  - dentro del lote, la vista `sync_sales` atrapa el error y responde `error` para esa venta, que vuelve a la cola del equipo;
  - en las ventas online sale un **HTTP 500** (14 en la corrida).
- **Concurrencia:** se grabó apenas el **19–27 %** de las ventas, el peor resultado de los tres perfiles.
- **Disco efímero:** en Koyeb/Fly sin volumen, cada redeploy o reinicio de la instancia **reemplaza la base SQLite por la del repositorio**. Se pierden todas las ventas desde el último deploy. Esto solo ya lo descarta para producción, salvo con un volumen persistente (Fly Volumes) o una base externa.
- Con 1 solo worker los bloqueos desaparecerían, como en el perfil PythonAnywhere, pero el problema del disco sigue.

### 5.3 PythonAnywhere Free / Oracle Micro (1 GB, SQLite, 1 worker) — 🟢/🟡

- **RAM:** 84 MB en reposo y **168 MB de pico** de 1 GB. Sobra.
- **Sin bloqueos:** con 1 worker no hay escrituras simultáneas, así que hubo 0 `database is locked`.
- **Concurrencia: se grabó el 100 % de las ventas** en todas las rondas. Los timeouts que vio el cliente (23–54 % confirmadas) se deben a **la cola**: los requests esperan su turno detrás de los otros cajeros. El trabajo nunca se cortó a la mitad, porque cada lote de 50 tarda 22 s, por debajo de los 30 s, y el worker no muere.
- **Lote de 50: 22,2 s (p50)**, en el límite. **Lote de 100: siempre timeout.**
- **Más lento que Render en lecturas:** Dashboard 14 s, Caja Chica 5,5 s y BI completo 3,1 s, por los filtros `__date`/`__month` de SQLite (6.4).
- **Condiciones del plan:**
  - En **Oracle Cloud Micro** el disco es persistente y hay 1 GB. Es la opción técnicamente más sólida de las gratuitas probadas.
  - En **PythonAnywhere Free** hay que confirmar las condiciones vigentes: renovación periódica de la app gratuita, acceso a internet saliente restringido (afecta al SMTP de los reportes por mail) y cuota de CPU.

---

## 6. Cuellos de botella exactos

Ordenados por impacto. **Ninguno se corrigió:** la regla de §24.1 prohíbe tocar el sistema durante el benchmark.

### 6.1 `/pos/history/` sin paginación — `sales/views.py:331` 🔴

```python
sales = Sale.objects.select_related(...).prefetch_related('payments__payment_method').order_by('-fecha_hora')
return render(request, 'sales/sale_list.html', {'sales': sales})
```

- Arma **9.998 filas → 25 MB de HTML**.
- El SQL tarda 97 ms; **los 16,8 s restantes son el render de la plantilla.**
- Falla 4/4 veces en los 3 servidores y cada intento **mata el worker** (el sistema queda caído ~15 s).
- Crece en forma lineal: con un año de ventas tardaría el doble.

**Corrección sugerida:** `Paginator` de 50 por página, más un filtro por fecha.

### 6.2 Sincronización offline: ~68–75 consultas y 55–150 ms de CPU por venta 🔴

Desglose de `sales/services.py:create_sale` para una venta de 4 ítems:

- **Promociones** (`_apply_server_promotions`, líneas 37–57): por cada ítem y cada promoción activa ejecuta `promo.products.filter(...).exists()` y `promo.categories.filter(...).exists()`. Con 4 promos y 4 ítems son **hasta 32 consultas** solo para eso.
- **Señal `pre_save` de `Product`** (`products/signals.py`, `log_price_change`): en cada `product.save()` de `apply_stock_for_sale` hace un `SELECT` extra de precio y costo. Es **1 consulta más por ítem**.
- Por ítem además: `select_for_update`, `SaleDetail`, `UPDATE` de stock, `InventoryMovement OUT` y, si falta stock, un `AUTO_ADJUST_IN`.
- Por venta: `parse_payments` se ejecuta **dos veces** (validación temprana y real); la señal `post_save` de `Sale` crea un `ActivityLog` y guarda al cliente para sumar puntos; y cada venta del lote abre su propio savepoint.
- Tamaño de lote del cliente: **`SYNC_BATCH_SIZE = 50`** (`static/js/pos-offline.js:19`). Con 0,1 de CPU, 50 ventas necesitan **22–29 s en SQLite y ~75 s en Render+Postgres**.

**Correcciones sugeridas:**
1. Bajar `SYNC_BATCH_SIZE` a 10. Es el cambio más barato y saca a Render del círculo vicioso.
2. Precargar una sola vez por venta los IDs de productos y categorías de cada promoción y resolver en memoria. Ahorra hasta 32 consultas por venta.
3. Usar `Product.objects.filter(pk=...).update(stock=F('stock') - qty)` para el stock, o pasar `update_fields`, y evitar el `SELECT` de la señal cuando no cambian precio ni costo.

### 6.3 `GET /pos/` (2,2–2,8 s) y `/products/` (4–5 s) 🟡

- `sales/views.py:95-122`: la pantalla del POS vuelca al HTML los 450 productos, los 201 clientes y todos los `ProductPrice`. Son 280 ms de CPU, ~2,8 s con 0,1 de CPU, y se paga cada vez que el cajero recarga.
- `/products/` dibuja los 450 productos **dos veces** (`product_list.html` líneas 125 y 222: tabla y tarjetas móviles), sin paginar.

### 6.4 Filtros `__date`, `__month` y `__year` en SQLite — Dashboard 14–17 s 🟡

- Con `USE_TZ=True`, SQLite resuelve `fecha_hora__date=today` llamando a la función Python `django_datetime_cast_date(...)` **fila por fila**.
- La consulta más lenta del Dashboard es `InventoryMovement.objects.filter(movement_type='AUTO_ADJUST_IN', date__date=today)` (`core/views.py:232`): **0,85 s a CPU completa** sobre 46.600 movimientos, unos 8,5 s con 0,1 de CPU.
- El mismo patrón aparece en `core/views.py:151` (ventas de hoy), en `/finance/` y en `/finance/fiscal-reports/` (`fecha_hora__month`/`__year`).
- En PostgreSQL es nativo: el Dashboard tarda **1,3 s en Render contra 14–17 s en SQLite**.

**Corrección sugerida:** filtrar por rango, con `fecha_hora__gte=inicio_del_día` y `fecha_hora__lt=inicio_del_día_siguiente`, y agregar un índice en `InventoryMovement.date` y `Sale.fecha_hora`.

### 6.5 Reporte fiscal: 7–10,5 s 🟡

`finance/views.py:313` lista **todas** las ventas completadas del mes en el HTML (~1.700). La exportación a xlsx carga pandas y openpyxl: unos 0,8–1,1 s de CPU. Entra en 30 s hoy, pero crece con el volumen mensual.

### 6.6 Login: 10–12 s 🟢

Es PBKDF2 (el hasher por defecto de Django) con el 10–12 % de una CPU. Es seguro y se paga una vez por sesión. **No se recomienda bajar las iteraciones.** Conviene que las sesiones duren el turno completo.

### 6.7 Configuración de gunicorn 🟡

- Con **1 worker sync**, un solo request lento (historial, lote de 50, reporte) **bloquea a todos los cajeros**.
- Si supera los 30 s, gunicorn mata el worker y el reinicio cuesta **12–28 s** (el arranque en frío medido). En la corrida de Render hubo 22 reinicios.
- Con SQLite **no** conviene subir workers (ver 5.2). Con PostgreSQL sí se puede, porque la RAM alcanza para 2 workers (~300–350 MB), aunque con 0,1 de CPU el beneficio es limitado.

---

## 7. Integridad bajo concurrencia (lo que salió bien)

| Verificación | render | koyeb | pythonanywhere |
|---|---|---|---|
| `client_uuid` compartido por 2 cajeros a la vez → filas en la base | 1 en las 4 rondas ✅ | 1 en las 4 rondas ✅ | 1 en las 4 rondas ✅ |
| Productos con stock negativo tras 4 rondas con los mismos 3 productos | 0 ✅ | 0 ✅ | 0 ✅ |
| Ventas grabadas a medias (cabecera sin detalle) | no se observaron: cada venta va en su propio savepoint ✅ | idem ✅ | idem ✅ |
| Reintento de una venta ya grabada | responde `duplicate` y no se repite ✅ | idem ✅ | idem ✅ |

El diseño de SPEC-SEC-QA-19 (un savepoint por venta, idempotencia por UUID) y los `select_for_update` sobre producto, cliente y caja **se comportaron correctamente aun con workers muertos a mitad de lote**. El problema es de **capacidad**, no de consistencia.

---

## 8. Recomendaciones por impacto

Ninguna está implementada: requieren aprobación, porque cambian el sistema.

| # | Cambio | Dónde | Efecto esperado |
|---|---|---|---|
| 1 | Paginar el historial de ventas (50 por página + filtro de fechas) | `sales/views.py:331` y `templates/sales/sale_list.html` | De 30 s+ (timeout) a menos de 1 s; deja de matar el worker |
| 2 | `SYNC_BATCH_SIZE` de 50 a 10 | `static/js/pos-offline.js:19` | Cada lote entra en ~6 s (SQLite) o ~15 s (Render); se corta el círculo vicioso |
| 3 | Precargar promociones por venta | `sales/services.py:_apply_server_promotions` | Hasta −32 consultas por venta (≈ −40 % de CPU de sincronización) |
| 4 | Rangos en lugar de `__date`/`__month` + índices en fechas | `core/views.py:151,232`, `finance/views.py:313`, `finance/services.py` | Dashboard en SQLite de 14–17 s a ~2 s |
| 5 | Paginar `/products/` y no dibujar la lista dos veces | `products/views.py:92`, `product_list.html` | De 4–5 s a menos de 1 s |
| 6 | Hosting: PostgreSQL administrado (Neon/Supabase) + Render, o Oracle Micro con SQLite y 1 worker | — | Evita los bloqueos de SQLite y la pérdida de datos por disco efímero |
| 7 | Si el comercio tiene 3 cajas o más: pasar a un plan pago con ≥ 0,5 vCPU | — | La latencia escala casi lineal con la CPU: un lote de 50 en Render bajaría de ~75 s a ~15 s (estimación, no medido) |

---

## 9. Limitaciones del ensayo

- **La CPU compartida se emuló con `CPUQuota` del cgroup:** es una cuota dura de 10–12 %. Algunas plataformas permiten ráfagas por encima de la cuota (créditos de CPU), así que los números reales podrían ser algo mejores. Este resultado es el **escenario conservador**.
- **La red app→base se emuló con 2 ms fijos por consulta.** No se emularon pérdida de paquetes, TLS ni el *autosuspend* de Neon, que suma un arranque en frío de la base de unos segundos.
- **Del spin-down de Render solo se midió el arranque de Django (14,8 s).** El tiempo propio de la plataforma para levantar el contenedor no está incluido.
- **El hardware anfitrión es un equipo local de 2 núcleos.** Las cuotas de CPU son relativas a ese núcleo.
- **Las condiciones comerciales de cada plan gratuito pueden cambiar.** Hay que verificarlas antes de decidir.

---

## 10. Cómo reproducir

```bash
# 1) Dataset SQLite (≈ 33 min) o PostgreSQL (≈ 36 min); la base SIEMPRE fuera del repo
STRESS_DB_PATH=/tmp/impulso_stress_test.sqlite3 .venv/bin/python stress/generate_dataset.py --out gen.json
docker run -d --name impulso-stress-pg -e POSTGRES_USER=stress -e POSTGRES_PASSWORD=stress \
  -e POSTGRES_DB=impulso_master -p 127.0.0.1:55432:5432 postgres:16-alpine
STRESS_DATABASE_URL=postgres://stress:stress@127.0.0.1:55432/impulso_master .venv/bin/python stress/generate_dataset.py --out gen_pg.json

# 2) Línea de base (consultas SQL)
STRESS_DB_PATH=/tmp/copia.sqlite3 .venv/bin/python stress/benchmark.py inprocess --out inprocess_sqlite.json

# 3) Servidores con límites (requiere systemd con cgroups v2 delegados al usuario)
STRESS_MASTER_SQLITE=/tmp/impulso_stress_test.sqlite3 .venv/bin/python stress/benchmark.py server \
  --profile render|koyeb|pythonanywhere --scratch /tmp/stress --out server_<perfil>.json

# 4) Tablas
.venv/bin/python stress/report.py stress/resultados
```

Datos crudos: `stress/resultados/*.json`. Usuarios del dataset: `stress_admin1-2`, `stress_manager1-2`, `stress_cashier1-6`, todos con la contraseña `Stress-2026!`.

---

## 11. Bugs funcionales detectados (auditoría posterior del dataset)

Para encontrarlos se cruzaron los saldos con sus libros contables y se recalcularon los cierres sobre los 6 meses generados. Después se reprodujo cada caso con requests reales sobre una copia de la base.

**Lo que está consistente:** el saldo de Caja Grande coincide con su libro, el de cada cliente con su cuenta corriente y el de cada proveedor con sus movimientos. Los pagos de cada venta completada suman exactamente su total, no hay stock negativo, y cada turno abre con el fondo que dejó el anterior y rinde exactamente lo declarado menos ese fondo.

| # | Severidad | Bug | Dónde | Evidencia |
|---|---|---|---|---|
| 1 | 🔴 Alta | **Cualquier cajero puede canjear los puntos de "Consumidor Final" sin elegir cliente.** La señal suma puntos al cliente por defecto en cada venta sin cliente, y `create_sale` permite canjear contra ese cliente. | `sales/signals.py:19-22` y `sales/services.py:376-380` | En 6 meses "Consumidor Final" juntó **210.179 puntos (= $210.179 de descuento)**. Reproducido: un producto de $6.009,84 se cobró **$1,84** sin cliente. |
| 2 | 🟠 Media | **Pago doble a proveedores.** Pagar una OC como `PAID` descuenta el total de la orden aunque la deuda ya se haya cubierto con pagos "a cuenta" desde Caja Grande. Nada lo impide. | `products/views.py:507` y `suppliers/services.py:register_supplier_payment` | 4 proveedores terminaron con **saldo negativo** (hasta **−$473.954**): plata pagada de más. |
| 3 | 🟠 Media | **Un cobro a un cliente puede superar su deuda** y deja el saldo negativo, aunque el campo tiene `MinValueValidator(0)`. | `customers/views.py:90` | Reproducido: deuda de $1.156,07 → pago de $51.156,07 → saldo **−$50.000**. |
| 4 | 🟠 Media | **Anular un apartado cuya seña se cobró en un turno anterior.** No se registra la devolución de la seña en la caja actual, y el detalle por medio de pago del turno ya cerrado **cambia en forma retroactiva**, porque `session_sale_payments` excluye las ventas anuladas. | `sales/services.py:cancel_sale` y `finance/services.py:session_sale_payments` | **16 de 180** turnos cerrados ya no cuadran al recalcularlos. Ejemplo: turno #15 con esperado $663.115,65 y recalculado $653.222,58 (la seña de $9.893,07 de la venta #792, anulada al día siguiente). Requiere una decisión de negocio: ¿la seña se devuelve o se retiene? |
| 5 | 🟡 Baja | **Anular una venta no descuenta los puntos que ganó.** Además, los apartados suman puntos al crearse, aunque nunca se paguen. | `sales/services.py:267` (solo revierte los canjeados) y `sales/signals.py:19` | 17 ventas anuladas dejaron 469 puntos regalados. Reproducido: 496 → 502 → 502 tras anular. |
| 6 | 🟡 Baja | **Los mensajes de las ventas por AJAX se acumulan** y aparecen después en otra pantalla. El POS no recarga, pero `pos_view` igual llama a `messages.*`. | `sales/views.py:78-87` | Reproducido: al abrir `/customers/` aparecieron "Venta #9999 registrada", "Venta #10000 registrada" y "Error: El carrito está vacío". |
| 7 | 🟢 Mínima | **`SaleDetail.save()` recalcula el subtotal sin redondear** y pisa el subtotal ya redondeado por el servicio. | `sales/models.py:90` | 49 ventas en las que la suma de los renglones difiere del total por centavos (p. ej. 2,155 kg × $12.991 = 27.995,605). |

Los problemas de rendimiento que se comportan como bugs están en la sección 6: el historial sin paginar, el lote de sincronización de 50 y los filtros `__date` en SQLite.
