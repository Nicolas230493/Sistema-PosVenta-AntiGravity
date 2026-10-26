"""
SPEC-UX-18 §18.1.3: selector en vivo entre la Propuesta C y la interfaz clásica.
"""
from decimal import Decimal

from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse

from core.themes import COOKIE_NAME
from finance.models import CashSession


class ThemeSwitchTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='duenio18', password='pass12345', is_staff=True)
        self.user.groups.add(Group.objects.get_or_create(name='Administradores')[0])
        self.user.user_permissions.add(Permission.objects.get(codename='add_sale', content_type__app_label='sales'))
        CashSession.objects.create(user=self.user, initial_amount=Decimal('0'))

    def test_proposal_c_is_the_default(self):
        response = self.client.get(reverse('login'))
        self.assertContains(response, 'class="theme-proposal-c"')
        self.assertContains(response, 'css/theme-proposal-c.css')

    def test_query_param_sets_cookie_and_drops_the_param(self):
        response = self.client.get(reverse('login') + '?theme=classic&next=/pos/')
        self.assertRedirects(response, reverse('login') + '?next=%2Fpos%2F', fetch_redirect_response=False)
        self.assertEqual(response.cookies[COOKIE_NAME].value, 'classic')

    def test_classic_serves_the_previous_templates(self):
        self.client.force_login(self.user)
        self.client.cookies[COOKIE_NAME] = 'classic'
        response = self.client.get(reverse('sales:pos'))
        self.assertNotContains(response, 'theme-proposal-c')
        self.assertContains(response, 'id="search"')  # buscador del POS clásico
        self.assertContains(response, '?theme=proposal_c')

    def test_both_themes_share_the_process_template_cache(self):
        """El mismo nombre de plantilla resuelve a archivos distintos según el tema del pedido."""
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse('sales:pos')), 'theme-proposal-c')
        self.client.cookies[COOKIE_NAME] = 'classic'
        self.assertNotContains(self.client.get(reverse('sales:pos')), 'theme-proposal-c')
        self.client.cookies[COOKIE_NAME] = 'proposal_c'
        self.assertContains(self.client.get(reverse('sales:pos')), 'theme-proposal-c')

    def test_pos_keeps_offline_hooks_in_both_themes(self):
        self.client.force_login(self.user)
        for theme in ('proposal_c', 'classic'):
            self.client.cookies[COOKIE_NAME] = theme
            response = self.client.get(reverse('sales:pos'))
            for hook in ('id="pos-form"', 'id="pos-net-badge"', 'id="pos-pending-badge"', 'id="total-amount"',
                         'id="client-uuid"', 'js/pos-offline.js'):
                self.assertContains(response, hook, msg_prefix=theme)

    @override_settings(UI_THEME='classic')
    def test_settings_choose_the_default(self):
        self.assertNotContains(self.client.get(reverse('login')), 'theme-proposal-c')

    def test_unknown_cookie_falls_back_to_default(self):
        self.client.cookies[COOKIE_NAME] = 'otro'
        self.assertContains(self.client.get(reverse('login')), 'theme-proposal-c')

    def test_manifest_follows_the_theme(self):
        self.assertEqual(self.client.get(reverse('web_manifest')).json()['theme_color'], '#0f172a')
        self.client.cookies[COOKIE_NAME] = 'classic'
        self.assertEqual(self.client.get(reverse('web_manifest')).json()['theme_color'], '#4318ff')

    def test_product_list_marks_inactive_products(self):
        from products.models import Product
        Product.objects.create(sku='VIEJO', name='Matambre viejo', price=Decimal('10.00'), active=False)
        self.client.force_login(self.user)
        response = self.client.get(reverse('products:product_list') + '?inactivos=1')
        self.assertContains(response, 'Matambre viejo')
        self.assertContains(response, 'Inactivo / Histórico')
        self.assertContains(response, 'table-sticky-head')
