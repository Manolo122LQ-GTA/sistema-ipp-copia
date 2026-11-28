# Configuración de Correos Electrónicos (2FA y Recuperación de Contraseña)

El sistema utiliza el archivo `IPP1/.env` para leer las credenciales de envío de correos (códigos de verificación en dos pasos **2FA** y recuperación de contraseña).  
Por seguridad, el archivo `.env` **no se incluye en el repositorio**, por lo que cada persona que descargue el proyecto debe configurarlo localmente.

---

## Opción 1: Envío real con Gmail (Recomendado)

1. Abre o crea el archivo `IPP1/.env` (puedes guiarte con `IPP1/.env_ejemplo`).
2. Asegúrate de tener **Verificación en 2 pasos** activada en tu cuenta de Google y genera una **Contraseña de aplicación** (16 letras, sin espacios) en:  
   `Cuenta de Google -> Seguridad -> Verificación en 2 pasos -> Contraseñas de aplicaciones`
3. Agrega o completa estas variables en `IPP1/.env`:

```env
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_USE_TLS=1
EMAIL_TIMEOUT=30
EMAIL_HOST_USER=tu_correo@gmail.com
EMAIL_HOST_PASSWORD=tu_clave_de_aplicacion_de_16_letras
DEFAULT_FROM_EMAIL=IPP - IUTAG <tu_correo@gmail.com>
```

4. **Importante:** Si tenías una línea `EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend` al final del `.env`, **bórrala o coméntala** con `#` para que Django envíe los correos reales por SMTP.
5. Guarda el archivo `.env` y **reinicia el servidor** (`Ctrl + C` y vuelve a ejecutar `python manage.py runserver`).

---

## Opción 2: Pruebas locales sin enviar correos reales (Consola)

Si estás probando en local sin conexión o tu red/WiFi bloquea el puerto SMTP `587`, puedes hacer que los códigos de 2FA y recuperación aparezcan directamente en la terminal donde ejecutas `runserver`:

1. Agrega esta línea en `IPP1/.env`:

```env
EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend
```

2. Guarda el archivo `.env` y reinicia `python manage.py runserver`.
3. Cada vez que el sistema envíe un código, verás el contenido completo del correo (con el código de 6 u 8 dígitos) impreso en la consola.

---

## Opción 3: Si tu red bloquea SMTP (API HTTPS)

El sistema también soporta envío por API HTTPS (`brevo`, `resend` o `sendgrid`) sin usar el puerto `587`. En `IPP1/.env` configura:

```env
EMAIL_API_PROVIDER=brevo
EMAIL_API_KEY=tu_api_key
EMAIL_API_FROM=tu_remitente_verificado@dominio.com
```

*(Si `EMAIL_API_KEY` está definido y no hay `EMAIL_BACKEND` manual, el sistema usará automáticamente `HTTPEmailBackend`).*

---

## Nota rápida para administradores

- El usuario superadministrador (`is_superuser=True`) queda **exento de 2FA** al iniciar sesión para evitar bloqueos si usa un correo local (como `@ipp.local`).
- Para el resto de los usuarios, el 2FA está activo por defecto y recuerda el dispositivo confiable por **30 días** tras verificar el primer código.
