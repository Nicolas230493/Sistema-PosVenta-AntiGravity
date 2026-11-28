"""SPEC-SEC-23: la Gestión de Usuarios es exclusiva de Administradores y superusuarios."""
from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from django.urls import reverse


def _user(username, group=None, **extra):
    user = User.objects.create_user(username=username, password='pass12345', **extra)
    if group:
        group_obj = Group.objects.get_or_create(name=group)[0]
        # Como en la base real: todos los roles pueden vender
        group_obj.permissions.add(Permission.objects.get(codename='add_sale', content_type__app_label='sales'))
        user.groups.add(group_obj)
    return user


class UserManagementAccessTests(TestCase):

    def setUp(self):
        self.target = _user('cajero_objetivo', 'Cajeros')
        self.operativos = [
            _user('cajero', 'Cajeros'),
            _user('encargado', 'Encargados'),
            _user('staff', 'Cajeros', is_staff=True),
        ]

    def _routes(self, pk):
        return [
            reverse('users:user_list'),
            reverse('users:user_create'),
            reverse('users:user_edit', args=[pk]),
            reverse('users:user_change_password', args=[pk]),
            reverse('users:user_delete', args=[pk]),
        ]

    def test_operational_roles_see_no_user_links(self):
        for user in self.operativos:
            self.client.force_login(user)
            for page in (reverse('dashboard'), reverse('sales:pos')):
                response = self.client.get(page, follow=True)
                self.assertNotContains(response, reverse('users:user_list'), msg_prefix=f"{user.username} {page}")
                self.assertNotContains(response, 'Gestión de Usuarios', msg_prefix=f"{user.username} {page}")

    def test_operational_roles_are_rejected_on_get_and_post(self):
        for user in self.operativos:
            self.client.force_login(user)
            for url in self._routes(self.target.pk):
                for method in (self.client.get, self.client.post):
                    response = method(url, {'username': 'intruso', 'password': 'x'})
                    self.assertEqual(response.status_code, 302, f"{user.username} {url}")
                    self.assertEqual(response.url, reverse('dashboard'))

        self.assertFalse(User.objects.filter(username='intruso').exists())
        self.assertTrue(User.objects.filter(pk=self.target.pk).exists())
        self.target.refresh_from_db()
        self.assertTrue(self.target.check_password('pass12345'))

    def test_admin_group_and_superuser_get_200(self):
        root = User.objects.create_superuser(username='root', password='pass12345')
        for user in (_user('dueno', 'Administradores'), _user('dueno2', 'Administrador'), root):
            self.client.force_login(user)
            self.assertContains(self.client.get(reverse('dashboard')), reverse('users:user_list'))
            for url in self._routes(self.target.pk):
                self.assertEqual(self.client.get(url).status_code, 200, f"{user.username} {url}")

    def test_admin_cannot_grant_superuser_or_touch_superusers(self):
        root = User.objects.create_superuser(username='root', password='pass12345')
        self.client.force_login(_user('dueno', 'Administradores'))

        form = self.client.get(reverse('users:user_create')).context['form']
        self.assertNotIn('is_superuser', form.fields)
        self.client.post(reverse('users:user_create'), {
            'username': 'nuevo', 'password': 'clave12345', 'is_active': 'on', 'role': 'Cajeros',
            'is_superuser': 'on', 'is_staff': 'on'})
        nuevo = User.objects.get(username='nuevo')
        self.assertFalse(nuevo.is_superuser or nuevo.is_staff)

        # SPEC-36 R3: para el Dueño la cuenta técnica no existe
        for url in (reverse('users:user_edit', args=[root.pk]), reverse('users:user_delete', args=[root.pk])):
            self.assertEqual(self.client.post(url, {'username': 'root2'}).status_code, 404)
        root.refresh_from_db()
        self.assertEqual(root.username, 'root')

    def test_superuser_keeps_full_form(self):
        self.client.force_login(User.objects.create_superuser(username='root', password='pass12345'))

        form = self.client.get(reverse('users:user_create')).context['form']

        self.assertIn('is_superuser', form.fields)


class UserRoleSelectorTests(TestCase):
    """El rol se asigna desde el formulario y es el grupo que leen los permisos."""

    def setUp(self):
        self.root = User.objects.create_superuser(username='root', password='pass12345')
        self.client.force_login(self.root)

    def _create(self, role, username='nuevo'):
        return self.client.post(reverse('users:user_create'), {
            'username': username, 'password': 'clave12345', 'is_active': 'on', 'role': role})

    def test_create_assigns_group_with_sale_permission(self):
        self._create('Cajeros')

        user = User.objects.get(username='nuevo')
        self.assertEqual(list(user.groups.values_list('name', flat=True)), ['Cajeros'])
        self.assertTrue(user.has_perm('sales.add_sale'))
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('users:user_list')).status_code, 302)

    def test_edit_replaces_role_including_singular_groups(self):
        user = _user('pepe', 'Cajero')
        form = self.client.get(reverse('users:user_edit', args=[user.pk])).context['form']
        self.assertEqual(form.fields['role'].initial, 'Cajeros')

        self.client.post(reverse('users:user_edit', args=[user.pk]), {
            'username': 'pepe', 'is_active': 'on', 'role': 'Administradores'})

        self.assertEqual(list(user.groups.values_list('name', flat=True)), ['Administradores'])
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('users:user_list')).status_code, 200)

    def test_role_is_required_and_validated(self):
        self._create('')
        self._create('Superjefes', username='otro')

        self.assertFalse(User.objects.filter(username__in=['nuevo', 'otro']).exists())

    def test_admin_cannot_demote_self(self):
        admin = _user('dueno', 'Administradores')
        self.client.force_login(admin)

        response = self.client.post(reverse('users:user_edit', args=[admin.pk]), {
            'username': 'dueno', 'is_active': 'on', 'role': 'Cajeros'})

        self.assertContains(response, 'No podés quitarte el rol de Administrador')
        self.assertEqual(list(admin.groups.values_list('name', flat=True)), ['Administradores'])

    def test_list_shows_role_badges(self):
        _user('caja1', 'Cajeros')
        _user('jefe', 'Encargados')

        response = self.client.get(reverse('users:user_list'))

        self.assertContains(response, '<span class="role-badge role-cashier">Cajero</span>', html=True)
        self.assertContains(response, '<span class="role-badge role-manager">Encargado</span>', html=True)
