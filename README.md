# Monitor Switch 2 Zelda 40th (MX + USA)

Vigila tiendas 24/7, valida **precio ≤ MSRP** ($14,499 MXN / $519.99 USD) y **vendedor oficial**,
y te avisa al instante con link directo. La compra la haces tú (con sesión y tarjeta ya
guardadas, son ~20 s). No hace checkout ni evade captchas o sistemas anti-bot.

**Instalación en el celular:** sigue [GUIA-HUAWEI-TERMUX.md](GUIA-HUAWEI-TERMUX.md).

## Cómo decide
Cada revisión termina en uno de cuatro estados:

| Estado | Significado | ¿Avisa? |
|---|---|---|
| `DISPONIBLE` | Botón de compra activo, o datos de una tienda con `jsonld_fiable` | 🟢 Sí, urgente |
| `VERIFICAR` | Señales mixtas, o stock sin precio o vendedor legible | 🟡 Sí, urgente |
| `AGOTADO` | Hay evidencia: marcador de la tienda, datos o botón inactivo | No |
| `CIEGO` | Bloqueo, URL rota o página sin datos. **No es "agotado"** | 🙈 Tras 30 min, sin urgencia |

Lo dudoso se avisa, porque perder una alerta cuesta más que recibir una de más. Solo se
descarta lo que se sabe que no sirve: precio arriba del MSRP o un vendedor no oficial.

## Fuentes de terceros
Cubren tiendas que el celular no puede leer directo. Siempre avisan como 🟡, porque pueden ir
atrasadas:
- **NowInStock** (`type: nowinstock`): lee la fila de cada tienda en el rastreador; una sola
  descarga cada ~4 min aunque haya varias tiendas.
- **Promodescuentos** (`type: rss_ofertas`): avisa una vez por oferta nueva de la consola y
  descarta las expiradas, las de más de 3 h y las que pasan del MSRP. Recuerda lo ya avisado en
  `ofertas_vistas.json`.

## Secretos y actualizaciones remotas
- `config.yaml` (tiendas y ajustes) va en el repositorio. Los tokens y el tema de ntfy van en
  `secretos.yaml` (ver `secretos.ejemplo.yaml`), que está en `.gitignore` y nunca se sube.
- En el celular, `actualizar.sh` revisa GitHub cada 15 min. Solo aplica avances normales de
  `main`, corre `test_monitor` antes de reiniciar y, si fallan las pruebas, vuelve a la versión
  anterior y avisa. Ver la sección 10 de la guía.
- Para publicar un cambio: `python -m unittest test_monitor` en la PC, commit y `git push`.

## Comandos
```bash
python monitor.py --test-alert        # prueba las alertas
python monitor.py --once --no-render  # una pasada de diagnóstico, sin alertas
python monitor.py --no-render         # continuo, sin navegador
python -m unittest test_monitor       # pruebas sin red
```

## Agregar o ajustar una tienda (config.yaml)
Pega la URL de la **ficha del producto** y corre `--once`:
- 🙈 "sin señales": la tienda arma la página con JavaScript. Necesita `render: true` (solo PC).
- Dice en stock con el producto agotado: busca en el HTML un texto exclusivo de "agotado" y
  ponlo en `sold_out_markers`.
- Marca `jsonld_fiable: true` solo si sus datos coinciden con la página, tanto en un producto
  agotado como en uno con stock.

## En una PC (opcional)
Cubre además las tiendas con `render: true`:
```bash
python -m venv .venv && .venv\Scripts\activate       # Linux: source .venv/bin/activate
pip install -r requirements.txt playwright
playwright install chromium
python monitor.py --country US                       # USA; así no duplica las de MX del celular
```
Pon `open_browser: true` para que abra la página sola. En un servidor Linux puedes usar
`zelda-monitor.service`; Best Buy, Walmart y Amazon suelen bloquear IP de centros de datos.

## Antes del día del restock
- Cuenta creada y sesión iniciada en cada tienda, en el teléfono donde recibes las alertas.
- Tarjeta y dirección guardadas; confirma que tu tarjeta pasa en tiendas de USA o usa una de USA.
- 2FA y app del banco a la mano (aprobaciones 3D Secure).
- Activa "Avísame cuando esté disponible" en cada tienda, sobre todo en las que el celular no ve.
