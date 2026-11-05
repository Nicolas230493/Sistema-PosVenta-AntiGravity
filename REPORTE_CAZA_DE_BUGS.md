# REPORTE DE CAZA DE BUGS — SPEC-AUDIT-26

Fecha: 04/11/2026 · Rama: `spec-26-audit` · Herramienta: `python manage.py audit_system_bugs`

## Resumen

- **0 CRÍTICOS.** No hay fugas de permisos: el Cajero no abre Caja Grande, Usuarios, Ganancia Neta,
  Reportes Fiscales ni cambia precios, y ninguna ruta da 500 con ninguno de los 4 perfiles (92 rutas × 4).
  La sincronización offline es idempotente: el mismo lote enviado 3 veces no duplica ventas, pagos ni stock.
- **Datos reales sanos.** En `db.sqlite3` y en una copia de la base demo (2.391 ventas, 45 turnos,
  275 movimientos de Caja Grande, 8.688 renglones) no aparece ningún descuadre contable ni de stock.
- **6 ALTOS: todos son bugs de código, no de datos.** Se agrupan en tres problemas:
  1. **El POS calcula el total distinto que el servidor** (`L1-PROMO-PARIDAD`, `L5-PROMO-RECHAZO`).
     El JS solo aplica promos PERCENT por producto. Ignora las promos por categoría, por día y 2x1, que el
     servidor sí aplica. Con un solo medio de pago se cobra el total de pantalla y se registra otro, así
     que el arqueo da sobrante. Con pago mixto o seña la venta se rechaza, y si era offline queda trabada.
  2. **Pesables que no son kg** (`L2-UNIDADES-JS`, `L2-BALANZA-PARIDAD`, `L2-UNIDADES`).
     El POS trata como fraccionable solo `'kg'`. Litros y metros se redondean a enteros, y una etiqueta
     de balanza en gramos sobre un producto en litros carga 500 unidades. En el servidor falta `'m'`
     en `_item_quantity`.
  3. **Las devoluciones no mueven la caja** (`L1-DEVOLUCION-CAJA`). Devolver una venta cobrada en
     efectivo no registra la salida de dinero, así que el cierre da faltante. Hay problemas relacionados
     de severidad MEDIO/BAJO: se reintegra precio × cantidad sin descontar el descuento, la deuda del
     cliente puede quedar negativa y los puntos no se descuentan.

### Decisiones que necesitan al dueño (no se corrigió nada)
- `L4-STAFF-ONLY`: 14 pantallas (Categorías, BI, Backup, Órdenes de compra, Etiquetas, borrados) usan
  `@staff_member_required`. Solo las abre el superusuario: un Administrador o Encargado creado desde
  Gestión de Usuarios va al login del admin de Django. ¿Pasan a `@manager_required` / `@admin_required`?
- `L4-ALTA-PRECIO`: el Cajero puede dar de alta un producto con precio desde el escáner (pendiente del 24-10).
- `L4-CAJERO-GESTION`: el Cajero abre ajuste de stock, compras, exportaciones y kardex.
- `L5-INACTIVO`: se aceptan ventas de productos desactivados (bien en offline; dudoso en el POS online).
- `L1-DEVOLUCION-CAJA`: ¿la devolución reintegra en efectivo, al medio original o como saldo a favor?

### Alcance y límites
- Lo que toca datos reales solo **lee**. Las pruebas que escriben (matriz de roles, sync, stock,
  Ganancia Neta) corren en una **base temporal** con migraciones, que se borra al terminar.
- La concurrencia real (varios equipos a la vez) no se prueba en SQLite: para eso está `stress/` sobre PostgreSQL.
- Escaneos estáticos por heurística: `|unlocalize`, selectores JS sin elemento, `{% url %}`, `fetch()`
  y truncamientos. Hoy no dan falsos positivos en este código.

## Cómo usar la herramienta

```
python manage.py audit_system_bugs                       # las 5 capas (~10 s)
python manage.py audit_system_bugs --layers 1,2 --no-sandbox   # solo datos y código, sin base temporal
python manage.py audit_system_bugs --markdown REPORTE.md --json hallazgos.json
python manage.py audit_system_bugs --fail-on MEDIO        # código de salida 1 si hay MEDIO o peor
```
Salida: 0 = nada con severidad ≥ `--fail-on` (por defecto ALTO); 1 = hay hallazgos; 2 = falló el auditor.
En producción: `DATABASE_URL=... python manage.py audit_system_bugs --no-sandbox` (solo lectura).
La base temporal necesita permiso CREATEDB en PostgreSQL.

---


| Severidad | Hallazgos |
|---|---|
| CRÍTICO | 0 |
| ALTO | 6 |
| MEDIO | 9 |
| BAJO | 9 |

## ALTO

| # | Capa | Código | Hallazgo | Archivo:línea | Cómo reproducir | Corrección recomendada |
|---|---|---|---|---|---|---|
| 1 | 1 | `L1-DEVOLUCION-CAJA` | **Las devoluciones en efectivo no salen de la caja**<br>Tras devolver $18000.00 de una venta cobrada en efectivo, el efectivo esperado del turno sigue en $20000.00. El dinero que se entrega al cliente aparece como faltante al cerrar. | `sales/views.py:386` | Abrir caja, vender en efectivo, devolver desde Historial y cerrar la caja: el arqueo da faltante. | Registrar un CashExpense KIND_REFUND por la parte en efectivo (como cancel_sale) o preguntar el medio de reintegro. |
| 2 | 1 | `L1-PROMO-PARIDAD` | **El total que muestra el POS no coincide con el que registra el servidor**<br>tipos que el POS no calcula: DAY_DISCOUNT, FIXED_QTY; el POS ignora las promociones por categoría (category_ids). El cajero cobra el total de pantalla, pero la venta se guarda con el total del servidor (con la promo): la diferencia aparece como sobrante en el arqueo. Con pago mixto o seña el servidor rechaza la venta ("La suma de los pagos debe ser igual al total") y, si era offline, queda trabada en la cola para siempre. | `templates/sales/pos.html:595` | Crear una promo PERCENT por categoría (o un 2x1) vigente, vender un producto de esa categoría en el POS y comparar el total de pantalla con el ticket. | Portar _apply_server_promotions a JS (categorías, DAY_DISCOUNT, FIXED_QTY) o pedir el total al servidor antes de cobrar. |
| 3 | 2 | `L2-BALANZA-PARIDAD` | **El POS (JS) y el servidor leen distinto la misma etiqueta de balanza**<br>producto en litros con etiqueta de peso: servidor 0.500 / POS 500 | `templates/sales/pos.html:486` | Escanear en el POS una etiqueta de peso de un producto en litros: el carrito toma 500 unidades en lugar de 0,500. | Usar el mismo criterio de 'fraccionable' que Product.is_fractional (data-fractional en el botón del producto). |
| 4 | 2 | `L2-UNIDADES` | **Lista de unidades pesables incompleta**<br>Usa ['kg', 'litro', 'lt']; Product.FRACTIONAL_UNITS = ['kg', 'litro', 'lt', 'm']. Faltan ['m']. | `sales/services.py:97` | Vender un producto con unidad 'm' y cantidad fraccionaria. | Usar Product.FRACTIONAL_UNITS (o product.is_fractional) en lugar de una lista propia. |
| 5 | 2 | `L2-UNIDADES-JS` | **El POS trata como pesable solo la unidad 'kg'**<br>9 comparaciones `unit === 'kg'`. Productos en litros o metros (litro, lt, m) se redondean a enteros (Math.round) y una etiqueta de balanza en gramos se toma como unidades. | `templates/sales/pos.html:486` | Agregar al carrito un producto 'litro' y escribir 0,5 en la cantidad: queda 1 (o se borra la línea con 0,4). | Exponer data-fractional en cada producto (product.is_fractional) y usarlo en lugar de `unit === 'kg'`. |
| 6 | 5 | `L5-PROMO-RECHAZO` | **Una venta offline con promo por categoría y pago mixto nunca se sincroniza**<br>El servidor responde: "La suma de los pagos ($1500.00) debe ser igual al total de la venta ($1350.00).". El error es permanente: la venta queda en la cola del equipo para siempre. | `templates/sales/pos.html:595` | Promo PERCENT por categoría vigente; vender sin conexión con pago Efectivo + Débito; reconectar. | Ver L1-PROMO-PARIDAD: el POS debe calcular las mismas promociones que el servidor. |

## MEDIO

| # | Capa | Código | Hallazgo | Archivo:línea | Cómo reproducir | Corrección recomendada |
|---|---|---|---|---|---|---|
| 1 | 1 | `L1-DEVOLUCION-CC` | **Devolver una venta fiada ya pagada deja la deuda del cliente en negativo**<br>Saldo final del cliente: $-1500.00. | `sales/views.py:466` | Fiar una venta, registrar el pago total del cliente y luego devolver la venta. | Descontar como máximo el saldo deudor actual; el resto es reintegro en efectivo o saldo a favor explícito. |
| 2 | 1 | `L1-DEVOLUCION-MONTO` | **La devolución reintegra más de lo que el cliente pagó**<br>Venta de $17000.00 (con $1000 de descuento): la devolución total registra $18000.00. Se usa precio × cantidad sin prorratear descuentos, puntos ni recargos. | `sales/views.py:432` | Vender con descuento manual, devolver todo y comparar SaleReturn.total_amount con Sale.total_amount. | Prorratear (total_amount / Σ subtotales) y topear la devolución en lo cobrado. |
| 3 | 2 | `L2-BALANZA` | **Etiqueta de balanza aceptada indebidamente: producto por unidad con etiqueta de peso**<br>Código 2000123005003 → cantidad 500. | `products/barcodes.py:51` | products.barcodes.parse_scale_barcode('2000123005003', 5, 'peso') + scale_quantity(producto unidad). | Una etiqueta de peso sobre un producto por unidad no debería aceptarse (hoy interpreta los gramos como unidades). |
| 4 | 2 | `L2-INPUT-ENTERO` | **Campo de cantidad sin `step`: el navegador solo acepta enteros**<br>`<input type="number" name="quantity" id="quantity-input" class="form-control text-center fw-bold num" value="1" min="1">` | `templates/products/stock_entry_scanner.html:31` | Escribir 2,5 en el campo y enviar: el navegador lo rechaza ("ingrese un valor válido"). | Agregar step="0.001" (o el paso de la unidad) y min="0.001". |
| 5 | 2 | `L2-TRUNCA` | **parseInt() dentro de una función de cantidad**<br>`function adjustQty(val) {` | `templates/products/stock_entry_scanner.html:57` | Cargar una cantidad fraccionaria (p. ej. 0,750 kg o 1,5 l) en la pantalla correspondiente. | El ajuste rápido de cantidad debe respetar los decimales del producto pesable (paso 0.001 o 0.1). |
| 6 | 2 | `L2-TRUNCA` | **Math.round() a entero**<br>`const quantity = item.unit === 'kg' ? Math.round(value * 1000) / 1000 : Math.round(value);` | `templates/sales/pos.html:554` | Cargar una cantidad fraccionaria (p. ej. 0,750 kg o 1,5 l) en la pantalla correspondiente. | Usar Decimal (Python) o Math.round(x * 1000) / 1000 (JS) según la unidad del producto. |
| 7 | 4 | `L4-REGLA-MUERTA` | **RoleAccessMiddleware restringe 'products:business_intelligence', que no existe**<br>Aparece en las líneas 20, 30. La regla nunca se aplica: la ruta real queda protegida solo por el decorador de la vista. | `core/middleware.py:20` |  | Usar el nombre real de la ruta (p. ej. 'products:bi_dashboard') o quitar la regla. |
| 8 | 4 | `L4-STAFF-ONLY` | **Pantallas que solo abre el superusuario (Encargado y Administrador van al login del admin)**<br>14 rutas: /suppliers/1/delete/, /products/1/delete/, /products/1/reactivate/, /products/categories/, /products/categories/new/, /products/categories/1/edit/, /products/categories/1/delete/, /products/admin-tools/backup/, /products/bi/, /products/purchase-orders/, /products/purchase-orders/1/status/, /products/export/labels/ …. Usan @staff_member_required y el rol de Gestión de Usuarios no marca is_staff: el dueño y el encargado ven la pantalla de login del panel de Django. | `products/views.py:36` | Crear un usuario Encargado desde Gestión de Usuarios y abrir Productos → Categorías. | Reemplazar @staff_member_required por @manager_required o @admin_required según la pantalla. |
| 9 | 5 | `EXCEPCION` | **Excepción no controlada: AttributeError**<br>Sincronización offline: error inesperado en la venta 8d1f764c-4999-4be4-9b41-131045354fac → AttributeError: 'str' object has no attribute 'get' | `sales/services.py:491` |  | Un dato inválido debe producir un error de validación con mensaje, no una excepción atrapada por el except genérico. |

## BAJO

| # | Capa | Código | Hallazgo | Archivo:línea | Cómo reproducir | Corrección recomendada |
|---|---|---|---|---|---|---|
| 1 | 1 | `L1-DEVOLUCION-PUNTOS` | **La devolución total no descuenta los puntos que generó la venta**<br>El cliente conserva 1 puntos de una venta devuelta por completo. | `sales/views.py:386` |  | Restar los puntos proporcionales a lo devuelto (como cancel_sale). |
| 2 | 2 | `L2-BALANZA-CERO` | **La lectura de balanza no rechaza: peso 0,000 kg**<br>Código 2000123000008 → cantidad 0.000. resolve_code devuelve el producto con cantidad 0; la venta falla recién al cobrar. | `products/barcodes.py:51` |  | Devolver None (etiqueta inválida) si el peso o importe es 0. |
| 3 | 2 | `L2-BALANZA-TOPE` | **Tope de importe en etiquetas de balanza**<br>Con PLU de 5 dígitos el campo de valor tiene 5 dígitos: importe máximo $99.999 (con 4 dígitos de PLU, $999.999). Un corte más caro no se puede etiquetar por importe. | `products/barcodes.py:41` |  | Documentarlo en la Configuración o usar etiquetas por peso para piezas caras. |
| 4 | 2 | `L2-PACK-ENTERO` | **Promoción por pack solo admite cantidades enteras**<br>Promotion.fixed_qty es IntegerField: un "2x1" sobre un producto por kg se evalúa contra kilos enteros (qty // fixed_qty). | `sales/models.py:154` |  | Aceptable para unidades; documentar que las promos por pack no aplican a pesables o validar la unidad al crearlas. |
| 5 | 2 | `L2-UPC-A` | **Un UPC-A de 12 dígitos no encuentra el producto cargado con su EAN-13 (0 inicial)**<br>Lectores configurados en UPC-A envían 12 dígitos; el producto está guardado con 13. | `products/barcodes.py:62` |  | Si el código tiene 12 dígitos, probar también '0' + código. |
| 6 | 4 | `L4-ALTA-PRECIO` | **Un Cajero puede dar de alta un producto con el precio que quiera**<br>El alta rápida desde el escáner no exige rol. Cambiar precios de productos existentes sí está protegido. | `products/views.py:944` |  | Decidir si el precio inicial también es solo del dueño (pendiente del 24-10). |
| 7 | 4 | `L4-CAJERO-GESTION` | **Pantallas de gestión de inventario abiertas al Cajero**<br>/products/1/movements/, /products/stock-adjust/, /products/export/excel/, /products/export/csv/, /products/export/pdf/, /products/export/excel-advanced/, /products/purchases/, /products/purchases/new/, /products/orders/. No es una fuga de dinero, pero conviene confirmar que el cajero deba importar, ajustar stock o exportar. | `products/views.py` |  | Decidir por pantalla y proteger con @manager_required si corresponde. |
| 8 | 5 | `L5-CAJA-CERRADA-COLA` | **Ventas offline quedan en cola si la caja se cerró antes de sincronizar**<br>El servidor responde "No hay una caja abierta. Abra la caja para registrar ventas." y el equipo la conserva hasta que se abra otra caja. Al abrirla, la venta entra al turno nuevo (con su fecha original), no al turno en que se cobró. | `sales/services.py:259` |  | Avisar en el cierre si hay ventas offline pendientes (o bloquear el cierre hasta sincronizar). |
| 9 | 5 | `L5-INACTIVO` | **Se registran ventas de productos desactivados**<br>create_sale no filtra active=True: la venta offline de un producto desactivado después de cachear el catálogo entra (correcto: la venta ocurrió), pero un POST armado a mano al POS online también la acepta. | `sales/services.py:489` |  | Aceptarlo solo en la sincronización (venta ya hecha) y rechazarlo en el POS online. |

## Matriz de acceso por rol (GET)

| Ruta | Anónimo | Cajero | Encargado | Administrador |
|---|---|---|---|---|
| `dashboard` | 302→login | 200 | 200 | 200 |
| `global_search` | 302→login | 200 | 200 | 200 |
| `cuenta_expirada` | 200 | 200 | 200 | 200 |
| `login` | 200 | 200 | 200 | 200 |
| `logout` | 405 | 405 | 405 | 405 |
| `configuracion` | 302→login | 200 | 200 | 200 |
| `apply_expiry_discount` | 302→login | 302→inicio | 405 | 405 |
| `suppliers:supplier_list` | 302→login | 200 | 200 | 200 |
| `suppliers:supplier_create` | 302→login | 200 | 200 | 200 |
| `suppliers:supplier_remito_entry` | 302→login | 200 | 200 | 200 |
| `suppliers:supplier_remito_entry_pk` | 302→login | 200 | 200 | 200 |
| `suppliers:supplier_update` | 302→login | 200 | 200 | 200 |
| `suppliers:supplier_account` | 302→login | 302→inicio | 200 | 200 |
| `suppliers:supplier_payment` | 302→login | 302→inicio | 405 | 405 |
| `suppliers:supplier_delete` | 302→login | 302→login | 302→login | 302→login |
| `products:product_list` | 302→login | 200 | 200 | 200 |
| `products:product_create` | 302→login | 200 | 200 | 200 |
| `products:product_update` | 302→login | 200 | 200 | 200 |
| `products:product_delete` | 302→login | 302→/pos/ | 302→login | 302→login |
| `products:product_reactivate` | 302→login | 302→login | 302→login | 302→login |
| `products:product_kardex` | 302→login | 200 | 200 | 200 |
| `products:category_list` | 302→login | 302→login | 302→login | 302→login |
| `products:category_create` | 302→login | 302→login | 302→login | 302→login |
| `products:category_update` | 302→login | 302→login | 302→login | 302→login |
| `products:category_delete` | 302→login | 302→/pos/ | 302→login | 302→login |
| `products:inventory_history` | 302→login | 200 | 200 | 200 |
| `products:stock_adjust` | 302→login | 200 | 200 | 200 |
| `products:export_inventory_excel` | 302→login | 200 | 200 | 200 |
| `products:export_inventory_csv` | 302→login | 200 | 200 | 200 |
| `products:export_inventory_pdf` | 302→login | 200 | 200 | 200 |
| `products:export_advanced_excel` | 302→login | 200 | 200 | 200 |
| `products:import_inventory_excel` | 302→login | 302→/products/ | 302→/products/ | 302→/products/ |
| `products:stock_entry_scanner` | 302→login | 200 | 200 | 200 |
| `products:stock_reception` | 302→login | 200 | 200 | 200 |
| `products:barcode_lookup` | 302→login | 200 | 200 | 200 |
| `products:product_quick_create` | 302→login | 405 | 405 | 405 |
| `products:purchase_list` | 302→login | 200 | 200 | 200 |
| `products:purchase_create` | 302→login | 200 | 200 | 200 |
| `products:admin_tools` | 302→login | 302→/pos/ | 302→inicio | 302→login |
| `products:download_backup` | 302→login | 302→login | 302→login | 302→login |
| `products:stock_loss_create` | 302→login | 302→/products/ | 302→/products/ | 302→/products/ |
| `products:bi_dashboard` | 302→login | 302→login | 302→login | 302→login |
| `products:order_assistant` | 302→login | 200 | 200 | 200 |
| `products:purchase_order_list` | 302→login | 302→login | 302→login | 302→login |
| `products:update_purchase_order_status` | 302→login | 302→login | 302→login | 302→login |
| `products:export_labels` | 302→login | 302→login | 302→login | 302→login |
| `products:supplier_ranking` | 302→login | 302→/pos/ | 302→login | 302→login |
| `sales:pos` | 302→login | 200 | 200 | 200 |
| `sales:service_worker` | 200 | 200 | 200 | 200 |
| `sales:pos_catalog` | 302→login | 200 | 200 | 200 |
| `sales:sale_list` | 302→login | 200 | 200 | 200 |
| `sales:sale_return` | 302→login | 302→/pos/ | 200 | 200 |
| `sales:sale_cancel` | 302→login | 302→inicio | 200 | 200 |
| `sales:export_sale_pdf` | 302→login | 200 | 200 | 200 |
| `sales:export_thermal_ticket` | 302→login | 200 | 200 | 200 |
| `sales:ticket_escpos` | 302→login | 200 | 200 | 200 |
| `sales:reservation_list` | 302→login | 200 | 200 | 200 |
| `sales:reservation_complete` | 302→login | 405 | 405 | 405 |
| `sales:whatsapp_ticket` | 302→login | 302→/pos/history/ | 302→/pos/history/ | 302→/pos/history/ |
| `sales:export_consolidated_report` | 302→login | 302→inicio | 200 | 200 |
| `sales_sync` | 302→login | 405 | 405 | 405 |
| `service_worker_root` | 200 | 200 | 200 | 200 |
| `web_manifest` | 200 | 200 | 200 | 200 |
| `/favicon.ico` | 302→/static/img/pos-icon.svg | 302→/static/img/pos-icon.svg | 302→/static/img/pos-icon.svg | 302→/static/img/pos-icon.svg |
| `customers:customer_list` | 302→login | 200 | 200 | 200 |
| `customers:customer_create` | 302→login | 200 | 200 | 200 |
| `customers:customer_update` | 302→login | 200 | 200 | 200 |
| `customers:customer_delete` | 302→login | 302→login | 302→login | 302→login |
| `customers:customer_payment` | 302→login | 200 | 200 | 200 |
| `customers:whatsapp_reminder` | 302→login | 302→/customers/2/detail/ | 302→/customers/2/detail/ | 302→/customers/2/detail/ |
| `customers:export_statement_pdf` | 302→login | 200 | 200 | 200 |
| `customers:whatsapp_statement` | 302→login | 302→/customers/2/detail/ | 302→/customers/2/detail/ | 302→/customers/2/detail/ |
| `customers:customer_detail` | 302→login | 200 | 200 | 200 |
| `customers:customer_daily` | 302→login | 200 | 200 | 200 |
| `finance:cash_dashboard` | 302→login | 302→/pos/ | 200 | 200 |
| `finance:open_cash` | 302→login | 302→/finance/ | 302→/finance/ | 302→/finance/ |
| `finance:add_expense` | 302→login | 302→inicio | 302→/finance/ | 302→/finance/ |
| `finance:treasury_relief` | 302→login | 302→inicio | 302→/finance/ | 302→/finance/ |
| `finance:close_cash` | 302→login | 200 | 200 | 200 |
| `finance:export_cash_report` | 302→login | 302→inicio | 200 | 200 |
| `finance:cash_session_report` | 302→login | 302→inicio | 200 | 200 |
| `finance:profit_report` | 302→login | 302→inicio | 302→inicio | 200 |
| `finance:whatsapp_report` | 302→login | 302→inicio | 302→https://wa.me/?text=%F0%9F%93% | 302→https://wa.me/?text=%F0%9F%93% |
| `finance:fiscal_reports` | 302→login | 302→inicio | 200 | 200 |
| `finance:treasury_dashboard` | 302→login | 302→inicio | 302→inicio | 200 |
| `finance:treasury_movement_create` | 302→login | 302→inicio | 302→inicio | 302→/finance/treasury/ |
| `finance:treasury_supplier_payment` | 302→login | 302→inicio | 302→inicio | 302→/finance/treasury/ |
| `users:user_list` | 302→login | 302→inicio | 302→inicio | 200 |
| `users:user_create` | 302→login | 302→inicio | 302→inicio | 200 |
| `users:user_edit` | 302→login | 302→inicio | 302→inicio | 200 |
| `users:user_change_password` | 302→login | 302→inicio | 302→inicio | 200 |
| `users:user_delete` | 302→login | 302→inicio | 302→inicio | 200 |

## Controles ejecutados

| Capa | Control | Casos |
|---|---|---|
| 1 Integridad contable | Renglones vs. total de cada venta | 0 |
| 1 Integridad contable | Turnos cerrados: esperado congelado y rendición | 0 |
| 1 Integridad contable | Libro mayor de Caja Grande | 0 |
| 1 Integridad contable | Saldo de clientes vs. cuenta corriente | 0 |
| 1 Integridad contable | Saldo de proveedores vs. cuenta corriente | 0 |
| 1 Integridad contable | Fórmula de Ganancia Neta (categorías) | 1 |
| 1 Integridad contable | Paridad de promociones POS (JS) ↔ servidor | 3 |
| 2 Stock, pesables y balanza | Escaneo de truncamientos (int/parseInt/round/IntegerField) | 4 |
| 2 Stock, pesables y balanza | Renglones de venta vs. movimientos de inventario | 0 |
| 2 Stock, pesables y balanza | Casos borde de etiquetas de balanza (Python) | 11 |
| 2 Stock, pesables y balanza | Paridad Python ↔ JS de etiquetas de balanza | 11 |
| 3 Frontend, DOM y localización | Variables Django en <script>, data-*, on* y inputs numéricos | 47 |
| 3 Frontend, DOM y localización | Selectores JS y fetch() contra el HTML | 131 |
| 3 Frontend, DOM y localización | {% url %} en las plantillas | 147 |
| 1 Integridad contable | Ganancia Neta con aportes, retiros, rendiciones y pagos a proveedor | 9 |
| 2 Stock, pesables y balanza | Venta sin stock suficiente (desposte / AUTO_ADJUST_IN) | 1 |
| 2 Stock, pesables y balanza | Venta de pesables con 3 decimales (dos líneas del mismo producto) | 1 |
| 2 Stock, pesables y balanza | Apartado con seña y anulación (reversión de stock) | 1 |
| 2 Stock, pesables y balanza | Devolución de venta (stock, efectivo y monto) | 1 |
| 2 Stock, pesables y balanza | Resolución de códigos (prefijo 20, UPC-A, inactivos) | 3 |
| 4 Seguridad y permisos | Reglas de RoleAccessMiddleware contra las rutas existentes | 201 |
| 4 Seguridad y permisos | Matriz de acceso (rutas × 4 perfiles) | 368 |
| 4 Seguridad y permisos | Escrituras protegidas por rol (precio, Caja Grande, usuarios, gastos) | 12 |
| 5 PWA offline y concurrencia | Mismo lote offline enviado 3 veces | 3 |
| 5 PWA offline y concurrencia | Payloads corruptos o incompletos | 27 |
| 5 PWA offline y concurrencia | Sincronizar con la caja recién cerrada | 1 |
| 5 PWA offline y concurrencia | Venta offline con pago mixto y promoción por categoría | 1 |

## Omitido

- Capa 5: Concurrencia real (varios equipos sincronizando a la vez) no se prueba en la base temporal SQLite: usar stress/ sobre PostgreSQL (INFORME_SPEC_24_ESTRES.md).
