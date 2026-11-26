"""SPEC-32: lista los productos cuyo SKU no cumple el formato BSA-0015. Solo lectura."""
from django.core.management.base import BaseCommand

from products.models import Product
from products.sku import is_valid_sku


class Command(BaseCommand):
    help = "Lista los productos con SKU fuera del formato BSA-0015 (id, nombre, SKU, categoría). No modifica nada."

    def handle(self, *args, **options):
        products = (Product.objects.filter(sku__isnull=False).select_related('category')
                    .order_by('category__name', 'name').only('id', 'name', 'sku', 'category__name'))
        legacy = [p for p in products if not is_valid_sku(p.sku)]
        if not legacy:
            self.stdout.write("Todos los SKUs tienen el formato BSA-0015.")
            return
        self.stdout.write(f"{'ID':>6}  {'SKU':<20}  {'Categoría':<25}  Producto")
        for p in legacy:
            category = p.category.name if p.category else 'Sin categoría'
            self.stdout.write(f"{p.id:>6}  {p.sku:<20}  {category[:25]:<25}  {p.name}")
        self.stdout.write(f"\n{len(legacy)} producto{'s' if len(legacy) != 1 else ''} con SKU fuera de formato. "
                          "No se modificó nada.")
