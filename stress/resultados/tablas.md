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
