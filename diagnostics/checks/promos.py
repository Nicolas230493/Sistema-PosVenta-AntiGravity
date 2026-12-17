"""SPEC-38 §4.2 — Promociones (SPEC-37)."""
from django.utils import timezone

from .base import AREA_PROMOS, FIX_AUTO, FIX_GUIDED, MAX_HITS, Check, Hit, record, url
from .registry import register


def _promo_record(pk, name):
    return record(name, url('promotions:edit', pk), 'Promotion', pk)


def _deactivate(pk, name):
    from sales.models import Promotion
    promo = Promotion.objects.select_for_update().filter(pk=pk).first()
    if promo is None:
        from ..runner import FixError
        raise FixError('La promo ya no existe.')
    before = promo.active
    Promotion.objects.filter(pk=pk).update(active=False)
    return {'action': f"Promo «{promo.name}» desactivada", 'before': {'promotion_id': pk, 'active': before},
            'after': {'promotion_id': pk, 'active': False}}


@register
class PromoVencidaActiva(Check):
    code = 'promo.vencida_activa'
    title = 'Promo vencida que sigue activa'
    explanation = 'Una promo activa tiene su fecha de fin en el pasado.'
    why = 'No se aplica, pero ensucia el listado y confunde al cargar promos nuevas.'
    area = AREA_PROMOS
    severity = 'aviso'
    fix_kind = FIX_AUTO

    def run(self):
        from sales.models import Promotion
        today = timezone.localdate()
        rows = Promotion.objects.filter(active=True, end_date__lt=today).values_list('id', 'name', 'end_date')
        return [Hit(key=f'promo:{pk}', message=f"La promo «{name}» venció el {end:%d/%m/%Y} y sigue activa.",
                    records=[_promo_record(pk, name)], data={'promotion_id': pk, 'name': name, 'end': str(end)},
                    tech=f"Promotion id={pk}: active, end_date {end}") for pk, name, end in rows.order_by('end_date')[:MAX_HITS]]

    def preview(self, finding, option=None, params=None):
        return [f"La promo «{finding.data['name']}» queda desactivada (no se borra; se puede duplicar o reactivar)."]

    def apply(self, finding, *, option=None, params=None, user=None):
        return _deactivate(finding.data['promotion_id'], finding.data['name'])


@register
class PromoInvalida(Check):
    code = 'promo.invalida'
    title = 'Promo por cantidad sobre un producto pesable'
    explanation = 'Un pack, N×M, 2da unidad o combo incluye un producto que se vende por kg, litro o metro.'
    why = 'Esas promos cuentan unidades enteras: con pesables el descuento sale mal.'
    area = AREA_PROMOS
    severity = 'importante'
    fix_kind = FIX_AUTO

    def run(self):
        from sales.models import Promotion
        hits = []
        promos = (Promotion.objects.filter(active=True, promo_type__in=Promotion.QUANTITY_TYPES)
                  .prefetch_related('products', 'combo_items__product'))
        for promo in promos:
            weighed = promo.weighed_conflicts()
            if weighed:
                hits.append(Hit(key=f'promo:{promo.pk}',
                                message=f"La promo «{promo.name}» ({promo.get_promo_type_display()}) incluye pesables: "
                                        + ', '.join(weighed) + '.',
                                records=[_promo_record(promo.pk, promo.name)],
                                data={'promotion_id': promo.pk, 'name': promo.name, 'weighed': sorted(weighed)},
                                tech=f"Promotion id={promo.pk} tipo {promo.promo_type} con productos fraccionables"))
        return hits[:MAX_HITS]

    def preview(self, finding, option=None, params=None):
        return [f"La promo «{finding.data['name']}» queda desactivada. Para pesables usá un descuento porcentual."]

    def apply(self, finding, *, option=None, params=None, user=None):
        return _deactivate(finding.data['promotion_id'], finding.data['name'])


@register
class PromoSuperpuesta(Check):
    code = 'promo.superpuesta'
    title = 'Promos no combinables superpuestas'
    explanation = 'Dos promos automáticas no combinables cubren el mismo producto en las mismas fechas.'
    why = 'Solo una se aplica y puede no ser la que esperás.'
    area = AREA_PROMOS
    severity = 'aviso'
    fix_kind = FIX_GUIDED

    def run(self):
        from products.models import Product
        from sales.models import Promotion
        today = timezone.localdate()
        promos = list(Promotion.objects.filter(active=True, combinable=False, mode=Promotion.MODE_AUTO,
                                               end_date__gte=today)
                      .prefetch_related('products', 'categories', 'excluded_products').order_by('id'))
        if len(promos) < 2:
            return []
        all_ids = None
        scopes = {}
        for promo in promos:
            if promo.applies_to_all:
                if all_ids is None:
                    all_ids = set(Product.objects.values_list('id', flat=True))
                ids = set(all_ids)
            else:
                ids = {p.pk for p in promo.products.all()}
                cats = [c.pk for c in promo.categories.all()]
                if cats:
                    ids |= set(Product.objects.filter(category_id__in=cats).values_list('id', flat=True))
            ids -= {p.pk for p in promo.excluded_products.all()}
            scopes[promo.pk] = ids
        hits = []
        for i, a in enumerate(promos):
            for b in promos[i + 1:]:
                if a.start_date > b.end_date or b.start_date > a.end_date:
                    continue
                common = scopes[a.pk] & scopes[b.pk]
                if not common:
                    continue
                hits.append(Hit(
                    key=f'promos:{a.pk}-{b.pk}',
                    message=f"«{a.name}» y «{b.name}» no son combinables y cubren {len(common)} productos en las mismas fechas.",
                    records=[_promo_record(a.pk, a.name), _promo_record(b.pk, b.name)],
                    data={'promos': [{'id': a.pk, 'name': a.name}, {'id': b.pk, 'name': b.name}],
                          'common': len(common)},
                    tech=f"Promotion ids={a.pk},{b.pk}: no combinables, {len(common)} productos en común"))
        return hits[:MAX_HITS]

    def options(self, finding):
        return [{'value': str(p['id']), 'label': f"Queda «{p['name']}» (la otra se desactiva)", 'input': None}
                for p in finding.data['promos']]

    def preview(self, finding, option=None, params=None):
        option = str(option or self.default_option(finding))
        keep = next((p for p in finding.data['promos'] if str(p['id']) == option), None)
        if keep is None:
            from ..runner import FixError
            raise FixError('Elegí cuál promo queda.')
        other = next(p for p in finding.data['promos'] if p['id'] != keep['id'])
        return [f"«{keep['name']}» sigue activa.", f"«{other['name']}» queda desactivada (no se borra)."]

    def apply(self, finding, *, option=None, params=None, user=None):
        self.preview(finding, option)
        other = next(p for p in finding.data['promos'] if str(p['id']) != str(option))
        return _deactivate(other['id'], other['name'])
