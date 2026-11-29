"""Regresiones para las correcciones de seguridad aplicadas en 2026-11-29."""
from datetime import timedelta
from unittest.mock import patch
import re

from django.contrib.auth.models import Group, User
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone
from django.http import HttpRequest

from .models import Paciente, PerfilUsuario
from .views import (
    _codigo_sesion_valido,
    _guardar_codigo_sesion,
    _is_safe_redirect_url,
    _obtener_ip_cliente,
)


class CorreccionesSeguridadTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()

    def test_redirect_solo_interno(self):
        self.assertTrue(_is_safe_redirect_url('/secretaria/'))
        self.assertFalse(_is_safe_redirect_url('https://evil.com'))
        self.assertFalse(_is_safe_redirect_url('//evil.com'))
        self.assertFalse(_is_safe_redirect_url('/\\evil.com'))
        self.assertFalse(_is_safe_redirect_url('javascript:alert(1)'))

    def test_codigo_no_se_guarda_en_claro(self):
        request = HttpRequest()
        request.session = {}
        _guardar_codigo_sesion(request, '2fa_codigo', '123456', '2fa')
        self.assertNotIn('123456', request.session.values())
        self.assertTrue(_codigo_sesion_valido(request, '2fa_codigo', '123456', '2fa'))
        self.assertFalse(_codigo_sesion_valido(request, '2fa_codigo', '000000', '2fa'))

    def test_ip_no_confia_en_x_forwarded_for_por_defecto(self):
        request = HttpRequest()
        request.META = {
            'REMOTE_ADDR': '10.0.0.1',
            'HTTP_X_FORWARDED_FOR': '1.2.3.4',
        }
        self.assertEqual(_obtener_ip_cliente(request), '10.0.0.1')

    def test_tres_codigos_erroneos_no_desactivan_la_cuenta(self):
        user = User.objects.create_user(
            username='paciente_prueba', password='ClaveSegura123456789!',
            email='paciente_prueba@example.com', is_active=True,
        )
        session = self.client.session
        solicitud = HttpRequest()
        solicitud.session = session
        _guardar_codigo_sesion(solicitud, 'desbloqueo_codigo', 'ABCDEFGH', 'desbloqueo')
        session['desbloqueo_usuario'] = user.username
        session['desbloqueo_correo'] = user.email
        session['desbloqueo_expira'] = (
            timezone.now() + timedelta(minutes=10)
        ).isoformat(timespec='seconds')
        session['desbloqueo_ultimo_envio'] = timezone.now().isoformat(timespec='seconds')
        session['desbloqueo_intentos'] = 0
        session['desbloqueo_origen'] = 'password_reset'
        session.save()

        for intento in range(3):
            response = self.client.post(
                '/desbloquear/verificar/', {'codigo': 'ZZZZZZZZ'}
            )
            # Los dos primeros re-renderizan; el tercero agota los intentos.
            self.assertEqual(response.status_code, 200 if intento < 2 else 302)

        user.refresh_from_db()
        self.assertTrue(user.is_active)
        session = self.client.session
        self.assertIn('desbloqueo_bloqueado_hasta', session)
        self.assertNotIn('desbloqueo_codigo', session)

    def test_reenvio_2fa_tiene_pausa(self):
        user = User.objects.create_user(
            username='usuario_2fa', password='ClaveSegura123456789!',
            email='usuario_2fa@example.com', is_active=True,
        )
        PerfilUsuario.objects.create(
            usuario=user, aprobado=True, autenticacion_2fa=True
        )

        with patch('pacientes.views._enviar_codigo_2fa') as enviar:
            response = self.client.post(
                '/', {'username': user.username, 'password': 'ClaveSegura123456789!'}
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.url, '/verificar-2fa/')
            self.assertEqual(enviar.call_count, 1)

            # Simular que paso mas de un minuto desde el primer envio.
            session = self.client.session
            session['2fa_ultimo_envio'] = (
                timezone.now() - timedelta(minutes=2)
            ).isoformat(timespec='seconds')
            session.save()
            cache.clear()

            self.client.post('/verificar-2fa/', {'accion': 'reenviar'})
            self.assertEqual(enviar.call_count, 2)

            # El segundo reenvio inmediato queda bloqueado por la pausa.
            self.client.post('/verificar-2fa/', {'accion': 'reenviar'})
            self.assertEqual(enviar.call_count, 2)

    def test_recuperacion_completa_cambia_la_clave(self):
        user = User.objects.create_user(
            username='recuperar_prueba', password='ClaveAnterior123456!',
            email='recuperar_prueba@example.com', is_active=True,
        )
        response = self.client.post(
            '/solicitud/correo/', {'email': user.email}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        encontrado = re.search(
            r'es:\s*([A-HJ-NP-Z2-9]{8})', mail.outbox[0].body
        )
        self.assertIsNotNone(encontrado)
        codigo = encontrado.group(1)

        nueva = 'NuevaClaveSegura123456!'
        response = self.client.post('/desbloquear/verificar/', {
            'codigo': codigo,
            'nueva_password1': nueva,
            'nueva_password2': nueva,
        })
        self.assertEqual(response.status_code, 302)
        user.refresh_from_db()
        self.assertTrue(user.check_password(nueva))

    def test_2fa_completa_autentica_al_usuario(self):
        user = User.objects.create_user(
            username='usuario_2fa_ok', password='ClaveSegura123456789!',
            email='usuario_2fa_ok@example.com', is_active=True,
        )
        PerfilUsuario.objects.create(
            usuario=user, aprobado=True, autenticacion_2fa=True
        )
        with patch('pacientes.views._enviar_codigo_2fa') as enviar:
            self.client.post(
                '/', {'username': user.username, 'password': 'ClaveSegura123456789!'}
            )
            codigo = enviar.call_args.args[2]

        response = self.client.post('/verificar-2fa/', {'codigo': codigo})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.session.get('_auth_user_id'), str(user.id))

    def test_rol_poliza_no_puede_desactivar_pacientes(self):
        user = User.objects.create_user(
            username='poliza_prueba', password='ClaveSegura123456789!', is_active=True
        )
        grupo, _ = Group.objects.get_or_create(name='Poliza')
        user.groups.add(grupo)
        paciente = Paciente.objects.create(
            nombre='Ana', apellido='Prueba', cedula='12345678',
            fecha_nacimiento='1990-01-01', activo=True,
        )
        self.client.force_login(user)
        response = self.client.post(f'/paciente/eliminar/{paciente.id}/')
        self.assertEqual(response.status_code, 302)
        paciente.refresh_from_db()
        self.assertTrue(paciente.activo)
