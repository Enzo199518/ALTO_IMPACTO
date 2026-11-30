"""Estado de trabajo en disco (RUN_DIR).

- La última lectura de S0019_DATA ("consulta actual"), compartida por todos los usuarios.
- Un archivo de IUA "actual" compartido por todos los usuarios del aplicativo.
- Informes generados y columnas de IUA pendientes, identificados por un token de la sesión.
"""

from __future__ import annotations

import os
import pickle
import re
import time
import uuid
from pathlib import Path

from django.conf import settings

_TOKEN = re.compile(r"^[0-9a-f]{32}$")


def _carpeta(nombre: str) -> Path:
    carpeta = Path(settings.RUN_DIR) / nombre
    carpeta.mkdir(parents=True, exist_ok=True)
    return carpeta


def nuevo_token() -> str:
    return uuid.uuid4().hex


def _ruta(carpeta: str, token: str) -> Path:
    if not isinstance(token, str) or not _TOKEN.match(token):
        raise ValueError("Token no válido.")
    return _carpeta(carpeta) / f"{token}.pkl"


def _escribir(ruta: Path, objeto: object) -> None:
    temporal = ruta.with_suffix(".tmp")
    with open(temporal, "wb") as archivo:
        pickle.dump(objeto, archivo, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(temporal, ruta)


def _leer(ruta: Path) -> object | None:
    try:
        with open(ruta, "rb") as archivo:
            return pickle.load(archivo)
    except (OSError, pickle.UnpicklingError, EOFError):
        return None


# ------------------------------------------------------------------ lectura de S0019_DATA
def _ruta_consulta() -> Path:
    return _carpeta("consulta") / "actual.pkl"


def guardar_consulta(estado: dict) -> None:
    """Última lectura de S0019_DATA (compartida por todos los usuarios)."""
    _escribir(_ruta_consulta(), estado)


VERSION_ESTADO = 2  # 2 = análisis por maniobra


def cargar_consulta() -> dict | None:
    estado = _leer(_ruta_consulta())
    if not isinstance(estado, dict) or estado.get("version") != VERSION_ESTADO:
        return None  # lectura de una versión anterior (por evento): se vuelve a leer
    return estado


def limpiar(max_dias: float = 2.0) -> None:
    """Borra columnas pendientes e informes con más de `max_dias`."""
    limite = time.time() - max_dias * 86400
    for nombre in ("iua_pendientes", "informes"):
        for archivo in _carpeta(nombre).glob("*"):
            try:
                if archivo.stat().st_mtime < limite:
                    archivo.unlink()
            except OSError:
                pass


def carpeta_informes() -> Path:
    return _carpeta("informes")


# ------------------------------------------------------------------ IUA
def _ruta_iua() -> Path:
    return _carpeta("iua") / "actual.pkl"


def guardar_iua(
    mapa: dict[str, str], mapa_clientes: dict[str, int], archivo: str, col_nodo: str, col_iua: str, col_clientes: str
) -> None:
    _escribir(
        _ruta_iua(),
        {
            "mapa": mapa,
            "mapa_clientes": mapa_clientes,
            "archivo": archivo,
            "col_nodo": col_nodo,
            "col_iua": col_iua,
            "col_clientes": col_clientes,
            "cargado_en": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
    )


def cargar_iua() -> dict | None:
    return _leer(_ruta_iua())  # type: ignore[return-value]


def guardar_iua_pendiente(token: str, contenido: dict) -> None:
    _escribir(_ruta("iua_pendientes", token), contenido)


def cargar_iua_pendiente(token: str | None) -> dict | None:
    if not token:
        return None
    try:
        return _leer(_ruta("iua_pendientes", token))  # type: ignore[return-value]
    except ValueError:
        return None


def borrar_iua_pendiente(token: str | None) -> None:
    if not token:
        return
    try:
        _ruta("iua_pendientes", token).unlink(missing_ok=True)
    except ValueError:
        pass
