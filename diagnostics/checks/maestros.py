"""SPEC-38 §4.2 — Datos maestros."""
import re
import unicodedata
from difflib import SequenceMatcher

from .base import AREA_MASTER, FIX_GUIDED, FIX_MANUAL, MAX_HITS, Check, Hit, record, url
from .registry import register


def _plain(text):
    text = unicodedata.normalize('NFKD', text or '').encode('ascii', 'ignore').decode().lower()
    text = re.sub(r'[^a-z0-9 ]+', ' ', text)
    words = [re.sub(r'(es|s)$', '', w) if len(w) > 3 else w for w in text.split()]
    return ' '.join(words)


@register
class CategoriasParecidas(Check):
    code = 'categoria.parecidas'
    title = 'Categorías con nombres casi iguales'
    explanation = 'Hay categorías que parecen la misma escrita de otra forma ("Bebida" / "Bebidas").'
    why = 'Los informes por categoría y las promos por categoría quedan repartidos en dos.'
    area = AREA_MASTER
    severity = 'aviso'
    fix_kind = FIX_MANUAL

    def run(self):
        from products.models import Category
        cats = list(Category.objects.values_list('id', 'name').order_by('id'))
        plain = {pk: _plain(name) for pk, name in cats}
        hits = []
        for i, (a, name_a) in enumerate(cats):
            for b, name_b in cats[i + 1:]:
                if plain[a] == plain[b] or SequenceMatcher(None, plain[a], plain[b]).ratio() >= 0.9:
                    hits.append(Hit(key=f'categories:{a}-{b}', message=f"«{name_a}» y «{name_b}» parecen la misma categoría.",
                                    records=[record(name_a, url('products:category_update', a), 'Category', a),
                                             record(name_b, url('products:category_update', b), 'Category', b)],
                                    data={'ids': [a, b], 'names': [name_a, name_b]},
                                    tech=f"Category ids={a},{b}: nombres casi iguales ({name_a!r} / {name_b!r})"))
        return hits[:MAX_HITS]


@register
class ClienteTelefono(Check):
    code = 'cliente.telefono'
    title = 'Teléfono que no sirve para WhatsApp'
    explanation = 'El teléfono de un cliente no se puede convertir al formato de WhatsApp (54 9 + área + número).'
    why = 'No le vas a poder mandar el ticket ni recordatorios por WhatsApp.'
    area = AREA_MASTER
    severity = 'info'
    fix_kind = FIX_GUIDED

    def run(self):
        from customers.models import Customer
        from customers.phones import whatsapp_number
        hits = []
        for pk, name, phone in Customer.objects.exclude(phone__isnull=True).exclude(phone='').values_list(
                'id', 'full_name', 'phone').iterator():
            if not whatsapp_number(phone):
                hits.append(Hit(key=f'customer:{pk}', message=f"El teléfono de {name} no sirve para WhatsApp.",
                                records=[record(name, url('customers:customer_update', pk), 'Customer', pk)],
                                data={'customer_id': pk, 'phone_digits': len(re.sub(r'\D', '', phone))},
                                tech=f"Customer id={pk}: teléfono no normalizable"))
                if len(hits) >= MAX_HITS:
                    break
        return hits

    def links(self, finding):
        return [('Ir a la ficha', url('customers:customer_update', finding.data['customer_id']))]


@register
class UsuarioSinRol(Check):
    code = 'usuario.sin_rol'
    title = 'Usuario activo sin rol'
    explanation = 'Un usuario puede entrar al sistema pero no tiene rol (Dueño, Encargado o Cajero).'
    why = 'No puede trabajar, o queda con accesos que nadie decidió.'
    area = AREA_MASTER
    severity = 'importante'
    fix_kind = FIX_GUIDED

    def run(self):
        from django.contrib.auth import get_user_model
        from core.capabilities import has_role
        users = get_user_model().objects.filter(is_active=True, is_superuser=False).prefetch_related('groups')
        return [Hit(key=f'user:{u.pk}', message=f"El usuario «{u.username}» no tiene rol.",
                    records=[record(u.username, url('users:user_edit', u.pk), 'User', u.pk)],
                    data={'user_id': u.pk}, tech=f"User id={u.pk} activo sin grupo de rol")
                for u in users if not has_role(u)][:MAX_HITS]

    def links(self, finding):
        return [('Ir a Usuarios', url('users:user_edit', finding.data['user_id']))]


@register
class SinSuperadmin(Check):
    code = 'usuario.superadmin'
    title = 'No hay ningún Superadmin activo'
    explanation = 'No existe un usuario Superadmin activo (SPEC-35).'
    why = 'Nadie puede entrar a la administración técnica ni recuperar accesos.'
    area = AREA_MASTER
    severity = 'critico'
    fix_kind = FIX_MANUAL

    def run(self):
        from django.contrib.auth import get_user_model
        if get_user_model().objects.filter(is_active=True, is_superuser=True).exists():
            return []
        return [Hit(key='superadmin', message='No hay ningún Superadmin activo. Correr `python manage.py ensure_superuser`.',
                    data={'superadmins': 0}, tech='Sin User is_superuser=True activo: correr ensure_superuser')]
