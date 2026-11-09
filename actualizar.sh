#!/data/data/com.termux/files/usr/bin/bash
# Actualizador remoto: revisa GitHub cada 15 min. Si hay una versión nueva, la descarga,
# corre las pruebas y solo si pasan reinicia el monitor. Si fallan, vuelve a la anterior.
# Lo arranca iniciar-termux.sh; también acepta  ./actualizar.sh --una-vez  (para probar).
set -u
cd "$(dirname "$0")" || exit 1

PY="${PYTHON:-python}"
INTERVALO="${ZM_INTERVALO_ACTUALIZACION:-900}"
RAMA="${ZM_RAMA:-main}"
REGISTRO="actualizaciones.log"
RECHAZADA=".version_rechazada"     # para avisar una sola vez por cada versión rechazada

log() { echo "$(date '+%d/%m %H:%M:%S') $*" >> "$REGISTRO"; }
avisar() { "$PY" avisar.py "$1" >> "$REGISTRO" 2>&1 || log "no pude enviar el aviso"; }
corto() { git rev-parse --short "$1"; }

reiniciar_monitor() {
  if [ -n "${ZM_REINICIAR:-}" ]; then eval "$ZM_REINICIAR"; return; fi
  pkill -f "python monitor.py"      # iniciar-termux.sh lo vuelve a levantar en 15 s
}

reinicio_completo() {
  # Cambiaron los scripts de arranque: hay que relanzar también el ciclo de iniciar-termux.sh.
  if [ -n "${ZM_REINICIO_COMPLETO:-}" ]; then eval "$ZM_REINICIO_COMPLETO"; return; fi
  pkill -f "iniciar-termux.sh"
  pkill -f "python monitor.py"
  sleep 3
  nohup ./iniciar-termux.sh > /dev/null 2>&1 &
}

rechazar() {   # $1 = commit, $2 = motivo
  log "RECHAZADA $(corto "$1"): $2"
  if [ "$(cat "$RECHAZADA" 2>/dev/null)" != "$1" ]; then
    echo "$1" > "$RECHAZADA"
    avisar "⚠️ Actualización $(corto "$1") rechazada: $2. Sigo con $(corto HEAD)."
  fi
}

revisar() {
  if ! git fetch --quiet origin "$RAMA" 2>> "$REGISTRO"; then
    log "no pude consultar GitHub (sin internet o sin acceso)"
    return 1
  fi
  local actual nuevo
  actual=$(git rev-parse HEAD)
  nuevo=$(git rev-parse "origin/$RAMA")
  [ "$actual" = "$nuevo" ] && return 0

  # Solo avances normales: si alguien reescribió el historial, no se aplica nada.
  if ! git merge-base --is-ancestor "$actual" "$nuevo"; then
    rechazar "$nuevo" "el historial no continúa desde la versión actual"
    return 1
  fi
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    rechazar "$nuevo" "hay archivos modificados a mano en el celular (git status)"
    return 1
  fi

  local cambiaron_scripts
  cambiaron_scripts=$(git diff --name-only "$actual" "$nuevo" -- '*.sh')
  git merge --ff-only --quiet "$nuevo" || { rechazar "$nuevo" "no se pudo aplicar"; return 1; }

  if ! "$PY" -m unittest -q test_monitor >> "$REGISTRO" 2>&1; then
    git reset --hard --quiet "$actual"
    rechazar "$nuevo" "fallaron las pruebas"
    return 1
  fi

  rm -f "$RECHAZADA"
  log "ACTUALIZADO $(corto "$actual") -> $(corto "$nuevo")"
  avisar "🔄 Monitor actualizado a $(git log -1 --format='%h: %s')"
  if [ -n "$cambiaron_scripts" ]; then
    log "cambiaron scripts ($cambiaron_scripts): reinicio completo"
    reinicio_completo
    exit 0
  fi
  reiniciar_monitor
}

if [ "${1:-}" = "--una-vez" ]; then
  revisar
  exit $?
fi
log "actualizador iniciado en $(corto HEAD)"
while true; do
  revisar
  sleep "$INTERVALO"
done
