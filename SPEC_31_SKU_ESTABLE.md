# SPEC 31 — SKU con formato `BSA-0015`, estable y sin falso error

> Si el número 31 ya está usado, renumerar al siguiente libre.
> Proyecto: Impulso Smart POS (Django 6.1.2, Python 3.12).
> Regla de trabajo: **primero escribir las pruebas (deben fallar), después corregir, después correr la suite completa.**

---

## 1. Problema

En `Productos → Editar` (ej. `/products/461/edit/`, producto "7Up 1.5 L", categoría "Bebidas sin Alcohol", SKU `BSA-0015`) aparece en rojo:

> "El SKU debe ser alfanumérico (solo letras y números) y no contener espacios."

- La regla actual rechaza el guion, así que **el producto no se puede guardar** aunque solo se cambie el nombre o la descripción.
- `BSA-0015` es justamente el **formato que queremos para todos los SKU**: las siglas de la categoría ("**B**ebidas **S**in **A**lcohol"), un guion y un correlativo de 4 dígitos.
- El importador genera códigos `IMP...` sin guion, que no siguen ese formato.

## 2. Formato oficial del SKU

```
BSA-0015
│   └── correlativo: 4 dígitos con ceros a la izquierda (0001…9999; sigue con 10000 si se pasa)
└────── prefijo: 2 a 5 letras mayúsculas A–Z (siglas de la categoría)
```

Regex: `^[A-Z]{2,5}-\d{4,6}$`

- Válidos: `BSA-0015`, `LIM-0001`, `PO-0123`, `CARNE-0042`, `BSA-10000`.
- Inválidos: `BSA0015` (le falta el guion), `BSA-15` (menos de 4 dígitos), `BSA 0015`, `B-0001` (1 letra), `BSA-00A1`, `ÑAN-0001` (la Ñ no entra en A–Z), `BSA-0015-X`.
- Normalización de entrada: `strip()` y mayúsculas, nada más. **Nunca** se quitan guiones ni ceros. Por eso `bsa-0015` se convierte en `BSA-0015`.

## 3. Resultado esperado

- **R1 — Validar el formato en la entrada.** El alta manual, el alta rápida de la recepción por escáner y la importación aceptan solo SKUs con el formato oficial. El error dice:
  "El SKU debe tener el formato BSA-0015: 2 a 5 letras, guion y 4 a 6 números."
- **R2 — SKU automático.** Si el SKU viene vacío en un alta (formulario, alta rápida o importación), el sistema lo genera:
  1. **Prefijo:** si la categoría ya tiene productos con SKU en formato oficial, se usa el prefijo más frecuente entre ellos. Así se respeta `BSA` aunque las siglas calculadas den otra cosa. Si no tiene ninguno, se toman las iniciales de cada palabra del nombre de la categoría, sin acentos, con `Ñ`→`N` y solo A–Z, hasta 5 letras. Si sale una sola letra (categoría de una palabra), se usan las 3 primeras letras de la palabra (ej. "Limpieza" → `LIM`). Sin categoría, el prefijo es `GEN`.
  2. **Correlativo:** el mayor número existente con ese prefijo + 1, con 4 dígitos (`BSA-0016`). Se cuentan también los productos desactivados, para que nunca se reutilice un número.
  3. **Concurrencia:** la generación va dentro de `transaction.atomic()`. Si el guardado choca con la constraint de unicidad, se reintenta con el número siguiente (hasta 5 veces). Dos altas simultáneas nunca reciben el mismo SKU.
  - Reemplaza la generación actual de `IMP...`.
- **R3 — El SKU no cambia al editar.** En la edición de un producto existente:
  - El campo se muestra **solo lectura**, con la ayuda "El SKU identifica al producto y no se modifica."
  - El servidor **ignora** el SKU que venga en el POST (no alcanza con bloquearlo en el HTML).
  - **No se re-valida** el formato del SKU guardado. Un SKU antiguo fuera de formato (ej. `COCA15`) sigue funcionando, sin aviso rojo. Tampoco se cambia solo.
  - Ni la importación ni la actualización masiva cambian el SKU de un producto existente.
- **R4 — Único por producto.** Ningún otro producto, activo o desactivado, puede tener el mismo SKU (comparación sin distinguir mayúsculas). Al validar se excluye el propio producto.
  Mensaje: "Ya existe otro producto con el SKU BSA-0015 (7Up 1.5 L)."
- **R5 — Búsqueda consistente.** El POS (servidor y catálogo offline en JS), Kardex → Registrar entrada, la Recepción por escáner y el buscador global (Ctrl+K) encuentran el SKU sin distinguir mayúsculas: `bsa-0015` encuentra `BSA-0015`. En JS se compara con `.trim().toUpperCase()`.
- **R6 — Sin regresiones.** El resto de las reglas sigue igual (precio y costo solo para el Administrador, código de barras, PLU, etc.).

## 4. Pasos para el agente

1. **Localizar todo lo que toca el SKU:**
   `grep -rn "debe ser alfanum\|IMP\|sku" --include=*.py --include=*.html --include=*.js .`
   Revisar los validadores del campo en el modelo, `clean_sku` en los forms, `clean()` del modelo, el importador, el alta rápida de la recepción por escáner y las búsquedas. Anotar cada lugar.
2. **Crear un módulo único**, ej. `inventory/sku.py` (usar la app donde vive `Product`):
   ```python
   import re, unicodedata
   from collections import Counter

   SKU_REGEX = re.compile(r"^[A-Z]{2,5}-\d{4,6}$")
   SKU_FORMAT_ERROR = ("El SKU debe tener el formato BSA-0015: "
                       "2 a 5 letras, guion y 4 a 6 números.")

   def normalize_sku(value):
       return (value or "").strip().upper()

   def is_valid_sku(value):
       return bool(SKU_REGEX.match(value or ""))

   def _ascii_letters(text):
       t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
       return re.sub(r"[^A-Za-z ]", " ", t).upper().split()

   def prefix_for_category(category):
       """Prefijo más usado en la categoría; si no hay, siglas; si no hay categoría, GEN."""
       ...

   def next_sku(prefix):
       """Mayor correlativo existente con ese prefijo (incluye desactivados) + 1, con 4 dígitos."""
       ...
   ```
   - `next_sku` toma el número máximo de los SKUs `^PREFIJO-\d+$` (incluye los desactivados) y no se basa en contar productos.
3. **Modelo.**
   - Quitar el validador de formato del campo si está en el modelo, para que `full_clean()` no rompa los SKUs antiguos. El formato se valida en los puntos de entrada.
   - Si hoy el SKU es único sensible a mayúsculas, agregar `UniqueConstraint(Upper("sku"), name="product_sku_upper_unique")`. Si se permite SKU vacío, agregar `condition=~Q(sku="")`.
   - **Antes de migrar**, listar los duplicados por mayúsculas. Si hay, **detenerse y reportarlos**, sin renombrar nada.
4. **Formulario de alta:** `clean_sku` normaliza el valor; si queda vacío, lo deja para generarlo al guardar (R2); si tiene valor, valida el formato y la unicidad.
5. **Formulario de edición:** `self.fields["sku"].disabled = True` más el `help_text` de R3. `clean_sku` devuelve `self.instance.sku` sin validar. Revisar el template: tiene que verse como solo lectura en claro y oscuro, sin borde rojo.
6. **Alta rápida (Recepción por escáner → "Producto nuevo"):** el SKU se genera con R2 según la categoría elegida, y el código de barras escaneado queda en su propio campo.
7. **Importador:**
   - `codigo` vacío → producto nuevo con SKU generado (R2), en lugar de `IMP...`.
   - `codigo` con valor → buscar el producto existente sin distinguir mayúsculas. Si existe, **se actualiza aunque su SKU antiguo no tenga el formato** y el SKU no se toca. Si no existe y el código **no** tiene el formato oficial, se **omite la fila con aviso** (mismo patrón que los números rotos) y las demás se cargan.
8. **Búsquedas (R5):** `sku__iexact` / `normalize_sku` en el servidor y `.trim().toUpperCase()` en JS.
9. **Reporte de SKUs antiguos (solo lectura):** comando `python manage.py reporte_sku_fuera_de_formato`, que lista los productos cuyo SKU no cumple el formato (id, nombre, SKU, categoría). **No modifica nada.** Renombrarlos queda fuera de alcance.
10. **Manual, sección 12:** en la tabla de importación, la columna `codigo` pasa a decir "Formato BSA-0015 (2–5 letras, guion, 4–6 números). Si se deja vacío, el sistema lo genera con las siglas de la categoría." Agregar también "El SKU no se modifica al editar el producto" y borrar la mención a `IMP...`.

## 5. Pruebas (`tests/test_spec31_sku.py` o donde estén las demás)

Usar los helpers y fixtures existentes (usuarios por rol, `setup_groups`, etc.).

**Formato**
- T1 `is_valid_sku` acepta: `BSA-0015`, `PO-0123`, `CARNE-0042`, `BSA-10000`.
- T2 `is_valid_sku` rechaza: `BSA0015`, `BSA-15`, `BSA 0015`, `B-0001`, `BSA-00A1`, `ÑAN-0001`, `BSA-0015-X`, `""`, `ABCDEF-0001`.
- T3 `normalize_sku(" bsa-0015 ") == "BSA-0015"` (conserva guion y ceros) y `normalize_sku(None) == ""`.

**Generación automática**
- T4 La categoría "Bebidas sin Alcohol" ya tiene `BSA-0014` y `BSA-0015` → un alta sin SKU da `BSA-0016`.
- T5 Una categoría nueva "Fiambres y Quesos" sin productos → `FYQ-0001`.
- T6 La categoría de una palabra "Limpieza" → `LIM-0001`. Un producto sin categoría → `GEN-0001`.
- T7 Acentos y Ñ: "Panadería Ñandú" → `PN-0001`.
- T8 Un producto desactivado con `BSA-0020` → el próximo es `BSA-0021` (no se reutilizan números).
- T9 Huecos: existen `BSA-0001` y `BSA-0010` → el próximo es `BSA-0011`.
- T10 La categoría tiene SKUs `BSA-*` aunque sus siglas den otra cosa → se usa `BSA`.
- T11 Choque simulado (otro producto toma `BSA-0016` entre el cálculo y el guardado) → se reintenta y se guarda `BSA-0017`.

**Edición (el caso de la captura)**
- T12 Producto `BSA-0015`: el Administrador hace POST cambiando solo el nombre → se guarda con éxito y el SKU sigue siendo `BSA-0015`. **Tiene que fallar antes del arreglo.**
- T13 El GET de la edición no contiene "debe ser alfanum" y el input del SKU está `disabled` o `readonly`.
- T14 POST de edición con `sku=OTR-9999` → el SKU guardado sigue siendo `BSA-0015`.
- T15 Un SKU antiguo `COCA15` (insertado con `update()`) → la edición de otros campos se guarda, sin error, y el SKU sigue siendo `COCA15`.
- T16 Edición hecha por un Encargado → el SKU tampoco cambia y los precios siguen protegidos (R6).

**Alta manual y unicidad**
- T17 Alta con `sku=bsa-0099` → se guarda `BSA-0099`.
- T18 Alta con `sku=BSA0099` o con `BSA-99` → error de formato y no se crea.
- T19 Alta con `bsa-0015` cuando ya existe `BSA-0015` → error de unicidad con el mensaje de R4.
- T20 Unicidad contra un producto desactivado → también da error.
- T21 A nivel base de datos: `BSA-0001` y `bsa-0001` con `objects.create` → `IntegrityError` (si se agregó la constraint).

**Importación**
- T22 Una fila sin `codigo`, categoría "Bebidas sin Alcohol" → se crea con `BSA-0016` y no aparece ningún `IMP...`.
- T23 `codigo=bsa-0015;precio=999` → actualiza el producto `BSA-0015` (no crea otro) y no cambia su SKU.
- T24 `codigo=COCA15` (producto existente con SKU antiguo) → lo actualiza.
- T25 `codigo=XYZ15` (no existe y no tiene el formato) → la fila se omite con aviso y las demás se importan.

**Alta rápida y búsquedas**
- T26 Recepción por escáner, código desconocido, "Producto nuevo" con categoría "Bebidas sin Alcohol" → SKU `BSA-0016` y el código de barras escaneado guardado.
- T27 POS: buscar `bsa-0015` → agrega el producto.
- T28 Kardex → Registrar entrada con `bsa-0015` → encuentra el producto y suma stock.
- T29 `reporte_sku_fuera_de_formato` lista `COCA15`, no lista `BSA-0015` y no modifica ningún registro.

## 6. Criterios de aceptación

- [ ] Las pruebas T1–T29 pasan.
- [ ] `python manage.py check` sin errores.
- [ ] `python manage.py test` → toda la suite en verde. Informar el número total de pruebas, porque el manual dice 261 en un lugar y 362 en otro.
- [ ] `python manage.py audit_system_bugs` sin hallazgos nuevos.
- [ ] Prueba manual: `/products/461/edit/` → no hay aviso rojo, `BSA-0015` se ve bloqueado, cambiar la descripción se guarda y el SKU sigue siendo `BSA-0015`.
- [ ] Prueba manual: alta de un producto en "Bebidas sin Alcohol" sin SKU → recibe el siguiente `BSA-00NN`.
- [ ] Si hubo SKUs duplicados por mayúsculas: lista entregada y migración **no** aplicada hasta resolverlos.
- [ ] Manual actualizado (sección 12).

## 7. Fuera de alcance

- Renombrar los SKUs antiguos al formato nuevo (solo se reportan, paso 9).
- Cambiar el SKU de un producto existente. Si hace falta, sería una acción aparte, solo del Administrador, con motivo y registro en el log de actividad.
- Cambios al código de barras o al PLU.
