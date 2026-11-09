# Monitor en el Huawei P20 Lite (Termux)

El celular vigila 24/7, sin navegador:

- **Directo (8 tiendas):** Amazon México, Walmart México, Bodega Aurrerá, Palacio de Hierro,
  Sears, Gameplanet, Elektra y Nintendo Store (US).
- **Por NowInStock (rastreador):** Target, Best Buy, Walmart US y Amazon US. Revisa cada 4 min.
- **Por Promodescuentos (ofertas de la comunidad):** cualquier tienda mexicana donde alguien
  publique la consola, como Sanborns, Liverpool o Costco. Revisa cada 5 min.

**Sin cobertura directa:** Coppel, Liverpool, Sanborns, Sam's, Costco, Mercado Libre y GameStop.
Las fuentes de terceros dependen de lo que ellas publiquen y pueden llegar tarde, así que
activa también "Avísame cuando esté disponible" donde exista.

## 0. Revisa tu versión de Android
Ajustes → Sistema → Acerca del teléfono → Versión de Android.
Necesitas 7 o más (el P20 Lite trae 8 o 9, así que estás bien).

## 1. Instala las apps (desde F-Droid, NO Play Store)
1. En el navegador del celular abre **f-droid.org** y descarga e instala F-Droid
   (acepta "instalar apps de origen desconocido" cuando lo pida).
2. En F-Droid busca e instala **Termux** y **Termux:Boot**.
3. Abre **Termux:Boot** una vez, para que Android le dé permiso de iniciar con el teléfono.

## 2. Instala Python y las librerías
Abre Termux y pega, una por una:
```bash
pkg update -y && pkg upgrade -y
pkg install -y python unzip procps
pip install httpx beautifulsoup4 pyyaml
termux-setup-storage        # da acceso a Descargas (acepta el permiso)
```
No instales Playwright: no funciona en Termux y el bot ya sabe omitir esas tiendas.

## 3. Copia el bot al celular
1. Pasa `zelda-monitor-v2.zip` a la carpeta **Descargas** del celular
   (por WhatsApp a ti mismo, Drive, cable USB…).
2. En Termux:
```bash
cd ~ && unzip -o ~/storage/downloads/zelda-monitor-v2.zip
cd zelda-monitor && chmod +x *.sh
```

## 4. Configura las alertas
Usa **los dos canales**: si uno falla, llega por el otro.
- **Telegram:** en @BotFather usa `/newbot` y copia el token. Mándale un mensaje a tu bot y abre
  `https://api.telegram.org/bot<TOKEN>/getUpdates` para ver tu `chat_id`.
- **ntfy:** instala la app **ntfy** en el teléfono donde vas a comprar y suscríbete a un tema
  con nombre difícil de adivinar. Llega como notificación urgente y al tocarla abre la tienda.

Tus datos privados van en `secretos.yaml`, que nunca se sube a GitHub ni se borra al actualizar:
```bash
cp secretos.ejemplo.yaml secretos.yaml && chmod 600 secretos.yaml
nano secretos.yaml
```
Pon `bot_token`, `chat_id` y `ntfy_topic`.
Guarda con **Ctrl+O, Enter** y sal con **Ctrl+X**
(Ctrl y las flechas aparecen en la barra extra de Termux).

Prueba:
```bash
python monitor.py --test-alert        # te debe llegar una notificación en tu otro teléfono
python monitor.py --once --no-render  # una pasada, sin alertas, con un resumen al final
```
En el resumen: ⚪ = la leyó bien (agotada o sobre precio), 🟢 o 🟡 = detectó stock,
🙈 = no pudo leerla. Si una tienda sale siempre 🙈, cámbiale `enabled: false`.

## 5. Que EMUI no lo mate (importante en Huawei)
1. **Ajustes → Batería → Inicio de aplicaciones** → busca **Termux** →
   desactiva "Administrar automáticamente" → activa las 3 opciones:
   Inicio automático, Inicio secundario y Ejecutar en segundo plano.
   Haz lo mismo con **Termux:Boot**.
2. **Ajustes → Batería**: desactiva "Modo de ahorro de energía".
3. Abre las apps recientes, desliza Termux hacia abajo y toca el **candado**
   para que "Limpiar todo" no lo cierre.
4. Deja la notificación de Termux visible; no la descartes.

## 6. Arráncalo
```bash
./iniciar-termux.sh
```
Te llega "▶️ Monitor iniciado". Puedes salir de Termux (botón de inicio) y apagar la pantalla;
sigue corriendo. Para ver qué está haciendo, abre otra sesión en Termux
(desliza desde la izquierda → New session):
```bash
tail -f ~/zelda-monitor/monitor.log
```
Para detenerlo: en su sesión, **Ctrl+C** dos veces.

### Que arranque solo si el teléfono se reinicia
```bash
mkdir -p ~/.termux/boot
printf '#!/data/data/com.termux/files/usr/bin/bash\n$HOME/zelda-monitor/iniciar-termux.sh\n' > ~/.termux/boot/zelda.sh
chmod +x ~/.termux/boot/zelda.sh
```
Reinicia el teléfono una vez y confirma que llega "▶️ Monitor iniciado".

## 7. Cómo saber que sigue vivo
Llega un mensaje 💚 a las 09:00 y a las 21:00, con las tiendas que no pudo leer.
**Si no llega, el celular o el monitor se cayó:** revisa WiFi, cargador y Termux.

## 8. Qué significan las alertas
- 🟢 **HAY STOCK:** señal firme. Abre el link y compra.
- 🟡 **POSIBLE STOCK:** señales mixtas, sin precio legible o dato de NowInStock o Promodescuentos.
  Ábrelo y míralo tú. Puede haberse agotado ya, o ser solo en tienda física.
- ⏰ **Sigue disponible:** recordatorio cada 10 minutos.
- 🙈 **Sin poder leerla 30+ min:** esa tienda quedó sin vigilancia; revísala a mano.

## 9. Cuidado del teléfono
- Siempre en el cargador y en WiFi; de preferencia en un lugar fresco, sin funda.
- Si la batería está **inflada** (la tapa se levanta), no lo dejes conectado 24/7:
  es riesgo de incendio.

## 10. Actualizaciones remotas (sin volver a pasar ZIP)
El código vive en un repositorio **privado** de GitHub. El celular revisa cada 15 min si hay
una versión nueva; si la hay, la descarga, **corre las pruebas** y solo si pasan reinicia el
monitor. Te avisa con 🔄 (actualizado) o ⚠️ (rechazada; sigue con la versión anterior).

### Configuración, una sola vez
```bash
cd ~/zelda-monitor && ./configurar-github.sh
```
El script:
1. Crea `secretos.yaml`; si existe `~/config-respaldo.yaml`, copia de ahí tus datos.
2. Crea una llave **exclusiva de este celular** y te la manda por ntfy/Telegram.
3. Te pide agregarla en GitHub → repositorio → Settings → **Deploy keys** → *Add deploy key*,
   **sin** marcar *Allow write access*. Así el celular puede descargar, pero nunca modificar.

Luego reinicia el monitor: `pkill -f iniciar-termux.sh; pkill -f "python monitor.py"; ./iniciar-termux.sh`

### Día a día
- Para actualizar: se suben los cambios a GitHub (rama `main`) y listo. El mensaje
  "▶️ Monitor iniciado" y el 💚 de las 09:00/21:00 muestran la versión que está corriendo.
- Para **volver atrás**: se sube un `git revert` del cambio; el celular lo aplica igual.
- Historial: `cat ~/zelda-monitor/actualizaciones.log`
- **No edites archivos del repositorio en el celular** (salvo `secretos.yaml`): si lo haces, el
  actualizador rechaza las versiones nuevas para no perder tus cambios. Para deshacerlo:
  `git checkout -- .`

### Seguridad
- El repositorio es privado y la llave del celular es de **solo lectura** y solo sirve para él.
  Si pierdes el celular, borra esa Deploy key en GitHub.
- La huella de GitHub viene fija en el script: el celular no acepta un servidor impostor.
- El celular ejecuta lo que llegue a `main`: protege tu cuenta de GitHub con verificación
  en dos pasos.
- `secretos.yaml`, los logs y el estado local nunca se suben (`.gitignore`).
