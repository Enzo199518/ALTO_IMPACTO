from __future__ import annotations

import logging
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from django.conf import settings
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from . import store
from .services import alto_impacto as ai
from .services import informe as inf

log = logging.getLogger(__name__)

# Lectura de S0019_DATA (una sola para todos los usuarios; corre en el mismo proceso del servidor).
_LOCK = threading.Lock()
_TRABAJO: dict = {"estado": "ninguno", "inicio": 0.0, "fin": 0.0, "mensaje": ""}
_REINTENTO_ERROR_S = 60


# ------------------------------------------------------------------ utilidades
def _miles(valor: object) -> str:
    return f"{int(valor):,}".replace(",", ".")


def _fecha_corta(valor: object) -> str:
    return "" if pd.isna(valor) else pd.Timestamp(valor).strftime("%Y-%m-%d %H:%M")


def _para_input(valor: pd.Timestamp | None) -> str:
    return "" if valor is None else valor.strftime("%Y-%m-%dT%H:%M:%S")


def _token(request) -> str | None:
    return request.session.get("alto_token")


def _token_sesion(request) -> str:
    """Identifica el informe de esta sesión del navegador (se crea si no existe)."""
    token = request.session.get("alto_token")
    if not token:
        token = store.nuevo_token()
        request.session["alto_token"] = token
    return token


def _contexto(request, errores: list[str] | None = None, avisos: list[str] | None = None, exito: str = "") -> dict:
    estado = store.cargar_consulta()
    with _LOCK:
        trabajo = dict(_TRABAJO)
    errores = list(errores or [])
    avisos = list(avisos or [])
    if trabajo["estado"] == "error":
        errores.append(f"No se pudo leer S0019_DATA: {trabajo['mensaje']}. Se reintentará automáticamente.")
    if estado is not None:
        avisos.extend(estado.get("avisos", []))

    iua = store.cargar_iua()
    pendiente = store.cargar_iua_pendiente(request.session.get("alto_iua_pendiente"))
    contexto = {
        "errores": errores,
        "avisos": avisos,
        "exito": exito,
        "dias_consulta": settings.DIAS_CONSULTA,
        "minutos_actualizacion": settings.MINUTOS_ACTUALIZACION,
        "consultando": trabajo["estado"] == "corriendo",
        "iua": (
            {
                "archivo": iua["archivo"],
                "total": _miles(len(iua["mapa"])),
                "col_nodo": iua["col_nodo"],
                "col_iua": iua["col_iua"],
                "col_clientes": iua.get("col_clientes", ""),
                "cargado_en": iua["cargado_en"],
            }
            if iua
            else None
        ),
        "iua_pendiente": (
            {
                "archivo": pendiente["archivo"],
                "columnas": pendiente["columnas"],
                "col_nodo": pendiente.get("col_nodo"),
                "col_iua": pendiente.get("col_iua"),
                "col_clientes": pendiente.get("col_clientes"),
            }
            if pendiente
            else None
        ),
        "hay_consulta": estado is not None,
    }
    if estado is not None:
        contexto.update(_contexto_resultados(estado))
    return contexto


def _contexto_resultados(estado: dict) -> dict:
    resumen: pd.DataFrame = estado["resumen"]  # una fila por maniobra de alto impacto
    estimadas: dict = estado.get("estimadas", {})
    seleccion = set(estado.get("seleccion", []))
    descripciones: dict = estado.get("descripciones", {})

    maniobras = []
    for _, fila in resumen.iterrows():
        maniobra = str(fila["MANIOBRA"])
        abierta = fila["ESTADO_EVENTO"] == "ABIERTO"
        maniobras.append(
            {
                "maniobra": maniobra,
                "evento": str(fila["EVENTO"]),
                "criterios": fila["CRITERIOS_CUMPLIDOS"],
                "abierta": abierta,
                "inicio": _fecha_corta(fila["FECHA_INICIO"]),
                "fin": _fecha_corta(fila["FECHA_FIN"]) or "—",
                "usuarios": _miles(fila["USUARIOS_AFECTADOS_3H_O_MAS"]),
                "pct": f"{fila['PCT_MERCADO_3H_O_MAS']:.2f}".replace(".", ","),
                "regionales": fila["REGIONALES"],
                "marcada": maniobra in seleccion,
                "descripcion": descripciones.get(maniobra, ""),
                "valor": _para_input(estimadas.get(maniobra)) if abierta else "",
            }
        )
    return {
        "maniobras": maniobras,
        "mercado": _miles(estado["mercado"]),
        "umbral_mercado": _miles(round(ai.PORCENTAJE_MERCADO * estado["mercado"])),
        "consultado_en": estado.get("consultado_en", ""),
        "rango_consultado": estado.get("rango", ""),
    }


# ------------------------------------------------------------------ lectura automática de S0019_DATA
def _leer_s0019() -> None:
    """Lee S0019_DATA, evalúa cada maniobra y guarda el resultado. Conserva lo que el usuario ya digitó."""
    try:
        desde = (datetime.now() - timedelta(days=settings.DIAS_CONSULTA)).strftime("%Y-%m-%d")
        cfg = ai.cargar_configuracion()
        engine = ai.crear_engine(cfg)
        corte = pd.Timestamp.now().floor("s")
        data = inf.agregar_maniobra(ai.leer_data(engine, cfg, desde, None))
        sin_maniobra = int((data["MANIOBRA"] == "").sum())
        data = data.loc[data["MANIOBRA"] != ""].reset_index(drop=True)  # sin código de maniobra no se puede reportar
        mercado = ai.usuarios_del_mercado(engine, cfg)
        resumen = ai.evaluar_eventos(data, mercado, corte, por="MANIOBRA")  # el análisis es por maniobra
        causas, avisos = inf.cargar_causas_creg(engine, settings.DB_TABLE_CAUSAS_SP7)
        if sin_maniobra:
            avisos.append(f"{_miles(sin_maniobra)} registros de S0019_DATA no tienen MANIOBRA_OPEN y no se evaluaron.")
        ids = [str(m) for m in resumen["MANIOBRA"]]
        abiertas = {str(m) for m, e in zip(resumen["MANIOBRA"], resumen["ESTADO_EVENTO"]) if e == "ABIERTO"}
        data = data.loc[data["MANIOBRA"].isin(ids)].reset_index(drop=True)  # solo lo necesario

        # Lo digitado antes (fechas estimadas, maniobras marcadas, descripciones) sobrevive a la actualización.
        previo = store.cargar_consulta() or {}
        estimadas = {k: v for k, v in previo.get("estimadas", {}).items() if k in abiertas}
        seleccion = [m for m in previo.get("seleccion", []) if m in ids]
        descripciones = {m: t for m, t in previo.get("descripciones", {}).items() if m in ids}

        store.guardar_consulta(
            {
                "version": store.VERSION_ESTADO,
                "data": data,
                "resumen": resumen,
                "mapa_causas": causas,
                "avisos": avisos,
                "mercado": mercado,
                "estimadas": estimadas,
                "seleccion": seleccion,
                "descripciones": descripciones,
                "consultado_en": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "consultado_ts": time.time(),
                "rango": f"abiertos desde {desde}",
            }
        )
        store.limpiar()
        with _LOCK:
            _TRABAJO.update(estado="ok", fin=time.time(), mensaje="")
    except Exception as exc:  # se informa en pantalla; el detalle queda en el log del servidor
        log.exception("Error al leer S0019_DATA")
        with _LOCK:
            _TRABAJO.update(estado="error", fin=time.time(), mensaje=str(exc))


def _asegurar_lectura_reciente() -> None:
    """Dispara la lectura de S0019_DATA si no hay datos o ya son viejos (y no hay una en curso)."""
    estado = store.cargar_consulta()
    vigente = estado is not None and time.time() - estado.get("consultado_ts", 0) < settings.MINUTOS_ACTUALIZACION * 60
    with _LOCK:
        if _TRABAJO["estado"] == "corriendo" or vigente:
            return
        if _TRABAJO["estado"] == "error" and time.time() - _TRABAJO["fin"] < _REINTENTO_ERROR_S:
            return
        _TRABAJO.update(estado="corriendo", inicio=time.time(), mensaje="")
    threading.Thread(target=_leer_s0019, daemon=True).start()


# ------------------------------------------------------------------ inicio
@require_GET
def inicio(request):
    _asegurar_lectura_reciente()
    return render(request, "alto/inicio.html", _contexto(request))


@require_GET
def estado_consulta(request):
    with _LOCK:
        return JsonResponse(
            {
                "estado": _TRABAJO["estado"],
                "segundos": int(time.time() - _TRABAJO["inicio"]) if _TRABAJO["estado"] == "corriendo" else 0,
                "mensaje": _TRABAJO["mensaje"],
            }
        )


# ------------------------------------------------------------------ archivo IUA
def _aplicar_iua(request, frame: pd.DataFrame, archivo: str, col_nodo: str, col_iua: str, col_clientes: str) -> list[str]:
    mapa, mapa_clientes = inf.construir_mapa_iua(frame, col_nodo, col_iua, col_clientes)
    if not mapa:
        return [f"Las columnas «{col_nodo}» y «{col_iua}» no traen datos válidos."]
    store.guardar_iua(mapa, mapa_clientes, archivo, col_nodo, col_iua, col_clientes)
    return []


@require_POST
def cargar_iua(request):
    archivo = request.FILES.get("archivo")
    if archivo is None:
        return render(request, "alto/inicio.html", _contexto(request, errores=["Selecciona un archivo de Excel o CSV."]))
    if archivo.size > settings.IUA_MAX_BYTES:
        return render(request, "alto/inicio.html", _contexto(request, errores=["El archivo supera los 25 MB."]))

    sufijo = Path(archivo.name).suffix.lower()
    with tempfile.NamedTemporaryFile(suffix=sufijo, delete=False) as temporal:
        for trozo in archivo.chunks():
            temporal.write(trozo)
        ruta = Path(temporal.name)
    try:
        frame = inf.leer_archivo_iua(ruta)
    except Exception as exc:
        return render(request, "alto/inicio.html", _contexto(request, errores=[f"No se pudo leer el archivo: {exc}"]))
    finally:
        ruta.unlink(missing_ok=True)

    if frame.empty or len(frame.columns) < 3:
        return render(request, "alto/inicio.html", _contexto(request, errores=["El archivo debe tener al menos tres columnas: código del transformador, IUA y CantidadClientes."]))

    col_nodo, col_iua, col_clientes = inf.detectar_columnas_iua(list(frame.columns))
    if col_nodo and col_iua and col_clientes:
        errores = _aplicar_iua(request, frame, archivo.name, col_nodo, col_iua, col_clientes)
        if errores:
            return render(request, "alto/inicio.html", _contexto(request, errores=errores))
        request.session.pop("alto_iua_pendiente", None)
        return render(request, "alto/inicio.html", _contexto(request, exito=f"Archivo «{archivo.name}» cargado."))

    # No se reconocieron las columnas: se guarda el archivo y se le pregunta al usuario.
    token = store.nuevo_token()
    store.guardar_iua_pendiente(
        token,
        {"frame": frame, "archivo": archivo.name, "columnas": list(frame.columns), "col_nodo": col_nodo, "col_iua": col_iua, "col_clientes": col_clientes},
    )
    request.session["alto_iua_pendiente"] = token
    return render(request, "alto/inicio.html", _contexto(request))


@require_POST
def elegir_columnas_iua(request):
    token = request.session.get("alto_iua_pendiente")
    pendiente = store.cargar_iua_pendiente(token)
    if pendiente is None:
        return render(request, "alto/inicio.html", _contexto(request, errores=["Vuelve a cargar el archivo de IUA."]))
    col_nodo, col_iua = request.POST.get("col_nodo", ""), request.POST.get("col_iua", "")
    col_clientes = request.POST.get("col_clientes", "")
    elegidas = [col_nodo, col_iua, col_clientes]
    if any(col not in pendiente["columnas"] for col in elegidas) or len(set(elegidas)) < 3:
        return render(request, "alto/inicio.html", _contexto(request, errores=["Elige tres columnas distintas del archivo."]))
    errores = _aplicar_iua(request, pendiente["frame"], pendiente["archivo"], col_nodo, col_iua, col_clientes)
    if errores:
        return render(request, "alto/inicio.html", _contexto(request, errores=errores))
    store.borrar_iua_pendiente(token)
    request.session.pop("alto_iua_pendiente", None)
    return render(request, "alto/inicio.html", _contexto(request, exito=f"Archivo «{pendiente['archivo']}» cargado."))


# ------------------------------------------------------------------ informe
REGISTROS_VISTA_PREVIA = 5


def _armar_informe(request):
    """Guarda lo digitado en el formulario y arma el informe.

    Devuelve (maniobras, informe, diag, errores, faltan_descripcion).
    """
    estado = store.cargar_consulta()
    if estado is None:
        return None, None, None, ["Aún no se han leído los datos de S0019_DATA; espera a que termine la lectura."], []

    todas = [str(m) for m in estado["resumen"]["MANIOBRA"]]

    # Fechas estimadas por maniobra abierta (campos «est|maniobra»).
    errores: list[str] = []
    estimadas: dict[str, pd.Timestamp] = {}
    for clave, valor in request.POST.items():
        if not clave.startswith("est|") or not valor.strip():
            continue
        maniobra = clave[4:]
        if maniobra not in todas:
            continue
        try:
            estimadas[maniobra] = inf.interpretar_fecha(valor)
        except ValueError as exc:
            errores.append(f"Maniobra {maniobra}: {exc}")

    # Descripción de cada maniobra (campos «desc|maniobra»), escrita a mano en la tabla.
    digitadas = {clave[5:]: valor.strip() for clave, valor in request.POST.items() if clave.startswith("desc|")}
    descripciones = {m: digitadas[m] for m in todas if m in digitadas}
    seleccion = [m for m in request.POST.getlist("maniobras") if m in todas]
    estado["estimadas"] = estimadas
    estado["seleccion"] = seleccion
    estado["descripciones"] = descripciones
    store.guardar_consulta(estado)  # conserva lo digitado aunque haya que corregir algo

    maniobras = seleccion or todas
    faltan = [m for m in maniobras if not descripciones.get(m)]
    iua = store.cargar_iua()
    if iua is None:
        errores.append("Carga primero el archivo de transformadores (IUA y CantidadClientes).")
    elif "mapa_clientes" not in iua:
        errores.append("El archivo de transformadores cargado no trae CantidadClientes. Vuelve a cargarlo.")
        iua = None
    if errores:
        return maniobras, None, None, errores, faltan

    informe, diag = inf.construir_informe(
        estado["data"], maniobras, iua["mapa"], iua["mapa_clientes"], estado["mapa_causas"], estimadas, descripciones
    )
    return maniobras, informe, diag, [], faltan


@require_POST
def exportar(request):
    token = _token_sesion(request)
    maniobras, informe, diag, errores, faltan = _armar_informe(request)
    if errores:
        return render(request, "alto/inicio.html", _contexto(request, errores=errores))
    if faltan:
        return render(
            request,
            "alto/inicio.html",
            _contexto(request, errores=[f"Escribe la descripción de las maniobras antes de generar el informe: {', '.join(faltan)}."]),
        )

    if diag["maniobras_sin_fecha_estimada"]:
        pendientes = diag["maniobras_sin_fecha_estimada"]
        mensaje = (
            f"{len(pendientes)} maniobra(s) siguen abiertas y necesitan fecha estimada de restablecimiento: "
            + "; ".join(pendientes[:15]) + (" …" if len(pendientes) > 15 else "")
        )
        return render(request, "alto/inicio.html", _contexto(request, errores=[mensaje]))
    if informe.empty:
        return render(
            request,
            "alto/inicio.html",
            _contexto(request, errores=["Después de eliminar los registros con menos de 3 horas sin servicio, sin IUA y con 0 usuarios no queda ninguno para el informe."]),
        )

    ahora = datetime.now()
    nombre = f"CENS_ALTO_IMPACTO_{ahora:%d%m%Y}.csv"
    ruta = inf.guardar_csv(informe, store.carpeta_informes() / f"{token}.csv")
    inf.guardar_csv(informe, Path(settings.SALIDAS_DIR) / nombre)  # copia de respaldo
    request.session["alto_informe"] = {"nombre": nombre, "ruta": str(ruta)}

    muestra = informe.head(REGISTROS_VISTA_PREVIA)
    contexto = {
        "nombre": nombre,
        "maniobras": maniobras,
        "diag": {
            "filas": _miles(diag["filas"]),
            "filas_originales": _miles(diag["filas_originales"]),
            "menos_3h": _miles(diag["filas_eliminadas_menos_3h"]),
            "sin_iua": _miles(diag["filas_eliminadas_sin_iua"]),
            "nodos_sin_iua": _miles(len(diag["nodos_sin_iua"])),
            "ui_cero": _miles(diag["filas_eliminadas_ui_cero"]),
            "causas_sin_codigo": diag["causas_sin_codigo"],
        },
        "columnas": list(muestra.columns),
        "muestra": muestra.fillna("").astype(str).values.tolist(),
        "restantes": _miles(max(len(informe) - len(muestra), 0)),
    }
    return render(request, "alto/resumen.html", contexto)


@require_POST
def vista_previa(request):
    """Muestra las primeras filas del informe tal como quedarían en el CSV, sin generar el archivo."""
    maniobras, informe, diag, errores, faltan = _armar_informe(request)
    if errores:
        return render(request, "alto/inicio.html", _contexto(request, errores=errores))

    avisos: list[str] = []
    if faltan:
        avisos.append(f"Falta la descripción de: {', '.join(faltan)}. Esas celdas aparecen vacías.")
    if diag["maniobras_sin_fecha_estimada"]:
        avisos.append(
            f"Faltan fechas estimadas en {len(diag['maniobras_sin_fecha_estimada'])} maniobra(s): sus celdas aparecen "
            "vacías. El informe no se puede generar hasta completarlas."
        )
    if informe.empty:
        avisos.append("Después de eliminar los registros con menos de 3 horas sin servicio, sin IUA y con 0 usuarios no queda ninguno para el informe.")

    muestra = informe.head(REGISTROS_VISTA_PREVIA)
    contexto = _contexto(request)
    contexto["vista"] = {
        "maniobras": ", ".join(maniobras),
        "total": _miles(len(informe)),
        "aviso": " ".join(avisos),
        "columnas": list(informe.columns),
        "muestra": muestra.fillna("").astype(str).values.tolist(),
    }
    return render(request, "alto/inicio.html", contexto)


@require_GET
def descargar(request):
    info = request.session.get("alto_informe")
    token = _token(request)
    if not info or not token:
        raise Http404("No hay un informe generado.")
    ruta = store.carpeta_informes() / f"{token}.csv"
    if not ruta.exists():
        raise Http404("El informe ya no está disponible; genéralo de nuevo.")
    return FileResponse(open(ruta, "rb"), as_attachment=True, filename=info["nombre"], content_type="text/csv; charset=utf-8")
