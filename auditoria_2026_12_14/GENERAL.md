# Auditoría general del sistema POS

**14 de diciembre de 2026 · Git 14b1d75 · Python 3.12.3 · Django 6.1.3**

**Recomiendo postergar la puesta en producción.** Reproduje cinco defectos con datos ficticios. El más grave permite reponer de más y descuadrar la caja al combinar una devolución con una anulación. Además, hay siete migraciones pendientes en la base local y siete avisos de seguridad para Django. La base local no tenía ventas, por lo que los ejemplos de este informe no representan pérdidas observadas en el comercio.

[Seguridad](SEGURIDAD.md) · [Matriz por rol](MATRIZ.md) · [Pruebas de aceptación](regresiones.py)

## Qué corregir primero

| Prioridad | Problema | Medida inmediata |
|---|---|---|
| Crítica | A1. Reversión duplicada | Evitar la anulación de ventas con devoluciones. Para devolver el resto, usar la devolución de las unidades pendientes. |
| Alta | A2. Ajustes sin movimiento | Usar la pantalla de ajuste de stock y verificar el movimiento. Evitar editar existencias desde la ficha. |
| Alta | A3. Neto negativo y reporte fiscal | Conciliar descuentos, recargos y devoluciones antes de usar la exportación. |
| Alta | A4. Esquema local desactualizado | Respaldar y verificar el destino antes de aplicar las siete migraciones. |
| Alta | S1–S4. Dependencias, historial, terminales y entorno | Seguir el [informe de seguridad](SEGURIDAD.md) antes del despliegue. |
| Media | A5 y A6. Medios de pago y centavos | Validar el medio al cobrar y el remanente al completar reintegros. |

## Resultados comprobados

### A1 · Una devolución seguida de anulación duplica la reversión

Con 10 unidades iniciales y caja en cero, vendí dos unidades a $100 cada una en efectivo. Devolví una unidad y después anulé la venta con reintegro. La operación se aceptó.

| Momento | Stock | Efectivo esperado por el sistema |
|---|---:|---:|
| Después de vender | 8 | $200 |
| Después de devolver una | 9 | $100 |
| Después de anular | **11** | **−$100** |
| Resultado correcto si se completa la reversión | 10 | $0 |

En `sales/services.py:425–525` la anulación repone todas las líneas originales. La devolución previa ya repuso una unidad y generó un egreso (`sales/services.py:675–704`). El cálculo de caja excluye el cobro anulado y mantiene el egreso (`finance/services.py:43–106`).

**Corrección propuesta.** Bajo el bloqueo de la venta, impedir la anulación si hay devoluciones y ofrecer devolver el saldo. Si el negocio necesita admitir ambas operaciones, revertir exclusivamente el remanente por producto y medio, incluidos puntos y cuenta corriente. Probar devoluciones totales, parciales, mixtas y entre turnos. Revisar en la base operativa los comprobantes anulados con devoluciones antes de ajustar saldos históricos.

### A2 · La ficha permite cambiar existencias sin registrar el ajuste

El formulario validó un cambio de 10 a 8 unidades con motivo «Conteo». Se guardaron 8 y no apareció el movimiento de ajuste de 2 unidades. El kardex pierde la explicación de la diferencia.

`products/forms.py:74–122` compara el stock anterior durante la validación, pero vuelve a tomarlo en `save()` de una instancia ya actualizada por el formulario. `products/views.py:146–153` guarda la ficha sin una transacción que vincule stock y movimiento. Centralizar el cambio en un servicio que lea y bloquee el producto, detecte ediciones desactualizadas y guarde diferencia, operador y motivo en la misma transacción. Probar además que una edición de nombre no sobrescriba ventas simultáneas.

### A3 · Los ajustes globales pueden producir un neto negativo

Venta de $100 con tasa configurada del 21 % y descuento comercial de $90, autorizada con perfil administrador. El total quedó en $10, el impuesto en $17,36 y el neto en **−$7,36**. El cálculo acumula el impuesto antes de aplicar los ajustes globales (`sales/services.py:903–926,959`). El Excel usa esa diferencia como neto, consulta ventas completadas sin descontar las devoluciones y aplica el divisor fijo 1,21 en compras (`finance/views.py:373–416`).

Definir el tratamiento de descuentos, puntos, recargos y devoluciones con el responsable contable. Distribuir los ajustes comerciales por línea y tasa según esa definición y reconciliar los centavos con el total. Agregar casos de tasas mixtas y devoluciones en otro período. El cálculo negativo está reproducido. El tratamiento impositivo aplicable requiere validación contable.

### A4 · Faltan siete migraciones en la base local

El plan de Django sobre una copia en memoria detectó `core/0011–0012`, `products/0025–0027` y `sales/0021–0022`. Incluyen permisos por rol, unicidad de SKU, lotes de precios y operación offline. La aplicación actual puede consultar tablas o columnas ausentes.

El ensayo en memoria aplicó las siete correctamente. SQLite informó integridad correcta y cero infracciones de claves externas antes y después. La base original quedó igual. Antes de actualizar cada instalación, verificar el destino, crear una copia recuperable, revisar el plan, migrar en una ventana controlada y comprobar que no queden operaciones pendientes. El resultado local no acredita el estado de otro servidor.

### A5 · Se registra una venta nueva con un medio inactivo

La pantalla filtra los medios activos, pero el servicio aceptó un medio desactivado en una venta de $200. `sales/services.py:222–259,926` verifica actividad solo con contexto offline verificado. El cobro de saldo de pedidos también usa el analizador compartido (`386–411`). Exigir actividad para operaciones nuevas. Definir por separado el tratamiento de cobros offline anteriores a la baja y conservar las referencias históricas.

### A6 · La devolución total en tres partes puede dejar un centavo sin reintegrar

Tres unidades de $100 con descuento total de $2 dieron $298 cobrados. Tres devoluciones de una unidad sumaron $297,99. En `sales/services.py:604–644` cada parte se redondea por separado y el tope evita excesos, pero no compensa el faltante. Al agotarse las cantidades, reintegrar el saldo exacto pendiente. Verificar que el resultado sea independiente del orden y del número de devoluciones.

## Riesgos adicionales y rendimiento

| Prioridad y evidencia | Observación | Cambio y criterio de aceptación |
|---|---|---|
| Alta, revisión de código | El canje comprueba puntos antes de la transacción y al descontar limita el saldo a cero. Dos ventas podrían partir del mismo saldo (`sales/services.py:281–289,826,839–852,994–996`). | Volver a verificar bajo bloqueo antes de acreditar los puntos de la propia compra. Con dos conexiones y saldo para un canje, solo uno debe aplicarse. |
| Alta, revisión de código | Al pagar una orden se lee su estado antes de la transacción. El importe ya pagado se suma antes de bloquear al proveedor (`products/views.py:494–530`, `suppliers/services.py:201–213`). Con otras deudas, el límite global podría admitir dos pagos de la misma orden. | Bloquear orden y proveedor en orden consistente, releer estado y saldo, probar solicitudes simultáneas con otra orden pendiente. |
| Alta, regla comercial | La sincronización clásica ajusta los pagos declarados al total recalculado. La diferencia queda marcada, pero el cierre puede esperar dinero que nunca ingresó (`sales/services.py:142–173,922–925`, `core/tests_spec35_offline_precios.py:244–254`). | Conservar importe cobrado por medio y diferencia por separado. Exigir conciliación visible antes del cierre. Acordar la regla con el dueño. |
| Media, medición SQLite | La ganancia neta pasó de 8 a 13 consultas al agregar 5 líneas devueltas. Se consulta el costo dentro del bucle (`finance/services.py:350–374`). También se atribuyen devoluciones al período de la venta original. | Traer costos en bloque o vincular la devolución a la línea vendida. Medir con 100 líneas y documentar si se reexpresan períodos anteriores. |
| Baja, advertencia de Django | La paginación de lotes carece de orden explícito después de la agregación (`pricing/views.py:200–201`, `core/dates.py:37`). | Ordenar por fecha de creación e identificador descendentes y probar dos páginas sin repeticiones. |

Las dos condiciones de concurrencia son hipótesis derivadas del orden de lectura y bloqueo. Requieren validación con conexiones independientes en PostgreSQL.

## Alcance y verificaciones

- Inspeccioné ventas, reservas, pagos, caja, tesorería, cuentas, inventario, compras, precios, permisos, offline, reportes, respaldo y despliegue. Trabajé sobre una copia de Git en un directorio temporal. La base local se abrió en modo de solo lectura y se migró únicamente su copia en memoria. Se consultaron indicadores de configuración sin reproducir secretos.
- Pasaron `pip check`, `check --deploy` con ajustes simulados, `makemigrations --check --dry-run`, migración desde cero, `collectstatic` con 140 archivos copiados y la verificación de sintaxis de ocho archivos JavaScript. Que los modelos coincidan con las migraciones no significa que la base local las haya aplicado.
- El auditor integrado no arrojó hallazgos nuevos en las capas 1 y 2 sobre la copia local migrada ni en las capas 3 a 5 con datos de prueba. Las capas 3 a 5 incluyen las excepciones ya aceptadas por el proyecto. Ver [matriz de acceso y controles](MATRIZ.md). La ausencia de ventas locales limita el alcance de la conciliación.
- **Suite existente.** De 591 pruebas descubiertas, 586 pasaron y 5 se omitieron porque requieren PostgreSQL. La corrida inicial con el hash predeterminado se interrumpió por duración. En la copia temporal se usó MD5 exclusivamente como hash rápido de pruebas. Allí pasaron 585 casos y el entorno bloqueó el servidor local de la prueba de navegador. Esa prueba se repitió por separado con el hash normal y pasó en Chrome, incluido el cambio de operador y la recuperación de una venta pendiente. No se modificó el hash del proyecto.
- **Respaldo.** Con datos ficticios, el respaldo SQLite comprimido se restauró en memoria con integridad correcta y siete ventas. El JSON comprimido se cargó en otra SQLite recién migrada con 167 objetos y las mismas siete ventas. Se comprobó el recuento, sin comparar campo por campo. Quedan fuera la recuperación en PostgreSQL, la carga sostenida, los dispositivos físicos y la infraestructura remota.
- **Pruebas nuevas.** Los cinco casos adicionales fallaron por las discrepancias descritas en A1, A2, A3, A5 y A6. Fueron ejecutados con los ajustes normales de pruebas en una copia aislada. El archivo queda fuera del descubrimiento automático habitual para no alterar la suite existente.

Para repetir las cinco pruebas desde la raíz del proyecto con el entorno virtual instalado y una base de prueba SQLite, ejecutar el siguiente comando. Deben pasar después de corregir los defectos.

```bash
DATABASE_URL='' DEBUG=False .venv/bin/python manage.py test auditoria_2026_12_14.regresiones --noinput
```

## Criterios para volver a evaluar el despliegue

1. Corregir las cinco discrepancias y verificar las pruebas de aceptación. Conciliar el estado de stock, caja e importes de una jornada completa con devoluciones y cierre.
2. Actualizar Django, verificar las medidas de seguridad y repetir la restauración y migración en el motor de destino.
3. Ejecutar las pruebas de concurrencia en PostgreSQL, agregar los casos simultáneos de puntos y órdenes, y probar cambio de operador y conciliación en una terminal real.

La entrega agrega documentación y pruebas de auditoría. No modifica la aplicación, dependencias, ajustes, datos reales ni historial de Git.
