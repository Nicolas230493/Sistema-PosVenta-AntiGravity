# SPEC 34 — Las ventas offline se graban con el precio vigente al momento de vender

> Si el número 34 ya está usado, renumerar al siguiente libre.
> Proyecto: Impulso Smart POS (Django 6.1.2, Python 3.12).
> Relacionado con: SPEC 33 (actualización de precios, sección 4.5) y spec 28 (arqueo ciego).
> Regla de trabajo: **primero las pruebas (deben fallar), después la implementación, después la suite completa.**

---

## 1. Problema

Según el manual (sección 8), al sincronizar una venta offline "el servidor recalcula todo (precios, promos, stock)". Eso evita que un equipo "invente" un total, pero genera un error cuando un precio cambia mientras el equipo está sin conexión:

1. 10:00: el equipo del mostrador se queda sin internet. Su catálogo tiene la 7Up `BSA-0015` a **$2.500**.
2. 10:30: el dueño, desde otra PC, aplica "Bebidas sin Alcohol +8 %". La 7Up pasa a **$2.700**.
3. 11:00: el cajero vende 2 7Up offline. El cliente paga **$5.000** en efectivo.
4. 12:00: vuelve la red y se sincroniza. El servidor recalcula con el precio actual y graba **$5.400**.
5. Al cierre, el arqueo muestra un **faltante de $400 que no existe**: el cajero queda bajo sospecha sin culpa.

Lo mismo pasa con:
- **Promociones por día de la semana**: una venta del martes con "martes −10 %" que se sincroniza el miércoles pierde el descuento.
- **Promociones que vencieron** entre la venta y la sincronización.
- **El costo congelado** de la venta (Ganancia Neta): se congela el costo del momento de sincronizar, no el de vender.

## 2. Resultado esperado

- **R1.** Una venta offline se valoriza con el **precio, las promociones y el costo vigentes en el momento en que se hizo**, según el historial del servidor. Nunca con lo que dice el navegador, ni con lo vigente al sincronizar.
- **R2.** Se sigue sin confiar en el equipo. El precio que manda el navegador solo se usa para **comparar**; el importe se calcula en el servidor a partir de su propio historial.
- **R3.** Si el catálogo del equipo estaba **desactualizado** (cobró un precio que ya no era el vigente), la venta se graba igual (nunca se pierde una venta) con el **precio que realmente se cobró**, **siempre que ese precio haya sido válido en algún momento entre la última actualización del catálogo y la venta**. Queda marcada para que la revise el Dueño.
- **R4.** Si el precio que manda el equipo **no coincide con ningún precio válido** de ese período (posible manipulación o error), se graba con el precio vigente al momento de la venta según el servidor y se marca en **rojo** con la diferencia en pesos.
- **R5.** La hora de la venta que informa el equipo **se acota**, para que no sirva para "elegir" un precio viejo más barato (ver 3.3).
- **R6.** Sin cambios para las ventas **con conexión**: siguen usando el precio actual del servidor.

## 3. Diseño

### 3.1 Qué manda el equipo (cola offline, IndexedDB)

Revisar el payload actual de la sincronización y asegurar que cada venta lleve:

- `client_uuid`: ya existe (idempotencia).
- `client_created_at`: hora del equipo al confirmar la venta, en ISO con zona horaria.
- `catalog_synced_at`: hora del servidor en que el equipo descargó por última vez el catálogo y los precios. **Se toma del servidor** al descargar, no del reloj del equipo.
- Por línea: `product_id`, `quantity`, `unit_price_shown` (el precio que vio y cobró el cajero) y las promociones aplicadas en pantalla, si las hay.
- `total_shown`: el total que vio el cliente.

Los payloads viejos sin estos campos (ventas encoladas antes de desplegar) se procesan con el comportamiento actual y quedan marcados como `LEGACY`, sin rechazarlos.

### 3.2 Precio y costo vigentes en un instante: `pricing/history.py`

```python
def price_at(product, when) -> Decimal: ...
def cost_at(product, when) -> Decimal: ...
def valid_prices_between(product, start, end) -> set[Decimal]: ...
```

Algoritmo de `price_at(product, T)`, usando el **historial de precios** que ya existe:
1. Último cambio con `fecha <= T` → su precio nuevo.
2. Si no hay ninguno antes de T, el primer cambio con `fecha > T` → su precio anterior.
3. Si el producto no tiene cambios → precio actual.

`cost_at` funciona igual con el costo. Las compras que recalculan el CPP tienen que estar en el historial (el manual dice que quedan como "cambio del sistema"). **Verificar** que cada cambio de precio y de costo, venga de donde venga (ficha, importación, compra, recepción, OC, lote del SPEC 33 y reversión), deje registro con la hora. Si algún camino no lo deja, corregirlo en este spec y agregarle una prueba.

`valid_prices_between(product, A, B)` devuelve el conjunto de precios que estuvieron vigentes en algún momento del intervalo [A, B].

### 3.3 Acotar la hora de la venta

`T_venta = client_created_at`, pero se ajusta así:
- No puede ser **posterior** a la hora de recepción en el servidor. Si lo es (reloj adelantado), se usa la hora de recepción.
- No puede ser **anterior** a la apertura del turno al que se asigna la venta, ni a `catalog_synced_at`. Si lo es (reloj atrasado o manipulado), se usa el máximo de esos dos.
- No puede tener más de `OFFLINE_MAX_AGE_HOURS` (variable de entorno, por defecto **72**). Si se pasa, se procesa igual con la hora de recepción y se marca en **rojo**.
- Toda corrección de la hora queda registrada en la venta (`client_created_at` original y `T_venta` usado).

### 3.4 Valorización en la sincronización

Para cada línea de la venta offline:

1. `precio_servidor = price_at(producto, T_venta)`, aplicando la lista de precios del cliente si la tiene. Las listas no tienen historial: se usa la lista actual y se marca `LISTA_SIN_HISTORIAL` si cambió después de T_venta (si se puede saber por `updated_at`; si no, documentarlo como limitación).
2. Si `unit_price_shown == precio_servidor` → OK.
3. Si no, y `unit_price_shown ∈ valid_prices_between(producto, catalog_synced_at, T_venta)` → se usa **`unit_price_shown`** (es lo que realmente se cobró, con un catálogo viejo pero legítimo). Se marca `PRECIO_CATALOGO_DESACTUALIZADO` (ámbar).
4. Si no → se usa `precio_servidor` y se marca `PRECIO_NO_RECONOCIDO` (rojo), con la diferencia en pesos.
5. Las **promociones** se evalúan con las reglas vigentes en T_venta (fecha de inicio y fin, y **día de la semana de T_venta** en la zona horaria del comercio, America/Argentina/Cordoba o la que use el sistema), no con la fecha de sincronización.
6. El **costo congelado** de la línea es `cost_at(producto, T_venta)`.
7. Los **puntos de fidelidad** se calculan sobre el total final grabado.
8. Stock, ajustes forzosos e idempotencia: igual que hoy.

El **total grabado** sale de esos cálculos. Si difiere de `total_shown`, la diferencia se guarda en la venta (`offline_total_diff`) y entra en la marca correspondiente.

### 3.5 Dónde se ve

- **Venta:** nuevos campos `offline_flags` (lista: `PRECIO_CATALOGO_DESACTUALIZADO`, `PRECIO_NO_RECONOCIDO`, `HORA_CORREGIDA`, `VENTA_ANTIGUA`, `LISTA_SIN_HISTORIAL`, `LEGACY`), `client_created_at`, `effective_at` y `offline_total_diff`. En el historial de ventas, un ícono en las ventas marcadas, visible para el Dueño y el Superadmin.
- **Dashboard (Dueño y Superadmin):** tarjeta "Ventas offline para revisar (hoy)", con la cantidad, la suma de diferencias y un enlace al listado filtrado. Si se aplicó la SPEC 32, se suma a la tarjeta de "permisos revocados" en un mismo bloque de "Revisar ventas offline".
- **Reporte de cierre de turno** (solo el Dueño y el Superadmin, igual que la diferencia del arqueo): sección "Ventas offline con diferencias" con el total. Así, al ver un faltante, el dueño sabe si se explica por precios.
- **Arqueo ciego:** el cajero **no** ve nada de esto. Se respeta la spec 28.
- **Log de actividad:** `VENTA_OFFLINE_REVALORIZADA` por cada venta marcada.

## 4. Pasos para el agente

1. **Relevar:** el payload actual de la sincronización (JS + vista/API), cómo se asigna el turno a una venta offline, cómo se aplican hoy las promociones y el costo congelado, y qué caminos registran cambios de precio y de costo con la hora. Entregar una tabla.
2. Agregar al JS de la cola los campos de 3.1. `catalog_synced_at` sale de la respuesta del servidor al descargar el catálogo.
3. `pricing/history.py` con `price_at`, `cost_at` y `valid_prices_between`, más índices por `(product, fecha)` si no existen.
4. Completar los caminos que no registran historial (paso 1).
5. Cambiar la valorización de la sincronización según 3.3 y 3.4. **No tocar** la de las ventas online.
6. Campos nuevos en la venta + migración; marcas, Dashboard, reporte de cierre y log.
7. **Manual:** sección 8 (cómo se valoriza una venta offline), sección 10 (la nueva sección del reporte de cierre) y sección 22 (pregunta: "El arqueo dio faltante y hubo ventas sin conexión, ¿qué reviso?").

## 5. Pruebas (`tests/test_spec34_offline_precios.py`)

**Historial**
- T1 `price_at`: con cambios a las 10:00 ($2.500 → $2.700) y a las 15:00 ($2.700 → $2.900) → a las 09:00 da $2.500, a las 10:00 $2.700, a las 12:00 $2.700 y a las 16:00 $2.900.
- T2 `price_at` de un producto sin historial → precio actual.
- T3 `cost_at` después de una compra que recalculó el CPP → antes de la compra da el costo viejo y después, el nuevo.
- T4 `valid_prices_between(10:00, 16:00)` → {2.700, 2.900}. Con (09:00, 11:00) → {2.500, 2.700}.
- T5 Cada camino que cambia precio o costo (ficha, importación, compra, recepción, OC, lote del SPEC 33 y su reversión) deja registro con la hora.

**El caso del problema**
- T6 El escenario de la sección 1 (catálogo bajado a las 09:55, aumento a las 10:30, venta offline a las 11:00 a $2.500, sincronización a las 12:00) → la venta se graba en **$5.000**, marcada `PRECIO_CATALOGO_DESACTUALIZADO`. **Tiene que fallar antes del arreglo.**
- T7 El mismo escenario, cierre de turno con $5.000 declarados → **diferencia $0** en el arqueo.
- T8 Venta offline a las 11:00 con el catálogo bajado **después** del aumento (precio mostrado $2.700) → $5.400, sin marca.
- T9 Venta offline con `unit_price_shown = $100` (nunca existió) → se graba con $2.700 por unidad, marca `PRECIO_NO_RECONOCIDO` y diferencia +$5.200.

**Hora de la venta**
- T10 `client_created_at` posterior a la recepción → se usa la hora de recepción y se marca `HORA_CORREGIDA`.
- T11 `client_created_at` anterior a la apertura del turno → se usa la apertura y se marca.
- T12 `client_created_at` anterior a `catalog_synced_at` → se corrige.
- T13 Venta de hace 80 h (con el límite en 72) → se procesa, se marca `VENTA_ANTIGUA` en rojo y no se pierde.
- T14 Intento de manipulación: reloj atrasado para obtener un precio viejo más barato que nunca estuvo en el catálogo del equipo → no se usa el precio viejo (lo impiden las cotas de 3.3 y la regla 4 de 3.4).

**Promociones y costo**
- T15 "Martes −10 %": una venta offline del martes 23:50 sincronizada el miércoles 00:10 → **lleva el descuento**.
- T16 Una promoción que vence a las 12:00, con la venta offline a las 11:00 sincronizada a las 13:00 → **lleva la promoción**.
- T17 El costo congelado de la venta es el costo de T_venta, no el del momento de sincronizar. La Ganancia Neta lo refleja.
- T18 Los puntos se calculan sobre el total grabado.

**No regresión**
- T19 Una venta online sigue usando el precio actual (igual que hoy).
- T20 Idempotencia: la misma venta offline enviada dos veces se graba una sola vez, con la misma valorización.
- T21 Un payload viejo sin los campos nuevos → se procesa con el comportamiento anterior y se marca `LEGACY`.
- T22 Arqueo ciego: el cajero no ve marcas ni diferencias en ninguna pantalla, API ni PDF.
- T23 Un lote de 10 ventas offline donde una tiene `PRECIO_NO_RECONOCIDO` → las 10 se graban (una falla no arrastra a las demás).

## 6. Criterios de aceptación

- [ ] Tabla del paso 1 entregada.
- [ ] T1–T23 pasan, y la suite anterior también.
- [ ] `python manage.py check`, `test` y `audit_system_bugs` en verde. Informar el total de pruebas.
- [ ] Prueba manual: abrir el POS → cortar la red (modo avión o DevTools offline) → desde otra PC aplicar +8 % a Bebidas sin Alcohol → vender una 7Up offline → reconectar → la venta queda con el precio viejo y la marca ámbar → cerrar la caja con el efectivo real → el arqueo da $0 → el Dashboard muestra la venta para revisar.
- [ ] Manual actualizado (secciones 8, 10 y 22).

## 7. Fuera de alcance

- Historial de las listas de precios especiales (solo se documenta la limitación).
- Avisarle al equipo offline que hay precios nuevos mientras sigue sin conexión (no es posible).
- Cambiar la valorización de las ventas online.
