"""
SPEC-32: SKU con formato oficial BSA-0015 (siglas de la categoría, guion y correlativo).

El formato se valida en los puntos de entrada (alta manual, alta rápida, importación), nunca en
el modelo: los SKUs antiguos fuera de formato siguen funcionando y no se re-validan al editar.
"""
import re
import unicodedata
from collections import Counter

from django.db import IntegrityError, transaction

SKU_REGEX = re.compile(r'^[A-Z]{2,5}-\d{4,6}$')
SKU_FORMAT_ERROR = ("El SKU debe tener el formato BSA-0015: "
                    "2 a 5 letras, guion y 4 a 6 números.")
SKU_LOCKED_HELP = "El SKU identifica al producto y no se modifica."
DEFAULT_PREFIX = 'GEN'
MAX_ATTEMPTS = 5


def normalize_sku(value):
    """Solo strip() y mayúsculas: nunca se quitan guiones ni ceros."""
    return (value or '').strip().upper()


def is_valid_sku(value):
    return bool(SKU_REGEX.match(value or ''))


def duplicate_error(sku, exclude_pk=None):
    """Mensaje de R4 si otro producto (activo o no) ya tiene ese SKU, sin distinguir mayúsculas."""
    from .models import Product
    other = Product.objects.filter(sku__iexact=sku).exclude(pk=exclude_pk).first()
    if other is None:
        return None
    return f"Ya existe otro producto con el SKU {other.sku} ({other.name})."


def _ascii_words(text):
    t = unicodedata.normalize('NFKD', text or '').encode('ascii', 'ignore').decode()
    return re.sub(r'[^A-Za-z ]', ' ', t).upper().split()


def initials_for(name):
    """Iniciales de cada palabra (sin acentos, Ñ→N, solo A–Z) hasta 5; una sola palabra → 3 letras."""
    words = _ascii_words(name)
    prefix = ''.join(word[0] for word in words)[:5]
    if len(prefix) == 1:
        prefix = words[0][:3]
    return prefix if len(prefix) >= 2 else DEFAULT_PREFIX


def prefix_for_category(category):
    """Prefijo más usado en la categoría; si no hay SKUs oficiales, sus siglas; sin categoría, GEN."""
    if category is None:
        return DEFAULT_PREFIX
    from .models import Product
    skus = Product.objects.filter(category=category, sku__isnull=False).values_list('sku', flat=True)
    counts = Counter(sku.split('-')[0] for sku in skus if is_valid_sku(sku))
    if counts:
        return counts.most_common(1)[0][0]
    return initials_for(category.name)


def next_sku(prefix, minimum=0):
    """Mayor correlativo existente con ese prefijo (incluye desactivados) + 1, con 4 dígitos."""
    from .models import Product
    pattern = re.compile(rf'^{re.escape(prefix)}-(\d+)$', re.IGNORECASE)
    numbers = (pattern.match(sku) for sku in
               Product.objects.filter(sku__istartswith=f'{prefix}-').values_list('sku', flat=True))
    highest = max((int(m.group(1)) for m in numbers if m), default=0)
    return f'{prefix}-{max(highest, minimum) + 1:04d}'


def _sku_number(sku):
    return int(sku.rsplit('-', 1)[1])


def save_with_auto_sku(product, **save_kwargs):
    """
    Guarda un producto nuevo; si no trae SKU, lo genera (R2). Si el guardado choca con la
    unicidad del SKU (otra alta simultánea), reintenta con el número siguiente.
    """
    if product.sku:
        product.save(**save_kwargs)
        return product
    prefix = prefix_for_category(product.category)
    minimum = 0
    for attempt in range(MAX_ATTEMPTS):
        product.sku = next_sku(prefix, minimum)
        try:
            with transaction.atomic():
                product.save(**save_kwargs)
            return product
        except IntegrityError:
            from .models import Product
            taken = Product.objects.filter(sku__iexact=product.sku).exclude(pk=product.pk).exists()
            product.pk = None
            if not taken or attempt == MAX_ATTEMPTS - 1:
                product.sku = None
                raise
            minimum = _sku_number(product.sku)
    return product  # inalcanzable
