from decimal import Decimal
from datetime import date, time, timedelta
from unittest.mock import patch
import io
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, Client, override_settings
from django.urls import reverse
from django.template.loader import render_to_string
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.models import User, Group, Permission
from django.core.exceptions import ValidationError
from django.utils.timezone import now
from axes.models import AccessAttempt
from .models import (
    Paciente, SolicitudSecretaria, SolicitudLaboratorio,
    PlanSalud, Poliza, GastoPaciente, Familiar,
    TarifaEspecialidad, Medicamento, Receta, Factura, ExamenLaboratorio,
    PerfilUsuario, LogActividad, PreguntaSeguridad, RespuestaSeguridad
)
from .forms import (
    LoginForm, PacienteForm, PerfilForm, SolicitudSecretariaForm,
    SolicitudLaboratorioForm, ProcesarLaboratorioForm,
    TarifaEspecialidadForm, MedicamentoForm, RecetaForm,
    PlanSaludForm, GastoPacienteForm, FamiliarForm, TasaCambioForm,
    RegistroUsuarioForm, GestionBloqueosForm, ExamenLaboratorioForm,
    FacturaGenerarForm, MarcarPagoForm,
)
from .seguridad import (
    sanitizar_valor_exportacion, validar_archivo_excel, monto_no_negativo,
)
from django.conf import settings
from .validators import ValidarContrasenaFuerte


# ===================== HELPERS =====================

class BaseTest(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.validator = ValidarContrasenaFuerte()
        self._crear_grupos()

    def _crear_grupos(self):
        for nombre in ['Secretaria', 'Medico', 'Odontologo', 'Especialista', 'Laboratorio', 'Administracion', 'Poliza']:
            Group.objects.get_or_create(name=nombre)

    def _crear_usuario(self, username='testuser', password='Abc123!@#$%xyz78', grupo=None):
        user = User.objects.create_user(username=username, password=password)
        if grupo:
            user.groups.add(Group.objects.get(name=grupo))
        return user

    def _login(self, grupo=None):
        user = self._crear_usuario(grupo=grupo)
        self.client.force_login(user)
        return user

    def _crear_paciente(self, **kwargs):
        defaults = {
            'nombre': 'Juan', 'apellido': 'Perez', 'cedula': '12345678',
            'fecha_nacimiento': date(1990, 5, 15),
        }
        defaults.update(kwargs)
        return Paciente.objects.create(**defaults)


# ===================== MODEL TESTS =====================

class PacienteModelTest(BaseTest):
    def test_creacion_paciente(self):
        p = self._crear_paciente()
        self.assertEqual(p.nombre, 'Juan')
        self.assertEqual(p.apellido, 'Perez')
        self.assertEqual(p.cedula, '12345678')
        self.assertEqual(p.status_afiliado, 'Comunidad')
        self.assertEqual(p.saldo_plan_salud, Decimal('0.00'))

    def test_str_representation(self):
        p = self._crear_paciente()
        self.assertEqual(str(p), 'Juan Perez (12345678)')

    def test_cedula_unica(self):
        self._crear_paciente(cedula='12345678')
        with self.assertRaises(Exception):
            self._crear_paciente(cedula='12345678', nombre='Otro')

    def test_status_choices(self):
        p = self._crear_paciente(status_afiliado='Afiliado')
        self.assertEqual(p.status_afiliado, 'Afiliado')
        p2 = self._crear_paciente(cedula='87654321', status_afiliado='Comunidad')
        self.assertEqual(p2.status_afiliado, 'Comunidad')


class SolicitudSecretariaModelTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()
        self.especialista = self._crear_usuario('dr', 'Abc123!@', 'Medico')

    def test_creacion_solicitud(self):
        s = SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=self.especialista,
            fecha_cita=date(2026, 7, 10), hora_cita=time(10, 30),
            motivo_consulta='Dolor de cabeza'
        )
        self.assertEqual(s.estado, 'En Espera')
        self.assertFalse(s.cobro_nomina)
        self.assertIn('Juan', str(s))

    def test_estado_choices(self):
        s = SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=self.especialista,
            fecha_cita=date(2026, 7, 10), hora_cita=time(10, 30),
            estado='Atendido'
        )
        self.assertEqual(s.estado, 'Atendido')

    def test_cascade_delete_paciente(self):
        SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=self.especialista,
            fecha_cita=date(2026, 7, 10), hora_cita=time(10, 30),
        )
        self.assertEqual(SolicitudSecretaria.objects.count(), 1)
        self.paciente.delete()
        self.assertEqual(SolicitudSecretaria.objects.count(), 0)


class SolicitudLaboratorioModelTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()

    def test_creacion(self):
        s = SolicitudLaboratorio.objects.create(
            paciente=self.paciente, prueba_laboratorio='Hemograma',
            fecha_solicitud=date(2026, 7, 5)
        )
        self.assertEqual(s.estado, 'Pendiente')
        self.assertEqual(s.costo, Decimal('0.00'))
        self.assertIn('Hemograma', str(s))


class PlanSaludModelTest(BaseTest):
    def test_creacion(self):
        plan = PlanSalud.objects.create(
            nombre='Plan Básico', costo_mensual=Decimal('25.00'),
            descripcion='Cobertura básica'
        )
        self.assertEqual(str(plan), 'Plan Básico - $25.00/mes (4 servicios/año)')
        self.assertEqual(plan.servicios_maximos_anuales, 4)


class PolizaModelTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()
        self.plan = PlanSalud.objects.create(nombre='Plan Básico', costo_mensual=Decimal('25.00'))

    def test_creacion_poliza(self):
        p = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1), saldo_restante=Decimal('500.00')
        )
        self.assertEqual(p.estado, 'Activo')
        self.assertEqual(p.saldo_restante, Decimal('500.00'))

    def test_str_representation(self):
        p = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1)
        )
        self.assertIn('Juan', str(p))

    def test_consultas_usadas_anuales_sin_citas(self):
        p = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1)
        )
        self.assertEqual(p.consultas_usadas_anuales(), 0)

    def test_consultas_restantes_con_limite(self):
        self.plan.consultas_maximas_anuales = 4
        self.plan.save()
        p = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1)
        )
        self.assertEqual(p.consultas_restantes(), 4)

    def test_consultas_restantes_ilimitado(self):
        self.plan.servicios_maximos_anuales = 0
        self.plan.save()
        p = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1)
        )
        self.assertIsNone(p.consultas_restantes())

    def test_consultas_usadas_anuales_cuenta_citas(self):
        medico = self._crear_usuario('dr_cons', 'Abc123!@', 'Medico')
        p = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1)
        )
        SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=medico,
            fecha_cita=date(2026, 6, 1), hora_cita=time(10, 0),
            cubierto_por_poliza=True, poliza=p, estado='Atendido'
        )
        self.assertEqual(p.consultas_usadas_anuales(), 1)

    def test_consultas_restantes_agotado(self):
        self.plan.servicios_maximos_anuales = 1
        self.plan.save()
        medico = self._crear_usuario('dr_cons2', 'Abc123!@', 'Medico')
        p = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1)
        )
        SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=medico,
            fecha_cita=date(2026, 6, 1), hora_cita=time(10, 0),
            cubierto_por_poliza=True, poliza=p, estado='Atendido'
        )
        self.assertEqual(p.consultas_restantes(), 0)


class GastoPacienteModelTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()
        self.plan = PlanSalud.objects.create(nombre='Plan Básico', costo_mensual=Decimal('25.00'))
        self.poliza = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1), saldo_restante=Decimal('500.00')
        )

    def test_creacion_gasto(self):
        g = GastoPaciente.objects.create(
            poliza=self.poliza, concepto='Consulta',
            monto=Decimal('50.00'), fecha=date(2026, 6, 1)
        )
        self.assertEqual(str(g), 'Consulta - $50.00 (Juan Perez (12345678))')


class FamiliarModelTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()
        self.plan = PlanSalud.objects.create(nombre='Plan Básico', costo_mensual=Decimal('25.00'))
        self.poliza = Poliza.objects.create(paciente=self.paciente, plan=self.plan, fecha_inicio=date(2026, 1, 1))

    def test_creacion_familiar(self):
        f = Familiar.objects.create(
            poliza=self.poliza, nombre='Ana', apellido='Perez',
            cedula='1234567', parentesco='Cónyuge',
            fecha_nacimiento=date(1992, 3, 10)
        )
        self.assertEqual(str(f), 'Ana Perez (Cónyuge)')


class TarifaEspecialidadModelTest(BaseTest):
    def test_creacion(self):
        t = TarifaEspecialidad.objects.create(
            especialidad='Cardiología', costo_consulta=Decimal('80.00'),
            descripcion='Consulta cardiológica'
        )
        self.assertEqual(str(t), 'Cardiología - $80.00')
        self.assertTrue(t.activo)


class MedicamentoModelTest(BaseTest):
    def test_creacion(self):
        m = Medicamento.objects.create(
            nombre='Paracetamol', precio=Decimal('5.00'),
            cantidad_stock=100, lote='LOT001',
            fecha_vencimiento=date(2027, 12, 31)
        )
        self.assertEqual(str(m), 'Paracetamol (stock: 100)')
        self.assertTrue(m.activo)


class ExamenLaboratorioModelTest(BaseTest):
    def test_creacion_examen(self):
        ex = ExamenLaboratorio.objects.create(
            nombre='Hemograma Completo',
            descripcion='Recuento sanguíneo completo',
            costo=Decimal('25.00')
        )
        self.assertEqual(str(ex), 'Hemograma Completo - $25.00')
        self.assertTrue(ex.activo)

    def test_costo_afiliado_descuento(self):
        ex = ExamenLaboratorio.objects.create(
            nombre='Glicemia', costo=Decimal('50.00')
        )
        self.assertEqual(ex.costo_afiliado, Decimal('40.00'))  # 20% off

    def test_costo_afiliado_redondeo(self):
        ex = ExamenLaboratorio.objects.create(
            nombre='Perfil 20', costo=Decimal('33.33')
        )
        self.assertEqual(ex.costo_afiliado, Decimal('26.66'))


# ===================== VALIDATOR TESTS =====================

class ValidatorTest(BaseTest):
    def test_valida_password_valido(self):
        try:
            self.validator.validate('Abc123!@#$%xyz78')
        except ValidationError:
            self.fail('Password válido lanzó ValidationError')

    def test_rechaza_corto(self):
        with self.assertRaises(ValidationError) as ctx:
            self.validator.validate('Ab1!')
        self.assertIn('16 caracteres', str(ctx.exception))

    def test_rechaza_sin_mayuscula(self):
        with self.assertRaises(ValidationError) as ctx:
            self.validator.validate('abcd1234!@#$%xyz')
        self.assertIn('mayúscula', str(ctx.exception))

    def test_rechaza_sin_minuscula(self):
        with self.assertRaises(ValidationError) as ctx:
            self.validator.validate('ABCD1234!@#$%XYZ')
        self.assertIn('minúscula', str(ctx.exception))

    def test_rechaza_sin_numero(self):
        with self.assertRaises(ValidationError) as ctx:
            self.validator.validate('Abcdefg!@#$%xyzW')
        self.assertIn('número', str(ctx.exception))

    def test_rechaza_sin_especial(self):
        with self.assertRaises(ValidationError) as ctx:
            self.validator.validate('Abcdefg123456789')
        self.assertIn('especial', str(ctx.exception))

    def test_help_text(self):
        texto = self.validator.get_help_text()
        self.assertIn('16 caracteres', texto)
        self.assertIn('minúscula', texto)
        self.assertIn('mayúscula', texto)
        self.assertIn('número', texto)
        self.assertIn('especial', texto)


# ===================== FORM TESTS =====================

class LoginFormTest(BaseTest):
    def test_form_valido(self):
        form = LoginForm(data={'username': 'test', 'password': 'pass'})
        self.assertTrue(form.is_valid())

    def test_campos_requeridos(self):
        form = LoginForm(data={})
        self.assertFalse(form.is_valid())
        self.assertIn('username', form.errors)
        self.assertIn('password', form.errors)


class PacienteFormTest(BaseTest):
    def test_form_valido(self):
        form = PacienteForm(data={
            'nombre': 'Juan', 'apellido': 'Perez',
            'codigo_cedula': 'V', 'numero_cedula': '12345678',
            'codigo_telefono': '0412', 'numero_telefono': '1234567',
            'fecha_nacimiento': '1990-05-15',
            'status_afiliado': 'Afiliado', 'categoria_afiliado': 'Docente',
        })
        self.assertTrue(form.is_valid())

    def test_campos_requeridos(self):
        form = PacienteForm(data={})
        self.assertFalse(form.is_valid())
        self.assertIn('nombre', form.errors)
        self.assertIn('apellido', form.errors)
        self.assertIn('numero_cedula', form.errors)
        self.assertIn('fecha_nacimiento', form.errors)

    def test_cedula_unica(self):
        self._crear_paciente(cedula='12345678')
        form = PacienteForm(data={
            'nombre': 'Otro', 'apellido': 'Perez',
            'codigo_cedula': 'V', 'numero_cedula': '12345678',
            'codigo_telefono': '0412', 'numero_telefono': '1234567',
            'fecha_nacimiento': '1990-05-15',
            'status_afiliado': 'Afiliado', 'categoria_afiliado': 'Beneficiario',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('numero_cedula', form.errors)

    def test_nombre_con_numeros(self):
        form = PacienteForm(data={
            'nombre': 'Juan123', 'apellido': 'Perez',
            'codigo_cedula': 'V', 'numero_cedula': '22345678',
            'codigo_telefono': '0412', 'numero_telefono': '1234567',
            'fecha_nacimiento': '1990-05-15',
            'status_afiliado': 'Afiliado', 'categoria_afiliado': 'Docente',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('nombre', form.errors)

    def test_apellido_con_simbolos(self):
        form = PacienteForm(data={
            'nombre': 'Juan', 'apellido': 'Perez@#',
            'codigo_cedula': 'V', 'numero_cedula': '32345678',
            'codigo_telefono': '0412', 'numero_telefono': '1234567',
            'fecha_nacimiento': '1990-05-15',
            'status_afiliado': 'Afiliado', 'categoria_afiliado': 'Docente',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('apellido', form.errors)

    def test_nombre_con_acentos_y_enie(self):
        form = PacienteForm(data={
            'nombre': 'José María', 'apellido': 'Pérez Ñáñez',
            'codigo_cedula': 'V', 'numero_cedula': '42345678',
            'codigo_telefono': '0412', 'numero_telefono': '1234567',
            'fecha_nacimiento': '1990-05-15',
            'status_afiliado': 'Afiliado', 'categoria_afiliado': 'Docente',
        })
        self.assertTrue(form.is_valid(), form.errors)

    def test_nombre_normaliza_espacios(self):
        form = PacienteForm(data={
            'nombre': '  Juan   Pablo  ', 'apellido': '  Perez  ',
            'codigo_cedula': 'V', 'numero_cedula': '52345678',
            'codigo_telefono': '0412', 'numero_telefono': '1234567',
            'fecha_nacimiento': '1990-05-15',
            'status_afiliado': 'Afiliado', 'categoria_afiliado': 'Docente',
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['nombre'], 'Juan Pablo')
        self.assertEqual(form.cleaned_data['apellido'], 'Perez')

class PerfilFormEmailTest(BaseTest):
    def test_email_de_otro_usuario(self):
        User.objects.create_user('otro', email='otro@test.com', password='x')
        user = User.objects.create_user('yo', email='yo@test.com', password='x')

        form = PerfilForm(
            {'first_name': 'A', 'last_name': 'B', 'email': 'otro@test.com'},
            instance=user,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('email', form.errors)

    def test_mismo_email_del_propio_usuario(self):
        user = User.objects.create_user('yo', email='yo@test.com', password='x')

        form = PerfilForm(
            {'first_name': 'A', 'last_name': 'B', 'email': 'yo@test.com'},
            instance=user,
        )

        self.assertTrue(form.is_valid())

    def test_email_con_mayusculas_distintas(self):
        User.objects.create_user('otro', email='otro@test.com', password='x')
        user = User.objects.create_user('yo', email='yo@test.com', password='x')

        form = PerfilForm(
            {'first_name': 'A', 'last_name': 'B', 'email': 'OTRO@TEST.COM'},
            instance=user,
        )

        self.assertFalse(form.is_valid())

class SolicitudSecretariaFormTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()
        self.medico = self._crear_usuario('dr_medico', 'Abc123!@', 'Medico')

    def test_form_valido(self):
        form = SolicitudSecretariaForm(data={
            'paciente': self.paciente.id,
            'especialista': self.medico.id,
            'fecha_cita': '2027-07-15',
            'hora_cita': '14:30',
            'motivo_consulta': 'Control'
        })
        self.assertTrue(form.is_valid())

    def test_especialista_queryset_filtrado(self):
        odontologo = self._crear_usuario('dr_odon', 'Abc123!@', 'Odontologo')
        self._crear_usuario('solo_user', 'Abc123!@')
        form = SolicitudSecretariaForm()
        qs = form.fields['especialista'].queryset
        self.assertIn(self.medico, qs)
        self.assertIn(odontologo, qs)
        self.assertNotIn(User.objects.get(username='solo_user'), qs)


class SolicitudLaboratorioFormTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()

    def test_form_valido(self):
        form = SolicitudLaboratorioForm(data={
            'paciente': self.paciente.id,
            'examen': 1,
            'fecha_solicitud': '2026-07-05'
        })
        self.assertTrue(form.is_valid())

    def test_campos_requeridos(self):
        form = SolicitudLaboratorioForm(data={})
        self.assertFalse(form.is_valid())
        self.assertIn('paciente', form.errors)
        self.assertIn('examen', form.errors)


class ProcesarLaboratorioFormTest(BaseTest):
    def test_form_valido(self):
        form = ProcesarLaboratorioForm(data={
            'resultado': 'Normal', 'costo': '25.00', 'bioanalista': 'Dr. Lopez'
        })
        self.assertTrue(form.is_valid())


class TarifaEspecialidadFormTest(BaseTest):
    def test_form_valido(self):
        form = TarifaEspecialidadForm(data={
            'especialidad': 'Cardiología', 'costo_consulta': '80.00', 'porcentaje_medico': '50.00'
        })
        self.assertTrue(form.is_valid())

    def test_especialidad_unica(self):
        TarifaEspecialidad.objects.create(especialidad='Cardiología', costo_consulta=Decimal('80.00'))
        form = TarifaEspecialidadForm(data={
            'especialidad': 'Cardiología', 'costo_consulta': '90.00', 'porcentaje_medico': '50.00'
        })
        self.assertFalse(form.is_valid())


class MedicamentoFormTest(BaseTest):
    def test_form_valido(self):
        form = MedicamentoForm(data={
            'nombre': 'Paracetamol', 'precio': '5.00',
            'cantidad_stock': '100'
        })
        self.assertTrue(form.is_valid())


# ===================== VIEW TESTS =====================

class LoginViewTest(BaseTest):
    def test_login_page_carga(self):
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'ipp1/compartidos/login.html')

    def test_login_redirect_si_autenticado(self):
        self._login()
        response = self.client.get(reverse('login'))
        self.assertRedirects(response, reverse('home'))

    def test_login_valido(self):
        self._crear_usuario()
        response = self.client.post(reverse('login'), {
            'username': 'testuser', 'password': 'Abc123!@#$%xyz78'
        })
        self.assertRedirects(response, reverse('home'))

    def test_login_bloquea_segunda_sesion_en_otro_navegador(self):
        """Abrir la misma cuenta en otro navegador no debe tumbar la primera sesión."""
        self._crear_usuario()

        navegador_uno = Client()
        respuesta_uno = navegador_uno.post(reverse('login'), {
            'username': 'testuser', 'password': 'Abc123!@#$%xyz78'
        })
        self.assertRedirects(respuesta_uno, reverse('home'))

        navegador_dos = Client()
        respuesta_dos = navegador_dos.post(reverse('login'), {
            'username': 'testuser', 'password': 'Abc123!@#$%xyz78'
        })
        self.assertEqual(respuesta_dos.status_code, 200)
        self.assertContains(respuesta_dos, 'sesión abierta')
        self.assertNotIn('_auth_user_id', navegador_dos.session)

        # La sesión original debe seguir activa
        self.assertEqual(navegador_uno.get(reverse('home')).status_code, 200)

    def test_login_permite_si_la_sesion_anterior_ya_expiro(self):
        user = self._crear_usuario()
        PerfilUsuario.objects.create(
            usuario=user, aprobado=True, session_key='sesion-que-ya-no-existe'
        )
        response = self.client.post(reverse('login'), {
            'username': 'testuser', 'password': 'Abc123!@#$%xyz78'
        })
        self.assertRedirects(response, reverse('home'))

    def test_login_usuario_no_existe(self):
        response = self.client.post(reverse('login'), {
            'username': 'noexiste', 'password': 'Abc123!@'
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'incorrectos')

    def test_login_password_incorrecto(self):
        self._crear_usuario()
        response = self.client.post(reverse('login'), {
            'username': 'testuser', 'password': 'WrongPass1!'
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'incorrectos')

    def test_login_no_revela_que_usuario_existe(self):
        response_noexiste = self.client.post(reverse('login'), {
            'username': 'fantasma', 'password': 'Abc123!@'
        })
        self._crear_usuario()
        response_existe = self.client.post(reverse('login'), {
            'username': 'testuser', 'password': 'Mal123!@'
        })
        self.assertContains(response_noexiste, 'Usuario o contraseña incorrectos.')
        self.assertContains(response_existe, 'Usuario o contraseña incorrectos.')

    def test_login_no_activa_usuario_pendiente_de_aprobacion(self):
        user = self._crear_usuario()
        user.is_active = False
        user.save(update_fields=['is_active'])
        PerfilUsuario.objects.create(usuario=user, aprobado=False)

        response = self.client.post(reverse('login'), {
            'username': 'testuser', 'password': 'Abc123!@#$%xyz78'
        })

        self.assertRedirects(response, reverse('pendiente_aprobacion'))
        self.assertNotIn('_auth_user_id', self.client.session)
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertFalse(user.perfil.aprobado)


class LogoutViewTest(BaseTest):
    def test_logout_get_redirige_a_login(self):
        user = self._login()
        response = self.client.get(reverse('logout'))
        # GET /logout/ debe redirigir al login (302) sin cerrar la sesion
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('login'))
        # La sesion NO debe cerrarse con un GET
        self.assertIn('_auth_user_id', self.client.session)
        user.refresh_from_db()

    def test_logout_requiere_autenticacion(self):
        response = self.client.get(reverse('logout'))
        self.assertRedirects(response, reverse('login') + '?next=/logout/')

    def test_logout_valido(self):
        self._login()
        response = self.client.post(reverse('logout'))
        self.assertRedirects(response, reverse('login'))
        self.assertNotIn('_auth_user_id', self.client.session)


class AvisoDuracionTest(BaseTest):
    """Los avisos viven en un solo parcial (avisos.html) y se cierran solos."""

    def test_login_usa_el_parcial_de_avisos(self):
        respuesta = self.client.get(reverse('login') + '?timeout=1')
        self.assertContains(respuesta, 'aviso-ipp')
        self.assertContains(respuesta, 'TIEMPOS_MS')
        self.assertContains(respuesta, 'data-tipo="warning"')
        self.assertContains(respuesta, 'modern-warning-message')

    def test_login_con_error_marca_aviso_error(self):
        respuesta = self.client.post(
            reverse('login'),
            {'username': 'noexiste', 'password': 'clave-mala'},
        )
        self.assertContains(respuesta, 'data-tipo="error"')
        self.assertContains(respuesta, 'modern-error-message')

    def test_pagina_con_base_usa_el_parcial_de_avisos(self):
        # Poliza no puede registrar pacientes: genera un error y redirige a una
        # pagina que extiende base.html (aqui se comprueba el include compartido).
        self._login(grupo='Poliza')
        respuesta = self.client.post(reverse('registrar_paciente'), follow=True)
        self.assertRedirects(respuesta, reverse('pacientes_recientes'))
        self.assertContains(respuesta, 'data-tipo="error"')


class AutocompletadoTest(BaseTest):
    """Los datos del paciente/familiar no se rellenan con los del operador."""

    def test_paciente_no_autocompleta_nombre_apellido_direccion(self):
        form = PacienteForm()
        for campo in ('nombre', 'apellido', 'direccion'):
            self.assertEqual(
                form.fields[campo].widget.attrs.get('autocomplete'), 'off',
                f'El campo {campo} deberia desactivar el autocompletado',
            )

    def test_familiar_no_autocompleta_nombre_apellido(self):
        form = FamiliarForm()
        for campo in ('nombre', 'apellido'):
            self.assertEqual(
                form.fields[campo].widget.attrs.get('autocomplete'), 'off',
                f'El campo {campo} deberia desactivar el autocompletado',
            )

    def test_alta_paciente_desactiva_autocompletado_en_el_form(self):
        self._login(grupo='Secretaria')
        respuesta = self.client.get(reverse('registrar_paciente'))
        self.assertContains(respuesta, '<form method="post" autocomplete="off"')

    def test_perfil_declara_contrasena_actual_y_nuevas(self):
        self._login()
        respuesta = self.client.get(reverse('perfil_usuario'))
        self.assertContains(respuesta, 'autocomplete="current-password"')
        contenido = respuesta.content.decode()
        self.assertEqual(contenido.count('autocomplete="new-password"'), 2)

    def test_reset_declara_contrasena_nueva(self):
        html = render_to_string(
            'ipp1/contrasena/password_reset_confirm.html',
            {'validlink': True, 'form': SetPasswordForm(User())},
        )
        self.assertEqual(html.count('autocomplete="new-password"'), 2)
        self.assertNotIn('autocomplete="off"', html)


class ContrasenaSeguridadTest(BaseTest):
    """Validaciones de contrasenas: similitud, coincidencia y longitud."""

    def test_registro_rechaza_password_similar_al_usuario(self):
        respuesta = self.client.post(reverse('registro'), {
            'username': 'juanperezgarcia2026',
            'password': 'juanperezgarcia2026!A1',
            'password2': 'juanperezgarcia2026!A1',
            'name': 'Juan', 'last_name': 'Perez',
            'email': 'juanperezgarcia2026@test.com',
        })
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'similar')
        self.assertFalse(User.objects.filter(username='juanperezgarcia2026').exists())

    def test_registro_rechaza_password_distinta(self):
        respuesta = self.client.post(reverse('registro'), {
            'username': 'nuevo2',
            'password': 'Abc123!@#$%xyz78',
            'password2': 'Abc123!@#$%xyz99',
        })
        self.assertContains(respuesta, 'no coinciden')
        self.assertFalse(User.objects.filter(username='nuevo2').exists())

    def test_un_solo_mensaje_de_longitud(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_password('corta', user=User(username='x'))
        self.assertEqual(
            sum('16 caracteres' in m for m in ctx.exception.messages), 1
        )

    def test_login_no_limita_la_longitud(self):
        respuesta = self.client.get(reverse('login'))
        self.assertNotContains(respuesta, 'maxlength="16"')
        self.assertNotContains(respuesta, 'minlength="16"')

    def test_registro_no_limita_la_longitud(self):
        respuesta = self.client.get(reverse('registro'))
        self.assertNotContains(respuesta, 'maxlength="16"')

    def test_perfil_no_guarda_si_falta_la_contrasena_actual(self):
        user = self._login()
        user.first_name = 'Original'
        user.save()

        respuesta = self.client.post(reverse('perfil_usuario'), {
            'first_name': 'Cambiado',
            'last_name': '',
            'email': '',
            'old_password': '',
            'new_password1': 'Nueva123!@#$%xy9',
            'new_password2': 'Nueva123!@#$%xy9',
        })
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'Corrige los errores de la contraseña.')

        user.refresh_from_db()
        self.assertEqual(user.first_name, 'Original')
        self.assertTrue(user.check_password('Abc123!@#$%xyz78'))

    def test_perfil_cambia_contrasena_y_mantiene_sesion(self):
        user = self._login()

        respuesta = self.client.post(reverse('perfil_usuario'), {
            'first_name': 'Test',
            'last_name': 'User',
            'email': '',
            'old_password': 'Abc123!@#$%xyz78',
            'new_password1': 'Nueva123!@#$%xy9',
            'new_password2': 'Nueva123!@#$%xy9',
        })

        # assertRedirects comprueba tambien que la sesion siga activa
        self.assertRedirects(respuesta, reverse('perfil_usuario'))
        user.refresh_from_db()
        self.assertTrue(user.check_password('Nueva123!@#$%xy9'))

    def test_perfil_muestra_preguntas_de_seguridad(self):
        self._login()
        respuesta = self.client.get(reverse('perfil_usuario'))
        self.assertContains(respuesta, 'Preguntas de seguridad')
        for pregunta in PreguntaSeguridad.objects.filter(activa=True):
            self.assertContains(respuesta, f'name="respuesta_{pregunta.pk}"')

    def test_perfil_actualiza_respuesta_de_seguridad(self):
        user = self._login()
        pregunta = PreguntaSeguridad.objects.filter(activa=True).first()

        respuesta = self.client.post(reverse('perfil_usuario'), {
            'accion': 'seguridad',
            'password_actual': 'Abc123!@#$%xyz78',
            f'respuesta_{pregunta.pk}': 'NuevaRespuesta',
        })

        self.assertRedirects(respuesta, reverse('perfil_usuario'))
        guardada = RespuestaSeguridad.objects.get(usuario=user, pregunta=pregunta)
        self.assertTrue(guardada.verificar_respuesta('NuevaRespuesta'))

    def test_perfil_no_cambia_seguridad_sin_clave_actual(self):
        user = self._login()
        pregunta = PreguntaSeguridad.objects.filter(activa=True).first()

        respuesta = self.client.post(reverse('perfil_usuario'), {
            'accion': 'seguridad',
            'password_actual': 'incorrecta',
            f'respuesta_{pregunta.pk}': 'NuevaRespuesta',
        })

        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'La contraseña actual no es correcta.')
        self.assertFalse(
            RespuestaSeguridad.objects.filter(usuario=user, pregunta=pregunta).exists()
        )


class RegistroViewTest(BaseTest):
    def test_registro_page_carga(self):
        response = self.client.get(reverse('registro'))
        self.assertEqual(response.status_code, 200)

    def test_registro_valido(self):
        response = self.client.post(reverse('registro'), {
            'username': 'nuevousuario',
            'password': 'Abc123!@#$%xyz78',
            'password2': 'Abc123!@#$%xyz78',
            'name': 'Carlos',
            'last_name': 'Lopez',
            'email': 'carlos@test.com',
            'rol': 'Medico'
        })
        self.assertRedirects(response, reverse('login'))
        self.assertTrue(User.objects.filter(username='nuevousuario').exists())
        user = User.objects.get(username='nuevousuario')
        # EL ROL NO SE ASIGNA EN EL REGISTRO: QUEDA PENDIENTE DE APROBACION
        self.assertFalse(user.groups.exists())
        self.assertFalse(user.is_active)
        self.assertFalse(user.perfil.aprobado)

    def test_registro_no_permite_autoasignarse_administracion(self):
        response = self.client.post(reverse('registro'), {
            'username': 'aspirante',
            'password': 'Abc123!@#$%xyz78',
            'password2': 'Abc123!@#$%xyz78',
            'name': 'Ana',
            'last_name': 'Perez',
            'email': 'ana@test.com',
            'rol': 'Administracion'
        })
        self.assertRedirects(response, reverse('login'))
        user = User.objects.get(username='aspirante')
        self.assertFalse(user.groups.filter(name='Administracion').exists())
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_registro_usuario_duplicado(self):
        self._crear_usuario(username='existente')
        response = self.client.post(reverse('registro'), {
            'username': 'existente', 'password': 'Abc123!@', 'password2': 'Abc123!@'
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'ya existe')

    def test_registro_password_debil(self):
        response = self.client.post(reverse('registro'), {
            'username': 'nuevo', 'password': 'corta'
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '16 caracteres')


class AccessControlTest(BaseTest):
    """Prueba que cada vista rechace acceso sin permiso."""

    def test_secretaria_sin_login_redirect(self):
        for url_name in ['secretaria', 'registrar_paciente', 'crear_solicitud']:
            response = self.client.get(reverse(url_name))
            self.assertNotEqual(response.status_code, 200, f'{url_name} debería redirigir')

    def test_secretaria_denegado_sin_rol(self):
        self._login()
        response = self.client.get(reverse('secretaria'))
        self.assertRedirects(response, reverse('home'))

    def test_secretaria_acceso_valido(self):
        self._login(grupo='Secretaria')
        response = self.client.get(reverse('secretaria'))
        self.assertEqual(response.status_code, 200)

    def test_medico_denegado_sin_rol(self):
        self._login()
        response = self.client.get(reverse('medico_panel'))
        self.assertRedirects(response, reverse('home'))

    def test_medico_acceso_valido(self):
        self._login(grupo='Medico')
        response = self.client.get(reverse('medico_panel'))
        self.assertEqual(response.status_code, 200)

    def test_odontologo_denegado_sin_rol(self):
        self._login()
        response = self.client.get(reverse('odontologo'))
        self.assertRedirects(response, reverse('home'))

    def test_odontologo_acceso_valido(self):
        self._login(grupo='Odontologo')
        response = self.client.get(reverse('odontologo'))
        self.assertEqual(response.status_code, 200)

    def test_admin_denegado_sin_rol(self):
        self._login()
        response = self.client.get(reverse('inicio_admin'))
        self.assertRedirects(response, reverse('home'))

    def test_admin_acceso_valido(self):
        self._login(grupo='Administracion')
        response = self.client.get(reverse('inicio_admin'))
        self.assertEqual(response.status_code, 200)


class CitaFlowTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()
        self.medico = self._crear_usuario('dr_medico', 'Abc123!@', 'Medico')
        self.odontologo = self._crear_usuario('dr_odonto', 'Abc123!@', 'Odontologo')

    def test_crear_solicitud(self):
        self._login(grupo='Secretaria')
        response = self.client.post(reverse('crear_solicitud'), {
            'paciente': self.paciente.id,
            'especialista': self.medico.id,
            'fecha_cita': '2027-07-20',
            'hora_cita': '09:00',
            'motivo_consulta': 'Control general'
        }, follow=True)
        self.assertContains(response, 'exitosamente')
        self.assertEqual(SolicitudSecretaria.objects.count(), 1)

    def test_atender_cita_con_get_no_cambia_estado(self):
        cita = SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=self.medico,
            fecha_cita=date(2026, 7, 20), hora_cita=time(9, 0)
        )
        self._login(grupo='Medico')
        response = self.client.get(reverse('atender_cita', args=[cita.id]))
        self.assertRedirects(response, reverse('citas_recibidas_medico'))
        cita.refresh_from_db()
        self.assertEqual(cita.estado, 'En Espera')

    def test_atender_cita_valido(self):
        cita = SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=self.medico,
            fecha_cita=date(2026, 7, 20), hora_cita=time(9, 0)
        )
        self.client.force_login(self.medico)
        response = self.client.post(reverse('atender_cita', args=[cita.id]))
        self.assertRedirects(response, reverse('citas_recibidas_medico'))
        cita.refresh_from_db()
        self.assertEqual(cita.estado, 'Atendido')

    def test_cancelar_cita_valido(self):
        cita = SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=self.medico,
            fecha_cita=date(2026, 7, 20), hora_cita=time(9, 0)
        )
        self.client.force_login(self.medico)
        response = self.client.post(reverse('cancelar_cita', args=[cita.id]))
        self.assertRedirects(response, reverse('citas_recibidas_medico'))
        cita.refresh_from_db()
        self.assertEqual(cita.estado, 'Cancelado')

    def test_crear_solicitud_con_poliza_cubre_cita(self):
        plan = PlanSalud.objects.create(nombre='Test', costo_mensual=Decimal('10'), servicios_maximos_anuales=4)
        Poliza.objects.create(
            paciente=self.paciente, plan=plan,
            fecha_inicio=date(2026, 1, 1), estado='Activo'
        )
        self._login(grupo='Secretaria')
        response = self.client.post(reverse('crear_solicitud'), {
            'paciente': self.paciente.id,
            'especialista': self.odontologo.id,
            'fecha_cita': '2027-07-20',
            'hora_cita': '09:00',
        }, follow=True)
        self.assertContains(response, 'exitosamente')
        cita = SolicitudSecretaria.objects.first()
        self.assertTrue(cita.cubierto_por_poliza)
        self.assertIsNotNone(cita.poliza)

    def test_crear_solicitud_poliza_agotada_muestra_warning(self):
        plan = PlanSalud.objects.create(nombre='Test', costo_mensual=Decimal('10'), servicios_maximos_anuales=1)
        poliza = Poliza.objects.create(
            paciente=self.paciente, plan=plan,
            fecha_inicio=date(2026, 1, 1), estado='Activo'
        )
        SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=self.odontologo,
            fecha_cita=date(2026, 5, 1), hora_cita=time(10, 0),
            cubierto_por_poliza=True, poliza=poliza, estado='Atendido'
        )
        self._login(grupo='Secretaria')
        response = self.client.post(reverse('crear_solicitud'), {
            'paciente': self.paciente.id,
            'especialista': self.odontologo.id,
            'fecha_cita': '2027-07-20',
            'hora_cita': '09:00',
        }, follow=True)
        self.assertContains(response, 'agotado')
        cita = SolicitudSecretaria.objects.last()
        self.assertFalse(cita.cubierto_por_poliza)


class CitaRefinarTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()
        self.medico = self._crear_usuario('dr_ref', 'Abc123!@', 'Medico')
        self.cita = SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=self.medico,
            fecha_cita=date(2027, 8, 10), hora_cita=time(9, 0),
            motivo_consulta='Control', estado='En Espera'
        )

    def test_refinar_cita_get(self):
        self.client.force_login(self.medico)
        response = self.client.get(reverse('refinar_cita', args=[self.cita.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Refinar Cita')

    def test_refinar_cita_post_valido(self):
        self.client.force_login(self.medico)
        response = self.client.post(reverse('refinar_cita', args=[self.cita.id]), {
            'fecha_cita': '2027-09-15', 'hora_cita': '14:30',
        }, follow=True)
        self.assertContains(response, 'reprogramada')
        self.cita.refresh_from_db()
        self.assertEqual(self.cita.fecha_cita, date(2027, 9, 15))
        self.assertEqual(self.cita.hora_cita, time(14, 30))
        self.assertEqual(self.cita.estado, 'En Espera')

    def test_refinar_cita_rechaza_fecha_pasada(self):
        self.client.force_login(self.medico)
        response = self.client.post(reverse('refinar_cita', args=[self.cita.id]), {
            'fecha_cita': '2020-01-01', 'hora_cita': '10:00',
        }, follow=True)
        self.assertContains(response, 'no puede ser en el pasado')
        self.cita.refresh_from_db()
        self.assertEqual(self.cita.fecha_cita, date(2027, 8, 10))

    def test_refinar_cita_rechaza_doble_reserva(self):
        SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=self.medico,
            fecha_cita=date(2027, 9, 15), hora_cita=time(14, 30),
            estado='En Espera'
        )
        self.client.force_login(self.medico)
        response = self.client.post(reverse('refinar_cita', args=[self.cita.id]), {
            'fecha_cita': '2027-09-15', 'hora_cita': '14:30',
        }, follow=True)
        self.assertContains(response, 'ya tiene una cita programada')
        self.cita.refresh_from_db()
        self.assertEqual(self.cita.fecha_cita, date(2027, 8, 10))

    def test_refinar_cita_solo_estado_en_espera(self):
        self.cita.estado = 'Atendido'
        self.cita.save()
        self.client.force_login(self.medico)
        response = self.client.get(reverse('refinar_cita', args=[self.cita.id]))
        self.assertNotEqual(response.status_code, 200)

    def test_refinar_cita_denegado_sin_permiso(self):
        user = self._crear_usuario('noro', 'Abc123!@')
        self.client.force_login(user)
        response = self.client.get(reverse('refinar_cita', args=[self.cita.id]))
        self.assertNotEqual(response.status_code, 200)


class MisSolicitudesTest(BaseTest):
    def test_mis_solicitudes_denegado_sin_rol(self):
        self._login(grupo='Medico')
        response = self.client.get(reverse('mis_solicitudes'))
        self.assertRedirects(response, reverse('home'))

    def test_mis_solicitudes_muestra_solo_las_propias(self):
        secre1 = self._crear_usuario('secre1', 'Abc123!@', 'Secretaria')
        secre2 = self._crear_usuario('secre2', 'Abc123!@', 'Secretaria')
        medico = self._crear_usuario('dr_x', 'Abc123!@', 'Medico')
        p1 = self._crear_paciente(cedula='11111111')
        p2 = self._crear_paciente(cedula='22222222')
        SolicitudSecretaria.objects.create(
            paciente=p1, especialista=medico, creada_por=secre1,
            fecha_cita=date(2026, 7, 10), hora_cita=time(10, 0)
        )
        SolicitudSecretaria.objects.create(
            paciente=p2, especialista=medico, creada_por=secre2,
            fecha_cita=date(2026, 7, 11), hora_cita=time(11, 0)
        )
        self.client.force_login(secre1)
        response = self.client.get(reverse('mis_solicitudes'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '11111111')
        self.assertNotContains(response, '22222222')

    def test_mis_solicitudes_acceso_superuser(self):
        superuser = User.objects.create_superuser('root', 'root@test.com', 'Abc123!@')
        self.client.force_login(superuser)
        response = self.client.get(reverse('mis_solicitudes'))
        self.assertEqual(response.status_code, 200)


class PacienteCRUDTest(BaseTest):
    def test_registrar_paciente(self):
        self._login(grupo='Secretaria')
        response = self.client.post(reverse('registrar_paciente'), {
            'nombre': 'Maria', 'apellido': 'Gomez',
            'codigo_cedula': 'V', 'numero_cedula': '87654321',
            'codigo_telefono': '0414', 'numero_telefono': '7654321',
            'fecha_nacimiento': '1985-03-22',
            'status_afiliado': 'Afiliado', 'categoria_afiliado': 'Docente',
        }, follow=True)
        self.assertContains(response, 'exitosamente')
        self.assertTrue(Paciente.objects.filter(cedula='87654321').exists())


class LaboratorioFlowTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()

    def test_registrar_solicitud_lab(self):
        self._login(grupo='Laboratorio')
        response = self.client.post(reverse('registrar_laboratorio'), {
            'paciente': self.paciente.id,
            'examen': 1,
            'fecha_solicitud': '2026-07-05'
        }, follow=True)
        self.assertContains(response, 'exitosamente')

    def test_procesar_solicitud_lab(self):
        solicitud = SolicitudLaboratorio.objects.create(
            paciente=self.paciente, prueba_laboratorio='Hemograma',
            fecha_solicitud=date(2026, 7, 5)
        )
        self._login(grupo='Laboratorio')
        response = self.client.post(reverse('solicitudes_pendientes_laboratorio'), {
            'solicitud_id': solicitud.id,
            'resultado': 'Valores normales',
            'costo': '30.00',
            'bioanalista': 'Dr. Hernandez'
        }, follow=True)
        self.assertContains(response, 'exitosamente')
        solicitud.refresh_from_db()
        self.assertEqual(solicitud.estado, 'Procesado')
        self.assertEqual(solicitud.costo, Decimal('30.00'))


class CatalogoExamenesTest(BaseTest):
    def test_catalogo_denegado_sin_login(self):
        response = self.client.get(reverse('catalogo_examenes'))
        self.assertNotEqual(response.status_code, 200)

    def test_catalogo_acceso_laboratorio(self):
        self._login(grupo='Laboratorio')
        ExamenLaboratorio.objects.create(nombre='Hemograma', costo=Decimal('25'))
        response = self.client.get(reverse('catalogo_examenes'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Hemograma')

    def test_catalogo_crear_examen(self):
        self._login(grupo='Laboratorio')
        response = self.client.post(reverse('catalogo_examenes'), {
            'accion': 'crear', 'nombre': 'Glicemia',
            'costo': '15.00', 'descripcion': 'Glucosa en sangre'
        }, follow=True)
        self.assertContains(response, 'creado')
        self.assertTrue(ExamenLaboratorio.objects.filter(nombre='Glicemia').exists())

    def test_catalogo_crear_examen_costo_invalido(self):
        # Un costo no numérico ya no se silencia: se rechaza y no crea el examen.
        self._login(grupo='Laboratorio')
        response = self.client.post(reverse('catalogo_examenes'), {
            'accion': 'crear', 'nombre': 'Perfil 20',
            'costo': 'abc', 'descripcion': ''
        }, follow=True)
        self.assertContains(response, 'costo')
        self.assertFalse(ExamenLaboratorio.objects.filter(nombre='Perfil 20').exists())

    def test_catalogo_crear_examen_costo_negativo(self):
        # Un costo negativo se rechaza en el servidor.
        self._login(grupo='Laboratorio')
        response = self.client.post(reverse('catalogo_examenes'), {
            'accion': 'crear', 'nombre': 'Perfil 30',
            'costo': '-5', 'descripcion': ''
        }, follow=True)
        self.assertContains(response, 'costo')
        self.assertFalse(ExamenLaboratorio.objects.filter(nombre='Perfil 30').exists())

    def _archivo_excel(self, filas):
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        for fila in filas:
            ws.append(fila)
        buffer = io.BytesIO()
        wb.save(buffer)
        return SimpleUploadedFile(
            'catalogo.xlsx',
            buffer.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )

    def test_importar_catalogo_denegado_sin_login(self):
        response = self.client.get(reverse('importar_catalogo_examenes'))
        self.assertNotEqual(response.status_code, 200)

    def test_importar_catalogo_acceso_laboratorio(self):
        self._login(grupo='Laboratorio')
        response = self.client.get(reverse('importar_catalogo_examenes'))
        self.assertEqual(response.status_code, 200)

    def test_importar_catalogo_crea_y_desactiva(self):
        self._login(grupo='Laboratorio')
        archivo = self._archivo_excel([
            ['Nombre', 'Descripción', 'Costo Base', 'Estado'],
            ['Hemograma importado', 'Conteo sanguíneo', '10.00', 'Activo'],
            ['Glucosa importada', 'Química sanguínea', '8.00', 'Inactivo'],
            ['Costo negativo', 'No debe importarse', '-5', 'Activo'],
        ])
        response = self.client.post(
            reverse('importar_catalogo_examenes'),
            {'archivo': archivo},
            follow=True,
        )
        self.assertContains(response, 'Importación completada')
        self.assertContains(response, 'no puede ser negativo')
        self.assertTrue(ExamenLaboratorio.objects.filter(
            nombre='Hemograma importado', activo=True).exists())
        self.assertTrue(ExamenLaboratorio.objects.filter(
            nombre='Glucosa importada', activo=False).exists())
        self.assertFalse(ExamenLaboratorio.objects.filter(
            nombre='Costo negativo').exists())

    def test_importar_catalogo_actualiza_existente(self):
        self._login(grupo='Laboratorio')
        ExamenLaboratorio.objects.create(
            nombre='Hemograma actualizado', costo=Decimal('5.00'))
        archivo = self._archivo_excel([
            ['Nombre', 'Descripción', 'Costo Base', 'Estado'],
            ['Hemograma actualizado', 'Nueva descripción', '12.00', 'Inactivo'],
        ])
        response = self.client.post(
            reverse('importar_catalogo_examenes'),
            {'archivo': archivo},
            follow=True,
        )
        self.assertContains(response, 'actualizado')
        examen = ExamenLaboratorio.objects.get(nombre='Hemograma actualizado')
        self.assertEqual(examen.costo, Decimal('12.00'))
        self.assertFalse(examen.activo)

    def test_importar_catalogo_rechaza_extension(self):
        self._login(grupo='Laboratorio')
        archivo = SimpleUploadedFile(
            'catalogo.csv', b'nombre,costo\nX,1\n', content_type='text/csv')
        response = self.client.post(
            reverse('importar_catalogo_examenes'),
            {'archivo': archivo},
            follow=True,
        )
        self.assertContains(response, 'debe ser .xlsx')


class TarifaMedicamentoCRUDTest(BaseTest):
    def test_crear_tarifa(self):
        self._login(grupo='Administracion')
        response = self.client.post(reverse('costos_especialista'), {
            'accion': 'crear',
            'especialidad': 'Dermatología',
            'costo_consulta': '60.00',
            'porcentaje_medico': '50.00',
        }, follow=True)
        self.assertContains(response, 'correctamente')
        self.assertTrue(TarifaEspecialidad.objects.filter(especialidad='Dermatología').exists())

    def test_crear_medicamento(self):
        self._login(grupo='Especialista')
        response = self.client.post(reverse('medicamentos_especialista'), {
            'accion': 'crear',
            'nombre': 'Ibuprofeno',
            'precio': '3.50',
            'cantidad_stock': 200,
        }, follow=True)
        self.assertContains(response, 'registrado')
        self.assertTrue(Medicamento.objects.filter(nombre='Ibuprofeno').exists())


class HistorialEspecialistaTest(BaseTest):
    def test_historial_especialista_denegado(self):
        self._login(grupo='Medico')
        response = self.client.get(reverse('consulta_historial_especialista'))
        self.assertRedirects(response, reverse('home'))

    def test_historial_especialista_acceso(self):
        self._login(grupo='Especialista')
        response = self.client.get(reverse('consulta_historial_especialista'))
        self.assertEqual(response.status_code, 200)


class PolizaFlowTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()
        self.plan = PlanSalud.objects.create(nombre='Plan Premium', costo_mensual=Decimal('50.00'))

    def test_crear_poliza(self):
        self._login(grupo='Administracion')
        response = self.client.post(reverse('poliza_crear'), {
            'paciente': self.paciente.id,
            'plan': self.plan.id,
            'fecha_inicio': '2026-01-01',
            'cuota_inicial': '10.00',
            'saldo_restante': '10.00',
            'estado': 'Activo',
        }, follow=True)
        self.assertContains(response, 'creada')
        self.assertEqual(Poliza.objects.count(), 1)

    def test_crear_poliza_sin_plan(self):
        self._login(grupo='Administracion')
        response = self.client.post(reverse('poliza_crear'), {
            'paciente': self.paciente.id,
            'plan': '',
            'fecha_inicio': '2026-01-01',
            'cuota_inicial': '10.00',
            'saldo_restante': '10.00',
            'estado': 'Activo',
        }, follow=True)
        self.assertEqual(Poliza.objects.count(), 0)
        self.assertContains(response, 'obligatorio')

    def test_registrar_gasto_descuenta_saldo(self):
        poliza = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1), saldo_restante=Decimal('500.00')
        )
        self._login(grupo='Administracion')
        response = self.client.post(reverse('poliza_registrar_gasto', args=[poliza.id]), {
            'concepto': 'Medicamentos',
            'monto': '100.00',
            'fecha': '2026-06-15',
        }, follow=True)
        self.assertContains(response, 'registrado')
        poliza.refresh_from_db()
        self.assertEqual(poliza.saldo_restante, Decimal('400.00'))

    def test_registrar_gasto_monto_invalido(self):
        poliza = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1), saldo_restante=Decimal('500.00')
        )
        self._login(grupo='Administracion')
        response = self.client.post(reverse('poliza_registrar_gasto', args=[poliza.id]), {
            'concepto': 'Test',
            'monto': 'no_numerico',
            'fecha': '2026-06-15',
        }, follow=True)
        self.assertContains(response, 'número')
        poliza.refresh_from_db()
        self.assertEqual(poliza.saldo_restante, Decimal('500.00'))


class AdminMenuTest(BaseTest):
    def test_rechazar_usuario_pendiente_lo_desactiva_sin_eliminarlo(self):
        user = self._crear_usuario('pendiente', 'Abc123!@#$%xyz78')
        user.is_active = False
        user.save(update_fields=['is_active'])
        perfil = PerfilUsuario.objects.create(usuario=user, aprobado=False)
        admin = self._login(grupo='Administracion')

        response = self.client.post(
            reverse('aprobar_usuario', args=[user.id]),
            {'accion': 'rechazar'},
        )

        self.assertRedirects(response, reverse('usuarios_pendientes'))
        self.assertTrue(User.objects.filter(id=user.id).exists())
        user.refresh_from_db()
        perfil.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertFalse(perfil.aprobado)
        self.assertEqual(perfil.aprobado_por, admin)
        self.assertContains(
            self.client.get(reverse('ver_logs')),
            'Rechazó y desactivó al usuario pendiente',
        )

    def test_aprobar_usuario_asigna_el_rol_elegido(self):
        user = self._crear_usuario('nuevo', 'Abc123!@#$%xyz78')
        user.is_active = False
        user.save(update_fields=['is_active'])
        PerfilUsuario.objects.create(usuario=user, aprobado=False)
        self._login(grupo='Administracion')

        response = self.client.post(
            reverse('aprobar_usuario', args=[user.id]),
            {'accion': 'aprobar', 'rol': 'Medico'},
        )

        self.assertRedirects(response, reverse('usuarios_pendientes'))
        user.refresh_from_db()
        self.assertTrue(user.is_active)
        self.assertTrue(user.groups.filter(name='Medico').exists())

    def test_aprobar_usuario_ignora_rol_invalido(self):
        user = self._crear_usuario('nuevo2', 'Abc123!@#$%xyz78')
        user.is_active = False
        user.save(update_fields=['is_active'])
        PerfilUsuario.objects.create(usuario=user, aprobado=False)
        self._login(grupo='Administracion')

        self.client.post(
            reverse('aprobar_usuario', args=[user.id]),
            {'accion': 'aprobar', 'rol': 'Superuser'},
        )

        user.refresh_from_db()
        self.assertTrue(user.is_active)
        self.assertFalse(user.groups.exists())

    def test_menu_admin_agrega_rol_sin_borrar(self):
        user = self._crear_usuario('target', 'Abc123!@', 'Medico')
        self._login(grupo='Administracion')
        response = self.client.post(reverse('menu_admin'), {
            'usuario_id': user.id,
            'rol_nombre': 'Odontologo'
        }, follow=True)
        self.assertContains(response, 'asignado')
        user.refresh_from_db()
        self.assertTrue(user.groups.filter(name='Medico').exists())
        self.assertTrue(user.groups.filter(name='Odontologo').exists())

    def test_menu_admin_quita_todos_los_roles(self):
        user = self._crear_usuario('target', 'Abc123!@', 'Medico')
        self._login(grupo='Administracion')
        response = self.client.post(reverse('menu_admin'), {
            'usuario_id': user.id,
            'rol_nombre': ''
        }, follow=True)
        self.assertContains(response, 'quitado')
        user.refresh_from_db()
        self.assertEqual(user.groups.count(), 0)

    def test_menu_admin_toggle_status(self):
        user = self._crear_usuario('target', 'Abc123!@')
        self.assertTrue(user.is_active)
        self._login(grupo='Administracion')
        response = self.client.post(reverse('menu_admin'), {
            'usuario_id': user.id,
            'toggle_status': '1'
        }, follow=True)
        user.refresh_from_db()
        self.assertFalse(user.is_active)

    def test_menu_admin_no_desactiva_superuser(self):
        superuser = User.objects.create_superuser(username='jefe', password='Abc123!@')
        self.assertTrue(superuser.is_active)
        self._login(grupo='Administracion')
        response = self.client.post(reverse('menu_admin'), {
            'usuario_id': superuser.id,
            'toggle_status': '1'
        }, follow=True)
        superuser.refresh_from_db()
        self.assertTrue(superuser.is_active)
        self.assertContains(response, 'No puedes modificar')

    def test_menu_admin_no_quita_roles_superuser(self):
        superuser = User.objects.create_superuser(username='jefe2', password='Abc123!@')
        self.assertTrue(superuser.is_superuser)
        self._login(grupo='Administracion')
        response = self.client.post(reverse('menu_admin'), {
            'usuario_id': superuser.id,
            'rol_nombre': ''
        }, follow=True)
        superuser.refresh_from_db()
        self.assertTrue(superuser.is_superuser)
        self.assertContains(response, 'No puedes modificar')

    def test_menu_admin_no_modifica_propia_cuenta(self):
        admin = self._login(grupo='Administracion')
        response = self.client.post(reverse('menu_admin'), {
            'usuario_id': admin.id,
            'rol_nombre': 'Medico'
        }, follow=True)
        self.assertContains(response, 'No puedes modificar')


class SaldosAdminTest(BaseTest):
    def test_saldos_filtro_respeta_conteo(self):
        self._crear_paciente(cedula='11111111', status_afiliado='Afiliado')
        self._crear_paciente(cedula='22222222', status_afiliado='Comunidad')
        self._crear_paciente(cedula='33333333', status_afiliado='Afiliado')
        self._login(grupo='Administracion')
        response = self.client.get(reverse('saldos_admin'), {'q': '33333333'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '33333333')
        self.assertNotContains(response, '11111111')


class ReporteAdminTest(BaseTest):
    def test_reporte_calcula_nomina(self):
        paciente = self._crear_paciente()
        medico = self._crear_usuario('dr', 'Abc123!@', 'Medico')
        SolicitudSecretaria.objects.create(
            paciente=paciente, especialista=medico,
            fecha_cita=date(2026, 6, 1), hora_cita=time(10, 0),
            estado='Atendido', cobro_nomina=True
        )
        SolicitudSecretaria.objects.create(
            paciente=paciente, especialista=medico,
            fecha_cita=date(2026, 6, 2), hora_cita=time(11, 0),
            estado='Atendido', cobro_nomina=False
        )
        self._login(grupo='Administracion')
        response = self.client.get(reverse('reporte_admin'))
        self.assertContains(response, '50,00')
        self.assertContains(response, '2')


class GastosPorPacienteTest(BaseTest):
    def test_gastos_por_paciente_denegado_sin_rol(self):
        self._login(grupo='Medico')
        response = self.client.get(reverse('gastos_por_paciente'))
        self.assertRedirects(response, reverse('home'))

    def test_gastos_por_paciente_acceso_admin(self):
        self._login(grupo='Administracion')
        response = self.client.get(reverse('gastos_por_paciente'))
        self.assertEqual(response.status_code, 200)

    def test_gastos_por_paciente_acceso_secretaria(self):
        self._login(grupo='Secretaria')
        response = self.client.get(reverse('gastos_por_paciente'))
        self.assertEqual(response.status_code, 200)


class LandingPageTest(BaseTest):
    def test_landing_muestra_botones_secretaria(self):
        self._login(grupo='Secretaria')
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'Secretaría')

    def test_landing_muestra_botones_medico(self):
        self._login(grupo='Medico')
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'Servicio Médico')

    def test_landing_muestra_botones_admin(self):
        self._login(grupo='Administracion')
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'Administración')


class PolizaFichaTest(BaseTest):
    """El rol Póliza debe poder consultar la ficha de los pacientes (solo lectura)."""

    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()

    def test_landing_poliza_habilita_modulo(self):
        self._login(grupo='Poliza')
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'Póliza')
        self.assertContains(response, reverse('poliza_inicio'))

    def test_poliza_ve_tarjeta_ver_ficha(self):
        self._login(grupo='Poliza')
        response = self.client.get(reverse('poliza_inicio'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Ver Ficha')
        self.assertContains(response, reverse('pacientes_recientes'))

    def test_secretaria_no_ve_tarjeta_ver_ficha_de_poliza(self):
        self._login(grupo='Secretaria')
        response = self.client.get(reverse('poliza_inicio'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Consultar la ficha de los pacientes registrados')

    def test_poliza_lista_pacientes_y_abre_ficha(self):
        self._login(grupo='Poliza')
        response = self.client.get(reverse('pacientes_recientes'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.paciente.nombre)
        self.assertContains(response, reverse('detalle_paciente', args=[self.paciente.id]))
        self.assertContains(response, 'Ver Ficha')
        self.assertNotContains(response, reverse('editar_paciente', args=[self.paciente.id]))

    def test_poliza_accede_detalle_paciente(self):
        self._login(grupo='Poliza')
        response = self.client.get(reverse('detalle_paciente', args=[self.paciente.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.paciente.cedula)

    def test_poliza_no_puede_registrar_paciente(self):
        self._login(grupo='Poliza')
        response = self.client.post(reverse('registrar_paciente'), {
            'nombre': 'Intruso', 'apellido': 'Prueba',
            'codigo_cedula': 'V', 'numero_cedula': '99999999',
            'codigo_telefono': '0412', 'numero_telefono': '1234567',
            'fecha_nacimiento': '1990-05-15',
            'status_afiliado': 'Afiliado', 'categoria_afiliado': 'Docente',
        }, follow=True)
        self.assertFalse(Paciente.objects.filter(cedula='99999999').exists())
        self.assertContains(response, 'solo lectura')

    def test_poliza_registrar_paciente_es_solo_lectura(self):
        self._login(grupo='Poliza')
        response = self.client.get(reverse('registrar_paciente'))
        self.assertContains(response, 'Ver Ficha')
        self.assertNotContains(response, 'Guardar Paciente')

    def test_secretaria_si_ve_formulario_de_registro(self):
        self._login(grupo='Secretaria')
        response = self.client.get(reverse('registrar_paciente'))
        self.assertContains(response, 'Guardar Paciente')

    def test_otro_rol_no_accede_lista_de_pacientes(self):
        self._login(grupo='Medico')
        response = self.client.get(reverse('pacientes_recientes'))
        self.assertRedirects(response, reverse('home'))


class ExportTest(BaseTest):
    def test_export_pacientes_csv_admin(self):
        self._crear_paciente()
        self._login(grupo='Administracion')
        response = self.client.get(reverse('exportar_pacientes_csv'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/csv')
        self.assertIn('Juan', str(response.content))

    def test_export_pacientes_excel_admin(self):
        self._crear_paciente()
        self._login(grupo='Administracion')
        response = self.client.get(reverse('exportar_pacientes_excel'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('spreadsheetml', response['Content-Type'])

    def test_export_report_excel_admin(self):
        self._login(grupo='Administracion')
        response = self.client.get(reverse('exportar_reporte_excel'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('spreadsheetml', response['Content-Type'])

    def test_export_report_csv_admin(self):
        self._login(grupo='Administracion')
        response = self.client.get(reverse('exportar_reporte_csv'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/csv')

    def test_export_denegado_sin_admin(self):
        self._login(grupo='Secretaria')
        response = self.client.get(reverse('exportar_pacientes_csv'))
        self.assertNotEqual(response.status_code, 200)


class PricingTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente_afiliado = self._crear_paciente(status_afiliado='Afiliado')
        self.paciente_comunidad = self._crear_paciente(cedula='87654321', status_afiliado='Comunidad')
        self.medico = self._crear_usuario('dr_medico', 'Abc123!@', 'Medico')
        self.tarifa = TarifaEspecialidad.objects.create(
            especialidad='Medicina General', costo_consulta=Decimal('30.00'), activo=True
        )

    def _crear_cita(self, paciente, especialista=None, cubierto=False, estado='En Espera'):
        return SolicitudSecretaria.objects.create(
            paciente=paciente,
            especialista=especialista or self.medico,
            fecha_cita=date(2026, 7, 15),
            hora_cita=time(9, 0),
            motivo_consulta='Consulta de prueba',
            cubierto_por_poliza=cubierto,
            estado=estado,
        )

    def test_calcular_costo_cubierto_por_poliza(self):
        cita = self._crear_cita(paciente=self.paciente_afiliado, cubierto=True)
        costo, med, admin = cita.calcular_costo()
        self.assertEqual(costo, Decimal('0.00'))
        self.assertEqual(med, Decimal('0.00'))
        self.assertEqual(admin, Decimal('0.00'))

    def test_calcular_costo_particular_con_tarifa(self):
        cita = self._crear_cita(paciente=self.paciente_comunidad, cubierto=False)
        costo, med, admin = cita.calcular_costo()
        self.assertEqual(costo, Decimal('30.00'))
        self.assertEqual(med, Decimal('15.00'))
        self.assertEqual(admin, Decimal('15.00'))

    def test_calcular_costo_afiliado_sin_cobertura(self):
        cita = self._crear_cita(paciente=self.paciente_afiliado, cubierto=False)
        costo, med, admin = cita.calcular_costo()
        self.assertEqual(costo, Decimal('30.00'))

    def test_calcular_costo_sin_tarifa_retorna_cero(self):
        TarifaEspecialidad.objects.all().delete()
        cita = self._crear_cita(paciente=self.paciente_comunidad, cubierto=False)
        costo, med, admin = cita.calcular_costo()
        self.assertEqual(costo, Decimal('0.00'))

    def test_atender_cita_guarda_costo(self):
        user = self._login(grupo='Medico')
        cita = self._crear_cita(paciente=self.paciente_comunidad, especialista=user, estado='En Espera')
        url = reverse('atender_cita', args=[cita.id])
        response = self.client.post(url)
        self.assertRedirects(response, reverse('citas_recibidas_medico'))
        cita.refresh_from_db()
        self.assertEqual(cita.estado, 'Atendido')
        self.assertEqual(cita.costo_consulta, Decimal('30.00'))
        self.assertEqual(cita.monto_medico, Decimal('15.00'))
        self.assertEqual(cita.monto_admin, Decimal('15.00'))

    def test_reporte_admin_muestra_totales(self):
        self._login(grupo='Administracion')
        cita = self._crear_cita(paciente=self.paciente_comunidad, especialista=self.medico, estado='Atendido')
        cita.costo_consulta = Decimal('30.00')
        cita.monto_medico = Decimal('15.00')
        cita.monto_admin = Decimal('15.00')
        cita.save()
        url = reverse('reporte_admin')
        response = self.client.get(url)
        self.assertContains(response, 'Total Ingresos')
        self.assertContains(response, '30')

    def test_calcular_costo_personalizado(self):
        self.tarifa.porcentaje_medico = Decimal('60.00')
        self.tarifa.save()
        cita = self._crear_cita(paciente=self.paciente_comunidad, cubierto=False)
        costo, med, admin = cita.calcular_costo()
        self.assertEqual(costo, Decimal('30.00'))
        self.assertEqual(med, Decimal('18.00'))
        self.assertEqual(admin, Decimal('12.00'))

    def test_calcular_costo_admin_cien_porciento(self):
        self.tarifa.porcentaje_medico = Decimal('0.00')
        self.tarifa.save()
        cita = self._crear_cita(paciente=self.paciente_comunidad, cubierto=False)
        costo, med, admin = cita.calcular_costo()
        self.assertEqual(costo, Decimal('30.00'))
        self.assertEqual(med, Decimal('0.00'))
        self.assertEqual(admin, Decimal('30.00'))

    def test_ingresos_especialistas_view(self):
        self._login(grupo='Administracion')
        cita = self._crear_cita(paciente=self.paciente_comunidad, especialista=self.medico, estado='Atendido')
        cita.costo_consulta = Decimal('30.00')
        cita.monto_medico = Decimal('15.00')
        cita.monto_admin = Decimal('15.00')
        cita.save()
        url = reverse('ingresos_especialistas')
        response = self.client.get(url)
        self.assertContains(response, 'dr_medico')
        self.assertContains(response, '30')


class AfiliadoCodigoTest(BaseTest):
    def test_codigo_auto_generado(self):
        p = self._crear_paciente(cedula='99999999')
        self.assertEqual(p.codigo_afiliado, 'IPP-99999999')

    def test_codigo_no_sobrescribe_existente(self):
        p = self._crear_paciente(cedula='88888888')
        codigo_original = p.codigo_afiliado
        p.nombre = 'Otro'
        p.save()
        self.assertEqual(p.codigo_afiliado, codigo_original)


class HistoriaClinicaPrintTest(BaseTest):
    def test_historia_clinica_print_200(self):
        p = self._crear_paciente()
        self._login(grupo='Medico')
        response = self.client.get(reverse('historia_clinica_print', args=[p.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Historia Clínica')
        self.assertContains(response, p.nombre)


class HistoriaClinicaExportarTest(BaseTest):
    def _crear_datos(self):
        p = self._crear_paciente(cedula='12345678')
        medico = self._crear_usuario('dr_hist', 'Abc123!@', 'Medico')
        cita = SolicitudSecretaria.objects.create(
            paciente=p, especialista=medico,
            fecha_cita=date(2026, 7, 20), hora_cita=time(10, 0),
            estado='Atendido', costo_consulta=Decimal('30.00'),
            motivo_consulta='Control general',
        )
        return p, cita

    def test_descarga_documento_en_excel(self):
        p, cita = self._crear_datos()
        self._login(grupo='Medico')

        response = self.client.get(reverse('historia_clinica_exportar', args=[p.id]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response['Content-Type'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertIn('.xlsx', response['Content-Disposition'])

        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(response.content))
        self.assertEqual(wb.sheetnames, ['Datos del Paciente', 'Consultas', 'Recetas', 'Laboratorio'])

        ws_datos = wb['Datos del Paciente']
        valores = [str(c.value) for row in ws_datos.iter_rows() for c in row if c.value]
        self.assertIn(f"{p.nombre} {p.apellido}", valores)
        self.assertIn(p.cedula, valores)

        ws_consultas = wb['Consultas']
        self.assertEqual(ws_consultas['A2'].value, '20/07/2026')
        self.assertEqual(ws_consultas['E2'].value, 'Atendido')

    def test_documento_en_sin_consultas(self):
        p = self._crear_paciente()
        self._login(grupo='Medico')

        response = self.client.get(reverse('historia_clinica_exportar', args=[p.id]))

        self.assertEqual(response.status_code, 200)
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(response.content))
        self.assertEqual(wb['Consultas']['A2'].value, 'Sin consultas registradas.')

    def test_exportar_exige_permisos(self):
        p = self._crear_paciente()
        self._login()  # sin rol
        response = self.client.get(reverse('historia_clinica_exportar', args=[p.id]))
        self.assertRedirects(response, reverse('home'))

    def test_exportar_sin_login_redirige(self):
        p = self._crear_paciente()
        response = self.client.get(reverse('historia_clinica_exportar', args=[p.id]))
        self.assertEqual(response.status_code, 302)

    def test_exportar_registra_la_bitacora(self):
        p, _ = self._crear_datos()
        self._login(grupo='Especialista')

        self.client.get(reverse('historia_clinica_exportar', args=[p.id]))

        self.assertTrue(
            LogActividad.objects.filter(
                accion__icontains='Extrajo el documento de historia clínica'
            ).exists()
        )

    def test_boton_extraer_documento_en_el_historial(self):
        p = self._crear_paciente(cedula='12345678')
        medico = self._login(grupo='Medico')
        SolicitudSecretaria.objects.create(
            paciente=p, especialista=medico,
            fecha_cita=date(2026, 7, 20), hora_cita=time(10, 0), estado='Atendido',
        )

        respuesta = self.client.get(reverse('consulta_historial_medico'))

        self.assertContains(respuesta, 'Extraer Documento')
        self.assertContains(respuesta, reverse('historia_clinica_exportar', args=[p.id]))

    def test_boton_extraer_documento_en_historial_especialista(self):
        p = self._crear_paciente()
        especialista = self._crear_usuario('esp_hist', 'Abc123!@', 'Especialista')
        SolicitudSecretaria.objects.create(
            paciente=p, especialista=especialista,
            fecha_cita=date(2026, 7, 21), hora_cita=time(9, 0), estado='Atendido',
        )
        self.client.force_login(especialista)
        respuesta = self.client.get(reverse('consulta_historial_especialista'))
        self.assertContains(respuesta, 'Extraer Documento')


class FacturaTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente(status_afiliado='Comunidad')
        self.medico = self._crear_usuario('dr_fact', 'Abc123!@', 'Medico')
        self.tarifa = TarifaEspecialidad.objects.create(
            especialidad='Medicina General', costo_consulta=Decimal('30.00'), activo=True
        )
        self.cita = SolicitudSecretaria.objects.create(
            paciente=self.paciente, especialista=self.medico,
            fecha_cita=date(2026, 7, 20), hora_cita=time(10, 0),
            estado='Atendido', costo_consulta=Decimal('30.00'),
            monto_medico=Decimal('15.00'), monto_admin=Decimal('15.00'),
        )

    def test_factura_lista_admin(self):
        self._login(grupo='Administracion')
        response = self.client.get(reverse('facturas_lista'))
        self.assertEqual(response.status_code, 200)

    def test_factura_generar_y_detalle(self):
        self._login(grupo='Administracion')
        response = self.client.post(reverse('factura_generar', args=[self.cita.id]), {
            'descripcion': 'Consulta general'
        })
        factura = Factura.objects.get(cita=self.cita)
        self.assertRedirects(response, reverse('factura_detalle', args=[factura.id]))
        self.assertEqual(factura.subtotal, Decimal('30.00'))
        self.assertEqual(factura.iva, Decimal('0.00'))
        self.assertEqual(factura.total, Decimal('30.00'))
        self.assertEqual(factura.paciente_nombre, 'Juan Perez')
        response = self.client.get(reverse('factura_detalle', args=[factura.id]))
        self.assertContains(response, factura.numero_factura)
        self.assertContains(response, '30')

    def test_factura_duplicada_rechazada(self):
        Factura.objects.create(
            cita=self.cita, paciente_nombre='Test',
            paciente_cedula='11111111', subtotal=Decimal('0'),
            total=Decimal('0'),
        )
        self._login(grupo='Administracion')
        response = self.client.get(reverse('factura_generar', args=[self.cita.id]))
        self.assertRedirects(response, reverse('factura_detalle', args=[self.cita.factura.id]))


class ImportarPacientesTest(BaseTest):
    def test_importar_view_denegado_sin_admin(self):
        self._login(grupo='Secretaria')
        response = self.client.get(reverse('importar_pacientes_excel'))
        self.assertRedirects(response, reverse('home'))

    def test_importar_view_get_admin(self):
        self._login(grupo='Administracion')
        response = self.client.get(reverse('importar_pacientes_excel'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Importar Pacientes')


class EditarPacienteTest(BaseTest):
    def test_editar_paciente_get(self):
        self._login(grupo='Secretaria')
        p = self._crear_paciente()
        response = self.client.get(reverse('editar_paciente', args=[p.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, p.nombre)

    def test_editar_paciente_incluye_campos_requeridos(self):
        """El formulario de edición debe enviar todos los campos obligatorios del form."""
        self._login(grupo='Secretaria')
        p = self._crear_paciente()
        response = self.client.get(reverse('editar_paciente', args=[p.id]))
        self.assertContains(response, 'name="status_afiliado"')
        self.assertContains(response, 'name="categoria_afiliado"')
        self.assertContains(response, 'name="codigo_telefono"')
        self.assertContains(response, 'name="numero_telefono"')
        self.assertContains(response, 'name="codigo_cedula"')
        self.assertContains(response, 'name="numero_cedula"')

    def test_editar_paciente_post(self):
        self._login(grupo='Secretaria')
        p = self._crear_paciente()
        response = self.client.post(reverse('editar_paciente', args=[p.id]), {
            'nombre': 'Pedro', 'apellido': 'Gomez',
            'codigo_cedula': 'V', 'numero_cedula': p.cedula,
            'codigo_telefono': '0412', 'numero_telefono': '1234567',
            'fecha_nacimiento': '1990-05-15',
            'status_afiliado': 'Afiliado', 'categoria_afiliado': 'Jubilado',
        })
        p.refresh_from_db()
        self.assertEqual(p.nombre, 'Pedro')
        self.assertEqual(p.apellido, 'Gomez')
        self.assertEqual(p.cedula, '12345678')

    def test_eliminar_paciente(self):
        self._login(grupo='Secretaria')
        p = self._crear_paciente()
        response = self.client.post(reverse('eliminar_paciente', args=[p.id]))
        p.refresh_from_db()
        self.assertFalse(p.activo)
        self.assertRedirects(response, reverse('registrar_paciente'))


class RecetaTest(BaseTest):
    def test_receta_crear(self):
        user = self._login(grupo='Medico')
        p = self._crear_paciente()
        cita = SolicitudSecretaria.objects.create(paciente=p, especialista=user, fecha_cita=date.today(), hora_cita=time(10,0), estado='Atendido')
        med = Medicamento.objects.create(nombre='Paracetamol', precio=10, cantidad_stock=100)
        response = self.client.post(reverse('receta_crear', args=[cita.id]), {
            'medicamento': med.id, 'cantidad': 1, 'dosis': '1 cada 8h', 'duracion': '7 días',
        })
        self.assertEqual(cita.recetas.count(), 1)
        receta = cita.recetas.first()
        self.assertEqual(receta.medicamento, med)
        self.assertEqual(receta.dosis, '1 cada 8h')

    def test_receta_crear_descuenta_stock(self):
        user = self._login(grupo='Medico')
        p = self._crear_paciente()
        cita = SolicitudSecretaria.objects.create(paciente=p, especialista=user, fecha_cita=date.today(), hora_cita=time(10, 0), estado='Atendido')
        med = Medicamento.objects.create(nombre='Paracetamol', precio=10, cantidad_stock=100)
        self.client.post(reverse('receta_crear', args=[cita.id]), {
            'medicamento': med.id, 'cantidad': 3, 'dosis': '1', 'duracion': '7 días',
        })
        med.refresh_from_db()
        self.assertEqual(med.cantidad_stock, 97)

    def test_receta_sin_stock_rechazada(self):
        user = self._login(grupo='Medico')
        p = self._crear_paciente()
        cita = SolicitudSecretaria.objects.create(paciente=p, especialista=user, fecha_cita=date.today(), hora_cita=time(10, 0), estado='Atendido')
        med = Medicamento.objects.create(nombre='Amox', precio=10, cantidad_stock=0)
        response = self.client.post(reverse('receta_crear', args=[cita.id]), {
            'medicamento': med.id, 'cantidad': 1, 'dosis': '1', 'duracion': '7 días',
        })
        self.assertEqual(cita.recetas.count(), 0)
        med.refresh_from_db()
        self.assertEqual(med.cantidad_stock, 0)

    def test_receta_stock_insuficiente_rechazada(self):
        user = self._login(grupo='Medico')
        p = self._crear_paciente()
        cita = SolicitudSecretaria.objects.create(paciente=p, especialista=user, fecha_cita=date.today(), hora_cita=time(10, 0), estado='Atendido')
        med = Medicamento.objects.create(nombre='Ibu', precio=10, cantidad_stock=2)
        response = self.client.post(reverse('receta_crear', args=[cita.id]), {
            'medicamento': med.id, 'cantidad': 10, 'dosis': '1', 'duracion': '7 días',
        })
        self.assertEqual(cita.recetas.count(), 0)
        med.refresh_from_db()
        self.assertEqual(med.cantidad_stock, 2)

    def test_receta_crear_denegado(self):
        user = self._login(grupo='Secretaria')
        p = self._crear_paciente()
        cita = SolicitudSecretaria.objects.create(paciente=p, especialista=user, fecha_cita=date.today(), hora_cita=time(10,0), estado='Atendido')
        response = self.client.get(reverse('receta_crear', args=[cita.id]))
        self.assertRedirects(response, reverse('home'))


class FacturaPagoTest(BaseTest):
    def test_marcar_pagada_get(self):
        self._login(grupo='Administracion')
        p = self._crear_paciente()
        cita = SolicitudSecretaria.objects.create(paciente=p, fecha_cita=date.today(), hora_cita=time(10,0), estado='Atendido')
        factura = Factura.objects.create(cita=cita, subtotal=100, total=100, paciente_nombre='Test')
        response = self.client.get(reverse('marcar_factura_pagada', args=[factura.id]))
        self.assertEqual(response.status_code, 200)

    def test_marcar_pagada_post(self):
        self._login(grupo='Administracion')
        p = self._crear_paciente()
        cita = SolicitudSecretaria.objects.create(paciente=p, fecha_cita=date.today(), hora_cita=time(10,0), estado='Atendido')
        factura = Factura.objects.create(cita=cita, subtotal=100, total=100, paciente_nombre='Test')
        response = self.client.post(reverse('marcar_factura_pagada', args=[factura.id]), {'metodo_pago': 'Efectivo'})
        factura.refresh_from_db()
        self.assertTrue(factura.pagada)
        self.assertEqual(factura.metodo_pago, 'Efectivo')
        self.assertIsNotNone(factura.fecha_pago)

    def test_reporte_caja(self):
        self._login(grupo='Administracion')
        response = self.client.get(reverse('reporte_caja'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Reporte de Caja')

    def test_recibo_factura(self):
        self._login(grupo='Administracion')
        p = self._crear_paciente()
        cita = SolicitudSecretaria.objects.create(paciente=p, fecha_cita=date.today(), hora_cita=time(10,0), estado='Atendido')
        factura = Factura.objects.create(cita=cita, subtotal=100, total=100, paciente_nombre='Test', pagada=True, metodo_pago='Efectivo', fecha_pago=now())
        response = self.client.get(reverse('recibo_factura', args=[factura.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'RECIBO')


class FormValidacionesTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.paciente = self._crear_paciente()
        self.plan = PlanSalud.objects.create(nombre='Plan', costo_mensual=Decimal('50.00'))

    def test_porcentaje_medico_mayor_100(self):
        form = TarifaEspecialidadForm(data={
            'especialidad': 'Cardio', 'costo_consulta': '50',
            'porcentaje_medico': '150', 'descripcion': ''
        })
        self.assertFalse(form.is_valid())
        self.assertIn('porcentaje', str(form.errors))

    def test_porcentaje_medico_negativo(self):
        form = TarifaEspecialidadForm(data={
            'especialidad': 'Cardio', 'costo_consulta': '50',
            'porcentaje_medico': '-10', 'descripcion': ''
        })
        self.assertFalse(form.is_valid())

    def test_costo_consulta_negativo(self):
        form = TarifaEspecialidadForm(data={
            'especialidad': 'Cardio', 'costo_consulta': '-5',
            'porcentaje_medico': '50', 'descripcion': ''
        })
        self.assertFalse(form.is_valid())

    def test_gasto_monto_negativo(self):
        poliza = Poliza.objects.create(
            paciente=self.paciente, plan=self.plan,
            fecha_inicio=date(2026, 1, 1), saldo_restante=Decimal('100.00')
        )
        form = GastoPacienteForm(data={
            'concepto': 'X', 'monto': '-10', 'fecha': '2026-06-01'
        })
        self.assertFalse(form.is_valid())
        self.assertIn('monto', str(form.errors))

    def test_receta_cantidad_cero(self):
        form = RecetaForm(data={
            'medicamento': '', 'cantidad': '0', 'dosis': '', 'duracion': '', 'indicaciones': ''
        })
        self.assertFalse(form.is_valid())
        self.assertIn('cantidad', str(form.errors))

    def test_familiar_cedula_con_letras(self):
        form = FamiliarForm(data={
            'nombre': 'Ana', 'apellido': 'Paz', 'cedula': '12A34',
            'parentesco': 'Hijo(a)', 'fecha_nacimiento': '2010-01-01'
        })
        self.assertFalse(form.is_valid())
        self.assertIn('cedula', str(form.errors))

    def test_plan_costo_mensual_negativo(self):
        form = PlanSaludForm(data={
            'nombre': 'Plan', 'descripcion': '', 'costo_mensual': '-5',
            'cobertura': '', 'consultas_maximas_anuales': '10'
        })
        self.assertFalse(form.is_valid())
        self.assertIn('costo_mensual', str(form.errors))


# ===================== AUDITORÍA DE INPUTS (FASE 2/3/4) =====================

class ValidacionServidorTest(BaseTest):
    DATOS_REGISTRO = {
        'name': 'Maria', 'last_name': 'Gomez', 'username': 'maria.gomez',
        'email': 'maria@example.com', 'password': 'Abc123!@#$%xyz78',
        'password2': 'Abc123!@#$%xyz78', 'rol': 'Secretaria',
    }

    def test_registro_form_acepta_datos_validos(self):
        form = RegistroUsuarioForm(data=self.DATOS_REGISTRO)
        self.assertTrue(form.is_valid(), form.errors)

    def test_registro_form_rechaza_rol_inventado(self):
        datos = dict(self.DATOS_REGISTRO, rol='SuperUsuario')
        form = RegistroUsuarioForm(data=datos)
        self.assertFalse(form.is_valid())
        self.assertIn('rol', form.errors)

    def test_registro_form_rechaza_contrasenas_distintas(self):
        datos = dict(self.DATOS_REGISTRO, password2='OtraClave!@#$%xyz78')
        form = RegistroUsuarioForm(data=datos)
        self.assertFalse(form.is_valid())
        self.assertIn('password2', form.errors)

    def test_registro_form_rechaza_nombre_con_numeros(self):
        datos = dict(self.DATOS_REGISTRO, name='Maria123')
        form = RegistroUsuarioForm(data=datos)
        self.assertFalse(form.is_valid())
        self.assertIn('name', form.errors)

    def test_pago_rechaza_metodo_fuera_de_choices(self):
        self.assertFalse(MarcarPagoForm({'metodo_pago': 'Criptomonedas'}).is_valid())
        self.assertTrue(MarcarPagoForm({'metodo_pago': 'Efectivo'}).is_valid())

    def test_factura_descripcion_con_longitud_limitada(self):
        form = FacturaGenerarForm({'descripcion': 'x' * 501})
        self.assertFalse(form.is_valid())

    def test_examen_con_costo_negativo(self):
        form = ExamenLaboratorioForm({'nombre': 'Hemograma', 'descripcion': '', 'costo': '-5'})
        self.assertFalse(form.is_valid())
        self.assertIn('costo', form.errors)

    def test_tasa_negativa_rechazada(self):
        form = TasaCambioForm({'tasa': '-1'})
        self.assertFalse(form.is_valid())

    def test_familiar_cedula_demasiado_corta(self):
        form = FamiliarForm({
            'nombre': 'Ana', 'apellido': 'Paz', 'cedula': '123',
            'parentesco': 'Hijo(a)', 'fecha_nacimiento': '2010-01-01',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('cedula', form.errors)

    def test_paciente_compone_telefono_de_campos_separados(self):
        form = PacienteForm(data={
            'nombre': 'Ana', 'apellido': 'Paz', 'telefono': '',
            'direccion': '', 'fecha_nacimiento': '1990-01-01',
            'status_afiliado': 'Comunidad', 'categoria_afiliado': 'Docente',
            'codigo_cedula': 'V', 'numero_cedula': '1234567',
            'codigo_telefono': '0412', 'numero_telefono': '1234567',
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['telefono'], '04121234567')
        paciente = form.save()
        self.assertEqual(paciente.telefono, '04121234567')

    def test_procesar_laboratorio_exige_resultado(self):
        form = ProcesarLaboratorioForm(data={'resultado': '', 'costo': '10', 'bioanalista': 'Ana'})
        self.assertFalse(form.is_valid())
        self.assertIn('resultado', form.errors)


class SaneamientoArchivosTest(TestCase):
    def test_exportacion_neoformula(self):
        self.assertEqual(sanitizar_valor_exportacion('=SUM(A1:A2)'), "'=SUM(A1:A2)")
        self.assertEqual(sanitizar_valor_exportacion('+cmd'), "'+cmd")
        self.assertEqual(sanitizar_valor_exportacion('Juan'), 'Juan')
        self.assertEqual(sanitizar_valor_exportacion(123), 123)

    def test_extension_y_tamano_excel(self):
        pequeno = SimpleUploadedFile('datos.xlsx', b'abc')
        self.assertIsNone(validar_archivo_excel(pequeno))
        malo = SimpleUploadedFile('datos.exe', b'abc')
        self.assertIsNotNone(validar_archivo_excel(malo))
        grande = SimpleUploadedFile('datos.xlsx', b'x' * (5 * 1024 * 1024 + 1))
        self.assertIsNotNone(validar_archivo_excel(grande))

    def test_monto_no_negativo(self):
        self.assertEqual(monto_no_negativo('10.50'), Decimal('10.50'))
        with self.assertRaises(ValueError):
            monto_no_negativo('-5')
        with self.assertRaises(ValueError):
            monto_no_negativo('abc')


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class PasswordResetCorreoTest(BaseTest):
    """Envío, diseño y registro de errores del restablecimiento de contraseña."""

    def setUp(self):
        super().setUp()
        mail.outbox = []
        self.usuario = User.objects.create_user(
            username='ana',
            email='ana@ejemplo.com',
            password='Abc123!@#$%xyz78',
        )

    def test_sesion_permite_leer_el_correo_de_reset(self):
        self.assertGreaterEqual(settings.SESSION_COOKIE_AGE, 900)

    def test_reset_envia_codigo_desbloqueo(self):
        respuesta = self.client.post(
            reverse('password_reset'), {'email': 'ana@ejemplo.com'}
        )

        # Ahora redirige a la verificación de código en lugar de done
        self.assertRedirects(respuesta, reverse('desbloqueo_verificar'))
        self.assertEqual(len(mail.outbox), 1)

        mensaje = mail.outbox[0]
        self.assertIn('Código de desbloqueo', mensaje.subject)
        self.assertEqual(len(mensaje.alternatives), 1)
        html = mensaje.alternatives[0][0]
        self.assertIn('Código de desbloqueo', html)
        self.assertIn('background-color:#2b7a62', html)
        # El código debe tener 8 caracteres alfanuméricos
        import re
        codigo_en_html = re.search(r'[A-Z0-9]{8}', html)
        self.assertIsNotNone(codigo_en_html)

    @patch('pacientes.views.logger')
    def test_email_invalido_no_envia_correo(self, mock_logger):
        """Con un correo que no existe, muestra error y no envía mail."""
        respuesta = self.client.post(
            reverse('password_reset'), {'email': 'inexistente@ejemplo.com'}
        )
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'Si el correo está registrado, enviamos un código de desbloqueo')
        self.assertEqual(len(mail.outbox), 0)
        mock_logger.exception.assert_not_called()


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
@override_settings(ALLOW_SELF_UNLOCK=True)
class DesbloqueoPorCodigoTest(BaseTest):
    """Código alfanumérico por correo: desbloquea o bloquea tras 3 fallos."""

    def setUp(self):
        super().setUp()
        mail.outbox = []
        self.usuario = User.objects.create_user(
            username='ana',
            email='ana@ejemplo.com',
            password='Abc123!@#$%xyz78',
        )
        AccessAttempt.objects.create(
            username='ana',
            ip_address='127.0.0.1',
            user_agent='test',
            http_accept='text/html',
            path_info='/',
            failures_since_start=3,
        )

    def _pedir_codigo(self):
        respuesta = self.client.post(
            reverse('desbloqueo_solicitar'), {'identifier': 'ana'}
        )
        self.assertRedirects(respuesta, reverse('desbloqueo_verificar'))
        # La sesión guarda solo el HMAC; el código en claro está en el correo.
        import re
        encontrado = re.search(
            r'es:\s*([A-Z2-9]{8})', mail.outbox[0].body
        )
        self.assertIsNotNone(encontrado)
        return encontrado.group(1)

    def test_solicitud_envia_codigo_alfanumerico_con_diseno(self):
        codigo = self._pedir_codigo()

        self.assertEqual(len(codigo), 8)
        self.assertRegex(codigo, r'^[A-Z2-9]{8}$')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Código de desbloqueo', mail.outbox[0].subject)
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn(codigo, html)
        self.assertIn('Código de desbloqueo', html)
        self.assertIn('background-color:#2b7a62', html)

    def test_pagina_muestra_requisitos_en_vivo(self):
        self._pedir_codigo()

        respuesta = self.client.get(reverse('desbloqueo_verificar'))

        self.assertContains(respuesta, 'Al menos 16 caracteres')
        self.assertContains(respuesta, 'actualizarRequisitos()')

    def test_codigo_correcto_desbloquea_la_cuenta(self):
        codigo = self._pedir_codigo()

        respuesta = self.client.post(
            reverse('desbloqueo_verificar'), {'codigo': codigo.lower()}
        )

        self.assertRedirects(respuesta, reverse('login'))
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.is_active)
        self.assertEqual(
            AccessAttempt.objects.filter(username='ana').first().failures_since_start,
            0,
        )
        self.assertNotIn('desbloqueo_codigo', self.client.session)

    def test_codigo_correcto_cambia_password_si_se_escribe_una_nueva(self):
        codigo = self._pedir_codigo()

        respuesta = self.client.post(
            reverse('desbloqueo_verificar'),
            {
                'codigo': codigo.lower(),
                'nueva_password1': 'NuevaClave!@#$%abcd2026',
                'nueva_password2': 'NuevaClave!@#$%abcd2026',
            },
        )

        self.assertRedirects(respuesta, reverse('login'))
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.is_active)
        self.assertTrue(self.usuario.check_password('NuevaClave!@#$%abcd2026'))

    def test_tres_codigos_incorrectos_no_desactivan_la_cuenta(self):
        codigo = self._pedir_codigo()
        incorrecto = 'ZZZZZZZZ' if codigo != 'ZZZZZZZZ' else 'YYYYYYYY'

        for intento in range(2):
            respuesta = self.client.post(
                reverse('desbloqueo_verificar'), {'codigo': incorrecto}
            )
            self.assertEqual(respuesta.status_code, 200)
            self.assertContains(respuesta, f'Te quedan {2 - intento} intentos')

        respuesta = self.client.post(
            reverse('desbloqueo_verificar'),
            {'codigo': incorrecto},
            follow=True,
        )

        self.usuario.refresh_from_db()
        # Ya no se permite que un atacante desactive la cuenta de la víctima.
        self.assertTrue(self.usuario.is_active)
        self.assertIn('desbloqueo_bloqueado_hasta', self.client.session)
        self.assertContains(respuesta, 'Tu cuenta sigue activa')
        self.assertNotIn('desbloqueo_codigo', self.client.session)

    def test_admin_puede_recuperar_la_cuenta_bloqueada(self):
        codigo = self._pedir_codigo()
        incorrecto = 'ZZZZZZZZ' if codigo != 'ZZZZZZZZ' else 'YYYYYYYY'
        for _ in range(3):
            self.client.post(reverse('desbloqueo_verificar'), {'codigo': incorrecto})

        # La cuenta se desactiva manualmente (por ejemplo, desde el panel de
        # bloqueos); el código erróneo ya no la desactiva por sí solo.
        self.usuario.is_active = False
        self.usuario.save(update_fields=['is_active'])
        self.usuario.refresh_from_db()
        self.assertFalse(self.usuario.is_active)

        administrador = self._crear_usuario(username='adminrec', grupo='Administracion')
        self.client.force_login(administrador)
        respuesta = self.client.post(
            reverse('gestion_bloqueos'), {'username': 'ana'}, follow=True
        )

        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.is_active)
        self.assertContains(respuesta, 'desbloqueada y reactivada')


class HardeningTest(BaseTest):
    def test_secretaria_no_puede_gestionar_usuarios(self):
        self._login(grupo='Secretaria')
        response = self.client.get(reverse('menu_admin'))
        self.assertRedirects(response, reverse('home'))

    def test_admin_puede_gestionar_usuarios(self):
        self._login(grupo='Administracion')
        self.assertEqual(self.client.get(reverse('menu_admin')).status_code, 200)

    def test_axes_cooloff_es_finito(self):
        self.assertEqual(settings.AXES_COOLOFF_TIME, timedelta(minutes=15))

    def test_referrer_policy_presente(self):
        response = self.client.get(reverse('login'))
        self.assertEqual(
            response['Referrer-Policy'], 'strict-origin-when-cross-origin'
        )

    def test_csv_export_sanea_formulas(self):
        self._login(grupo='Administracion')
        self._crear_paciente(nombre='=SUM(1+1)')
        response = self.client.get(reverse('exportar_pacientes_csv'))
        self.assertIn(b"'=SUM(1+1)", response.content)

class HTTPEmailBackendTest(TestCase):
    """El envio por HTTPS evita los puertos SMTP bloqueados por la red."""

    @override_settings(
        EMAIL_API_PROVIDER='brevo',
        EMAIL_API_KEY='clave-de-prueba',
        EMAIL_API_TIMEOUT=5,
        DEFAULT_FROM_EMAIL='IPP - IUTAG <no-reply@ejemplo.com>',
    )
    @patch('pacientes.email_backends.urllib.request.urlopen')
    def test_brevo_envia_por_https(self, mock_urlopen):
        import json
        from django.core.mail import EmailMultiAlternatives
        from pacientes.email_backends import HTTPEmailBackend

        respuesta = mock_urlopen.return_value.__enter__.return_value
        respuesta.status = 201
        respuesta.read.return_value = b'{"messageId": "123"}'

        mensaje = EmailMultiAlternatives(
            'Codigo de desbloqueo',
            'Tu codigo es IPP-ABCD-EFGH',
            'IPP - IUTAG <no-reply@ejemplo.com>',
            ['destino@ejemplo.com'],
        )
        mensaje.attach_alternative('<p>Tu codigo es IPP-ABCD-EFGH</p>', 'text/html')

        enviados = HTTPEmailBackend().send_messages([mensaje])

        self.assertEqual(enviados, 1)
        peticion = mock_urlopen.call_args[0][0]
        self.assertEqual(peticion.full_url, 'https://api.brevo.com/v3/smtp/email')
        self.assertEqual(peticion.get_header('Api-key'), 'clave-de-prueba')
        payload = json.loads(peticion.data.decode('utf-8'))
        self.assertEqual(payload['subject'], 'Codigo de desbloqueo')
        self.assertEqual(payload['to'], [{'email': 'destino@ejemplo.com'}])
        self.assertEqual(payload['sender']['email'], 'no-reply@ejemplo.com')
        self.assertEqual(payload['htmlContent'], '<p>Tu codigo es IPP-ABCD-EFGH</p>')
        self.assertIn('IPP-ABCD-EFGH', payload['textContent'])

    @override_settings(EMAIL_API_PROVIDER='brevo', EMAIL_API_KEY='')
    def test_sin_clave_api_falla_con_mensaje_claro(self):
        from django.core.mail import EmailMessage
        from pacientes.email_backends import HTTPEmailBackend

        mensaje = EmailMessage('Asunto', 'Texto', to=['destino@ejemplo.com'])
        with self.assertRaisesMessage(ValueError, 'EMAIL_API_KEY no está configurada'):
            HTTPEmailBackend().send_messages([mensaje])

class GmailWebAppBackendTest(TestCase):
    """Gmail por HTTPS mediante un Web App de Google Apps Script."""

    @override_settings(
        GMAIL_WEBAPP_URL='https://script.google.com/macros/s/abc/exec',
        GMAIL_WEBAPP_TOKEN='token-de-prueba',
        GMAIL_WEBAPP_TIMEOUT=5,
        DEFAULT_FROM_EMAIL='IPP - IUTAG <coello@ejemplo.com>',
    )
    @patch('pacientes.email_backends.urllib.request.urlopen')
    def test_envia_por_webapp_de_gmail(self, mock_urlopen):
        import json
        from django.core.mail import EmailMultiAlternatives
        from pacientes.email_backends import GmailWebAppBackend

        respuesta = mock_urlopen.return_value.__enter__.return_value
        respuesta.read.return_value = b'{"ok": true}'

        mensaje = EmailMultiAlternatives(
            'Codigo de desbloqueo',
            'Tu codigo es IPP-ABCD-EFGH',
            'IPP - IUTAG <coello@ejemplo.com>',
            ['destino@ejemplo.com'],
        )
        mensaje.attach_alternative('<p>Tu codigo es IPP-ABCD-EFGH</p>', 'text/html')

        enviados = GmailWebAppBackend().send_messages([mensaje])

        self.assertEqual(enviados, 1)
        peticion = mock_urlopen.call_args[0][0]
        self.assertEqual(
            peticion.full_url, 'https://script.google.com/macros/s/abc/exec'
        )
        payload = json.loads(peticion.data.decode('utf-8'))
        self.assertEqual(payload['token'], 'token-de-prueba')
        self.assertEqual(payload['to'], ['destino@ejemplo.com'])
        self.assertEqual(payload['subject'], 'Codigo de desbloqueo')
        self.assertEqual(payload['html'], '<p>Tu codigo es IPP-ABCD-EFGH</p>')
        self.assertEqual(payload['fromName'], 'IPP - IUTAG')

    @override_settings(GMAIL_WEBAPP_URL='', GMAIL_WEBAPP_TOKEN='')
    def test_sin_configuracion_falla_con_mensaje_claro(self):
        from django.core.mail import EmailMessage
        from pacientes.email_backends import GmailWebAppBackend

        mensaje = EmailMessage('Asunto', 'Texto', to=['destino@ejemplo.com'])
        with self.assertRaisesMessage(ValueError, 'GMAIL_WEBAPP_URL'):
            GmailWebAppBackend().send_messages([mensaje])

    @override_settings(
        GMAIL_WEBAPP_URL='https://script.google.com/macros/s/abc/exec',
        GMAIL_WEBAPP_TOKEN='token-de-prueba',
    )
    @patch('pacientes.email_backends.urllib.request.urlopen')
    def test_respuesta_no_ok_lanza_error(self, mock_urlopen):
        from django.core.mail import EmailMessage
        from pacientes.email_backends import GmailWebAppBackend

        respuesta = mock_urlopen.return_value.__enter__.return_value
        respuesta.read.return_value = b'{"ok": false, "error": "No autorizado"}'
        mensaje = EmailMessage('Asunto', 'Texto', to=['destino@ejemplo.com'])

        with self.assertRaisesMessage(RuntimeError, 'No autorizado'):
            GmailWebAppBackend().send_messages([mensaje])


@override_settings(ALLOW_SELF_UNLOCK=True)
class DesbloqueoPorPreguntasTest(BaseTest):
    """El desbloqueo usa los ids de RespuestaSeguridad guardados en sesión."""

    def setUp(self):
        super().setUp()
        self.usuario = User.objects.create_user(
            username='ana',
            email='ana@ejemplo.com',
            password='Abc123!@#$%xyz78',
        )
        self.usuario.is_active = False
        self.usuario.save(update_fields=['is_active'])
        for pregunta in PreguntaSeguridad.objects.filter(activa=True)[:2]:
            RespuestaSeguridad.crear_o_actualizar(
                self.usuario, pregunta, 'mi respuesta'
            )

    def _pedir_preguntas(self):
        respuesta = self.client.post(
            reverse('desbloqueo_preguntas_solicitar'), {'identifier': 'ana'}
        )
        self.assertRedirects(respuesta, reverse('desbloqueo_preguntas_verificar'))
        return self.client.session['desbloqueo_preguntas_ids']

    def test_pagina_muestra_requisitos_en_vivo(self):
        self._pedir_preguntas()

        respuesta = self.client.get(reverse('desbloqueo_preguntas_verificar'))

        self.assertContains(respuesta, 'Al menos 16 caracteres')
        self.assertContains(respuesta, 'actualizarRequisitos()')

    def test_respuestas_correctas_desbloquean_la_cuenta(self):
        ids = self._pedir_preguntas()
        datos = {f'respuesta[{pid}]': 'mi respuesta' for pid in ids}

        respuesta = self.client.post(
            reverse('desbloqueo_preguntas_verificar'), datos
        )

        self.assertRedirects(respuesta, reverse('login'))
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.is_active)
        self.assertTrue(self.usuario.check_password('Abc123!@#$%xyz78'))

    def test_desbloqueo_cambia_password_si_se_escribe_una_nueva(self):
        ids = self._pedir_preguntas()
        datos = {f'respuesta[{pid}]': 'mi respuesta' for pid in ids}
        datos.update({
            'nueva_password1': 'NuevaClave!@#$%abcd2026',
            'nueva_password2': 'NuevaClave!@#$%abcd2026',
        })

        respuesta = self.client.post(
            reverse('desbloqueo_preguntas_verificar'), datos
        )

        self.assertRedirects(respuesta, reverse('login'))
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.is_active)
        self.assertTrue(self.usuario.check_password('NuevaClave!@#$%abcd2026'))

    def test_desbloqueo_no_cambia_password_si_se_deja_vacia(self):
        ids = self._pedir_preguntas()
        datos = {f'respuesta[{pid}]': 'mi respuesta' for pid in ids}
        datos.update({'nueva_password1': '', 'nueva_password2': ''})

        respuesta = self.client.post(
            reverse('desbloqueo_preguntas_verificar'), datos
        )

        self.assertRedirects(respuesta, reverse('login'))
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.check_password('Abc123!@#$%xyz78'))

    def test_password_debil_no_desbloquea_la_cuenta(self):
        ids = self._pedir_preguntas()
        datos = {f'respuesta[{pid}]': 'mi respuesta' for pid in ids}
        datos.update({'nueva_password1': 'corta', 'nueva_password2': 'corta'})

        respuesta = self.client.post(
            reverse('desbloqueo_preguntas_verificar'), datos
        )

        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'al menos 16 caracteres')
        self.usuario.refresh_from_db()
        self.assertFalse(self.usuario.is_active)
        self.assertTrue(self.usuario.check_password('Abc123!@#$%xyz78'))

    def test_respuesta_incorrecta_muestra_intentos_restantes(self):
        ids = self._pedir_preguntas()
        datos = {f'respuesta[{pid}]': 'incorrecta' for pid in ids}

        respuesta = self.client.post(
            reverse('desbloqueo_preguntas_verificar'), datos
        )

        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'Respuestas incorrectas. Te quedan 2 intentos.')
        self.usuario.refresh_from_db()
        self.assertFalse(self.usuario.is_active)
