"""Construcción del informe CSV de eventos de alto impacto.

El análisis y el informe son por maniobra: una fila por cada registro de S0019_DATA
(maniobra + transformador) de las maniobras seleccionadas.
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from .alto_impacto import HORAS_MINIMAS

TABLA_CAUSAS_DEFECTO = "BRAE.QA_TFDDCAUSAS_SP7@BRAEPROD"

# Formato de las fechas del informe (FECHA_INICIAL, FECHA_FINAL y FECHA_ESTIMADA_RESTABLECIMIENTO).
FORMATO_FECHA = "%d/%m/%Y %H:%M:%S.000"  # igual al informe de referencia: 23/11/2026 15:58:04.000
SEPARADOR_CSV = ","

# Columna que solo se muestra en la vista previa; nunca va en el CSV.
COLUMNA_SOLO_VISTA = "EVENTO"

COLUMNAS_INFORME = [
    "CODIGO_EVENTO",
    "FECHA_INICIAL",
    "FECHA_FINAL",
    "DESCRIPCIÓN_EVENTO",
    "CAUSANTE_AFECTADO",
    "CODIGO_ELEMENTO_AFECTADO",
    "TIPO",
    "CAUSA_EVENTO",
    "FECHA_ESTIMADA_RESTABLECIMIENTO",
    "NUMERO_USUARIOS_AFECTADOS",
]

_VACIOS = {"", "nan", "none", "null", "<na>", "nat"}


def normalizar_clave(valor: object) -> str:
    """Texto sin espacios sobrantes ni '.0' final, para cruzar códigos."""
    if valor is None or pd.isna(valor):
        return ""
    texto = re.sub(r"\.0+$", "", str(valor).strip())
    return "" if texto.lower() in _VACIOS else texto.upper()


def _normalizar_texto(valor: object) -> str:
    if valor is None or pd.isna(valor):
        return ""
    return re.sub(r"\s+", " ", str(valor)).strip().lower()


# --------------------------------------------------------------------------------------
# Archivo de IUA
# --------------------------------------------------------------------------------------
def leer_archivo_iua(ruta: str | Path) -> pd.DataFrame:
    """Lee Excel o CSV como texto (primera hoja)."""
    ruta = Path(ruta)
    sufijo = ruta.suffix.lower()
    if sufijo in {".xlsx", ".xlsm", ".xls"}:
        frame = pd.read_excel(ruta, dtype=str)
    elif sufijo in {".csv", ".txt"}:
        frame = None
        for codificacion in ("utf-8-sig", "latin-1"):
            try:
                frame = pd.read_csv(ruta, dtype=str, sep=None, engine="python", encoding=codificacion)
                break
            except UnicodeDecodeError:
                continue
        if frame is None:
            raise ValueError("No se pudo leer el CSV (codificación desconocida).")
    else:
        raise ValueError(f"Formato no soportado: {sufijo}. Use Excel (.xlsx/.xls) o CSV.")
    frame.columns = [str(columna).strip() for columna in frame.columns]
    return frame


def detectar_columnas_iua(columnas: list[str]) -> tuple[str | None, str | None, str | None]:
    """Intenta ubicar la columna del código de transformador (NODO), la del IUA y la de clientes."""
    claves = {columna: re.sub(r"[^a-z0-9]", "", columna.lower()) for columna in columnas}
    col_iua = next((c for c, k in claves.items() if "iua" in k), None)
    col_clientes = next((c for c, k in claves.items() if k == "cantidadclientes"), None)
    if col_clientes is None:
        col_clientes = next((c for c, k in claves.items() if "clientes" in k and c != col_iua), None)
    ocupadas = {col_iua, col_clientes}
    exactas = ["nodo", "code", "codigo", "nodotransformv", "codigonodo", "codigotransformador"]
    col_nodo = next((c for c, k in claves.items() if k in exactas and c not in ocupadas), None)
    if col_nodo is None:
        col_nodo = next((c for c, k in claves.items() if "nodo" in k and c not in ocupadas), None)
    if col_nodo is None:
        col_nodo = next((c for c, k in claves.items() if "codigo" in k and c not in ocupadas), None)
    return col_nodo, col_iua, col_clientes


def _a_entero(valor: object) -> int:
    """Convierte CantidadClientes a entero (acepta '1234', '1234.0', '1.234', '1,234'); si no se puede, 0."""
    if valor is None or pd.isna(valor):
        return 0
    texto = str(valor).strip().replace(" ", "")
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", texto):
        texto = re.sub(r"[.,]", "", texto)
    numero = pd.to_numeric(texto.replace(",", "."), errors="coerce")
    return 0 if pd.isna(numero) else int(round(float(numero)))


def construir_mapa_iua(
    frame: pd.DataFrame, col_nodo: str, col_iua: str, col_clientes: str
) -> tuple[dict[str, str], dict[str, int]]:
    """NODO -> IUA y NODO -> CantidadClientes (como el BUSCARV: si el nodo se repite, gana la primera fila con IUA)."""
    nodos = frame[col_nodo].map(normalizar_clave)
    iuas = frame[col_iua].map(lambda v: "" if pd.isna(v) else re.sub(r"\.0+$", "", str(v).strip()))
    clientes = frame[col_clientes].map(_a_entero)
    mapa: dict[str, str] = {}
    mapa_clientes: dict[str, int] = {}
    for nodo, iua, cantidad in zip(nodos, iuas, clientes):
        if nodo and iua and iua.lower() not in _VACIOS and nodo not in mapa:
            mapa[nodo] = iua
            mapa_clientes[nodo] = int(cantidad)
    return mapa, mapa_clientes


# --------------------------------------------------------------------------------------
# Causas CREG
# --------------------------------------------------------------------------------------
def cargar_causas_creg(engine, tabla: str = TABLA_CAUSAS_DEFECTO) -> tuple[dict[str, str], list[str]]:
    """FDD_DESCRIPCION_CREG -> FDD_CAUSA_CREG. Devuelve también avisos de descripciones ambiguas."""
    with engine.connect() as conn:
        causas = pd.read_sql(f"SELECT FDD_DESCRIPCION_CREG, FDD_CAUSA_CREG FROM {tabla}", conn)
    causas.columns = causas.columns.str.upper()
    causas["CLAVE"] = causas["FDD_DESCRIPCION_CREG"].map(_normalizar_texto)
    causas["CODIGO"] = causas["FDD_CAUSA_CREG"].map(normalizar_clave)
    causas = causas.loc[(causas["CLAVE"] != "") & (causas["CODIGO"] != "")]
    avisos = []
    for clave, grupo in causas.groupby("CLAVE"):
        codigos = sorted(set(grupo["CODIGO"]))
        if len(codigos) > 1:
            avisos.append(f"'{clave}' tiene varios códigos CREG ({', '.join(codigos)}); se usa {grupo['CODIGO'].iloc[0]}.")
    mapa = causas.drop_duplicates("CLAVE", keep="first").set_index("CLAVE")["CODIGO"].to_dict()
    return mapa, avisos


# --------------------------------------------------------------------------------------
# Informe
# --------------------------------------------------------------------------------------
def interpretar_fecha(texto: str) -> pd.Timestamp:
    """Acepta AAAA-MM-DD HH:MM[:SS] o DD/MM/AAAA HH:MM[:SS]."""
    texto = texto.strip()
    if not texto:
        raise ValueError("Fecha vacía.")
    iso = re.match(r"^\d{4}-\d{1,2}-\d{1,2}", texto) is not None
    fecha = pd.to_datetime(texto, dayfirst=not iso, errors="coerce")
    if pd.isna(fecha):
        raise ValueError(f"Fecha no válida: {texto!r}. Use por ejemplo 2026-11-27 18:30:00.")
    return fecha


def _formato(fecha: pd.Series | pd.Timestamp) -> pd.Series | str:
    if isinstance(fecha, pd.Series):
        return fecha.dt.strftime(FORMATO_FECHA).fillna("")
    return "" if pd.isna(fecha) else fecha.strftime(FORMATO_FECHA)


def agregar_maniobra(data: pd.DataFrame) -> pd.DataFrame:
    """Agrega la columna MANIOBRA (MANIOBRA_OPEN normalizada), que identifica cada unidad de análisis."""
    data = data.copy()
    if "MANIOBRA_OPEN" in data:
        data["MANIOBRA"] = data["MANIOBRA_OPEN"].map(normalizar_clave)
    else:
        data["MANIOBRA"] = ""
    return data


def construir_informe(
    data: pd.DataFrame,
    maniobras: list[str],
    mapa_iua: dict[str, str],
    mapa_clientes: dict[str, int],
    mapa_causas: dict[str, str],
    estimadas: dict[str, pd.Timestamp],
    descripciones: dict[str, str] | None = None,
    corte: pd.Timestamp | None = None,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Arma el informe y un diagnóstico.

    Solo entran los registros (maniobra + transformador) que estuvieron sin servicio 3 horas o más;
    los abiertos se miden hasta `corte` (por defecto, ahora).
    `estimadas` va por maniobra: esa fecha se pone en los registros abiertos de la maniobra.
    Los registros ya restablecidos conservan su FECHA_FINAL.
    `descripciones` va por maniobra: es el texto que se escribe en DESCRIPCIÓN_EVENTO.
    `mapa_clientes` (NODO -> CantidadClientes) da NUMERO_USUARIOS_AFECTADOS.
    """
    descripciones = descripciones or {}
    if "MANIOBRA" not in data:
        data = agregar_maniobra(data)
    sub = data.loc[data["MANIOBRA"].isin(maniobras)].copy()
    sub = sub.sort_values(["MANIOBRA", "FECHA_OPEN", "NODO"]).reset_index(drop=True)

    nodo_clave = sub["NODO"].map(normalizar_clave)
    iua = nodo_clave.map(mapa_iua).fillna("")
    causa = sub["FDD_DESCRIPCION_CREG"].map(_normalizar_texto).map(mapa_causas).fillna("")

    fecha_final = _formato(sub["FECHA_CLOSE"])
    claves = sub["MANIOBRA"]
    con_estimada = claves.isin(list(estimadas))
    estimada_maniobra = claves.map(lambda k: _formato(estimadas[k]) if k in estimadas else "")
    # Registro ya restablecido -> su FECHA_FINAL; registro abierto -> fecha estimada de su maniobra.
    estimada = fecha_final.where(sub["FECHA_CLOSE"].notna(), estimada_maniobra)
    pendiente = sub["FECHA_CLOSE"].isna() & ~con_estimada

    # Los usuarios salen del archivo de transformadores (CantidadClientes), no de S0019_DATA.
    ui = nodo_clave.map(mapa_clientes).fillna(0).astype(int)

    # Solo cuentan los transformadores que estuvieron sin servicio HORAS_MINIMAS o más (los abiertos, hasta `corte`).
    corte = corte if corte is not None else pd.Timestamp.now().floor("s")
    horas = (sub["FECHA_CLOSE"].fillna(corte) - sub["FECHA_OPEN"]).dt.total_seconds() / 3600
    menos_3h_fila = horas < HORAS_MINIMAS

    # Después se eliminan los registros sin IUA y los de 0 usuarios afectados.
    sin_iua_fila = ~menos_3h_fila & (iua == "")
    ui_cero_fila = ~menos_3h_fila & ~sin_iua_fila & (ui <= 0)
    eliminar = menos_3h_fila | sin_iua_fila | ui_cero_fila
    sin_iua = sorted(set(sub.loc[sin_iua_fila, "NODO"].astype(str)))
    sin_causa = sorted(
        set(sub.loc[~eliminar & (causa == ""), "FDD_DESCRIPCION_CREG"].fillna("(vacía)").astype(str))
    )
    filas_originales = len(sub)
    conservar = ~eliminar
    sub, iua, causa, ui = sub[conservar], iua[conservar], causa[conservar], ui[conservar]
    fecha_final, estimada = fecha_final[conservar], estimada[conservar]
    sin_estimada = sorted({maniobra for maniobra, falta in zip(claves[conservar], pendiente[conservar]) if falta})

    informe = pd.DataFrame(
        {
            # Solo para la vista previa: guardar_csv no la exporta.
            COLUMNA_SOLO_VISTA: sub["EVENTO"].map(normalizar_clave) if "EVENTO" in sub else "",
            "CODIGO_EVENTO": sub["MANIOBRA"],
            "FECHA_INICIAL": _formato(sub["FECHA_OPEN"]),
            "FECHA_FINAL": fecha_final,
            "DESCRIPCIÓN_EVENTO": sub["MANIOBRA"].map(lambda maniobra: descripciones.get(maniobra, "")),
            "CAUSANTE_AFECTADO": "A",
            "CODIGO_ELEMENTO_AFECTADO": iua,
            "TIPO": "1",
            "CAUSA_EVENTO": causa,
            "FECHA_ESTIMADA_RESTABLECIMIENTO": estimada,
            "NUMERO_USUARIOS_AFECTADOS": ui,
        }
    )[[COLUMNA_SOLO_VISTA, *COLUMNAS_INFORME]].reset_index(drop=True)

    diagnostico = {
        "filas": len(informe),
        "filas_originales": filas_originales,
        "filas_eliminadas_menos_3h": int(menos_3h_fila.sum()),
        "filas_eliminadas_sin_iua": int(sin_iua_fila.sum()),
        "filas_eliminadas_ui_cero": int(ui_cero_fila.sum()),
        "nodos_sin_iua": sin_iua,
        "causas_sin_codigo": sin_causa,
        "maniobras_sin_fecha_estimada": sin_estimada,
    }
    return informe, diagnostico


def guardar_csv(informe: pd.DataFrame, destino: str | Path) -> Path:
    destino = Path(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)
    # El número de evento se ve en la vista previa, pero no se exporta.
    informe[COLUMNAS_INFORME].to_csv(destino, sep=SEPARADOR_CSV, index=False, header=False, encoding="utf-8-sig")
    return destino
