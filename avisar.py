"""Envía un aviso por los canales configurados. Lo usan los scripts de Termux.

Uso:  python avisar.py "texto" [--urgente]
Sale con código 0 si al menos un canal lo entregó.
"""
import asyncio
import os
import sys

import httpx

from monitor import Notificador, cargar_config


async def main() -> int:
    textos = [a for a in sys.argv[1:] if a != "--urgente"]
    if not textos:
        print(__doc__)
        return 2
    cfg = cargar_config(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml"))
    async with httpx.AsyncClient(timeout=20) as client:
        ok = await Notificador(cfg, client).enviar(" ".join(textos), urgente="--urgente" in sys.argv)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
