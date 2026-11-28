# SPEC 35 — El Superadmin no aparece en Usuarios y no se puede eliminar

> Si el número 35 ya está usado, renumerar al siguiente libre.
> Proyecto: Impulso Smart POS (Django 6.1.2, Python 3.12).
> "Superadmin" = usuario con `is_superuser=True`. "Dueño" = grupo Administradores sin `is_superuser`.
> Relacionado con: manual sección 19 (protecciones de usuarios), sección 20 (`ensure_superuser`) y SPEC 32.
> Regla de trabajo: **primero las pruebas (deben fallar), después la implementación, después la suite completa.**

---

## 1. Objetivo

La cuenta del Superadmin es la cuenta técnica (soporte, mantenimiento, backups). El Dueño y los empleados no tienen por qué verla ni tocarla. Hoy:

- Aparece en el listado de **Usuarios** junto a los empleados.
- Cualquier camino que permita eliminarla (pantalla de Usuarios, Admin de Django o el propio Superadmin borrándose) puede dejar el sistema **sin acceso técnico**.

## 2. Resultado esperado

### 2.1 Oculto

- **R1.** En `Usuarios`, el Dueño **no ve** a ningún Superadmin: ni en el listado, ni en el contador, ni en los filtros, ni en la paginación.
- **R2.** Tampoco aparece en los **selectores** de usuarios para quien no es Superadmin: filtros por cajero del historial de ventas, del Panel de Caja y de los reportes, el "responsable" de un turno, el buscador global (Ctrl+K) y cualquier API o JSON que liste usuarios.
- **R3.** Si el Dueño entra por URL directa a ver, editar, cambiar la contraseña o eliminar a un Superadmin (ej. `/users/1/edit/`), recibe **404**, como si no existiera. Así no se revela la cuenta.
- **R4.** **Los registros históricos no se ocultan.** Si el Superadmin hizo una venta, abrió un turno, cambió un precio o permisos (SPEC 32/33) o bajó un backup, el log de actividad, el historial de precios, las ventas y los reportes siguen mostrando su usuario. El Dueño tiene que poder saber qué se hizo y quién lo hizo.
- **R5.** El **Superadmin sí se ve a sí mismo y a los demás Superadmins** en `Usuarios`, en una sección aparte al final ("Cuentas técnicas"), con la etiqueta **Superadmin** y sin el botón Eliminar.

### 2.2 No se puede eliminar

- **R6.** **Nadie puede eliminar una cuenta de Superadmin desde el sistema**: ni el Dueño, ni otro Superadmin, ni el propio Superadmin, ni desde la pantalla de Usuarios, ni desde el Admin de Django, ni con borrados masivos.
- **R7.** La protección está en el **modelo** (no solo en la pantalla): una señal `pre_delete` sobre `User` lanza `ProtectedError` si `is_superuser=True`. Esto cubre `instance.delete()` y `QuerySet.delete()`, porque Django envía la señal por cada objeto cuando hay receptores conectados.
- **R8.** Tampoco se puede **neutralizar la cuenta** desde la interfaz, porque equivale a eliminarla:
  - quitarle `is_superuser`;
  - desactivarla (`is_active=False`);
  - cambiarle el nombre de usuario;
  - que el Dueño le cambie la contraseña o el email (esto ya está en la sección 19 del manual; verificarlo).
  El Superadmin sí puede cambiar **su propia** contraseña y su email.
- **R9.** En el **Admin de Django**: sin la acción "Eliminar" para los Superadmins (`has_delete_permission` devuelve `False` para ese objeto). Los campos `is_superuser`, `is_active` y `username` quedan **solo lectura** cuando el usuario editado es Superadmin. La acción masiva "Eliminar seleccionados" excluye a los Superadmins y avisa ("Se omitieron N cuentas técnicas protegidas").

### 2.3 Única salida controlada (servidor)

- **R10.** Para dar de baja un Superadmin **de verdad** (ej. cambio de proveedor técnico), la única vía es un comando en el servidor:
  ```
  python manage.py quitar_superadmin <usuario> --confirmar
  ```
  - Le quita `is_superuser`/`is_staff` y lo desactiva. **No lo borra**: se conservan sus registros históricos.
  - **Se niega si quedaría cero Superadmins activos.**
  - Deja un registro `SUPERADMIN_QUITADO` en el log de actividad.
  - Sin `--confirmar`, solo muestra qué haría.
- `ensure_superuser` sigue funcionando igual (crea o repara el Superadmin con las variables de entorno).

## 3. Pasos para el agente

1. **Relevar** todos los lugares que listan, buscan o seleccionan usuarios: vistas de Usuarios, forms con `ModelChoiceField(User)`, filtros de reportes, el buscador global, las APIs y los templates. Relevar también todos los caminos de borrado o desactivación: vista de eliminar, Admin, acciones masivas y comandos.
2. Crear en un solo lugar (ej. `accounts/queries.py`, o la app de usuarios):
   ```python
   def visible_users_for(viewer):
       qs = User.objects.all()
       return qs if viewer.is_superuser else qs.filter(is_superuser=False)
   ```
   Usarla en **todos** los listados y selectores del paso 1. Para buscar un usuario por id en vistas de edición y eliminación: `get_object_or_404(visible_users_for(request.user), pk=pk)`, que da el 404 de R3.
3. Señal `pre_delete` (R7) en `apps.py` → `ready()`, con el mensaje "Las cuentas de Superadmin están protegidas y no se pueden eliminar."
4. Validación en el form de edición de usuarios: si el usuario editado es Superadmin, ignorar los cambios de `is_superuser`, `is_active` y `username`. Si el que edita no es Superadmin, la vista ya devolvió 404 (R3).
   Validación en el **modelo** (`clean()` o en `save()` con el valor anterior): bloquear la transición `is_superuser True→False` e `is_active True→False` salvo con una bandera interna que **solo** activa el comando de R10 (ej. `user._allow_superadmin_removal = True`).
5. `UserAdmin`: `has_delete_permission`, `get_readonly_fields`, y la acción masiva filtrada (R9).
6. Pantalla de Usuarios: sección "Cuentas técnicas" visible solo para Superadmins (R5), con la etiqueta y sin el botón Eliminar.
7. Comando `quitar_superadmin` (R10).
8. **Manual:** sección 19 (el Superadmin no aparece en Usuarios y está protegido), sección 21 (comando `quitar_superadmin`) y sección 22 (pregunta: "No veo al usuario superadmin en la lista": es intencional).

## 4. Pruebas (`tests/test_spec35_superadmin.py`)

**Oculto**
- T1 El Dueño abre `Usuarios` → el HTML no contiene el nombre de usuario del Superadmin y el contador no lo incluye.
- T2 El Dueño usa el filtro por cajero del historial de ventas y el del Panel de Caja → el Superadmin no está en las opciones.
- T3 El buscador global (Ctrl+K) buscando el nombre del Superadmin, como Dueño → sin resultados de usuario.
- T4 La API o JSON que lista usuarios, consultada por el Dueño → no lo incluye.
- T5 El Dueño hace GET y POST a ver, editar, cambiar la contraseña y eliminar al Superadmin por URL directa → **404** en todos, y la base no cambia.
- T6 El Superadmin abre `Usuarios` → ve "Cuentas técnicas" con su cuenta, la etiqueta Superadmin y **sin** botón Eliminar.
- T7 Una venta hecha por el Superadmin → el Dueño la ve en el historial con ese usuario (R4). Lo mismo en el log de actividad y el historial de precios.

**No se puede eliminar**
- T8 `superadmin.delete()` → `ProtectedError` y el usuario sigue existiendo.
- T9 `User.objects.filter(is_superuser=True).delete()` → `ProtectedError`. `User.objects.all().delete()` con usuarios comunes y un Superadmin → no borra al Superadmin (y la transacción no deja borrados a medias).
- T10 El Superadmin intenta eliminar su propia cuenta desde la pantalla → bloqueado con el aviso.
- T11 Un segundo Superadmin intenta eliminar al primero desde la pantalla y desde el Admin → bloqueado.
- T12 Admin de Django: la página del Superadmin no tiene el enlace "Eliminar", y un POST a `/admin/auth/user/<id>/delete/` → 403 y sigue existiendo.
- T13 Admin, acción masiva "Eliminar seleccionados" con 2 usuarios comunes + 1 Superadmin → se borran los 2 y aparece el aviso de omitidos.

**No se puede neutralizar**
- T14 Formulario o Admin: quitarle `is_superuser`, desactivarlo o cambiarle el `username` → no se aplica.
- T15 `user.is_superuser = False; user.save()` en código, sin la bandera → error de validación.
- T16 El Superadmin cambia su propia contraseña y su email → funciona.

**Salida controlada**
- T17 `quitar_superadmin tecnico2 --confirmar` con 2 Superadmins → `tecnico2` queda sin superusuario, desactivado y **no borrado**. Sus ventas y logs siguen apuntando a él. Queda `SUPERADMIN_QUITADO` en el log.
- T18 `quitar_superadmin` con un solo Superadmin → se niega y no cambia nada.
- T19 Sin `--confirmar` → solo informa y no cambia nada.
- T20 `ensure_superuser` sigue creando y reparando el Superadmin (pruebas existentes en verde).

**No regresión**
- T21 El Dueño sigue creando, editando y eliminando Cajeros y Encargados con normalidad.
- T22 Las protecciones de la sección 19 siguen vigentes: el Dueño no puede crear Superadmins ni quitarse su propio rol.

## 5. Criterios de aceptación

- [ ] Tabla del paso 1 entregada (listados, selectores y caminos de borrado).
- [ ] T1–T22 pasan, y la suite anterior también.
- [ ] `python manage.py check`, `test` y `audit_system_bugs` en verde. Informar el total de pruebas.
- [ ] Prueba manual: entrar como dueño → Usuarios no muestra al superadmin → escribir `/users/<id del superadmin>/edit/` → página no encontrada.
- [ ] Prueba manual: entrar como superadmin → ve "Cuentas técnicas" sin botón Eliminar → en `/admin/` tampoco puede borrarse.
- [ ] Manual actualizado (secciones 19, 21 y 22).

## 6. Fuera de alcance

- Ocultar al Superadmin en registros históricos (ventas, log, historial de precios): se mantiene visible a propósito (R4).
- Ocultar la cuenta a quien tenga acceso al servidor o a la base de datos.
