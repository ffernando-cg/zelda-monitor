"""Crea secretos.yaml a partir de un config.yaml viejo (de cuando los tokens iban ahí).

Uso:  python migrar_secretos.py ~/config-respaldo.yaml
No sobrescribe un secretos.yaml existente.
"""
import os
import sys

import yaml

from monitor import CAMPOS_SECRETOS

DESTINO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "secretos.yaml")


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    if os.path.exists(DESTINO):
        print("secretos.yaml ya existe; no lo toco.")
        return 0
    with open(os.path.expanduser(sys.argv[1]), encoding="utf-8") as f:
        viejo = yaml.safe_load(f) or {}
    secretos = {k: viejo[k] for k in CAMPOS_SECRETOS if viejo.get(k)}
    if isinstance(secretos.get("telegram"), dict) and not any(secretos["telegram"].values()):
        del secretos["telegram"]
    with open(DESTINO, "w", encoding="utf-8") as f:
        yaml.safe_dump(secretos, f, allow_unicode=True, sort_keys=False)
    os.chmod(DESTINO, 0o600)
    print(f"secretos.yaml creado con: {', '.join(secretos) or 'nada (el respaldo no tenía datos)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
