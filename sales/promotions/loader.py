"""
SPEC-37: carga de promociones con sus relaciones precargadas (una consulta por relación, no por promo
ni por renglón; SPEC-FIX-25 R3).
"""
from ..models import Promotion, PromotionComboItem


def attach_relations(promos):
    """Agrega a cada Promotion: target_product_ids, target_category_ids, excluded_ids y combo_spec."""
    ids = [p.id for p in promos]
    products, categories, excluded, combos = {}, {}, {}, {}
    for promo_id, product_id in Promotion.products.through.objects.filter(promotion_id__in=ids).values_list(
            'promotion_id', 'product_id'):
        products.setdefault(promo_id, set()).add(product_id)
    for promo_id, category_id in Promotion.categories.through.objects.filter(promotion_id__in=ids).values_list(
            'promotion_id', 'category_id'):
        categories.setdefault(promo_id, set()).add(category_id)
    for promo_id, product_id in Promotion.excluded_products.through.objects.filter(promotion_id__in=ids).values_list(
            'promotion_id', 'product_id'):
        excluded.setdefault(promo_id, set()).add(product_id)
    combo_ids = [p.id for p in promos if p.promo_type == 'COMBO']
    for promo_id, product_id, qty in (PromotionComboItem.objects.filter(promotion_id__in=combo_ids).order_by(
            'id').values_list('promotion_id', 'product_id', 'quantity') if combo_ids else ()):
        combos.setdefault(promo_id, []).append((product_id, qty))
    for promo in promos:
        promo.target_product_ids = products.get(promo.id, set())
        promo.target_category_ids = categories.get(promo.id, set())
        promo.excluded_ids = excluded.get(promo.id, set())
        promo.combo_spec = tuple(combos.get(promo.id, ()))
    return promos


def load_promotions(day):
    """Promociones activas y vigentes en `day` (de cualquier modo), con sus relaciones."""
    promos = list(Promotion.objects.filter(active=True, start_date__lte=day, end_date__gte=day).order_by('id'))
    return attach_relations(promos)


def load_specs(day):
    from .engine import spec_from_model
    return [spec_from_model(p) for p in load_promotions(day)]
