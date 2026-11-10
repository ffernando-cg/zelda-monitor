"""Monitor de stock: Switch 2 Zelda 40th Anniversary Edition (MX + USA).

Detecta stock, valida precio <= MSRP y vendedor, y avisa al instante (Telegram / ntfy)
con link directo. La compra la haces tú. Diseñado para correr 24/7 en un celular con
Termux (sin navegador); en una PC puede usar además Playwright (render: true).

Uso:
    python monitor.py                 # corre continuo
    python monitor.py --once          # una pasada de diagnóstico; no manda alertas
    python monitor.py --test-alert    # manda una alerta de prueba
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import logging.handlers
import os
import random
import time
import webbrowser
from dataclasses import dataclass, field

import httpx
import yaml

from parsers import (AGOTADO, CIEGO, DISPONIBLE, VERIFICAR, Resultado, analizar_amazon,
                     analizar_elektra, analizar_nowinstock, analizar_pagina, leer_rss_ofertas,
                     normalizar, parse_ml_item, parse_ml_producto)

log = logging.getLogger("monitor")

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en-US;q=0.8,en;q=0.7",
}
MAX_ESPERA_BLOQUEO = 900    # 15 min: la tienda nos rechazó, no insistir
MAX_ESPERA_ERROR = 300      # 5 min: suele ser la red; volver pronto a vigilar
AVISO_CIEGO_SEG = 1800      # avisar si una tienda lleva 30 min sin poder leerse
ARCHIVO_OFERTAS = "ofertas_vistas.json"   # para no repetir ofertas si el monitor se reinicia
EDAD_MAX_OFERTA_SEG = 3 * 3600            # una oferta de hace más de 3 h ya no se avisa


# ------------------------------------------------------------ configuración --
CAMPOS_SECRETOS = ("telegram", "ntfy_topic", "mercadolibre_token")


def cargar_config(ruta: str) -> dict:
    """config.yaml (tiendas y ajustes, va en el repositorio) + secretos.yaml (tokens y tema
    de ntfy; solo existe en cada equipo y nunca se sube). Los secretos tienen prioridad."""
    with open(ruta, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    ruta_secretos = os.path.join(os.path.dirname(os.path.abspath(ruta)), "secretos.yaml")
    try:
        with open(ruta_secretos, encoding="utf-8") as f:
            secretos = yaml.safe_load(f) or {}
    except FileNotFoundError:
        secretos = {}
    for clave in CAMPOS_SECRETOS:
        if clave not in secretos:
            continue
        if isinstance(secretos[clave], dict) and isinstance(cfg.get(clave), dict):
            cfg[clave] = {**cfg[clave], **secretos[clave]}
        else:
            cfg[clave] = secretos[clave]
    return cfg


def version() -> str:
    """Commit que está corriendo, para saber si la actualización remota ya llegó."""
    import subprocess
    try:
        salida = subprocess.run(["git", "log", "-1", "--format=%h %cd", "--date=format:%d/%m %H:%M"],
                                cwd=os.path.dirname(os.path.abspath(__file__)),
                                capture_output=True, text=True, timeout=5)
        return salida.stdout.strip() or "sin git"
    except (OSError, subprocess.SubprocessError):
        return "sin git"


@dataclass
class Estado:
    alerta_enviada: str | None = None    # DISPONIBLE / VERIFICAR ya avisado
    ultima_alerta: float = 0.0
    ciego_desde: float | None = None
    aviso_ciego_enviado: bool = False
    fallos: int = 0
    ultimo: str = "sin revisar"          # resumen legible para el latido


@dataclass
class Tablero:
    """Lo que necesita el latido: el estado actual de cada tienda."""
    tiendas: dict[str, Estado] = field(default_factory=dict)


# ------------------------------------------------------------- notificación --
class Notificador:
    def __init__(self, cfg: dict, client: httpx.AsyncClient):
        self.cfg = cfg
        self.client = client

    async def _con_reintentos(self, canal: str, envio) -> bool:
        for intento in range(3):
            try:
                resp = await envio()
                if resp.status_code < 400:
                    return True
                log.error("%s respondió %s: %s", canal, resp.status_code, resp.text[:200])
                if resp.status_code < 500 and resp.status_code != 429:
                    return False   # token mal escrito, etc.: reintentar no ayuda
            except httpx.HTTPError as e:
                log.error("%s falló (intento %d): %r", canal, intento + 1, e)
            await asyncio.sleep(2 * (intento + 1))
        return False

    async def enviar(self, texto: str, url: str | None = None, urgente: bool = True) -> bool:
        """Devuelve True si al menos un canal entregó el mensaje."""
        log.warning("ALERTA: %s %s", texto.replace("\n", " "), url or "")
        tareas = []
        tg = self.cfg.get("telegram") or {}
        token = os.getenv("TELEGRAM_BOT_TOKEN") or tg.get("bot_token")
        chat = os.getenv("TELEGRAM_CHAT_ID") or tg.get("chat_id")
        if token and chat:
            cuerpo = {"chat_id": chat, "text": texto + (f"\n{url}" if url else ""),
                      "disable_notification": not urgente}
            api = f"https://api.telegram.org/bot{token}/sendMessage"
            tareas.append(self._con_reintentos(
                "Telegram", lambda: self.client.post(api, json=cuerpo)))
        topic = os.getenv("NTFY_TOPIC") or self.cfg.get("ntfy_topic")
        if topic:
            h = {"Title": "Switch 2 Zelda", "Priority": "urgent" if urgente else "default",
                 "Tags": "rotating_light" if urgente else "information_source"}
            if url:
                h["Click"] = url
            destino = f"https://ntfy.sh/{topic}"
            tareas.append(self._con_reintentos(
                "ntfy", lambda: self.client.post(destino, content=texto.encode(), headers=h)))
        if not tareas:
            log.error("Sin canales de alerta configurados: revisa config.yaml")
            return False
        entregado = any(await asyncio.gather(*tareas))
        if url and urgente and self.cfg.get("open_browser"):
            webbrowser.open(url)
        return entregado


# ------------------------------------------------------------------ navegador --
_pw = None
_navegador = None
_nav_lock = asyncio.Lock()
_nav_turnos = asyncio.Semaphore(2)    # como mucho 2 pestañas a la vez


async def render_con_navegador(url: str) -> tuple[str, int]:
    """Carga la página en Chromium headless y devuelve el HTML final (solo en PC)."""
    global _pw, _navegador
    async with _nav_lock:
        if _navegador is None or not _navegador.is_connected():
            from playwright.async_api import async_playwright
            if _pw is None:
                _pw = await async_playwright().start()
            _navegador = await _pw.chromium.launch(headless=True)
    async with _nav_turnos:
        ctx = await _navegador.new_context(locale="es-MX", user_agent=HEADERS["User-Agent"])
        try:
            page = await ctx.new_page()
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            try:
                await page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:  # noqa: BLE001 - hay tiendas que nunca quedan inactivas
                pass
            return await page.content(), (resp.status if resp else 0)
        finally:
            await ctx.close()


async def cerrar_navegador():
    global _pw, _navegador
    if _navegador is not None:
        await _navegador.close()
    if _pw is not None:
        await _pw.stop()
    _pw, _navegador = None, None


# ---------------------------------------------------------------- consulta --
_compartidas: dict[str, tuple[float, str]] = {}
_compartidas_lock = asyncio.Lock()


async def leer_compartida(client: httpx.AsyncClient, url: str, vigencia_seg: float) -> tuple[str, int]:
    """Varias tiendas leen la misma página del rastreador: se descarga una sola vez."""
    async with _compartidas_lock:
        guardada = _compartidas.get(url)
        if guardada and time.monotonic() - guardada[0] < vigencia_seg:
            return guardada[1], 200
        resp = await client.get(url, headers=HEADERS, follow_redirects=True)
        if resp.status_code == 200:
            _compartidas[url] = (time.monotonic(), resp.text)
        return resp.text, resp.status_code


async def consultar(client: httpx.AsyncClient, p: dict, cfg: dict) -> Resultado:
    tipo = p.get("type", "jsonld")
    if tipo == "mercadolibre":
        h = {"Accept": "application/json"}
        tok = os.getenv("ML_ACCESS_TOKEN") or cfg.get("mercadolibre_token")
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        if p.get("product_id"):
            url = f"https://api.mercadolibre.com/products/{p['product_id']}"
            parser = parse_ml_producto
        else:
            url = f"https://api.mercadolibre.com/items/{p['item_id']}"
            parser = parse_ml_item
        resp = await client.get(url, headers=h)
        if resp.status_code in (401, 403, 429):
            return Resultado(bloqueado=True, motivo=f"API de Mercado Libre: HTTP {resp.status_code}"
                             + (" (necesita mercadolibre_token)" if resp.status_code == 401 else ""))
        if resp.status_code >= 400:
            return Resultado(motivo=f"API de Mercado Libre: HTTP {resp.status_code}")
        return parser(resp.json())

    if tipo == "nowinstock":
        html, status = await leer_compartida(client, p["url"], float(p.get("interval_seconds", 240)) * 0.8)
    elif p.get("render"):
        html, status = await render_con_navegador(p["url"])
    else:
        resp = await client.get(p["url"], headers=HEADERS, follow_redirects=True)
        html, status = resp.text, resp.status_code
    analizador = {"amazon": analizar_amazon, "elektra": analizar_elektra,
                  "nowinstock": analizar_nowinstock}.get(tipo, analizar_pagina)
    # En un hilo aparte: analizar 1.5 MB de HTML en el celular tarda y no debe frenar lo demás.
    return await asyncio.to_thread(analizador, html, status, p)


def evaluar(p: dict, r: Resultado) -> tuple[str | None, str]:
    """Decide si hay que avisar. Devuelve (DISPONIBLE | VERIFICAR | None, motivo).

    Perder un aviso cuesta más que un aviso de más: lo dudoso se manda como VERIFICAR.
    Solo se descarta lo que se sabe que no sirve (precio alto o vendedor no oficial)."""
    if r.estado not in (DISPONIBLE, VERIFICAR):
        return None, r.motivo or r.estado.lower()
    tope = float(p["max_price"])
    if r.precio is not None and r.precio > tope:
        return None, f"hay stock, pero {r.precio:,.2f} > MSRP {tope:,.2f}"

    dudas = [r.motivo] if r.estado == VERIFICAR else []
    if r.precio is None:
        dudas.append("no pude leer el precio")
    elif r.precio < tope * 0.5:
        dudas.append(f"precio raro: {r.precio:,.2f}")

    requeridos = p.get("require_seller")
    if requeridos:
        if not r.vendedor:
            dudas.append("no pude leer el vendedor")
        elif not any(normalizar(s) in normalizar(r.vendedor) for s in requeridos):
            return None, f"vendedor no oficial: {r.vendedor[:60]!r}"
    if dudas:
        return VERIFICAR, "; ".join(dudas)
    # Tiendas cuya página dice "disponible" aunque el carrito pueda rechazarlo (config).
    if p.get("max_alert_level") == VERIFICAR:
        return VERIFICAR, r.motivo or "OK"
    return DISPONIBLE, r.motivo or "OK"


def texto_alerta(nivel: str, nombre: str, p: dict, r: Resultado, motivo: str,
                 recordatorio: bool = False) -> str:
    moneda = "MXN" if p.get("country") == "MX" else "USD"
    precio = f"${r.precio:,.2f} {moneda}" if r.precio is not None else "precio no leído"
    if nivel == DISPONIBLE:
        cabeza = f"🟢 ¡HAY STOCK! {nombre}"
    else:
        cabeza = f"🟡 POSIBLE STOCK, verifica: {nombre}"
    if recordatorio:
        cabeza = "⏰ Sigue disponible: " + nombre
    nota = f"\n💡 {p['alert_note']}" if p.get("alert_note") else ""
    return f"{cabeza}\n{r.titulo or 'Switch 2 Zelda'}\n{precio}\n{motivo}{nota}"


async def vigilar(p: dict, cfg: dict, client: httpx.AsyncClient, notif: Notificador,
                  est: Estado, once: bool = False):
    base = p.get("interval_seconds", cfg.get("interval_seconds", 45))
    nombre = p["name"]
    url_compra = p.get("cart_url") or p.get("buy_url") or p.get("url")
    url_ficha = p.get("buy_url") or p.get("url")
    recordatorio_seg = float(p.get("reminder_minutes", cfg.get("reminder_minutes", 10))) * 60

    while True:
        espera = base
        try:
            r = await consultar(client, p, cfg)
        except Exception as e:  # noqa: BLE001 - red, DNS, timeouts, navegador: nunca detener el monitor
            r = Resultado(motivo=f"error de conexión: {type(e).__name__}")
            est.fallos += 1
            espera = min(base * (2 ** min(est.fallos, 6)), MAX_ESPERA_ERROR)

        if r.bloqueado:
            est.fallos += 1
            espera = min(base * (2 ** min(est.fallos, 6)), MAX_ESPERA_BLOQUEO)

        if r.estado == CIEGO:
            est.ultimo = f"🙈 {r.motivo}"
            est.ciego_desde = est.ciego_desde or time.time()
            log.info("[%s] CIEGO: %s (próxima en %.0fs)", nombre, r.motivo, espera)
            if (not once and not est.aviso_ciego_enviado
                    and time.time() - est.ciego_desde > AVISO_CIEGO_SEG):
                est.aviso_ciego_enviado = await notif.enviar(
                    f"🙈 {nombre}: llevo 30+ min sin poder leerla ({r.motivo}). "
                    "Revísala a mano o activa \"Avísame\" en la tienda.", url_ficha, urgente=False)
        else:
            if est.ciego_desde:
                log.info("[%s] volví a poder leerla", nombre)
            est.fallos, est.ciego_desde, est.aviso_ciego_enviado = 0, None, False
            nivel, motivo = evaluar(p, r)
            precio_log = f"{r.precio:,.2f}" if r.precio is not None else "-"
            log.info("[%s] %s | %s | precio=%s vendedor=%s %s", nombre, nivel or r.estado, motivo,
                     precio_log, (r.vendedor or "-")[:40], " ".join(r.notas))
            est.ultimo = f"{'🟢' if nivel == DISPONIBLE else '🟡' if nivel else '⚪'} {motivo}"

            if once:
                pass    # diagnóstico: solo muestra el resultado
            elif nivel is None:
                if est.alerta_enviada:
                    log.info("[%s] volvió a agotarse", nombre)
                est.alerta_enviada = None
            else:
                ahora = time.time()
                nuevo = est.alerta_enviada is None or (
                    nivel == DISPONIBLE and est.alerta_enviada == VERIFICAR)
                repetir = recordatorio_seg and ahora - est.ultima_alerta > recordatorio_seg
                if nuevo or repetir:
                    texto = texto_alerta(nivel, nombre, p, r, motivo, recordatorio=not nuevo)
                    # Si no se pudo entregar, no se marca: se reintenta en la siguiente vuelta.
                    if await notif.enviar(texto, url_compra):
                        est.alerta_enviada, est.ultima_alerta = nivel, ahora
                    else:
                        log.error("[%s] ALERTA NO ENTREGADA; reintento en la próxima revisión", nombre)
                    espera = min(espera, 30)

        if once:
            return
        await asyncio.sleep(espera * random.uniform(0.8, 1.2))   # jitter


# ---------------------------------------------- ofertas de la comunidad (RSS) --
def _cargar_vistas() -> set[str]:
    try:
        with open(ARCHIVO_OFERTAS, encoding="utf-8") as f:
            return set(json.load(f))
    except (OSError, ValueError):
        return set()


def _guardar_vistas(vistas: set[str]) -> None:
    with open(ARCHIVO_OFERTAS, "w", encoding="utf-8") as f:
        json.dump(sorted(vistas), f)


async def oferta_expirada(client: httpx.AsyncClient, link: str) -> bool:
    """Si no se puede comprobar, se considera vigente: mejor un aviso de más."""
    try:
        resp = await client.get(link, headers=HEADERS, follow_redirects=True)
        return resp.status_code == 200 and "Esta oferta ha expirado" in resp.text
    except httpx.HTTPError:
        return False


async def vigilar_ofertas(p: dict, cfg: dict, client: httpx.AsyncClient, notif: Notificador,
                          est: Estado, once: bool = False):
    """Promodescuentos publica lo que encuentra la comunidad, incluidas tiendas sin cubrir.
    Cada oferta es un evento: se avisa una vez, no hay "volvió a agotarse"."""
    base = p.get("interval_seconds", 300)
    nombre = p["name"]
    vistas = _cargar_vistas()
    while True:
        espera = base
        try:
            resp = await client.get(p["url"], headers=HEADERS, follow_redirects=True)
            if resp.status_code != 200:
                raise ValueError(f"HTTP {resp.status_code}")
            ofertas = leer_rss_ofertas(resp.text)
            est.fallos, est.ciego_desde, est.aviso_ciego_enviado = 0, None, False
            est.ultimo = f"⚪ {len(ofertas)} ofertas recientes de la consola"
            log.info("[%s] %d ofertas recientes de la consola", nombre, len(ofertas))
            for o in ofertas:
                if once or o["id"] in vistas:
                    continue
                vieja = (o["fecha"] and
                         time.time() - o["fecha"].timestamp() > EDAD_MAX_OFERTA_SEG)
                cara = o["precio"] is not None and o["precio"] > float(p["max_price"])
                if vieja or cara or await oferta_expirada(client, o["link"]):
                    log.info("[%s] descartada (%s): %s", nombre,
                             "vieja" if vieja else "cara" if cara else "expirada", o["titulo"][:70])
                    entregada = True
                else:
                    precio = f"${o['precio']:,.2f} MXN" if o["precio"] is not None else "precio no leído"
                    entregada = await notif.enviar(
                        f"🟡 POSIBLE STOCK, verifica: {nombre}\n{o['titulo']}\n{precio}", o["link"])
                if entregada:
                    vistas.add(o["id"])
                    _guardar_vistas(vistas)
        except Exception as e:  # noqa: BLE001 - nunca detener el monitor
            est.fallos += 1
            est.ciego_desde = est.ciego_desde or time.time()
            est.ultimo = f"🙈 {type(e).__name__}: {str(e)[:50]}"
            espera = min(base * (2 ** min(est.fallos, 2)), MAX_ESPERA_BLOQUEO)
            log.info("[%s] CIEGO: %s", nombre, est.ultimo)
            if (not once and not est.aviso_ciego_enviado
                    and time.time() - est.ciego_desde > AVISO_CIEGO_SEG):
                est.aviso_ciego_enviado = await notif.enviar(
                    f"🙈 {nombre}: llevo 30+ min sin poder leerla.", p["url"], urgente=False)
        if once:
            return
        await asyncio.sleep(espera * random.uniform(0.8, 1.2))


# ------------------------------------------------------------------- latido --
def texto_latido(tablero: Tablero) -> str:
    leidas = [n for n, e in tablero.tiendas.items() if e.ciego_desde is None]
    ciegas = [(n, e.ultimo) for n, e in tablero.tiendas.items() if e.ciego_desde is not None]
    lineas = [f"💚 Monitor Zelda activo ({version()}). "
              f"Leyendo {len(leidas)} de {len(tablero.tiendas)} tiendas."]
    lineas += [f"{n}: {u[:70]}" for n, u in ciegas]
    return "\n".join(lineas)


async def latido(cfg: dict, tablero: Tablero, notif: Notificador):
    """Mensaje periódico: si deja de llegar, el celular o el monitor se cayó."""
    horas = cfg.get("heartbeat_times") or []
    # Las horas que ya pasaron hoy no se envían al arrancar; para eso está el aviso de inicio.
    inicio = dt.datetime.now()
    enviados = {f"{inicio:%Y-%m-%d} {h}" for h in horas if inicio.strftime("%H:%M") >= str(h)}
    while horas:
        ahora = dt.datetime.now()
        hoy = ahora.strftime("%Y-%m-%d")
        for h in horas:
            clave = f"{hoy} {h}"
            if ahora.strftime("%H:%M") >= str(h) and clave not in enviados:
                if await notif.enviar(texto_latido(tablero), urgente=False):
                    enviados.add(clave)
        enviados = {c for c in enviados if c.startswith(hoy)}
        await asyncio.sleep(60)


# --------------------------------------------------------------------- main --
def configurar_logs(archivo: str | None):
    manejadores: list[logging.Handler] = [logging.StreamHandler()]
    if archivo:
        # El celular corre semanas: se limita el log a ~6 MB en total.
        manejadores = [logging.handlers.RotatingFileHandler(
            archivo, maxBytes=2_000_000, backupCount=2, encoding="utf-8")]
    logging.basicConfig(level=logging.INFO, handlers=manejadores,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%d/%m %H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--once", action="store_true", help="una pasada de diagnóstico, sin alertas")
    ap.add_argument("--test-alert", action="store_true")
    ap.add_argument("--country", choices=["MX", "US"], help="solo tiendas de ese país")
    ap.add_argument("--no-render", action="store_true",
                    help="omite tiendas con render: true (para celular/Termux sin navegador)")
    ap.add_argument("--log-file", help="escribe el log en este archivo, con rotación")
    args = ap.parse_args()

    configurar_logs(args.log_file)
    cfg = cargar_config(args.config)

    productos = [p for p in cfg["products"] if p.get("enabled", True)
                 and (not args.country or p.get("country") == args.country)
                 and "XXXX" not in str(p.get("url", "")) + str(p.get("item_id", ""))
                 + str(p.get("product_id", ""))]

    # Sin Playwright instalado (ej. Termux) o con --no-render: saltar tiendas que lo necesitan
    try:
        import playwright  # noqa: F401
        hay_navegador = True
    except ImportError:
        hay_navegador = False
    omitidas = []
    if args.no_render or not hay_navegador:
        omitidas = [p["name"] for p in productos if p.get("render")]
        productos = [p for p in productos if not p.get("render")]
        if omitidas:
            log.info("Sin navegador: omito %s", ", ".join(omitidas))

    limits = httpx.Limits(max_connections=20)
    tablero = Tablero({p["name"]: Estado() for p in productos})
    async with httpx.AsyncClient(timeout=20, limits=limits) as client:
        notif = Notificador(cfg, client)
        if args.test_alert:
            ok = await notif.enviar("🧪 Prueba del monitor Switch 2 Zelda", "https://www.nintendo.com")
            print("Entregada." if ok else "NO se entregó: revisa token, chat_id o ntfy_topic.")
            return
        log.info("Vigilando %d tiendas", len(productos))
        if not args.once:
            await notif.enviar(
                f"▶️ Monitor iniciado ({version()}): {len(productos)} tiendas."
                + (f" Sin lectura directa aquí: {', '.join(omitidas)}." if omitidas else ""),
                urgente=False)

        # arranque escalonado para no pegarle a todo al mismo tiempo
        tareas = []
        for i, p in enumerate(productos):
            async def arrancar(p=p, d=i * 1.5):
                await asyncio.sleep(0 if args.once else d)
                funcion = vigilar_ofertas if p.get("type") == "rss_ofertas" else vigilar
                await funcion(p, cfg, client, notif, tablero.tiendas[p["name"]], once=args.once)
            tareas.append(asyncio.create_task(arrancar()))
        if not args.once:
            tareas.append(asyncio.create_task(latido(cfg, tablero, notif)))
        try:
            await asyncio.gather(*tareas)
        finally:
            await cerrar_navegador()

    if args.once:
        print("\n===== RESUMEN =====")
        for nombre, est in tablero.tiendas.items():
            print(f"{nombre:<30} {est.ultimo}")
        if omitidas:
            print(f"\nSin lectura directa (requieren navegador): {', '.join(omitidas)}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
