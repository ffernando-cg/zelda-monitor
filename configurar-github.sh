#!/data/data/com.termux/files/usr/bin/bash
# Configuración de una sola vez en el celular para recibir actualizaciones desde GitHub.
# Crea una llave de SOLO LECTURA que únicamente sirve para este repositorio.
set -eu
cd "$(dirname "$0")"
REPO="ffernando-cg/zelda-monitor"
LLAVE="$HOME/.ssh/zelda_monitor_deploy"

pkg install -y git openssh procps > /dev/null

# 1. Secretos: se migran del config.yaml viejo si existe el respaldo.
if [ ! -f secretos.yaml ]; then
  if [ -f "$HOME/config-respaldo.yaml" ]; then
    python migrar_secretos.py "$HOME/config-respaldo.yaml"
  else
    cp secretos.ejemplo.yaml secretos.yaml
    chmod 600 secretos.yaml
    echo "Llena tus datos en secretos.yaml (nano secretos.yaml) y vuelve a correr este script."
    exit 1
  fi
fi
chmod 600 secretos.yaml

# 2. Llave de despliegue, exclusiva de este celular.
mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
[ -f "$LLAVE" ] || ssh-keygen -q -t ed25519 -N "" -C "p20-lite-zelda-monitor" -f "$LLAVE"

# 3. Huella oficial de GitHub, fija (publicada en https://api.github.com/meta).
#    Así el celular no acepta un servidor que se haga pasar por GitHub.
grep -q "AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl" "$HOME/.ssh/known_hosts" 2>/dev/null || \
  echo "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl" >> "$HOME/.ssh/known_hosts"

if ! grep -q "Host github-zelda" "$HOME/.ssh/config" 2>/dev/null; then
  cat >> "$HOME/.ssh/config" <<EOF
Host github-zelda
  HostName github.com
  User git
  IdentityFile $LLAVE
  IdentitiesOnly yes
  StrictHostKeyChecking yes
EOF
  chmod 600 "$HOME/.ssh/config"
fi
git remote set-url origin "github-zelda:$REPO.git"

# 4. Registrar la llave en GitHub (solo lectura).
if ! git ls-remote origin > /dev/null 2>&1; then
  echo
  echo "Agrega esta llave en GitHub como Deploy key, SIN marcar 'Allow write access':"
  echo "  https://github.com/$REPO/settings/keys/new"
  echo
  cat "$LLAVE.pub"
  echo
  python avisar.py "🔑 Llave del celular para GitHub (pégala como Deploy key de solo lectura): $(cat "$LLAVE.pub")" \
    > /dev/null 2>&1 && echo "(También te la mandé por ntfy/Telegram para copiarla fácil.)"
  read -r -p "Presiona Enter cuando la hayas agregado... " _
  until git ls-remote origin > /dev/null 2>&1; do
    read -r -p "GitHub todavía no la acepta. Revisa y presiona Enter para reintentar... " _
  done
fi
echo "✅ Conectado a GitHub. Versión actual: $(git log -1 --format='%h %s')"
echo "Arranca (o reinicia) el monitor con: ./iniciar-termux.sh"
