import hashlib
import os
import shutil
import subprocess
import zipfile
from io import BytesIO, StringIO

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connection
from django.utils import timezone


def _directorio_respaldos():
    respaldo_dir = settings.BASE_DIR / 'respaldos'
    os.makedirs(respaldo_dir, exist_ok=True)
    return respaldo_dir


def _dump_json_bytes():
    buffer = StringIO()
    call_command(
        'dumpdata',
        exclude=['contenttypes', 'sessions', 'admin.logentry'],
        natural_foreign=True,
        natural_primary=True,
        indent=2,
        stdout=buffer,
    )
    return buffer.getvalue().encode('utf-8')


def _formatear_valor_sql(val):
    if val is None:
        return 'NULL'
    if isinstance(val, bool):
        return '1' if val else '0'
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, (bytes, bytearray)):
        return "X'" + bytes(val).hex() + "'"
    texto = str(val).replace('\\', '\\\\').replace("'", "''").replace('\r', '\\r').replace('\n', '\\n')
    return f"'{texto}'"


def _dump_sql_bytes():
    db_conf = settings.DATABASES.get('default', {})
    engine = db_conf.get('ENGINE', '')

    # Si es MySQL/MariaDB e incluye mysqldump/mariadb-dump en el sistema, usarlo primero
    if 'mysql' in engine:
        binario = shutil.which('mariadb-dump') or shutil.which('mysqldump')
        if binario:
            cmd = [
                binario,
                f"--host={db_conf.get('HOST') or '127.0.0.1'}",
                f"--port={db_conf.get('PORT') or 3306}",
                f"--user={db_conf.get('USER') or 'root'}",
                '--single-transaction',
                '--routines',
                '--triggers',
                db_conf.get('NAME', ''),
            ]
            env = os.environ.copy()
            if db_conf.get('PASSWORD'):
                env['MYSQL_PWD'] = str(db_conf['PASSWORD'])
            try:
                proc = subprocess.run(cmd, capture_output=True, env=env, timeout=60)
                if proc.returncode == 0 and proc.stdout:
                    return proc.stdout
            except Exception:
                pass

    # Respaldo SQL portable en Python (compatible con MariaDB, MySQL y SQLite)
    marca = timezone.localtime().strftime('%Y-%m-%d %H:%M:%S')
    lineas = [
        f'-- Respaldo SQL Sistema IPP-IUTAG',
        f'-- Generado: {marca}',
        f'-- Motor: {engine}',
        '',
    ]
    if 'mysql' in engine:
        lineas.append('SET FOREIGN_KEY_CHECKS = 0;')
        lineas.append('')

    qn = connection.ops.quote_name
    with connection.cursor() as cursor:
        tablas = connection.introspection.table_names(cursor)
        for tabla in sorted(tablas):
            if tabla in ('django_session', 'django_migrations'):
                continue
            lineas.append(f'-- Tabla: {tabla}')
            cursor.execute(f'SELECT * FROM {qn(tabla)}')
            columnas = [col[0] for col in cursor.description] if cursor.description else []
            filas = cursor.fetchall()
            if not columnas or not filas:
                lineas.append(f'-- (sin registros)\n')
                continue
            cols_sql = ', '.join(qn(c) for c in columnas)
            for fila in filas:
                vals_sql = ', '.join(_formatear_valor_sql(v) for v in fila)
                lineas.append(f'INSERT INTO {qn(tabla)} ({cols_sql}) VALUES ({vals_sql});')
            lineas.append('')

    if 'mysql' in engine:
        lineas.append('SET FOREIGN_KEY_CHECKS = 1;')

    return '\n'.join(lineas).encode('utf-8')


def generar_respaldo_json():
    """Genera un respaldo JSON completo en BASE_DIR/respaldos y devuelve (ruta, contenido_bytes)."""
    respaldo_dir = _directorio_respaldos()
    marca = timezone.localtime().strftime('%Y%m%d_%H%M%S')
    ruta = respaldo_dir / f'respaldo_ipp_{marca}.json'
    contenido = _dump_json_bytes()
    with open(ruta, 'wb') as archivo:
        archivo.write(contenido)
    return ruta, contenido


def generar_respaldo(formato='json'):
    """Genera un respaldo en 'json', 'sql' o 'zip' y devuelve (ruta, contenido_bytes, content_type)."""
    formato = (formato or 'json').lower()
    respaldo_dir = _directorio_respaldos()
    marca = timezone.localtime().strftime('%Y%m%d_%H%M%S')

    if formato == 'sql':
        ruta = respaldo_dir / f'respaldo_ipp_{marca}.sql'
        contenido = _dump_sql_bytes()
        with open(ruta, 'wb') as archivo:
            archivo.write(contenido)
        return ruta, contenido, 'application/sql; charset=utf-8'

    if formato == 'zip':
        json_bytes = _dump_json_bytes()
        sql_bytes = _dump_sql_bytes()
        manifiesto = (
            f'RESPALDO COMPLETO SISTEMA IPP-IUTAG\n'
            f'Fecha: {timezone.localtime().strftime("%d/%m/%Y %H:%M:%S")}\n'
            f'Archivo JSON: respaldo_ipp_{marca}.json (SHA-256: {hashlib.sha256(json_bytes).hexdigest()})\n'
            f'Archivo SQL:  respaldo_ipp_{marca}.sql (SHA-256: {hashlib.sha256(sql_bytes).hexdigest()})\n'
        ).encode('utf-8')
        buf = BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(f'respaldo_ipp_{marca}.json', json_bytes)
            zf.writestr(f'respaldo_ipp_{marca}.sql', sql_bytes)
            zf.writestr('MANIFIESTO.txt', manifiesto)
        contenido = buf.getvalue()
        ruta = respaldo_dir / f'respaldo_ipp_{marca}.zip'
        with open(ruta, 'wb') as archivo:
            archivo.write(contenido)
        return ruta, contenido, 'application/zip'

    ruta, contenido = generar_respaldo_json()
    return ruta, contenido, 'application/json; charset=utf-8'


class Command(BaseCommand):
    help = 'Genera una copia de seguridad (json, sql o zip) de la base de datos en /respaldos/.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--formato',
            choices=['json', 'sql', 'zip'],
            default='json',
            help='Formato del respaldo a generar.',
        )

    def handle(self, *args, **options):
        ruta, _, _ = generar_respaldo(options['formato'])
        self.stdout.write(self.style.SUCCESS(f'Respaldo generado exitosamente: {ruta}'))
