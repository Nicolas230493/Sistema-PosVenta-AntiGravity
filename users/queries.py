"""SPEC-36 R1-R3: el Superadmin (is_superuser) solo lo ven los Superadmins."""
from django.contrib.auth.models import User


def visible_users_for(viewer):
    """Usuarios que `viewer` puede ver en listados, selectores y vistas por id."""
    qs = User.objects.all()
    if viewer is not None and getattr(viewer, 'is_superuser', False):
        return qs
    return qs.filter(is_superuser=False)
