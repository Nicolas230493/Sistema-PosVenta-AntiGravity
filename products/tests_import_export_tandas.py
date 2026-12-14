"""Importación y exportación de productos en tandas (14-12-2026).

La importación grande se procesa en tandas cortas pedidas por el navegador (sin vencer el tiempo de la
petición y con progreso); la exportación CSV se envía a medida que se genera y el PDF se arma por bloques.
"""
import csv
import io
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role

from .models import Category, Product, ProductImportJob


def _user(username, role=None):
    user = User.objects.create_user(username=username, password='pass12345')
    if role:
        set_user_role(user, role)
    return user


def _csv(rows):
    return 'sku,nombre,categoria,precio,costo,stock\n' + '\n'.join(rows)


def _upload(text, name='productos.csv'):
    return SimpleUploadedFile(name, text.encode('utf-8'), content_type='text/csv')


class ImportJobBase(TestCase):
    def setUp(self):
        self.owner = _user('duena', ROLE_ADMIN)
        self.client.force_login(self.owner)

    def _start(self, text, name='productos.csv'):
        return self.client.post(reverse('products:import_start'), {'excel_file': _upload(text, name)})

    def _batch(self, job_id):
        return self.client.post(reverse('products:import_batch', args=[job_id]))

    def _run_all(self, job_id, limit=100):
        for _ in range(limit):
            data = self._batch(job_id).json()
            if data['done']:
                return data
        self.fail('La importación no terminó')


class ImportInBatchesTests(ImportJobBase):
    def test_start_stores_the_file_rows_and_imports_nothing_yet(self):
        response = self._start(_csv([f'BEN-{i:05d},Producto {i},Almacén,100,50,3' for i in range(5)]))

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['total'], 5)
        job = ProductImportJob.objects.get(pk=data['id'])
        self.assertEqual((job.user, job.position, job.status), (self.owner, 0, ProductImportJob.PENDING))
        self.assertEqual(Product.objects.count(), 0)

    @mock.patch('products.import_jobs.BATCH_MAX_ROWS', 2)
    def test_each_batch_processes_a_slice_and_reports_progress(self):
        job_id = self._start(_csv([f'BEN-{i:05d},Producto {i},Almacén,100,50,3' for i in range(5)])).json()['id']

        first = self._batch(job_id).json()
        self.assertEqual((first['position'], first['total'], first['created'], first['done']), (2, 5, 2, False))
        self.assertEqual(Product.objects.count(), 2)
        second = self._batch(job_id).json()
        self.assertEqual((second['position'], second['done']), (4, False))
        last = self._batch(job_id).json()
        self.assertEqual((last['position'], last['created'], last['done']), (5, 5, True))
        self.assertEqual(Product.objects.count(), 5)
        self.assertEqual(Category.objects.filter(name='Almacén').count(), 1)

    @mock.patch('products.import_jobs.BATCH_MAX_ROWS', 3)
    def test_result_matches_the_one_shot_import(self):
        Product.objects.create(sku='BEN-00001', name='Producto viejo', price=Decimal('10'), cost_price=Decimal('5'))
        rows = [f'BEN-{i:05d},Producto {i},Almacén,{100 + i},50,{i}' for i in range(7)] + ['X1,,,,,']
        data = self._run_all(self._start(_csv(rows)).json()['id'])

        self.assertEqual((data['created'], data['updated'], data['omitted']), (6, 1, 1))
        self.assertEqual(Product.objects.get(sku='BEN-00001').price, Decimal('101.00'))
        self.assertEqual(Product.objects.get(sku='BEN-00006').stock, Decimal('6'))

    @mock.patch('products.import_jobs.BATCH_MAX_ROWS', 2)
    def test_finish_shows_the_same_messages_and_clears_the_job(self):
        rows = [f'BEN-{i:05d},Producto {i},Almacén,100,50,3' for i in range(3)] + ['MAL,,,,,']
        job_id = self._start(_csv(rows)).json()['id']
        data = self._run_all(job_id)

        response = self.client.get(data['finish_url'], follow=True)
        texts = [str(m) for m in response.context['messages']]
        self.assertIn('Importación completada: 3 productos creados, 0 actualizados, 1 filas omitidas.', texts)
        self.assertTrue(any(t.startswith('Fila 5 omitida') for t in texts))
        self.assertFalse(ProductImportJob.objects.filter(pk=job_id).exists())

    def test_finished_job_no_longer_keeps_the_rows(self):
        job_id = self._start(_csv(['BEN-00001,Producto 1,Almacén,100,50,3'])).json()['id']
        self._run_all(job_id)
        job = ProductImportJob.objects.get(pk=job_id)
        self.assertEqual((job.status, job.rows), (ProductImportJob.DONE, []))
        # pedir otra tanda de un trabajo terminado no vuelve a importar
        self.assertTrue(self._batch(job_id).json()['done'])
        self.assertEqual(Product.objects.count(), 1)

    @mock.patch('products.import_jobs.BATCH_MAX_ROWS', 1000)
    @mock.patch('products.import_jobs.BATCH_SECONDS', 0)
    def test_batch_stops_by_time_but_always_advances(self):
        job_id = self._start(_csv([f'BEN-{i:05d},Producto {i},Almacén,100,50,3' for i in range(3)])).json()['id']
        self.assertEqual(self._batch(job_id).json()['position'], 1)

    def test_excel_file_is_imported_in_batches_too(self):
        book = Workbook()
        sheet = book.active
        sheet.append(['SKU', 'Nombre', 'Precio', 'Código de barras'])
        sheet.append(['BEN-00001', 'Yerba 1 kg', 2500.5, 7790001234567])
        buffer = io.BytesIO()
        book.save(buffer)
        upload = SimpleUploadedFile('productos.xlsx', buffer.getvalue())
        job_id = self.client.post(reverse('products:import_start'), {'excel_file': upload}).json()['id']
        self._run_all(job_id)

        product = Product.objects.get(sku='BEN-00001')
        self.assertEqual((product.price, product.barcode), (Decimal('2500.50'), '7790001234567'))

    def test_file_without_name_or_sku_column_is_rejected_at_start(self):
        response = self._start('precio,stock\n1,2\n')
        self.assertEqual(response.status_code, 400)
        self.assertIn('nombre o SKU', response.json()['error'])
        self.assertFalse(ProductImportJob.objects.exists())

    def test_unreadable_file_is_rejected_at_start(self):
        upload = SimpleUploadedFile('productos.xlsx', b'esto no es un excel')
        response = self.client.post(reverse('products:import_start'), {'excel_file': upload})
        self.assertEqual(response.status_code, 400)
        self.assertIn('No se pudo leer el archivo', response.json()['error'])


class ImportJobAccessTests(ImportJobBase):
    def test_another_user_cannot_run_or_finish_my_job(self):
        job_id = self._start(_csv(['BEN-00001,Producto 1,Almacén,100,50,3'])).json()['id']
        self.client.force_login(_user('otra', ROLE_ADMIN))
        self.assertEqual(self._batch(job_id).status_code, 404)
        self.assertEqual(self.client.get(reverse('products:import_finish', args=[job_id])).status_code, 404)
        self.assertEqual(Product.objects.count(), 0)

    def test_cashier_cannot_start_an_import(self):
        self.client.force_login(_user('cajero', ROLE_CASHIER))
        response = self._start(_csv(['BEN-00001,Producto 1,Almacén,100,50,3']))
        self.assertIn(response.status_code, (302, 403))
        self.assertFalse(ProductImportJob.objects.exists())

    def test_batch_needs_post(self):
        job_id = self._start(_csv(['BEN-00001,Producto 1,Almacén,100,50,3'])).json()['id']
        self.assertEqual(self.client.get(reverse('products:import_batch', args=[job_id])).status_code, 405)

    def test_non_owner_import_keeps_prices_and_warns_at_the_end(self):
        Product.objects.create(sku='BEN-00001', name='Pechuga', price=Decimal('5000'), cost_price=Decimal('3000'))
        self.client.force_login(_user('encargado', ROLE_MANAGER))
        job_id = self._start(_csv(['BEN-00001,Pechuga,Almacén,1,1,8'])).json()['id']
        data = self._run_all(job_id)

        product = Product.objects.get(sku='BEN-00001')
        self.assertEqual((product.price, product.stock), (Decimal('5000.00'), Decimal('8')))
        texts = [str(m) for m in self.client.get(data['finish_url'], follow=True).context['messages']]
        self.assertTrue(any('sin cambio de precio' in t for t in texts))

    def test_discard_removes_a_pending_job_without_importing(self):
        job_id = self._start(_csv(['BEN-00001,Producto 1,Almacén,100,50,3'])).json()['id']
        self.client.post(reverse('products:import_discard', args=[job_id]))
        self.assertFalse(ProductImportJob.objects.exists())
        self.assertEqual(Product.objects.count(), 0)

    @mock.patch('products.import_jobs.BATCH_MAX_ROWS', 1)
    def test_product_list_offers_to_resume_an_unfinished_import(self):
        job_id = self._start(_csv([f'BEN-{i:05d},Producto {i},Almacén,100,50,3' for i in range(3)]),
                             name='lista_proveedor.csv').json()['id']
        self._batch(job_id)

        response = self.client.get(reverse('products:product_list'))
        self.assertContains(response, 'lista_proveedor.csv')
        self.assertContains(response, 'data-import-resume="%d"' % job_id)
        self.assertContains(response, '1 de 3')

    def test_old_endpoint_still_imports_in_one_request(self):
        response = self.client.post(reverse('products:import_inventory_excel'),
                                    {'excel_file': _upload(_csv(['BEN-00001,Producto 1,Almacén,100,50,3']))},
                                    follow=True)
        self.assertEqual(Product.objects.count(), 1)
        self.assertContains(response, 'Importación completada: 1 productos creados')


class ExportInBatchesTests(TestCase):
    def setUp(self):
        self.client.force_login(_user('duena', ROLE_ADMIN))
        category = Category.objects.create(name='Almacén & Bebidas')
        Product.objects.bulk_create([
            Product(sku=f'BEN-{i:05d}', name=f'Producto <{i}> & Cía', price=Decimal('100.50'),
                    cost_price=Decimal('60.25'), stock=Decimal('3'), category=category)
            for i in range(250)
        ])

    def test_csv_is_streamed_and_has_every_product(self):
        response = self.client.get(reverse('products:export_inventory_csv'))

        self.assertTrue(response.streaming)
        content = b''.join(response.streaming_content).decode('utf-8-sig')
        rows = list(csv.reader(io.StringIO(content)))
        self.assertEqual(rows[0][:3], ['SKU', 'Código de Barras', 'Producto'])
        self.assertEqual(len(rows), 251)
        self.assertIn('Producto <0> & Cía', content)

    def test_excel_keeps_the_same_columns_and_values(self):
        response = self.client.get(reverse('products:export_inventory_excel'))

        sheet = load_workbook(io.BytesIO(response.content)).active
        headers = [cell.value for cell in sheet[1]]
        self.assertEqual(headers, ['sku', 'barcode', 'name', 'category__name', 'description', 'unit', 'price',
                                   'cost_price', 'stock', 'min_stock', 'expiry_date', 'supplier__name',
                                   'Valuacion Costo', 'Valuacion Venta'])
        self.assertEqual(sheet.max_row, 251)
        first = [cell.value for cell in sheet[2]]
        self.assertEqual(first[0], 'BEN-00000')
        self.assertEqual(Decimal(str(first[12])), Decimal('180.75'))  # 3 × 60,25

    def test_pdf_with_special_characters_builds_one_block_per_page(self):
        response = self.client.get(reverse('products:export_inventory_pdf'))

        self.assertEqual(response.status_code, 200)
        content = b''.join(response.streaming_content)
        self.assertTrue(content.startswith(b'%PDF'))
        pages = content.count(b'/Type /Page\n') + content.count(b'/Type /Page ') - content.count(b'/Type /Pages')
        self.assertGreaterEqual(pages, 8)  # 250 filas de ~18 pt: unas 25 por página

    def test_pdf_blocks_split_rows_by_page(self):
        from .utils import pdf_blocks
        self.assertEqual(pdf_blocks(list(range(7)), 2, 3), [[0, 1], [2, 3, 4], [5, 6]])
        self.assertEqual(pdf_blocks([], 2, 3), [[]])
