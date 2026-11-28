# SPEC 32 — Permisos configurables por rol (el Dueño y el Superadmin deciden qué hacen el Encargado y el Cajero)

> Si el número 32 ya está usado, renumerar al siguiente libre.
> Proyecto: Impulso Smart POS (Django 6.1.2, Python 3.12).
> Regla de trabajo: **primero las pruebas (deben fallar), después la implementación, después la suite completa.**
> En este spec, "empleado" = rol **Cajero**, "Dueño" = grupo **Administradores** y "Superadmin" = usuario con `is_superuser=True` (el superusuario técnico del manual).

---

## 1. Objetivo

Hoy los permisos de cada rol están fijos en el código (manual, sección 3). El **Dueño** y el **Superadmin** necesitan decidir, desde una pantalla, qué funciones puede usar el **Encargado** y cuáles el **Cajero**. Los dos tienen el mismo acceso a esta configuración y cualquiera de los dos puede cambiarla. Ejemplos:

- Dejar que un Cajero de confianza anule ventas o cargue compras.
- Quitarle al Encargado las devoluciones.
- Dejar que el Encargado vea la Ganancia Neta o cambie precios.

## 2. Principios (no negociables)

1. **Cero cambios al desplegar.** Los valores iniciales reproducen exactamente el comportamiento actual. Todas las pruebas existentes tienen que seguir pasando sin tocarlas.
2. **El control se hace en el servidor**: vistas, APIs (incluida la sincronización offline), formularios y la barrera final de precios en el guardado. Ocultar botones es solo la consecuencia.
3. **Lo que no se permite no aparece**: ni en el menú ni en el HTML. Si alguien entra por URL directa, se lo redirige con un aviso, igual que hoy.
4. **El Dueño y el Superadmin siempre tienen todas las funciones del catálogo.** Sus permisos no se configuran y no se pueden quitar desde la pantalla. El Superadmin sí se identifica aunque no pertenezca al grupo Administradores: `is_superuser` alcanza.
5. **Hay funciones que nunca se delegan** (sección 4.3): unas son del Dueño y el Superadmin, y otras solo del Superadmin.
6. **Todo cambio queda en el log de actividad**: quién (con su rol, Dueño o Superadmin), cuándo, rol afectado, función, valor anterior y valor nuevo.
7. **Los cambios aplican en la siguiente acción** del usuario afectado, sin cerrar sesión.
8. **Nunca se pierde una venta.** Ver la sección 6 para las ventas offline.

## 3. Modelo de datos

```python
# app donde viven los roles/configuración (ej. core/)
class RoleCapability(models.Model):
    role = models.CharField(max_length=20, choices=[("cajero", "Cajero"), ("encargado", "Encargado")])
    code = models.CharField(max_length=60)          # ej. "ventas.anular"
    enabled = models.BooleanField()
    updated_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["role", "code"], name="role_capability_unique")]
```

- El **catálogo** de funciones vive en código (`core/capabilities.py`), no en la base. Cada entrada tiene `code`, `label`, `description`, `area`, `default_cajero`, `default_encargado`, `delegable_a` (qué roles pueden recibirla) y `sensible` (si pide confirmación).
- Si falta una fila en la base, se usa el valor por defecto del catálogo. Así, agregar funciones nuevas en el futuro no exige migración de datos.
- Una migración de datos crea las filas con los valores por defecto. Actualizar también `setup_groups`.

## 4. Catálogo de funciones

### 4.1 Paso 0 obligatorio: relevar el comportamiento actual

Antes de escribir el catálogo, el agente **recorre todas las vistas, APIs y templates** (`grep -rn "role_required\|group\|is_admin\|Encargado\|Cajero\|has_perm" --include=*.py --include=*.html .`) y arma una tabla con **cada chequeo de rol que existe hoy**: archivo, línea, qué protege y qué roles pasan.

**Los valores por defecto salen de esa tabla, no de este spec.** La tabla de 4.2 se basa en el manual. Si el código dice otra cosa, gana el código y el agente informa la diferencia. Todo chequeo de rol que no encaje en una función del catálogo se informa antes de implementar, sin inventar funciones nuevas.

### 4.2 Funciones configurables

C = Cajero, E = Encargado. ✓/✗ = valor por defecto. "Delegable a": a qué roles puede dárselas el Dueño. ⚠ = sensible (pide confirmación al activarla).

| Área | Código | Función | C | E | Delegable a | |
|---|---|---|---|---|---|---|
| Ventas | `pos.vender` | Vender en el POS | ✓ | ✓ | C, E | |
| Ventas | `pos.descuento_recargo` | Aplicar descuento manual / recargo | ✓ | ✓ | C, E | |
| Ventas | `pos.fiado` | Cobrar con Cuenta Corriente (fiado) | ✓ | ✓ | C, E | |
| Ventas | `pos.canje_puntos` | Canjear puntos | ✓ | ✓ | C, E | |
| Ventas | `pos.pedido_sena` | Pedidos con seña (crear y entregar) | ✓ | ✓ | C, E | |
| Ventas | `ventas.historial` | Ver historial de ventas | ✓ | ✓ | C, E | |
| Ventas | `ventas.anular` | Anular ventas | ✗ | ✓ | C, E | ⚠ |
| Ventas | `ventas.devolver` | Devoluciones parciales | ✗ | ✓ | C, E | ⚠ |
| Caja | `caja.abrir` | Abrir caja | ✓ | ✓ | C, E | |
| Caja | `caja.cerrar` | Cerrar caja (a ciegas) | ✓ | ✓ | C, E | |
| Caja | `caja.gasto` | Registrar gasto de Caja Chica | (relevar) | (relevar) | C, E | |
| Caja | `caja.retiro_fuerte` | Retiro a Caja Fuerte | (relevar) | (relevar) | C, E | |
| Caja | `caja.pago_proveedor` | Pagar a proveedor desde Caja Chica | (relevar) | (relevar) | C, E | ⚠ |
| Caja | `caja.panel` | Panel de Caja (KPIs, historial de turnos) | ✗ | ✓ | C, E | |
| Caja | `caja.reportes_cierre` | Ver reportes de cierres ya cerrados | ✗ | ✓ | C, E | |
| Productos | `productos.ver` | Ver listado y fichas de productos | (relevar) | ✓ | C, E | |
| Productos | `productos.editar` | Crear y editar productos (sin precios) | ✗ | ✓ | C, E | |
| Productos | `productos.borrar` | Borrar / desactivar productos y categorías | ✗ | ✓ | C, E | ⚠ |
| Productos | `productos.importar` | Importar productos (Excel/CSV) | ✗ | ✓ | C, E | ⚠ |
| Productos | `productos.exportar` | Exportar inventario y etiquetas | (relevar) | ✓ | C, E | |
| Inventario | `inventario.entrada` | Ingreso rápido (Registrar entrada) | ✗ | ✓ | C, E | |
| Inventario | `inventario.ajuste` | Ajustes de stock | ✗ | ✓ | C, E | ⚠ |
| Inventario | `inventario.bajas` | Bajas / mermas | ✗ | ✓ | C, E | ⚠ |
| Inventario | `inventario.liquidacion` | Liquidación por vencimiento | ✗ | ✓ | C, E | |
| Compras | `compras.cargar` | Compras directas y remitos | ✗ | ✓ | C, E | |
| Compras | `compras.recepcion` | Recepción por escáner | ✗ | ✓ | C, E | |
| Compras | `compras.ordenes` | Órdenes de compra y asistente de pedidos | ✗ | ✓ | C, E | |
| Compras | `proveedores.gestionar` | Proveedores y su cuenta corriente | ✗ | ✓ | C, E | |
| Compras | `proveedores.ranking` | Ranking de proveedores (márgenes) | ✗ | ✗ | E | ⚠ |
| Clientes | `clientes.gestionar` | Crear / editar clientes | (relevar) | ✓ | C, E | |
| Clientes | `clientes.cobrar` | Registrar pagos de fiado | (relevar) | ✓ | C, E | |
| Precios | `precios.cambiar` | Cambiar precio de venta y costo | ✗ | ✗ | **E** | ⚠ |
| Precios | `precios.listas` | Gestionar listas de precios | ✗ | ✗ | **E** | ⚠ |
| Informes | `informes.bi` | Informes / BI | ✗ | ✗ | **E** | ⚠ |
| Informes | `informes.ganancia` | Ganancia Neta | ✗ | ✗ | **E** | ⚠ |
| Informes | `informes.fiscales` | Reportes fiscales (IVA) | (relevar) | (relevar) | **E** | ⚠ |
| Tesorería | `tesoreria.ver` | Ver Caja Grande y libro mayor | ✗ | ✗ | **E** | ⚠ |
| Tesorería | `tesoreria.operar` | Registrar movimientos en Caja Grande | ✗ | ✗ | **E** | ⚠ |

Reglas de dependencia (aplicadas en el servidor; en la pantalla se activan o desactivan en cascada con aviso):
- `tesoreria.operar` requiere `tesoreria.ver`.
- `productos.editar`, `productos.borrar`, `productos.importar` y `productos.exportar` requieren `productos.ver`.
- `ventas.anular` y `ventas.devolver` requieren `ventas.historial`.
- `precios.cambiar` también habilita cambiar precios al importar. Sin este permiso, el importador sigue ignorando los precios, como hoy.

### 4.3 Funciones que nunca se delegan (aparecen bloqueadas en la pantalla)

**Dueño y Superadmin** (los dos, siempre):
Usuarios (Cajeros, Encargados y Administradores) · **Permisos por rol** · Configuración (incluido el interruptor de arqueo ciego/visible) · Actualización masiva de precios · cerrar caja ignorando ventas offline pendientes ("Cerrar igual…") · ver el **esperado y la diferencia del arqueo**.

**Solo Superadmin** (se mantiene como hoy):
Descargar backup · Admin de Django · crear superusuarios, dar permisos técnicos o modificar cuentas de superusuario (protecciones de la sección 19 del manual).

> El arqueo ciego **no** se toca en este spec. Sigue gobernado por el interruptor de la spec 28 (Configuración → "Arqueo de caja"). En la pantalla de permisos se muestra una fila informativa con un enlace a ese interruptor.
>
> **Relevar en el paso 0:** todo lugar donde hoy se verifica "Administrador" sin aceptar `is_superuser`, o al revés. El objetivo es que en las funciones de "Dueño y Superadmin" ambos pasen siempre. Las diferencias encontradas se informan y se corrigen con pruebas.

## 5. Implementación

1. **`core/capabilities.py`**: el catálogo, más estas funciones:
   - `is_owner_or_superadmin(user)`: `user.is_superuser` **o** pertenece al grupo Administradores. Usarla en todas las funciones de "Dueño y Superadmin" de 4.3.
   - `is_superadmin(user)`: `user.is_superuser`. Usarla solo en las de "Solo Superadmin".
   - `has_cap(user, code) -> bool`:
   - `is_owner_or_superadmin(user)` devuelve `True`.
   - Para Cajero o Encargado se lee la matriz. Si el usuario tiene varios grupos, se suman sus permisos.
   - Usuario sin rol: `False`.
   - Código que no está en el catálogo: excepción en DEBUG y `False` en producción, con log.
   - **Caché**: una matriz por proceso con clave de versión (`cache` de Django + `RoleCapability.objects.aggregate(Max("updated_at"))`, o un contador de versión en la configuración). Se invalida al guardar. Dentro de un request se memoiza en `request`.
2. **Decorador / mixin** `@capability_required("ventas.anular")` y `CapabilityRequiredMixin`. Si falta el permiso: redirect con aviso "No tenés permiso para … Pedile al Dueño que lo habilite." en vistas HTML, y 403 JSON en APIs.
3. **Reemplazar todos los chequeos de rol** relevados en el paso 0 por `has_cap` o el decorador. No debe quedar ningún `if user.groups...` suelto para estas funciones (dejar una prueba que lo verifique con grep, T22).
4. **Template tag** `{% if request|can:"ventas.anular" %}` para el menú, los botones y los accesos del Dashboard. El menú lateral y el buscador global (Ctrl+K) se arman a partir de los permisos.
5. **Precios (barrera final):** la barrera actual en el guardado (Dueño o Superadmin) pasa a aceptar también a quien tenga `precios.cambiar`. El historial de precios sigue registrando el usuario y el motivo. La actualización masiva de Herramientas sigue siendo del Dueño y el Superadmin.
6. **Pantalla** `Configuración → Permisos por rol` (**Dueño y Superadmin**; enlace en el menú de usuario, junto a Configuración, visible para los dos):
   - Tabla agrupada por área, con dos columnas de interruptores: **Cajero** y **Encargado**. A la derecha, dos columnas fijas de referencia, **Dueño** y **Superadmin**, con un tilde bloqueado en todas las filas ("siempre"). Cada fila tiene el nombre y una descripción corta.
   - Una celda no delegable a ese rol se ve bloqueada con un candado y el texto "Solo Dueño y Superadmin" o "Solo Encargado".
   - Las filas de 4.3 aparecen al final, bloqueadas, en dos bloques: "Dueño y Superadmin" y "Solo Superadmin". En las de "Solo Superadmin" la columna Dueño se ve con ✗ bloqueado.
   - En la parte de arriba se muestra quién hizo el último cambio y cuándo (ej. "Último cambio: superadmin, 27/11 21:10").
   - Al activar una función ⚠ aparece una confirmación en línea (no una ventana emergente del navegador) con el riesgo explicado. Ej.: "El Encargado podrá cambiar precios y costos. Cada cambio queda en el historial."
   - "Guardar cambios" muestra un resumen de lo que cambió antes de confirmar.
   - "Restaurar valores de fábrica" por rol.
   - Diseño Propuesta C, modo claro/oscuro, apto para celular (en pantallas chicas las columnas pasan a tarjetas por función).
7. **Log de actividad:** una entrada por cada función que cambió: `PERMISO_ROL_CAMBIADO`, con rol afectado, código, antes y después, usuario, **tipo de usuario (Dueño o Superadmin)** e IP. Cualquiera de los dos ve en el log los cambios del otro.
8. **Menú y accesos del Superadmin:** un superusuario que no está en el grupo Administradores tiene que ver el mismo menú completo que el Dueño (Caja Grande, Ganancia Neta, BI, Usuarios, Herramientas, Permisos por rol), más sus opciones exclusivas. Hoy puede pasar que algún menú se arme solo mirando el grupo. Relevarlo y corregirlo.
9. **POS offline:** el POS recibe en la carga de la página un `capabilities` del usuario actual y lo guarda junto con el catálogo, para ocultar y mostrar botones (descuento, fiado, canje, seña) sin conexión. Se refresca en cada carga con conexión y en cada sincronización. Es solo para la interfaz: **la autoridad es el servidor**.
10. **Manual:** reescribir la sección 3 (los roles ahora son configurables por el Dueño y el Superadmin, con la tabla de valores de fábrica y la de 4.3), agregar la pantalla en la sección 18 y una pregunta frecuente en la 22: "Un empleado no ve una función → el Dueño o el Superadmin la habilitan en Configuración → Permisos por rol".

## 6. Ventas offline y permisos revocados

Una venta hecha offline puede llegar al servidor después de que el Dueño le quitó un permiso al Cajero (ej. `pos.fiado` o `pos.descuento_recargo`).

- **La venta se acepta igual**, porque el sistema nunca pierde una venta. Se registra en el log de actividad como `VENTA_OFFLINE_PERMISO_REVOCADO`, con el usuario, la venta y el permiso.
- El Administrador ve en el Dashboard la tarjeta "Ventas sincronizadas con permisos revocados (hoy)", con enlace a cada venta.
- Para las ventas online (con conexión) el control es estricto: sin permiso, el servidor rechaza la operación.

## 7. Pruebas (`tests/test_spec32_permisos.py`)

**Valores de fábrica**
- T1 Después de migrar, la matriz coincide con la tabla relevada en el paso 0, en todas las combinaciones de rol × función.
- T2 **Toda la suite existente pasa sin modificar ninguna prueba** (garantía de "cero cambios").
- T3 Una función que falta en la base usa el valor por defecto del catálogo.

**Aplicación en el servidor**
- T4 El Cajero no puede anular (403 o redirect). El Dueño le activa `ventas.anular` y el mismo Cajero, **sin volver a iniciar sesión**, anula con éxito.
- T5 El Dueño le quita `ventas.devolver` al Encargado → la vista y la API rechazan, y el botón no aparece en el HTML del historial.
- T6 Menú: el HTML del Cajero no contiene el enlace a Compras. Al activarle `compras.cargar`, sí lo contiene.
- T7 URL directa a una función desactivada → redirect con el aviso.
- T8 Con `precios.cambiar` activado, el Encargado cambia el precio desde la ficha y queda en el historial con su usuario. Sin el permiso, la barrera del guardado lo rechaza **aunque se llame a `save()` directamente**.
- T9 Con `precios.cambiar`, el importador actualiza los precios cuando importa el Encargado. Sin el permiso, los ignora y avisa (comportamiento actual).
- T10 `precios.cambiar` no se puede activar para el Cajero: el POST manipulado se rechaza y la base no cambia.
- T11 Las funciones de 4.3 no se pueden delegar por POST manipulado (Usuarios, Permisos, Configuración, backup), lo envíe el Dueño o el Superadmin.
- T12 Dependencias: activar `tesoreria.operar` sin `tesoreria.ver` → error de validación, o activación en cascada con aviso (lo que se implemente, pero coherente en el servidor).
- T13 Un usuario con los grupos Cajero y Encargado → tiene la suma de los permisos de ambos.
- T14 El Dueño y el Superadmin tienen todas las funciones del catálogo, sin importar la matriz (aunque se desactive todo para Cajero y Encargado).
- T14b Un Superadmin **que no pertenece al grupo Administradores** pasa todas las funciones de "Dueño y Superadmin" de 4.3, ve el menú completo y abre Caja Grande, Ganancia Neta, BI, Usuarios y Permisos por rol.
- T14c El Dueño (Administrador sin `is_superuser`) **no** accede a las funciones de "Solo Superadmin": backup, Admin de Django y crear superusuarios (comportamiento actual, sin regresión).
- T15 Un usuario sin rol no accede a nada configurable.

**Pantalla y auditoría**
- T16 El Dueño y el Superadmin abren y guardan `Permisos por rol`. El Encargado y el Cajero reciben un redirect con aviso, aunque tengan todas las funciones activadas.
- T16b El Superadmin le activa `ventas.anular` al Cajero → el Dueño ve el cambio en la pantalla y en el log, y lo puede desactivar. Funciona igual al revés.
- T17 Guardar un cambio crea una entrada `PERMISO_ROL_CAMBIADO` por función, con antes y después y el tipo de usuario (Dueño o Superadmin).
- T18 "Restaurar valores de fábrica" del Cajero vuelve a la tabla del paso 0 y lo registra en el log.
- T19 Caché: después de guardar, el siguiente request del usuario afectado ve el cambio (ni antes ni nunca).

**Offline**
- T20 Una venta offline con fiado de un Cajero a quien después se le quitó `pos.fiado` → se sincroniza, se graba **una sola vez** y deja el log `VENTA_OFFLINE_PERMISO_REVOCADO`.
- T21 La misma venta online sin el permiso → rechazada.

**Higiene del código**
- T22 Prueba estática: no quedan chequeos directos de grupo (`groups.filter(name=`, `is_cajero`, etc.) en las vistas para funciones del catálogo. Lista blanca para los lugares de 4.3.
- T23 Cada `code` usado en `@capability_required` / `has_cap` / `can` existe en el catálogo (recorrer el código fuente).

## 8. Criterios de aceptación

- [ ] Tabla del paso 0 entregada, con las diferencias contra el manual explicadas.
- [ ] T1–T23 pasan, y toda la suite anterior pasa **sin cambios**.
- [ ] `python manage.py check`, `test` y `audit_system_bugs` en verde. Informar el total de pruebas.
- [ ] Prueba manual: como dueño, activarle "Anular ventas" al Cajero → entrar como cajero en otra ventana → aparece "Anular" en el historial y funciona → desactivarlo → al recargar ya no aparece.
- [ ] Prueba manual: activarle "Cambiar precio" al Encargado → cambia el precio de `BSA-0015` → el historial de precios muestra su usuario.
- [ ] Prueba manual: entrar como superadmin → abrir Permisos por rol → quitarle "Devoluciones" al Encargado → entrar como dueño → la pantalla muestra el cambio y "Último cambio: superadmin".
- [ ] Manual actualizado (secciones 3, 18 y 22).

## 9. Fuera de alcance

- Permisos por usuario individual (excepciones a la regla del rol). Posible spec futuro.
- Crear roles nuevos además de Cajero y Encargado.
- Que el Superadmin restrinja lo que puede hacer el Dueño (el Dueño sigue teniendo todo, salvo lo técnico de "Solo Superadmin").
- Cambiar el funcionamiento del arqueo ciego (spec 28).
- Permisos por horario o por sucursal.
