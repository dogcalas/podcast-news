# Ecomonews en audio

Convierte cada boletín **Ecomonews** (`hola@mail.ecomonos.com`) en una cápsula de audio en español y te la envía por mensaje directo de Slack. Corre en tu Mac con launchd, los lunes, miércoles y viernes, y envía cada correo una sola vez.

```
Gmail (gog) ─► texto limpio ─► Gemini (guion) ─► Gemini TTS (voz) ─► ffmpeg (MP3) ─► Slack (DM)
```

- Solo lee correos de `hola@mail.ecomonos.com`; ignora el resto de boletines.
- gog se ejecuta en modo `--readonly`: no puede modificar tu Gmail.
- Las claves **no** están en el código ni en el repo. Se guardan en el llavero de macOS (Keychain).
- Guarda localmente los últimos 30 episodios (MP3 y guion) en `~/Library/Application Support/ecomonews-podcast/episodes/`.

## Qué necesitas

- macOS con Homebrew, y `gog` en `/opt/homebrew/bin/gog` con tu cuenta de Gmail ya autorizada (`gog auth list`).
- `ffmpeg` y `python3`; el instalador los instala con Homebrew si faltan.
- Una clave de API de Gemini y una app de Slack con un token de bot (pasos más abajo).

---

## 1. Descargar e instalar

```bash
git clone https://github.com/dogcalas/podcast-news.git
cd podcast-news
git checkout claude/eager-feynman-7nrprt   # hasta que se fusione en main
./install.sh
```

El instalador copia el script a `~/Library/Application Support/ecomonews-podcast/bin/`. Así launchd no necesita permisos sobre Documentos ni Escritorio. También crea la configuración (sin secretos) en `~/.config/ecomonews-podcast/config.env` y te pide tu cuenta de Gmail de gog y tu ID de miembro de Slack. La cuenta solo se guarda en ese archivo local, nunca en el repo. Si aún no lo tienes, pulsa Intro y lo añades después (ver paso 3.5).

## 2. Clave de Gemini

1. Entra en **Google AI Studio → Get API key** (<https://aistudio.google.com/apikey>) con tu cuenta de Google.
2. Pulsa **Create API key** y elige un proyecto (o deja que cree uno).
3. Copia la clave; la guardarás en el paso 4.

> Los modelos de voz pueden tener cuotas bajas en el nivel gratuito. Si el log muestra `HTTP 429 RESOURCE_EXHAUSTED`, activa la facturación en ese proyecto de AI Studio. Una cápsula de unos 5 minutos cuesta céntimos.

## 3. App de Slack (paso a paso)

1. Ve a <https://api.slack.com/apps> y pulsa **Create New App → From scratch**.
   - *App Name*: `Ecomonews Audio` (o el nombre que quieras).
   - *Workspace*: el tuyo. Pulsa **Create App**.
2. En el menú lateral, abre **OAuth & Permissions**. En **Scopes → Bot Token Scopes**, pulsa **Add an OAuth Scope** y añade:
   - `files:write`: subir el MP3.
   - `chat:write`: escribirte (avisos de error).
   - `im:write`: abrir la conversación directa contigo. Sin este permiso el bot no puede averiguar el canal de tu DM.
3. Abre **App Home** → **Show Tabs**, activa **Messages Tab**. Así la conversación con la app aparece bien en tu Slack.
4. Vuelve a **OAuth & Permissions** y pulsa **Install to *tu workspace*** → **Allow**. Copia el **Bot User OAuth Token** (empieza por `xoxb-`).
   - Si más adelante cambias permisos, Slack te pedirá **Reinstall**. El token sigue siendo el mismo.
5. Tu **ID de miembro**: en Slack, pulsa tu foto → **Perfil** → menú **⋮** → **Copiar ID de miembro** (empieza por `U`). Ponlo en `~/.config/ecomonews-podcast/config.env`:
   ```
   SLACK_USER_ID=U0XXXXXXX
   ```

> El audio llega a la conversación directa con la app (en la barra lateral, bajo **Aplicaciones**, con el nombre de la app). Un bot no puede escribir en tu chat «contigo mismo»; para eso haría falta un token de usuario.

## 4. Guardar las claves en el llavero del Mac

```bash
./install.sh set-secrets
```

Te pide la clave de Gemini y luego el token `xoxb-…`. Pégalos y pulsa Intro; no se verán en pantalla ni quedan en el historial de la terminal. Se guardan como contraseñas genéricas `ecomonews-podcast.gemini` y `ecomonews-podcast.slack`. Puedes verlas o borrarlas en **Acceso a Llaveros**.

## 5. Probar con el correo de hoy

```bash
./install.sh check        # gog, ffmpeg, Gemini (y qué modelos de voz tienes), Slack y tu DM
./install.sh test         # genera el MP3 del último Ecomonews SIN enviarlo y te dice dónde está
open "$HOME/Library/Application Support/ecomonews-podcast/episodes/"   # escúchalo
./install.sh send-latest  # lo genera de nuevo y lo ENVÍA a tu DM de Slack
```

`send-latest` marca el correo de hoy como enviado, así la tarea programada no lo repite.

## 6. Programarlo

```bash
./install.sh schedule
```

Por defecto se ejecuta lunes, miércoles y viernes a las 10:20, 11:30, 13:30 y 18:00, en hora local del Mac. Cada pasada busca correos de Ecomonews de los últimos 3 días que aún no se hayan enviado. Si no hay ninguno, termina en un segundo. Así:

- Si el boletín se retrasa, lo recoge la siguiente pasada.
- Si el Mac estaba dormido, launchd lanza la pasada al despertar.
- Si llega una edición especial otro día (martes, por ejemplo), la envía en la pasada del día siguiente.
- Nunca envía dos veces el mismo correo.

Para usar otros días u horas:

```bash
SCHEDULE_DAYS="1 2 3 4 5" SCHEDULE_TIMES="10:15 12:00" ./install.sh schedule
```

Otros comandos útiles:

```bash
./install.sh status       # estado de launchd y últimas líneas del log
./install.sh run-now      # lanza la tarea programada ahora
./install.sh unschedule   # quita la programación
tail -f ~/Library/Logs/ecomonews-podcast.log
```

Si una ejecución programada falla, el bot te avisa por el mismo DM con el motivo y lo reintenta en la siguiente pasada.

## Ajustes (`~/.config/ecomonews-podcast/config.env`)

| Clave | Para qué |
|---|---|
| `GEMINI_VOICE` | Voz: `Charon` (informativa, por defecto), `Kore`, `Puck`, `Aoede`, `Orus`… |
| `TTS_STYLE` | Instrucción de estilo para la voz (acento, tono, ritmo) |
| `TARGET_WORDS` | Longitud del guion; unas 150 palabras ≈ 1 minuto |
| `GEMINI_TEXT_MODELS` / `GEMINI_TTS_MODELS` | Modelos en orden de preferencia. Si uno no existe, prueba el siguiente; si fallan todos, usa cualquier modelo TTS disponible para tu clave. `./install.sh check` lista los que tienes |
| `LOOKBACK_DAYS` | Días hacia atrás en los que buscar correos pendientes |

Tras editar el código del repo, vuelve a ejecutar `./install.sh` para copiar la versión nueva. La configuración y la programación se conservan.

## Cómo funciona

1. `gog gmail messages search "from:hola@mail.ecomonos.com newer_than:3d"` lista los correos y `gog gmail get <id> --format raw` descarga el elegido.
2. Del texto plano del boletín se quitan imágenes, enlaces, separadores y el pie.
3. Gemini escribe un guion para el oído: todas las noticias en orden, una a tres frases cada una, con las «Ecomonotas» como contexto y sin publicidad ni autopromoción.
4. Gemini TTS lee el guion por bloques. Devuelve PCM de 16 bits a 24 kHz, que se une y se pasa a MP3 con ffmpeg, con volumen normalizado.
5. El MP3 se sube con la API de subida de archivos de Slack (`files.getUploadURLExternal` + `files.completeUploadExternal`) a tu DM con el bot.
6. El ID del correo se guarda en `~/Library/Application Support/ecomonews-podcast/state.json` para no repetirlo.

## Problemas frecuentes

- **`No hay secreto … en el llavero`**: ejecuta `./install.sh set-secrets`.
- **`missing_scope`**: falta un permiso en la app de Slack. Añádelo en *OAuth & Permissions* y pulsa *Reinstall*.
- **`channel_not_found` / `user_not_found`**: revisa `SLACK_USER_ID`.
- **gog pide autorización**: ejecuta `gog auth add <tu cuenta> --services gmail` una vez en la terminal.
- **macOS pregunta si `security` puede acceder al llavero**: pulsa **Permitir siempre**.
