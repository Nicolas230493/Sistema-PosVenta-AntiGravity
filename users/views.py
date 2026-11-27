from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.models import User
from django.contrib import messages
from django.db.models import ProtectedError
from core.decorators import admin_required, role_badge
from .forms import UserForm, UserPasswordForm


def _editable_user(request, pk):
    """
    SPEC-SEC-23: el Administrador gestiona al personal; las cuentas de superusuario
    solo las toca otro superusuario.
    """
    user = get_object_or_404(User, pk=pk)
    if user.is_superuser and not request.user.is_superuser:
        messages.error(request, "Solo un superusuario puede modificar una cuenta de superusuario.")
        return None
    return user

@admin_required
def user_list(request):
    users = User.objects.prefetch_related('groups').order_by('-date_joined')
    for u in users:
        u.role = role_badge(u)
    return render(request, 'users/user_list.html', {'users': users})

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
    if user is None:
        return redirect('users:user_list')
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
    if user is None:
        return redirect('users:user_list')
    if request.method == 'POST':
        form = UserPasswordForm(request.POST, instance=user)
        if form.is_valid():
            form.save()
            messages.success(request, f"Contraseña de {user.username} actualizada.")
            return redirect('users:user_list')
    else:
        form = UserPasswordForm(instance=user)
    return render(request, 'users/user_password_form.html', {'form': form, 'user': user})

@admin_required
def user_delete(request, pk):
    user = _editable_user(request, pk)
    if user is None:
        return redirect('users:user_list')
    if request.method == 'POST':
        try:
            user.delete()
        except ProtectedError:
            messages.error(request, 'El usuario tiene un historial operativo protegido. Podés desactivar su cuenta.')
            return redirect('users:user_list')
        messages.success(request, "Usuario eliminado.")
        return redirect('users:user_list')
    return render(request, 'users/user_confirm_delete.html', {'user': user})
