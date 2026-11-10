"""Convierte la respuesta de cada tienda en un Resultado uniforme.

Regla central: "AGOTADO" exige evidencia. Si una página no permite saber el estado,
el resultado es CIEGO y el monitor lo reporta, en vez de contarlo como sin stock.

Orden de confianza (comprobado contra páginas reales, nov 2026):
  1. Marcadores propios de la tienda (config: sold_out_markers).
  2. Botón de compra real y activo.
  3. Datos estructurados (JSON-LD / microdata). Ojo: Sears, Coppel y GameStop publican
     "InStock" con el producto agotado, por eso solo son definitivos en tiendas
     marcadas con jsonld_fiable: true.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree

from bs4 import BeautifulSoup

DISPONIBLE = "DISPONIBLE"   # señal firme de que se puede comprar
VERIFICAR = "VERIFICAR"     # señales mixtas: mejor avisar y que lo veas tú
AGOTADO = "AGOTADO"         # hay evidencia de que no se puede comprar
CIEGO = "CIEGO"             # no se pudo saber (bloqueo, URL rota, página sin datos)


@dataclass
class Resultado:
    estado: str = CIEGO
    precio: float | None = None
    vendedor: str | None = None
    titulo: str | None = None
    bloqueado: bool = False       # la tienda nos rechazó: aplicar espera larga
    motivo: str = ""
    notas: list[str] = field(default_factory=list)


FRASES_BLOQUEO = (
    "captcha", "robot check", "are you a human", "access denied", "press & hold",
    "verify you are human", "request unsuccessful", "pardon our interruption",
    "enter the characters you see", "unusual traffic", "acceso denegado",
)
TITULO_DEFAULT = ("zelda", "tloz")   # Sears la titula "Tloz 40Th Anniversary"
EXCLUIR_DEFAULT = ("pro controller", "control pro", "funda", "estuche", "amiibo")

RE_COMPRAR = re.compile(
    r"(agregar|añadir|anadir)\s+(a\s+)?(al|la|mi|tu)?\s*(carrito|bolsa)"
    r"|comprar\s+ahora|^comprar$|add\s+to\s+cart|buy\s+now|ship\s+it|pick\s+it\s+up"
    r"|pre-?order\s+now|^pre-?order$|reservar\s+ahora|^preventa$",
    re.I,
)
RE_ZONA_AJENA = re.compile(
    r"carousel|carrusel|recommend|related|sponsor|swiper|slick|similar|upsell|loading|skeleton",
    re.I,
)
RE_DISP_SI = re.compile(r"instock|limitedavailability|onlineonly|preorder|presale|backorder")
RE_DISP_NO = re.compile(r"outofstock|soldout|discontinued")


def normalizar(texto: str | None) -> str:
    """Minúsculas y sin acentos: 'Amazon México' == 'amazon mexico'."""
    base = unicodedata.normalize("NFD", texto or "")
    return "".join(c for c in base if unicodedata.category(c) != "Mn").lower()


def parse_precio(valor) -> float | None:
    """Acepta 14499, '14499.00', '$14,499.00', '14.499,00', '519.99'."""
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    s = re.sub(r"[^\d.,]", "", str(valor))
    if not s:
        return None
    if "," in s and "." in s:
        # el separador que aparece al final es el decimal
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        # '14,499' -> miles ; '519,99' -> decimal
        partes = s.split(",")
        s = s.replace(",", "") if len(partes[-1]) == 3 else s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def detectar_bloqueo(status: int, html: str) -> bool:
    if status in (401, 403, 429, 503):
        return True
    # Una página real de producto pesa cientos de KB; un reto anti-bot, muy poco.
    if len(html) >= 60000:
        return False
    bajo = html[:20000].lower()
    return any(f in bajo for f in FRASES_BLOQUEO)


def titulo_valido(titulo: str | None, p: dict) -> bool:
    """¿La página es de la consola? Evita vigilar un control o una categoría."""
    if not titulo:
        return True   # sin título no se descarta aquí; deciden las demás señales
    t = normalizar(titulo)
    if any(normalizar(x) in t for x in p.get("must_exclude", EXCLUIR_DEFAULT)):
        return False
    return any(normalizar(x) in t for x in p.get("must_contain", TITULO_DEFAULT))


# ------------------------------------------------------- datos estructurados ---
def _nodos_jsonld(soup: BeautifulSoup):
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except (json.JSONDecodeError, TypeError):
            continue
        pila = [data]
        while pila:
            nodo = pila.pop(0)     # conserva el orden del documento
            if isinstance(nodo, list):
                pila[:0] = nodo
            elif isinstance(nodo, dict):
                yield nodo
                for clave in ("@graph", "hasVariant"):
                    if clave in nodo:
                        pila.insert(0, nodo[clave])


def _ofertas(producto: dict) -> list[dict]:
    crudo = producto.get("offers") or []
    crudo = crudo if isinstance(crudo, list) else [crudo]
    salida: list[dict] = []
    for o in crudo:
        if isinstance(o, dict):
            salida.append(o)
            internas = o.get("offers")
            if isinstance(internas, list):   # AggregateOffer
                salida.extend(x for x in internas if isinstance(x, dict))
    return salida


def _leer_jsonld(soup: BeautifulSoup, p: dict) -> dict:
    """Devuelve disponibilidad ('si'/'no'/None), precio, vendedor y nombre."""
    productos = []
    for nodo in _nodos_jsonld(soup):
        tipo = nodo.get("@type")
        tipos = tipo if isinstance(tipo, list) else [tipo]
        if "Product" in tipos and _ofertas(nodo):
            productos.append(nodo)
    # Con varios productos (accesorios, relacionados) se elige el que es la consola.
    elegido = next((x for x in productos if titulo_valido(_nombre(x), p) and _nombre(x)), None)
    if elegido is None and len(productos) == 1:
        elegido = productos[0]

    info = {"disp": None, "precio": None, "vendedor": None, "nombre": None}
    if elegido is None:
        return info
    info["nombre"] = _nombre(elegido)
    for o in _ofertas(elegido):
        disp = str(o.get("availability", "")).lower()
        precio = parse_precio(o.get("price") if o.get("price") is not None else o.get("lowPrice"))
        vendedor = o.get("seller")
        vendedor = vendedor.get("name") if isinstance(vendedor, dict) else vendedor
        if info["precio"] is None:
            info["precio"] = precio
        info["vendedor"] = info["vendedor"] or vendedor
        if RE_DISP_SI.search(disp):
            info.update(disp="si", precio=precio if precio is not None else info["precio"],
                        vendedor=vendedor or info["vendedor"])
            return info
        if RE_DISP_NO.search(disp):
            info["disp"] = "no"
    return info


def _nombre(nodo: dict) -> str | None:
    n = nodo.get("name")
    return html_lib.unescape(n) if isinstance(n, str) else None


def _leer_microdata(soup: BeautifulSoup) -> dict:
    """<meta itemprop="availability" ...>. Se ignoran las plantillas JS ({{...}})."""
    info = {"disp": None, "precio": None}
    for tag in soup.find_all(attrs={"itemprop": "availability"}):
        valor = (tag.get("content") or tag.get("href") or "").lower()
        if "{{" in valor:
            continue
        if RE_DISP_SI.search(valor):
            info["disp"] = "si"
            break
        if RE_DISP_NO.search(valor):
            info["disp"] = "no"
            break
    for tag in soup.find_all(attrs={"itemprop": ["price", "lowPrice"]}):
        precio = parse_precio(tag.get("content"))
        if precio:
            info["precio"] = precio
            break
    return info


def _precio_extra(soup: BeautifulSoup, html: str) -> float | None:
    meta = (soup.find("meta", attrs={"property": "product:price:amount"})
            or soup.find("meta", attrs={"property": "og:price:amount"}))
    if meta and parse_precio(meta.get("content")):
        return parse_precio(meta.get("content"))
    m = re.search(r'data-js-sales-price="([\d.,]+)"', html)   # Palacio de Hierro
    return parse_precio(m.group(1)) if m else None


# ------------------------------------------------------------------- botones ---
def _boton_inactivo(tag) -> bool:
    if tag.has_attr("disabled") or str(tag.get("aria-disabled", "")).lower() == "true":
        return True
    clases = tag.get("class") or []
    return any("disabled" in c.lower() for c in clases)


def _en_zona_ajena(tag) -> bool:
    """True si el botón está en un carrusel, navegación o sección de relacionados."""
    for padre in tag.parents:
        if padre.name in ("nav", "header", "footer", "aside"):
            return True
        marca = " ".join(padre.get("class") or []) + " " + str(padre.get("data-test", ""))
        if RE_ZONA_AJENA.search(marca):
            return True
    return False


def leer_botones(soup: BeautifulSoup, selector: str | None = None) -> dict:
    """Solo cuenta botones de compra de la zona principal del producto.

    Con `selector` (config: buy_selector) se usa únicamente el botón de esa tienda: sirve
    cuando sus carruseles tienen botones de compra con clases que no los delatan (Walmart)."""
    activo, inactivo, textos = False, False, []
    if selector:
        for tag in soup.select(selector):
            if _boton_inactivo(tag):
                inactivo = True
            else:
                activo = True
                textos.append(re.sub(r"\s+", " ", tag.get_text(" ", strip=True))[:40] or "botón de compra")
        return {"activo": activo, "inactivo": inactivo, "textos": textos[:3]}
    candidatos = soup.find_all(["button", "input"]) + soup.find_all(attrs={"role": "button"})
    for tag in candidatos:
        texto = tag.get_text(" ", strip=True) or tag.get("value") or tag.get("aria-label") or ""
        texto = re.sub(r"\s+", " ", str(texto)).strip()
        if not texto or len(texto) > 60 or not RE_COMPRAR.search(texto):
            continue
        if _en_zona_ajena(tag):
            continue
        if _boton_inactivo(tag):
            inactivo = True
        else:
            activo = True
            textos.append(texto)
    return {"activo": activo, "inactivo": inactivo, "textos": textos[:3]}


# -------------------------------------------------------------- páginas HTML ---
def analizar_pagina(html: str, status: int, p: dict) -> Resultado:
    r = Resultado()
    if detectar_bloqueo(status, html):
        r.bloqueado = True
        r.motivo = f"bloqueado (HTTP {status})"
        return r
    if status >= 400:
        r.motivo = f"HTTP {status}: URL rota o tienda no la muestra"
        return r

    soup = BeautifulSoup(html, "html.parser")
    titulo_doc = soup.title.get_text(strip=True) if soup.title else None
    ld = _leer_jsonld(soup, p)
    micro = _leer_microdata(soup)
    r.titulo = ld["nombre"] or titulo_doc
    r.vendedor = ld["vendedor"]
    if not r.vendedor:
        m = re.search(r'"sellerDisplayName":"([^"]+)"', html)
        r.vendedor = m.group(1) if m else None
    r.precio = ld["precio"] if ld["precio"] is not None else micro["precio"]
    if r.precio is None:
        r.precio = _precio_extra(soup, html)

    if not titulo_valido(r.titulo, p):
        r.motivo = f"la página no es la consola: {(r.titulo or '')[:60]!r}"
        return r

    disp = ld["disp"] or micro["disp"]
    fuente_datos = "jsonld" if ld["disp"] else ("microdata" if micro["disp"] else None)
    botones = leer_botones(soup, p.get("buy_selector"))
    r.notas = [f"datos={disp or '-'}" + (f"({fuente_datos})" if fuente_datos else ""),
               f"boton={'activo' if botones['activo'] else 'inactivo' if botones['inactivo'] else '-'}"]

    # 1. Marcador propio de la tienda: manda sobre todo lo demás.
    for marca in p.get("sold_out_markers") or ():
        if marca in html:
            r.estado, r.motivo = AGOTADO, f"marcador: {marca}"
            return r
    for patron in p.get("sold_out_regex") or ():   # cuando el texto suelto es ambiguo
        if re.search(patron, html, re.S):
            r.estado, r.motivo = AGOTADO, "marcador de la tienda: agotado"
            return r

    # 2. Botón activo.
    if botones["activo"]:
        if disp == "no":
            r.estado, r.motivo = VERIFICAR, "botón activo, pero los datos dicen agotado"
        else:
            r.estado, r.motivo = DISPONIBLE, f"botón activo: {botones['textos'][0]}"
        return r

    # 3. Datos estructurados.
    if disp == "si":
        if p.get("jsonld_fiable"):
            r.estado, r.motivo = DISPONIBLE, f"{fuente_datos}: en stock"
        else:
            r.estado, r.motivo = VERIFICAR, f"{fuente_datos} dice en stock, sin botón activo"
        return r
    if disp == "no":
        r.estado, r.motivo = AGOTADO, f"{fuente_datos}: agotado"
        return r
    if botones["inactivo"]:
        r.estado, r.motivo = AGOTADO, "botón de compra inactivo"
        return r

    r.motivo = "sin señales de stock en la página (puede requerir navegador)"
    return r


# ----------------------------------------------------------------- Amazon ---
SELECTORES_PRECIO_AMAZON = (
    "#corePrice_feature_div .a-offscreen", "#corePriceDisplay_desktop_feature_div .a-offscreen",
    "#apex_desktop .a-offscreen", "#price_inside_buybox",
    "#tp_price_block_total_price_ww .a-offscreen",
)
SELECTORES_VENDEDOR_AMAZON = (
    "#offer-display-features", "#merchantInfoFeature_feature_div", "#tabular-buybox",
    "#merchant-info", "#sellerProfileTriggerId",
)


def analizar_amazon(html: str, status: int, p: dict) -> Resultado:
    r = Resultado()
    if "validatecaptcha" in html[:20000].lower():
        r.bloqueado = True
        r.motivo = "Amazon pidió captcha; se espera más antes de reintentar"
        return r
    if detectar_bloqueo(status, html):
        r.bloqueado = True
        r.motivo = f"bloqueado (HTTP {status})"
        return r
    if status >= 400:
        r.motivo = f"HTTP {status}: URL rota"
        return r

    soup = BeautifulSoup(html, "html.parser")
    t = soup.select_one("#productTitle")
    r.titulo = t.get_text(strip=True) if t else None
    if not t:
        r.motivo = "Amazon no mostró la ficha del producto"
        return r
    if not titulo_valido(r.titulo, p):
        r.motivo = f"la página no es la consola: {r.titulo[:60]!r}"
        return r

    # Solo selectores del recuadro de compra: ".a-price" suelto toma precios de carruseles.
    for sel in SELECTORES_PRECIO_AMAZON:
        nodo = soup.select_one(sel)
        if nodo and parse_precio(nodo.get_text()):
            r.precio = parse_precio(nodo.get_text())
            break
    vendedores = []
    for sel in SELECTORES_VENDEDOR_AMAZON:
        nodo = soup.select_one(sel)
        txt = re.sub(r"\s+", " ", nodo.get_text(" ", strip=True)) if nodo else ""
        if txt:
            vendedores.append(txt)
    r.vendedor = " | ".join(vendedores)[:300] or None

    # El texto en esta caja debe buscarse dentro del elemento: "outOfStockBuyBox" también
    # aparece como cadena en el JavaScript de páginas CON stock.
    caja = soup.select_one("#outOfStockBuyBox_feature_div")
    caja_txt = normalizar(caja.get_text(" ", strip=True)) if caja else ""
    disp = soup.select_one("#availability")
    disp_txt = normalizar(disp.get_text(" ", strip=True)) if disp else ""

    if any(f in caja_txt + " " + disp_txt for f in (
            "no puede enviarse", "cannot be shipped", "can't be shipped", "doesn't ship")):
        r.motivo = "Amazon no revela el stock para esta ubicación (no envía aquí)"
        return r
    if soup.select_one("input#add-to-cart-button, input#buy-now-button"):
        r.estado, r.motivo = DISPONIBLE, "botón activo: agregar al carrito"
        return r
    if caja_txt or "no disponible" in disp_txt or "unavailable" in disp_txt:
        r.estado, r.motivo = AGOTADO, "recuadro de compra: no disponible"
        return r
    if soup.select_one("#buybox-see-all-buying-choices, #buybox-see-all-buying-choices-announce"):
        r.estado, r.motivo = AGOTADO, "solo ofertas de otros vendedores"
        return r
    r.motivo = "Amazon: sin señales claras en el recuadro de compra"
    return r


# ----------------------------------------------------------------- Elektra ---
def analizar_elektra(html: str, status: int, p: dict) -> Resultado:
    """Tienda VTEX: cada vendedor publica sus piezas en los datos de la página.

    El botón no sirve (viene desactivado hasta que carga JavaScript) y las fichas pesan
    ~3.4 MB, así que se usan expresiones regulares en vez de analizar todo el HTML."""
    r = Resultado()
    if detectar_bloqueo(status, html):
        r.bloqueado = True
        r.motivo = f"bloqueado (HTTP {status})"
        return r
    if status >= 400:
        r.motivo = f"HTTP {status}: URL rota"
        return r

    m = re.search(r"elektra\.mx/([^/?#]+)/p", p.get("url", ""))
    if not m:
        r.motivo = "URL de Elektra no reconocida"
        return r
    slug = re.escape(m.group(1))
    nombre = re.search(rf'"Product:{slug}":\{{(?:(?!"Product:).)*?"productName"\s*:\s*"([^"]+)"', html, re.S) \
        or re.search(r'"productName"\s*:\s*"([^"]+)"', html)
    r.titulo = nombre.group(1) if nombre else None
    if not titulo_valido(r.titulo, p):
        r.motivo = f"la página no es la consola: {(r.titulo or '')[:60]!r}"
        return r

    vendedores = re.findall(
        rf'"Product:{slug}\.items\.0\.sellers\.(\d+)":\{{"sellerId":"[^"]*","sellerName":"([^"]*)"', html)
    ofertas = []
    for indice, vendedor in vendedores:
        oferta = re.search(
            rf'"\$Product:{slug}\.items\.0\.sellers\.{indice}\.commertialOffer":\{{[^{{}}]*?'
            r'"Price":([\d.]+)[^{}]*?"AvailableQuantity":(\d+)', html)
        if oferta:
            ofertas.append((vendedor, float(oferta.group(1)), int(oferta.group(2))))
    if not ofertas:
        # Al agotarse, Elektra oculta la ficha: la ruta y la consulta del producto siguen,
        # pero sin datos de venta, y el navegador muestra "Parece que este producto se agotó".
        ruta = re.search(r'"route":\{"domain":"store","id":"store\.product"', html)
        consulta = re.search(rf'"ROOT_QUERY":\{{"product\([^)]*{slug}', html)
        if ruta and consulta and not re.search(r'"\$?Product:', html):
            r.estado, r.motivo = AGOTADO, "Elektra ocultó la ficha (así la marca cuando se agota)"
        else:
            r.motivo = "Elektra: la página no trae datos de vendedores"
        return r

    con_piezas = [o for o in ofertas if o[2] > 0]
    if not con_piezas:
        r.vendedor = ofertas[0][0]
        r.estado, r.motivo = AGOTADO, "0 piezas disponibles"
        return r
    # Si hay varios vendedores con piezas, se prefiere a la tienda oficial.
    elegida = next((o for o in con_piezas if normalizar(o[0]) == "elektra"), con_piezas[0])
    r.vendedor, r.precio = elegida[0], elegida[1] or None
    r.estado, r.motivo = DISPONIBLE, f"{elegida[2]} piezas disponibles"
    return r


# ------------------------------------------------------ fuentes de terceros ---
def analizar_nowinstock(html: str, status: int, p: dict) -> Resultado:
    """Lee la fila de una tienda en el rastreador NowInStock.

    Es información de terceros y puede ir atrasada, así que "en stock" nunca pasa de VERIFICAR."""
    r = Resultado(titulo="Switch 2 Zelda 40th Anniversary")
    if detectar_bloqueo(status, html):
        r.bloqueado = True
        r.motivo = f"NowInStock nos rechazó (HTTP {status})"
        return r
    if status >= 400:
        r.motivo = f"NowInStock: HTTP {status}"
        return r

    tienda = normalizar(p["tracker_store"])
    for fila in BeautifulSoup(html, "html.parser").find_all("tr"):
        celdas = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)) for td in fila.find_all("td")]
        if len(celdas) != 4:     # el historial de la misma página tiene otra forma
            continue
        nombre = normalizar(celdas[0])
        if not nombre.endswith(f": {tienda}") or "console" not in nombre or not titulo_valido(nombre, p):
            continue
        estado = normalizar(celdas[1])
        r.precio = parse_precio(celdas[2])
        if re.search(r"\bout of stock\b|\bsold out\b", estado):
            r.estado, r.motivo = AGOTADO, f"NowInStock: agotado (última vez: {celdas[3]})"
        elif re.search(r"\bin stock\b|pre-?order", estado):
            r.estado, r.motivo = VERIFICAR, f"NowInStock la marca «{celdas[1]}» (dato de un tercero)"
        else:
            r.motivo = f"NowInStock: estado desconocido {celdas[1]!r}"
        return r
    r.motivo = f"NowInStock: no encontré la fila de {p['tracker_store']}"
    return r


RE_EXCLUIR_OFERTA = re.compile(r"control|funda|estuche|amiibo|\bcase\b|\bmica\b|protector|\bjuego\b")


PRECIO_MIN_CONSOLA = 8000   # MXN: juegos y controles cuestan menos de 3,000


def oferta_es_la_consola(titulo: str, precio: float | None = None) -> bool:
    """Las tiendas nombran la consola de muchas formas: Coppel la llama "Nintendo Switch 2 de
    256 GB Edición The Legend of Zelda: Ocarina Of Time". Se acepta por el título o, si el
    título es ambiguo, por el precio, que separa la consola de juegos y accesorios."""
    t = normalizar(titulo)
    if "zelda" not in t or "switch" not in t or RE_EXCLUIR_OFERTA.search(t):
        return False
    if re.search(r"consola|console|aniversario|anniversary|40th|\b256 ?gb\b"
                 r"|(edicion|edition) (the legend of )?zelda|zelda (edition|edicion)", t):
        return True
    return precio is not None and precio >= PRECIO_MIN_CONSOLA


def leer_rss_ofertas(xml: str) -> list[dict]:
    """Ofertas del RSS de Promodescuentos que son la consola, de más nueva a más vieja."""
    salida = []
    for item in ElementTree.fromstring(xml).iter("item"):
        titulo = (item.findtext("title") or "").strip()
        descripcion = item.findtext("description") or ""
        monto = re.search(r"\$\s*([\d.,]+)", descripcion) or re.search(r"\$\s*([\d.,]+)", titulo)
        if not oferta_es_la_consola(titulo, parse_precio(monto.group(1)) if monto else None):
            continue
        try:
            fecha = parsedate_to_datetime(item.findtext("pubDate") or "")
        except (TypeError, ValueError):
            fecha = None
        salida.append({
            "id": (item.findtext("guid") or item.findtext("link") or titulo).strip(),
            "titulo": titulo, "link": (item.findtext("link") or "").strip(),
            "precio": parse_precio(monto.group(1)) if monto else None, "fecha": fecha,
        })
    return salida


# ---------------------------------------------------------- Mercado Libre ---
def parse_ml_producto(data: dict) -> Resultado:
    """GET /products/{id} (catálogo). Usa el ganador de la buy box."""
    r = Resultado(titulo=data.get("name"), notas=["ml-producto"])
    bb = data.get("buy_box_winner") or {}
    if bb and ((bb.get("available_quantity") or 0) > 0 or bb.get("item_id")):
        r.estado, r.motivo = DISPONIBLE, "buy box con vendedor"
        r.precio = parse_precio(bb.get("price"))
        oficial = bb.get("official_store_id")
        r.vendedor = f"seller:{bb.get('seller_id')}" + (f" oficial:{oficial}" if oficial else "")
    else:
        r.estado, r.motivo = AGOTADO, "catálogo sin buy box"
    return r


def parse_ml_item(data: dict) -> Resultado:
    """GET /items/{id} (publicación concreta)."""
    r = Resultado(titulo=data.get("title"), notas=["ml-item"])
    activo = data.get("status") == "active" and (data.get("available_quantity") or 0) > 0
    r.estado, r.motivo = (DISPONIBLE, "publicación activa") if activo else (AGOTADO, "sin existencias")
    r.precio = parse_precio(data.get("price"))
    oficial = data.get("official_store_id")
    r.vendedor = f"seller:{data.get('seller_id')}" + (f" oficial:{oficial}" if oficial else "")
    return r
