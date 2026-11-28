from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.models import User
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.db.models import ProtectedError
from core.decorators import admin_required, role_badge
from .forms import UserForm, UserPasswordForm
from .queries import visible_users_for
from .signals import PROTECTED_DELETE_MSG


def _editable_user(request, pk):
    """
    SPEC-SEC-23: el Administrador gestiona al personal; las cuentas de superusuario
    solo las toca otro superusuario.
    SPEC-36 R3: para quien no es Superadmin, la cuenta técnica no existe (404).
    """
    return get_object_or_404(visible_users_for(request.user), pk=pk)

@admin_required
def user_list(request):
    visible = visible_users_for(request.user).prefetch_related('groups').order_by('-date_joined')
    users = [u for u in visible if not u.is_superuser]
    for u in users:
        u.role = role_badge(u)
    # SPEC-36 R5: los Superadmins se ven solo entre ellos, en "Cuentas técnicas"
    technical = [u for u in visible if u.is_superuser]
    return render(request, 'users/user_list.html', {'users': users, 'technical_users': technical})

@admin_required
def user_create(request):
    if request.method == 'POST':
        form = UserForm(request.POST, actor=request.user)
        if form.is_valid():
            user = form.save()
            messages.success(request, f"Usuario {user.username} creado correctamente.")
            return redirect('users:user_list')
    else:
        form = UserForm(actor=request.user)
    return render(request, 'users/user_form.html', {'form': form, 'title': 'Crear Usuario'})

@admin_required
def user_edit(request, pk):
    user = _editable_user(request, pk)
    if request.method == 'POST':
        form = UserForm(request.POST, instance=user, actor=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, f"Usuario {user.username} actualizado.")
            return redirect('users:user_list')
    else:
        form = UserForm(instance=user, actor=request.user)
    return render(request, 'users/user_form.html', {'form': form, 'title': 'Editar Usuario'})

@admin_required
def user_change_password(request, pk):
    user = _editable_user(request, pk)
    if request.method == 'POST':
        form = UserPasswordForm(request.POST, instance=user)
        if form.is_valid():
            form.save()
            if user.pk == request.user.pk:
                # SPEC-36 R8: el Superadmin (o el Dueño) cambia su propia contraseña sin quedar afuera
                update_session_auth_hash(request, user)
            messages.success(request, f"Contraseña de {user.username} actualizada.")
            return redirect('users:user_list')
    else:
        form = UserPasswordForm(instance=user)
    return render(request, 'users/user_password_form.html', {'form': form, 'user': user})

@admin_required
def user_delete(request, pk):
    user = _editable_user(request, pk)
    if user.is_superuser:
        # SPEC-36 R6: nadie elimina una cuenta de Superadmin, tampoco ella misma
        if request.method == 'POST':
            messages.error(request, PROTECTED_DELETE_MSG)
            return redirect('users:user_list')
        return render(request, 'users/user_confirm_delete.html', {'user': user, 'protected_msg': PROTECTED_DELETE_MSG})
    if request.method == 'POST':
        try:
            user.delete()
        except ProtectedError:
            messages.error(request, 'El usuario tiene un historial operativo protegido. Podés desactivar su cuenta.')
            return redirect('users:user_list')
        messages.success(request, "Usuario eliminado.")
        return redirect('users:user_list')
    return render(request, 'users/user_confirm_delete.html', {'user': user})
