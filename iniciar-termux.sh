#!/data/data/com.termux/files/usr/bin/bash
# Arranca el monitor en el celular, lo reinicia si se cae y lanza el actualizador remoto.
cd "$HOME/zelda-monitor" || exit 1
# Evita correr dos copias, que duplicarían las alertas y las visitas a las tiendas.
if pgrep -f "python monitor.py" > /dev/null; then
  echo "El monitor ya está corriendo. Para verlo: tail -f ~/zelda-monitor/monitor.log"
  exit 0
fi
termux-wake-lock                     # evita que Android suspenda el proceso

# Actualizador remoto (solo si el código vino de git; ver configurar-github.sh)
if [ -d .git ]; then
  pkill -f "actualizar.sh"
  ./actualizar.sh &
fi

while true; do
  python monitor.py --no-render --log-file monitor.log 2>> errores.log
  echo "$(date) monitor se detuvo, reiniciando en 15s" >> errores.log
  sleep 15
done
