# MODELOS IMPORTADOS EN VISTAS
import hashlib
import hmac
from django.contrib.auth import get_user_model
from decimal import Decimal
from django.http import HttpResponse, Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.db import transaction, IntegrityError
from django.db.models import Q, Sum, Count, F
from django.db.models.functions import Greatest
from django.core.paginator import Paginator
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group, User
from django.contrib import messages
from django.views.decorators.http import require_POST, require_http_methods
from django.conf import settings
from django.core.cache import cache
from .models import Paciente, SolicitudSecretaria, SolicitudLaboratorio, ExamenLaboratorio, PlanSalud, Poliza, GastoPaciente, Familiar, TarifaEspecialidad, Medicamento, Receta, Notificacion, LogActividad, Factura, PerfilUsuario, TasaCambio, PreguntaSeguridad, RespuestaSeguridad
from .forms import PacienteForm, LoginForm, PerfilForm, SolicitudSecretariaForm, SolicitudSecretariaRefinarForm, SolicitudLaboratorioForm, ProcesarLaboratorioForm, TarifaEspecialidadForm, MedicamentoForm, RecetaForm, PlanSaludForm, PolizaForm, GastoPacienteForm, FamiliarForm, TasaCambioForm, RegistroUsuarioForm, GestionBloqueosForm, ExamenLaboratorioForm, FacturaGenerarForm, MarcarPagoForm, PasswordResetFormConError, RespuestasSeguridadForm, AdminPreguntasSeguridadForm, ConfirmarPasswordAdminForm, Verificar2FAForm
from .seguridad import (
    fila_csv_segura, proteger_exportacion_excel, validar_archivo_excel,
    iterar_filas_excel, monto_no_negativo, MAX_EXCEL_ROWS,
)
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.sessions.models import Session
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.http import url_has_allowed_host_and_scheme
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from axes.models import AccessAttempt
from django.core.exceptions import ValidationError
from django.utils.timezone import now, localdate
from django.contrib.auth.views import LoginView, PasswordResetView
from django.views.decorators.cache import never_cache
from django.contrib.auth.decorators import login_required
from datetime import datetime, timedelta
import csv
import logging
import re
import secrets
import random

logger = logging.getLogger(__name__)


def _codigo_hmac(valor, salt):
    """Deriva un HMAC del codigo usando SECRET_KEY; nunca guardamos el codigo en claro."""
    return hmac.new(
        settings.SECRET_KEY.encode('utf-8'),
        f'{salt}:{valor}'.encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()


def _guardar_codigo_sesion(request, clave, codigo, salt):
    request.session[clave] = _codigo_hmac(codigo, salt)


def _codigo_sesion_valido(request, clave, codigo, salt):
    guardado = request.session.get(clave, '')
    if not guardado or not codigo:
        return False
    return secrets.compare_digest(guardado, _codigo_hmac(codigo, salt))


def _clave_cache_segura(prefix, identificador):
    """Clave de cache sin exponer usuarios/correos en texto plano."""
    resumen = hashlib.sha256(str(identificador).encode('utf-8')).hexdigest()[:32]
    return f'{prefix}:{resumen}'


def _mensaje_demasiados_intentos(request):
    messages.error(
        request,
        'Demasiados códigos incorrectos. Espera unos minutos antes de continuar.',
    )


def _id_post_seguro(request, campo):
    """Un id de un POST debe ser numérico: evita ValueError (500) con entradas arbitrarias."""
    valor = request.POST.get(campo, '')
    if not str(valor).isdigit():
        raise Http404('Identificador no válido.')
    return int(valor)


# CATEGORIA DE ROLES (GRUPO)
@login_required
def cambiar_rol_administrador(request):
    usuario = request.user
    # VERIFICAMOS SI EL USUARIO PERTENECE A LA CATEGORIA ADMINISTRACION
    if usuario.groups.filter(name='Administracion').exists() or usuario.is_superuser:
        # OBTENEMOS LOS ROLES DISPONIBLES PARA EL USUARIO

        roles_disponibles = Group.objects.filter(name__in=['Secretaria', 'Medico', 'Odontologo', 'Especialista', 'Laboratorio', 'Poliza'])
        if request.method == 'POST':
            rol_seleccionado = request.POST.get('rol')
            if rol_seleccionado in [rol.name for rol in roles_disponibles]:
                # ROLES PERMITIDOS
                roles_admin_permitidos = ['Administracion', 'Superusuario']
                roles_disponibles = Group.objects.filter(name__in=['Secretaria', 'Medico', 'Odontologo', 'Especialista', 'Laboratorio', 'Poliza'])
                if request.user.groups.filter(name__in=roles_admin_permitidos).exists() or request.user.is_superuser:
                    # ELIMINAMOS AL USUARIO DE TODOS LOS ROLES ANTERIORES
                    usuario.groups.clear()
                    # ASIGNAMOS EL NUEVO ROL
                    nuevo_rol = Group.objects.get(name=rol_seleccionado)
                    usuario.groups.add(nuevo_rol)
                    messages.success(request, f'Rol cambiado a {rol_seleccionado}.')
                    return redirect('home')

                # ELIMINAMOS AL USUARIO DE TODOS LOS ROLES ANTERIORES
                usuario.groups.clear()
                # ASIGNAMOS EL NUEVO ROL
                nuevo_rol = Group.objects.get(name=rol_seleccionado)
                usuario.groups.add(nuevo_rol)
                messages.success(request, f'Rol cambiado a {rol_seleccionado}.')
                return redirect('home')
            else:
                messages.error(request, 'Rol seleccionado no válido.')
        return render(request, 'ipp1/admin/cambiar_rol.html', {'roles': roles_disponibles})
    else:
        messages.error(request, 'No tienes permisos para cambiar de rol.')
        return redirect('home')
    # FINAL DEL CODIGO DE CATEGORIA DE ROLES (GRUPOS)

# PACIENTES RECIENTES (SECRETARIA)
@login_required
def pacientes_recientes(request):
    es_poliza = request.user.groups.filter(name__in=['Poliza', 'Póliza']).exists()
    if not (request.user.is_superuser or request.user.groups.filter(name='Secretaria').exists() or es_poliza):
        messages.error(request, "Acceso denegado.")
        return redirect('home')
    q = request.GET.get('q', '').strip()
    pacientes_lista = Paciente.objects.filter(activo=True).order_by('-fecha_registro')
    if q:
        pacientes_lista = pacientes_lista.filter(
            Q(nombre__icontains=q) | Q(apellido__icontains=q) |
            Q(cedula__icontains=q) | Q(codigo_afiliado__icontains=q)
        )
    paginator = Paginator(pacientes_lista, 10)
    pacientes = paginator.get_page(request.GET.get('page', 1))
    return render(request, 'ipp1/secretaria/pacientes_recientes.html', {
        'pacientes': pacientes,
        'q': q,
        'es_poliza': es_poliza,
    })


# SOLICITUD DE CITA
@login_required
def crear_solicitud_view(request):
    es_secretaria = request.user.is_superuser or request.user.groups.filter(name='Secretaria').exists()
    es_medico = request.user.is_superuser or request.user.groups.filter(name='Medico').exists()
    if not (es_secretaria or es_medico):
        messages.error(request, "Acceso denegado.")
        return redirect('home')
    if request.method == 'POST':
        form = SolicitudSecretariaForm(request.POST, user=request.user)
        if form.is_valid():
            cita = form.save(commit=False)
            cita.creada_por = request.user
            _vincular_poliza(cita)
            cita.save()
            form.save_m2m()
            if cita.especialista:
                _crear_notificacion(
                    cita.especialista,
                    f"Nueva cita asignada: {cita.paciente} el {cita.fecha_cita} a las {cita.hora_cita}",
                    reverse('calendario_citas')
                )
            _registrar_log(request, f'Creó solicitud de cita para {cita.paciente}', 'SolicitudSecretaria', cita.id)
            poliza = cita.poliza
            if poliza and poliza.plan and poliza.consultas_restantes() == 0:
                messages.warning(request, f'El paciente {cita.paciente} ha agotado las consultas de su póliza. Esta cita se registró como no cubierta.')
            else:
                messages.success(request, 'Solicitud de cita creada exitosamente.')
            return redirect('crear_solicitud')
    else:
        form = SolicitudSecretariaForm(user=request.user)

    # Historial de meses en que el paciente ha tenido citas
    from collections import defaultdict
    meses_visita = defaultdict(int)
    citas_historial = SolicitudSecretaria.objects.filter(estado='Atendido').select_related('paciente').order_by('-fecha_cita')
    for c in citas_historial:
        meses_visita[c.paciente.id] += 1

    ctx = {
        'form': form,
        'meses_visita': dict(meses_visita),
        'es_medico_creando': es_medico and not es_secretaria,
    }
    return render(request, 'ipp1/secretaria/crear_solicitud.html', ctx)

# CITA DESDE PANEL MÉDICO (vista propia, no reutiliza flujo de Secretaría)

@login_required
def crear_cita_medico(request):
    """Permite al Médico crear su propia cita directamente como especialista."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Medico').exists()):
        messages.error(request, "Acceso denegado.")
        return redirect('home')
    if request.method == 'POST':
        form = SolicitudSecretariaForm(request.POST, user=request.user)
        if form.is_valid():
            cita = form.save(commit=False)
            cita.creada_por = request.user
            cita.especialista = request.user  # El médico es el especialista de su propia cita
            _vincular_poliza(cita)
            cita.save()
            form.save_m2m()
            _registrar_log(request, f'Creó cita propia para {cita.paciente}', 'SolicitudSecretaria', cita.id)
            poliza = cita.poliza
            if poliza and poliza.plan and poliza.consultas_restantes() == 0:
                messages.warning(request, f'El paciente {cita.paciente} ha agotado las consultas de su póliza. Esta cita se registró como no cubierta.')
            else:
                messages.success(request, 'Cita creada exitosamente.')
            return redirect('medico_panel')
    else:
        form = SolicitudSecretariaForm(user=request.user)

    ctx = {
        'form': form,
        'navbar_brand': 'Sistema IPP - Médico',
        'title': 'Crear Cita - Médico',
    }
    return render(request, 'ipp1/medico/crear_cita_medico.html', ctx)

# SESION ABIERTA
class CustomLoginView(LoginView):
    """Vista de inicio de sesión personalizada para manejar errores y redirecciones."""
    template_name = 'ipp1/compartidos/login.html'
    authentication_form = LoginForm

    def form_invalid(self, form):
        """Maneja el caso de formulario inválido mostrando mensajes de error."""
        messages.error(self.request, 'Usuario o contraseña incorrectos.')
        return super().form_invalid(form)

    def get_success_url(self):
        """Redirige al usuario a la URL deseada después del inicio de sesión."""
        next_url = self.request.POST.get('next') or self.request.GET.get('next') or ''
        if not _is_safe_redirect_url(next_url, allowed_hosts={self.request.get_host()}):
            next_url = reverse('home')
        return next_url


class PasswordResetViewConLog(PasswordResetView):
    """Restablecimiento que registra el error SMTP y avisa al usuario.

    El ``PasswordResetForm`` de Django 6 captura el error de SMTP y solo lo
    escribe en el log: el usuario ve "correo enviado" aunque haya fallado.
    Usamos ``PasswordResetFormConError`` para que la excepción llegue hasta
    aquí, se registre con contexto SMTP (nunca la contraseña) y se vuelva al
    formulario con un mensaje entendible.
    """

    form_class = PasswordResetFormConError

    def form_valid(self, form):
        """Genera y envía un código de desbloqueo al correo en lugar de
        el clásico enlace de restablecimiento de Django.

        1. Se obtiene el usuario con ese correo.
        2. Se crea un código alfanumérico de 8 caracteres.
        3. Se guardan los datos en la sesión (con expiración de 10 min
           y contador de intentos a 0).
        4. Se envía el correo con la plantilla ``desbloqueo_codigo.html``.
        5. Se avisa al usuario y se redirige a la verificación del código.
        """
        correo = (form.cleaned_data.get('email') or '').strip()

        # Tras 3 codigos incorrectos se aplica una pausa corta; el objetivo es
        # frenar ataques por fuerza bruta sin desactivar la cuenta de la victima.
        bloqueo_raw = self.request.session.get('desbloqueo_bloqueado_hasta', '')
        if bloqueo_raw:
            bloqueo = parse_datetime(bloqueo_raw)
            if bloqueo and timezone.now() < bloqueo:
                messages.error(
                    self.request,
                    'Demasiados códigos incorrectos. Espera unos minutos antes de solicitar uno nuevo.',
                )
                return self.form_invalid(form)
            self.request.session.pop('desbloqueo_bloqueado_hasta', None)

        usuario = User.objects.filter(email__iexact=correo).first()
        if not usuario:
            # No revelar si el correo existe en el sistema.
            messages.error(
                self.request,
                'Si el correo está registrado, enviamos un código de desbloqueo.',
            )
            return self.form_invalid(form)

        # La pausa tambien vive en cache: cambiar de navegador no la evita.
        clave_bloqueo = _clave_cache_segura(
            'ipp_desbloqueo_bloqueo', usuario.username.lower()
        )
        if cache.get(clave_bloqueo):
            _mensaje_demasiados_intentos(self.request)
            return self.form_invalid(form)

        limite_axes = getattr(settings, 'AXES_FAILURE_LIMIT', 3)
        bloqueado_axes = AccessAttempt.objects.filter(
            username=usuario.username,
            failures_since_start__gte=limite_axes,
        ).exists()
        if not getattr(settings, 'ALLOW_SELF_UNLOCK', False) and (not usuario.is_active or bloqueado_axes):
            messages.error(
                self.request,
                'Tu cuenta está bloqueada o inactiva. Contacta al administrador para desbloquearla.'
            )
            return self.form_invalid(form)

        # Código y sesión
        codigo = _generar_codigo_desbloqueo()
        ahora = timezone.now()
        _guardar_codigo_sesion(self.request, 'desbloqueo_codigo', codigo, 'desbloqueo')
        self.request.session['desbloqueo_usuario'] = usuario.username
        self.request.session['desbloqueo_correo'] = usuario.email
        self.request.session['desbloqueo_expira'] = (
            ahora + timedelta(minutes=DESBLOQUEO_VIGENCIA_MINUTOS)
        ).isoformat(timespec='seconds')
        self.request.session['desbloqueo_ultimo_envio'] = ahora.isoformat(timespec='seconds')
        self.request.session['desbloqueo_intentos'] = 0
        self.request.session['desbloqueo_origen'] = 'password_reset'

        # Enviar correo
        try:
            _enviar_codigo_desbloqueo(usuario.email, usuario.username, codigo)
        except Exception:
            logger.exception(
                'No se pudo enviar el código de desbloqueo a %s '
                '(host=%s, usuario=%s)',
                usuario.username,
                getattr(settings, 'EMAIL_HOST', ''),
                getattr(settings, 'EMAIL_HOST_USER', ''),
            )
            messages.error(
                self.request,
                'No pudimos enviar el correo. Inténtalo nuevamente en unos minutos.'
            )
            return self.form_invalid(form)

        messages.success(
            self.request,
            'Se envió un código de 8 caracteres a tu correo registrado.'
        )
        return redirect('desbloqueo_verificar')


# ── DESBLOQUEO CON CÓDIGO POR CORREO ──────────────────────────────────────
DESBLOQUEO_VIGENCIA_MINUTOS = 10
DESBLOQUEO_MAX_INTENTOS = 3
DESBLOQUEO_REENVIO_SEGUNDOS = 60
DESBLOQUEO_BLOQUEO_MINUTOS = 15
CLAVES_SESION_DESBLOQUEO = (
    'desbloqueo_codigo',
    'desbloqueo_usuario',
    'desbloqueo_correo',
    'desbloqueo_expira',
    'desbloqueo_ultimo_envio',
    'desbloqueo_intentos',
    'desbloqueo_origen',
    'desbloqueo_bloqueado_hasta',
)


def _limpiar_sesion_desbloqueo(request):
    for clave in CLAVES_SESION_DESBLOQUEO:
        request.session.pop(clave, None)


def _generar_codigo_desbloqueo():
    """8 caracteres alfanuméricos, sin 0/O/1/I para evitar confusiones."""
    alfabeto = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    return ''.join(secrets.choice(alfabeto) for _ in range(8))


def _formato_codigo(codigo):
    """Devuelve el código con formato IPP-XXXX-XXXX para mostrar en el correo."""
    return f'IPP-{codigo[:4]}-{codigo[4:]}'


def _enviar_codigo_desbloqueo(correo, username, codigo):
    formato = _formato_codigo(codigo)
    contexto = {
        'codigo': codigo,
        'formato_codigo': formato,
        'usuario': username,
        'vigencia_minutos': DESBLOQUEO_VIGENCIA_MINUTOS,
    }
    texto = (
        f'Tu código de desbloqueo del Sistema IPP-IUTAG es: {codigo}\n\n'
        f'Vence en {DESBLOQUEO_VIGENCIA_MINUTOS} minutos.\n'
        f'Usuario: {username}\n\n'
        'Si no solicitaste este código, ignora este correo.'
    )
    html = render_to_string('ipp1/contrasena/desbloqueo_codigo.html', contexto)
    mensaje = EmailMultiAlternatives(
        'Código de desbloqueo - Sistema IPP-IUTAG',
        texto,
        settings.DEFAULT_FROM_EMAIL,
        [correo],
    )
    mensaje.attach_alternative(html, 'text/html')
    mensaje.send()


def desbloqueo_solicitar(request):
    """Paso 1: identificar la cuenta y enviar el código por correo."""
    if not getattr(settings, 'ALLOW_SELF_UNLOCK', False):
        return render(request, 'ipp1/errores/403.html', status=403)
    contexto = {'identifier': ''}

    if request.method == 'POST':
        identifier = request.POST.get('identifier', '').strip()
        contexto['identifier'] = identifier

        usuario = User.objects.filter(
            Q(username__iexact=identifier) | Q(email__iexact=identifier)
        ).first() if identifier else None

        if not usuario or not usuario.is_active or not usuario.email:
            messages.error(
                request,
                'Si la cuenta existe y tiene un correo registrado, enviamos un código. '
                'Si está bloqueada, contacta con un administrador para recuperarla.',
            )
            return render(request, 'ipp1/contrasena/desbloqueo_solicitar.html', contexto)

        ultimo = parse_datetime(request.session.get('desbloqueo_ultimo_envio', '') or '')
        if (
            ultimo
            and (timezone.now() - ultimo).total_seconds() < DESBLOQUEO_REENVIO_SEGUNDOS
            and request.session.get('desbloqueo_usuario') == usuario.username
        ):
            messages.info(request, 'Ya enviamos un código. Espera un minuto antes de pedir otro.')
            return redirect('desbloqueo_verificar')

        codigo = _generar_codigo_desbloqueo()
        try:
            _enviar_codigo_desbloqueo(usuario.email, usuario.username, codigo)
        except Exception:
            logger.exception(
                'No se pudo enviar el código de desbloqueo a %s '
                '(backend=%s, host=%s, usuario=%s)',
                usuario.username,
                getattr(settings, 'EMAIL_BACKEND', ''),
                getattr(settings, 'EMAIL_HOST', ''),
                getattr(settings, 'EMAIL_HOST_USER', ''),
            )
            messages.error(request, 'No pudimos enviar el correo. Inténtalo nuevamente en unos minutos.')
            return render(request, 'ipp1/contrasena/desbloqueo_solicitar.html', contexto)

        ahora = timezone.now()
        _guardar_codigo_sesion(request, 'desbloqueo_codigo', codigo, 'desbloqueo')
        request.session['desbloqueo_usuario'] = usuario.username
        request.session['desbloqueo_correo'] = usuario.email
        request.session['desbloqueo_expira'] = (
            ahora + timedelta(minutes=DESBLOQUEO_VIGENCIA_MINUTOS)
        ).isoformat(timespec='seconds')
        request.session['desbloqueo_ultimo_envio'] = ahora.isoformat(timespec='seconds')
        request.session['desbloqueo_intentos'] = 0
        messages.success(request, 'Enviamos un código de 8 caracteres a tu correo registrado.')
        return redirect('desbloqueo_verificar')

    return render(request, 'ipp1/contrasena/desbloqueo_solicitar.html', contexto)


def _cambiar_password_opcional_al_desbloquear(request, username, obligatoria=False):
    """Cambia la clave al verificar el código.

    Si ``obligatoria`` es False (desbloqueo), dejar los campos vacíos conserva
    la clave anterior. Si ``obligatoria`` es True (recuperación de clave),
    exige ingresar y confirmar una nueva contraseña.
    """
    nueva = request.POST.get('nueva_password1', '')
    confirmar = request.POST.get('nueva_password2', '')
    if not nueva.strip() and not confirmar.strip():
        if obligatoria:
            return None, 'Debes ingresar y confirmar una nueva contraseña.'
        return '', None

    if nueva != confirmar:
        return None, 'Las contraseñas nuevas no coinciden.'

    usuario = User.objects.filter(username=username).first()
    if not usuario:
        return None, 'No se encontró la cuenta para cambiar la contraseña.'

    try:
        validate_password(nueva, user=usuario)
    except ValidationError as exc:
        return None, ' '.join(exc.messages)

    usuario.set_password(nueva)
    usuario.save(update_fields=['password'])
    return ' Contraseña actualizada.', None


def desbloqueo_verificar(request):
    """Paso 2: validar el código; correcto desbloquea, 3 fallos bloquean."""
    permitido = (
        getattr(settings, 'ALLOW_SELF_UNLOCK', False)
        or request.session.get('desbloqueo_origen') == 'password_reset'
    )
    if not permitido:
        return render(request, 'ipp1/errores/403.html', status=403)
    es_recuperacion = request.session.get('desbloqueo_origen') == 'password_reset'
    if not request.session.get('desbloqueo_codigo'):
        messages.error(request, 'Solicita un código primero.')
        return redirect('password_reset' if es_recuperacion else 'desbloqueo_solicitar')

    username = request.session.get('desbloqueo_usuario', '')
    correo = request.session.get('desbloqueo_correo', '')
    expira = parse_datetime(request.session.get('desbloqueo_expira', '') or '')
    contexto = {
        'usuario': username,
        'correo': correo,
        'es_recuperacion': es_recuperacion,
        'intentos_restantes': DESBLOQUEO_MAX_INTENTOS
        - request.session.get('desbloqueo_intentos', 0),
    }

    if not expira or timezone.now() >= expira:
        _limpiar_sesion_desbloqueo(request)
        messages.error(request, 'El código venció. Solicita uno nuevo.')
        return redirect('password_reset' if es_recuperacion else 'desbloqueo_solicitar')

    if request.method == 'POST':
        codigo = re.sub(r'[^A-Za-z0-9]', '', request.POST.get('codigo', '')).upper()
        # Normalizar: quitar prefijo IPP- y guiones si el usuario los incluyó
        if codigo.startswith('IPP'):
            codigo = codigo[3:]
        codigo = re.sub(r'-', '', codigo)
        # Garantizar solo los primeros 8 caracteres alfanuméricos
        codigo = codigo[:8]

        if _codigo_sesion_valido(request, 'desbloqueo_codigo', codigo, 'desbloqueo'):
            sufijo, error = _cambiar_password_opcional_al_desbloquear(
                request, username, obligatoria=es_recuperacion
            )
            if error:
                messages.error(request, error)
                return render(request, 'ipp1/contrasena/desbloqueo_verificar.html', contexto)
            AccessAttempt.objects.filter(username=username).update(failures_since_start=0)
            _limpiar_sesion_desbloqueo(request)
            if es_recuperacion:
                messages.success(
                    request,
                    'Contraseña actualizada. Ya puedes iniciar sesión.',
                )
            else:
                messages.success(
                    request,
                    'Cuenta desbloqueada. Ya puedes iniciar sesión.' + sufijo,
                )
            return redirect('login')

        intentos = request.session.get('desbloqueo_intentos', 0) + 1
        request.session['desbloqueo_intentos'] = intentos
        contexto['intentos_restantes'] = max(0, DESBLOQUEO_MAX_INTENTOS - intentos)

        if intentos >= DESBLOQUEO_MAX_INTENTOS:
            # ANTES: se desactivaba la cuenta del usuario (ataque de denegacion
            # de servicio). Ahora solo se pausan nuevas solicitudes desde esta
            # sesion y la cuenta permanece activa.
            usuario = User.objects.filter(username=username).first()
            LogActividad.objects.create(
                usuario=usuario,
                accion='Recuperación con código fallida (3 intentos)',
                modelo='User',
                objeto_id=usuario.id if usuario else None,
                ip_address=_obtener_ip_cliente(request),
            )
            _limpiar_sesion_desbloqueo(request)
            request.session['desbloqueo_bloqueado_hasta'] = (
                timezone.now() + timedelta(minutes=DESBLOQUEO_BLOQUEO_MINUTOS)
            ).isoformat(timespec='seconds')
            cache.set(
                _clave_cache_segura('ipp_desbloqueo_bloqueo', username.lower()),
                True,
                DESBLOQUEO_BLOQUEO_MINUTOS * 60,
            )
            messages.error(
                request,
                'Demasiados códigos incorrectos. Tu cuenta sigue activa; '
                'espera unos minutos e inicia una nueva recuperación.',
            )
            return redirect('login')

        restantes = contexto['intentos_restantes']
        messages.error(request, f'Código incorrecto. Te quedan {restantes} intentos.')
        return render(request, 'ipp1/contrasena/desbloqueo_verificar.html', contexto)

    return render(request, 'ipp1/contrasena/desbloqueo_verificar.html', contexto)


# ── DESBLOQUEO POR PREGUNTAS DE SEGURIDAD ──────────────────────────────────────

DESBLOQUEO_PREGUNTAS_LIMITE = 3
DESBLOQUEO_PREGUNTAS_VENTANA_SEGUNDOS = 15 * 60
CLAVES_SESION_PREGUNTAS = (
    'desbloqueo_preguntas_ids',
    'desbloqueo_preguntas_respuestas',
    'desbloqueo_preguntas_intentos',
    'desbloqueo_preguntas_ultimo_intento',
)


def _limpiar_sesion_preguntas(request):
    for clave in CLAVES_SESION_PREGUNTAS:
        request.session.pop(clave, None)


def _obtener_o_registrar_intentos_preguntas(request, username):
    """Cuenta intentos por IP + usuario en ventana de 15 min (igual que código)."""
    ip = request.META.get('REMOTE_ADDR', 'desconocida')
    clave = f'desbloqueo-preguntas:{ip}:{username}'
    ahora = timezone.now()
    # cache.get puede traer valores de una versión anterior: solo aceptar datetimes.
    intentos = [
        t for t in (cache.get(clave, []) or [])
        if isinstance(t, datetime)
        and (ahora - t).total_seconds() < DESBLOQUEO_PREGUNTAS_VENTANA_SEGUNDOS
    ]
    intentos.append(ahora)
    cache.set(clave, intentos, DESBLOQUEO_PREGUNTAS_VENTANA_SEGUNDOS)
    return len(intentos)


def _buscar_usuario_desbloqueo(identifier):
    """Busca un usuario por username o email. Devuelve None si no existe."""
    if not identifier:
        return None
    return User.objects.filter(
        Q(username__iexact=identifier) | Q(email__iexact=identifier)
    ).first()


@never_cache
def desbloqueo_preguntas_solicitar(request):
    """Paso 1: identificar la cuenta y cargar 2 preguntas de seguridad."""
    if not getattr(settings, 'ALLOW_SELF_UNLOCK', False):
        return render(request, 'ipp1/errores/403.html', status=403)
    contexto = {'identifier': ''}

    if request.method == 'POST':
        identifier = request.POST.get('identifier', '').strip()
        contexto['identifier'] = identifier

        user = _buscar_usuario_desbloqueo(identifier)
        if not user:
            messages.error(request, 'Si la cuenta existe, tiene preguntas de seguridad configuradas.')
            return render(request, 'ipp1/contrasena/desbloqueo_preguntas_solicitar.html', contexto)

        # Verificar que el usuario tenga al menos 2 respuestas activas
        preguntas_list = list(
            RespuestaSeguridad.objects.filter(
                usuario=user, pregunta__activa=True
            ).select_related('pregunta')
        )
        if len(preguntas_list) < 2:
            messages.error(request, 'Esta cuenta no tiene preguntas de seguridad configuradas. Contacta al administrador.')
            return render(request, 'ipp1/contrasena/desbloqueo_preguntas_solicitar.html', contexto)

        # Elegir 2 preguntas al azar
        seleccionadas = random.sample(preguntas_list, 2)

        # Guardar los datos en sesión (evita manipulación del formulario)
        request.session['desbloqueo_usuario'] = user.username
        request.session['desbloqueo_preguntas_ids'] = [p.pk for p in seleccionadas]
        request.session['desbloqueo_preguntas_respuestas'] = [
            {"id": p.pk, "pregunta": p.pregunta.texto} for p in seleccionadas
        ]
        request.session['desbloqueo_preguntas_intentos'] = 0
        return redirect('desbloqueo_preguntas_verificar')

    # GET con ?identifier= (opcional): precarga el campo
    contexto['identifier'] = request.GET.get('identifier', '')
    return render(request, 'ipp1/contrasena/desbloqueo_preguntas_solicitar.html', contexto)


@never_cache
def desbloqueo_preguntas_verificar(request):
    """Paso 2: validar las 2 respuestas a las preguntas de seguridad."""
    if not getattr(settings, 'ALLOW_SELF_UNLOCK', False):
        return render(request, 'ipp1/errores/403.html', status=403)
    username = request.session.get('desbloqueo_usuario', '')
    ids_preguntas = request.session.get('desbloqueo_preguntas_ids', [])
    respuestas_guardadas = request.session.get('desbloqueo_preguntas_respuestas', [])

    if not username or not ids_preguntas:
        messages.error(request, 'Solicita primero el desbloqueo por preguntas.')
        return redirect('desbloqueo_preguntas_solicitar')

    # Los ids de la sesión son de RespuestaSeguridad (ver solicitar), no de
    # PreguntaSeguridad. Buscar por pregunta_id hacía que nunca se encontraran.
    validar = {
        obj.pk: obj
        for obj in RespuestaSeguridad.objects.filter(
            usuario__username=username, pk__in=ids_preguntas
        )
    }

    contexto = {
        'preguntas': respuestas_guardadas,
        'usuario': username,
        'intentos_restantes': DESBLOQUEO_PREGUNTAS_LIMITE
        - request.session.get('desbloqueo_preguntas_intentos', 0),
    }

    if request.method == 'POST':
        # El formulario envía los campos con nombre "respuesta[<id>]"
        respuestas_usuario = [
            request.POST.get(f'respuesta[{pid}]', '') for pid in ids_preguntas
        ]
        if any(not r.strip() for r in respuestas_usuario):
            messages.error(request, 'Debe responder todas las preguntas.')
            return render(request, 'ipp1/contrasena/desbloqueo_preguntas_verificar.html', contexto)

        valido = all(
            validar.get(int(pid)) is not None
            and validar[int(pid)].verificar_respuesta(respuesta_texto)
            if validar.get(int(pid)) is not None
            else False
            for pid, respuesta_texto in zip(ids_preguntas, respuestas_usuario)
        )

        if valido:
            sufijo, error = _cambiar_password_opcional_al_desbloquear(request, username)
            if error:
                messages.error(request, error)
                return render(request, 'ipp1/contrasena/desbloqueo_preguntas_verificar.html', contexto)
            AccessAttempt.objects.filter(username=username).update(failures_since_start=0)
            usuario = User.objects.filter(username=username).first()
            if usuario:
                usuario.is_active = True
                usuario.save(update_fields=['is_active'])
                LogActividad.objects.create(
                    usuario=usuario,
                    accion='Desbloqueo por preguntas de seguridad',
                    detalle=f'Cuenta {username} desbloqueada mediante preguntas de seguridad',
                )
            else:
                messages.warning(request, 'Usuario no encontrado en la base de datos.')
            _limpiar_sesion_preguntas(request)
            request.session.pop('desbloqueo_usuario', None)
            messages.success(
                request,
                'Cuenta desbloqueada. Ya puedes iniciar sesión.' + sufijo,
            )
            return redirect('login')

        # Registrar intento (en caché, por IP+usuario, y en sesión)
        _obtener_o_registrar_intentos_preguntas(request, username)
        intentos_actuales = request.session.get('desbloqueo_preguntas_intentos', 0) + 1
        request.session['desbloqueo_preguntas_intentos'] = intentos_actuales
        contexto['intentos_restantes'] = max(0, DESBLOQUEO_PREGUNTAS_LIMITE - intentos_actuales)

        if intentos_actuales >= DESBLOQUEO_PREGUNTAS_LIMITE:
            usuario = User.objects.filter(username=username).first()
            if usuario:
                usuario.is_active = False
                usuario.save(update_fields=['is_active'])
            AccessAttempt.objects.filter(username=username).update(
                failures_since_start=getattr(settings, 'AXES_FAILURE_LIMIT', 3)
            )
            _limpiar_sesion_preguntas(request)
            request.session.pop('desbloqueo_usuario', None)
            messages.error(
                request,
                'Cuenta bloqueada tras 3 intentos fallidos. '
                'Contacta con un administrador para recuperarla.',
            )
            return redirect('login')

        messages.error(request, f'Respuestas incorrectas. Te quedan {contexto["intentos_restantes"]} intentos.')
        return render(request, 'ipp1/contrasena/desbloqueo_preguntas_verificar.html', contexto)

    return render(request, 'ipp1/contrasena/desbloqueo_preguntas_verificar.html', contexto)


TFA_REENVIO_SEGUNDOS = 60


def _limpiar_sesion_2fa(request):
    for clave in (
        '2fa_user_id', '2fa_codigo', '2fa_expira', '2fa_intentos', '2fa_next',
        '2fa_ultimo_envio',
    ):
        request.session.pop(clave, None)


def _enviar_codigo_2fa(correo, username, codigo):
    """Envía el código OTP de 6 dígitos para el segundo factor de inicio de sesión."""
    asunto = 'Código de verificación (2FA) - Sistema IPP-IUTAG'
    cuerpo_texto = (
        f'Hola {username},\n\n'
        f'Tu código de verificación en dos pasos para iniciar sesión es: {codigo}\n'
        f'Vence en 5 minutos.\n\n'
        f'Si no intentaste iniciar sesión, cambia tu contraseña de inmediato.'
    )
    cuerpo_html = (
        f'<div style="font-family:Arial,sans-serif;max-width:480px;margin:auto;padding:20px;'
        f'border:1px solid #e0e0e0;border-radius:10px;">'
        f'<h3 style="color:#0d6efd;margin-top:0;">Verificación en dos pasos (2FA)</h3>'
        f'<p>Hola <strong>{username}</strong>,</p>'
        f'<p>Ingresa este código de un solo uso para completar tu inicio de sesión:</p>'
        f'<div style="font-size:28px;font-weight:bold;letter-spacing:6px;text-align:center;'
        f'background:#f1f5f9;padding:14px;border-radius:8px;color:#0f172a;margin:16px 0;">{codigo}</div>'
        f'<p style="color:#64748b;font-size:13px;">Este código vence en 5 minutos. '
        f'Si no solicitaste acceso, cambia tu contraseña.</p></div>'
    )
    mensaje = EmailMultiAlternatives(asunto, cuerpo_texto, settings.DEFAULT_FROM_EMAIL, [correo])
    mensaje.attach_alternative(cuerpo_html, 'text/html')
    mensaje.send()


TRUSTED_2FA_COOKIE = 'ipp_2fa_device'
TRUSTED_2FA_MAX_AGE = 30 * 24 * 60 * 60  # 30 días


def _valor_dispositivo_2fa(usuario):
    """Huella estable por usuario y contraseña actual para cookies de confianza."""
    resumen_pw = hashlib.sha256((usuario.password or '').encode('utf-8')).hexdigest()[:12]
    return f'{usuario.id}:{resumen_pw}'


def _dispositivo_2fa_confiable(request, usuario):
    """Devuelve True si el navegador posee una cookie firmada válida para este usuario."""
    try:
        valor = request.get_signed_cookie(
            TRUSTED_2FA_COOKIE,
            salt=f'2fa-device-{usuario.id}',
            max_age=TRUSTED_2FA_MAX_AGE,
        )
    except Exception:
        return False
    return secrets.compare_digest(valor, _valor_dispositivo_2fa(usuario))


def verificar_2fa_login(request):
    """Segunda capa de autenticación: valida el código OTP enviado al correo."""
    if request.user.is_authenticated:
        return redirect('home')

    user_id = request.session.get('2fa_user_id')
    codigo_guardado = request.session.get('2fa_codigo')
    expira_raw = request.session.get('2fa_expira')

    if not (user_id and codigo_guardado and expira_raw):
        messages.warning(request, 'No hay una verificación 2FA pendiente. Inicia sesión nuevamente.')
        return redirect('login')

    usuario = User.objects.filter(pk=user_id, is_active=True).first()
    if not usuario:
        _limpiar_sesion_2fa(request)
        messages.error(request, 'Usuario no válido o inactivo.')
        return redirect('login')

    expira = parse_datetime(expira_raw)
    if not expira or timezone.now() > expira:
        _limpiar_sesion_2fa(request)
        messages.error(request, 'El código de verificación expiró. Inicia sesión nuevamente.')
        return redirect('login')

    if request.method == 'POST' and request.POST.get('accion') == 'reenviar':
        ultimo_envio = parse_datetime(request.session.get('2fa_ultimo_envio', '') or '')
        clave_envio = _clave_cache_segura('ipp_2fa_envio', usuario.id)
        if cache.get(clave_envio) or (
            ultimo_envio and (timezone.now() - ultimo_envio).total_seconds() < TFA_REENVIO_SEGUNDOS
        ):
            messages.error(request, 'Espera un minuto antes de reenviar otro código.')
            return redirect('verificar_2fa_login')
        nuevo_codigo = f'{secrets.randbelow(1000000):06d}'
        try:
            _enviar_codigo_2fa(usuario.email, usuario.username, nuevo_codigo)
            _guardar_codigo_sesion(request, '2fa_codigo', nuevo_codigo, '2fa')
            request.session['2fa_ultimo_envio'] = timezone.now().isoformat(timespec='seconds')
            cache.set(clave_envio, True, TFA_REENVIO_SEGUNDOS)
            request.session['2fa_expira'] = (timezone.now() + timedelta(minutes=5)).isoformat()
            request.session['2fa_intentos'] = 0
            messages.success(request, f'Se reenvió un nuevo código a {usuario.email}.')
        except Exception:
            logger.exception('Error reenviando código 2FA para %s', usuario.username)
            messages.error(request, 'No se pudo reenviar el código.')
        return redirect('verificar_2fa_login')

    form = Verificar2FAForm(request.POST or None)
    intentos = int(request.session.get('2fa_intentos', 0))
    intentos_restantes = max(0, 3 - intentos)

    if request.method == 'POST' and form.is_valid():
        codigo_ingresado = form.cleaned_data['codigo']
        if _codigo_sesion_valido(request, '2fa_codigo', codigo_ingresado, '2fa'):
            next_url = request.session.get('2fa_next') or 'home'
            recordar_presente = request.POST.get('recordar_dispositivo_present') == '1'
            recordar = (not recordar_presente) or (request.POST.get('recordar_dispositivo') == '1')
            _limpiar_sesion_2fa(request)
            login(request, usuario, backend='django.contrib.auth.backends.ModelBackend')
            perfil, _ = PerfilUsuario.objects.get_or_create(usuario=usuario, defaults={'aprobado': True})
            perfil.session_key = request.session.session_key
            perfil.save(update_fields=['session_key'])
            LogActividad.objects.create(
                usuario=usuario,
                accion='Inicio de sesión exitoso (2FA verificado)',
                modelo='User',
                objeto_id=usuario.id,
                ip_address=_obtener_ip_cliente(request),
                detalle='Dispositivo recordado por 30 días' if recordar else 'Sin recordar dispositivo',
            )
            messages.success(request, f'Bienvenido, {usuario.username}.')
            respuesta = redirect(next_url)
            if recordar:
                respuesta.set_signed_cookie(
                    TRUSTED_2FA_COOKIE,
                    _valor_dispositivo_2fa(usuario),
                    salt=f'2fa-device-{usuario.id}',
                    max_age=TRUSTED_2FA_MAX_AGE,
                    httponly=True,
                    samesite='Lax',
                    secure=request.is_secure(),
                )
            return respuesta

        intentos += 1
        request.session['2fa_intentos'] = intentos
        if intentos >= 3:
            LogActividad.objects.create(
                usuario=usuario,
                accion='Verificación 2FA fallida (3 intentos)',
                modelo='User',
                objeto_id=usuario.id,
            )
            _limpiar_sesion_2fa(request)
            messages.error(request, 'Excediste los 3 intentos de verificación 2FA. Inicia sesión nuevamente.')
            return redirect('login')

        intentos_restantes = 3 - intentos
        messages.error(request, f'Código incorrecto. Te quedan {intentos_restantes} intento(s).')

    return render(request, 'ipp1/compartidos/verificar_2fa.html', {
        'form': form,
        'correo_destino': usuario.email,
        'username': usuario.username,
        'intentos_restantes': intentos_restantes,
    })


# LOGIN
# INICIO DE CODIGO DE LOGIN
def login_view(request):
    # Si el usuario ya tiene una sesión válida en este navegador, no tiene
    # sentido mostrarle el formulario de login: se le lleva directo al inicio.
    if request.user.is_authenticated:
        return redirect('home')

    if request.GET.get('timeout'):
        messages.warning(request, 'Tu sesión ha expirado. Por favor, inicia sesión nuevamente.')

    if request.method == 'POST':
        form = LoginForm(request.POST)
        if form.is_valid():
            usuario = form.cleaned_data.get('username')
            clave = form.cleaned_data.get('password')

            usuario_obj = User.objects.filter(username=usuario).first()
            if not usuario_obj:
                messages.error(request, 'Usuario o contraseña incorrectos.')
                return render(request, 'ipp1/compartidos/login.html', {'form': form})

            if not usuario_obj.is_active:
                return redirect('pendiente_aprobacion')

            # AUTENTICACIÓN
            usuario_autenticado = authenticate(request, username=usuario, password=clave)
            if usuario_autenticado is not None:
                # VERIFICAR QUE NO HAYA UNA SESIÓN ACTIVA EN OTRO NAVEGADOR
                try:
                    perfil = usuario_autenticado.perfil
                except PerfilUsuario.DoesNotExist:
                    perfil = PerfilUsuario.objects.create(usuario=usuario_autenticado, aprobado=True)

                if perfil.session_key and perfil.session_key != request.session.session_key:
                    sesion_activa = Session.objects.filter(
                        session_key=perfil.session_key,
                        expire_date__gt=now(),
                    ).exists()
                    if sesion_activa:
                        messages.error(
                            request,
                            'Hay una cuenta con sesión abierta. '
                            'Cierra sesión allí para ingresar.'
                        )
                        return render(request, 'ipp1/compartidos/login.html', {'form': form})
                    # La sesión anterior ya expiró o fue eliminada: liberamos el candado
                    perfil.session_key = None
                    perfil.save(update_fields=['session_key'])

                next_url = request.POST.get('next') or request.GET.get('next') or ''
                if not _is_safe_redirect_url(next_url, allowed_hosts={request.get_host()}):
                    next_url = 'home'

                # SEGUNDO FACTOR DE AUTENTICACIÓN (2FA POR CORREO) SI ESTÁ HABILITADO
                # El superusuario (admin) queda exento para evitar bloqueos con correos locales.
                dispositivo_confiable = _dispositivo_2fa_confiable(request, usuario_autenticado)
                requiere_2fa = (
                    not usuario_autenticado.is_superuser
                    and (perfil.autenticacion_2fa or getattr(settings, 'FORCE_LOGIN_2FA', False))
                    and bool(usuario_autenticado.email)
                    and not dispositivo_confiable
                )
                if requiere_2fa:
                    codigo_2fa = f'{secrets.randbelow(1000000):06d}'
                    try:
                        _enviar_codigo_2fa(usuario_autenticado.email, usuario_autenticado.username, codigo_2fa)
                    except Exception:
                        logger.exception('Error enviando código 2FA para %s', usuario_autenticado.username)
                        messages.error(
                            request,
                            'No se pudo enviar el código de verificación 2FA a tu correo. Intenta más tarde.'
                        )
                        return render(request, 'ipp1/compartidos/login.html', {'form': form})

                    request.session['2fa_user_id'] = usuario_autenticado.id
                    _guardar_codigo_sesion(request, '2fa_codigo', codigo_2fa, '2fa')
                    request.session['2fa_ultimo_envio'] = timezone.now().isoformat(timespec='seconds')
                    cache.set(
                        _clave_cache_segura('ipp_2fa_envio', usuario_autenticado.id),
                        True,
                        TFA_REENVIO_SEGUNDOS,
                    )
                    request.session['2fa_expira'] = (timezone.now() + timedelta(minutes=5)).isoformat()
                    request.session['2fa_intentos'] = 0
                    request.session['2fa_next'] = next_url
                    messages.info(request, f'Enviamos un código de verificación 2FA a {usuario_autenticado.email}.')
                    return redirect('verificar_2fa_login')

                login(request, usuario_autenticado)

                # GUARDAR LA NUEVA SESIÓN ACTIVA EN EL PERFIL
                perfil.session_key = request.session.session_key
                perfil.save(update_fields=['session_key'])

                if usuario_autenticado.is_superuser:
                    detalle_login = 'Superusuario (exento de 2FA)'
                elif dispositivo_confiable:
                    detalle_login = 'Dispositivo de confianza (2FA omitido)'
                else:
                    detalle_login = 'Autenticación estándar'

                LogActividad.objects.create(
                    usuario=usuario_autenticado,
                    accion='Inicio de sesión exitoso',
                    modelo='User',
                    objeto_id=usuario_autenticado.id,
                    ip_address=_obtener_ip_cliente(request),
                    detalle=detalle_login,
                )
                return redirect(next_url)

            # CONTADOR DE INTENTOS FALLIDOS (AXES)
            intento = AccessAttempt.objects.filter(username=usuario).order_by('-failures_since_start').first()
            fallos = intento.failures_since_start if intento else 0
            limite = getattr(settings, 'AXES_FAILURE_LIMIT', 3)
            restantes = max(0, limite - fallos)
            LogActividad.objects.create(
                usuario=usuario_obj,
                accion='Intento de inicio de sesión fallido',
                modelo='User',
                objeto_id=usuario_obj.id,
                ip_address=_obtener_ip_cliente(request),
                detalle=(
                    'Cuenta bloqueada por exceder intentos fallidos'
                    if restantes <= 0
                    else f'Contraseña incorrecta (intentos restantes: {restantes})'
                ),
            )
            if restantes <= 0:
                messages.error(request, 'Cuenta bloqueada por exceder intentos fallidos. Contacte al administrador.')
            else:
                # No revelar cuantos intentos lleva un usuario concreto.
                messages.error(request, 'Usuario o contraseña incorrectos.')
            return render(request, 'ipp1/compartidos/login.html', {'form': form})
    else:
        form = LoginForm()

    return render(request, 'ipp1/compartidos/login.html', {'form': form})
# FINAL DEL CODIGO DE LOGIN

# CIERRE DE SESION (LIMPIAR SESION Y CACHE)
@login_required
@never_cache
def logout_view(request):
    """Cierra la sesion y redirige al login con un mensaje de Exito."""
    # GET NO CIERRA LA SESION: redirige al login (evita 405 Method Not Allowed)
    if request.method == 'GET':
        return redirect('login')
    """Cierra la sesión y redirige al login con un mensaje de éxito."""
    # LIMPIAR SESIÓN ACTIVA EN EL PERFIL
    if hasattr(request.user, 'perfil'):
        request.user.perfil.session_key = None
        request.user.perfil.save()
    _registrar_log(
        request,
        'Cierre de sesión',
        'User',
        request.user.id,
        'Sesión cerrada por el usuario',
    )
    logout(request)
    messages.success(request, "Has cerrado sesión exitosamente. ¡Vuelve pronto!")
    response = redirect('login')
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['Expires'] = '0'
    return response
        # request.user.perfil.save()

# VISTA REGISTRO USUARIO/ROLES
ROLES_PERMITIDOS_REGISTRO = ['Secretaria', 'Medico', 'Odontologo', 'Laboratorio', 'Especialista', 'Poliza', 'Administracion']

def registro(request):
    """Vista para el registro de nuevos usuarios del sistema."""
    form = RegistroUsuarioForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        datos = form.cleaned_data
        username = datos['username']
        email = datos['email']
        password = datos['password']
        first_name = datos['name']
        last_name = datos['last_name']
        rol_elegido = datos['rol']

        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    username=username, email=email, password=password,
                    first_name=first_name, last_name=last_name
                )
                user.is_active = False
                user.save()
                PerfilUsuario.objects.create(usuario=user, aprobado=False)
        except IntegrityError:
            messages.error(request, 'Ese nombre de usuario o correo ya está registrado.')
        else:
            # EL ROL SOLICITADO NO SE ASIGNA EN EL REGISTRO PUBLICO: UN USUARIO
            # PODRIA AUTOASIGNARSE 'Administracion'. EL ROL SOLO LO DEFINE QUIEN
            # APRUEBA LA CUENTA (ver aprobar_usuario).
            if rol_elegido:
                messages.success(request, f'Usuario {username} registrado. Rol solicitado: {rol_elegido}.')
            else:
                messages.success(request, 'Usuario registrado con éxito.')
            _registrar_log(request, f'Registró usuario {username}', 'User', user.id)

            # NOTIFICAR A ADMINISTRADORES SOBRE NUEVO USUARIO PENDIENTE DE APROBACIÓN
            admins = User.objects.filter(
                Q(is_superuser=True) | Q(groups__name='Administracion')
            ).distinct()
            for admin in admins:
                if not request.user.is_authenticated or admin.id != request.user.id:
                    _crear_notificacion(
                        admin,
                        f"Nuevo usuario pendiente de aprobación: {username} ({rol_elegido or 'Sin rol'})",
                        reverse('usuarios_pendientes')
                    )
            return redirect('login')
    elif request.method == 'POST':
        # Los errores se muestran con el sistema de mensajes ya usado por la plantilla.
        for campo, errores in form.errors.items():
            for error in errores:
                messages.error(request, error)

    return render(request, 'ipp1/compartidos/registro.html', {'form': form})

# APROBACION PENDIENTE
def pendiente_aprobacion(request):
    return render(request, 'ipp1/compartidos/pendiente_aprobacion.html')

@login_required
def usuarios_pendientes(request):
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    pendientes = PerfilUsuario.objects.filter(aprobado=False).select_related('usuario').prefetch_related('usuario__groups')
    return render(request, 'ipp1/admin/usuarios_pendientes.html', {'pendientes': pendientes})

@login_required
def aprobar_usuario(request, user_id):
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    if request.method == 'POST':
        from django.utils import timezone
        perfil = get_object_or_404(PerfilUsuario, usuario_id=user_id)
        accion = request.POST.get('accion')
        if accion == 'aprobar':
            perfil.aprobado = True
            perfil.fecha_aprobacion = timezone.now()
            perfil.aprobado_por = request.user
            perfil.save()
            perfil.usuario.is_active = True
            perfil.usuario.save()
            # EL ROL SE ASIGNA AQUI, NO EN EL REGISTRO PUBLICO
            rol = (request.POST.get('rol') or '').strip()
            if rol and rol in ROLES_PERMITIDOS_REGISTRO:
                perfil.usuario.groups.clear()
                grupo, _ = Group.objects.get_or_create(name=rol)
                perfil.usuario.groups.add(grupo)
                detalle = f'Rol asignado: {rol}'
            else:
                detalle = 'Sin cambio de rol'
            _registrar_log(
                request,
                f'Aprobó al usuario {perfil.usuario.username}',
                'User',
                perfil.usuario_id,
                detalle,
            )
            messages.success(request, f'Usuario {perfil.usuario.username} aprobado correctamente.')
        elif accion == 'rechazar':
            username = perfil.usuario.username
            perfil.aprobado = False
            perfil.fecha_aprobacion = timezone.now()
            perfil.aprobado_por = request.user
            perfil.session_key = None
            perfil.save()
            perfil.usuario.is_active = False
            perfil.usuario.groups.clear()
            perfil.usuario.save(update_fields=['is_active'])
            _registrar_log(
                request,
                f'Rechazó y desactivó al usuario {username}',
                'User',
                perfil.usuario_id,
            )
            messages.success(request, f'Usuario {username} rechazado y desactivado.')
    return redirect('usuarios_pendientes')

# PERFIL DE USUARIO
@login_required
def perfil_usuario(request):
    preguntas_seguridad = list(
        PreguntaSeguridad.objects.filter(activa=True).order_by('orden')
    )
    perfil, _ = PerfilUsuario.objects.get_or_create(
        usuario=request.user,
        defaults={'aprobado': True},
    )
    password_form = PasswordChangeForm(request.user)
    form = PerfilForm(instance=request.user)
    seguridad_form = RespuestasSeguridadForm(
        usuario=request.user, preguntas=preguntas_seguridad
    )
    form_2fa = ConfirmarPasswordAdminForm(operador=request.user)

    def contexto():
        return {
            'form': form,
            'password_form': password_form,
            'seguridad_form': seguridad_form,
            'preguntas_seguridad': preguntas_seguridad,
            'perfil': perfil,
            'form_2fa': form_2fa,
        }

    if request.method == 'POST':
        accion_post = request.POST.get('accion')

        if accion_post == 'toggle_2fa':
            form_2fa = ConfirmarPasswordAdminForm(request.POST, operador=request.user)
            if not request.user.email:
                messages.error(request, 'Debes guardar un correo electrónico antes de activar la verificación en dos pasos (2FA).')
                return render(request, 'ipp1/compartidos/perfil.html', contexto())
            if form_2fa.is_valid():
                perfil.autenticacion_2fa = not perfil.autenticacion_2fa
                perfil.save(update_fields=['autenticacion_2fa'])
                estado = 'activó' if perfil.autenticacion_2fa else 'desactivó'
                _registrar_log(request, f'Usuario {estado} verificación en dos pasos (2FA)', 'PerfilUsuario', perfil.id)
                messages.success(request, f'Verificación en dos pasos (2FA) {"activada" if perfil.autenticacion_2fa else "desactivada"} correctamente.')
                return redirect('perfil_usuario')
            messages.error(request, 'Contraseña incorrecta. No se modificó el estado de 2FA.')
            return render(request, 'ipp1/compartidos/perfil.html', contexto())

        # El perfil tiene dos formularios: datos/contraseña y respuestas de seguridad.
        if accion_post == 'seguridad':
            seguridad_form = RespuestasSeguridadForm(
                request.POST,
                usuario=request.user,
                preguntas=preguntas_seguridad,
            )
            if seguridad_form.is_valid():
                cantidad = seguridad_form.save()
                _registrar_log(request, f'Actualizó respuestas de seguridad ({cantidad})', 'User', request.user.id)
                messages.success(
                    request,
                    f'Respuestas de seguridad actualizadas ({cantidad}).',
                )
                return redirect('perfil_usuario')
            messages.error(request, 'Corrige las respuestas de seguridad.')
            return render(request, 'ipp1/compartidos/perfil.html', contexto())

        user = request.user
        form = PerfilForm(request.POST, instance=user)

        # SE INTENTA CAMBIAR LA CLAVE SOLO SI SE LLENARON LOS CAMPOS DE NUEVA CONTRASEÑA
        intenta_cambiar_clave = any(
            request.POST.get(campo)
            for campo in ('new_password1', 'new_password2')
        )
        if intenta_cambiar_clave:
            password_form = PasswordChangeForm(user, request.POST)

        # SI NO CAMBIA CLAVE PERO INGRESO CLAVE ACTUAL, VERIFICARLA INDEPENDIENTEMENTE
        clave_actual_ingresada = request.POST.get('old_password', '').strip()
        if not intenta_cambiar_clave and clave_actual_ingresada:
            if not user.check_password(clave_actual_ingresada):
                messages.error(request, 'La contraseña actual no es correcta.')
                form = PerfilForm(request.POST, instance=user)
                return render(request, 'ipp1/compartidos/perfil.html', contexto())

        # NO SE GUARDA NADA HASTA QUE LOS DOS FORMULARIOS SEAN VALIDOS
        perfil_valido = form.is_valid()
        clave_valida = password_form.is_valid() if intenta_cambiar_clave else True

        if perfil_valido and clave_valida:
            form.save()
            if intenta_cambiar_clave:
                password_form.save()
                # MANTENER LA SESION ABIERTA DESPUES DE CAMBIAR LA CONTRASENA
                update_session_auth_hash(request, user)
                _registrar_log(request, 'Actualizó perfil y contraseña', 'User', user.id)
                messages.success(request, 'Perfil y contraseña actualizados correctamente.')
            else:
                _registrar_log(request, 'Actualizó datos del perfil', 'User', user.id)
                messages.success(request, 'Perfil actualizado correctamente.')
            return redirect('perfil_usuario')

        if not perfil_valido:
            messages.error(request, 'Corrige los errores del perfil.')
        if not clave_valida:
            messages.error(request, 'Corrige los errores de la contraseña.')

        return render(request, 'ipp1/compartidos/perfil.html', contexto())

    return render(request, 'ipp1/compartidos/perfil.html', contexto())

# VISTA SECRETARIA
@login_required
def secretaria(request):    
    # Bloquear acceso a usuarios del rol Administración
    if request.user.groups.filter(name='Administracion').exists() and not request.user.is_superuser:
        messages.error(request, "Acceso denegado: El rol de Administración solo puede acceder al área administrativa.")
        return redirect('inicio_admin')
    if not (request.user.is_superuser or request.user.groups.filter(name='Secretaria').exists()):
        messages.error(request, "Acceso denegado: No tienes el rol de Secretaria.")
        return redirect('home')
    return render(request, 'ipp1/secretaria/inicio_secre.html')

@login_required
def mis_solicitudes(request):
    if not request.user.groups.filter(name='Secretaria').exists() and not request.user.is_superuser:
        messages.error(request, 'No tienes permisos para acceder a esta sección.')
        return redirect('home')
    solicitudes = SolicitudSecretaria.objects.filter(
        creada_por=request.user
    ).select_related('paciente', 'especialista').order_by('-fecha_creacion')
    paginator = Paginator(solicitudes, 20)
    page = request.GET.get('page')
    ctx = {'solicitudes': paginator.get_page(page)}
    return render(request, 'ipp1/secretaria/mis_solicitudes.html', ctx)

# VISTA MEDICO
@login_required
def medico(request):
    """Selector de áreas dentro del Servicio Médico."""
    # Bloquear acceso a usuarios del rol Administración
    if request.user.groups.filter(name='Administracion').exists() and not request.user.is_superuser:
        messages.error(request, "Acceso denegado: El rol de Administración solo puede acceder al área administrativa.")
        return redirect('inicio_admin')
    es_medico_real = request.user.groups.filter(name='Medico').exists()
    puede_acceder = (
        request.user.is_superuser
        or es_medico_real
        or request.user.groups.filter(name='Odontologo').exists()
        or request.user.groups.filter(name='Especialista').exists()
        or request.user.groups.filter(name='Laboratorio').exists()
    )
    if not puede_acceder:
        messages.error(request, "No tienes permiso para acceder al Servicio Médico.")
        return redirect('home')
    context = {
        'titulo': 'Servicio Médico - Selección de Área',
        'es_medico_real': es_medico_real or request.user.is_superuser,
        'es_especialista': request.user.groups.filter(name='Especialista').exists() or request.user.is_superuser,
        'es_odontologo': request.user.groups.filter(name='Odontologo').exists() or request.user.is_superuser,
        'es_laboratorio': request.user.groups.filter(name='Laboratorio').exists() or request.user.is_superuser,
    }
    return render(request, 'ipp1/medico/seleccion_medico.html', context)

@login_required
def medico_dashboard(request):
    """Panel operativo de Medicina General."""
    # Bloquear acceso a usuarios del rol Administración
    if request.user.groups.filter(name='Administracion').exists() and not request.user.is_superuser:
        messages.error(request, "Acceso denegado: El rol de Administración solo puede acceder al área administrativa.")
        return redirect('inicio_admin')
    if not (request.user.is_superuser or request.user.groups.filter(name='Medico').exists()):
        messages.error(request, "Acceso denegado.")
        return redirect('home')
    hoy = now().date()
    ctx = {
        'citas_hoy': SolicitudSecretaria.objects.filter(
            especialista=request.user, fecha_cita=hoy
        ).count(),
        'citas_pendientes': SolicitudSecretaria.objects.filter(
            especialista=request.user, estado='En Espera'
        ).count(),
        'citas_atendidas_mes': SolicitudSecretaria.objects.filter(
            especialista=request.user, estado='Atendido',
            fecha_cita__year=hoy.year, fecha_cita__month=hoy.month
        ).count()
    }
    return render(request, 'ipp1/medico/inicio_medic.html', ctx)

@login_required
def atender_cita(request, cita_id):
    """Cambia el estado de la cita a 'Atendido' y registra el costo."""
    if request.method != 'POST':
        return redirect('citas_recibidas_medico')
    if not (request.user.is_superuser or request.user.groups.filter(name='Medico').exists() or request.user.groups.filter(name='Odontologo').exists() or request.user.groups.filter(name='Especialista').exists()):
        messages.error(request, "No tienes permiso para atender citas.")
        return redirect('home')
    cita = get_object_or_404(SolicitudSecretaria, id=cita_id)
    if not cita.especialista:
        messages.error(request, "Esta cita no tiene especialista asignado.")
        return redirect('home')
    if cita.especialista != request.user and not request.user.is_superuser:
        messages.error(request, "Esta cita no te pertenece.")
        return redirect('home')
    cita.estado = 'Atendido'
    costo, m_medico, m_admin = cita.calcular_costo()
    cita.costo_consulta = costo
    cita.monto_medico = m_medico
    cita.monto_admin = m_admin
    cita.save()
    _registrar_log(request, f'Atendió cita de {cita.paciente}', 'SolicitudSecretaria', cita.id)
    tipo = 'cubierta por póliza' if cita.cubierto_por_poliza else 'comunidad'
    messages.success(request, f"Paciente {cita.paciente} atendido ({tipo}, ${costo:.2f}).")
    if request.user.groups.filter(name='Odontologo').exists():
        return redirect('citas_odonto')
    if request.user.groups.filter(name='Especialista').exists():
        return redirect('citas_especialista')
    return redirect('citas_recibidas_medico')

@login_required
@require_POST
def cancelar_cita(request, cita_id):
    """Cambia el estado de la cita a 'Cancelado'."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Medico').exists() or request.user.groups.filter(name='Odontologo').exists() or request.user.groups.filter(name='Especialista').exists()):
        messages.error(request, "No tienes permiso para cancelar citas.")
        return redirect('home')
    cita = get_object_or_404(SolicitudSecretaria, id=cita_id)
    if not cita.especialista:
        messages.error(request, "Esta cita no tiene especialista asignado.")
        return redirect('home')
    if cita.especialista != request.user and not request.user.is_superuser:
        messages.error(request, "Esta cita no te pertenece.")
        return redirect('home')
    cita.estado = 'Cancelado'
    cita.save()
    _registrar_log(request, f'Canceló cita de {cita.paciente}', 'SolicitudSecretaria', cita.id)
    messages.warning(request, f"Cita de {cita.paciente} cancelada.")
    if request.user.groups.filter(name='Odontologo').exists():
        return redirect('citas_odonto')
    if request.user.groups.filter(name='Especialista').exists():
        return redirect('citas_especialista')
    return redirect('citas_recibidas_medico')

@login_required
def refinar_cita(request, cita_id):
    """Reprograma la fecha y hora de una cita pendiente ('En Espera')."""
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Secretaria', 'Medico', 'Odontologo', 'Especialista']).exists()):
        messages.error(request, "No tienes permiso para reprogramar citas.")
        return redirect('home')
    cita = get_object_or_404(SolicitudSecretaria, id=cita_id)
    if cita.estado != 'En Espera':
        messages.error(request, "Solo se pueden reprogramar citas en estado 'En Espera'.")
        return redirect('home')
    if not cita.especialista:
        messages.error(request, "Esta cita no tiene especialista asignado.")
        return redirect('home')
    if cita.especialista != request.user and not request.user.is_superuser and not request.user.groups.filter(name='Secretaria').exists():
        messages.error(request, "Esta cita no te pertenece.")
        return redirect('home')

    if request.method == 'POST':
        form = SolicitudSecretariaRefinarForm(request.POST, instance=cita, user=request.user)
        if form.is_valid():
            form.save()
            _registrar_log(request, f'Reprogramó cita de {cita.paciente} a {cita.fecha_cita} {cita.hora_cita}', 'SolicitudSecretaria', cita.id)
            messages.success(request, f"Cita de {cita.paciente} reprogramada para el {cita.fecha_cita} a las {cita.hora_cita}.")
            if request.user.groups.filter(name='Odontologo').exists():
                return redirect('citas_odonto')
            if request.user.groups.filter(name='Especialista').exists():
                return redirect('citas_especialista')
            if request.user.groups.filter(name='Secretaria').exists():
                return redirect('crear_solicitud')
            return redirect('citas_recibidas_medico')
    else:
        form = SolicitudSecretariaRefinarForm(instance=cita, user=request.user)

    ctx = {
        'form': form,
        'cita': cita,
        'navbar_brand': 'Sistema IPP - Refinar Cita',
        'back_url_name': 'citas_recibidas_medico',
        'back_text': 'Volver a Citas',
    }
    return render(request, 'ipp1/compartidos/refinar_cita.html', ctx)

@login_required
def citas_recibidas_medico(request):
    """Vista para ver las citas recibidas en Medicina General."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Medico').exists()):
        messages.error(request, "Acceso denegado.")
        return redirect('home')
    
    if request.user.is_superuser:
        citas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(
            estado='En Espera',
            especialista__groups__name='Medico'
        )
    else:
        citas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(
            estado='En Espera',
            especialista=request.user
        )
    citas = citas.order_by('fecha_cita', 'hora_cita')
    if request.user.is_superuser:
        citas_atendidas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(
            estado='Atendido',
            especialista__groups__name='Medico'
        )
    else:
        citas_atendidas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(
            estado='Atendido',
            especialista=request.user
        )
    citas_atendidas = citas_atendidas.order_by('-fecha_cita', '-hora_cita')
    return render(request, 'ipp1/medico/citas_recibidas_medico.html', {'citas': citas, 'citas_atendidas': citas_atendidas})

@login_required
def consulta_historial_medico(request):
    """Vista para consultar el historial de pacientes en Medicina General."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Medico').exists()):
        messages.error(request, "Acceso denegado.")
        return redirect('home')

    query = request.GET.get('q')
    if request.user.is_superuser:
        base_qs = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(especialista__groups__name='Medico')
    else:
        base_qs = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(especialista=request.user)
    if query:
        citas = base_qs.filter(
            Q(paciente__nombre__icontains=query) | 
            Q(paciente__apellido__icontains=query) | 
            Q(paciente__cedula__icontains=query)
        ).order_by('-fecha_cita', '-hora_cita')
    else:
        citas = base_qs.all().order_by('-fecha_cita', '-hora_cita')

    context = {
        'citas': citas,
        'navbar_brand': 'Sistema IPP - Servicio Médico',
        'title': 'Historial Médico',
        'page_heading': 'Historial Médico',
        'search_url_name': 'consulta_historial_medico',
        'back_url_name': 'medico_panel',
        'back_icon': 'bi-arrow-left',
        'back_text': 'Volver Atrás',
        'badge_class': 'bg-primary',
        'empty_message': 'No se encontraron registros médicos para mostrar.',
    }
    return render(request, 'ipp1/compartidos/historial_compartido.html', context)

# VISTA ODONTOLOGO
@login_required
def odontologo(request):
    """Vista principal para el área de Odontología."""
    # Bloquear acceso a usuarios del rol Administración
    if request.user.groups.filter(name='Administracion').exists() and not request.user.is_superuser:
        messages.error(request, "Acceso denegado: El rol de Administración solo puede acceder al área administrativa.")
        return redirect('inicio_admin')
    if not (request.user.is_superuser or request.user.groups.filter(name='Odontologo').exists()):
        messages.error(request, "No tienes permiso para acceder a Odontología.")
        return redirect('home')
    hoy = now().date()
    ctx = {
        'citas_hoy': SolicitudSecretaria.objects.filter(
            especialista=request.user, fecha_cita=hoy
        ).count(),
        'citas_pendientes': SolicitudSecretaria.objects.filter(
            especialista=request.user, estado='En Espera'
        ).count(),
        'citas_atendidas_mes': SolicitudSecretaria.objects.filter(
            especialista=request.user, estado='Atendido',
            fecha_cita__year=hoy.year, fecha_cita__month=hoy.month
        ).count(),
    }
    return render(request, 'ipp1/odontologia/inicio_odonto.html', ctx)

@login_required
def citas_recibidas(request):
    """Vista para ver las citas recibidas en Odontología."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Odontologo').exists()):
        messages.error(request, "No tienes permiso para acceder a esta área.")
        return redirect('home')
    
    if request.user.is_superuser:
        citas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(
            estado='En Espera',
            especialista__groups__name='Odontologo'
        )
    else:
        citas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(
            estado='En Espera',
            especialista=request.user
        )
    citas = citas.order_by('fecha_cita', 'hora_cita')
    if request.user.is_superuser:
        citas_atendidas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(
            estado='Atendido',
            especialista__groups__name='Odontologo'
        )
    else:
        citas_atendidas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(
            estado='Atendido',
            especialista=request.user
        )
    citas_atendidas = citas_atendidas.order_by('-fecha_cita', '-hora_cita')
    return render(request, 'ipp1/odontologia/citas_recibidas_odonto.html', {'citas': citas, 'citas_atendidas': citas_atendidas})

@login_required
def consulta_historial_odonto(request):
    """Vista para el historial odontológico."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Odontologo').exists()):
        messages.error(request, "No tienes permiso para acceder a esta área.")
        return redirect('home')

    query = request.GET.get('q')
    if request.user.is_superuser:
        base_qs = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(especialista__groups__name='Odontologo')
    else:
        base_qs = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(especialista=request.user)
    if query:
        citas = base_qs.filter(
            Q(paciente__nombre__icontains=query) | 
            Q(paciente__apellido__icontains=query) | 
            Q(paciente__cedula__icontains=query)
        ).order_by('-fecha_cita', '-hora_cita')
    else:
        citas = base_qs.all().order_by('-fecha_cita', '-hora_cita')

    context = {
        'citas': citas,
        'navbar_brand': 'Sistema IPP - Odontología',
        'title': 'Historial de Odontología',
        'page_heading': 'Historial de Odontologia',
        'search_url_name': 'historial_odonto',
        'back_url_name': 'odontologo',
        'back_icon': 'bi-arrow-left',
        'back_text': 'Volver al Menú',
        'badge_class': 'bg-secondary',
        'empty_message': 'No se encontraron registros médicos para mostrar.',
    }
    return render(request, 'ipp1/compartidos/historial_compartido.html', context)

# VISITA ESPECIALISTA
@login_required
def especialista(request):
    """Vista principal para el Médico Especialista."""
    # Bloquear acceso a usuarios del rol Administración
    if request.user.groups.filter(name='Administracion').exists() and not request.user.is_superuser:
        messages.error(request, "Acceso denegado: El rol de Administración solo puede acceder al área administrativa.")
        return redirect('inicio_admin')
    if not (request.user.is_superuser or request.user.groups.filter(name='Especialista').exists()):
        messages.error(request, "No tienes permiso para acceder a esta área.")
        return redirect('home')
    return render(request, 'ipp1/especialista/inicio_espec.html')

@login_required
def citas_especialista(request):
    """Lista de citas asignadas específicamente al especialista logueado."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Especialista').exists()):
        messages.error(request, "Acceso denegado.")
        return redirect('home')
    
    # Filtramos citas asignadas a este usuario y que estén en espera
    citas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(especialista=request.user, estado='En Espera').order_by('fecha_cita', 'hora_cita')
    citas_atendidas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(especialista=request.user, estado='Atendido').order_by('-fecha_cita', '-hora_cita')
    return render(request, 'ipp1/especialista/citas_especialista.html', {'citas': citas, 'citas_atendidas': citas_atendidas})

@login_required
def costos_especialista(request):
    """Consulta y gestión de tarifas de especialidades."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Especialista').exists() or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, "Acceso denegado.")
        return redirect('home')

    if request.method == 'POST' and not _es_admin(request.user):
        messages.error(request, "No tienes permiso para modificar tarifas.")
        return redirect('costos_especialista')

    tarifas = TarifaEspecialidad.objects.filter(activo=True).order_by('especialidad')

    if request.method == 'POST':
        accion = request.POST.get('accion')
        if accion == 'crear':
            form = TarifaEspecialidadForm(request.POST)
            if form.is_valid():
                t = form.save()
                _registrar_log(request, f'Creó tarifa {t.especialidad}', 'TarifaEspecialidad', t.id)
                messages.success(request, "Tarifa creada correctamente.")
            else:
                for field, errors in form.errors.items():
                    for error in errors:
                        messages.error(request, f"{field}: {error}")
        elif accion == 'editar':
            tarifa = get_object_or_404(TarifaEspecialidad, id=_id_post_seguro(request, 'tarifa_id'))
            form = TarifaEspecialidadForm(request.POST, instance=tarifa)
            if form.is_valid():
                form.save()
                _registrar_log(request, f'Editó tarifa {tarifa.especialidad}', 'TarifaEspecialidad', tarifa.id)
                messages.success(request, "Tarifa actualizada.")
            else:
                for field, errors in form.errors.items():
                    for error in errors:
                        messages.error(request, f"{field}: {error}")
        elif accion == 'eliminar':
            tarifa = get_object_or_404(TarifaEspecialidad, id=_id_post_seguro(request, 'tarifa_id'))
            tarifa.activo = False
            tarifa.save()
            _registrar_log(request, f'Desactivó tarifa {tarifa.especialidad}', 'TarifaEspecialidad', tarifa.id)
            messages.success(request, "Tarifa desactivada.")
        return redirect('costos_especialista')

    return render(request, 'ipp1/especialista/costos_especialista.html', {
        'tarifas': tarifas,
    })

@login_required
def nueva_cita_especialista(request):
    """Permite al especialista agendar una cita directamente."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Especialista').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    if request.method == 'POST':
        form = SolicitudSecretariaForm(request.POST)
        if form.is_valid():
            cita = form.save(commit=False)
            cita.especialista = request.user
            cita.creada_por = request.user
            _vincular_poliza(cita)
            cita.save()
            form.save_m2m()
            _registrar_log(request, f'Especialista agendó cita para {cita.paciente}', 'SolicitudSecretaria', cita.id)
            poliza = cita.poliza
            if poliza and poliza.plan and poliza.consultas_restantes() == 0:
                messages.warning(request, f'El paciente {cita.paciente} ha agotado las consultas de su póliza. Se registró como no cubierta.')
            else:
                messages.success(request, 'Cita agendada correctamente.')
            return redirect('citas_especialista')
    else:
        form = SolicitudSecretariaForm(initial={'especialista': request.user})
    return render(request, 'ipp1/especialista/nueva_cita.html', {'form': form})

@login_required
def medicamentos_especialista(request):
    """Consulta y gestión de medicamentos/inventario."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Especialista').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')

    medicamentos = Medicamento.objects.filter(activo=True).order_by('nombre')

    if request.method == 'POST':
        accion = request.POST.get('accion')
        if accion == 'crear':
            form = MedicamentoForm(request.POST)
            if form.is_valid():
                m = form.save()
                _registrar_log(request, f'Registró medicamento {m.nombre}', 'Medicamento', m.id)
                messages.success(request, "Medicamento registrado.")
            else:
                for field, errors in form.errors.items():
                    for error in errors:
                        messages.error(request, f"{field}: {error}")
        elif accion == 'editar':
            med = get_object_or_404(Medicamento, id=_id_post_seguro(request, 'medicamento_id'))
            form = MedicamentoForm(request.POST, instance=med)
            if form.is_valid():
                form.save()
                _registrar_log(request, f'Editó medicamento {med.nombre}', 'Medicamento', med.id)
                messages.success(request, "Medicamento actualizado.")
            else:
                for field, errors in form.errors.items():
                    for error in errors:
                        messages.error(request, f"{field}: {error}")
        elif accion == 'eliminar':
            med = get_object_or_404(Medicamento, id=_id_post_seguro(request, 'medicamento_id'))
            med.activo = False
            med.save()
            _registrar_log(request, f'Desactivó medicamento {med.nombre}', 'Medicamento', med.id)
            messages.success(request, "Medicamento desactivado.")
        return redirect('medicamentos_especialista')

    return render(request, 'ipp1/especialista/medicamentos.html', {
        'medicamentos': medicamentos,
    })

@login_required
def consulta_historial_especialista(request):
    """Vista para consultar el historial de pacientes en Especialista."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Especialista').exists()):
        messages.error(request, "Acceso denegado.")
        return redirect('home')

    query = request.GET.get('q')
    base_qs = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(especialista__groups__name='Especialista')
    if request.user.is_superuser or request.user.groups.filter(name='Administracion').exists():
       base_qs = base_qs.filter(especialista__groups__name='Especialista')  # Solo citas con especialista asignado
    else:
        base_qs = base_qs.filter(especialista=request.user)
        base_qs = base_qs.filter(especialista__isnull=False)  # Solo citas con especialista asignado
    if query:
        citas = base_qs.filter(
            Q(paciente__nombre__icontains=query) | 
            Q(paciente__apellido__icontains=query) | 
            Q(paciente__cedula__icontains=query)
        ).order_by('-fecha_cita', '-hora_cita')
    else:
        citas = base_qs.all().order_by('-fecha_cita', '-hora_cita')

    context = {
        'citas': citas,
        'navbar_brand': 'Sistema IPP - Especialista',
        'title': 'Historial de Especialista',
        'page_heading': 'Historial de Especialista',
        'search_url_name': 'consulta_historial_especialista',
        'back_url_name': 'especialista',
        'back_icon': 'bi-arrow-left',
        'back_text': 'Volver al Menú',
        'badge_class': 'bg-info',
        'empty_message': 'No se encontraron registros de especialista para mostrar.',
    }
    return render(request, 'ipp1/compartidos/historial_compartido.html', context)

# VISITA LABORATORISTA
@login_required
def laboratorista(request):
    """Panel principal para el área de Laboratorio."""
    # Bloquear acceso a usuarios del rol Administración
    if request.user.groups.filter(name='Administracion').exists() and not request.user.is_superuser:
        messages.error(request, "Acceso denegado: El rol de Administración solo puede acceder al área administrativa.")
        return redirect('inicio_admin')
    if not (request.user.is_superuser or request.user.groups.filter(name='Laboratorio').exists()):
        messages.error(request, "No tienes permiso para acceder al área de Laboratorio.")
        return redirect('home')
    return render(request, 'ipp1/laboratorio/inicio_lab.html')

# VISTA REGISTRO DE LABORATORIO
@login_required
def registrar_laboratorio(request):
    """Permite registrar nuevas solicitudes de laboratorio."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Laboratorio').exists()):
        messages.error(request, "No tienes permiso para acceder a esta área.")
        return redirect('home')
    if request.method == 'POST':
        form = SolicitudLaboratorioForm(request.POST)
        if form.is_valid():
            lab = form.save()
            _registrar_log(request, f'Registró solicitud de laboratorio: {lab.prueba_laboratorio}', 'SolicitudLaboratorio', lab.id)
            messages.success(request, 'Solicitud de laboratorio registrada exitosamente.')
            return redirect('laboratorio')
        else:
            messages.error(request, 'Hubo un error al registrar la solicitud. Por favor, revise los datos.')
    else:
        form = SolicitudLaboratorioForm()

    examenes = ExamenLaboratorio.objects.filter(activo=True).order_by('nombre')
    pacientes_status = {}
    for p in Paciente.objects.filter(activo=True):
        pacientes_status[p.id] = p.status_afiliado

    examenes_list = [
        {
            'id': str(e.id),
            'nombre': e.nombre,
            'costo': str(e.costo),
            'costo_afiliado': str(e.costo_afiliado),
        }
        for e in examenes
    ]

    ctx = {
        'form': form,
        'examenes': examenes,
        'examenes_json': examenes_list,
        'pacientes_status_json': pacientes_status,
    }
    return render(request, 'ipp1/laboratorio/registro_lab.html', ctx)

@login_required
def solicitudes_pendientes_laboratorio(request):
    """Lista y procesamiento de solicitudes de laboratorio pendientes."""
    puede_procesar = request.user.is_superuser or request.user.groups.filter(name='Laboratorio').exists()
    puede_ver = puede_procesar or request.user.groups.filter(name__in=['Medico', 'Especialista', 'Odontologo']).exists()
    if not puede_ver:
        messages.error(request, "No tienes permiso para acceder a esta área.")
        return redirect('home')

    solicitudes = SolicitudLaboratorio.objects.filter(estado='Pendiente').select_related('paciente').order_by('-fecha_creacion')

    if request.method == 'POST':
        if not puede_procesar:
            messages.error(request, "No tienes permiso para procesar solicitudes de laboratorio.")
            return redirect('home')
        solicitud = get_object_or_404(SolicitudLaboratorio, id=_id_post_seguro(request, 'solicitud_id'))
        form = ProcesarLaboratorioForm(request.POST, instance=solicitud)
        if form.is_valid():
            solicitud = form.save(commit=False)
            solicitud.estado = 'Procesado'
            solicitud.fecha_procesamiento = now()
            solicitud.save()
            _registrar_log(request, f'Procesó examen de laboratorio: {solicitud.prueba_laboratorio}', 'SolicitudLaboratorio', solicitud.id)
            messages.success(request, f"Examen de {solicitud.paciente} procesado exitosamente.")
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"{field}: {error}")

    return render(request, 'ipp1/laboratorio/solicitudes_pendientes.html', {
        'solicitudes': solicitudes,
        'puede_procesar': puede_procesar,
    })

# VISTAS DE ADMINISTRACIÓN
@login_required
def inicio_admin(request):
    """Panel inicial de administración."""
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Secretaria']).exists()):
        messages.error(request, "No tienes permisos para acceder al área administrativa.")
        return redirect('home')
    return render(request, 'ipp1/administracion/inicio_admin.html')

# VISTA MENU ADMIN
@login_required
def menu_admin(request):
    """Menú detallado para asignar roles y especialidades."""
    # Solo Administración puede gestionar usuarios: una Secretaria podía desactivar
    # cuentas y quitar roles sin control (escalada de privilegios).
    if not _es_admin(request.user):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')

    # Definir categorías de roles y qué roles puede asignar cada categoría
    # Solo Administracion puede asignar cualquier rol.
    # Los demas roles solo pueden asignar su propia categoria.
    ROLE_CATEGORIES = {
        'Administracion': ['Administracion', 'Secretaria', 'Medico', 'Odontologo', 'Laboratorio', 'Especialista', 'Poliza'],
        'Secretaria': ['Secretaria'],
        'Medico': ['Medico'],
        'Odontologo': ['Odontologo'],
        'Laboratorio': ['Laboratorio'],
        'Especialista': ['Especialista'],
        'Poliza': ['Poliza'],
    }

    def _get_user_categories(user):
        """Retorna las categorías de roles que posee el usuario."""
        user_groups = set(user.groups.values_list('name', flat=True))
        categories = set()
        for category, roles in ROLE_CATEGORIES.items():
            if category in user_groups:
                categories.add(category)
        return categories

    def _puede_asignar_rol(user_actual, rol_a_asignar):
        """Verifica si user_actual puede asignar rol_a_asignar basado en su categoría."""
        if user_actual.is_superuser:
            return True
        user_categories = _get_user_categories(user_actual)
        for categoria in user_categories:
            if rol_a_asignar in ROLE_CATEGORIES.get(categoria, []):
                return True
        return False

    usuarios = (
        User.objects.all()
        .exclude(is_superuser=True)
        .prefetch_related('groups')
        .annotate(total_respuestas=Count('respuestas_seguridad', distinct=True))
        .order_by('id')
    )
    for nombre_rol in ROLES_PERMITIDOS_REGISTRO:
        Group.objects.get_or_create(name=nombre_rol)
    grupos = Group.objects.all().order_by('name')

    query = request.GET.get('q', '').strip()
    if query:
        usuarios = usuarios.filter(
            Q(username__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query) | Q(email__icontains=query)
        )

    # PAGINACIÓN: 15 usuarios por página
    paginator = Paginator(usuarios, 15)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    if request.method == 'POST':
        rol_nombre = request.POST.get('rol_nombre')
        toggle_status = request.POST.get('toggle_status')
        user_to_update = get_object_or_404(User, id=_id_post_seguro(request, 'usuario_id'))

        # No permitir modificar superusuarios ni la propia cuenta
        if user_to_update.is_superuser or user_to_update == request.user:
            messages.error(request, 'No puedes modificar la cuenta de este usuario.')
            return redirect('menu_admin')

        es_admin = request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()

        # Lógica para alternar estado de actividad (Activo/Inactivo)
        if 'toggle_status' in request.POST:
            if not es_admin:
                messages.error(request, 'Solo Administración puede activar o desactivar cuentas.')
                return redirect('menu_admin')
            user_to_update.is_active = not user_to_update.is_active
            user_to_update.save()
            estado = "activado" if user_to_update.is_active else "desactivado"
            _registrar_log(request, f'{estado.capitalize()} a {user_to_update.username}', 'User', user_to_update.id)
            messages.success(request, f"El acceso de '{user_to_update.username}' ha sido {estado}.")
            return redirect('menu_admin')

        # Lógica para asignar/quitar roles
        rol_nombre = request.POST.get('rol_nombre')

        if rol_nombre:
            # Validar que el usuario actual pueda asignar este rol basado en su categoría
            if not _puede_asignar_rol(request.user, rol_nombre):
                messages.error(request, f"No tienes permiso para asignar el rol '{rol_nombre}'. Solo puedes asignar roles de tu misma categoría.")
                return redirect('menu_admin')
            # Agrega el rol sin eliminar los existentes
            grupo, _ = Group.objects.get_or_create(name=rol_nombre)
            user_to_update.groups.add(grupo)
            _registrar_log(request, f'Asignó rol {rol_nombre} a {user_to_update.username}', 'User', user_to_update.id)
            messages.success(request, f"Rol '{rol_nombre}' asignado a '{user_to_update.username}'.")
        else:
            # "-- Quitar Roles --" elimina todos: solo Administración
            if not es_admin:
                messages.error(request, 'Solo Administración puede quitar todos los roles.')
                return redirect('menu_admin')
            user_to_update.groups.clear()
            _registrar_log(request, f'Quitó todos los roles de {user_to_update.username}', 'User', user_to_update.id)
            messages.success(request, f"Se han quitado todos los roles de '{user_to_update.username}'.")

        return redirect('menu_admin')

    user_first_group = request.user.groups.first().name if request.user.groups.exists() else ''

    # Calcular si el usuario actual es administrador (para el template)
    es_administrador = request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()

    # Calcular roles permitidos para el usuario actual (para el template)
    if es_administrador:
        roles_permitidos = list(Group.objects.values_list('name', flat=True))
    else:
        roles_permitidos = ROLE_CATEGORIES.get(user_first_group, [])

    return render(request, 'ipp1/administracion/menu_admin.html', {
        'page_obj': page_obj,
        'grupos': grupos,
        'query': query,
        'rol_categories': ROLE_CATEGORIES,
        'user_first_group': user_first_group,
        'roles_permitidos': roles_permitidos,
        'es_administrador': es_administrador,
    })

@login_required
def admin_preguntas_usuario(request, user_id):
    """Vista de Administración para configurar las 2 preguntas de seguridad de un usuario."""
    if not _es_admin(request.user):
        return render(request, 'ipp1/errores/403.html', status=403)

    usuario_objetivo = get_object_or_404(User, pk=user_id)
    if usuario_objetivo.is_superuser:
        messages.error(request, 'No se pueden modificar las preguntas de un superusuario.')
        return redirect('menu_admin')

    respuestas_actuales = list(
        RespuestaSeguridad.objects.filter(usuario=usuario_objetivo)
        .select_related('pregunta')
        .order_by('pregunta__orden')
    )

    form = AdminPreguntasSeguridadForm(request.POST or None)

    if request.method == 'POST' and form.is_valid():
        form.save(usuario_objetivo)
        _registrar_log(
            request,
            f'Configuró preguntas de seguridad para {usuario_objetivo.username}',
            'User',
            usuario_objetivo.id,
        )
        messages.success(
            request,
            f'Preguntas de seguridad configuradas para {usuario_objetivo.username}.',
        )
        return redirect('menu_admin')

    return render(request, 'ipp1/administracion/preguntas_usuario.html', {
        'form': form,
        'usuario_objetivo': usuario_objetivo,
        'respuestas_actuales': respuestas_actuales,
    })


@login_required
def admin_eliminar_usuario(request, user_id):
    """Elimina un usuario solo tras verificar la contraseña actual del administrador."""
    if not _es_admin(request.user):
        return render(request, 'ipp1/errores/403.html', status=403)

    usuario_objetivo = get_object_or_404(User, pk=user_id)
    if usuario_objetivo.is_superuser or usuario_objetivo == request.user:
        messages.error(request, 'No puedes eliminar la cuenta de un superusuario ni tu propia cuenta.')
        return redirect('menu_admin')

    form = ConfirmarPasswordAdminForm(request.POST or None, operador=request.user)
    if request.method == 'POST' and form.is_valid():
        username_eliminado = usuario_objetivo.username
        id_eliminado = usuario_objetivo.id
        email_eliminado = usuario_objetivo.email or '-'
        _registrar_log(
            request,
            f'Eliminó al usuario {username_eliminado}',
            'User',
            id_eliminado,
            f'Correo: {email_eliminado}. Confirmado con contraseña de administrador.',
        )
        usuario_objetivo.delete()
        messages.success(request, f'Usuario "{username_eliminado}" eliminado correctamente.')
        return redirect('menu_admin')

    return render(request, 'ipp1/administracion/eliminar_usuario.html', {
        'form': form,
        'usuario_objetivo': usuario_objetivo,
    })


@login_required
def respaldo_bd(request):
    """Genera y descarga copias de seguridad JSON de la base de datos (solo Administración)."""
    if not _es_admin(request.user):
        return render(request, 'ipp1/errores/403.html', status=403)

    import os
    from .management.commands.respaldar_bd import generar_respaldo_json

    respaldo_dir = settings.BASE_DIR / 'respaldos'
    os.makedirs(respaldo_dir, exist_ok=True)
    form = ConfirmarPasswordAdminForm(request.POST or None, operador=request.user)

    if request.method == 'POST' and form.is_valid():
        accion = request.POST.get('accion', 'generar')
        ruta, contenido = generar_respaldo_json()
        _registrar_log(
            request,
            f'Generó respaldo de base de datos: {ruta.name}',
            'Database',
            None,
            f'Tamaño: {len(contenido)} bytes',
        )
        if accion == 'descargar':
            respuesta = HttpResponse(contenido, content_type='application/json; charset=utf-8')
            respuesta['Content-Disposition'] = f'attachment; filename="{ruta.name}"'
            return respuesta
        messages.success(request, f'Respaldo "{ruta.name}" guardado correctamente en el servidor.')
        return redirect('respaldo_bd')

    archivos = []
    for nombre in sorted(os.listdir(respaldo_dir), reverse=True):
        if nombre.endswith('.json'):
            ruta_completa = respaldo_dir / nombre
            stat = ruta_completa.stat()
            archivos.append({
                'nombre': nombre,
                'tamano_kb': round(stat.st_size / 1024, 1),
                'fecha': datetime.fromtimestamp(stat.st_mtime),
            })

    return render(request, 'ipp1/administracion/respaldo_bd.html', {
        'form': form,
        'archivos': archivos[:20],
    })


@login_required
def saldos_admin(request):
    """Estatus y Saldos de Salud - lista de pacientes con saldo y afiliación."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')

    query = request.GET.get('q', '').strip()
    base = Paciente.objects.filter(activo=True)
    if query:
        base = base.filter(
            Q(nombre__icontains=query) | Q(apellido__icontains=query) | Q(cedula__icontains=query) | Q(codigo_afiliado__icontains=query)
        )

    pacientes = base.order_by('apellido', 'nombre')
    total_afiliados = base.filter(status_afiliado='Afiliado').count()
    total_comunidad = base.filter(status_afiliado='Comunidad').count()

    return render(request, 'ipp1/administracion/saldos_admin.html', {
        'pacientes': pacientes,
        'total_afiliados': total_afiliados,
        'total_comunidad': total_comunidad,
        'query': query,
    })

@login_required
def reporte_admin(request):
    """Reporte de Consultas y Nómina - citas atendidas y cobros."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')

    citas_atendidas = SolicitudSecretaria.objects.filter(estado='Atendido').select_related('paciente', 'especialista').order_by('-fecha_cita', '-hora_cita')
    total_consultas = citas_atendidas.count()
    cobro_nomina_citas = citas_atendidas.filter(cobro_nomina=True).select_related('paciente', 'especialista')
    total_con_cobro = cobro_nomina_citas.count()
    monto_por_consulta = settings.MONTO_POR_CONSULTA
    total_nomina = total_con_cobro * monto_por_consulta

    total_ingresos = citas_atendidas.aggregate(total=Sum('costo_consulta'))['total'] or 0
    total_medico = citas_atendidas.aggregate(total=Sum('monto_medico'))['total'] or 0
    total_admin = citas_atendidas.aggregate(total=Sum('monto_admin'))['total'] or 0

    return render(request, 'ipp1/administracion/reporte_admin.html', {
        'citas_atendidas': citas_atendidas,
        'cobro_nomina_citas': cobro_nomina_citas,
        'cobro_nomina_count': total_con_cobro,
        'total_consultas': total_consultas,
        'total_con_cobro': total_con_cobro,
        'total_nomina': total_nomina,
        'monto_por_consulta': monto_por_consulta,
        'total_ingresos': total_ingresos,
        'total_medico': total_medico,
        'total_admin': total_admin,
    })

@login_required
def ver_logs(request):
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        return render(request, 'ipp1/errores/403.html', status=403)

    logs_qs = LogActividad.objects.select_related('usuario').order_by('-fecha')

    q = (request.GET.get('q') or '').strip()
    usuario_id = (request.GET.get('usuario') or '').strip()
    modelo_filtro = (request.GET.get('modelo') or '').strip()
    fecha_desde = (request.GET.get('fecha_desde') or '').strip()
    fecha_hasta = (request.GET.get('fecha_hasta') or '').strip()

    if q:
        logs_qs = logs_qs.filter(
            Q(accion__icontains=q)
            | Q(detalle__icontains=q)
            | Q(usuario__username__icontains=q)
            | Q(modelo__icontains=q)
            | Q(ip_address__icontains=q)
        )
    if usuario_id.isdigit():
        logs_qs = logs_qs.filter(usuario_id=int(usuario_id))
    if modelo_filtro:
        logs_qs = logs_qs.filter(modelo=modelo_filtro)
    tz_actual = timezone.get_current_timezone()
    if fecha_desde:
        try:
            d_desde = datetime.strptime(fecha_desde, '%Y-%m-%d').date()
            dt_desde = timezone.make_aware(datetime.combine(d_desde, datetime.min.time()), tz_actual)
            logs_qs = logs_qs.filter(fecha__gte=dt_desde)
        except ValueError:
            pass
    if fecha_hasta:
        try:
            d_hasta = datetime.strptime(fecha_hasta, '%Y-%m-%d').date()
            dt_hasta = timezone.make_aware(
                datetime.combine(d_hasta + timedelta(days=1), datetime.min.time()),
                tz_actual,
            )
            logs_qs = logs_qs.filter(fecha__lt=dt_hasta)
        except ValueError:
            pass

    if request.GET.get('exportar') == 'csv':
        import csv
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="bitacora_actividades.csv"'
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow(['Fecha / Hora', 'Usuario', 'Acción', 'Módulo', 'ID Objeto', 'IP', 'Detalle'])
        for item in logs_qs[:5000]:
            writer.writerow(fila_csv_segura([
                timezone.localtime(item.fecha).strftime('%d/%m/%Y %H:%M:%S'),
                item.usuario.username if item.usuario else 'Sistema',
                item.accion,
                item.modelo or '',
                item.objeto_id if item.objeto_id is not None else '',
                item.ip_address or '',
                item.detalle or '',
            ]))
        return response

    hoy = localdate()
    inicio_hoy = timezone.make_aware(datetime.combine(hoy, datetime.min.time()), tz_actual)
    fin_hoy = inicio_hoy + timedelta(days=1)

    total_registros = LogActividad.objects.count()
    registros_hoy = LogActividad.objects.filter(fecha__gte=inicio_hoy, fecha__lt=fin_hoy).count()
    eventos_seguridad_hoy = LogActividad.objects.filter(
        fecha__gte=inicio_hoy,
        fecha__lt=fin_hoy,
    ).filter(
        Q(accion__icontains='sesión')
        | Q(accion__icontains='2FA')
        | Q(accion__icontains='fallid')
        | Q(accion__icontains='bloque')
        | Q(accion__icontains='contraseña')
        | Q(accion__icontains='respaldo')
    ).count()
    usuarios_activos_hoy = (
        LogActividad.objects.filter(
            fecha__gte=inicio_hoy,
            fecha__lt=fin_hoy,
            usuario__isnull=False,
        )
        .values('usuario_id')
        .distinct()
        .count()
    )

    paginator = Paginator(logs_qs, 30)
    page_obj = paginator.get_page(request.GET.get('page'))

    usuarios_filtro = (
        User.objects.filter(id__in=LogActividad.objects.values_list('usuario_id', flat=True))
        .order_by('username')
    )
    modelos_filtro = (
        LogActividad.objects.exclude(modelo__isnull=True)
        .exclude(modelo='')
        .values_list('modelo', flat=True)
        .distinct()
        .order_by('modelo')
    )

    params_sin_pagina = request.GET.copy()
    params_sin_pagina.pop('page', None)

    return render(request, 'ipp1/administracion/logs.html', {
        'logs': page_obj,
        'page_obj': page_obj,
        'total_registros': total_registros,
        'total_filtrados': paginator.count,
        'registros_hoy': registros_hoy,
        'eventos_seguridad_hoy': eventos_seguridad_hoy,
        'usuarios_activos_hoy': usuarios_activos_hoy,
        'usuarios_filtro': usuarios_filtro,
        'modelos_filtro': modelos_filtro,
        'q': q,
        'usuario_id': usuario_id,
        'modelo_filtro': modelo_filtro,
        'fecha_desde': fecha_desde,
        'fecha_hasta': fecha_hasta,
        'query_params': params_sin_pagina.urlencode(),
    })

@login_required
def ingresos_especialistas(request):
    if not _es_admin(request.user) and not request.user.is_superuser:
        messages.error(request, 'No tienes permisos para acceder a esta sección.')
        return redirect('home')
    ingresos = (SolicitudSecretaria.objects
                .filter(estado='Atendido', especialista__isnull=False)
                # .values('especialista__username', 'especialista__first_name', 'especialista__last_name')
                .values('especialista_id')
                .annotate(
                    total_cobrado=Sum('costo_consulta'),
                    total_medico=Sum('monto_medico'),
                    total_admin=Sum('monto_admin'),
                    total_citas=Count('id'),
                )
                .order_by('-total_cobrado'))
    for item in ingresos:
        item['total_cobrado'] = item['total_cobrado'] or 0
        item['total_medico'] = item['total_medico'] or 0
        item['total_admin'] = item['total_admin'] or 0

    # Resolve display name and specialty for each doctor in one query
    usuarios = list(User.objects
                    .filter(id__in=[i['especialista_id'] for i in ingresos])
                    .prefetch_related('groups'))
    for item in ingresos:
        u = next((x for x in usuarios if x.id == item['especialista_id']), None)
        if u:
            item['nombre_completo'] = u.get_full_name() or u.username
            grupos = list(u.groups.values_list('name', flat=True))
            item['especialidad'] = grupos[0] if grupos else 'Especialista'
        else:
            item['nombre_completo'] = 'Sin asignar'
            item['especialidad'] = 'Especialista'

    # Calculate per-specialty totals
    especialidad_totales = {}
    for item in ingresos:
        esp = item['especialidad']
        if esp not in especialidad_totales:
            especialidad_totales[esp] = {
                'total_cobrado': 0, 'total_medico': 0, 'total_admin': 0, 'total_citas': 0, 'doctores': 0,
            }
        especialidad_totales[esp]['total_cobrado'] += item['total_cobrado']
        especialidad_totales[esp]['total_medico'] += item['total_medico']
        especialidad_totales[esp]['total_admin'] += item['total_admin']
        especialidad_totales[esp]['total_citas'] += item['total_citas']
        especialidad_totales[esp]['doctores'] += 1

    gran_total = sum(item['total_cobrado'] for item in ingresos)
    return render(request, 'ipp1/administracion/ingresos_especialistas.html', {
        'ingresos': ingresos,
        'especialidad_totales': especialidad_totales,
        'gran_total': gran_total,
    })

# VISTAS DE PÓLIZA
@login_required
def poliza_inicio(request):
    """Panel principal del módulo Póliza."""
    # Bloquear acceso a usuarios del rol Administración (por ahora)
    if request.user.groups.filter(name='Administracion').exists() and not request.user.is_superuser:
        messages.error(request, "Acceso denegado: El módulo de Póliza no está disponible para el rol de Administración.")
        return redirect('inicio_admin')
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Secretaria', 'Poliza', 'Póliza']).exists()):
        messages.error(request, "No tienes permisos para acceder a esta área.")
        return redirect('home')

    total_polizas = Poliza.objects.count()
    activas = Poliza.objects.filter(estado='Activo').count()
    inactivas = Poliza.objects.filter(estado='Inactivo').count()
    total_gastos = GastoPaciente.objects.aggregate(total=Sum('monto'))['total'] or 0
    planes = PlanSalud.objects.all()

    es_secretaria = request.user.groups.filter(name='Secretaria').exists()
    es_poliza = request.user.groups.filter(name__in=['Poliza', 'Póliza']).exists()

    return render(request, 'ipp1/poliza/inicio_poliza.html', {
        'total_polizas': total_polizas,
        'activas': activas,
        'inactivas': inactivas,
        'total_gastos': total_gastos,
        'planes': planes,
        'es_secretaria': es_secretaria,
        'es_poliza': es_poliza,
    })

@login_required
def poliza_menu(request):
    """Listado y gestión de pólizas."""
    # Bloquear acceso a usuarios del rol Administración (por ahora)
    if request.user.groups.filter(name='Administracion').exists() and not request.user.is_superuser:
        messages.error(request, "Acceso denegado: El módulo de Póliza no está disponible para el rol de Administración.")
        return redirect('inicio_admin')
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Secretaria', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')

    query = request.GET.get('q', '').strip()
    polizas = Poliza.objects.select_related('paciente', 'plan').all().order_by('-fecha_creacion')
    if query:
        polizas = polizas.filter(
            Q(paciente__nombre__icontains=query)
            | Q(paciente__apellido__icontains=query)
            | Q(paciente__cedula__icontains=query)
        )

    if request.method == 'POST' and not (_es_admin(request.user) or request.user.groups.filter(name__in=['Secretaria', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para modificar pólizas.')
        return redirect('poliza_menu')

    if request.method == 'POST':
        accion = request.POST.get('accion')
        poliza = get_object_or_404(Poliza, id=_id_post_seguro(request, 'poliza_id'))

        if accion == 'toggle_estado':
            poliza.estado = 'Inactivo' if poliza.estado == 'Activo' else 'Activo'
            poliza.save()
            messages.success(request, f"Póliza de {poliza.paciente} cambiada a '{poliza.estado}'.")
        elif accion == 'eliminar':
            poliza.estado = 'Inactivo'
            poliza.save()
            messages.success(request, "Póliza desactivada.")

        return redirect('poliza_menu')

    es_secretaria = request.user.groups.filter(name='Secretaria').exists()
    es_poliza = request.user.groups.filter(name__in=['Poliza', 'Póliza']).exists()
    es_administracion = request.user.groups.filter(name='Administracion').exists()

    return render(request, 'ipp1/poliza/menu_poliza.html', {
        'polizas': polizas,
        'query': query,
        'es_secretaria': es_secretaria,
        'es_poliza': es_poliza,
        'es_administracion': es_administracion,
    })

@login_required
def poliza_crear(request):
    """Crear una nueva póliza para un paciente."""
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    if request.method == 'POST':
        form = PolizaForm(request.POST)
        if form.is_valid():
            poliza = form.save(commit=False) 
            # Para plan único: saldo_restante se toma del formulario
            if not poliza.saldo_restante:
                poliza.saldo_restante = form.cleaned_data.get('cuota_inicial', 0)
            poliza.save()
            _registrar_log(request, f'Creó póliza para {poliza.paciente}', 'Poliza', poliza.id)
            messages.success(request, f"Póliza creada para {poliza.paciente.nombre} {poliza.paciente.apellido}.")
            return redirect('poliza_menu')
    else:
        form = PolizaForm()
    return render(request, 'ipp1/poliza/crear_poliza.html', {'form': form})

@login_required
def poliza_detalle(request, poliza_id):
    """Detalle de una póliza con gastos y familiares."""
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Secretaria', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')

    poliza = get_object_or_404(Poliza.objects.select_related('paciente', 'plan'), id=poliza_id)
    gastos = poliza.gastos.all().order_by('-fecha')
    familiares = poliza.familiares.all()
    citas = poliza.citas.select_related('especialista').order_by('-fecha_cita', '-hora_cita')
    total_gastado = gastos.aggregate(total=Sum('monto'))['total'] or 0

    es_secretaria = request.user.groups.filter(name='Secretaria').exists()
    es_poliza = request.user.groups.filter(name__in=['Poliza', 'Póliza']).exists()

    return render(request, 'ipp1/poliza/detalle_poliza.html', {
        'poliza': poliza,
        'gastos': gastos,
        'familiares': familiares,
        'citas': citas,
        'total_gastado': total_gastado,
        'es_secretaria': es_secretaria,
        'es_poliza': es_poliza,
    })

    

@login_required
def poliza_registrar_familiar(request, poliza_id):
    """Registrar un familiar en una póliza."""
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    poliza = get_object_or_404(Poliza, id=poliza_id)
    if poliza.familiares.count() >= 12:
        messages.error(request, "Esta póliza ya tiene el máximo de 12 familiares registrados.")
        return redirect('poliza_detalle', poliza_id=poliza.id)
    if request.method == 'POST':
        form = FamiliarForm(request.POST)
        if form.is_valid():
            familiar = form.save(commit=False)
            familiar.poliza = poliza
            familiar.save()
            messages.success(request, f"Familiar registrado en la póliza de {poliza.paciente}.")
            return redirect('poliza_detalle', poliza_id=poliza.id)
    else:
        form = FamiliarForm()
    return render(request, 'ipp1/poliza/registro_familiar_poliza.html', {'form': form, 'poliza': poliza})

@login_required
def poliza_registrar_gasto(request, poliza_id):
    """Registrar un gasto asociado a una póliza."""
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')

    poliza = get_object_or_404(Poliza, id=poliza_id)
    if request.method == 'POST':
        form = GastoPacienteForm(request.POST, poliza_id=poliza.id) 
        if form.is_valid():
            gasto = form.save(commit=False)
            gasto.poliza = poliza
            with transaction.atomic():
                poliza = Poliza.objects.select_for_update().get(id=poliza.id)
                gasto.save()
                poliza.saldo_restante -= gasto.monto
                poliza.actualizar_estado_por_saldo()
                poliza.save(update_fields=['saldo_restante'])
            _registrar_log(request, f'Registró gasto ${gasto.monto} en póliza de {poliza.paciente}', 'GastoPaciente', gasto.id)
            messages.success(request, f"Gasto registrado en la póliza de {poliza.paciente}.")
            return redirect('poliza_detalle', poliza_id=poliza.id)
    else:
        form = GastoPacienteForm()
    return render(request, 'ipp1/poliza/registrar_gasto.html', {'form': form, 'poliza': poliza})


@login_required
def poliza_editar(request, poliza_id):
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    poliza = get_object_or_404(Poliza, id=poliza_id)
    if request.method == 'POST':
        form = PolizaForm(request.POST, instance=poliza)
        if form.is_valid():
            form.save()
            _registrar_log(request, f'Editó póliza de {poliza.paciente}', 'Poliza', poliza.id)
            messages.success(request, "Póliza actualizada exitosamente.")
            return redirect('poliza_detalle', poliza_id=poliza.id)
    else:
        form = PolizaForm(instance=poliza)
    return render(request, 'ipp1/poliza/editar_poliza.html', {'form': form, 'poliza': poliza})


@login_required
def plan_salud_lista(request):
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    planes = PlanSalud.objects.all()
    if request.method == 'POST':
        form = PlanSaludForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Plan de salud creado.")
            return redirect('plan_salud_lista')
    else:
        form = PlanSaludForm()
    return render(request, 'ipp1/poliza/plan_salud_lista.html', {'planes': planes, 'form': form})


@login_required
def plan_salud_editar(request, plan_id):
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    plan = get_object_or_404(PlanSalud, id=plan_id)
    if request.method == 'POST':
        form = PlanSaludForm(request.POST, instance=plan)
        if form.is_valid():
            form.save()
            messages.success(request, "Plan actualizado.")
            return redirect('plan_salud_lista')
    else:
        form = PlanSaludForm(instance=plan)
    return render(request, 'ipp1/poliza/plan_salud_form.html', {'form': form, 'plan': plan})


@login_required
@require_POST
def plan_salud_eliminar(request, plan_id):
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    plan = get_object_or_404(PlanSalud, id=plan_id)
    plan.delete()
    messages.success(request, "Plan eliminado.")
    return redirect('plan_salud_lista')


# VISTA PACIENTES
@login_required
def registrar_paciente(request):
    """Vista para registrar nuevos pacientes."""
    es_poliza = request.user.groups.filter(name__in=['Poliza', 'Póliza']).exists()
    if not (request.user.is_superuser or request.user.groups.filter(name='Secretaria').exists() or es_poliza):
        messages.error(request, "Acceso denegado.")
        return redirect('home')
    if request.method == 'POST' and es_poliza:
        messages.error(request, "El rol de Póliza es de solo lectura: no puede registrar pacientes.")
        return redirect('pacientes_recientes')

    q = request.GET.get('q', '').strip()
    pacientes_lista = Paciente.objects.filter(activo=True).order_by('-fecha_registro')
    if q:
        pacientes_lista = pacientes_lista.filter(
            Q(nombre__icontains=q) | Q(apellido__icontains=q) | Q(cedula__icontains=q) | Q(codigo_afiliado__icontains=q)
        )
    paginator = Paginator(pacientes_lista, 10)
    page_number = request.GET.get('page', 1)
    pacientes = paginator.get_page(page_number)

    if request.method == 'POST':
        form = PacienteForm(request.POST)
        if form.is_valid():
            p = form.save()
            _registrar_log(request, f'Registró paciente {p.nombre} {p.apellido}', 'Paciente', p.id)
            messages.success(request, 'Paciente registrado exitosamente.')
            return redirect('registrar_paciente')
    else:
        form = PacienteForm()

    ctx = {'form': form, 'pacientes': pacientes, 'q': q,
           'es_poliza': es_poliza}
    return render(request, 'ipp1/secretaria/regis_pacient.html', ctx)

# CALENDARIO DE CITAS
@login_required
def calendario_citas(request):
    user = request.user
    if not (user.is_superuser or user.groups.filter(name__in=['Administracion', 'Secretaria', 'Medico', 'Odontologo', 'Especialista', 'Laboratorio']).exists()):
        messages.error(request, 'No tienes permisos para acceder al calendario.')
        return redirect('home')
    if user.groups.filter(name='Medico').exists():
        citas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(especialista=user)
    elif user.groups.filter(name='Odontologo').exists():
        citas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(especialista=user)
    elif user.groups.filter(name='Especialista').exists():
        citas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').filter(especialista=user)
    elif user.groups.filter(name='Secretaria').exists():
        citas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').all()
    elif user.is_superuser or user.groups.filter(name='Administracion').exists():
        citas = SolicitudSecretaria.objects.select_related('paciente', 'especialista').all()
    else:
        citas = SolicitudSecretaria.objects.none()

    citas = citas.order_by('-fecha_cita', '-hora_cita')

    citas_por_fecha = []
    fecha_actual = None
    grupo = None
    for c in citas:
        if c.fecha_cita != fecha_actual:
            grupo = {'fecha': c.fecha_cita, 'citas': []}
            citas_por_fecha.append(grupo)
            fecha_actual = c.fecha_cita
        grupo['citas'].append(c)

    # Determinar a qué panel debe volver según el rol
    if user.groups.filter(name='Medico').exists():
        volver_url = 'medico_panel'
    elif user.groups.filter(name='Odontologo').exists():
        volver_url = 'odontologo'
    elif user.groups.filter(name='Especialista').exists():
        volver_url = 'especialista'
    elif user.groups.filter(name='Laboratorio').exists():
        volver_url = 'laboratorio'
    elif user.groups.filter(name='Secretaria').exists():
        volver_url = 'secretaria'
    elif user.is_superuser or user.groups.filter(name='Administracion').exists():
        volver_url = 'menu_admin'
    else:
        volver_url = 'home'

    return render(request, 'ipp1/compartidos/calendario_citas.html', {
        'citas_por_fecha': citas_por_fecha,
        'volver_url': volver_url,
    })

# DETALLE DE PACIENTE
@login_required
def detalle_paciente(request, paciente_id):
    es_poliza = request.user.groups.filter(name__in=['Poliza', 'Póliza']).exists()
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Secretaria', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para ver este paciente.')
        return redirect('home')
    paciente = get_object_or_404(Paciente, id=paciente_id)
    citas = SolicitudSecretaria.objects.filter(paciente=paciente).select_related('especialista').order_by('-fecha_cita', '-hora_cita')
    laboratorios = SolicitudLaboratorio.objects.filter(paciente=paciente).order_by('-fecha_solicitud')
    poliza_activa = Poliza.objects.filter(paciente=paciente, estado='Activo').select_related('plan').first()
    recetas = Receta.objects.filter(cita__paciente=paciente).select_related('medicamento', 'cita__especialista').order_by('-fecha_prescrita')
    return render(request, 'ipp1/compartidos/detalle_paciente.html', {
        'paciente': paciente,
        'citas': citas,
        'laboratorios': laboratorios,
        'poliza_activa': poliza_activa,
        'recetas': recetas,
        'es_poliza': es_poliza,
    })

@login_required
def landing_page(request):
    """Página de inicio del sistema con selección de roles filtrados."""
    is_admin = request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()
    is_superuser = request.user.is_superuser
    es_medico_real = request.user.groups.filter(name='Medico').exists() or is_superuser
    puede_entrar_servicio_medico = (
        es_medico_real
        or request.user.groups.filter(name='Odontologo').exists()
        or request.user.groups.filter(name='Especialista').exists()
        or request.user.groups.filter(name='Laboratorio').exists()
    )
    es_secretaria = request.user.groups.filter(name='Secretaria').exists() or is_superuser
    es_poliza = request.user.groups.filter(name__in=['Poliza', 'Póliza']).exists() or is_superuser

    context = {
        'titulo': 'Sistema IPP - Inicio',
        'es_admin': is_admin,
        'es_secretaria': es_secretaria,
        'es_poliza': es_poliza,
        'puede_entrar_servicio_medico': puede_entrar_servicio_medico,
    }
    return render(request, 'ipp1/compartidos/selec_roles.html', context)


#  EXPORTACIÓN DE DATOS (Solo Administración)
def _es_admin(user):
    return user.is_superuser or user.groups.filter(name='Administracion').exists()


def _crear_notificacion(usuario, mensaje, url=None):
    Notificacion.objects.create(usuario=usuario, mensaje=mensaje, url=url)


def _obtener_ip_cliente(request):
    if not request:
        return None
    # Solo se confia en X-Forwarded-For cuando TRUST_PROXY_HEADERS=1;
    # si no, cualquier cliente podria falsificar la IP de la bitacora.
    ip = (request.META.get('REMOTE_ADDR') or '').strip()
    if getattr(settings, 'TRUST_PROXY_HEADERS', False):
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[0].strip()
    return ip or None


def _registrar_log(request, accion, modelo=None, objeto_id=None, detalle=None):
    LogActividad.objects.create(
        usuario=request.user if (request and request.user.is_authenticated) else None,
        accion=accion,
        modelo=modelo,
        objeto_id=objeto_id,
        ip_address=_obtener_ip_cliente(request),
        detalle=detalle,
    )


def _vincular_poliza(cita):
    from .models import Poliza
    if cita.poliza_id:
        return
    if cita.especialista and cita.especialista.groups.filter(name='Medico').exists():
        cita.cubierto_por_poliza = False
        return
    poliza_activa = Poliza.objects.filter(
        paciente=cita.paciente,
        estado='Activo'
    ).first()
    if poliza_activa and poliza_activa.plan:
        cita.cubierto_por_poliza = True
        cita.poliza = poliza_activa
        restantes = poliza_activa.consultas_restantes()
        if restantes is None or restantes > 0:
            cita.cubierto_por_poliza = True
        else:
            cita.cubierto_por_poliza = False


@require_POST
@login_required
def marcar_notificacion(request, notif_id):
    notif = get_object_or_404(Notificacion, id=notif_id, usuario=request.user)
    notif.leida = True
    notif.save()
    referer = request.META.get('HTTP_REFERER', '')
    if referer.startswith(request.build_absolute_uri('/')):
        return redirect(referer)
    return redirect('mis_notificaciones')

@login_required
def mis_notificaciones(request):
    notificaciones = Notificacion.objects.filter(usuario=request.user).order_by('-fecha_creacion')
    paginator = Paginator(notificaciones, 20)
    page = request.GET.get('page')
    ctx = {'notificaciones': paginator.get_page(page)}
    return render(request, 'ipp1/compartidos/notificaciones.html', ctx)


@login_required
def exportar_pacientes_excel(request):
    if not _es_admin(request.user):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    import openpyxl
    query = request.GET.get('q', '').strip()
    pacientes = Paciente.objects.filter(activo=True)
    if query:
        pacientes = pacientes.filter(
            Q(nombre__icontains=query) | Q(apellido__icontains=query) | Q(cedula__icontains=query)
        )
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Pacientes"
    ws.append(["Nombre", "Apellido", "Cédula", "Teléfono", "Status", "Saldo"])
    for p in pacientes:
        ws.append([p.nombre, p.apellido, p.cedula, p.telefono, p.status_afiliado, float(p.saldo_plan_salud)])
    proteger_exportacion_excel(wb)
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="pacientes.xlsx"'
    wb.save(response)
    return response


@login_required
def exportar_pacientes_csv(request):
    if not _es_admin(request.user):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    query = request.GET.get('q', '').strip()
    pacientes = Paciente.objects.filter(activo=True)
    if query:
        pacientes = pacientes.filter(
            Q(nombre__icontains=query) | Q(apellido__icontains=query) | Q(cedula__icontains=query)
        )
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="pacientes.csv"'
    writer = csv.writer(response)
    writer.writerow(fila_csv_segura(["Nombre", "Apellido", "Cédula", "Teléfono", "Status", "Saldo"]))
    for p in pacientes:
        writer.writerow(fila_csv_segura([p.nombre, p.apellido, p.cedula, p.telefono, p.status_afiliado, float(p.saldo_plan_salud)]))
    return response


@login_required
def exportar_reporte_excel(request):
    if not _es_admin(request.user):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    import openpyxl
    citas = SolicitudSecretaria.objects.filter(estado='Atendido').select_related('paciente', 'especialista').order_by('-fecha_cita')
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Reporte"
    ws.append(["#", "Paciente", "Cédula", "Especialista", "Fecha", "Hora", "Cobro Nómina"])
    for i, c in enumerate(citas, 1):
        ws.append([
            i,
            f"{c.paciente.nombre} {c.paciente.apellido}",
            c.paciente.cedula,
            c.especialista.get_full_name() or c.especialista.username if c.especialista else "-",
            c.fecha_cita.strftime("%d/%m/%Y"),
            c.hora_cita.strftime("%H:%M"),
            "Sí" if c.cobro_nomina else "No"
        ])
    proteger_exportacion_excel(wb)
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="reporte_consultas.xlsx"'
    wb.save(response)
    return response


@login_required
def exportar_reporte_csv(request):
    if not _es_admin(request.user):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    citas = SolicitudSecretaria.objects.filter(estado='Atendido').select_related('paciente', 'especialista').order_by('-fecha_cita')
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="reporte_consultas.csv"'
    writer = csv.writer(response)
    writer.writerow(fila_csv_segura(["#", "Paciente", "Cédula", "Especialista", "Fecha", "Hora", "Cobro Nómina"]))
    for i, c in enumerate(citas, 1):
        writer.writerow(fila_csv_segura([
            i,
            f"{c.paciente.nombre} {c.paciente.apellido}",
            c.paciente.cedula,
            c.especialista.get_full_name() or c.especialista.username if c.especialista else "-",
            c.fecha_cita.strftime("%d/%m/%Y"),
            c.hora_cita.strftime("%H:%M"),
            "Sí" if c.cobro_nomina else "No"
        ]))
    return response

# IMPORTAR INFORMACION DE PACIENTES EXCEL
@login_required
def importar_pacientes_excel(request):
    """Importa pacientes desde un archivo Excel."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    if request.method == 'POST' and request.FILES.get('archivo'):
        import openpyxl
        archivo = request.FILES['archivo']
        error_archivo = validar_archivo_excel(archivo)
        if error_archivo:
            messages.error(request, error_archivo)
            return render(request, 'ipp1/administracion/importar_pacientes.html', {'modo': 'Pacientes'})
        try:
            wb = openpyxl.load_workbook(archivo, read_only=True, data_only=True)
            ws = wb.active
            creados = 0
            errores = []
            for i, row in iterar_filas_excel(ws):
                try:
                    nombre, apellido, cedula, telefono, direccion, fecha_nac, status = (row + (None,)*7)[:7]
                    if not all([nombre, apellido, cedula, fecha_nac]):
                        errores.append(f"Fila {i}: faltan datos obligatorios")
                        continue
                    cedula_limpia = ''.join(c for c in str(cedula).strip() if c.isdigit())
                    if not (6 <= len(cedula_limpia) <= 8):
                        errores.append(f"Fila {i}: cédula inválida (6 a 8 dígitos)")
                        continue
                    if isinstance(fecha_nac, str):
                        from datetime import datetime
                        fecha_nac = datetime.strptime(fecha_nac, '%d/%m/%Y').date()
                    if Paciente.objects.filter(cedula=cedula_limpia).exists():
                        errores.append(f"Fila {i}: cédula {cedula_limpia} ya existe")
                        continue
                    Paciente.objects.create(
                        nombre=str(nombre).strip(),
                        apellido=str(apellido).strip(),
                        cedula=cedula_limpia,
                        telefono=str(telefono).strip()[:12] if telefono else None,
                        direccion=str(direccion).strip() if direccion else None,
                        fecha_nacimiento=fecha_nac,
                        status_afiliado=str(status).strip() if str(status).strip() in ('Afiliado', 'Comunidad', 'Convenio') else 'Comunidad',
                    )
                    creados += 1
                except Exception as e:
                    errores.append(f"Fila {i}: {e}")
            if creados:
                messages.success(request, f"{creados} paciente(s) importado(s) correctamente.")
            if errores:
                for err in errores[:5]:
                    messages.warning(request, err)
                if len(errores) > 5:
                    messages.warning(request, f"...y {len(errores)-5} error(es) más.")
            _registrar_log(request, f'Importó {creados} pacientes desde Excel', 'Paciente')
        except Exception as e:
            messages.error(request, f'Error al procesar el archivo: {e}')
    return render(request, 'ipp1/administracion/importar_pacientes.html', {'modo': 'Pacientes'})

# IMPORTACION DE ARCHIVOS EXCEL
@login_required
def importar_gastos_excel(request):
    """Importa gastos desde un archivo Excel (cédula, concepto, monto, fecha, factura)."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    if request.method == 'POST' and request.FILES.get('archivo'):
        import openpyxl
        archivo = request.FILES['archivo']
        error_archivo = validar_archivo_excel(archivo)
        if error_archivo:
            messages.error(request, error_archivo)
            return render(request, 'ipp1/administracion/importar_pacientes.html', {'modo': 'Gastos'})
        wb = openpyxl.load_workbook(archivo, read_only=True, data_only=True)
        ws = wb.active
        if (ws.max_row or 1) - 1 > MAX_EXCEL_ROWS:
            messages.error(request, f'El archivo supera el límite de {MAX_EXCEL_ROWS} filas.')
            return render(request, 'ipp1/administracion/importar_pacientes.html', {'modo': 'Gastos'})
        creados, errores = 0, []
        for i, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            try:
                cedula, concepto, monto, fecha, factura = (row + (None,)*5)[:5]
                if not all([cedula, concepto, monto, fecha]):
                    errores.append(f"Fila {i}: faltan datos obligatorios")
                    continue
                monto = monto_no_negativo(monto, 'El monto')
                paciente = Paciente.objects.filter(cedula=str(cedula).strip()).first()
                if not paciente:
                    errores.append(f"Fila {i}: no existe paciente con cédula {cedula}")
                    continue
                poliza = paciente.polizas.filter(estado='Activo').order_by('-fecha_creacion').first()
                if not poliza:
                    errores.append(f"Fila {i}: {cedula} no tiene póliza activa")
                    continue
                from datetime import datetime
                if isinstance(fecha, str):
                    fecha = datetime.strptime(str(fecha).strip(), '%d/%m/%Y').date()
                GastoPaciente.objects.create(
                    poliza=poliza, concepto=str(concepto).strip(),
                    monto=monto, fecha=fecha,
                    factura=str(factura).strip() if factura else None,
                )
                creados += 1
            except Exception as e:
                errores.append(f"Fila {i}: {e}")
        if creados:
            messages.success(request, f"{creados} gasto(s) importado(s) correctamente.")
        for err in errores[:5]:
            messages.warning(request, err)
        if len(errores) > 5:
            messages.warning(request, f"...y {len(errores)-5} error(es) más.")
        _registrar_log(request, f'Importó {creados} gastos desde Excel', 'GastoPaciente')
    return render(request, 'ipp1/administracion/importar_pacientes.html', {'modo': 'Gastos'})


@login_required
def importar_medicamentos_excel(request):
    """Importa medicamentos desde un archivo Excel."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists() or request.user.groups.filter(name='Especialista').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta sección.')
        return redirect('home')
    if request.method == 'POST' and request.FILES.get('archivo'):
        import openpyxl
        archivo = request.FILES['archivo']
        error_archivo = validar_archivo_excel(archivo)
        if error_archivo:
            messages.error(request, error_archivo)
            return render(request, 'ipp1/especialista/importar_medicamentos_excel.html')
        try:
            wb = openpyxl.load_workbook(archivo, read_only=True, data_only=True)
            ws = wb.active
            creados = 0
            errores = []
            for i, row in iterar_filas_excel(ws):
                try:
                    nombre, descripcion, precio, stock, lote, fecha_venc = (row + (None,)*6)[:6]
                    if not nombre:
                        errores.append(f"Fila {i}: falta el nombre del medicamento")
                        continue
                    precio = monto_no_negativo(precio, 'El precio')
                    stock = int(stock or 0)
                    if stock < 0:
                        errores.append(f"Fila {i}: el stock no puede ser negativo")
                        continue
                    if isinstance(fecha_venc, str):
                        from datetime import datetime
                        fecha_venc = datetime.strptime(str(fecha_venc).strip(), '%d/%m/%Y').date()
                    medicamento, created = Medicamento.objects.update_or_create(
                        nombre=str(nombre).strip(),
                        lote=str(lote).strip() if lote else '',
                        defaults={
                            'descripcion': str(descripcion).strip() if descripcion else '',
                            'precio': precio,
                            'cantidad_stock': stock,
                            'fecha_vencimiento': fecha_venc,
                            'activo': True,
                        }
                    )
                    creados += 1
                except Exception as e:
                    errores.append(f"Fila {i}: {e}")
            if creados:
                messages.success(request, f"{creados} medicamento(s) importado(s) correctamente.")
            for err in errores[:5]:
                messages.warning(request, err)
            if len(errores) > 5:
                messages.warning(request, f"...y {len(errores)-5} error(es) más.")
            _registrar_log(request, f'Importó {creados} medicamentos desde Excel', 'Medicamento')
        except Exception as e:
            messages.error(request, f'Error al procesar el archivo: {e}')
    return render(request, 'ipp1/especialista/importar_medicamentos_excel.html')

# IMPORTAR NOMINA (GASTOS) A POLIZA DESDE EXCEL
@login_required
def importar_nomina_poliza(request, poliza_id):
    """Importa nómina (gastos) dentro de una póliza desde Excel."""
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta sección.')
        return redirect('home')
    poliza = get_object_or_404(Poliza, id=poliza_id)
    if request.method == 'POST' and request.FILES.get('archivo'):
        import openpyxl
        archivo = request.FILES['archivo']
        error_archivo = validar_archivo_excel(archivo)
        if error_archivo:
            messages.error(request, error_archivo)
            return render(request, 'ipp1/poliza/importar_nomina.html', {'poliza': poliza})
        try:
            wb = openpyxl.load_workbook(archivo, read_only=True, data_only=True)
            ws = wb.active
            creados = 0
            errores = []
            for i, row in iterar_filas_excel(ws):
                try:
                    cedula, concepto, monto, fecha = (row + (None,)*4)[:4]
                    if not all([cedula, concepto, monto, fecha]):
                        errores.append(f"Fila {i}: faltan datos obligatorios")
                        continue
                    monto = monto_no_negativo(monto, 'El monto')
                    if isinstance(fecha, str):
                        from datetime import datetime
                        fecha = datetime.strptime(str(fecha).strip(), '%d/%m/%Y').date()
                    # Buscar familiar por cédula en esta póliza
                    familiar = Familiar.objects.filter(poliza=poliza, cedula=str(cedula).strip()).first()
                    if not familiar:
                        errores.append(f"Fila {i}: cédula {cedula} no es familiar de esta póliza")
                        continue
                    GastoPaciente.objects.create(
                        poliza=poliza,
                        concepto=str(concepto).strip(),
                        monto=monto,
                        fecha=fecha,
                        beneficiario=familiar,
                    )
                    poliza.saldo_restante -= monto
                    poliza.actualizar_estado_por_saldo()
                    poliza.save(update_fields=['saldo_restante', 'estado'])
                    creados += 1
                except Exception as e:
                    errores.append(f"Fila {i}: {e}")
            if creados:
                messages.success(request, f"{creados} registro(s) de nómina importado(s) correctamente.")
            for err in errores[:5]:
                messages.warning(request, err)
            if len(errores) > 5:
                messages.warning(request, f"...y {len(errores)-5} error(es) más.")
            _registrar_log(request, f'Importó {creados} registros de nómina en póliza {poliza.id}', 'GastoPaciente')
        except Exception as e:
            messages.error(request, f'Error al procesar el archivo: {e}')
    return render(request, 'ipp1/poliza/importar_nomina.html', {'poliza': poliza})


@login_required
def facturas_lista(request):
    """Listado de facturas generadas."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists() or request.user.groups.filter(name='Secretaria').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    facturas = Factura.objects.select_related('cita__paciente').all().order_by('-fecha_emision')
    facturadas_ids = facturas.values('cita_id')
    citas_sin_factura = SolicitudSecretaria.objects.filter(
        estado='Atendido',
    ).exclude(id__in=facturadas_ids).select_related('paciente', 'especialista').order_by('-fecha_cita', '-hora_cita')
    return render(request, 'ipp1/facturacion/facturas_lista.html', {
        'facturas': facturas,
        'citas_sin_factura': citas_sin_factura,
    })


@login_required
def factura_detalle(request, factura_id):
    """Detalle de una factura."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists() or request.user.groups.filter(name='Secretaria').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    factura = get_object_or_404(Factura, id=factura_id)
    return render(request, 'ipp1/facturacion/factura_detalle.html', {'factura': factura})


@login_required
def factura_generar(request, cita_id):
    """Genera una factura opcional para una cita atendida."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    cita = get_object_or_404(SolicitudSecretaria, id=cita_id, estado='Atendido')
    if hasattr(cita, 'factura'):
        messages.info(request, "Esta cita ya tiene una factura.")
        return redirect('factura_detalle', factura_id=cita.factura.id)
    form = FacturaGenerarForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        # subtotal e IVA se calculan en el servidor: no se confía en campos hidden.
        subtotal = cita.costo_consulta or Decimal('0.00')
        iva_monto = Decimal('0.00')
        factura = Factura.objects.create(
            cita=cita,
            paciente_nombre=f"{cita.paciente.nombre} {cita.paciente.apellido}",
            paciente_cedula=cita.paciente.cedula,
            especialista_nombre=cita.especialista.get_full_name() or cita.especialista.username if cita.especialista else '',
            descripcion=form.cleaned_data['descripcion'],
            subtotal=subtotal,
            iva=iva_monto,
            total=subtotal,
        )
        _registrar_log(request, f'Generó factura {factura.numero_factura} para cita {cita.id}', 'Factura', factura.id)
        messages.success(request, f"Factura {factura.numero_factura} generada.")
        return redirect('factura_detalle', factura_id=factura.id)
    elif request.method == 'POST':
        for errores in form.errors.values():
            messages.error(request, errores[0])
    return render(request, 'ipp1/facturacion/factura_generar.html', {
        'cita': cita,
        'form': form,
    })


@login_required
def historia_clinica_print(request, paciente_id):
    """Vista imprimible de la historia clínica del paciente."""
    if not _puede_ver_historia_clinica(request.user):
        messages.error(request, 'No tienes permisos para ver la historia clínica.')
        return redirect('home')
    paciente = get_object_or_404(Paciente, id=paciente_id)
    citas = SolicitudSecretaria.objects.filter(paciente=paciente).select_related('especialista').order_by('-fecha_cita', '-hora_cita')
    laboratorios = SolicitudLaboratorio.objects.filter(paciente=paciente).order_by('-fecha_solicitud')
    recetas = Receta.objects.filter(cita__paciente=paciente).select_related('medicamento', 'cita__especialista').order_by('-fecha_prescrita')
    return render(request, 'ipp1/compartidos/historia_clinica_print.html', {
        'paciente': paciente,
        'citas': citas,
        'laboratorios': laboratorios,
        'recetas': recetas,
    })


#  EXPORTAR HISTORIA CLINICA A EXCEL
_ROLES_HISTORIA_CLINICA = ['Administracion', 'Secretaria', 'Medico', 'Odontologo', 'Especialista']


def _puede_ver_historia_clinica(user):
    return user.is_superuser or user.groups.filter(name__in=_ROLES_HISTORIA_CLINICA).exists()


@login_required
def historia_clinica_exportar(request, paciente_id):
    """Descarga la historia clinica del paciente como documento Excel (.xlsx).

    Mismas secciones que la ficha imprimible: datos del paciente, consultas,
    recetas y examenes de laboratorio.
    """
    if not _puede_ver_historia_clinica(request.user):
        messages.error(request, 'No tienes permisos para ver la historia clínica.')
        return redirect('home')

    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    paciente = get_object_or_404(Paciente, id=paciente_id)
    citas = (
        SolicitudSecretaria.objects.filter(paciente=paciente)
        .select_related('especialista')
        .order_by('-fecha_cita', '-hora_cita')
    )
    recetas = (
        Receta.objects.filter(cita__paciente=paciente)
        .select_related('medicamento', 'cita__especialista')
        .order_by('-fecha_prescrita')
    )
    laboratorios = SolicitudLaboratorio.objects.filter(paciente=paciente).order_by('-fecha_solicitud')

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="2C6E9C", end_color="2C6E9C", fill_type="solid")
    title_font = Font(bold=True, size=14, color="2C6E9C")

    wb = openpyxl.Workbook()

    def _encabezados(ws, headers):
        for col, h in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=h)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal='center')

    # HOJA 1: DATOS DEL PACIENTE
    ws1 = wb.active
    ws1.title = "Datos del Paciente"
    ws1["A1"] = "Historia Clínica — IPP-IUTAG"
    ws1["A1"].font = title_font
    ws1["A2"] = "Fecha de emisión:"
    ws1["B2"] = now().strftime("%d/%m/%Y %H:%M")

    datos = [
        ("Nombre", f"{paciente.nombre} {paciente.apellido}"),
        ("Cédula", paciente.cedula),
        ("Código de afiliado", paciente.codigo_afiliado or "—"),
        ("Teléfono", paciente.telefono or "—"),
        ("Dirección", paciente.direccion or "—"),
        ("Fecha de nacimiento", paciente.fecha_nacimiento.strftime("%d/%m/%Y") if paciente.fecha_nacimiento else "—"),
        ("Status del afiliado", paciente.status_afiliado),
        ("Categoría del afiliado", paciente.categoria_afiliado or "—"),
        ("Saldo del plan de salud", float(paciente.saldo_plan_salud)),
    ]
    fila = 4
    for etiqueta, valor in datos:
        ws1.cell(row=fila, column=1, value=etiqueta).font = Font(bold=True)
        ws1.cell(row=fila, column=2, value=valor)
        fila += 1
    ws1.column_dimensions['A'].width = 24
    ws1.column_dimensions['B'].width = 45

    # HOJA 2: CONSULTAS
    ws2 = wb.create_sheet("Consultas")
    _encabezados(ws2, ["Fecha", "Hora", "Especialista", "Motivo / Diagnóstico", "Estado", "Costo"])
    fila = 2
    for c in citas:
        especialista = "—"
        if c.especialista:
            especialista = c.especialista.get_full_name() or c.especialista.username
        ws2.cell(row=fila, column=1, value=c.fecha_cita.strftime("%d/%m/%Y") if c.fecha_cita else "—")
        ws2.cell(row=fila, column=2, value=c.hora_cita.strftime("%H:%M") if c.hora_cita else "—")
        ws2.cell(row=fila, column=3, value=especialista)
        ws2.cell(row=fila, column=4, value=c.motivo_consulta or "—")
        ws2.cell(row=fila, column=5, value=c.estado)
        ws2.cell(row=fila, column=6, value=float(c.costo_consulta) if c.costo_consulta else 0)
        fila += 1
    if fila == 2:
        ws2.cell(row=2, column=1, value="Sin consultas registradas.")
    for col, ancho in zip("ABCDEF", [14, 8, 28, 45, 14, 12]):
        ws2.column_dimensions[col].width = ancho

    # HOJA 3: RECETAS
    ws3 = wb.create_sheet("Recetas")
    _encabezados(ws3, ["Fecha", "Medicamento", "Cantidad", "Dosis", "Duración", "Indicaciones"])
    fila = 2
    for r in recetas:
        ws3.cell(row=fila, column=1, value=r.fecha_prescrita.strftime("%d/%m/%Y") if r.fecha_prescrita else "—")
        ws3.cell(row=fila, column=2, value=r.medicamento.nombre if r.medicamento else "—")
        ws3.cell(row=fila, column=3, value=r.cantidad)
        ws3.cell(row=fila, column=4, value=r.dosis or "—")
        ws3.cell(row=fila, column=5, value=r.duracion or "—")
        ws3.cell(row=fila, column=6, value=r.indicaciones or "—")
        fila += 1
    if fila == 2:
        ws3.cell(row=2, column=1, value="Sin recetas registradas.")
    for col, ancho in zip("ABCDEF", [14, 28, 10, 24, 16, 45]):
        ws3.column_dimensions[col].width = ancho

    # HOJA 4: EXAMENES DE LABORATORIO
    ws4 = wb.create_sheet("Laboratorio")
    _encabezados(ws4, ["Fecha", "Examen", "Resultado", "Estado", "Bioanalista", "Costo"])
    fila = 2
    for lab in laboratorios:
        ws4.cell(row=fila, column=1, value=lab.fecha_solicitud.strftime("%d/%m/%Y") if lab.fecha_solicitud else "—")
        ws4.cell(row=fila, column=2, value=lab.prueba_laboratorio or "—")
        ws4.cell(row=fila, column=3, value=lab.resultado or "Pendiente")
        ws4.cell(row=fila, column=4, value=lab.estado)
        ws4.cell(row=fila, column=5, value=lab.bioanalista or "—")
        ws4.cell(row=fila, column=6, value=float(lab.costo) if lab.costo else 0)
        fila += 1
    if fila == 2:
        ws4.cell(row=2, column=1, value="Sin exámenes registrados.")
    for col, ancho in zip("ABCDEF", [14, 28, 40, 16, 22, 12]):
        ws4.column_dimensions[col].width = ancho

    _registrar_log(
        request,
        f'Extrajo el documento de historia clínica de {paciente.nombre} {paciente.apellido}',
        'Paciente',
        paciente.id,
    )

    # NOMBRE DE ARCHIVO SEGURO: SOLO LETRAS, NUMEROS, GUION Y GUION BAJO
    slug = re.sub(r'[^A-Za-z0-9_-]+', '_', f"{paciente.cedula}_{paciente.apellido}").strip('_')
    filename = f"historia_clinica_{slug or paciente.id}.xlsx"

    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    proteger_exportacion_excel(wb)
    wb.save(response)
    return response


#  EDITAR / DESACTIVAR PACIENTE 
@login_required
def editar_paciente(request, paciente_id):
    if not (request.user.is_superuser or request.user.groups.filter(name='Secretaria').exists() or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, "Acceso denegado.")
        return redirect('home')
    paciente = get_object_or_404(Paciente, id=paciente_id)
    if request.method == 'POST':
        form = PacienteForm(request.POST, instance=paciente)
        if form.is_valid():
            form.save()
            _registrar_log(request, f'Editó paciente {paciente.nombre} {paciente.apellido}', 'Paciente', paciente.id)
            messages.success(request, 'Paciente actualizado exitosamente.')
            if request.user.groups.filter(name='Secretaria').exists():
                return redirect('registrar_paciente')
            return redirect('detalle_paciente', paciente_id=paciente.id)
    else:
        form = PacienteForm(instance=paciente)
    return render(request, 'ipp1/compartidos/editar_paciente.html', {'form': form, 'paciente': paciente})


@login_required
@require_POST
def desactivar_paciente(request, paciente_id):
    # El rol Póliza es de solo lectura: no puede desactivar pacientes.
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Secretaria', 'Administracion']).exists()):
        messages.error(request, "Acceso denegado.")
        return redirect('home')
    paciente = get_object_or_404(Paciente, id=paciente_id)
    _registrar_log(request, f'Desactivó paciente {paciente.nombre} {paciente.apellido} ({paciente.cedula})', 'Paciente', paciente.id)
    paciente.activo = False
    paciente.save()
    messages.success(request, f"Paciente {paciente.nombre} {paciente.apellido} desactivado.")
    if request.user.groups.filter(name='Administracion').exists() and not request.user.groups.filter(name='Secretaria').exists():
        return redirect('saldos_admin')
    return redirect('registrar_paciente')


#  PAGOS / FACTURACIÓN 
@login_required
def marcar_factura_pagada(request, factura_id):
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists() or request.user.groups.filter(name='Secretaria').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    factura = get_object_or_404(Factura, id=factura_id)
    form = MarcarPagoForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        # ChoiceField solo acepta los valores declarados en Factura.METODO_PAGO_CHOICES.
        metodo = form.cleaned_data['metodo_pago']
        factura.pagada = True
        factura.metodo_pago = metodo
        factura.fecha_pago = now()
        factura.save()
        _registrar_log(request, f'Registró pago de {factura.numero_factura} ({metodo})', 'Factura', factura.id)
        messages.success(request, f"Pago registrado para {factura.numero_factura}.")
        return redirect('factura_detalle', factura_id=factura.id)
    elif request.method == 'POST':
        for errores in form.errors.values():
            messages.error(request, errores[0])
    return render(request, 'ipp1/facturacion/marcar_pagada.html', {
        'factura': factura,
        'form': form,
    })


@login_required
def recibo_factura(request, factura_id):
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists() or request.user.groups.filter(name='Secretaria').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    factura = get_object_or_404(Factura, id=factura_id)
    return render(request, 'ipp1/facturacion/recibo_factura.html', {'factura': factura})


@login_required
def reporte_caja(request):
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists() or request.user.groups.filter(name__in=['Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    from datetime import datetime, time as dtime
    from django.utils.timezone import make_aware
    hoy = localdate()
    fecha_str = request.GET.get('fecha', '')
    if fecha_str:
        try:
            fecha_filtro = datetime.strptime(fecha_str, '%Y-%m-%d').date()
        except ValueError:
            fecha_filtro = hoy
    else:
        fecha_filtro = hoy
    # Rango en hora local de Caracas (no UTC) para no desplazar pagos de última hora
    inicio_dia = make_aware(datetime.combine(fecha_filtro, dtime.min))
    fin_dia = make_aware(datetime.combine(fecha_filtro, dtime.max))
    facturas = Factura.objects.filter(pagada=True, fecha_pago__range=(inicio_dia, fin_dia)).order_by('fecha_pago')
    totales = facturas.aggregate(
        total_efectivo=Sum('total', filter=Q(metodo_pago='Efectivo')),
        total_debito=Sum('total', filter=Q(metodo_pago='Tarjeta Débito')),
        total_credito=Sum('total', filter=Q(metodo_pago='Tarjeta Crédito')),
        total_transferencia=Sum('total', filter=Q(metodo_pago='Transferencia')),
        total_otro=Sum('total', filter=Q(metodo_pago='Otro')),
        total_dia=Sum('total'),
    )
    for clave in totales:
        totales[clave] = totales[clave] or 0
    return render(request, 'ipp1/administracion/reporte_caja.html', {
        'facturas': facturas,
        'fecha': fecha_filtro,
        'total_efectivo': totales['total_efectivo'],
        'total_debito': totales['total_debito'],
        'total_credito': totales['total_credito'],
        'total_transferencia': totales['total_transferencia'],
        'total_otro': totales['total_otro'],
        'total_dia': totales['total_dia'],
    })


# RECETAS
@login_required
def receta_crear(request, cita_id):
    if not (request.user.is_superuser or request.user.groups.filter(name='Medico').exists() or request.user.groups.filter(name='Odontologo').exists() or request.user.groups.filter(name='Especialista').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    cita = get_object_or_404(SolicitudSecretaria, id=cita_id, estado='Atendido')
    if cita.especialista and cita.especialista != request.user and not request.user.is_superuser:
        messages.error(request, "Esta cita no te pertenece.")
        return redirect('home')
    laboratorios_pendientes = SolicitudLaboratorio.objects.filter(
        paciente=cita.paciente
    ).select_related('examen').order_by('-fecha_solicitud')
    def _ctx(form):
        return {'form': form, 'cita': cita, 'laboratorios_pendientes': laboratorios_pendientes}
    if request.method == 'POST':
        form = RecetaForm(request.POST)
        if form.is_valid():
            medicamento = form.cleaned_data.get('medicamento')
            cantidad = form.cleaned_data.get('cantidad')
            if medicamento and medicamento.cantidad_stock <= 0:
                messages.error(request, f'Sin stock de {medicamento.nombre}. No se puede registrar la receta.')
                return render(request, 'ipp1/especialista/receta_crear.html', _ctx(form))
            if medicamento and cantidad and cantidad > medicamento.cantidad_stock:
                messages.error(request, f'Stock insuficiente de {medicamento.nombre}: disponible {medicamento.cantidad_stock}.')
                return render(request, 'ipp1/especialista/receta_crear.html', _ctx(form))
            receta = form.save(commit=False)
            receta.cita = cita
            with transaction.atomic():
                receta.save()
                if medicamento:
                    Medicamento.objects.filter(pk=medicamento.pk).update(
                        cantidad_stock=Greatest(F('cantidad_stock') - cantidad, 0)
                    )
            _registrar_log(request, f'Creó receta para {cita.paciente}', 'Receta', receta.id)
            messages.success(request, "Receta registrada exitosamente.")
            return redirect('receta_print', receta_id=receta.id)
        return render(request, 'ipp1/especialista/receta_crear.html', _ctx(form))
    else:
        form = RecetaForm()
    return render(request, 'ipp1/especialista/receta_crear.html', _ctx(form))


@login_required
def receta_print(request, receta_id):
    """Vista imprimible de una receta médica."""
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Medico', 'Odontologo', 'Especialista', 'Secretaria', 'Administracion']).exists()):
        messages.error(request, 'No tienes permisos para ver esta receta.')
        return redirect('home')
    receta = get_object_or_404(Receta.objects.select_related('cita__paciente', 'cita__especialista', 'medicamento'), id=receta_id)
    if not request.user.is_superuser and receta.cita.especialista != request.user:
        messages.error(request, 'Esta receta no le pertenece.')
        return redirect('home')
    return render(request, 'ipp1/especialista/receta_print.html', {
        'receta': receta,
    })


# VISTAS COMPARTIDAS
@login_required
def estado_poliza_paciente(request, paciente_id):
    """Vista compartida Secretaría/Póliza: estado de póliza del paciente."""
    if not (request.user.is_superuser
            or request.user.groups.filter(name__in=['Administracion', 'Secretaria']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')
    paciente = get_object_or_404(Paciente, id=paciente_id)
    poliza = Poliza.objects.filter(paciente=paciente).select_related('plan').first()
    total_gastado = 0
    gastos_recientes = []
    if poliza:
        gastos_recientes = poliza.gastos.all().order_by('-fecha')[:10]
        total_gastado = poliza.gastos.aggregate(total=Sum('monto'))['total'] or 0
    return render(request, 'ipp1/compartidos/estado_poliza_paciente.html', {
        'paciente': paciente,
        'poliza': poliza,
        'total_gastado': total_gastado,
        'gastos_recientes': gastos_recientes,
    })



# VISTA GASTOS POR PACIENTE (ADMIN)
@login_required
def gastos_por_paciente(request):
    """Gastos detallados por paciente accesible desde Admin y Póliza."""
    if not (request.user.is_superuser
            or request.user.groups.filter(name__in=['Administracion', 'Secretaria']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')

    q = request.GET.get('q', '').strip()
    pacientes = Paciente.objects.filter(activo=True).order_by('apellido')
    if q:
        pacientes = pacientes.filter(
            Q(nombre__icontains=q) | Q(apellido__icontains=q) | Q(cedula__icontains=q)
        )

    gastos_por_paciente = GastoPaciente.objects.filter(
        poliza__paciente__activo=True
    ).values('poliza__paciente__id').annotate(total=Sum('monto'))

    citas_por_paciente = SolicitudSecretaria.objects.filter(
        paciente__activo=True, estado='Atendido', costo_consulta__gt=0
    ).values('paciente__id').annotate(
        total_costo=Sum('costo_consulta'),
        total_medico=Sum('monto_medico'),
        total_admin=Sum('monto_admin'),
    )

    polizas_activas = {
        p.paciente_id: p
        for p in Poliza.objects.filter(paciente__activo=True, estado='Activo')
    }

    gastos_map = {g['poliza__paciente__id']: g['total'] or 0 for g in gastos_por_paciente}
    citas_map = {c['paciente__id']: c for c in citas_por_paciente}

    data = []
    for p in pacientes:
        gastos_poliza = gastos_map.get(p.id, 0)
        cita = citas_map.get(p.id, {})
        citas_pagadas = cita.get('total_costo', 0) or 0
        total_medico = cita.get('total_medico', 0) or 0
        total_admin = cita.get('total_admin', 0) or 0
        total_gastado = gastos_poliza + citas_pagadas
        poliza_activa = polizas_activas.get(p.id)
        saldo = poliza_activa.saldo_restante if poliza_activa else 0

        if total_gastado > 0 or poliza_activa:
            data.append({
                'paciente': p,
                'total_gastado': total_gastado,
                'total_medico': total_medico,
                'total_admin': total_admin,
                'gastos_poliza': gastos_poliza,
                'citas_pagadas': citas_pagadas,
                'poliza_activa': poliza_activa,
                'saldo': saldo,
            })

    total_global = sum(d['total_gastado'] for d in data)
    return render(request, 'ipp1/administracion/gastos_por_paciente.html', {
        'data': data,
        'q': q,
        'total_global': total_global,
    })

# VISUALIZACIÓN CRUZADA: GASTOS POR AFILIADO
@login_required
def resumen_afiliados(request):
    """Cross-module spending visualization — Admin and Póliza."""
    if not (request.user.is_superuser
            or request.user.groups.filter(name__in=['Administracion', 'Secretaria', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')

    afiliados = Paciente.objects.filter(status_afiliado='Afiliado', activo=True).order_by('apellido')

    gastos_por_paciente = GastoPaciente.objects.filter(
        poliza__paciente__status_afiliado='Afiliado', poliza__paciente__activo=True
    ).values('poliza__paciente__id').annotate(total=Sum('monto'))

    citas_por_paciente = SolicitudSecretaria.objects.filter(
        paciente__status_afiliado='Afiliado', paciente__activo=True, estado='Atendido'
    ).values('paciente__id').annotate(
        total_costo=Sum('costo_consulta'),
    )

    citas_cubiertas = SolicitudSecretaria.objects.filter(
        paciente__status_afiliado='Afiliado', paciente__activo=True,
        estado='Atendido', cubierto_por_poliza=True,
        fecha_cita__year=localdate().year
    ).values('paciente__id').annotate(count=Count('id'))

    polizas_map = {}
    for pol in Poliza.objects.filter(
        paciente__status_afiliado='Afiliado', paciente__activo=True
    ).select_related('plan'):
        polizas_map[pol.paciente_id] = pol

    gastos_map = {g['poliza__paciente__id']: g['total'] or 0 for g in gastos_por_paciente}
    citas_map = {c['paciente__id']: c['total_costo'] or 0 for c in citas_por_paciente}
    cubiertas_map = {c['paciente__id']: c['count'] for c in citas_cubiertas}

    data = []
    for p in afiliados:
        poliza = polizas_map.get(p.id)
        gastos_poliza = gastos_map.get(p.id, 0)
        citas_totales = citas_map.get(p.id, 0)
        citas_usadas = cubiertas_map.get(p.id, 0)
        data.append({
            'paciente': p,
            'poliza': poliza,
            'gastos_poliza': gastos_poliza,
            'citas_totales': citas_totales,
            'citas_usadas': citas_usadas,
            'saldo_poliza': poliza.saldo_restante if poliza else 0,
        })

    return render(request, 'ipp1/administracion/resumen_afiliados.html', {
        'data': data,
        'total_afiliados': afiliados.count(),
    })

# EXPORTAR GASTOS A EXCEL
@login_required
def exportar_gastos_excel(request):
    """Export a comprehensive Excel with spending by patient/consultation/doctor."""
    if not (request.user.is_superuser or request.user.groups.filter(name__in=['Administracion', 'Poliza', 'Póliza']).exists()):
        messages.error(request, 'No tienes permisos para acceder a esta seccion.')
        return redirect('home')

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()

    # Hoja 1: Gastos por Paciente
    ws1 = wb.active
    ws1.title = "Gastos por Paciente"
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="2C6E9C", end_color="2C6E9C", fill_type="solid")
    headers = ['Paciente', 'Cédula', 'Status', 'Gastos Póliza', 'Citas Pagadas', 'Total Gastado', 'Saldo Póliza']
    for col, h in enumerate(headers, 1):
        cell = ws1.cell(row=1, column=col, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center')

    gastos_data = GastoPaciente.objects.filter(
        poliza__paciente__activo=True
    ).values('poliza__paciente__id').annotate(total=Sum('monto'))
    gastos_map = {g['poliza__paciente__id']: g['total'] or 0 for g in gastos_data}

    citas_data = SolicitudSecretaria.objects.filter(
        paciente__activo=True, estado='Atendido', costo_consulta__gt=0
    ).values('paciente__id').annotate(total=Sum('costo_consulta'))
    citas_map = {c['paciente__id']: c['total'] or 0 for c in citas_data}

    polizas_map = {
        p.paciente_id: p
        for p in Poliza.objects.filter(paciente__activo=True)
    }

    row = 2
    for p in Paciente.objects.filter(activo=True).order_by('apellido'):
        gp = gastos_map.get(p.id, 0)
        cp = citas_map.get(p.id, 0)
        poliza = polizas_map.get(p.id)
        saldo = poliza.saldo_restante if poliza else 0
        ws1.cell(row=row, column=1, value=f"{p.nombre} {p.apellido}")
        ws1.cell(row=row, column=2, value=p.cedula)
        ws1.cell(row=row, column=3, value=p.status_afiliado)
        ws1.cell(row=row, column=4, value=float(gp))
        ws1.cell(row=row, column=5, value=float(cp))
        ws1.cell(row=row, column=6, value=float(gp + cp))
        ws1.cell(row=row, column=7, value=float(saldo))
        row += 1

    # Hoja 2: Consultas con cobro nómina
    ws2 = wb.create_sheet("Cobro Nómina")
    headers2 = ['Paciente', 'Especialista', 'Fecha', 'Costo', 'Médico', 'Admin', 'Cobro Nómina']
    for col, h in enumerate(headers2, 1):
        cell = ws2.cell(row=1, column=col, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center')

    row = 2
    for c in SolicitudSecretaria.objects.filter(estado='Atendido').select_related('paciente', 'especialista').order_by('-fecha_cita'):
        ws2.cell(row=row, column=1, value=f"{c.paciente.nombre} {c.paciente.apellido}")
        ws2.cell(row=row, column=2, value=c.especialista.get_full_name() or c.especialista.username if c.especialista else '-')
        ws2.cell(row=row, column=3, value=c.fecha_cita.strftime('%d/%m/%Y'))
        ws2.cell(row=row, column=4, value=float(c.costo_consulta))
        ws2.cell(row=row, column=5, value=float(c.monto_medico))
        ws2.cell(row=row, column=6, value=float(c.monto_admin))
        ws2.cell(row=row, column=7, value='Sí' if c.cobro_nomina else 'No')
        row += 1

    ws2.column_dimensions['A'].width = 30
    ws2.column_dimensions['B'].width = 30
    ws2.column_dimensions['C'].width = 15

    for ws in [ws1]:
        ws.column_dimensions['A'].width = 35
        ws.column_dimensions['B'].width = 12
        ws.column_dimensions['C'].width = 14
        ws.column_dimensions['D'].width = 16
        ws.column_dimensions['E'].width = 16
        ws.column_dimensions['F'].width = 16
        ws.column_dimensions['G'].width = 14

    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = 'attachment; filename=gastos_completos.xlsx'
    proteger_exportacion_excel(wb)
    wb.save(response)
    return response


@login_required
def exportar_pacientes_seleccionados(request):
    #  if not _es_admin(request.user) and not request.user.groups.filter(name='Secretaria').exists():
    if not _es_admin(request.user):
        messages.error(request, 'No tienes permisos para acceder a esta sección.')
        return redirect('home')
    import openpyxl
    ids = request.GET.get('ids', '')
    if not ids:
        messages.warning(request, "No seleccionaste pacientes.")
        referer = request.META.get('HTTP_REFERER', '')
        if referer.startswith(request.build_absolute_uri('/')):
            return redirect(referer)
        return redirect('registrar_paciente')
    id_list = [int(x) for x in ids.split(',') if x.isdigit()]
    pacientes = Paciente.objects.filter(id__in=id_list).order_by('apellido')
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Pacientes Seleccionados"
    ws.append(['Código', 'Nombre', 'Cédula', 'Teléfono', 'Status', 'Categoría', 'Saldo'])
    for p in pacientes:
        ws.append([
            p.codigo_afiliado or '',
            f"{p.nombre} {p.apellido}",
            p.cedula,
            p.telefono or '',
            p.status_afiliado,
            p.categoria_afiliado,
            float(p.saldo_plan_salud),
        ])
    ws.column_dimensions['A'].width = 20
    ws.column_dimensions['B'].width = 35
    ws.column_dimensions['C'].width = 12
    ws.column_dimensions['D'].width = 14
    ws.column_dimensions['E'].width = 14
    ws.column_dimensions['F'].width = 14
    ws.column_dimensions['G'].width = 12
    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = 'attachment; filename=pacientes_seleccionados.xlsx'
    proteger_exportacion_excel(wb)
    wb.save(response)
    return response

# ACTIVAR DESACTIVAR
@login_required
@require_POST
def toggle_paciente(request, paciente_id):
    """Activa o desactiva un paciente."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, 'No tienes permisos.')
        return redirect('home')
    
    paciente = get_object_or_404(Paciente, id=paciente_id)
    paciente.activo = not paciente.activo
    paciente.save()
    
    estado = "activado" if paciente.activo else "desactivado"
    _registrar_log(request, f'{"Activó" if paciente.activo else "Desactivó"} paciente {paciente.nombre} {paciente.apellido}', 'Paciente', paciente.id)
    messages.success(request, f'Paciente {paciente.nombre} {paciente.apellido} ha sido {estado}.')
    return redirect('saldos_admin')

# GESTIÓN DE BLOQUEOS DE CUENTA (DESBLOQUEO)
@login_required
def gestion_bloqueos(request):
    """Listado de usuarios bloqueados por django-axes con opción de desbloqueo."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta sección.')
        return redirect('home')

    from django.conf import settings
    failure_limit = getattr(settings, 'AXES_FAILURE_LIMIT', 3)
    bloqueados = AccessAttempt.objects.filter(
        failures_since_start__gte=failure_limit
    ).order_by('-failures_since_start')

    form = GestionBloqueosForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        username = form.cleaned_data['username']
        AccessAttempt.objects.filter(username=username).update(failures_since_start=0)
        # Si el bloqueo vino de 3 códigos fallidos, la cuenta queda inactiva;
        # el desbloqueo del administrador también la reactiva.
        User.objects.filter(username=username).update(is_active=True)
        _registrar_log(request, f'Desbloqueó y reactivó cuenta {username}', 'User')
        messages.success(
            request,
            f'Cuenta de "{username}" desbloqueada y reactivada exitosamente.',
        )
        return redirect('gestion_bloqueos')
    elif request.method == 'POST':
        for error in form.errors.values():
            messages.error(request, error[0])

    return render(request, 'ipp1/administracion/gestion_bloqueos.html', {
        'bloqueados': bloqueados,
        'form': form,
    })

# LABORATORIO
@login_required
def resultados_laboratorio(request):
    """Lista de exámenes de laboratorio ya procesados con sus resultados."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Laboratorio').exists()):
        messages.error(request, 'No tienes permisos.')
        return redirect('home')
    
    q = request.GET.get('q', '').strip()
    resultados = SolicitudLaboratorio.objects.filter(
        estado='Procesado'
    ).select_related('paciente').order_by('-fecha_procesamiento')
    
    if q:
        resultados = resultados.filter(
            Q(paciente__nombre__icontains=q) | 
            Q(paciente__apellido__icontains=q) | 
            Q(paciente__cedula__icontains=q) |
            Q(prueba_laboratorio__icontains=q)
        )
    
    paginator = Paginator(resultados, 15)
    page = request.GET.get('page', 1)
    resultados = paginator.get_page(page)
    
    return render(request, 'ipp1/laboratorio/resultados_lab.html', {
        'resultados': resultados,
        'q': q,
    })

# CATALOGO EXAMENES
@login_required
def catalogo_examenes(request):
    """Catálogo de exámenes de laboratorio con CRUD."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Laboratorio').exists()):
        messages.error(request, 'No tienes permisos.')
        return redirect('home')

    if request.method == 'POST':
        accion = request.POST.get('accion')
        examen = None
        if accion in ('editar', 'desactivar', 'eliminar'):
            examen_id = request.POST.get('examen_id', '')
            if not str(examen_id).isdigit():
                raise Http404('Examen no encontrado.')
            examen = get_object_or_404(ExamenLaboratorio, id=examen_id)

        if accion in ('crear', 'editar'):
            form = ExamenLaboratorioForm(request.POST, instance=examen)
            if form.is_valid():
                examen = form.save()
                if accion == 'crear':
                    _registrar_log(request, f'Creó examen {examen.nombre}', 'ExamenLaboratorio', examen.id)
                    messages.success(request, f'Examen "{examen.nombre}" creado correctamente.')
                else:
                    _registrar_log(request, f'Editó examen {examen.nombre}', 'ExamenLaboratorio', examen.id)
                    messages.success(request, f'Examen "{examen.nombre}" actualizado.')
                return redirect('catalogo_examenes')
            for errores in form.errors.values():
                messages.error(request, errores[0])
        elif accion == 'desactivar':
            examen.activo = False
            examen.save()
            _registrar_log(request, f'Desactivó examen {examen.nombre}', 'ExamenLaboratorio', examen.id)
            messages.success(request, f'Examen "{examen.nombre}" desactivado.')
        elif accion == 'eliminar':
            nombre = examen.nombre
            examen.delete()
            _registrar_log(request, f'Eliminó examen {nombre}', 'ExamenLaboratorio', None)
            messages.success(request, f'Examen "{nombre}" eliminado.')
            return redirect('catalogo_examenes')
        else:
            messages.error(request, 'Acción no válida.')

    q = request.GET.get('q', '').strip()
    examenes = ExamenLaboratorio.objects.all()
    if q:
        examenes = examenes.filter(
            Q(nombre__icontains=q) |
            Q(descripcion__icontains=q)
        )

    paginator = Paginator(examenes, 15)
    page = request.GET.get('page', 1)
    examenes = paginator.get_page(page)

    return render(request, 'ipp1/laboratorio/catalogo_examenes.html', {
        'examenes': examenes,
        'q': q,
    })


def _is_safe_redirect_url(url, allowed_hosts=None, require_https=False):
    """
    Verifica que la URL de redireccionamiento sea interna y segura.

    Se usa la implementacion de Django en vez de una comprobacion artesanal:
    la version anterior aceptaba '/\\evil.com' (los navegadores lo tratan como
    '//evil.com') y cualquier cadena relativa sin validar.
    """
    if not url:
        return False
    hosts = allowed_hosts if allowed_hosts is not None else settings.ALLOWED_HOSTS
    return url_has_allowed_host_and_scheme(
        url=url,
        allowed_hosts=hosts,
        require_https=require_https,
    )

# IMPORTAR CATALOGO DE EXAMENES
@login_required
def importar_catalogo_examenes(request):
    """Importa el catalogo de examenes desde un archivo Excel (.xlsx/.xlsm)."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Laboratorio').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta sección.')
        return redirect('home')

    if request.method == 'POST':
        archivo = request.FILES.get('archivo')
        error_archivo = validar_archivo_excel(archivo, extensiones=('.xlsx', '.xlsm'))
        if error_archivo:
            messages.error(request, error_archivo)
            return redirect('importar_catalogo_examenes')

        import openpyxl
        from decimal import InvalidOperation

        creados = 0
        actualizados = 0
        errores = []
        wb = None

        try:
            wb = openpyxl.load_workbook(archivo, read_only=True, data_only=True)
            ws = wb.active
            if (ws.max_row or 1) - 1 > MAX_EXCEL_ROWS:
                messages.error(request, f'El archivo supera el límite de {MAX_EXCEL_ROWS} filas.')
                return redirect('importar_catalogo_examenes')
            filas = ws.iter_rows(values_only=True)
            encabezados = next(filas, None)

            if not encabezados:
                messages.error(request, 'El archivo está vacío.')
                return redirect('importar_catalogo_examenes')

            def normalizar(valor):
                texto = str(valor or '').strip().lower()
                return (texto.replace('á', 'a').replace('é', 'e')
                             .replace('í', 'i').replace('ó', 'o')
                             .replace('ú', 'u').replace('ñ', 'n'))

            columnas = {}
            for indice, encabezado in enumerate(encabezados):
                columnas.setdefault(normalizar(encabezado), indice)

            col_nombre = columnas.get('nombre', columnas.get('examen'))
            col_costo = columnas.get('costo base', columnas.get('costo'))
            col_desc = columnas.get('descripcion')
            col_estado = columnas.get('estado')

            if col_nombre is None or col_costo is None:
                messages.error(
                    request,
                    'El Excel debe tener las columnas "Nombre" y "Costo Base".'
                )
                return redirect('importar_catalogo_examenes')

            for numero_fila, fila in enumerate(filas, start=2):
                if not any(valor is not None and str(valor).strip() != '' for valor in fila):
                    continue

                try:
                    def celda(indice):
                        if indice is None or indice >= len(fila):
                            return None
                        return fila[indice]

                    nombre = str(celda(col_nombre) or '').strip()
                    if not nombre:
                        errores.append(f'Fila {numero_fila}: falta el nombre del examen.')
                        continue

                    costo_crudo = celda(col_costo)
                    try:
                        costo = monto_no_negativo(
                            str(costo_crudo).replace(',', '.').strip() if costo_crudo not in (None, '') else '0',
                            'El costo',
                        )
                    except ValueError as error:
                        mensaje_costo = str(error)
                        if 'no puede ser negativo' in mensaje_costo:
                            errores.append(f'Fila {numero_fila}: el costo no puede ser negativo.')
                        else:
                            errores.append(f'Fila {numero_fila}: costo inválido.')
                        continue

                    descripcion = str(celda(col_desc) or '').strip()
                    estado = str(celda(col_estado) or 'Activo').strip().lower()
                    activo = estado not in ('inactivo', 'no', '0', 'false')

                    examen = ExamenLaboratorio.objects.filter(
                        nombre__iexact=nombre
                    ).first()

                    if examen:
                        examen.descripcion = descripcion
                        examen.costo = costo
                        examen.activo = activo
                        examen.save(update_fields=['descripcion', 'costo', 'activo'])
                        actualizados += 1
                    else:
                        ExamenLaboratorio.objects.create(
                            nombre=nombre,
                            descripcion=descripcion,
                            costo=costo,
                            activo=activo,
                        )
                        creados += 1

                except (InvalidOperation, ValueError, TypeError):
                    errores.append(f'Fila {numero_fila}: costo inválido.')
                except Exception as exc:
                    errores.append(f'Fila {numero_fila}: {exc}')

            if creados or actualizados:
                messages.success(
                    request,
                    f'Importación completada: {creados} creado(s) y '
                    f'{actualizados} actualizado(s).'
                )

            for error in errores[:5]:
                messages.warning(request, error)

            if len(errores) > 5:
                messages.warning(request, f'...y {len(errores) - 5} error(es) más.')

            _registrar_log(
                request,
                f'Importó catálogo de exámenes ({creados} creados, {actualizados} actualizados)',
                'ExamenLaboratorio',
            )

        except Exception as exc:
            messages.error(request, f'No se pudo procesar el archivo: {exc}')
        finally:
            if wb is not None:
                wb.close()

        return redirect('catalogo_examenes')

    return render(request, 'ipp1/laboratorio/importar_catalogo_examenes.html')


# TASA DE CAMBIO
@login_required
def tasa_cambio_lista(request):
    """Lista y crea tasas de cambio del día."""
    if not (request.user.is_superuser or request.user.groups.filter(name='Administracion').exists()):
        messages.error(request, 'No tienes permisos para acceder a esta sección.')
        return redirect('home')
    tasas = TasaCambio.objects.all().order_by('-fecha')
    if request.method == 'POST':
        form = TasaCambioForm(request.POST)
        if form.is_valid():
            tasa = form.save(commit=False)
            tasa.actualizado_por = request.user
            tasa.save()
            _registrar_log(request, f'Actualizó tasa de cambio: 1 USD = {tasa.tasa} VES', 'TasaCambio', tasa.id)
            messages.success(request, f"Tasa de cambio actualizada: 1 USD = {tasa.tasa} VES.")
            return redirect('tasa_cambio_lista')
    else:
        form = TasaCambioForm()
    return render(request, 'ipp1/administracion/tasa_cambio.html', {
        'tasas': tasas,
        'form': form,
    })

# SISTEMA DESARROLLADO POR:
# - Abraham Gonzalez (Manolo122LQ)
# PROGRAMACIÓN, REVISIÓN, TESTER GENERAL:
# - Abraham Gonzalez (Manolo122LQ)
# DOCUMENTACIÓN, APORTES DE IDEAS CONCEPTUALES, OTROS:
# - Michael Martinez
# - Richard Molina
# - José Medina