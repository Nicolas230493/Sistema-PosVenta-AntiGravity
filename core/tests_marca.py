"""
Marca del sistema: "Impulso Smart" va siempre primero y el nombre del negocio debajo (pedido 04-11).
Si el negocio también se llama "Impulso Smart", no se repite.
"""
import json

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.models import ConfiguracionSistema


class MarcaImpulsoSmartTests(TestCase):
    def setUp(self):
        config = ConfiguracionSistema.get_config()
        config.nombre_empresa = 'Almacén Don Pepe'
        config.save()

    def assertMarcaPrimero(self, html):
        self.assertIn('Impulso Smart', html)
        self.assertIn('Almacén Don Pepe', html)
        self.assertLess(html.index('Impulso Smart'), html.index('Almacén Don Pepe'))

    def test_login_muestra_impulso_smart_y_debajo_el_negocio(self):
        html = self.client.get(reverse('login')).content.decode()
        self.assertIn('<title>Acceso | Impulso Smart</title>', html)
        cabecera = html[html.index('<main'):html.index('<form')]
        self.assertMarcaPrimero(cabecera)
        self.assertIn('<h1 class="h3 fw-bold mb-1">Impulso Smart</h1>', cabecera)

    def test_menu_lateral_muestra_impulso_smart_y_debajo_el_negocio(self):
        self.client.force_login(User.objects.create_superuser('dueno', 'd@x.com', 'pass12345'))
        html = self.client.get(reverse('customers:customer_list')).content.decode()
        marca = html[html.index('class="app-brand"'):html.index('class="app-nav"')]
        self.assertMarcaPrimero(marca)
        self.assertIn('<div class="app-brand-name text-truncate">Impulso Smart</div>', marca)

    def test_negocio_llamado_impulso_smart_no_se_repite(self):
        config = ConfiguracionSistema.get_config()
        config.nombre_empresa = 'Impulso Smart'
        config.save()
        html = self.client.get(reverse('login')).content.decode()
        cabecera = html[html.index('<main'):html.index('<form')]
        self.assertEqual(cabecera.count('Impulso Smart'), 1)

    def test_manifiesto_de_la_app_empieza_con_impulso_smart(self):
        data = json.loads(self.client.get('/manifest.json').content)
        self.assertEqual(data['name'], 'Impulso Smart - Almacén Don Pepe')
        self.assertEqual(data['short_name'], 'Impulso Smart')
