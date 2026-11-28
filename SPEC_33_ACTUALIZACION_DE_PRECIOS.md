# SPEC 33 — Actualización de precios por categoría o por producto (porcentaje a elección)

> Si el número 33 ya está usado, renumerar al siguiente libre.
> Proyecto: Impulso Smart POS (Django 6.1.2, Python 3.12).
> Depende de la SPEC 32 (`is_owner_or_superadmin`). Si la 32 todavía no está aplicada, crear esa función en este spec con la misma definición: `user.is_superuser` o pertenece al grupo Administradores.
> Regla de trabajo: **primero las pruebas (deben fallar), después la implementación, después la suite completa.**

---

## 1. Objetivo

El **Dueño** y el **Superadmin** necesitan subir (o bajar) precios de forma masiva:

- **Por categoría:** ej. "Bebidas sin Alcohol +8 %".
- **Por producto:** elegir productos sueltos, cada uno con **su propio porcentaje** (7Up +5 %, Pepsi +12 %).
- **Combinado:** un porcentaje general para las categorías elegidas y excepciones por producto.

Hoy existe en Herramientas una "Actualización masiva de precios por categoría y porcentaje". Ese spec la reemplaza por una pantalla nueva con **vista previa antes de aplicar**, redondeo, motivo obligatorio y la posibilidad de **deshacer** un lote.

## 2. Quién puede usarla

- **Solo el Dueño y el Superadmin.** No se delega por la SPEC 32: queda en el bloque "Dueño y Superadmin" de 4.3.
- El Encargado con `precios.cambiar` (SPEC 32) sigue pudiendo cambiar **un producto por vez desde su ficha**, pero no accede a esta pantalla.
- Control en el servidor (vista, API y barrera final de precios). Cualquier otro rol recibe un redirect con aviso y el menú no muestra la opción.

## 3. La pantalla: `Productos → Actualizar precios`

Enlace también desde Herramientas (el anterior redirige acá). Diseño Propuesta C, claro/oscuro, apto para tablet.

### Paso 1 — Qué productos

- **Por categorías:** selección múltiple con casillas, mostrando cuántos productos tiene cada categoría.
- **Por productos:** buscador por nombre, SKU (`BSA-0015`) o código de barras, con lector incluido. Cada producto elegido se suma a la lista.
- **Filtro opcional por proveedor:** ej. "todo lo de Distrib Sur", útil cuando aumenta un proveedor.
- Se puede combinar: categorías + productos sueltos. Si un producto entra por los dos lados, aparece **una sola vez**.
- Los productos **desactivados no se incluyen**.

### Paso 2 — Cuánto y cómo

- **Porcentaje general:** acepta coma (`8,5`) y negativos para rebajas (`-10`). Rango permitido: **−90 % a +500 %**.
- **Qué precio cambia:**
  - Precio de venta (por defecto).
  - Costo.
  - Ambos con el mismo porcentaje.
- **Redondeo del resultado:** sin redondeo (centavos, `ROUND_HALF_UP` como en todo el sistema) · al peso · a $10 · a $50 · a $100.
  Dirección: **hacia arriba** (por defecto, para que el aumento nunca quede por debajo del porcentaje) o al más cercano.
- **Motivo (obligatorio):** ej. "Aumento Distrib Sur noviembre". Queda en el historial de precios de cada producto.

### Paso 3 — Vista previa (obligatoria antes de aplicar)

Tabla con una fila por producto:

| SKU | Producto | Categoría | Precio actual | **% (editable)** | Precio nuevo | Diferencia | Costo | Margen nuevo |
|---|---|---|---|---|---|---|---|---|

- **El % de cada fila se puede editar**: así se pone un porcentaje distinto a cada producto. Al editarlo, la fila se marca como "personalizado" y se recalcula al instante.
- Se puede **quitar** una fila de la tabla, por si un producto no tiene que cambiar.
- Botón "Aplicar % general a todos" para descartar los porcentajes personalizados.
- **Alertas por fila (no bloquean, avisan en ámbar o rojo):**
  - Precio de venta nuevo **menor o igual al costo**: rojo, "venderías a pérdida".
  - Variación mayor a 50 % en una fila: ámbar.
  - El producto tiene una **promoción de precio fijo vigente** (ej. "3 por $X"): ámbar, "la promo no cambia sola".
  - El producto está en una **lista de precios** (mayorista, gremio): ámbar, "la lista no cambia".
  - El precio nuevo quedaría en $0 o negativo: **bloquea**, no se puede aplicar.
- Resumen arriba: cantidad de productos, cuántos suben, cuántos bajan, cuántos tienen alertas.
- Exportar la vista previa a **Excel o PDF** antes de aplicar.
- El cálculo de la vista previa se hace **en el servidor**. El JS solo muestra y recalcula para la interfaz, pero al aplicar el servidor recalcula todo desde cero (ver 4.3).

### Paso 4 — Aplicar

- Una confirmación en línea, sin ventana emergente del navegador: "Vas a cambiar el precio de venta de 37 productos. Motivo: …".
- Al terminar se ve el resultado del lote: "37 precios actualizados · Lote #12", con botones **Imprimir etiquetas de estos productos** (reutiliza el PDF de etiquetas que ya existe), **Exportar** y **Deshacer lote**.

## 4. Reglas del servidor

### 4.1 Modelo

```python
class PriceUpdateBatch(models.Model):
    created_by = models.ForeignKey(User, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=200)
    target = models.CharField(max_length=10, choices=[("venta","Venta"),("costo","Costo"),("ambos","Ambos")])
    general_percent = models.DecimalField(max_digits=6, decimal_places=2)
    rounding = models.CharField(max_length=20)
    rounding_direction = models.CharField(max_length=10)
    filters = models.JSONField()          # categorías, proveedor y productos sueltos elegidos
    reverted_at = models.DateTimeField(null=True, blank=True)
    reverted_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

class PriceUpdateItem(models.Model):
    batch = models.ForeignKey(PriceUpdateBatch, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    percent = models.DecimalField(max_digits=6, decimal_places=2)   # el que se aplicó a esta fila
    is_custom = models.BooleanField(default=False)
    old_price = models.DecimalField(...); new_price = models.DecimalField(...)
    old_cost = models.DecimalField(...); new_cost = models.DecimalField(...)
```

Cada cambio también se registra en el **historial de precios** que ya existe, con el usuario, el motivo y la referencia al lote (agregar un FK opcional `batch`, o el texto "Lote #12" en el motivo si el modelo no se puede tocar).

### 4.2 Cálculo (función pura, en un solo lugar: `pricing/bulk.py`)

```python
def calcular_precio(actual: Decimal, porcentaje: Decimal, redondeo: str, direccion: str) -> Decimal:
    bruto = actual * (Decimal(1) + porcentaje / Decimal(100))
    # luego redondeo: "centavos" -> quantize(0.01, ROUND_HALF_UP)
    # "peso"/"10"/"50"/"100" -> múltiplo, hacia arriba (CEILING) o al más cercano (HALF_UP)
```

- Siempre `Decimal`, nunca `float`.
- Se redondea **una sola vez**, sobre el precio actual guardado, sin encadenar redondeos.
- Ejemplos de referencia (son también pruebas):
  - $2.500 +8 %, centavos → **$2.700,00**
  - $1.499,90 +10 %, centavos → **$1.649,89**
  - $1.499,90 +10 %, a $10 hacia arriba → **$1.650**
  - $1.230 +5 %, a $50 hacia arriba → $1.291,50 → **$1.300**
  - $1.230 +5 %, a $50 al más cercano → **$1.300**. Con $1.270: $1.333,50 → **$1.350**
  - $2.000 −10 %, al peso → **$1.800**

### 4.3 Aplicación

- La vista previa genera un **token** con el detalle calculado (productos, % por fila, precios actuales vistos). Al aplicar:
  1. `transaction.atomic()` + `select_for_update()` sobre los productos del lote.
  2. Se **recalcula** cada precio en el servidor con los % recibidos (los % se validan dentro del rango, y no se confía en los precios nuevos que mande el navegador).
  3. Si el precio actual de algún producto **cambió desde la vista previa** (otro usuario, una compra que movió el costo, etc.), **no se aplica nada** y se pide regenerar la vista previa, indicando qué productos cambiaron.
  4. Todo o nada: si una fila falla, no se aplica ninguna.
- Aplicar dos veces el mismo token: la segunda vez no hace nada y muestra "Este lote ya fue aplicado" (idempotente, como las ventas).
- La barrera final de precios del modelo se cumple porque el usuario es Dueño o Superadmin. No se agrega ningún camino que la saltee.

### 4.4 Deshacer lote

- Vuelve cada producto del lote a su **precio y costo anteriores**, en un nuevo registro del historial ("Reversión del lote #12"). No borra nada.
- **Solo se puede deshacer si ningún producto del lote tuvo otro cambio de precio o costo después del lote.** Esto incluye una compra que recalculó el CPP, cuando el lote tocó el costo. Si algún producto cambió, se muestra la lista y no se revierte nada (todo o nada).
- Un lote se deshace una sola vez.
- Lo pueden hacer el Dueño y el Superadmin, aunque el lote lo haya creado el otro.

### 4.5 Efectos en el resto del sistema

- **Ventas ya hechas:** no cambian. El costo congelado en cada venta y la Ganancia Neta pasada no se tocan.
- **Costo:** si el lote cambia el costo, el siguiente CPP parte de ese costo nuevo. Queda en el historial como cambio manual, no como "cambio del sistema".
- **POS:** el catálogo toma los precios nuevos en la siguiente carga con conexión o en la siguiente sincronización.
- **Ventas offline:** el agente **verifica y reporta** qué precio usa hoy el servidor al sincronizar una venta offline hecha antes del aumento (el manual dice que "el servidor recalcula todo"). **Este spec no cambia ese comportamiento.** Si resulta que se cobra con el precio nuevo, informarlo como hallazgo para un spec aparte.
- **Promociones y listas de precios:** no se modifican; solo se avisa (paso 3).
- **Log de actividad:** `PRECIOS_LOTE_APLICADO` y `PRECIOS_LOTE_REVERTIDO`, con el usuario, su tipo (Dueño o Superadmin), la cantidad de productos y el motivo.

### 4.6 Historial de lotes

`Productos → Actualizar precios → Historial`: lista de lotes con fecha, usuario, motivo, cantidad de productos, % general y estado (Aplicado / Revertido). En el detalle se ve cada fila (antes → después, % y si fue personalizado), con exportación a Excel/PDF y el botón Deshacer cuando corresponde.

## 5. Pasos para el agente

1. **Relevar** la actualización masiva actual (Herramientas): vista, form, cómo calcula y redondea, y cómo registra el historial. Anotar su comportamiento para no romper las pruebas que existan. Si alguna prueba vieja depende de la pantalla vieja, adaptarla a la nueva y explicar el cambio.
2. Crear `pricing/bulk.py` con `calcular_precio` y la selección de productos (categorías + proveedor + sueltos, sin duplicados y sin desactivados).
3. Modelos `PriceUpdateBatch` / `PriceUpdateItem` + migración; FK opcional al historial de precios.
4. Vistas: selección → vista previa (token) → aplicar → resultado; historial de lotes; deshacer.
5. Templates y JS de la tabla editable (recalcula la fila en la interfaz; la autoridad es el servidor).
6. Exportación Excel/PDF y botón de etiquetas que reutiliza el PDF existente.
7. Menú: "Actualizar precios" en Productos, visible solo para el Dueño y el Superadmin; redirect desde Herramientas.
8. **Manual:** sección 18 (reemplazar "Actualización masiva…"), sección 12 (enlace) y sección 22 (preguntas: "¿Cómo deshago un aumento?", "¿Por qué no me deja deshacer?").

## 6. Pruebas (`tests/test_spec33_precios.py`)

**Cálculo**
- T1 Todos los ejemplos de 4.2 dan exactamente lo indicado (`Decimal`).
- T2 Porcentajes fuera de rango (−91, 501) → error; con coma (`8,5`) → se acepta.
- T3 Un resultado de $0 o negativo → bloqueado.

**Selección**
- T4 Categoría "Bebidas sin Alcohol" + el producto `BSA-0015` suelto → aparece una sola vez.
- T5 Un producto desactivado de la categoría no aparece.
- T6 Filtro por proveedor: solo entran los productos de ese proveedor.

**Vista previa y aplicación**
- T7 Lote con general +8 %: la fila de la 7Up personalizada a +5 % y la Pepsi quitada de la lista → la 7Up queda con +5 %, el resto con +8 % y la Pepsi sin cambios.
- T8 La vista previa marca en rojo la fila con precio ≤ costo, y se puede aplicar igual.
- T9 La vista previa avisa por una promoción de precio fijo vigente y por una lista de precios.
- T10 Aplicar crea `PriceUpdateBatch` + `PriceUpdateItem` y entradas en el historial de precios con el usuario, el motivo y la referencia al lote.
- T11 Sin motivo → no se aplica.
- T12 El navegador manda un "precio nuevo" falso → se ignora; el servidor recalcula desde el %.
- T13 Otro usuario cambia el precio de un producto entre la vista previa y el aplicar → no se aplica nada y se informa qué producto cambió.
- T14 Una fila que falla → no se aplica ninguna (todo o nada).
- T15 El mismo token aplicado dos veces → se aplica una sola vez.
- T16 Con "Ambos": precio y costo suben el mismo %. Con "Costo": el precio de venta no cambia.

**Deshacer**
- T17 Deshacer vuelve a los valores anteriores, crea registros de reversión y marca el lote como revertido.
- T18 Después del lote, un producto tuvo otro cambio de precio (o una compra cambió su costo, si el lote tocó el costo) → deshacer se bloquea, lista el producto y no revierte nada.
- T19 No se puede deshacer dos veces.
- T20 El lote lo creó el Dueño y lo deshace el Superadmin (y al revés) → funciona.

**Permisos**
- T21 El Dueño y el Superadmin (incluido un superusuario fuera del grupo Administradores) acceden y aplican.
- T22 El Encargado **con** `precios.cambiar` y el Cajero → redirect en la pantalla y 403 en la API de aplicar. El menú no muestra la opción.
- T23 La URL vieja de Herramientas redirige a la pantalla nueva.

**No regresión**
- T24 Una venta anterior al lote conserva su precio y su costo congelado. La Ganancia Neta del período anterior no cambia.
- T25 Después del lote, una venta nueva en el POS usa el precio nuevo.
- T26 Log de actividad: `PRECIOS_LOTE_APLICADO` y `PRECIOS_LOTE_REVERTIDO` con el tipo de usuario.

## 7. Criterios de aceptación

- [ ] T1–T26 pasan, y la suite anterior pasa (las adaptaciones por la pantalla vieja, explicadas).
- [ ] `python manage.py check`, `test` y `audit_system_bugs` en verde. Informar el total de pruebas.
- [ ] Hallazgo sobre las ventas offline y los precios (4.5) informado.
- [ ] Prueba manual: como dueño, "Bebidas sin Alcohol" +8 % redondeando a $10 hacia arriba → la 7Up personalizada a +5 % → vista previa → aplicar → imprimir etiquetas → vender una 7Up en el POS con el precio nuevo → deshacer el lote → ¿se bloquea porque hubo una venta? (**No**: una venta no cambia el precio, así que tiene que poder deshacerse).
- [ ] Prueba manual: lo mismo como superadmin, y el dueño ve el lote en el historial.
- [ ] Manual actualizado (secciones 12, 18 y 22).

## 8. Fuera de alcance

- Actualizar listas de precios especiales (mayorista, gremio) en lote.
- Cambiar automáticamente las promociones de precio fijo.
- Programar un aumento para una fecha futura.
- Fijar un precio en pesos por producto (este spec trabaja solo con porcentajes; el precio exacto se cambia desde la ficha).
- Cambiar cómo se cobran las ventas offline sincronizadas después de un aumento.
