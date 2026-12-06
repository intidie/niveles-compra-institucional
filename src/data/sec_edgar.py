"""Ingesta desde SEC EDGAR (fuente primaria): 13F-HR, Form 4 (código P) y XBRL.

Cachés en disco (``userdata.directorio_cache()/sec``; nunca junto al código, también en el exe compilado)
--------------------------------------------------------------------------------------------------------
Un filing presentado en EDGAR no cambia (si se corrige, se presenta OTRO filing con otro número de accesión). Por eso:

* **13F-HR**: las tenencias parseadas de cada filing se guardan por número de accesión
  (``sec/13f/<accesion>.json.gz``: periodo del reporte y, por ticker, los valores crudos de ``SharesPrnAmount`` y
  ``Value`` en su orden y dtype original, para que la suma sea bit a bit la misma que con la tabla completa). La lista
  de los 2 últimos 13F-HR de cada gestor se guarda ``TTL_LISTA_13F_HORAS`` horas (``sec/13f/listas.json``): un 13F
  nuevo se ve como mucho con ese retraso (se presentan una vez por trimestre). Con la caché caliente, 0 peticiones.
* **Form 4**: el DataFrame de ``filing.obj().to_dataframe()`` se guarda por número de accesión
  (``sec/form4/<accesion>.json.gz``, JSON etiquetado de ``cache_resultados``: dtypes, fechas y NaN exactos). La lista
  de filings del emisor se consulta SIEMPRE (puede haber Form 4 nuevos); solo se descargan los que faltan, en
  paralelo (``HILOS_FORM4``) bajo el limitador global de edgartools (<= 10 peticiones/s; ver
  ``descarga_paralela_permitida``). Si el bloque reciente de submissions basta, no se carga todo el historial
  (``_listar_form4``; JPM: 72 páginas menos por consulta).
* Escritura atómica (temporal + ``os.replace``), sin pickle. Un archivo ilegible, de otro esquema o de otra versión de
  edgartools se borra y se recalcula. Los fallos (red, tabla ilegible) NUNCA se cachean.
* ``NIVELES_CACHE_SEC=0`` desactiva estas cachés (todo como antes: descarga y parseo en cada consulta).

``liberar_memoria_sec()`` suelta lo que edgartools retiene en memoria tras un análisis completo.
"""
import gc
import json
import logging
import os
import re
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pandas as pd
from edgar import Company, set_identity

logger = logging.getLogger(__name__)

ESQUEMA_CACHE_SEC = 1           # subirlo invalida las cachés de 13F y Form 4 en disco
TTL_LISTA_13F_HORAS = 12        # vigencia de "los 2 últimos 13F-HR de cada gestor"
HILOS_FORM4 = 4                 # descargas de Form 4 en paralelo (las acota el limitador global de edgartools)
LIMITE_SEC_POR_SEGUNDO = 10     # política de acceso justo de la SEC
_ACCESION_RE = re.compile(r"^\d{10}-\d{2}-\d{6}$")

_identidad_ok = False

# Gestores 13F de referencia (CIK). Un 13F lo presenta el fondo, no el emisor,
# por lo que la tenencia de un ticker se obtiene cruzando los filings de estos gestores.
GESTORES_13F = {
    "Berkshire Hathaway": 1067983,
    "Vanguard Group": 102909,
    "State Street": 93751,
    "Bridgewater": 1350694,
    "Renaissance Technologies": 1037389,
}

# Gestores pasivos / indexados: sus flujos replican indices y NO cuentan como conviccion. Se muestran en el
# DataFrame de ``obtener_13f_ticker`` (columna ``pasivo``) pero se excluyen del flag de acumulacion.
# MISMA definicion que ``PASIVOS`` en src/validation/case_studies.py (esa lista se mantiene alli por dominio de
# validacion; case_studies importa GESTORES_13F desde este modulo, por lo que NO se importa en sentido inverso
# para evitar un ciclo). tests/test_data_fixes.py verifica que ambas coincidan: si se edita una, editar la otra.
GESTORES_PASIVOS = frozenset({"Vanguard Group", "State Street"})

COLUMNAS_13F = ["gestor", "periodo", "acciones", "valor_usd", "acciones_previas", "cambio_pct", "pasivo"]

# Form 4: si falla el parseo de MAS de esta fraccion de los filings, el resultado no es fiable y se lanza error.
UMBRAL_FALLO_FORM4 = 0.5


def configurar_identidad(identidad=None):
    """SEC exige User-Agent con contacto. Usa el valor dado, EDGAR_IDENTITY o SEC_EDGAR_IDENTITY."""
    global _identidad_ok
    ident = (identidad or os.environ.get("EDGAR_IDENTITY") or os.environ.get("SEC_EDGAR_IDENTITY")
             or "NivelesScreener contacto@example.com")
    set_identity(ident)
    _identidad_ok = True


def _asegurar_identidad():
    if not _identidad_ok:
        configurar_identidad()


def _resumir_error(exc, maxlen=120):
    """'TipoError: mensaje' en una sola linea y acotado a `maxlen` caracteres."""
    msg = " ".join(str(exc).split())
    texto = f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__
    return texto[:maxlen]


# =====================================================================================================================
# Límite de peticiones a la SEC y cachés en disco
# =====================================================================================================================
def limite_peticiones_sec() -> int | None:
    """Peticiones/s del limitador GLOBAL de edgartools (``EDGAR_RATE_LIMIT_PER_SEC``, 9 por defecto). Toda petición HTTP
    de edgartools, desde cualquier hilo del proceso (Form 4 en paralelo, 13F, XBRL), espera su turno en ese limitador
    (``pyrate_limiter``, bloqueante), así que el proceso no supera ese ritmo. None si no se puede leer."""
    try:
        from edgar.httpclient import get_edgar_rate_limit_per_sec
        return int(get_edgar_rate_limit_per_sec())
    except Exception:  # noqa: BLE001
        return None


def descarga_paralela_permitida() -> bool:
    """Las descargas de Form 4 en paralelo solo se usan si el limitador global de edgartools respeta el límite de la SEC
    (<= 10 peticiones/s). Con un límite mayor (espejos propios) o desconocido se descarga en serie, como antes."""
    limite = limite_peticiones_sec()
    return limite is not None and limite <= LIMITE_SEC_POR_SEGUNDO


def cache_sec_habilitada() -> bool:
    """False con ``NIVELES_CACHE_SEC=0`` (sin cachés propias en disco; edgartools mantiene la suya)."""
    return os.environ.get("NIVELES_CACHE_SEC", "1").strip().lower() not in ("0", "false", "no", "off")


def dir_cache_sec(*partes: str) -> str:
    """``userdata.directorio_cache()/sec/<partes>`` (se resuelve en cada llamada: los tests cambian el directorio)."""
    from src.reporting import userdata
    return os.path.join(userdata.directorio_cache(), "sec", *partes)


def _version_edgar() -> str:
    try:
        import edgar
        return str(getattr(edgar, "__version__", "?"))
    except Exception:  # noqa: BLE001
        return "?"


def _accesion(filing) -> str | None:
    """Número de accesión válido del filing (None si no lo tiene: entonces no se cachea)."""
    acc = getattr(filing, "accession_no", None) or getattr(filing, "accession_number", None)
    return acc if isinstance(acc, str) and _ACCESION_RE.match(acc) else None


def _borrar(ruta: str) -> None:
    try:
        os.remove(ruta)
    except OSError:
        pass


def _leer_cache(ruta: str):
    """Contenido de un ``.json.gz`` de caché, o None si no existe. Si está corrupto, es de otro esquema o de otra versión
    de edgartools se BORRA y devuelve None (se recalcula)."""
    if not os.path.exists(ruta):
        return None
    from src.reporting.cache_resultados import de_json_gz
    try:
        with open(ruta, "rb") as f:
            d = de_json_gz(f.read())
        if (not isinstance(d, dict) or d.get("esquema") != ESQUEMA_CACHE_SEC
                or d.get("edgar") != _version_edgar()):
            raise ValueError("esquema o version distintos")
        return d
    except Exception as exc:  # noqa: BLE001
        logger.info("caché SEC descartada %s (%s)", os.path.basename(ruta), _resumir_error(exc))
        _borrar(ruta)
        return None


def _escribir_cache(ruta: str, datos: dict) -> None:
    """Escritura atómica (temporal + ``os.replace``). Un fallo de disco no rompe la consulta."""
    from src.reporting.cache_resultados import a_json_gz, escribir_atomico
    try:
        escribir_atomico(ruta, a_json_gz({"esquema": ESQUEMA_CACHE_SEC, "edgar": _version_edgar(), **datos}))
    except Exception as exc:  # noqa: BLE001
        logger.warning("no se pudo escribir la caché SEC %s (%s)", os.path.basename(ruta), _resumir_error(exc))


# ---- Form 4 por número de accesión --------------------------------------------------------------------------------
_VACIO = "vacio"


def _form4_de_cache(acc: str):
    """(True, DataFrame | None) si el filing está en caché (None = el filing no trae transacciones); (False, None) si no."""
    d = _leer_cache(dir_cache_sec("form4", acc + ".json.gz"))
    if d is None:
        return False, None
    df = d.get("df")
    if isinstance(df, str) and df == _VACIO:
        return True, None
    if not isinstance(df, pd.DataFrame):
        _borrar(dir_cache_sec("form4", acc + ".json.gz"))
        return False, None
    return True, df


def _parsear_form4(filing, acc: str | None):
    """``filing.obj().to_dataframe()`` (lanza si el filing es ilegible: el fallo NO se cachea). Con accesión válida
    guarda el resultado (un filing sin transacciones se guarda como vacío)."""
    df = filing.obj().to_dataframe()
    if acc is not None:
        if df is None or (isinstance(df, pd.DataFrame) and df.empty):
            _escribir_cache(dir_cache_sec("form4", acc + ".json.gz"), {"df": _VACIO})
        elif isinstance(df, pd.DataFrame):
            _escribir_cache(dir_cache_sec("form4", acc + ".json.gz"), {"df": df})
    return df


# ---- 13F-HR: tenencias por número de accesión y lista de los 2 últimos por gestor --------------------------------
class _Tenencias13F:
    """Lo que ``_posicion`` necesita de un 13F-HR, sin la tabla completa: valores crudos por ticker (orden y dtype
    originales). ``posicion(tk)`` reproduce bit a bit ``float(sel[col].sum())`` de la tabla."""

    def __init__(self, periodo, posiciones: dict, dtypes: list):
        self.report_period = periodo
        self._pos = posiciones
        self._dtypes = dtypes

    def posicion(self, tk):
        filas = self._pos.get(tk)
        if not filas:
            return 0.0, 0.0
        return (float(pd.Series(filas[0], dtype=self._dtypes[0]).sum()),
                float(pd.Series(filas[1], dtype=self._dtypes[1]).sum()))

    def a_dict(self) -> dict:
        return {"periodo": self.report_period, "posiciones": self._pos, "dtypes": self._dtypes}

    @classmethod
    def desde_dict(cls, d: dict) -> "_Tenencias13F":
        pos, dt = d["posiciones"], d["dtypes"]
        if not isinstance(pos, dict) or not isinstance(dt, list) or len(dt) != 2:
            raise ValueError("tenencias 13F con formato inesperado")
        return cls(d.get("periodo"), pos, dt)

    @classmethod
    def desde_thirteenf(cls, thirteenf) -> "_Tenencias13F":
        it = getattr(thirteenf, "infotable", None)
        if it is None or "Ticker" not in it.columns:
            raise ValueError("infotable del 13F-HR ausente o sin columna Ticker")
        acc, val = it["SharesPrnAmount"], it["Value"]
        pos = {}
        for tk, idx in it.groupby("Ticker", sort=False, dropna=True).indices.items():
            if isinstance(tk, str):        # ``it["Ticker"] == tk`` (tk str) solo coincide con cadenas
                pos[tk] = [acc.iloc[idx].tolist(), val.iloc[idx].tolist()]
        periodo = getattr(thirteenf, "report_period", _SIN_PERIODO)
        return cls(None if periodo is _SIN_PERIODO else str(periodo), pos, [str(acc.dtype), str(val.dtype)])


_SIN_PERIODO = object()


def _tenencias_cacheadas(filing):
    """``_Tenencias13F`` guardadas para el filing (por accesión) o None."""
    acc = _accesion(filing)
    if not acc:
        return None
    ruta = dir_cache_sec("13f", acc + ".json.gz")
    d = _leer_cache(ruta)
    if d is None:
        return None
    try:
        return _Tenencias13F.desde_dict(d)
    except Exception:  # noqa: BLE001
        _borrar(ruta)
        return None


def _a_tenencias(obj, filing):
    """Convierte el 13F parseado por edgartools (lanza ValueError si la tabla no es legible) y lo guarda por accesión."""
    t = _Tenencias13F.desde_thirteenf(obj)
    acc = _accesion(filing)
    if acc:
        _escribir_cache(dir_cache_sec("13f", acc + ".json.gz"), t.a_dict())
    return t


_lock_listas = threading.Lock()


def _ruta_listas() -> str:
    return dir_cache_sec("13f", "listas.json")


def _leer_listas() -> dict:
    ruta = _ruta_listas()
    try:
        with open(ruta, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or d.get("esquema") != ESQUEMA_CACHE_SEC or not isinstance(d.get("gestores"), dict):
            raise ValueError("formato inesperado")
        return d["gestores"]
    except FileNotFoundError:
        return {}
    except Exception:  # noqa: BLE001
        _borrar(ruta)
        return {}


def _lista_13f_cacheada(cik) -> list[str] | None:
    """Accesiones de los 2 últimos 13F-HR del gestor si la lista guardada sigue vigente (``TTL_LISTA_13F_HORAS``)."""
    with _lock_listas:
        e = _leer_listas().get(str(cik))
    if not isinstance(e, dict):
        return None
    accs, t = e.get("acc"), e.get("t")
    if (not isinstance(accs, list) or not accs or not all(isinstance(a, str) and _ACCESION_RE.match(a) for a in accs)
            or not isinstance(t, (int, float)) or not (0 <= time.time() - t < TTL_LISTA_13F_HORAS * 3600)):
        return None
    return accs


def _guardar_lista_13f(cik, accs: list[str]) -> None:
    from src.reporting.cache_resultados import escribir_atomico
    with _lock_listas:
        gest = _leer_listas()
        gest[str(cik)] = {"acc": accs, "t": time.time()}
        try:
            escribir_atomico(_ruta_listas(), json.dumps({"esquema": ESQUEMA_CACHE_SEC, "gestores": gest}).encode())
        except Exception as exc:  # noqa: BLE001
            logger.warning("no se pudo escribir la lista de 13F (%s)", _resumir_error(exc))


def liberar_memoria_sec() -> dict:
    """Suelta la memoria que edgartools (y los memos de este proyecto) retienen tras un análisis completo.

    Vacía las cachés en memoria de edgartools (``functools.lru_cache`` de sus módulos y la caché de companyfacts), el
    memo de facts XBRL de ``valuation_floors`` y ejecuta ``gc.collect()``. No toca ninguna caché en disco ni afecta a
    los resultados: lo que se suelta se vuelve a pedir (o a leer de la caché HTTP en disco) si hace falta. Devuelve
    ``{"lru_vaciadas": n, "gc": objetos}``. Nunca lanza."""
    import sys
    n = 0
    try:
        from edgar.entity.entity_facts import clear_company_facts_cache
        clear_company_facts_cache()
    except Exception:  # noqa: BLE001
        pass
    for nombre, mod in list(sys.modules.items()):
        if mod is None or not (nombre == "edgar" or nombre.startswith("edgar.")):
            continue
        for obj in list(getattr(mod, "__dict__", {}).values()):
            limpiar = getattr(obj, "cache_clear", None)
            if callable(limpiar) and getattr(obj, "__module__", None) == nombre:
                try:
                    limpiar()
                    n += 1
                except Exception:  # noqa: BLE001
                    pass
    try:
        from src.levels import valuation_floors
        valuation_floors.vaciar_memo_facts()
    except Exception:  # noqa: BLE001
        pass
    return {"lru_vaciadas": n, "gc": gc.collect()}


def _listar_form4(empresa, desde: str, max_filings: int):
    """``empresa.get_filings(form="4", filing_date="desde:")`` evitando, cuando no cambia el resultado, la carga de TODO
    el historial de submissions (JPM: 72 páginas JSON en cada consulta).

    edgartools devuelve primero las filas del bloque reciente y DESPUÉS las de las páginas antiguas, sin reordenar. Por
    eso los ``max_filings`` primeros son los mismos con solo el bloque reciente si (a) no hay páginas, (b) el bloque
    reciente ya aporta ``max_filings`` Form 4 en la ventana, o (c) su filing más antiguo es ANTERIOR a ``desde`` (las
    páginas son aún más antiguas y el filtro las descartaría). Si no se cumple, si la empresa tiene predecesoras o
    ante cualquier duda se usa la llamada completa de siempre."""
    try:
        datos = empresa.data
        if not datos._loaded_all_filings and not empresa._predecessor_chain:
            parcial = empresa.get_filings(form="4", filing_date=f"{desde}:", trigger_full_load=False)
            if parcial is not None:
                import pyarrow.compute as pc
                mas_antiguo = pc.min(datos.filings.data["filing_date"]).as_py()
                desde_d = datetime.strptime(desde, "%Y-%m-%d").date()
                if (not datos._files or len(parcial) >= max_filings
                        or (mas_antiguo is not None and mas_antiguo < desde_d)):
                    return parcial
    except Exception:  # noqa: BLE001  (fakes de tests, otra version de edgartools: camino de siempre)
        pass
    return empresa.get_filings(form="4", filing_date=f"{desde}:")


def obtener_form4(ticker_symbol, dias=365, max_filings=60):
    """
    Transacciones de insiders (Form 4) de los últimos `dias`.
    La columna 'Code' permite filtrar P (compra en mercado abierto).

    Errores (nunca se devuelve un DataFrame vacío para ocultar un fallo):
    * Falla de red / ticker inexistente / error de edgartools al listar filings: la excepción se propaga.
    * Fallo de parseo de filings individuales: se registra (logging + ``warnings.warn``). Si fallan MÁS de
      ``UMBRAL_FALLO_FORM4`` (50 %) de los filings intentados se lanza ``RuntimeError`` (resultado no fiable).
    * "Consulta exitosa sin filings en el periodo" devuelve un DataFrame vacío (cero real).
    ``df.attrs`` incluye ``filings_total`` (intentados) y ``filings_fallidos``.

    Rendimiento (mismo resultado): cada filing ya parseado se lee de la caché por accesión; los que faltan se
    descargan en paralelo (``HILOS_FORM4`` hilos, limitador global de edgartools <= 10 peticiones/s) y se concatenan
    en el orden original. Los fallos se reintentan en la consulta siguiente (no se cachean).
    """
    _asegurar_identidad()
    empresa = Company(ticker_symbol)
    desde = (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d")
    filings = _listar_form4(empresa, desde, max_filings)
    elegidos = []
    for i, filing in enumerate(filings if filings is not None else []):
        if i >= max_filings:
            break
        elegidos.append(filing)
    total = len(elegidos)
    # Resultado de cada filing EN SU ORDEN: ("ok", df) o ("error", exc). Los que están en la caché por accesión no se
    # descargan; el resto se descarga en paralelo (limitador global) y se guarda.
    resultados: list = [None] * total
    cachear = cache_sec_habilitada()
    pendientes = []
    for i, filing in enumerate(elegidos):
        acc = _accesion(filing) if cachear else None
        if acc is not None:
            en_cache, df = _form4_de_cache(acc)
            if en_cache:
                resultados[i] = ("ok", df)
                continue
        pendientes.append((i, filing, acc))

    def _uno(item):
        i, filing, acc = item
        try:
            return i, ("ok", _parsear_form4(filing, acc))
        except Exception as exc:  # noqa: BLE001
            return i, ("error", exc)

    if len(pendientes) > 1 and cachear and descarga_paralela_permitida():
        with ThreadPoolExecutor(max_workers=HILOS_FORM4, thread_name_prefix="form4") as ex:
            for i, r in ex.map(_uno, pendientes):
                resultados[i] = r
    else:
        for item in pendientes:
            i, r = _uno(item)
            resultados[i] = r

    filas, fallidos, ultimo_error = [], 0, None
    for i, (estado, df) in enumerate(resultados):
        if estado == "error":
            fallidos += 1
            ultimo_error = df
            logger.warning("Form 4 %s: filing %d ilegible (%s)", ticker_symbol, i, _resumir_error(df))
            continue
        if df is not None and not df.empty:
            filas.append(df)
    if total and fallidos / total > UMBRAL_FALLO_FORM4:
        raise RuntimeError(
            f"Form 4 {ticker_symbol}: {fallidos} de {total} filings no pudieron parsearse "
            f"(último error: {_resumir_error(ultimo_error)})") from ultimo_error
    if fallidos:
        warnings.warn(f"Form 4 {ticker_symbol}: {fallidos} de {total} filings no pudieron parsearse; "
                      f"el conteo de compras puede estar subestimado", RuntimeWarning, stacklevel=2)
    salida = pd.concat(filas, ignore_index=True) if filas else pd.DataFrame()
    salida.attrs["filings_total"] = total
    salida.attrs["filings_fallidos"] = fallidos
    return salida


def compras_insiders(ticker_symbol, dias=365, max_filings=60):
    """
    Solo compras reales en mercado abierto (Transaction Code == 'P'). Devuelve (df, resumen).

    Comportamiento ante fallos (contrato para el consumidor):
    * Consulta fallida (red, ticker desconocido, mayoría de filings ilegibles): LANZA excepción
      (ver ``obtener_form4``). Nunca devuelve ceros para un fallo: el consumidor debe capturarla y tratar
      el dato como no disponible.
    * Consulta exitosa con 0 compras P (incluye "sin Form 4 en el periodo"): devuelve resumen con
      ``compras=0`` y ``disponible=True``.
    ``resumen``: compras, acciones, valor_usd, transacciones_analizadas, disponible (siempre True si
    retorna), filings_total, filings_fallidos (filings individuales ilegibles, minoría tolerada).
    """
    df = obtener_form4(ticker_symbol, dias, max_filings)
    meta = {"disponible": True, "filings_total": int(df.attrs.get("filings_total", 0)),
            "filings_fallidos": int(df.attrs.get("filings_fallidos", 0))}
    if df.empty or "Code" not in df.columns:
        # edgartools omite 'Code' cuando ningún Form 4 trae transacciones: es un cero real, no un error.
        return pd.DataFrame(), {"compras": 0, "acciones": 0.0, "valor_usd": 0.0,
                                "transacciones_analizadas": 0, **meta}
    compras = df[df["Code"].astype(str).str.strip() == "P"].copy()
    acciones = pd.to_numeric(compras["Shares"], errors="coerce").sum() if "Shares" in compras else 0.0
    valor = pd.to_numeric(compras["Value"], errors="coerce").sum() if "Value" in compras else 0.0
    resumen = {
        "compras": int(len(compras)),
        "acciones": float(acciones) if not compras.empty else 0.0,
        "valor_usd": float(valor) if not compras.empty else 0.0,
        "transacciones_analizadas": int(len(df)),
        **meta,
    }
    return compras, resumen


def _posicion(thirteenf, tk):
    """(acciones, valor_usd) del ticker en un 13F-HR. Lanza ValueError si la tabla no es legible."""
    it = getattr(thirteenf, "infotable", None)
    if it is None or "Ticker" not in it.columns:
        # No se puede confundir "tabla ilegible" con "sin posición": se trata como fallo del gestor.
        raise ValueError("infotable del 13F-HR ausente o sin columna Ticker")
    sel = it[it["Ticker"] == tk]
    return float(sel["SharesPrnAmount"].sum()), float(sel["Value"].sum())


def _consultar_gestor(nombre, cik, tk):
    """Fila 13F del gestor para `tk`, o None si respondió pero no tiene posición. Lanza si la consulta falla.

    Con la caché SEC: si la lista de sus 2 últimos 13F-HR sigue vigente y sus tenencias están en disco, no hay red."""
    cachear = cache_sec_habilitada()
    tens = None
    if cachear:
        accs = _lista_13f_cacheada(cik)
        if accs:
            tens = [_tenencias_cacheadas(_Acc(a)) for a in accs[:2]]
            if any(t is None for t in tens):
                tens = None
    if tens is None:
        lista = list(Company(cik).get_filings(form="13F-HR").latest(2))
        if not lista:
            raise LookupError("sin 13F-HR disponibles en EDGAR")
        if not cachear:
            return _fila_13f(nombre, tk, lista[0].obj(), lista[1].obj() if len(lista) > 1 else None, _posicion)
        # Mismo orden que sin caché: se obtienen ambos 13F y luego se leen las posiciones.
        objs = [_tenencias_cacheadas(f) or f.obj() for f in lista]
        tens = [o if isinstance(o, _Tenencias13F) else _a_tenencias(o, f) for o, f in zip(objs, lista)]
        accs = [_accesion(f) for f in lista]
        if all(accs):
            _guardar_lista_13f(cik, accs)
    return _fila_13f(nombre, tk, tens[0], tens[1] if len(tens) > 1 else None, _posicion_tenencias)


class _Acc:
    """Filing del que solo se conoce la accesión (lista vigente en caché)."""

    def __init__(self, acc: str):
        self.accession_no = acc


def _posicion_tenencias(t: "_Tenencias13F", tk):
    return t.posicion(tk)


def _fila_13f(nombre, tk, actual, previo, posicion):
    acc, val = posicion(actual, tk)
    acc_prev = posicion(previo, tk)[0] if previo is not None else 0.0
    if acc <= 0 and acc_prev <= 0:
        return None
    periodo = actual.report_period
    if periodo is None and isinstance(actual, _Tenencias13F):
        raise AttributeError("el 13F-HR no trae report_period")
    return {
        "gestor": nombre,
        "periodo": periodo if isinstance(actual, _Tenencias13F) else str(periodo),
        "acciones": acc,
        "valor_usd": val,
        "acciones_previas": acc_prev,
        "cambio_pct": ((acc - acc_prev) / acc_prev * 100.0) if acc_prev > 0 else None,
        "pasivo": nombre in GESTORES_PASIVOS,
    }


def obtener_13f_ticker(ticker_symbol, gestores=None):
    """
    Posición del ticker en el último 13F-HR de cada gestor, con cambio vs. trimestre previo.

    DataFrame (una fila por gestor CON posición, activos y pasivos): gestor, periodo, acciones, valor_usd,
    acciones_previas, cambio_pct, pasivo (bool; True para ``GESTORES_PASIVOS``: Vanguard/State Street, que se
    muestran pero NO deben contarse como acumulación de convicción, igual que case_studies.PASIVOS).

    ``df.attrs`` (siempre presentes, también si todos fallan y con ``gestores=`` personalizado; la clasificación
    activo/pasivo se hace por nombre contra ``GESTORES_PASIVOS``):
    * ``consultados``: nº de gestores intentados.
    * ``fallidos``: nombres de los gestores cuya consulta lanzó excepción o no respondió (sin 13F-HR,
      tabla ilegible, etc.). Estos NO se tratan como "sin posición".
    * ``errores``: {nombre: 'TipoError: mensaje'} para los fallidos.
    * ``sin_posicion``: gestores (activos y pasivos) que respondieron y no tienen el ticker (ni ahora ni el
      trimestre previo); ``sin_posicion_activos`` / ``sin_posicion_pasivos`` son su partición por tipo.
    * ``respondieron``: consultados - len(fallidos).
    * ``consultados_activos`` / ``respondieron_activos``: gestores activos intentados / que respondieron sin
      fallar (con o sin posición). ``consultados_pasivos`` / ``respondieron_pasivos``: ídem para pasivos.
    Cada fallo se registra con ``warnings.warn`` (RuntimeWarning) y logging; la función no lanza por gestor.
    Si TODOS fallan devuelve un DataFrame vacío (con las columnas) y ``fallidos`` lleno: el consumidor debe
    tratarlo como dato no disponible, no como cero. Si solo responden pasivos (``respondieron_activos == 0``)
    tampoco hay dato de convicción activa. Ver ``resumir_13f`` para el conteo de acumulación.
    """
    _asegurar_identidad()
    gestores = gestores or GESTORES_13F
    tk = ticker_symbol.strip().upper()
    filas, fallidos, errores, sin_posicion = [], [], {}, []
    for nombre, cik in gestores.items():
        try:
            fila = _consultar_gestor(nombre, cik, tk)
        except Exception as exc:  # noqa: BLE001
            resumen_err = _resumir_error(exc)
            fallidos.append(nombre)
            errores[nombre] = resumen_err
            logger.warning("13F %s (CIK %s) falló para %s: %s", nombre, cik, tk, resumen_err)
            warnings.warn(f"13F {nombre}: consulta fallida para {tk} ({resumen_err})", RuntimeWarning, stacklevel=2)
            continue
        if fila is None:
            sin_posicion.append(nombre)
        else:
            filas.append(fila)
    df = pd.DataFrame(filas, columns=COLUMNAS_13F)
    pasivos = [n for n in gestores if n in GESTORES_PASIVOS]
    activos = [n for n in gestores if n not in GESTORES_PASIVOS]
    fallidos_set = set(fallidos)
    df.attrs.update({
        "consultados": len(gestores), "fallidos": fallidos, "errores": errores,
        "sin_posicion": sin_posicion, "respondieron": len(gestores) - len(fallidos),
        "sin_posicion_activos": [n for n in sin_posicion if n not in GESTORES_PASIVOS],
        "sin_posicion_pasivos": [n for n in sin_posicion if n in GESTORES_PASIVOS],
        "consultados_activos": len(activos),
        "respondieron_activos": sum(1 for n in activos if n not in fallidos_set),
        "consultados_pasivos": len(pasivos),
        "respondieron_pasivos": sum(1 for n in pasivos if n not in fallidos_set),
    })
    if gestores and len(fallidos) == len(gestores):
        warnings.warn(f"13F: los {len(gestores)} gestores fallaron para {tk}; dato no disponible",
                      RuntimeWarning, stacklevel=2)
    return df


def resumir_13f(df):
    """
    Conteo de acumulación 13F con la MISMA definición que case_studies (pasivos excluidos del flag).

    Entrada: DataFrame de ``obtener_13f_ticker``. Salida (dict):
    * ``disponible``: ``respondieron_activos > 0``. Si solo responden pasivos (o ningún gestor), el dato de
      convicción activa NO está disponible. Con al menos un activo respondiendo, "0 gestores con posición" es un
      cero real.
    * ``consultados``, ``respondieron``, ``fallidos`` (lista de nombres).
    * ``consultados_activos``, ``respondieron_activos``, ``consultados_pasivos``, ``respondieron_pasivos``.
    * ``n_con_posicion`` y ``n_acumulando``: SOLO gestores activos (drop-in para ``scoring.s_13f``); ``None``
      (no 0) cuando ``respondieron_activos == 0``. Acumulando = cambio_pct > 0 o posición nueva
      (acciones_previas <= 0 con acciones > 0).
    * ``n_con_posicion_total``, ``n_pasivos_con_posicion``, ``n_pasivos_acumulando``: informativos, siempre int.
    Si el DataFrame no trae los attrs nuevos (``*_activos``/``*_pasivos``) se infieren de la columna ``pasivo`` y
    de ``fallidos``/``sin_posicion``; sin ningún attr, solo cuentan los gestores con fila (un DataFrame vacío sin
    attrs resulta no disponible).
    """
    attrs = getattr(df, "attrs", None) or {}
    if len(df):
        pasivo = df["pasivo"].astype(bool) if "pasivo" in df else df["gestor"].isin(GESTORES_PASIVOS)
        cambio = pd.to_numeric(df["cambio_pct"], errors="coerce")
        nuevas = pd.to_numeric(df["acciones_previas"], errors="coerce").fillna(0) <= 0
        acum = (cambio > 0) | nuevas
    else:
        pasivo = acum = pd.Series(dtype=bool)
    filas_act, filas_pas = int((~pasivo).sum()), int(pasivo.sum())

    fallidos = list(attrs.get("fallidos", []))
    sin_pos = list(attrs.get("sin_posicion", []))
    inf_resp_act = filas_act + sum(1 for n in sin_pos if n not in GESTORES_PASIVOS)
    inf_resp_pas = filas_pas + sum(1 for n in sin_pos if n in GESTORES_PASIVOS)
    inf_cons_act = inf_resp_act + sum(1 for n in fallidos if n not in GESTORES_PASIVOS)
    inf_cons_pas = inf_resp_pas + sum(1 for n in fallidos if n in GESTORES_PASIVOS)

    def _entero(clave, inferido):
        valor = attrs.get(clave)
        return int(valor) if valor is not None else int(inferido)

    # max(...): una fila en el DataFrame prueba que ese gestor respondió, aunque un attr diga lo contrario.
    resp_act = max(_entero("respondieron_activos", inf_resp_act), filas_act)
    resp_pas = max(_entero("respondieron_pasivos", inf_resp_pas), filas_pas)
    cons_act = max(_entero("consultados_activos", inf_cons_act), resp_act)
    cons_pas = max(_entero("consultados_pasivos", inf_cons_pas), resp_pas)
    disponible = resp_act > 0
    return {
        "disponible": disponible,
        "consultados": _entero("consultados", cons_act + cons_pas),
        "respondieron": _entero("respondieron", resp_act + resp_pas),
        "fallidos": fallidos,
        "consultados_activos": cons_act,
        "respondieron_activos": resp_act,
        "consultados_pasivos": cons_pas,
        "respondieron_pasivos": resp_pas,
        "n_con_posicion": filas_act if disponible else None,
        "n_acumulando": int((acum & ~pasivo).sum()) if disponible else None,
        "n_con_posicion_total": int(len(df)),
        "n_pasivos_con_posicion": filas_pas,
        "n_pasivos_acumulando": int((acum & pasivo).sum()),
    }


def obtener_financieros_xbrl(ticker_symbol):
    """Estados financieros XBRL del último 10-K/10-Q vía edgartools."""
    _asegurar_identidad()
    fin = Company(ticker_symbol).get_financials()
    if fin is None:
        return {}
    return {
        "ingresos": fin.get_revenue(),
        "utilidad_neta": fin.get_net_income(),
        "income_statement": fin.income_statement().to_dataframe(),
        "balance_sheet": fin.balance_sheet().to_dataframe(),
        "cash_flow": fin.cash_flow_statement().to_dataframe(),
    }
