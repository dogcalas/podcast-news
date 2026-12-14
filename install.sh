#!/bin/bash
# Instalador de Ecomonews en audio para macOS.
#
#   ./install.sh               instala/actualiza el script y crea la configuración
#   ./install.sh set-secrets   guarda la clave de Gemini y el token de Slack en el llavero
#   ./install.sh check         comprueba gog, ffmpeg, claves y Slack
#   ./install.sh test          genera el MP3 del último correo SIN enviarlo
#   ./install.sh send-latest   genera y ENVÍA a Slack el último correo
#   ./install.sh schedule      programa la ejecución con launchd
#   ./install.sh unschedule    quita la programación
#   ./install.sh run-now       lanza ahora la tarea programada
#   ./install.sh status        estado de launchd y últimas líneas del log
set -euo pipefail

APP="ecomonews-podcast"
LABEL="local.${APP}"
SRC="$(cd "$(dirname "$0")" && pwd)"
APPDIR="$HOME/Library/Application Support/$APP"
BIN="$APPDIR/bin"
CONF_DIR="$HOME/.config/$APP"
CONF="$CONF_DIR/config.env"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/$APP.log"
GUI="gui/$(id -u)"

# Lunes=1, miércoles=3, viernes=5. Horas locales. Varias pasadas por si el correo
# se retrasa o el Mac está dormido; cada correo se envía una sola vez.
SCHEDULE_DAYS="${SCHEDULE_DAYS:-1 3 5}"
SCHEDULE_TIMES="${SCHEDULE_TIMES:-10:20 11:30 13:30 18:00}"

say() { printf '\033[1m%s\033[0m\n' "$*"; }

cmd_install() {
  [ "$(uname)" = "Darwin" ] || { echo "Esto es para macOS."; exit 1; }
  say "Comprobando dependencias…"
  [ -x /opt/homebrew/bin/gog ] || echo "  Aviso: no encuentro /opt/homebrew/bin/gog"
  command -v ffmpeg >/dev/null 2>&1 || [ -x /opt/homebrew/bin/ffmpeg ] || {
    echo "  Falta ffmpeg → instalando con Homebrew"; brew install ffmpeg; }
  [ -x /opt/homebrew/bin/python3 ] || [ -x /usr/local/bin/python3 ] || [ -x /usr/bin/python3 ] || {
    echo "  Falta python3 → instalando con Homebrew"; brew install python; }

  say "Copiando el script a $BIN"
  mkdir -p "$BIN" "$CONF_DIR" "$(dirname "$LOG")"
  install -m 0755 "$SRC/ecomonews_podcast.py" "$BIN/ecomonews_podcast.py"
  install -m 0755 "$SRC/run.sh" "$BIN/run.sh"

  if [ ! -f "$CONF" ]; then
    install -m 0600 "$SRC/config.env.example" "$CONF"
    say "Configuración creada en $CONF"
  else
    say "Configuración existente conservada: $CONF"
  fi
  if ! grep -qE '^GOG_ACCOUNT=.+@' "$CONF"; then
    printf "Cuenta de Gmail autorizada en gog (la de 'gog auth list'): "
    read -r acct || acct=""
    if [ -n "$acct" ]; then
      sed -i '' "s/^GOG_ACCOUNT=.*/GOG_ACCOUNT=$acct/" "$CONF"
    fi
  fi
  if ! grep -qE '^SLACK_USER_ID=U[A-Z0-9]+' "$CONF"; then
    printf "Tu ID de miembro de Slack (U…; Intro para dejarlo para luego): "
    read -r uid || uid=""
    if [ -n "$uid" ]; then
      sed -i '' "s/^SLACK_USER_ID=.*/SLACK_USER_ID=$uid/" "$CONF"
    fi
  fi
  if launchctl print "$GUI/$LABEL" >/dev/null 2>&1; then
    say "La tarea ya estaba programada; usa ya la versión nueva."
  fi
  echo
  say "Siguiente paso: ./install.sh set-secrets"
}

cmd_set_secrets() {
  say "Clave de la API de Gemini (Google AI Studio). Pégala y pulsa Intro; no se verá:"
  security add-generic-password -U -a "$USER" -s "$APP.gemini" -l "Ecomonews · Gemini API key" \
    -T /usr/bin/security -w
  say "Token del bot de Slack (empieza por xoxb-). Pégalo y pulsa Intro; no se verá:"
  security add-generic-password -U -a "$USER" -s "$APP.slack" -l "Ecomonews · Slack bot token" \
    -T /usr/bin/security -w
  say "Guardados en el llavero (servicios $APP.gemini y $APP.slack)."
  say "Siguiente paso: ./install.sh check"
}

run_script() { /bin/bash "$BIN/run.sh" "$@"; }

cmd_schedule() {
  [ -x "$BIN/run.sh" ] || { echo "Primero: ./install.sh"; exit 1; }
  mkdir -p "$(dirname "$PLIST")"
  {
    cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$BIN/run.sh</string>
  </array>
  <key>StartCalendarInterval</key>
  <array>
EOF
    for d in $SCHEDULE_DAYS; do
      for t in $SCHEDULE_TIMES; do
        h=$((10#${t%%:*})); m=$((10#${t##*:}))
        echo "    <dict><key>Weekday</key><integer>$d</integer><key>Hour</key><integer>$h</integer><key>Minute</key><integer>$m</integer></dict>"
      done
    done
    cat <<EOF
  </array>
  <key>RunAtLoad</key><false/>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF
  } > "$PLIST"
  plutil -lint "$PLIST" >/dev/null
  launchctl bootout "$GUI/$LABEL" 2>/dev/null || true
  launchctl bootstrap "$GUI" "$PLIST"
  launchctl enable "$GUI/$LABEL"
  say "Programado: días [$SCHEDULE_DAYS] a las [$SCHEDULE_TIMES]. Log: $LOG"
}

cmd_unschedule() {
  launchctl bootout "$GUI/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  say "Programación eliminada."
}

cmd_status() {
  launchctl print "$GUI/$LABEL" 2>/dev/null | grep -E "state|last exit|runs" || echo "No programado."
  echo "--- $LOG"
  tail -n 25 "$LOG" 2>/dev/null || echo "(sin log todavía)"
}

case "${1:-install}" in
  install)      cmd_install ;;
  set-secrets)  cmd_set_secrets ;;
  check)        run_script --check ;;
  test)         run_script --latest --dry-run ;;
  send-latest)  run_script --latest ;;
  schedule)     cmd_schedule ;;
  unschedule)   cmd_unschedule ;;
  run-now)      launchctl kickstart -p "$GUI/$LABEL" && say "Lanzado. Mira: ./install.sh status" ;;
  status)       cmd_status ;;
  *) sed -n '2,13p' "$0"; exit 1 ;;
esac
