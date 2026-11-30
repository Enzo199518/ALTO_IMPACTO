"""Detección de eventos de alto impacto (Resolución CREG 015 de 2018, artículo 3).

Un evento es de alto impacto si, en el SDL o el STR:
  a. afecta a más de 50.000 usuarios por un periodo mayor o igual a 3 horas, o
  b. afecta a más del 30 % de los usuarios del mercado del OR por un periodo
     mayor o igual a 3 horas.

Un usuario cuenta como afectado "por un periodo >= 3 h" cuando su transformador
(NODO) estuvo sin servicio de forma continua al menos 3 horas dentro del evento.
Los eventos aún abiertos se evalúan con corte en la hora actual.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FALLBACK = PROJECT_ROOT.parent / "JASPERSOFT" / ".env"

UMBRAL_USUARIOS = 50_000
PORCENTAJE_MERCADO = 0.30
HORAS_MINIMAS = 3.0

COLUMNAS_DATA = [
    "EVENTO",
    "ESTADO",
    "TIPO_EVENTO",
    "REGIONAL",
    "REGION",
    "CIRCUITO",
    "ELEMENTO",
    "NODO",
    "TRANSFORMADOR",
    "USUARIOS",
    "FECHA_OPEN",
    "FECHA_CLOSE",
    "DURACION_HORAS",
    "COD_APERTURA",
    "DES_APERTURA",
    "TIPO_APERTURA",
    "FDD_DESCRIPCION_CREG",
    "MANIOBRA_OPEN",
    "MANIOBRA_CLOSE",
    "COMENTARIOS",
]


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def cargar_configuracion() -> dict[str, str]:
    env_file = os.getenv("ENV_FILE")
    candidatos = [Path(env_file)] if env_file else [PROJECT_ROOT / ".env", ENV_FALLBACK]
    for candidato in candidatos:
        if candidato.exists():
            load_dotenv(candidato, override=False)
            break
    requeridas = ["DB_USER_TRAFOS", "DB_PASSWORD_TRAFOS", "DB_HOST_TRAFOS", "DB_PORT_TRAFOS", "DB_SERVICE_NAME_TRAFOS"]
    faltan = [nombre for nombre in requeridas if not os.getenv(nombre)]
    if faltan:
        raise ValueError(f"Faltan variables de conexión Oracle en .env: {', '.join(faltan)}")
    return {
        "user": os.environ["DB_USER_TRAFOS"],
        "password": os.environ["DB_PASSWORD_TRAFOS"],
        "host": os.environ["DB_HOST_TRAFOS"],
        "port": os.environ["DB_PORT_TRAFOS"],
        "service_name": os.environ["DB_SERVICE_NAME_TRAFOS"],
        "tabla_data": os.getenv("DB_TABLE_DATA", "S0019_DATA"),
        "tabla_trafos": os.getenv("DB_TABLE_TRAFOS", "S0019_TRAFOS"),
        "schema": os.getenv("DB_SCHEMA_TRAFOS", "").strip(),
        "usuarios_mercado": os.getenv("USUARIOS_MERCADO", "").strip(),
    }


def crear_engine(cfg: dict[str, str]):
    return create_engine(
        f"oracle+oracledb://{cfg['user']}:{cfg['password']}@{cfg['host']}:{cfg['port']}"
        f"/?service_name={cfg['service_name']}"
    )


def _tabla(nombre: str, schema: str) -> str:
    return f"{schema}.{nombre}" if schema else nombre


def leer_data(engine, cfg: dict[str, str], desde: str | None, hasta: str | None) -> pd.DataFrame:
    tabla = _tabla(cfg["tabla_data"], cfg["schema"])
    with engine.connect() as conn:
        disponibles = set(pd.read_sql(f"SELECT * FROM {tabla} WHERE ROWNUM <= 1", conn).columns.str.upper())
        select = []
        for columna in COLUMNAS_DATA:
            if columna not in disponibles:
                continue
            select.append(f"TO_CHAR({columna}) AS {columna}" if columna.startswith("MANIOBRA_") else columna)

        filtros, params = ["FECHA_OPEN IS NOT NULL"], {}
        if desde or hasta:
            # Se traen completos los eventos que abrieron en el rango, aunque tengan maniobras fuera.
            sub, sub_params = [], {}
            if desde:
                sub.append("FECHA_OPEN >= TO_DATE(:desde, 'YYYY-MM-DD HH24:MI:SS')")
                sub_params["desde"] = _normalizar_fecha(desde, inicio=True)
            if hasta:
                sub.append("FECHA_OPEN <= TO_DATE(:hasta, 'YYYY-MM-DD HH24:MI:SS')")
                sub_params["hasta"] = _normalizar_fecha(hasta, inicio=False)
            filtros.append(f"EVENTO IN (SELECT EVENTO FROM {tabla} WHERE {' AND '.join(sub)})")
            params.update(sub_params)

        query = f"SELECT {', '.join(select)} FROM {tabla} WHERE {' AND '.join(filtros)}"
        frame = pd.read_sql(text(query), conn, params=params)
    frame.columns = frame.columns.str.upper()
    frame["EVENTO"] = frame["EVENTO"].astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
    frame["NODO"] = frame["NODO"].astype(str).str.strip()
    frame["USUARIOS"] = pd.to_numeric(frame["USUARIOS"], errors="coerce").fillna(0).astype(int)
    frame["FECHA_OPEN"] = pd.to_datetime(frame["FECHA_OPEN"], errors="coerce")
    frame["FECHA_CLOSE"] = pd.to_datetime(frame["FECHA_CLOSE"], errors="coerce")
    return frame


def _normalizar_fecha(valor: str, inicio: bool) -> str:
    fecha = pd.to_datetime(valor)
    if len(valor.strip()) <= 10:
        fecha = fecha.normalize() if inicio else fecha.normalize() + pd.Timedelta(hours=23, minutes=59, seconds=59)
    return fecha.strftime("%Y-%m-%d %H:%M:%S")


def usuarios_del_mercado(engine, cfg: dict[str, str]) -> int:
    if cfg["usuarios_mercado"]:
        return int(float(cfg["usuarios_mercado"]))
    tabla = _tabla(cfg["tabla_trafos"], cfg["schema"])
    with engine.connect() as conn:
        total = pd.read_sql(f"SELECT SUM(CANT_USUARIOS) AS TOTAL FROM {tabla}", conn).iloc[0, 0]
    if pd.isna(total) or int(total) <= 0:
        raise RuntimeError(f"No se pudo obtener el total de usuarios del mercado desde {tabla}.")
    return int(total)


def _fusionar_intervalos(intervalos: list[tuple[pd.Timestamp, pd.Timestamp]]) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    fusionados: list[list[pd.Timestamp]] = []
    for inicio, fin in sorted(intervalos):
        if fusionados and inicio <= fusionados[-1][1]:
            fusionados[-1][1] = max(fusionados[-1][1], fin)
        else:
            fusionados.append([inicio, fin])
    return [(inicio, fin) for inicio, fin in fusionados]


def _interrupciones_por_nodo(evento: pd.DataFrame, corte: pd.Timestamp) -> pd.DataFrame:
    """Una fila por tramo continuo sin servicio de cada nodo del evento."""
    filas = []
    for nodo, grupo in evento.groupby("NODO"):
        usuarios = int(grupo["USUARIOS"].max())
        intervalos = [
            (apertura, cierre if pd.notna(cierre) else corte)
            for apertura, cierre in zip(grupo["FECHA_OPEN"], grupo["FECHA_CLOSE"])
        ]
        for inicio, fin in _fusionar_intervalos(intervalos):
            filas.append({"NODO": nodo, "USUARIOS": usuarios, "INICIO": inicio, "FIN": fin})
    tramos = pd.DataFrame(filas)
    tramos["HORAS"] = (tramos["FIN"] - tramos["INICIO"]).dt.total_seconds() / 3600
    return tramos


def _momento_umbral(tramos: pd.DataFrame, umbral: float) -> tuple[int, pd.Timestamp | None]:
    """Usuarios con >= 3 h continuas y el instante en que su acumulado superó el umbral."""
    largos = tramos.loc[tramos["HORAS"] >= HORAS_MINIMAS].copy()
    if largos.empty:
        return 0, None
    largos["CUMPLE_3H"] = largos["INICIO"] + pd.Timedelta(hours=HORAS_MINIMAS)
    por_nodo = largos.sort_values("CUMPLE_3H").drop_duplicates("NODO")
    acumulado = por_nodo["USUARIOS"].cumsum()
    superado = por_nodo.loc[acumulado > umbral, "CUMPLE_3H"]
    return int(por_nodo["USUARIOS"].sum()), (superado.iloc[0] if not superado.empty else None)


def _curva_simultanea(tramos: pd.DataFrame) -> pd.Series:
    cambios = pd.concat(
        [
            pd.Series(tramos["USUARIOS"].values, index=tramos["INICIO"].values),
            pd.Series(-tramos["USUARIOS"].values, index=tramos["FIN"].values),
        ]
    )
    return cambios.groupby(level=0).sum().sort_index().cumsum()


def _horas_continuas_sobre(curva: pd.Series, umbral: float) -> float:
    mejor, inicio = 0.0, None
    for instante, usuarios in curva.items():
        if usuarios > umbral and inicio is None:
            inicio = instante
        elif usuarios <= umbral and inicio is not None:
            mejor = max(mejor, (instante - inicio).total_seconds() / 3600)
            inicio = None
    return mejor


def _unicos(serie: pd.Series) -> str:
    valores = sorted(
        {str(v).strip() for v in serie.dropna() if str(v).strip() and str(v).strip().lower() not in {"nan", "none", "null"}}
    )
    return ", ".join(valores)


def _moda(serie: pd.Series) -> str:
    limpia = serie.dropna().astype(str).str.strip()
    limpia = limpia.loc[~limpia.str.lower().isin({"", "nan", "none", "null"})]
    return limpia.mode().iloc[0] if not limpia.empty else ""


def _primer_comentario(serie: pd.Series) -> str:
    for valor in serie.dropna().astype(str):
        texto = valor.strip()
        if texto and texto.upper() not in {"NAN", "NONE", "NULL", "ERROR"}:
            return texto
    return ""


def evaluar_eventos(data: pd.DataFrame, usuarios_mercado: int, corte: pd.Timestamp, por: str = "EVENTO") -> pd.DataFrame:
    """Evalúa los criterios de alto impacto agrupando por `por` ("EVENTO" o "MANIOBRA").

    Con por="MANIOBRA" cada maniobra (columna MANIOBRA de `data`) se evalúa por separado y el resultado
    trae una fila por maniobra, con el evento al que pertenece en la columna EVENTO.
    """
    umbral_b = PORCENTAJE_MERCADO * usuarios_mercado
    candidatos = data.groupby(por)["USUARIOS"].sum()
    # Con menos usuarios sumados que el menor umbral es imposible cumplir; se evita el cálculo fino.
    candidatos = candidatos.loc[candidatos > min(UMBRAL_USUARIOS, umbral_b)].index

    resultados = []
    for evento_id in candidatos:
        evento = data.loc[data[por] == evento_id]
        tramos = _interrupciones_por_nodo(evento, corte)
        usuarios_3h, momento_a = _momento_umbral(tramos, UMBRAL_USUARIOS)
        _, momento_b = _momento_umbral(tramos, umbral_b)
        cumple_a = usuarios_3h > UMBRAL_USUARIOS
        cumple_b = usuarios_3h > umbral_b
        if not (cumple_a or cumple_b):
            continue

        curva = _curva_simultanea(tramos)
        abierto = evento["FECHA_CLOSE"].isna().any()
        criterios = [nombre for nombre, cumple in (("a", cumple_a), ("b", cumple_b)) if cumple]
        momentos = [m for m in (momento_a if cumple_a else None, momento_b if cumple_b else None) if m is not None]
        fila = (
            {
                "EVENTO": evento_id if por == "EVENTO" else _unicos(evento["EVENTO"]),
                "CRITERIOS_CUMPLIDOS": ", ".join(criterios),
                "ESTADO_EVENTO": "ABIERTO" if abierto else "CERRADO",
                "FECHA_INICIO": evento["FECHA_OPEN"].min(),
                "FECHA_FIN": pd.NaT if abierto else evento["FECHA_CLOSE"].max(),
                "FECHA_CUMPLE_ALTO_IMPACTO": min(momentos) if momentos else pd.NaT,
                "DURACION_EVENTO_HORAS": round(
                    ((corte if abierto else evento["FECHA_CLOSE"].max()) - evento["FECHA_OPEN"].min()).total_seconds() / 3600,
                    2,
                ),
                "USUARIOS_AFECTADOS": int(tramos.drop_duplicates("NODO")["USUARIOS"].sum()),
                "USUARIOS_AFECTADOS_3H_O_MAS": usuarios_3h,
                "PCT_MERCADO_3H_O_MAS": round(100 * usuarios_3h / usuarios_mercado, 2),
                "PICO_USUARIOS_SIMULTANEOS": int(curva.max()),
                "HORAS_CONTINUAS_SOBRE_50K": round(_horas_continuas_sobre(curva, UMBRAL_USUARIOS), 2),
                "TRANSFORMADORES_AFECTADOS": int(evento["NODO"].nunique()),
                "MANIOBRAS": int(evento["MANIOBRA_OPEN"].nunique()) if "MANIOBRA_OPEN" in evento else len(evento),
                "TIPO_EVENTO": _moda(evento["TIPO_EVENTO"]) if "TIPO_EVENTO" in evento else "",
                "CAUSA": _moda(evento["DES_APERTURA"]) if "DES_APERTURA" in evento else "",
                "CAUSA_CREG": _moda(evento["FDD_DESCRIPCION_CREG"]) if "FDD_DESCRIPCION_CREG" in evento else "",
                "TIPO_APERTURA": _unicos(evento["TIPO_APERTURA"]) if "TIPO_APERTURA" in evento else "",
                "REGIONALES": _unicos(evento["REGIONAL"]) if "REGIONAL" in evento else "",
                "CIRCUITOS": _unicos(evento["CIRCUITO"]) if "CIRCUITO" in evento else "",
                "ELEMENTOS": _unicos(evento["ELEMENTO"]) if "ELEMENTO" in evento else "",
                "COMENTARIO": _primer_comentario(evento["COMENTARIOS"]) if "COMENTARIOS" in evento else "",
            }
        )
        if por != "EVENTO":
            fila[por] = evento_id
        resultados.append(fila)

    columnas = [
        "EVENTO", "CRITERIOS_CUMPLIDOS", "ESTADO_EVENTO", "FECHA_INICIO", "FECHA_FIN",
        "FECHA_CUMPLE_ALTO_IMPACTO", "DURACION_EVENTO_HORAS", "USUARIOS_AFECTADOS",
        "USUARIOS_AFECTADOS_3H_O_MAS", "PCT_MERCADO_3H_O_MAS", "PICO_USUARIOS_SIMULTANEOS",
        "HORAS_CONTINUAS_SOBRE_50K", "TRANSFORMADORES_AFECTADOS", "MANIOBRAS", "TIPO_EVENTO",
        "CAUSA", "CAUSA_CREG", "TIPO_APERTURA", "REGIONALES", "CIRCUITOS", "ELEMENTOS", "COMENTARIO",
    ]
    if por != "EVENTO":
        columnas.insert(0, por)
    resumen = pd.DataFrame(resultados, columns=columnas)
    return resumen.sort_values("FECHA_INICIO", ascending=False).reset_index(drop=True)


def marcar_nuevos(resumen: pd.DataFrame, historial: Path) -> pd.DataFrame:
    """Marca los eventos no reportados antes y actualiza el historial."""
    previos = set()
    if historial.exists():
        previos = set(pd.read_csv(historial, dtype=str)["EVENTO"].str.strip())
    resumen = resumen.copy()
    resumen.insert(1, "NUEVO", ~resumen["EVENTO"].isin(previos))
    nuevos = resumen.loc[resumen["NUEVO"], ["EVENTO", "CRITERIOS_CUMPLIDOS", "FECHA_INICIO"]].copy()
    if not nuevos.empty:
        nuevos["DETECTADO_EN"] = datetime.now().isoformat(timespec="seconds")
        historial.parent.mkdir(parents=True, exist_ok=True)
        nuevos.to_csv(historial, mode="a", header=not historial.exists(), index=False, encoding="utf-8")
    return resumen


def exportar_excel(resumen: pd.DataFrame, data: pd.DataFrame, destino: Path, usuarios_mercado: int, corte) -> Path:
    destino.parent.mkdir(parents=True, exist_ok=True)
    detalle = data.loc[data["EVENTO"].isin(resumen["EVENTO"])].sort_values(["EVENTO", "FECHA_OPEN", "NODO"])
    parametros = pd.DataFrame(
        [
            ("Norma", "Resolución CREG 015 de 2018, artículo 3"),
            ("Criterio a", f"Más de {UMBRAL_USUARIOS:,} usuarios por un periodo >= {HORAS_MINIMAS:g} h"),
            ("Criterio b", f"Más del {PORCENTAJE_MERCADO:.0%} de los usuarios del mercado por un periodo >= {HORAS_MINIMAS:g} h"),
            ("Usuarios del mercado", f"{usuarios_mercado:,}"),
            ("Umbral criterio b (usuarios)", f"{PORCENTAJE_MERCADO * usuarios_mercado:,.0f}"),
            ("Corte de la evaluación", corte.strftime("%Y-%m-%d %H:%M:%S")),
            ("Medición", "Usuarios cuyo transformador estuvo sin servicio de forma continua >= 3 h dentro del evento"),
        ],
        columns=["PARAMETRO", "VALOR"],
    )
    with pd.ExcelWriter(destino, engine="openpyxl") as writer:
        resumen.to_excel(writer, sheet_name="Eventos alto impacto", index=False)
        detalle.to_excel(writer, sheet_name="Detalle", index=False)
        parametros.to_excel(writer, sheet_name="Parametros", index=False)
        for hoja in writer.sheets.values():
            hoja.freeze_panes = "A2"
            for columna in hoja.columns:
                ancho = max(len(str(celda.value or "")) for celda in columna[:200])
                hoja.column_dimensions[columna[0].column_letter].width = min(max(ancho + 2, 10), 60)
    return destino


def main() -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Eventos de alto impacto (CREG 015/2018) desde S0019_DATA")
    parser.add_argument("--desde", help="Fecha inicial de apertura del evento (AAAA-MM-DD [HH:MM:SS])")
    parser.add_argument("--hasta", help="Fecha final de apertura del evento (AAAA-MM-DD [HH:MM:SS])")
    parser.add_argument("--salida", default=str(PROJECT_ROOT / "salidas"), help="Carpeta de los reportes")
    args = parser.parse_args()

    cfg = cargar_configuracion()
    engine = crear_engine(cfg)
    corte = pd.Timestamp.now().floor("s")
    salida = Path(args.salida)

    print(f"📥 Leyendo {cfg['tabla_data']}...")
    data = leer_data(engine, cfg, args.desde, args.hasta)
    usuarios_mercado = usuarios_del_mercado(engine, cfg)
    print(
        f"   {len(data):,} filas de {data['EVENTO'].nunique():,} eventos. "
        f"Usuarios del mercado: {usuarios_mercado:,} (30 % = {PORCENTAJE_MERCADO * usuarios_mercado:,.0f})."
    )

    resumen = evaluar_eventos(data, usuarios_mercado, corte)
    if resumen.empty:
        print("✅ No hay eventos de alto impacto en los datos consultados.")
        return 0

    resumen = marcar_nuevos(resumen, salida / "eventos_reportados.csv")
    archivo = exportar_excel(
        resumen, data, salida / f"alto_impacto_{corte:%Y%m%d_%H%M%S}.xlsx", usuarios_mercado, corte
    )

    print(f"⚠️ Eventos de alto impacto: {len(resumen)} ({int(resumen['NUEVO'].sum())} nuevo(s)).")
    for _, fila in resumen.iterrows():
        fin = "ABIERTO" if pd.isna(fila["FECHA_FIN"]) else f"{fila['FECHA_FIN']:%Y-%m-%d %H:%M}"
        print(
            f"   {'🆕 ' if fila['NUEVO'] else '   '}{fila['EVENTO']} | criterio {fila['CRITERIOS_CUMPLIDOS']} | "
            f"{fila['FECHA_INICIO']:%Y-%m-%d %H:%M} → {fin} | "
            f"{fila['USUARIOS_AFECTADOS_3H_O_MAS']:,} usuarios ≥3 h ({fila['PCT_MERCADO_3H_O_MAS']} %) | "
            f"{fila['REGIONALES']} | {fila['CAUSA']}"
        )
    print(f"📄 Reporte: {archivo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
