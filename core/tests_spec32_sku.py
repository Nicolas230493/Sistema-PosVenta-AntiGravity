"""
SPEC-32 (archivo SPEC_31_SKU_ESTABLE.md, renumerada porque el 31 ya lo usa SPEC-POS-UI-31):
SKU con formato BSA-0015, generado automáticamente, que no cambia al editar y se busca sin
distinguir mayúsculas.
"""
import json
import shutil
import subprocess
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from core.decorators import ROLE_ADMIN, ROLE_MANAGER, set_user_role
from products import sku as sku_mod
from products.barcodes import resolve_code
from products.models import Category, Product
from products.sku import is_valid_sku, normalize_sku

PASSWORD = 'Clave-Segura-2026!'
NODE = shutil.which('node')
BARCODE_JS = settings.BASE_DIR / 'static' / 'js' / 'barcode-tools.js'


def _user(username, role):
    user = User.objects.create_user(username=username, password=PASSWORD)
    set_user_role(user, role)
    return user


def _form_data(product, **overrides):
    data = {
        'sku': product.sku or '', 'barcode': product.barcode or '', 'plu': '', 'name': product.name,
        'unit': product.unit, 'category': product.category_id or '', 'description': product.description or '',
        'price': str(product.price), 'cost_price': str(product.cost_price), 'peso_kg': '',
        'tax_rate': str(product.tax_rate), 'stock': str(product.stock), 'min_stock': str(product.min_stock),
        'expiry_date': '', 'supplier': '',
    }
    data.update(overrides)
    return data


# ----------------------------------------------------------------------------------------------
# Formato
# ----------------------------------------------------------------------------------------------
class SkuFormatTests(SimpleTestCase):
    def test_t1_valid_skus(self):
        for value in ('BSA-0015', 'PO-0123', 'CARNE-0042', 'BSA-10000', 'LIM-0001'):
            self.assertTrue(is_valid_sku(value), value)

    def test_t2_invalid_skus(self):
        for value in ('BSA0015', 'BSA-15', 'BSA 0015', 'B-0001', 'BSA-00A1', 'ÑAN-0001', 'BSA-0015-X', '',
                      'ABCDEF-0001', None, 'bsa-0015'):
            self.assertFalse(is_valid_sku(value), value)

    def test_t3_normalize_keeps_dash_and_zeros(self):
        self.assertEqual(normalize_sku(' bsa-0015 '), 'BSA-0015')
        self.assertEqual(normalize_sku(None), '')
        self.assertEqual(normalize_sku('lim-0001'), 'LIM-0001')


# ----------------------------------------------------------------------------------------------
# Generación automática
# ----------------------------------------------------------------------------------------------
class SkuGenerationTests(TestCase):
    def setUp(self):
        self.bsa = Category.objects.create(name='Bebidas sin Alcohol')
        Product.objects.create(sku='BSA-0014', name='Agua 2 L', price=Decimal('900'), category=self.bsa)
        Product.objects.create(sku='BSA-0015', name='7Up 1.5 L', price=Decimal('2500'), category=self.bsa)

    def _new(self, category, name='Nuevo'):
        product = Product(name=name, price=Decimal('100'), category=category)
        sku_mod.save_with_auto_sku(product)
        return product

    def test_t4_next_number_in_category(self):
        self.assertEqual(self._new(self.bsa).sku, 'BSA-0016')

    def test_t5_initials_of_new_category(self):
        self.assertEqual(self._new(Category.objects.create(name='Fiambres y Quesos')).sku, 'FYQ-0001')

    def test_t6_single_word_category_and_no_category(self):
        self.assertEqual(self._new(Category.objects.create(name='Limpieza')).sku, 'LIM-0001')
        self.assertEqual(self._new(None).sku, 'GEN-0001')

    def test_t7_accents_and_enie(self):
        self.assertEqual(self._new(Category.objects.create(name='Panadería Ñandú')).sku, 'PN-0001')

    def test_t8_inactive_numbers_are_not_reused(self):
        Product.objects.create(sku='BSA-0020', name='Discontinuado', price=Decimal('1'), category=self.bsa, active=False)
        self.assertEqual(self._new(self.bsa).sku, 'BSA-0021')

    def test_t9_gaps_use_the_max(self):
        other = Category.objects.create(name='Otra Bebida')
        Product.objects.create(sku='OB-0001', name='A', price=Decimal('1'), category=other)
        Product.objects.create(sku='OB-0010', name='B', price=Decimal('1'), category=other)
        self.assertEqual(self._new(other).sku, 'OB-0011')

    def test_t10_existing_prefix_wins_over_initials(self):
        gaseosas = Category.objects.create(name='Gaseosas')  # siglas: GAS
        Product.objects.create(sku='BSA-0030', name='Pomelo', price=Decimal('1'), category=gaseosas)
        Product.objects.create(sku='BSA-0031', name='Lima', price=Decimal('1'), category=gaseosas)
        Product.objects.create(sku='COCA15', name='Antiguo', price=Decimal('1'), category=gaseosas)
        self.assertEqual(sku_mod.prefix_for_category(gaseosas), 'BSA')
        self.assertEqual(self._new(gaseosas).sku, 'BSA-0032')

    def test_t11_collision_retries_with_next_number(self):
        real_next = sku_mod.next_sku
        calls = []

        def racing_next(prefix, minimum=0):
            value = real_next(prefix, minimum)
            if not calls:  # otra alta toma el mismo número entre el cálculo y el guardado
                with transaction.atomic():
                    Product.objects.create(sku=value, name='Alta simultánea', price=Decimal('1'), category=self.bsa)
            calls.append(value)
            return value

        with mock.patch.object(sku_mod, 'next_sku', side_effect=racing_next):
            product = self._new(self.bsa, name='Mía')

        self.assertEqual(calls[0], 'BSA-0016')
        self.assertEqual(product.sku, 'BSA-0017')
        self.assertEqual(Product.objects.get(sku='BSA-0016').name, 'Alta simultánea')


# ----------------------------------------------------------------------------------------------
# Edición (el caso de la captura) y alta manual
# ----------------------------------------------------------------------------------------------
class SkuFormTests(TestCase):
    def setUp(self):
        self.admin = _user('dueno_sku', ROLE_ADMIN)
        self.manager = _user('encargada_sku', ROLE_MANAGER)
        self.bsa = Category.objects.create(name='Bebidas sin Alcohol')
        self.product = Product.objects.create(sku='BSA-0015', name='7Up 1.5 L', price=Decimal('2500.00'),
                                              cost_price=Decimal('1500.00'), category=self.bsa, stock=Decimal('10'))
        self.client.force_login(self.admin)

    def _edit(self, **overrides):
        return self.client.post(reverse('products:product_update', args=[self.product.pk]),
                                _form_data(self.product, **overrides))

    def _create(self, **overrides):
        data = {'sku': '', 'name': 'Nuevo', 'unit': 'unidad', 'category': self.bsa.pk, 'price': '100',
                'cost_price': '50', 'tax_rate': '21', 'stock': '0', 'min_stock': '5'}
        data.update(overrides)
        return self.client.post(reverse('products:product_create'), data)

    def test_t12_edit_name_only_saves_and_keeps_sku(self):
        response = self._edit(name='7Up 1,5 L')
        self.assertRedirects(response, reverse('products:product_list'), fetch_redirect_response=False)
        self.product.refresh_from_db()
        self.assertEqual((self.product.name, self.product.sku), ('7Up 1,5 L', 'BSA-0015'))

    def test_t13_edit_page_has_locked_sku_and_no_red_error(self):
        response = self.client.get(reverse('products:product_update', args=[self.product.pk]))
        self.assertNotContains(response, 'debe ser alfanum')
        field = response.context['form'].fields['sku']
        self.assertTrue(field.disabled)
        self.assertEqual(field.help_text, 'El SKU identifica al producto y no se modifica.')
        self.assertContains(response, 'value="BSA-0015"')
        self.assertRegex(response.content.decode(), r'<input[^>]*name="sku"[^>]*disabled')

    def test_t14_posted_sku_is_ignored(self):
        self._edit(sku='OTR-9999', description='otra')
        self.product.refresh_from_db()
        self.assertEqual((self.product.sku, self.product.description), ('BSA-0015', 'otra'))

    def test_t15_legacy_sku_still_edits(self):
        Product.objects.filter(pk=self.product.pk).update(sku='COCA15')
        self.product.refresh_from_db()
        response = self._edit(name='Coca vieja')
        self.assertEqual(response.status_code, 302)
        self.product.refresh_from_db()
        self.assertEqual((self.product.name, self.product.sku), ('Coca vieja', 'COCA15'))

    def test_t16_manager_edit_keeps_sku_and_prices(self):
        self.client.force_login(self.manager)
        response = self._edit(sku='OTR-9999', name='7Up grande', price='1.00', cost_price='1.00')
        self.assertEqual(response.status_code, 302)
        self.product.refresh_from_db()
        self.assertEqual((self.product.sku, self.product.name), ('BSA-0015', '7Up grande'))
        self.assertEqual((self.product.price, self.product.cost_price), (Decimal('2500.00'), Decimal('1500.00')))

    def test_t17_create_normalizes_lowercase(self):
        self._create(sku='bsa-0099', name='Pomelo')
        self.assertEqual(Product.objects.get(name='Pomelo').sku, 'BSA-0099')

    def test_t18_create_rejects_bad_format(self):
        for bad in ('BSA0099', 'BSA-99'):
            response = self._create(sku=bad, name=f'Malo {bad}')
            self.assertEqual(response.status_code, 200)
            self.assertFormError(response.context['form'], 'sku', sku_mod.SKU_FORMAT_ERROR)
            self.assertFalse(Product.objects.filter(name=f'Malo {bad}').exists())

    def test_t19_create_rejects_duplicate_ignoring_case(self):
        response = self._create(sku='bsa-0015', name='Duplicado')
        self.assertFormError(response.context['form'], 'sku',
                             'Ya existe otro producto con el SKU BSA-0015 (7Up 1.5 L).')
        self.assertFalse(Product.objects.filter(name='Duplicado').exists())

    def test_t20_duplicate_of_inactive_product_is_rejected(self):
        Product.objects.filter(pk=self.product.pk).update(active=False)
        response = self._create(sku='BSA-0015', name='Duplicado')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Product.objects.filter(name='Duplicado').exists())

    def test_t21_db_rejects_case_duplicates(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Product.objects.create(sku='bsa-0015', name='Otro', price=Decimal('1'))

    def test_create_without_sku_generates_next(self):
        self._create(name='Pomelo')
        self.assertEqual(Product.objects.get(name='Pomelo').sku, 'BSA-0016')


# ----------------------------------------------------------------------------------------------
# Importación
# ----------------------------------------------------------------------------------------------
class SkuImportTests(TestCase):
    def setUp(self):
        self.admin = _user('dueno_imp', ROLE_ADMIN)
        self.bsa = Category.objects.create(name='Bebidas sin Alcohol')
        self.product = Product.objects.create(sku='BSA-0015', name='7Up 1.5 L', price=Decimal('2500.00'),
                                              category=self.bsa)
        self.client.force_login(self.admin)

    def _upload(self, text):
        upload = SimpleUploadedFile('p.csv', text.encode('utf-8'), content_type='text/csv')
        return self.client.post(reverse('products:import_inventory_excel'), {'excel_file': upload}, follow=True)

    def test_t22_row_without_code_gets_category_sku(self):
        self._upload('codigo;nombre;precio;categoria\n;Pomelo 1.5 L;1800;Bebidas sin Alcohol\n')
        self.assertEqual(Product.objects.get(name='Pomelo 1.5 L').sku, 'BSA-0016')
        self.assertFalse(Product.objects.filter(sku__startswith='IMP').exists())

    def test_t23_lowercase_code_updates_without_touching_sku(self):
        self._upload('codigo;precio\nbsa-0015;999\n')
        self.assertEqual(Product.objects.count(), 1)
        self.product.refresh_from_db()
        self.assertEqual((self.product.sku, self.product.price), ('BSA-0015', Decimal('999.00')))

    def test_t24_legacy_code_updates_existing(self):
        Product.objects.filter(pk=self.product.pk).update(sku='COCA15')
        self._upload('codigo;precio\nCOCA15;1234\n')
        self.product.refresh_from_db()
        self.assertEqual((self.product.sku, self.product.price), ('COCA15', Decimal('1234.00')))

    def test_t25_unknown_bad_code_is_skipped_and_others_load(self):
        response = self._upload('codigo;nombre;precio;categoria\n'
                                'XYZ15;Producto raro;100;Bebidas sin Alcohol\n'
                                ';Pomelo;100;Bebidas sin Alcohol\n')
        self.assertFalse(Product.objects.filter(name='Producto raro').exists())
        self.assertTrue(Product.objects.filter(name='Pomelo', sku='BSA-0016').exists())
        warnings = [str(m) for m in response.context['messages']]
        self.assertTrue(any(w.startswith('Fila 2 omitida') and 'XYZ15' in w for w in warnings), warnings)


# ----------------------------------------------------------------------------------------------
# Alta rápida, búsquedas y reporte
# ----------------------------------------------------------------------------------------------
class SkuScannerAndSearchTests(TestCase):
    def setUp(self):
        self.admin = _user('dueno_scan', ROLE_ADMIN)
        self.bsa = Category.objects.create(name='Bebidas sin Alcohol')
        self.product = Product.objects.create(sku='BSA-0015', name='7Up 1.5 L', price=Decimal('2500.00'),
                                              category=self.bsa, stock=Decimal('10'))
        self.client.force_login(self.admin)

    def test_t26_quick_create_generates_sku_and_keeps_barcode(self):
        response = self.client.post(reverse('products:product_quick_create'), json.dumps({
            'barcode': '7790000000123', 'name': 'Pomelo 1.5 L', 'unit': 'unidad', 'price': '1800',
            'category_id': self.bsa.pk}), content_type='application/json')
        self.assertEqual(response.status_code, 201)
        product = Product.objects.get(name='Pomelo 1.5 L')
        self.assertEqual((product.sku, product.barcode), ('BSA-0016', '7790000000123'))
        self.assertEqual(response.json()['product']['sku'], 'BSA-0016')

    def test_t27_pos_finds_sku_ignoring_case(self):
        # Servidor (lookup de la recepción y del escáner)
        self.assertEqual(resolve_code('bsa-0015')['product'], self.product)
        found = self.client.get(reverse('products:barcode_lookup'), {'code': ' bsa-0015 '}).json()
        self.assertTrue(found['found'])
        self.assertEqual(found['product']['id'], self.product.id)
        # POS: el código escaneado se compara con ImpulsoBarcode.sameCode (trim + mayúsculas)
        pos = (settings.BASE_DIR / 'templates' / 'sales' / 'pos.html').read_text(encoding='utf-8')
        self.assertIn('ImpulsoBarcode.sameCode(btn.dataset.sku, code)', pos)
        self.assertNotIn('data-sku="${CSS.escape(code)}"', pos)

    def test_t28_kardex_entry_finds_lowercase_sku(self):
        self.client.post(reverse('products:stock_entry_scanner'), {'barcode': 'bsa-0015', 'quantity': '3'})
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, Decimal('13'))

    def test_t29_report_lists_legacy_and_changes_nothing(self):
        legacy = Product.objects.create(sku='COCA15', name='Coca vieja', price=Decimal('1'), category=self.bsa)
        before = list(Product.objects.order_by('pk').values_list('pk', 'sku', 'name', 'updated_at'))
        out = StringIO()
        call_command('reporte_sku_fuera_de_formato', stdout=out)
        text = out.getvalue()
        self.assertIn('COCA15', text)
        self.assertIn(str(legacy.pk), text)
        self.assertIn('Coca vieja', text)
        self.assertNotIn('BSA-0015', text)
        self.assertEqual(before, list(Product.objects.order_by('pk').values_list('pk', 'sku', 'name', 'updated_at')))

    def test_global_search_ignores_case(self):
        response = self.client.get(reverse('global_search'), {'q': 'bsa-0015'})
        self.assertContains(response, '7Up 1.5 L')


class SkuJsTests(SimpleTestCase):
    """R5 en el navegador: ImpulsoBarcode.sameCode compara con .trim().toUpperCase()."""
    def setUp(self):
        if not NODE:
            self.skipTest('Node.js no está instalado')

    def test_same_code_ignores_case_and_spaces(self):
        script = ("const b = require(process.argv[1]);"
                  "process.stdout.write(JSON.stringify([b.sameCode('BSA-0015', ' bsa-0015 '),"
                  " b.sameCode('BSA-0015', 'BSA-0016'), b.sameCode('', ''), b.sameCode(undefined, 'x')]));")
        result = subprocess.run([NODE, '-e', script, str(BARCODE_JS)], capture_output=True, text=True,
                                timeout=60, check=True)
        self.assertEqual(json.loads(result.stdout), [True, False, False, False])
