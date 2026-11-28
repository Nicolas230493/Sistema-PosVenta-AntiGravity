"""
SPEC-36 (archivo SPEC_35_SUPERADMIN_OCULTO_Y_PROTEGIDO.md; el 35 ya lo usa el precio vigente offline):
el Superadmin no aparece en Usuarios y no se puede eliminar ni neutralizar desde el sistema.
"""
from decimal import Decimal
from io import StringIO

from django.contrib import admin
from django.contrib.auth.models import Group, Permission, User
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.db.models import ProtectedError
from django.test import RequestFactory, TestCase
from django.urls import reverse

from core.models import ActivityLog
from products.models import Category, PriceLog, Product
from sales.models import Sale

PROTECTED_MSG = 'Las cuentas de Superadmin están protegidas y no se pueden eliminar.'


def _user(username, group=None, **extra):
    user = User.objects.create_user(username=username, password='pass12345', **extra)
    if group:
        group_obj = Group.objects.get_or_create(name=group)[0]
        group_obj.permissions.add(Permission.objects.get(codename='add_sale', content_type__app_label='sales'))
        user.groups.add(group_obj)
    return user


class Base(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser('tecnico_root', 'root@x.com', 'pass12345')
        self.owner = _user('dueno', 'Administradores')
        self.cashier = _user('cajero1', 'Cajeros')


# ---------------------------------------------------------------- Oculto
class HiddenTests(Base):

    def test_t1_owner_user_list_hides_superadmin_and_count(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse('users:user_list'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'tecnico_root')
        self.assertNotContains(response, 'Cuentas técnicas')
        self.assertContains(response, 'cajero1')
        # dueno + cajero1: el contador no cuenta al Superadmin
        self.assertContains(response, '2 usuarios')
        self.assertEqual(len(response.context['users']), 2)

    def test_t2_cashier_filters_do_not_offer_superadmin(self):
        self.client.force_login(self.owner)
        for url in (reverse('sales:sale_list'), reverse('finance:cash_dashboard')):
            response = self.client.get(url, follow=True)
            self.assertEqual(response.status_code, 200, url)
            self.assertNotContains(response, 'tecnico_root', msg_prefix=url)

    def test_t3_global_search_has_no_superadmin(self):
        self.client.force_login(self.owner)
        data = self.client.get(reverse('global_search'), {'q': 'tecnico_root'}).json()
        self.assertNotIn('tecnico_root', str(data))

    def test_t4_admin_user_listing_for_non_superuser_staff_hides_superadmin(self):
        staff = _user('staff_view', is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename='view_user', content_type__app_label='auth'))
        self.client.force_login(staff)
        response = self.client.get(reverse('admin:auth_user_changelist'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'cajero1')
        self.assertNotContains(response, 'tecnico_root')
        self.assertEqual(self.client.get(reverse('admin:auth_user_change', args=[self.root.pk])).status_code, 302)

    def test_t5_owner_direct_urls_get_404_and_db_unchanged(self):
        self.client.force_login(self.owner)
        pk = self.root.pk
        for name in ('user_edit', 'user_change_password', 'user_delete'):
            url = reverse(f'users:{name}', args=[pk])
            self.assertEqual(self.client.get(url).status_code, 404, url)
            response = self.client.post(url, {'username': 'hackeado', 'password': 'OtraClave.2026x',
                                              'email': 'h@x.com', 'is_active': '', 'role': 'Cajeros'})
            self.assertEqual(response.status_code, 404, url)
        self.root.refresh_from_db()
        self.assertEqual(self.root.username, 'tecnico_root')
        self.assertEqual(self.root.email, 'root@x.com')
        self.assertTrue(self.root.is_active and self.root.is_superuser)
        self.assertTrue(self.root.check_password('pass12345'))

    def test_t6_superadmin_sees_technical_section_without_delete(self):
        other = User.objects.create_superuser('tecnico2', 't2@x.com', 'pass12345')
        self.client.force_login(self.root)
        response = self.client.get(reverse('users:user_list'))
        html = response.content.decode().split('Usuarios registrados', 1)[1]  # sin la barra superior
        self.assertIn('Cuentas técnicas', html)
        technical = html.split('Cuentas técnicas', 1)[1]
        employees = html.split('Cuentas técnicas', 1)[0]
        for su in (self.root, other):
            self.assertIn(su.username, technical)
            self.assertNotIn(su.username, employees)
            self.assertNotIn(reverse('users:user_delete', args=[su.pk]), html)
        self.assertIn('Superadmin', technical)
        self.assertIn(reverse('users:user_delete', args=[self.cashier.pk]), employees)

    def test_t7_history_keeps_showing_superadmin(self):
        sale = Sale.objects.create(user=self.root, total_amount=Decimal('100'))
        product = Product.objects.create(sku='BSA-0099', name='Soda', price=Decimal('10'),
                                         category=Category.objects.create(name='Bebidas'))
        PriceLog.objects.create(product=product, old_price=Decimal('9'), new_price=Decimal('10'), user=self.root)
        log = ActivityLog.objects.create(user=self.root, action='Descarga de backup', module='Herramientas')
        self.client.force_login(self.owner)

        self.assertContains(self.client.get(reverse('sales:sale_list')), 'tecnico_root')
        self.assertContains(self.client.get(reverse('products:product_kardex', args=[product.pk])), 'tecnico_root')
        sale.refresh_from_db()
        log.refresh_from_db()
        self.assertEqual(sale.user, self.root)
        self.assertEqual(log.user, self.root)


# ---------------------------------------------------------------- No se puede eliminar
class DeleteProtectionTests(Base):

    def test_t8_instance_delete_raises(self):
        with self.assertRaisesMessage(ProtectedError, PROTECTED_MSG), transaction.atomic():
            self.root.delete()
        self.assertTrue(User.objects.filter(pk=self.root.pk).exists())

    def test_t9_queryset_delete_raises_and_rolls_back(self):
        with self.assertRaises(ProtectedError), transaction.atomic():
            User.objects.filter(is_superuser=True).delete()
        before = User.objects.count()
        with self.assertRaises(ProtectedError), transaction.atomic():
            User.objects.all().delete()
        self.assertEqual(User.objects.count(), before)
        self.assertTrue(User.objects.filter(pk=self.root.pk).exists())
        self.assertTrue(User.objects.filter(pk=self.cashier.pk).exists())

    def test_t10_superadmin_cannot_delete_self_from_screen(self):
        self.client.force_login(self.root)
        url = reverse('users:user_delete', args=[self.root.pk])
        page = self.client.get(url)
        self.assertContains(page, PROTECTED_MSG)
        self.assertNotContains(page, 'Sí, eliminar')
        response = self.client.post(url, follow=True)
        self.assertContains(response, PROTECTED_MSG)
        self.assertTrue(User.objects.filter(pk=self.root.pk).exists())

    def test_t11_second_superadmin_cannot_delete_first(self):
        other = User.objects.create_superuser('tecnico2', 't2@x.com', 'pass12345')
        self.client.force_login(other)
        response = self.client.post(reverse('users:user_delete', args=[self.root.pk]), follow=True)
        self.assertContains(response, PROTECTED_MSG)
        response = self.client.post(reverse('admin:auth_user_delete', args=[self.root.pk]), {'post': 'yes'})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(User.objects.filter(pk=self.root.pk).exists())

    def test_t12_admin_has_no_delete_link_and_post_is_403(self):
        self.client.force_login(self.root)
        change = self.client.get(reverse('admin:auth_user_change', args=[self.root.pk]))
        self.assertEqual(change.status_code, 200)
        self.assertNotContains(change, reverse('admin:auth_user_delete', args=[self.root.pk]))
        response = self.client.post(reverse('admin:auth_user_delete', args=[self.root.pk]), {'post': 'yes'})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(User.objects.filter(pk=self.root.pk).exists())
        # Un usuario común sí conserva el enlace
        change = self.client.get(reverse('admin:auth_user_change', args=[self.cashier.pk]))
        self.assertContains(change, reverse('admin:auth_user_delete', args=[self.cashier.pk]))

    def test_t13_admin_bulk_delete_skips_superadmins(self):
        extra = _user('cajero2', 'Cajeros')
        self.client.force_login(self.root)
        response = self.client.post(reverse('admin:auth_user_changelist'), {
            'action': 'delete_selected', 'post': 'yes',
            '_selected_action': [self.cashier.pk, extra.pk, self.root.pk],
        }, follow=True)
        self.assertContains(response, 'Se omitieron 1 cuentas técnicas protegidas')
        self.assertFalse(User.objects.filter(pk__in=[self.cashier.pk, extra.pk]).exists())
        self.assertTrue(User.objects.filter(pk=self.root.pk).exists())


# ---------------------------------------------------------------- No se puede neutralizar
class NeutralizeTests(Base):

    def test_t14_form_ignores_superuser_active_and_username(self):
        self.client.force_login(self.root)
        self.client.post(reverse('users:user_edit', args=[self.root.pk]), {
            'username': 'otro_nombre', 'email': 'root@x.com', 'role': '',
            # is_active e is_superuser sin tildar
        })
        self.root.refresh_from_db()
        self.assertEqual(self.root.username, 'tecnico_root')
        self.assertTrue(self.root.is_active)
        self.assertTrue(self.root.is_superuser)

    def test_t14_admin_fields_are_readonly_for_superadmin(self):
        model_admin = admin.site._registry[User]
        request = RequestFactory().get('/')
        request.user = self.root
        readonly = model_admin.get_readonly_fields(request, self.root)
        for field in ('is_superuser', 'is_active', 'username'):
            self.assertIn(field, readonly)
        self.assertNotIn('is_superuser', model_admin.get_readonly_fields(request, self.cashier))
        self.assertFalse(model_admin.has_delete_permission(request, self.root))
        self.assertTrue(model_admin.has_delete_permission(request, self.cashier))

    def test_t15_model_blocks_demote_and_deactivate(self):
        for field, value in (('is_superuser', False), ('is_active', False)):
            user = User.objects.get(pk=self.root.pk)
            setattr(user, field, value)
            with self.assertRaises(ValidationError):
                user.save()
        self.root.refresh_from_db()
        self.assertTrue(self.root.is_superuser and self.root.is_active)

    def test_t16_superadmin_changes_own_password_and_email(self):
        self.client.force_login(self.root)
        response = self.client.post(reverse('users:user_edit', args=[self.root.pk]), {
            'username': 'tecnico_root', 'email': 'nuevo@x.com', 'role': '',
            'is_active': 'on', 'is_superuser': 'on', 'is_staff': 'on'})
        self.assertRedirects(response, reverse('users:user_list'))
        response = self.client.post(reverse('users:user_change_password', args=[self.root.pk]),
                                    {'password': 'OtraClave.2026x'})
        self.assertRedirects(response, reverse('users:user_list'))
        self.root.refresh_from_db()
        self.assertEqual(self.root.email, 'nuevo@x.com')
        self.assertTrue(self.root.check_password('OtraClave.2026x'))


# ---------------------------------------------------------------- Salida controlada
class RemovalCommandTests(Base):

    def test_t17_removes_second_superadmin_without_deleting(self):
        tec2 = User.objects.create_superuser('tecnico2', 't2@x.com', 'pass12345')
        sale = Sale.objects.create(user=tec2, total_amount=Decimal('50'))
        call_command('quitar_superadmin', 'tecnico2', '--confirmar', stdout=StringIO())
        tec2.refresh_from_db()
        self.assertFalse(tec2.is_superuser or tec2.is_staff or tec2.is_active)
        sale.refresh_from_db()
        self.assertEqual(sale.user, tec2)
        self.assertTrue(ActivityLog.objects.filter(action='SUPERADMIN_QUITADO', user=tec2).exists())

    def test_t18_refuses_to_leave_zero_superadmins(self):
        with self.assertRaises(CommandError):
            call_command('quitar_superadmin', 'tecnico_root', '--confirmar', stdout=StringIO())
        self.root.refresh_from_db()
        self.assertTrue(self.root.is_superuser and self.root.is_active)
        self.assertFalse(ActivityLog.objects.filter(action='SUPERADMIN_QUITADO').exists())

    def test_t19_without_confirm_only_reports(self):
        User.objects.create_superuser('tecnico2', 't2@x.com', 'pass12345')
        out = StringIO()
        call_command('quitar_superadmin', 'tecnico2', stdout=out)
        self.assertIn('--confirmar', out.getvalue())
        self.assertTrue(User.objects.get(username='tecnico2').is_superuser)
        self.assertFalse(ActivityLog.objects.filter(action='SUPERADMIN_QUITADO').exists())

    def test_t19_rejects_non_superadmin(self):
        with self.assertRaises(CommandError):
            call_command('quitar_superadmin', 'cajero1', '--confirmar', stdout=StringIO())


# ---------------------------------------------------------------- No regresión
class NoRegressionTests(Base):

    def test_t21_owner_manages_cashiers_and_managers(self):
        self.client.force_login(self.owner)
        self.client.post(reverse('users:user_create'), {
            'username': 'encargado1', 'password': 'clave12345', 'is_active': 'on', 'role': 'Encargados'})
        enc = User.objects.get(username='encargado1')
        self.client.post(reverse('users:user_edit', args=[enc.pk]), {
            'username': 'encargado1', 'first_name': 'Ana', 'is_active': 'on', 'role': 'Encargados'})
        enc.refresh_from_db()
        self.assertEqual(enc.first_name, 'Ana')
        self.client.post(reverse('users:user_delete', args=[self.cashier.pk]))
        self.assertFalse(User.objects.filter(pk=self.cashier.pk).exists())

    def test_t22_owner_cannot_create_superuser_nor_demote_self(self):
        self.client.force_login(self.owner)
        self.client.post(reverse('users:user_create'), {
            'username': 'nuevo', 'password': 'clave12345', 'is_active': 'on', 'role': 'Cajeros',
            'is_superuser': 'on', 'is_staff': 'on'})
        self.assertFalse(User.objects.get(username='nuevo').is_superuser)
        response = self.client.post(reverse('users:user_edit', args=[self.owner.pk]), {
            'username': 'dueno', 'is_active': 'on', 'role': 'Cajeros'})
        self.assertContains(response, 'No podés quitarte el rol de Administrador')
