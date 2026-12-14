#!/usr/bin/env python3
"""Ecomonews -> cápsula de audio -> mensaje directo de Slack.

1. Lee con gog los correos de Ecomonews (hola@mail.ecomonos.com).
2. Con Gemini escribe un guion en español con todas las noticias.
3. Lo convierte en voz con el modelo TTS de Gemini y lo pasa a MP3 con ffmpeg.
4. Sube el MP3 a tu DM de Slack con un bot.

Solo usa la biblioteca estándar de Python. Las claves NO están en el código:
se leen del llavero de macOS (Keychain); ver README.md.

Uso habitual (lo lanza launchd):
    ecomonews_podcast.py                 # procesa correos nuevos aún no enviados
Pruebas:
    ecomonews_podcast.py --check         # comprueba gog, ffmpeg, claves y Slack
    ecomonews_podcast.py --latest --dry-run   # genera el MP3 del último correo sin enviarlo
    ecomonews_podcast.py --latest        # genera y envía el último correo (aunque ya se enviara)
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import email
import email.policy
import email.utils
import fcntl
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

APP = "ecomonews-podcast"
HOME = Path.home()
CONFIG_FILE = Path(os.environ.get("ECOMONEWS_CONFIG", HOME / ".config" / APP / "config.env"))
DATA_DIR = HOME / "Library" / "Application Support" / APP
STATE_FILE = DATA_DIR / "state.json"
LOCK_FILE = DATA_DIR / "run.lock"
EPISODES_DIR = DATA_DIR / "episodes"

DEFAULTS = {
    "GOG_BIN": "/opt/homebrew/bin/gog",
    "GOG_ACCOUNT": "",  # se define en config.env (no en el repo)
    "SENDER": "hola@mail.ecomonos.com",
    "SENDER_NAME": "Ecomonews",
    "LOOKBACK_DAYS": "3",
    "FFMPEG_BIN": "",  # vacío = buscar en PATH y /opt/homebrew/bin
    "GEMINI_TEXT_MODELS": "gemini-flash-latest,gemini-2.5-flash",
    "GEMINI_TTS_MODELS": "gemini-3.8-flash-tts,gemini-3.1-flash-tts-preview,gemini-2.5-flash-preview-tts",
    "GEMINI_VOICE": "Charon",
    "TTS_STYLE": (
        "Lee el siguiente texto en español de España, como un locutor de radio "
        "informativo: tono cercano, claro y con ritmo ágil."
    ),
    "TARGET_WORDS": "650-900",
    "MP3_BITRATE": "96k",
    "KEEP_EPISODES": "30",
    "SLACK_USER_ID": "",
    "KEYCHAIN_GEMINI_SERVICE": f"{APP}.gemini",
    "KEYCHAIN_SLACK_SERVICE": f"{APP}.slack",
}

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
SLACK_API = "https://slack.com/api"

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]


# --------------------------------------------------------------------------- utilidades

def log(msg: str) -> None:
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


class Fatal(Exception):
    pass


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_FILE.exists():
        for line in CONFIG_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            cfg[key.strip()] = val
    for key in DEFAULTS:  # las variables de entorno mandan (útil para pruebas)
        env = os.environ.get(f"ECOMONEWS_{key}")
        if env is not None:
            cfg[key] = env
    return cfg


def get_secret(cfg: dict, kind: str) -> str:
    """Lee un secreto del llavero de macOS. kind: 'gemini' | 'slack'."""
    env_name = {"gemini": "GEMINI_API_KEY", "slack": "SLACK_BOT_TOKEN"}[kind]
    if os.environ.get(env_name):
        return os.environ[env_name].strip()
    service = cfg[f"KEYCHAIN_{kind.upper()}_SERVICE"]
    try:
        out = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-a", os.environ.get("USER", ""),
             "-s", service, "-w"],
            capture_output=True, text=True, timeout=20,
        )
    except FileNotFoundError:
        raise Fatal(f"No encuentro /usr/bin/security para leer '{service}' del llavero.")
    if out.returncode != 0 or not out.stdout.strip():
        raise Fatal(
            f"No hay secreto '{service}' en el llavero. Guárdalo con:\n"
            f"  ./install.sh set-secrets"
        )
    return out.stdout.strip()


def http_json(url: str, *, method: str = "GET", headers: dict | None = None,
              body: bytes | None = None, timeout: int = 180) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read()
        status = e.code
    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = {"_raw": raw[:500].decode("utf-8", "replace")}
    return status, data


def fecha_es(d: dt.date) -> str:
    return f"{DIAS[d.weekday()]} {d.day} de {MESES[d.month - 1]}"


def find_bin(name: str, configured: str = "") -> str:
    if configured:
        return configured
    found = shutil.which(name)
    if found:
        return found
    for cand in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}"):
        if os.path.exists(cand):
            return cand
    raise Fatal(f"No encuentro '{name}'. Instálalo con: brew install {name}")


# --------------------------------------------------------------------------- estado

def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log("Aviso: state.json corrupto; se ignora.")
    return {"processed": {}}


def save_state(state: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


# --------------------------------------------------------------------------- Gmail (gog)

def gog(cfg: dict, *args: str) -> object:
    if not cfg.get("GOG_ACCOUNT"):
        raise Fatal(f"Falta GOG_ACCOUNT (tu cuenta de Gmail) en {CONFIG_FILE}")
    base = [cfg["GOG_BIN"], "--json", "--no-input", "--color", "never", "--account", cfg["GOG_ACCOUNT"]]
    for extra in (["--readonly"], []):  # --readonly si la versión de gog lo admite
        cmd = base + extra + list(args)
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if out.returncode == 0:
            try:
                return json.loads(out.stdout)
            except json.JSONDecodeError:
                raise Fatal(f"gog devolvió algo que no es JSON: {out.stdout[:300]}")
        if extra and "readonly" in (out.stderr or ""):
            continue
        raise Fatal(f"gog falló ({' '.join(args[:3])}): {(out.stderr or out.stdout).strip()[:500]}")
    raise Fatal("gog falló")


def _as_list(data: object, *keys: str) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in keys:
            if isinstance(data.get(k), list):
                return data[k]
    return []


def search_messages(cfg: dict, days: int | None, max_results: int = 10) -> list[dict]:
    query = f"from:{cfg['SENDER']}"
    if days:
        query += f" newer_than:{days}d"
    data = gog(cfg, "gmail", "messages", "search", query, "--max", str(max_results))
    msgs = []
    for m in _as_list(data, "messages", "results"):
        if not isinstance(m, dict) or not m.get("id"):
            continue
        sender = (m.get("from") or "")
        # Solo Ecomonews: remitente exacto
        if cfg["SENDER"].lower() not in sender.lower() and sender:
            continue
        msgs.append(m)
    return msgs


def _find_key(obj: object, key: str):
    if isinstance(obj, dict):
        if key in obj and obj[key]:
            return obj[key]
        for v in obj.values():
            r = _find_key(v, key)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_key(v, key)
            if r:
                return r
    return None


class _HTMLText(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "section"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self._skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head") and self._skip:
            self._skip -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(s: str) -> str:
    p = _HTMLText()
    p.feed(s)
    return html.unescape("".join(p.parts))


def _payload_text(payload: dict) -> str:
    """Saca el cuerpo de un payload de la API de Gmail (prefiere text/plain)."""
    found = {}

    def walk(part):
        if not isinstance(part, dict):
            return
        mime = part.get("mimeType", "")
        data = (part.get("body") or {}).get("data") if isinstance(part.get("body"), dict) else None
        if data and mime in ("text/plain", "text/html") and mime not in found:
            found[mime] = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
        for sub in part.get("parts") or []:
            walk(sub)

    walk(payload)
    if found.get("text/plain", "").strip():
        return found["text/plain"]
    return html_to_text(found.get("text/html", ""))


def fetch_message(cfg: dict, msg_id: str) -> dict:
    """Devuelve {'id','subject','from','date','text'}."""
    subject = sender = date_hdr = ""
    text = ""
    try:
        data = gog(cfg, "gmail", "get", msg_id, "--format", "raw")
        raw_b64 = _find_key(data, "raw")
        if raw_b64:
            raw = base64.urlsafe_b64decode(raw_b64 + "=" * (-len(raw_b64) % 4))
            msg = email.message_from_bytes(raw, policy=email.policy.default)
            subject, sender, date_hdr = str(msg["subject"] or ""), str(msg["from"] or ""), str(msg["date"] or "")
            plain = msg.get_body(preferencelist=("plain",))
            if plain is not None and plain.get_content().strip():
                text = plain.get_content()
            else:
                htmlpart = msg.get_body(preferencelist=("html",))
                if htmlpart is not None:
                    text = html_to_text(htmlpart.get_content())
    except Fatal as e:
        log(f"Formato raw no disponible ({e}); pruebo con --format full.")
    if not text:
        data = gog(cfg, "gmail", "get", msg_id, "--format", "full")
        body = data.get("body") if isinstance(data, dict) else None
        if not isinstance(body, str) or not body.strip():
            body = _payload_text(_find_key(data, "payload") or {})
        if "<html" in body.lower() or "</p>" in body.lower():
            body = html_to_text(body)
        text = body
        hdrs = _find_key(data, "headers") or {}
        if isinstance(hdrs, dict):
            subject = subject or hdrs.get("subject", "")
            sender = sender or hdrs.get("from", "")
            date_hdr = date_hdr or hdrs.get("date", "")
    if not text.strip():
        raise Fatal(f"El correo {msg_id} no tiene cuerpo legible.")
    return {"id": msg_id, "subject": subject, "from": sender, "date": date_hdr, "text": text}


def clean_newsletter(text: str) -> str:
    """Quita imágenes, enlaces, separadores y pie del texto plano de beehiiv."""
    cut_markers = [
        "Estás leyendo una versión de texto sin formato",
        "You are reading a plain text version",
    ]
    for mk in cut_markers:
        i = text.find(mk)
        if i != -1:
            text = text[:i]
    out = []
    for line in text.splitlines():
        s = line.strip()
        if re.match(r"^(Ver imagen|Seguir el link de la imagen|Caption)\s*:", s, re.I):
            continue
        if re.fullmatch(r"[-—_=*\s]{3,}", s):
            continue
        s = re.sub(r"\(?https?://\S+\)?", "", s)
        s = s.replace("**", "").replace("==", "").replace("“ —", "”").strip()
        s = re.sub(r"[-—]{3,}", "", s).strip()
        if s:
            out.append(s)
    cleaned = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def message_date(meta: dict, fallback: dict | None = None) -> dt.date:
    for src in (meta, fallback or {}):
        for key in ("date", "internalDateIso"):
            v = src.get(key)
            if not v:
                continue
            try:
                return email.utils.parsedate_to_datetime(v).astimezone().date()
            except (TypeError, ValueError):
                pass
            try:
                return dt.datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone().date()
            except ValueError:
                pass
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", v)
            if m:
                return dt.date(int(m[1]), int(m[2]), int(m[3]))
    return dt.date.today()


# --------------------------------------------------------------------------- Gemini

def _gemini_post(api_key: str, model: str, payload: dict, timeout: int = 300) -> tuple[int, dict]:
    url = f"{GEMINI_BASE}/models/{model}:generateContent"
    return http_json(url, method="POST", timeout=timeout,
                     headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                     body=json.dumps(payload).encode("utf-8"))


def _err(data: dict) -> str:
    e = data.get("error") if isinstance(data, dict) else None
    if isinstance(e, dict):
        return f"{e.get('status', '')} {e.get('message', '')}".strip()[:400]
    return str(data)[:400]


def gemini_call(api_key: str, models: list[str], payload: dict, what: str,
                check=lambda d: True) -> tuple[str, dict]:
    """Prueba los modelos en orden; reintenta errores temporales. Devuelve (modelo, respuesta)."""
    last = ""
    for model in models:
        for attempt in range(4):
            status, data = _gemini_post(api_key, model, payload)
            if status == 200 and check(data):
                return model, data
            if status == 200:
                last = f"{model}: respuesta sin contenido válido ({str(data)[:200]})"
            else:
                last = f"{model}: HTTP {status} {_err(data)}"
            if status in (400, 401, 403) and "API key" in last:
                raise Fatal(f"Gemini rechaza la clave: {last}")
            if status == 404 or (status == 400 and "not found" in last.lower()):
                log(f"{what}: modelo {model} no disponible, pruebo el siguiente.")
                break
            if status in (429, 500, 502, 503, 504) or status == 200:
                wait = 5 * (2 ** attempt)
                log(f"{what}: {last} — reintento en {wait}s")
                time.sleep(wait)
                continue
            break
    raise Fatal(f"{what} falló: {last}")


def list_models(api_key: str) -> list[dict]:
    models, token = [], ""
    for _ in range(10):
        url = f"{GEMINI_BASE}/models?pageSize=1000" + (f"&pageToken={token}" if token else "")
        status, data = http_json(url, headers={"x-goog-api-key": api_key}, timeout=60)
        if status != 200:
            raise Fatal(f"No puedo listar modelos de Gemini: HTTP {status} {_err(data)}")
        models += data.get("models", [])
        token = data.get("nextPageToken", "")
        if not token:
            break
    return models


def _candidate_text(data: dict) -> str:
    parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


SYSTEM_PROMPT = """Eres el guionista de una cápsula de audio que resume el boletín económico «Ecomonews».
Escribe un guion en español de España para que lo lea en voz alta una sola voz.

Reglas:
- Cuenta TODAS las noticias del boletín, sin saltarte ninguna, en el mismo orden y agrupadas por sus secciones (por ejemplo: la imagen del día, economía global, España, geopolítica, bolsa y mercados, el dato de hoy, ganadores y perdedores). Presenta cada sección con una transición breve y natural.
- Cada noticia en una a tres frases. Integra las «Ecomonotas» como contexto de la noticia a la que acompañan.
- Conserva las cifras clave, redondeadas para el oído («unos 3.800 millones de dólares»).
- De la tabla de cierres de mercado, resume en una o dos frases los movimientos más destacados.
- Omite publicidad, patrocinios y autopromoción del propio boletín (vídeos, cursos, eventos, invitaciones), enlaces, imágenes y pies de foto.
- No inventes nada que no esté en el boletín ni añadas opiniones propias.
- Texto plano para leer: sin markdown, sin emojis, sin viñetas, sin títulos, sin acotaciones ni indicaciones de música o efectos.
- Escribe para el oído: «Estados Unidos» en vez de «EEUU», «por ciento» en vez de «%», «euros» y «dólares» en vez de símbolos; nombres de índices como se dicen («el Ibex 35», «el S&P 500»).
- Empieza exactamente con: «Esto es Ecomonews en audio, {fecha}.» seguido de una frase con lo más importante del día. Termina con una despedida de una sola frase.
- Extensión: entre {palabras} palabras. Si hay muchas noticias, sé más breve en cada una, pero no omitas ninguna.

Devuelve solo el guion, separado en párrafos."""


def write_script(cfg: dict, api_key: str, newsletter: str, subject: str, day: dt.date) -> tuple[str, str]:
    system = SYSTEM_PROMPT.replace("{fecha}", fecha_es(day)).replace("{palabras}", cfg["TARGET_WORDS"].replace("-", " y "))
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": f"Asunto: {subject}\n\nBoletín:\n\n{newsletter}"}]}],
        "generationConfig": {"temperature": 0.6, "maxOutputTokens": 8192},
    }
    models = [m.strip() for m in cfg["GEMINI_TEXT_MODELS"].split(",") if m.strip()]
    model, data = gemini_call(api_key, models, payload, "Guion",
                              check=lambda d: len(_candidate_text(d).strip()) > 200)
    script = _candidate_text(data).strip()
    script = re.sub(r"[*#_`]+", "", script)  # por si se cuela markdown
    script = re.sub(r"\n{3,}", "\n\n", script)
    return model, script


def split_chunks(text: str, limit: int = 2400) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        if len(p) > limit:  # párrafo larguísimo: corta por frases
            sentences = re.split(r"(?<=[.!?…])\s+", p)
        else:
            sentences = [p]
        for s in sentences:
            if cur and len(cur) + len(s) + 2 > limit:
                chunks.append(cur)
                cur = s
            else:
                cur = f"{cur}\n\n{s}" if cur else s
    if cur:
        chunks.append(cur)
    return chunks


def _audio_part(data: dict) -> dict | None:
    for c in data.get("candidates") or []:
        for p in ((c.get("content") or {}).get("parts") or []):
            inline = p.get("inlineData") or p.get("inline_data")
            if inline and inline.get("data"):
                return inline
    return None


def tts(cfg: dict, api_key: str, script: str) -> tuple[str, bytes, int]:
    """Devuelve (modelo, pcm_s16le_mono, sample_rate)."""
    models = [m.strip() for m in cfg["GEMINI_TTS_MODELS"].split(",") if m.strip()]
    style = cfg["TTS_STYLE"].strip()
    chunks = split_chunks(script)
    pcm_all = bytearray()
    rate = 24000
    used_model = ""
    for i, chunk in enumerate(chunks, 1):
        text = f"{style}\n\n{chunk}" if style else chunk
        payload = {
            "contents": [{"parts": [{"text": text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": cfg["GEMINI_VOICE"]}}},
            },
        }
        order = [used_model] + [m for m in models if m != used_model] if used_model else models
        try:
            used_model, data = gemini_call(api_key, order, payload, f"Voz {i}/{len(chunks)}",
                                           check=lambda d: _audio_part(d) is not None)
        except Fatal:
            # Último recurso: buscar cualquier modelo TTS disponible para esta clave
            extra = [m["name"].split("/", 1)[1] for m in list_models(api_key)
                     if "tts" in m.get("name", "") and "generateContent" in m.get("supportedGenerationMethods", [])
                     and m["name"].split("/", 1)[1] not in order]
            if not extra:
                raise
            log(f"Pruebo modelos TTS detectados: {', '.join(extra)}")
            used_model, data = gemini_call(api_key, extra, payload, f"Voz {i}/{len(chunks)}",
                                           check=lambda d: _audio_part(d) is not None)
        part = _audio_part(data)
        mime = part.get("mimeType") or part.get("mime_type") or ""
        m = re.search(r"rate=(\d+)", mime)
        rate = int(m.group(1)) if m else 24000
        pcm = base64.b64decode(part["data"])
        if "wav" in mime.lower() and pcm[:4] == b"RIFF":
            pcm = pcm[44:]
        pcm_all += pcm
        pcm_all += b"\x00\x00" * int(rate * 0.45)  # pausa breve entre bloques
        log(f"Voz {i}/{len(chunks)}: {len(pcm) / (rate * 2):.1f}s con {used_model}")
    return used_model, bytes(pcm_all), rate


def to_mp3(cfg: dict, pcm: bytes, rate: int, out: Path, title: str) -> None:
    ffmpeg = find_bin("ffmpeg", cfg.get("FFMPEG_BIN", ""))
    with tempfile.NamedTemporaryFile(suffix=".pcm", delete=False) as f:
        f.write(pcm)
        pcm_path = f.name
    try:
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
               "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", pcm_path,
               "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
               "-ar", "44100", "-codec:a", "libmp3lame", "-b:a", cfg["MP3_BITRATE"],
               "-metadata", f"title={title}", "-metadata", "artist=Ecomonews",
               "-metadata", "album=Ecomonews en audio", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise Fatal(f"ffmpeg falló: {r.stderr.strip()[:500]}")
    finally:
        os.unlink(pcm_path)


# --------------------------------------------------------------------------- Slack

def slack(token: str, method: str, params: dict | None = None, json_body: dict | None = None) -> dict:
    headers = {"Authorization": f"Bearer {token}"}
    if json_body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        body = json.dumps(json_body).encode("utf-8")
    else:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        body = urllib.parse.urlencode(params or {}).encode("utf-8")
    for attempt in range(4):
        status, data = http_json(f"{SLACK_API}/{method}", method="POST", headers=headers, body=body, timeout=120)
        if status == 429:
            time.sleep(10 * (attempt + 1))
            continue
        if not data.get("ok"):
            hint = ""
            if data.get("error") == "missing_scope":
                hint = f" (falta el permiso {data.get('needed')}; añádelo en la app y reinstálala)"
            raise Fatal(f"Slack {method}: {data.get('error', status)}{hint}")
        return data
    raise Fatal(f"Slack {method}: demasiadas peticiones (429)")


def slack_send_audio(cfg: dict, token: str, mp3: Path, title: str, comment: str) -> str:
    user = cfg.get("SLACK_USER_ID", "").strip()
    if not user:
        raise Fatal(f"Falta SLACK_USER_ID en {CONFIG_FILE}")
    channel = slack(token, "conversations.open", {"users": user})["channel"]["id"]
    size = mp3.stat().st_size
    up = slack(token, "files.getUploadURLExternal", {"filename": mp3.name, "length": str(size)})
    req = urllib.request.Request(up["upload_url"], data=mp3.read_bytes(), method="POST",
                                 headers={"Content-Type": "application/octet-stream"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        if resp.status != 200:
            raise Fatal(f"Slack: subida del archivo devolvió HTTP {resp.status}")
    slack(token, "files.completeUploadExternal", {
        "files": json.dumps([{"id": up["file_id"], "title": title}]),
        "channel_id": channel,
        "initial_comment": comment,
    })
    return up["file_id"]


def notify_error(cfg: dict, text: str) -> None:
    """Avisa por el mismo DM de Slack si falla una ejecución programada (mejor esfuerzo)."""
    try:
        token = get_secret(cfg, "slack")
        channel = slack(token, "conversations.open", {"users": cfg["SLACK_USER_ID"]})["channel"]["id"]
        slack(token, "chat.postMessage", {"channel": channel, "text": f":warning: Ecomonews en audio falló: {text[:1500]}"})
    except Exception as e:  # noqa: BLE001
        log(f"Tampoco pude avisar por Slack: {e}")


# --------------------------------------------------------------------------- flujo

def prune_episodes(keep: int) -> None:
    files = sorted(EPISODES_DIR.glob("*.mp3"))
    for f in files[:-keep] if keep > 0 else []:
        f.unlink(missing_ok=True)
        f.with_suffix(".txt").unlink(missing_ok=True)


def process(cfg: dict, meta: dict, *, dry_run: bool, state: dict) -> Path:
    msg_id = meta["id"]
    log(f"Procesando {msg_id}: {meta.get('subject', '')}")
    msg = fetch_message(cfg, msg_id)
    if cfg["SENDER"].lower() not in (msg["from"] or cfg["SENDER"]).lower():
        raise Fatal(f"El correo {msg_id} no es de {cfg['SENDER']} ({msg['from']}); lo salto.")
    day = message_date(msg, meta)
    subject = re.sub(r"^[^\w¿¡]+", "", msg["subject"] or meta.get("subject", "")).strip()
    newsletter = clean_newsletter(msg["text"])
    log(f"Boletín: {len(newsletter)} caracteres tras limpiar.")

    gemini_key = get_secret(cfg, "gemini")
    text_model, script = write_script(cfg, gemini_key, newsletter, subject, day)
    words = len(script.split())
    log(f"Guion: {words} palabras con {text_model}.")

    EPISODES_DIR.mkdir(parents=True, exist_ok=True)
    base = EPISODES_DIR / f"ecomonews-{day.isoformat()}-{msg_id}"
    base.with_suffix(".txt").write_text(f"{subject}\n\n{script}\n", encoding="utf-8")

    tts_model, pcm, rate = tts(cfg, gemini_key, script)
    seconds = len(pcm) / (rate * 2)
    mp3 = base.with_suffix(".mp3")
    title = f"Ecomonews · {fecha_es(day)}"
    to_mp3(cfg, pcm, rate, mp3, f"{title} — {subject}")
    log(f"MP3: {mp3} ({mp3.stat().st_size / 1e6:.1f} MB, {int(seconds // 60)}:{int(seconds % 60):02d})")

    if dry_run:
        log("--dry-run: no se envía a Slack ni se marca como procesado.")
        return mp3

    comment = (f":banana: *Ecomonews en audio* · {fecha_es(day)}\n"
               f"_{subject}_ · {int(seconds // 60)}:{int(seconds % 60):02d} min")
    slack_name = f"ecomonews-{day.isoformat()}.mp3"
    upload = mp3.with_name(slack_name)
    shutil.copyfile(mp3, upload)
    try:
        file_id = slack_send_audio(cfg, get_secret(cfg, "slack"), upload, f"{title} — {subject}", comment)
    finally:
        upload.unlink(missing_ok=True)
    log(f"Enviado a Slack (archivo {file_id}).")

    state["processed"][msg_id] = {
        "date": day.isoformat(), "subject": subject, "sent_at": dt.datetime.now().isoformat(timespec="seconds"),
        "slack_file": file_id, "seconds": round(seconds), "text_model": text_model, "tts_model": tts_model,
    }
    save_state(state)
    prune_episodes(int(cfg["KEEP_EPISODES"]))
    return mp3


def check(cfg: dict) -> int:
    ok = True

    def item(label, fn):
        nonlocal ok
        try:
            res = fn()
            print(f"  OK  {label}" + (f": {res}" if res else ""))
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"  ERROR  {label}: {e}")

    print(f"Configuración: {CONFIG_FILE} ({'existe' if CONFIG_FILE.exists() else 'NO existe, uso valores por defecto'})")
    def _gog():
        if not Path(cfg["GOG_BIN"]).exists():
            raise Fatal(f"no existe {cfg['GOG_BIN']}")
        return cfg["GOG_BIN"]
    item("gog", _gog)
    item("ffmpeg", lambda: find_bin("ffmpeg", cfg.get("FFMPEG_BIN", "")))

    def _gmail():
        msgs = search_messages(cfg, None, 1)
        if not msgs:
            raise Fatal(f"no hay correos de {cfg['SENDER']}")
        return f"último: {msgs[0].get('date', '')} {msgs[0].get('subject', '')}"
    item("Gmail vía gog", _gmail)

    def _gemini():
        key = get_secret(cfg, "gemini")
        names = [m["name"].split("/", 1)[1] for m in list_models(key)]
        tts_av = [n for n in names if "tts" in n]
        wanted = [m.strip() for m in cfg["GEMINI_TTS_MODELS"].split(",")]
        first = next((m for m in wanted if m in names), None)
        txt = next((m.strip() for m in cfg["GEMINI_TEXT_MODELS"].split(",") if m.strip() in names), None)
        return (f"texto → {txt or 'NINGUNO de la lista (revisa GEMINI_TEXT_MODELS)'}; "
                f"voz → {first or 'NINGUNO de la lista'}; TTS disponibles: {', '.join(tts_av) or '—'}")
    item("Gemini", _gemini)

    def _slack():
        token = get_secret(cfg, "slack")
        who = slack(token, "auth.test")
        if not cfg.get("SLACK_USER_ID"):
            raise Fatal(f"bot '{who.get('user')}' OK, pero falta SLACK_USER_ID en {CONFIG_FILE}")
        ch = slack(token, "conversations.open", {"users": cfg["SLACK_USER_ID"]})["channel"]["id"]
        return f"bot '{who.get('user')}' en {who.get('team')}; DM {ch}"
    item("Slack", _slack)
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Ecomonews → audio → Slack")
    ap.add_argument("--check", action="store_true", help="comprueba dependencias, claves y Slack")
    ap.add_argument("--latest", action="store_true", help="procesa el último correo aunque ya se enviara")
    ap.add_argument("--message-id", help="procesa este correo concreto")
    ap.add_argument("--dry-run", action="store_true", help="genera el MP3 pero no lo envía ni lo marca")
    ap.add_argument("--mark-seen", action="store_true",
                    help="marca como enviados los correos del periodo de búsqueda sin enviarlos")
    args = ap.parse_args()

    cfg = load_config()
    os.environ["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "/usr/bin:/bin")

    if args.check:
        return check(cfg)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("Ya hay otra ejecución en marcha; salgo.")
        return 0

    state = load_state()
    try:
        if args.message_id:
            process(cfg, {"id": args.message_id}, dry_run=args.dry_run, state=state)
            return 0
        if args.latest:
            msgs = search_messages(cfg, None, 1)
            if not msgs:
                raise Fatal(f"No hay correos de {cfg['SENDER']}.")
            process(cfg, msgs[0], dry_run=args.dry_run, state=state)
            return 0

        msgs = search_messages(cfg, int(cfg["LOOKBACK_DAYS"]), 10)
        if args.mark_seen:
            for m in msgs:
                state["processed"].setdefault(m["id"], {"subject": m.get("subject", ""), "skipped": True})
            save_state(state)
            log(f"Marcados {len(msgs)} correos como ya vistos.")
            return 0
        pending = [m for m in msgs if m["id"] not in state["processed"]]
        if not pending:
            log("Sin correos nuevos de Ecomonews.")
            return 0
        pending.sort(key=lambda m: m.get("date", ""))  # el más antiguo primero
        failures = 0
        for m in pending:
            try:
                process(cfg, m, dry_run=args.dry_run, state=state)
            except Exception as e:  # noqa: BLE001
                failures += 1
                log(f"ERROR con {m['id']}: {e}")
                if not args.dry_run:
                    notify_error(cfg, f"{m.get('subject', m['id'])}: {e}")
        return 1 if failures else 0
    except Fatal as e:
        log(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
