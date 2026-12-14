# Resultados del auditor integrado del POS

14/12/2026 · Git 14b1d75 · SQLite temporal con datos de prueba · Perfiles de fábrica

Extracto de las capas 3 a 5 de `audit_system_bugs`. Los códigos reflejan la respuesta a la consulta GET. Un código 405 indica que la ruta requiere otro método. La matriz no incluye el administrador de Django. La regla de cola con caja cerrada figura como excepción aceptada por el proyecto. Ver [alcance de la revisión](SEGURIDAD.md).

## Matriz de acceso por rol (GET)

| Ruta | Anónimo | Cajero | Encargado | Administrador |
|---|---|---|---|---|
| `secure_offline_sync` | 302→login | 405 | 405 | 405 |
| `dashboard` | 302→login | 200 | 200 | 200 |
| `global_search` | 302→login | 200 | 200 | 200 |
| `cuenta_expirada` | 200 | 200 | 200 | 200 |
| `login` | 200 | 200 | 200 | 200 |
| `logout` | 405 | 405 | 405 | 405 |
| `configuracion` | 302→login | 302→inicio | 302→inicio | 200 |
| `role_permissions` | 302→login | 302→inicio | 302→inicio | 200 |
| `apply_expiry_discount` | 302→login | 302→inicio | 405 | 405 |
| `abrir_turno` | 302→login | 302→/finance/open/ | 302→/finance/open/ | 302→/finance/open/ |
| `cerrar_turno` | 302→login | 302→/finance/close/ | 302→/finance/close/ | 302→/finance/close/ |
| `suppliers:supplier_list` | 302→login | 200 | 200 | 200 |
| `suppliers:supplier_create` | 302→login | 302→inicio | 200 | 200 |
| `suppliers:supplier_remito_entry` | 302→login | 200 | 200 | 200 |
| `suppliers:supplier_remito_entry_pk` | 302→login | 200 | 200 | 200 |
| `suppliers:supplier_update` | 302→login | 302→inicio | 200 | 200 |
| `suppliers:supplier_account` | 302→login | 302→inicio | 200 | 200 |
| `suppliers:supplier_payment` | 302→login | 302→inicio | 405 | 405 |
| `suppliers:supplier_delete` | 302→login | 302→inicio | 200 | 200 |
| `products:product_list` | 302→login | 200 | 200 | 200 |
| `products:product_create` | 302→login | 302→inicio | 200 | 200 |
| `products:product_update` | 302→login | 302→inicio | 200 | 200 |
| `products:product_delete` | 302→login | 302→inicio | 200 | 200 |
| `products:product_reactivate` | 302→login | 302→inicio | 405 | 405 |
| `products:product_kardex` | 302→login | 200 | 200 | 200 |
| `products:category_list` | 302→login | 302→inicio | 200 | 200 |
| `products:category_create` | 302→login | 302→inicio | 200 | 200 |
| `products:category_update` | 302→login | 302→inicio | 200 | 200 |
| `products:category_delete` | 302→login | 302→inicio | 200 | 200 |
| `products:inventory_history` | 302→login | 200 | 200 | 200 |
| `products:stock_adjust` | 302→login | 302→inicio | 200 | 200 |
| `products:export_inventory_excel` | 302→login | 302→inicio | 200 | 200 |
| `products:export_inventory_csv` | 302→login | 302→inicio | 200 | 200 |
| `products:export_inventory_pdf` | 302→login | 302→inicio | 200 | 200 |
| `products:export_advanced_excel` | 302→login | 302→inicio | 302→inicio | 200 |
| `products:import_inventory_excel` | 302→login | 302→inicio | 302→/products/ | 302→/products/ |
| `products:stock_entry_scanner` | 302→login | 302→inicio | 200 | 200 |
| `products:stock_reception` | 302→login | 200 | 200 | 200 |
| `products:barcode_lookup` | 302→login | 200 | 200 | 200 |
| `products:product_quick_create` | 302→login | 405 | 405 | 405 |
| `products:purchase_list` | 302→login | 302→inicio | 200 | 200 |
| `products:purchase_create` | 302→login | 302→inicio | 200 | 200 |
| `products:purchase_detail` | 302→login | 302→inicio | 404 | 404 |
| `products:admin_tools` | 302→login | 302→inicio | 302→inicio | 200 |
| `products:price_update` | 302→login | 302→inicio | 302→inicio | 200 |
| `products:price_update_search` | 302→login | 403 | 403 | 200 |
| `products:price_update_preview` | 405 | 405 | 405 | 405 |
| `products:price_update_export` | 405 | 405 | 405 | 405 |
| `products:price_update_apply` | 405 | 405 | 405 | 405 |
| `products:price_batch_list` | 302→login | 302→inicio | 302→inicio | 200 |
| `products:price_batch_detail` | 302→login | 302→inicio | 302→inicio | 404 |
| `products:price_batch_export` | 302→login | 302→inicio | 302→inicio | 404 |
| `products:price_batch_revert` | 405 | 405 | 405 | 405 |
| `products:download_backup` | 302→login | 302→inicio | 302→inicio | 302→inicio |
| `products:stock_loss_create` | 302→login | 302→inicio | 302→/products/ | 302→/products/ |
| `products:bi_dashboard` | 302→login | 302→inicio | 302→inicio | 200 |
| `products:order_assistant` | 302→login | 302→inicio | 200 | 200 |
| `products:purchase_order_list` | 302→login | 302→inicio | 200 | 200 |
| `products:update_purchase_order_status` | 302→login | 302→inicio | 405 | 405 |
| `products:export_labels` | 302→login | 302→inicio | 302→/products/ | 302→/products/ |
| `products:supplier_ranking` | 302→login | 302→inicio | 200 | 200 |
| `sales:offline_live` | 302→login | 405 | 405 | 405 |
| `sales:offline_context` | 302→login | 405 | 405 | 405 |
| `sales:offline_status` | 302→login | 405 | 405 | 405 |
| `sales:offline_heartbeat` | 302→login | 405 | 405 | 405 |
| `sales:offline_terminals` | 302→login | 403 | 403 | 404 |
| `sales:offline_conflicts` | 404 | 404 | 404 | 404 |
| `sales:offline_shell` | 302→login | 404 | 404 | 404 |
| `sales:pos` | 302→login | 200 | 200 | 200 |
| `sales:service_worker` | 200 | 200 | 200 | 200 |
| `sales:pos_catalog` | 302→login | 200 | 200 | 200 |
| `sales:device_status` | 302→login | 405 | 405 | 405 |
| `sales:sale_list` | 302→login | 200 | 200 | 200 |
| `sales:sale_return` | 302→login | 302→inicio | 200 | 200 |
| `sales:sale_cancel` | 302→login | 302→inicio | 200 | 200 |
| `sales:export_sale_pdf` | 302→login | 404 | 404 | 200 |
| `sales:export_thermal_ticket` | 302→login | 404 | 404 | 200 |
| `sales:ticket_escpos` | 302→login | 404 | 404 | 200 |
| `sales:reservation_list` | 302→login | 200 | 200 | 200 |
| `sales:reservation_complete` | 302→login | 405 | 405 | 405 |
| `sales:whatsapp_ticket` | 302→login | 404 | 404 | 302→/pos/history/ |
| `sales:export_consolidated_report` | 302→login | 302→inicio | 302→/pos/history/ | 200 |
| `sales_sync` | 302→login | 405 | 405 | 405 |
| `service_worker_root` | 200 | 200 | 200 | 200 |
| `web_manifest` | 200 | 200 | 200 | 200 |
| `/favicon.ico` | 302→/static/img/pos-icon.svg | 302→/static/img/pos-icon.svg | 302→/static/img/pos-icon.svg | 302→/static/img/pos-icon.svg |
| `customers:customer_list` | 302→login | 200 | 200 | 200 |
| `customers:customer_create` | 302→login | 200 | 200 | 200 |
| `customers:customer_update` | 302→login | 200 | 200 | 200 |
| `customers:customer_delete` | 302→login | 302→inicio | 200 | 200 |
| `customers:customer_payment` | 302→login | 200 | 200 | 200 |
| `customers:whatsapp_reminder` | 302→login | 302→/customers/2/detail/ | 302→/customers/2/detail/ | 302→/customers/2/detail/ |
| `customers:export_statement_pdf` | 302→login | 200 | 200 | 200 |
| `customers:whatsapp_statement` | 302→login | 302→/customers/2/detail/ | 302→/customers/2/detail/ | 302→/customers/2/detail/ |
| `customers:customer_detail` | 302→login | 200 | 200 | 200 |
| `customers:customer_daily` | 302→login | 200 | 200 | 200 |
| `finance:cash_dashboard` | 302→login | 302→inicio | 200 | 200 |
| `finance:open_cash` | 302→login | 302→/finance/ | 302→/finance/ | 302→/finance/ |
| `finance:add_expense` | 302→login | 302→inicio | 302→/finance/ | 302→/finance/ |
| `finance:treasury_relief` | 302→login | 302→inicio | 302→/finance/ | 302→/finance/ |
| `finance:close_cash` | 302→login | 200 | 200 | 200 |
| `finance:export_cash_report` | 302→login | 302→inicio | 302→/finance/ | 200 |
| `finance:cash_session_report` | 302→login | 302→inicio | 200 | 200 |
| `finance:profit_report` | 302→login | 302→inicio | 302→inicio | 200 |
| `finance:whatsapp_report` | 302→login | 302→inicio | 302→/finance/ | 302→https://wa.me/?text=%F0%9F%93% |
| `finance:fiscal_reports` | 302→login | 302→inicio | 302→inicio | 200 |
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
| 3 Frontend, DOM y localización | Variables Django en <script>, data-*, on* y inputs numéricos | 71 |
| 3 Frontend, DOM y localización | Selectores JS y fetch() contra el HTML | 200 |
| 3 Frontend, DOM y localización | {% url %} en las plantillas | 192 |
| 4 Seguridad y permisos | Reglas de RoleAccessMiddleware contra las rutas existentes | 223 |
| 4 Seguridad y permisos | Matriz de acceso (rutas × 4 perfiles) | 456 |
| 4 Seguridad y permisos | Escrituras protegidas por rol (precio, Caja Grande, usuarios, gastos) | 12 |
| 5 PWA offline y concurrencia | Mismo lote offline enviado 3 veces | 3 |
| 5 PWA offline y concurrencia | Payloads corruptos o incompletos | 27 |
| 5 PWA offline y concurrencia | Sincronizar con la caja recién cerrada | 1 |
| 5 PWA offline y concurrencia | Venta offline con pago mixto y promoción por categoría | 1 |

## Omitido

- Capa 5: Concurrencia real (varios equipos sincronizando a la vez) no se prueba en la base temporal SQLite: usar stress/ sobre PostgreSQL (INFORME_SPEC_24_ESTRES.md).
