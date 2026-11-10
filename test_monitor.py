"""Pruebas sin red. Los marcadores imitan lo observado en páginas reales (nov 2026).

Correr:  python -m unittest test_monitor -v
"""
import asyncio
import datetime as dt
import json
import os
import tempfile
import unittest
from email.utils import format_datetime
from unittest.mock import patch

import httpx

from monitor import Estado, Notificador, cargar_config, evaluar, vigilar, vigilar_ofertas
from parsers import (AGOTADO, CIEGO, DISPONIBLE, VERIFICAR, Resultado, analizar_amazon,
                     analizar_elektra, analizar_nowinstock, analizar_pagina, leer_rss_ofertas,
                     oferta_es_la_consola, parse_precio)

MX = {"max_price": 14499, "country": "MX"}
RELLENO = "x" * 61000   # las páginas reales pesan más que un reto anti-bot


def pagina(ld=None, cuerpo="", titulo="Nintendo Switch 2 Zelda 40th"):
    script = f'<script type="application/ld+json">{ld}</script>' if ld else ""
    return f"<html><head><title>{titulo}</title>{script}</head><body>{cuerpo}<!--{RELLENO}--></body></html>"


def oferta(disp, precio='"14499"', nombre="Switch 2 Zelda"):
    return ('{"@type":"Product","name":"%s","offers":{"@type":"Offer","price":%s,'
            '"availability":"https://schema.org/%s"}}' % (nombre, precio, disp))


class Pagina(unittest.TestCase):
    def test_jsonld_miente_y_el_marcador_manda(self):      # Sears
        p = {**MX, "sold_out_markers": ["productoAgotado"]}
        html = pagina(oferta("InStock"), '<div class="x_productoAgotado__a">¡Producto no disponible!</div>')
        self.assertEqual(analizar_pagina(html, 200, p).estado, AGOTADO)

    def test_titulo_tloz_es_valido(self):                  # Sears
        html = pagina(oferta("InStock", nombre="Consola Nintendo Switch 2 Tloz 40Th"),
                      "<button>Agregar a la bolsa</button>", titulo="Consola Tloz")
        self.assertEqual(analizar_pagina(html, 200, MX).estado, DISPONIBLE)

    def test_jsonld_en_stock_sin_boton_pide_verificar(self):
        self.assertEqual(analizar_pagina(pagina(oferta("InStock")), 200, MX).estado, VERIFICAR)

    def test_jsonld_fiable_es_definitivo(self):            # Walmart, Aurrerá, Nintendo
        p = {**MX, "jsonld_fiable": True}
        self.assertEqual(analizar_pagina(pagina(oferta("InStock")), 200, p).estado, DISPONIBLE)
        self.assertEqual(analizar_pagina(pagina(oferta("OutOfStock")), 200, p).estado, AGOTADO)

    def test_preventa_cuenta_como_stock(self):
        p = {**MX, "jsonld_fiable": True}
        self.assertEqual(analizar_pagina(pagina(oferta("PreOrder")), 200, p).estado, DISPONIBLE)

    def test_boton_activo_contra_datos_agotado_pide_verificar(self):
        html = pagina(oferta("OutOfStock"), "<button>Agregar al carrito</button>")
        self.assertEqual(analizar_pagina(html, 200, MX).estado, VERIFICAR)

    def test_anadir_a_la_bolsa_activo(self):               # Palacio
        html = pagina(cuerpo='<button class="b-add_to_cart-btn">Añadir a la bolsa</button>')
        self.assertEqual(analizar_pagina(html, 200, MX).estado, DISPONIBLE)

    def test_boton_con_clase_disabled_es_inactivo(self):   # Palacio
        html = pagina(cuerpo='<button class="b-add_to_cart-btn m-disabled">Añadir a la bolsa</button>')
        self.assertEqual(analizar_pagina(html, 200, MX).estado, AGOTADO)

    def test_microdata_ignora_plantillas(self):            # Palacio
        html = pagina(cuerpo='<meta itemprop="availability" content="{{x.schema}}"/>'
                             '<meta itemprop="availability" content="http://schema.org/OutOfStock"/>')
        self.assertEqual(analizar_pagina(html, 200, MX).estado, AGOTADO)

    def test_boton_en_carrusel_no_cuenta(self):
        html = pagina(cuerpo='<div class="product-carousel"><button>Agregar al carrito</button></div>')
        self.assertEqual(analizar_pagina(html, 200, MX).estado, CIEGO)

    def test_boton_de_carga_no_cuenta(self):               # Target
        html = pagina(cuerpo='<div data-test="module-add-to-cart-loading">'
                             '<button disabled>Add to cart</button></div>')
        self.assertEqual(analizar_pagina(html, 200, MX).estado, CIEGO)

    def test_agotado_en_otro_producto_no_oculta_stock(self):
        html = pagina(cuerpo='<button>Agregar al carrito</button><div>Mario Kart agotado</div>')
        self.assertEqual(analizar_pagina(html, 200, MX).estado, DISPONIBLE)

    def test_elige_la_consola_entre_varios_productos(self):
        ld = "[%s,%s]" % (oferta("OutOfStock", '"299"', "Funda Zelda"), oferta("InStock"))
        r = analizar_pagina(pagina(ld), 200, {**MX, "jsonld_fiable": True})
        self.assertEqual((r.estado, r.precio), (DISPONIBLE, 14499.0))

    def test_product_group(self):
        ld = '{"@type":"ProductGroup","hasVariant":[%s]}' % oferta("InStock")
        self.assertEqual(analizar_pagina(pagina(ld), 200, {**MX, "jsonld_fiable": True}).estado, DISPONIBLE)

    def test_otro_producto_es_ciego(self):                 # el enlace Target del Pro Controller
        html = pagina(cuerpo="<button>Add to cart</button>", titulo="Switch 2 Pro Controller Zelda 40th")
        self.assertEqual(analizar_pagina(html, 200, MX).estado, CIEGO)

    def test_categoria_es_ciego(self):                     # Costco redirigido
        html = pagina(cuerpo="<button>Agregar al carrito</button>", titulo="Nintendo Switch | Costco")
        self.assertEqual(analizar_pagina(html, 200, MX).estado, CIEGO)

    def test_404_no_es_agotado(self):                      # Walmart US, Liverpool
        r = analizar_pagina(pagina(), 404, MX)
        self.assertEqual((r.estado, r.bloqueado), (CIEGO, False))

    def test_403_es_bloqueo(self):                         # Coppel, GameStop
        r = analizar_pagina("<html>denied</html>", 403, MX)
        self.assertEqual((r.estado, r.bloqueado), (CIEGO, True))

    def test_reto_corto_no_es_agotado(self):
        html = '<html><title>Zelda</title><script src="/_sec/cp.js"></script></html>'
        self.assertEqual(analizar_pagina(html, 200, MX).estado, CIEGO)


def amazon(cuerpo):
    return f'<html><span id="productTitle">Nintendo Switch 2 The Legend of Zelda</span>{cuerpo}<!--{RELLENO}--></html>'


class Amazon(unittest.TestCase):
    def test_con_boton(self):
        html = amazon('<div id="offer-display-features">Remitente / Vendedor Amazon Estados Unidos</div>'
                      '<div id="corePrice_feature_div"><span class="a-offscreen">$14,499.00</span></div>'
                      '<input id="add-to-cart-button"/>')
        r = analizar_amazon(html, 200, MX)
        self.assertEqual((r.estado, r.precio), (DISPONIBLE, 14499.0))
        self.assertEqual(evaluar({**MX, "require_seller": ["vendedor amazon"]}, r)[0], DISPONIBLE)

    def test_cadena_en_javascript_no_es_agotado(self):
        html = amazon('<script>{"dtu":"outOfStockBuyBox_feature_div"}</script><input id="add-to-cart-button"/>')
        self.assertEqual(analizar_amazon(html, 200, MX).estado, DISPONIBLE)

    def test_agotado(self):
        html = amazon('<div id="outOfStockBuyBox_feature_div">No disponible por el momento.</div>')
        self.assertEqual(analizar_amazon(html, 200, MX).estado, AGOTADO)

    def test_no_envia_aqui_es_ciego(self):                 # Amazon US desde México
        html = amazon('<div id="outOfStockBuyBox_feature_div">No puede enviarse este producto</div>')
        self.assertEqual(analizar_amazon(html, 200, MX).estado, CIEGO)

    def test_precio_de_carrusel_no_se_toma(self):
        html = amazon('<div class="a-price"><span class="a-offscreen">$1,449.00</span></div>'
                      '<div id="outOfStockBuyBox_feature_div">No disponible</div>')
        self.assertIsNone(analizar_amazon(html, 200, MX).precio)


class Evaluar(unittest.TestCase):
    def r(self, **k):
        return Resultado(**{"estado": DISPONIBLE, "precio": 14499.0, "titulo": "Zelda", **k})

    def test_msrp_exacto_avisa(self):
        self.assertEqual(evaluar(MX, self.r())[0], DISPONIBLE)

    def test_sobre_msrp_no_avisa(self):
        self.assertIsNone(evaluar(MX, self.r(precio=14500.0))[0])

    def test_sin_precio_avisa_para_verificar(self):
        self.assertEqual(evaluar(MX, self.r(precio=None))[0], VERIFICAR)

    def test_sin_vendedor_avisa_para_verificar(self):
        self.assertEqual(evaluar({**MX, "require_seller": ["Best Buy"]}, self.r())[0], VERIFICAR)

    def test_revendedor_no_avisa(self):
        p = {**MX, "require_seller": ["vendedor amazon"]}
        self.assertIsNone(evaluar(p, self.r(vendedor="Remitente Amazon Vendedor GamerShop"))[0])

    def test_vendedor_sin_acentos(self):
        p = {**MX, "require_seller": ["Amazon México"]}
        self.assertEqual(evaluar(p, self.r(vendedor="Vendido por Amazon Mexico"))[0], DISPONIBLE)

    def test_precio_raro_pide_verificar(self):
        self.assertEqual(evaluar(MX, self.r(precio=1449.0))[0], VERIFICAR)

    def test_tope_de_nivel_verificar(self):                 # Nintendo Store
        p = {**MX, "max_alert_level": VERIFICAR}
        self.assertEqual(evaluar(p, self.r())[0], VERIFICAR)
        self.assertIsNone(evaluar(p, self.r(precio=99999.0))[0])

    def test_agotado_y_ciego_no_avisan(self):
        self.assertIsNone(evaluar(MX, self.r(estado=AGOTADO))[0])
        self.assertIsNone(evaluar(MX, self.r(estado=CIEGO))[0])


class _Fin(BaseException):
    """Termina el bucle infinito de vigilar() al acabarse las páginas simuladas."""


class FlujoDeAlertas(unittest.IsolatedAsyncioTestCase):
    """Corre vigilar() de verdad con red simulada y un reloj falso."""
    STOCK = pagina(oferta("InStock"))
    AGOTADA = pagina(oferta("OutOfStock"))
    P = {**MX, "name": "Tienda", "url": "https://tienda.test/p", "jsonld_fiable": True}

    async def correr(self, paginas, telegram=(), intervalo=45):
        paginas, telegram = list(paginas), list(telegram)
        enviados, reloj = [], [1000.0]
        dormir_real = asyncio.sleep

        def red(req):
            if "api.telegram.org" in str(req.url):
                codigo = telegram.pop(0) if telegram else 200
                if codigo == 200:
                    enviados.append(json.loads(req.content))
                return httpx.Response(codigo, json={})
            if not paginas:
                raise _Fin()
            return httpx.Response(200, text=paginas.pop(0))

        async def dormir(seg):
            reloj[0] += seg
            await dormir_real(0)

        cfg = {"telegram": {"bot_token": "T", "chat_id": "1"}, "interval_seconds": intervalo,
               "reminder_minutes": 10}
        async with httpx.AsyncClient(transport=httpx.MockTransport(red)) as client:
            with patch("monitor.asyncio.sleep", dormir), patch("monitor.time.time", lambda: reloj[0]):
                with self.assertRaises(_Fin):
                    await vigilar(self.P, cfg, client, Notificador(cfg, client), Estado())
        return enviados

    async def test_un_aviso_por_cada_restock(self):
        e = await self.correr([self.AGOTADA, self.STOCK, self.STOCK, self.AGOTADA, self.STOCK])
        self.assertEqual(len(e), 2)
        self.assertIn("HAY STOCK", e[0]["text"])
        self.assertIn("https://tienda.test/p", e[0]["text"])
        self.assertFalse(e[0]["disable_notification"])

    async def test_alerta_fallida_se_reintenta(self):
        e = await self.correr([self.STOCK, self.STOCK, self.STOCK], telegram=[400])
        self.assertEqual(len(e), 1)

    async def test_recordatorio_si_sigue_disponible(self):
        e = await self.correr([self.STOCK, self.STOCK, self.STOCK], intervalo=800)
        self.assertGreaterEqual(len(e), 2)
        self.assertIn("Sigue disponible", e[1]["text"])

    async def test_ciego_avisa_una_sola_vez_y_sin_urgencia(self):
        e = await self.correr(["<html><title>Zelda</title>" + RELLENO + "</html>"] * 6, intervalo=600)
        self.assertEqual(len(e), 1)
        self.assertIn("30+ min", e[0]["text"])
        self.assertTrue(e[0]["disable_notification"])


class FlujoNintendo(unittest.IsolatedAsyncioTestCase):
    """Stock que entra y sale en lotes (Nintendo Store, 10 nov 2026)."""
    P = {**FlujoDeAlertas.P, "max_alert_level": VERIFICAR, "reminder_minutes": 0,
         "alert_note": "reintenta agregar al carrito"}
    correr = FlujoDeAlertas.correr

    async def test_avisa_cada_lote_como_verificar_sin_recordatorios(self):
        S, A = FlujoDeAlertas.STOCK, FlujoDeAlertas.AGOTADA
        e = await self.correr([S, S, S, A, S, S, A, S], intervalo=900)
        self.assertEqual(len(e), 3)                      # una por cada entrada a stock
        for m in e:
            self.assertIn("POSIBLE STOCK", m["text"])
            self.assertIn("reintenta agregar al carrito", m["text"])
            self.assertFalse(m["disable_notification"])  # sigue siendo urgente


WALMART = {**MX,
           "buy_selector": '[data-testid="add-to-cart-section"] [data-automation-id="atc"]',
           "sold_out_regex": ['data-testid="add-to-cart-section"(?:(?!</section>).){0,1500}?>Agotado<']}


class Correcciones(unittest.TestCase):
    """Bugs reportados el 8 nov 2026."""

    def test_walmart_agotado_en_seccion_de_compra_manda(self):
        html = pagina(oferta("InStock"), '<section><div data-testid="add-to-cart-section"><div>'
                      '<div class="b">Agotado</div></div></div></section>'
                      '<div class="ld_i"><button>Agregar al carrito</button></div>')
        self.assertEqual(analizar_pagina(html, 200, WALMART).estado, AGOTADO)

    def test_walmart_ignora_botones_de_carruseles(self):
        html = pagina(oferta("InStock"), '<div class="ld_i"><button>Agregar al carrito</button></div>')
        self.assertEqual(analizar_pagina(html, 200, WALMART).estado, VERIFICAR)

    def test_walmart_boton_de_la_ficha_cuenta(self):
        html = pagina(oferta("InStock"), '<div data-testid="add-to-cart-section">'
                      '<button data-automation-id="atc">Agregar al carrito</button></div>')
        self.assertEqual(analizar_pagina(html, 200, WALMART).estado, DISPONIBLE)

    def test_agotado_fuera_de_la_seccion_no_cuenta(self):
        html = pagina(oferta("InStock"), '<section><div data-testid="add-to-cart-section"></div></section>'
                      '<div>Mario Kart <span>Agotado</span></div>')
        self.assertEqual(analizar_pagina(html, 200, WALMART).estado, VERIFICAR)

    def test_amazon_captcha_se_explica(self):
        r = analizar_amazon('<form action="/errors/validateCaptcha">Escribe los caracteres</form>', 200, MX)
        self.assertTrue(r.bloqueado)
        self.assertIn("captcha", r.motivo)

    def test_elektra_ficha_oculta_es_agotado(self):
        html = ('{"route":{"domain":"store","id":"store.product","params":{}},'
                '"ROOT_QUERY":{"product({\\"slug\\":\\"consola-zelda-1\\"})":{}}}'
                '"productName":""' + RELLENO)
        self.assertEqual(analizar_elektra(html, 200, ELEKTRA).estado, AGOTADO)


def _fila(nombre, estado="Out of Stock", precio="See Site"):
    return (f"<tr><td><a href='x'>{nombre}</a></td><td>{estado}</td><td>{precio}</td>"
            "<td>Nov 06 26 - 2:23 PM</td></tr>")


CONSOLA = "Nintendo Switch 2 Console The Legend of Zelda 40th Anniversary Edition : "
NOWINSTOCK = {**MX, "max_price": 519.99, "country": "US", "tracker_store": "Target"}


class NowInStock(unittest.TestCase):
    def analizar(self, *filas):
        return analizar_nowinstock("<table>" + "".join(filas) + "</table>" + RELLENO, 200, NOWINSTOCK)

    def test_en_stock_siempre_es_verificar(self):
        r = self.analizar(_fila(CONSOLA + "Target", "In Stock", "$519.99"))
        self.assertEqual((r.estado, r.precio), (VERIFICAR, 519.99))
        self.assertEqual(evaluar(NOWINSTOCK, r)[0], VERIFICAR)

    def test_agotado(self):
        self.assertEqual(self.analizar(_fila(CONSOLA + "Target")).estado, AGOTADO)

    def test_no_confunde_otra_tienda_ni_el_control(self):
        r = self.analizar(_fila(CONSOLA + "Best Buy", "In Stock"),
                          _fila("Switch 2 Pro Controller Zelda 40th Console : Target", "In Stock"),
                          _fila(CONSOLA + "Target"))
        self.assertEqual(r.estado, AGOTADO)

    def test_historial_se_ignora(self):
        r = self.analizar(f"<tr><td>Nov 06 - 2:02 PM</td><td>{CONSOLA}Target In Stock</td></tr>")
        self.assertEqual(r.estado, CIEGO)

    def test_sobre_msrp_no_avisa(self):
        r = self.analizar(_fila(CONSOLA + "Target", "In Stock", "$899.00"))
        self.assertIsNone(evaluar(NOWINSTOCK, r)[0])

    def test_estado_desconocido_es_ciego(self):
        self.assertEqual(self.analizar(_fila(CONSOLA + "Target", "Tal vez")).estado, CIEGO)


def _elektra(*vendedores, nombre="Consola Nintendo Switch 2 Zelda 40 Aniversario"):
    s = "consola-zelda-1"
    partes = [f'"productName":"{nombre}"']
    for i, (vendedor, precio, piezas) in enumerate(vendedores):
        partes.append(f'"Product:{s}.items.0.sellers.{i}":{{"sellerId":"1","sellerName":"{vendedor}"}}')
        partes.append(f'"$Product:{s}.items.0.sellers.{i}.commertialOffer":{{"teasers":[],'
                      f'"Price":{precio},"ListPrice":0,"AvailableQuantity":{piezas},"Installments":[]}}')
    return "{" + ",".join(partes) + "}" + RELLENO


ELEKTRA = {**MX, "url": "https://www.elektra.mx/consola-zelda-1/p", "require_seller": ["Elektra"]}


class Elektra(unittest.TestCase):
    def test_con_piezas(self):
        r = analizar_elektra(_elektra(("Elektra", 13999, 5)), 200, ELEKTRA)
        self.assertEqual((r.estado, r.precio, r.vendedor), (DISPONIBLE, 13999.0, "Elektra"))
        self.assertEqual(evaluar(ELEKTRA, r)[0], DISPONIBLE)

    def test_sin_piezas(self):
        self.assertEqual(analizar_elektra(_elektra(("Elektra", 0, 0)), 200, ELEKTRA).estado, AGOTADO)

    def test_prefiere_a_elektra_sobre_revendedor(self):
        r = analizar_elektra(_elektra(("Reventa", 19999, 9), ("Elektra", 13999, 1)), 200, ELEKTRA)
        self.assertEqual(r.vendedor, "Elektra")

    def test_solo_revendedor_no_avisa(self):
        r = analizar_elektra(_elektra(("Reventa", 13000, 9), ("Elektra", 0, 0)), 200, ELEKTRA)
        self.assertIsNone(evaluar(ELEKTRA, r)[0])

    def test_sin_datos_es_ciego(self):
        html = '{"productName":"Consola Zelda"}' + RELLENO
        self.assertEqual(analizar_elektra(html, 200, ELEKTRA).estado, CIEGO)


def _rss(*items):
    cuerpo = "".join(
        f"<item><title><![CDATA[{t}]]></title><description><![CDATA[<strong>{d}</strong>]]></description>"
        f"<link>https://promo.test/{i}</link><guid>{i}</guid><pubDate>{fecha}</pubDate></item>"
        for i, (t, d, fecha) in enumerate(items))
    return f'<rss xmlns:pepper="x"><channel>{cuerpo}</channel></rss>'


CONSOLA_MX = "Elektra: Consola Nintendo Switch 2 256GB Edición 40 Aniversario Zelda Ocarina y CUPON"


class Ofertas(unittest.TestCase):
    def test_reconoce_solo_la_consola(self):
        self.assertTrue(oferta_es_la_consola(CONSOLA_MX))
        self.assertTrue(oferta_es_la_consola("Sanborns: Nintendo Switch 2 Zelda 40th Anniversary"))
        for t in ("Liverpool: The Legend Of Zelda: Ocarina of time para Nintendo Switch 2",
                  "Liverpool: Control alámbrico para Nintendo Switch 2 The Legend of Zelda",
                  "Funda Zelda 40 Aniversario para Switch 2",
                  "Consola Nintendo Switch 2 Mario Kart"):
            self.assertFalse(oferta_es_la_consola(t), t)

    def test_titulos_reales_de_promodescuentos(self):      # búsqueda del 9 nov 2026
        consolas = ("COPPEL - Nintendo Switch 2 de 256 GB Edición The Legend of Zelda: Ocarina Of Time",
                    "Amazon: Nintendo Switch 2 Zelda edition",
                    "WALMART: NINTENDO SWITCH 2 edición Zelda 40th",
                    "Coppel: Consola Nintendo Switch 2 Zelda 40 aniversario",
                    "El Palacio de Hierro: Nintendo Switch 2 Edición del 40.º aniversario The Legend of Zelda")
        juegos_y_accesorios = (
            "Coppel: The Legend of Zelda: Ocarina Of Time para Nintendo Switch 2",
            "AMAZON BUSINESS: The Legend of Zelda: Ocarina of Time, Nintendo Switch 2",
            "Sears: Zelda ocarina of Time versión foil | Nintendo Switch 2",
            "Mercado Libre: The Legend of Zelda para Nintendo Switch 2",
            "Amazon: Metroid Ravenous o Zelda ocarina of time - Nintendo Switch 2 (con cupón)",
            "Zelda: Tears of the Kingdom – Nintendo Switch 2 Edition",
            "Sears: Control Pro Controller Tloz 40Th Edición The Legend Of Zelda para Nintendo Switch 2",
            "Coppel: Control Nintendo Switch 2 Ocarina Of Time Edicion Especial")
        for t in consolas:
            self.assertTrue(oferta_es_la_consola(t), t)
        for t in juegos_y_accesorios:
            self.assertFalse(oferta_es_la_consola(t, 1299.0), t)

    def test_titulo_ambiguo_se_decide_por_precio(self):
        self.assertTrue(oferta_es_la_consola("Coppel: Nintendo Switch 2 Zelda Ocarina", 13299.0))
        self.assertFalse(oferta_es_la_consola("Coppel: Nintendo Switch 2 Zelda Ocarina", 1299.0))
        self.assertFalse(oferta_es_la_consola("Coppel: Nintendo Switch 2 Zelda Ocarina", None))

    def test_rss_usa_el_precio_para_decidir(self):
        o = leer_rss_ofertas(_rss(("Coppel: Nintendo Switch 2 Zelda Ocarina", "$13,299 - Coppel",
                                   "Mon, 09 Nov 2026 16:00:00 -0600")))
        self.assertEqual(len(o), 1)

    def test_lee_precio_de_descripcion(self):
        o = leer_rss_ofertas(_rss((CONSOLA_MX, "$13,999 - Elektra", "Fri, 06 Nov 2026 18:35:03 -0600")))[0]
        self.assertEqual(o["precio"], 13999.0)


class FlujoDeOfertas(unittest.IsolatedAsyncioTestCase):
    P = {"name": "Promo", "url": "https://promo.test/rss", "max_price": 14499, "interval_seconds": 300}

    async def correr(self, lecturas, expiradas=()):
        lecturas, enviados = list(lecturas), []

        def red(req):
            u = str(req.url)
            if "api.telegram.org" in u:
                enviados.append(json.loads(req.content))
                return httpx.Response(200, json={})
            if u == self.P["url"]:
                if not lecturas:
                    raise _Fin()
                return httpx.Response(200, text=lecturas.pop(0))
            expirada = any(u.endswith(f"/{i}") for i in expiradas)
            return httpx.Response(200, text="Esta oferta ha expirado" if expirada else "vigente")

        cfg = {"telegram": {"bot_token": "T", "chat_id": "1"}}
        with tempfile.TemporaryDirectory() as d:
            with patch("monitor.ARCHIVO_OFERTAS", os.path.join(d, "v.json")), patch("monitor.random.uniform", lambda *_: 0):
                async with httpx.AsyncClient(transport=httpx.MockTransport(red)) as client:
                    with self.assertRaises(_Fin):
                        await vigilar_ofertas(self.P, cfg, client, Notificador(cfg, client), Estado())
        return enviados

    def ahora(self, minutos=0):
        return format_datetime(dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutos))

    async def test_avisa_una_sola_vez(self):
        feed = _rss((CONSOLA_MX, "$13,999 - Elektra", self.ahora()))
        e = await self.correr([feed, feed, feed])
        self.assertEqual(len(e), 1)
        self.assertIn("13,999", e[0]["text"])
        self.assertIn("https://promo.test/0", e[0]["text"])

    async def test_descarta_expirada_cara_y_vieja(self):
        feed = _rss((CONSOLA_MX, "$13,999", self.ahora()),
                    (CONSOLA_MX, "$17,999", self.ahora()),
                    (CONSOLA_MX, "$13,999", self.ahora(600)))
        self.assertEqual(await self.correr([feed], expiradas=[0]), [])


class Secretos(unittest.TestCase):
    def escribir(self, d, nombre, texto):
        with open(os.path.join(d, nombre), "w", encoding="utf-8") as f:
            f.write(texto)

    def test_secretos_tienen_prioridad_y_se_combinan(self):
        with tempfile.TemporaryDirectory() as d:
            self.escribir(d, "config.yaml", 'telegram: {bot_token: "", chat_id: "9"}\nntfy_topic: ""\nproducts: []\n')
            self.escribir(d, "secretos.yaml", 'telegram: {bot_token: "T"}\nntfy_topic: "tema"\nproducts: [x]\n')
            cfg = cargar_config(os.path.join(d, "config.yaml"))
        self.assertEqual(cfg["telegram"], {"bot_token": "T", "chat_id": "9"})
        self.assertEqual(cfg["ntfy_topic"], "tema")
        self.assertEqual(cfg["products"], [])      # secretos.yaml no puede cambiar las tiendas

    def test_sin_secretos_funciona(self):
        with tempfile.TemporaryDirectory() as d:
            self.escribir(d, "config.yaml", "products: []\n")
            self.assertEqual(cargar_config(os.path.join(d, "config.yaml")), {"products": []})

    def test_config_del_repositorio_no_trae_secretos(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml"), encoding="utf-8") as f:
            texto = f.read()
        for clave in ("bot_token", "chat_id", "ntfy_topic", "mercadolibre_token"):
            self.assertNotIn(clave + ":", texto)


class Precio(unittest.TestCase):
    def test_formatos(self):
        for texto, esperado in (("$14,499.00", 14499.0), ("14.499,00", 14499.0),
                                ("519,99", 519.99), (14499, 14499.0), ("", None), (None, None)):
            self.assertEqual(parse_precio(texto), esperado)


if __name__ == "__main__":
    unittest.main()
