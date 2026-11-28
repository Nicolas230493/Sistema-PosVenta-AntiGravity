"""
SPEC-36 R7/R8: protección de las cuentas de Superadmin a nivel modelo.
- pre_delete: ninguna cuenta con is_superuser se borra (instance.delete() y QuerySet.delete()).
- pre_save: no se le quita is_superuser ni se la desactiva, salvo con la bandera interna
  `_allow_superadmin_removal` que solo pone el comando `quitar_superadmin`.
"""
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.db.models.signals import pre_delete, pre_save
from django.dispatch import receiver

PROTECTED_DELETE_MSG = 'Las cuentas de Superadmin están protegidas y no se pueden eliminar.'
PROTECTED_CHANGE_MSG = ('Las cuentas de Superadmin no se pueden desactivar ni dejar de ser Superadmin desde '
                        'el sistema. La única vía es el comando del servidor "quitar_superadmin".')
_GUARDED_FIELDS = {'is_superuser', 'is_active'}


@receiver(pre_delete, sender=User, dispatch_uid='spec36_protect_superadmin_delete')
def protect_superadmin_delete(sender, instance, **kwargs):
    if instance.is_superuser:
        raise ProtectedError(PROTECTED_DELETE_MSG, [instance])


@receiver(pre_save, sender=User, dispatch_uid='spec36_protect_superadmin_neutralize')
def protect_superadmin_neutralize(sender, instance, update_fields=None, raw=False, **kwargs):
    if raw or instance.pk is None or getattr(instance, '_allow_superadmin_removal', False):
        return
    if instance.is_superuser and instance.is_active:
        return
    # El login guarda solo last_login: no hace falta consultar
    if update_fields is not None and not (_GUARDED_FIELDS & set(update_fields)):
        return
    was_active_superuser = sender._default_manager.filter(
        pk=instance.pk, is_superuser=True).values_list('is_active', flat=True).first()
    if was_active_superuser is None:
        return  # no era Superadmin
    if not instance.is_superuser or (was_active_superuser and not instance.is_active):
        raise ValidationError(PROTECTED_CHANGE_MSG)
