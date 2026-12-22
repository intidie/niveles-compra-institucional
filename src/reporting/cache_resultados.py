"""Persistencia de resultados de analisis: serializacion exacta, frescura (regla de recalculo) y reutilizacion parcial.

Funciones puras o con E/S acotada (sin NiceGUI ni red). Lo usan ``src/reporting/historial.py`` (almacen en disco por
ticker), ``main.analizar_ticker`` (backtest memoizado) y ``app_ui.py`` (carga al abrir un ticker).

Serializacion
-------------
* ``a_json`` / ``de_json``: JSON con etiquetas para los tipos que JSON no tiene (``pd.DataFrame``, ``pd.Series``,
  ``pd.Timestamp``, ``datetime``/``date``, tuplas, conjuntos, ``np.ndarray``). Los floats se escriben con ``repr`` (ida y
  vuelta exacta, NaN/inf incluidos); los escalares de numpy pasan a escalares de Python con el mismo valor. Nada se
  guarda en pickle (un archivo manipulado no puede ejecutar codigo).
* Precios OHLCV: ``guardar_df_npz`` / ``cargar_df_npz`` (``np.savez_compressed``, lectura con ``allow_pickle=False``):
  columnas numericas float64/int64 e indice en nanosegundos + zona horaria. Ida y vuelta bit a bit. Sin dependencias
  nuevas (pyarrow no se usa).
* ``escribir_atomico``: archivo temporal en el mismo directorio + ``os.replace`` (un corte a mitad no deja un archivo
  a medias con el nombre final).

Frescura (cuando recalcular)
----------------------------
``evaluar_frescura(meta, requeridos, politica, ahora)`` -> ``(fresco, motivo)``. Un resultado guardado deja de servir si:

1. la ``version`` del codigo que lo genero es distinta de ``version_codigo()`` (version de la app + huella del codigo
   fuente de ``main.py`` y ``src/``; empaquetado, solo la version de la app);
2. los ``parametros`` no son compatibles: ``periodo`` y ``anios_backtest`` distintos, o se pide backtest/SEC y el
   guardado no los tenia (un analisis completo sirve para un calculo rapido, no al reves);
3. regla de tiempo de la ``Politica`` (configurable): ``"cierre"`` (por defecto: hubo un cierre de mercado de EE. UU.
   -dias habiles a las 16:30 de Nueva York- posterior al calculo), ``"dia"`` (otro dia natural), ``"horas"`` (mas de
   ``horas_max`` horas) o ``"manual"`` (nunca caduca por tiempo; solo con «Actualizar»). Los festivos no se modelan: en un
   festivo la regla ``cierre`` recalcula una vez de mas (nunca de menos).

Politica (``Politica``; ``cargar_politica()`` lee ``config_almacenamiento.json`` del directorio de datos y variables
``NIVELES_*``): frescura, recalculo automatico, dias y cantidad de calculos pesados retenidos por ticker y limite total.

Reutilizacion parcial
---------------------
``backtest_cacheado``: el resumen del backtest walk-forward depende SOLO del ``df`` de precios, ``anios`` y el codigo. Se
memoiza en ``cache_local`` (SQLite) con clave = huella SHA-1 de las columnas OHLCV + indice: si los precios son los mismos
(otra apertura del mismo dia tras el cierre, o un escaneo tras un analisis), el resultado es identico y no se recalcula.
"""
from __future__ import annotations

import base64
import dataclasses
import datetime as _dt
import gzip
import hashlib
import io
import json
import math
import os
import tempfile
import threading
from typing import Any, Callable

import numpy as np
import pandas as pd

from src.reporting import userdata

ESQUEMA_RESULTADOS = 1          # formato de los archivos guardados (subirlo invalida lo anterior)
ARCHIVO_CONFIG = "config_almacenamiento.json"
COLUMNAS_PRECIOS = ("Open", "High", "Low", "Close", "Volume", "Dividends", "Stock Splits", "Capital Gains")


# =====================================================================================================================
# Serializacion exacta (JSON etiquetado)
# =====================================================================================================================
def _tz_txt(tz: Any) -> str | None:
    return None if tz is None else str(tz)


def _codificar(x: Any) -> Any:
    if x is None or isinstance(x, (bool, str)):
        return x
    if isinstance(x, (int, np.integer)) and not isinstance(x, (bool, np.bool_)):
        return int(x)
    if isinstance(x, np.bool_):
        return bool(x)
    if isinstance(x, (float, np.floating)):
        return float(x)
    if isinstance(x, dict):
        if all(isinstance(k, str) for k in x):
            return {k: _codificar(v) for k, v in x.items()} if "__t" not in x else {"__t": "dict", "v": [
                [k, _codificar(v)] for k, v in x.items()]}
        return {"__t": "dict", "v": [[_codificar(k), _codificar(v)] for k, v in x.items()]}
    if isinstance(x, list):
        return [_codificar(v) for v in x]
    if isinstance(x, tuple):
        return {"__t": "tuple", "v": [_codificar(v) for v in x]}
    if isinstance(x, (set, frozenset)):
        return {"__t": "set", "v": [_codificar(v) for v in sorted(x, key=repr)]}
    if isinstance(x, pd.DataFrame):
        return {"__t": "df", "v": _df_a_dict(x)}
    if isinstance(x, pd.Series):
        return {"__t": "serie", "v": _df_a_dict(x.to_frame(name="__s__")), "nombre": _codificar(x.name)}
    if isinstance(x, pd.Timestamp):
        if x is pd.NaT:
            return {"__t": "nat"}
        return {"__t": "ts", "v": int(x.value), "tz": _tz_txt(x.tz), "u": getattr(x, "unit", "ns")}
    if x is pd.NaT:
        return {"__t": "nat"}
    if isinstance(x, _dt.datetime):
        return {"__t": "dt", "v": x.isoformat()}
    if isinstance(x, _dt.date):
        return {"__t": "date", "v": x.isoformat()}
    if isinstance(x, np.ndarray):
        return {"__t": "nd", "v": [_codificar(v) for v in x.tolist()], "dtype": str(x.dtype)}
    if isinstance(x, np.datetime64):
        return {"__t": "ts", "v": int(pd.Timestamp(x).value), "tz": None}
    try:
        if pd.isna(x):          # pd.NA y similares
            return None
    except (TypeError, ValueError):
        pass
    return {"__t": "repr", "v": repr(x)}      # ultimo recurso (con perdida); no deberia ocurrir con ``res``


def _unidad(dtype: Any) -> str:
    """Resolucion de un dtype datetime ("ns", "us", "ms", "s"): pandas 3 ya no fuerza nanosegundos."""
    u = getattr(dtype, "unit", None)
    if u:
        return str(u)
    try:
        return np.datetime_data(np.dtype(dtype))[0]
    except (TypeError, ValueError):
        return "ns"


def _df_a_dict(df: pd.DataFrame) -> dict:
    idx = df.index
    if isinstance(idx, pd.DatetimeIndex):
        ind = {"tipo": "dt", "v": idx.asi8.tolist(), "tz": _tz_txt(idx.tz), "nombre": idx.name, "u": _unidad(idx.dtype)}
    else:
        ind = {"tipo": "obj", "v": [_codificar(v) for v in idx.tolist()], "nombre": _codificar(idx.name),
               "dtype": str(idx.dtype)}
    cols = []
    for c in df.columns:
        s = df[c]
        dt = s.dtype
        if pd.api.types.is_datetime64_any_dtype(dt):
            vals = [None if v == np.iinfo(np.int64).min else int(v) for v in s.array.asi8.tolist()] \
                if hasattr(s.array, "asi8") else [_codificar(v) for v in s.tolist()]
            cols.append({"n": _codificar(c), "tipo": "dt", "tz": _tz_txt(getattr(dt, "tz", None)), "v": vals,
                         "u": _unidad(dt)})
        elif pd.api.types.is_bool_dtype(dt) and str(dt) == "bool":
            cols.append({"n": _codificar(c), "tipo": "bool", "v": [bool(v) for v in s.tolist()]})
        elif pd.api.types.is_integer_dtype(dt) and str(dt).startswith(("int", "uint")):
            cols.append({"n": _codificar(c), "tipo": "int", "dtype": str(dt), "v": [int(v) for v in s.tolist()]})
        elif pd.api.types.is_float_dtype(dt):
            cols.append({"n": _codificar(c), "tipo": "float", "dtype": str(dt), "v": [float(v) for v in s.tolist()]})
        else:
            cols.append({"n": _codificar(c), "tipo": "obj", "dtype": str(dt), "v": [_codificar(v) for v in s.tolist()]})
    return {"indice": ind, "cols": cols, "attrs": _codificar(dict(df.attrs)) if df.attrs else None}


def _dict_a_df(d: dict) -> pd.DataFrame:
    ind = d["indice"]
    if ind["tipo"] == "dt":
        idx = pd.DatetimeIndex(np.array(ind["v"], dtype="int64").view(f"M8[{ind.get('u', 'ns')}]"), name=ind.get("nombre"))
        if ind.get("tz"):
            idx = idx.tz_localize("UTC").tz_convert(ind["tz"])
    else:
        vals = [_decodificar(v) for v in ind["v"]]
        try:
            idx = pd.Index(vals, dtype=ind.get("dtype") or None, name=_decodificar(ind.get("nombre")))
        except (TypeError, ValueError):
            idx = pd.Index(vals, name=_decodificar(ind.get("nombre")))
    datos = {}
    nombres = []
    for c in d["cols"]:
        n = _decodificar(c["n"])
        nombres.append(n)
        t = c["tipo"]
        if t == "dt":
            arr = np.array([np.iinfo(np.int64).min if v is None else v for v in c["v"]],
                           dtype="int64").view(f"M8[{c.get('u', 'ns')}]")
            s = pd.Series(arr, index=idx)
            if c.get("tz"):
                s = s.dt.tz_localize("UTC").dt.tz_convert(c["tz"])
        elif t == "bool":
            s = pd.Series(c["v"], index=idx, dtype="bool")
        elif t in ("int", "float"):
            s = pd.Series(np.array(c["v"], dtype=c["dtype"]), index=idx)
        else:
            vals = [_decodificar(v) for v in c["v"]]
            try:
                s = pd.Series(vals, index=idx, dtype=c.get("dtype") or "object")
            except (TypeError, ValueError):
                s = pd.Series(vals, index=idx, dtype="object")
        datos[len(datos)] = s
    df = pd.DataFrame(datos, index=idx) if datos else pd.DataFrame(index=idx)
    df.columns = nombres
    if d.get("attrs"):
        df.attrs.update(_decodificar(d["attrs"]))
    return df


def _decodificar(x: Any) -> Any:
    if isinstance(x, list):
        return [_decodificar(v) for v in x]
    if not isinstance(x, dict):
        return x
    t = x.get("__t")
    if t is None:
        return {k: _decodificar(v) for k, v in x.items()}
    v = x.get("v")
    if t == "dict":
        return {_hashable(_decodificar(k)): _decodificar(val) for k, val in v}
    if t == "tuple":
        return tuple(_decodificar(e) for e in v)
    if t == "set":
        return {_hashable(_decodificar(e)) for e in v}
    if t == "df":
        return _dict_a_df(v)
    if t == "serie":
        s = _dict_a_df(v)["__s__"]
        s.name = _decodificar(x.get("nombre"))
        return s
    if t == "nat":
        return pd.NaT
    if t == "ts":
        ts = pd.Timestamp(int(v))
        if x.get("u") and x["u"] != "ns":
            ts = ts.as_unit(x["u"])
        return ts.tz_localize("UTC").tz_convert(x["tz"]) if x.get("tz") else ts
    if t == "dt":
        return _dt.datetime.fromisoformat(v)
    if t == "date":
        return _dt.date.fromisoformat(v)
    if t == "nd":
        return np.array(_decodificar(v), dtype=x.get("dtype") or None)
    if t == "repr":
        return v
    return {k: _decodificar(val) for k, val in x.items()}


def _hashable(x: Any) -> Any:
    return tuple(_hashable(e) for e in x) if isinstance(x, list) else x


def a_json(obj: Any) -> str:
    """Texto JSON (con NaN/Infinity literales) que ``de_json`` devuelve al mismo objeto."""
    return json.dumps(_codificar(obj), ensure_ascii=False, separators=(",", ":"), allow_nan=True)


def de_json(txt: str | bytes) -> Any:
    return _decodificar(json.loads(txt))


def a_json_gz(obj: Any, nivel: int = 6) -> bytes:
    return gzip.compress(a_json(obj).encode("utf-8"), compresslevel=nivel, mtime=0)


def de_json_gz(datos: bytes) -> Any:
    return de_json(gzip.decompress(datos).decode("utf-8"))


# ---- precios OHLCV en npz comprimido (sin pickle) -------------------------------------------------------------------
def df_a_npz(df: pd.DataFrame) -> bytes:
    """``np.savez_compressed`` con el indice (ns, int64), la zona horaria y cada columna numerica. Lanza ``ValueError``
    si hay columnas no numericas (los precios de yfinance son todos numericos)."""
    if not isinstance(df.index, pd.DatetimeIndex):
        raise ValueError("el indice de precios debe ser DatetimeIndex")
    arrays: dict[str, np.ndarray] = {"__indice__": df.index.asi8.astype("int64")}
    cols = []
    for i, c in enumerate(df.columns):
        a = df[c].to_numpy()
        if a.dtype.kind not in "fiub":
            raise ValueError(f"columna no numerica en precios: {c!r}")
        arrays[f"c{i}"] = a
        cols.append(str(c))
    meta = {"tz": _tz_txt(df.index.tz), "nombre_indice": df.index.name, "columnas": cols, "esquema": ESQUEMA_RESULTADOS,
            "u": _unidad(df.index.dtype)}
    arrays["__meta__"] = np.array(json.dumps(meta))
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    return buf.getvalue()


def npz_a_df(datos: bytes) -> pd.DataFrame:
    with np.load(io.BytesIO(datos), allow_pickle=False) as z:
        meta = json.loads(str(z["__meta__"]))
        idx = pd.DatetimeIndex(z["__indice__"].astype("int64").view(f"M8[{meta.get('u', 'ns')}]"),
                               name=meta.get("nombre_indice"))
        if meta.get("tz"):
            idx = idx.tz_localize("UTC").tz_convert(meta["tz"])
        datos_cols = {c: z[f"c{i}"] for i, c in enumerate(meta["columnas"])}
    return pd.DataFrame(datos_cols, index=idx)


# ---- escritura atomica ----------------------------------------------------------------------------------------------
def con_reintentos(fn, *args, intentos: int = 8, espera: float = 0.05):
    """En Windows el antivirus o el indexador pueden bloquear unos milisegundos un archivo recien creado: PermissionError
    pasajero. Se reintenta (~1.4 s como mucho) y, si persiste, se lanza."""
    import time
    for i in range(intentos):
        try:
            return fn(*args)
        except PermissionError:
            if i == intentos - 1:
                raise
            time.sleep(espera * (i + 1))


def escribir_atomico(ruta: str, datos: bytes) -> None:
    d = os.path.dirname(ruta) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".part", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(datos)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        con_reintentos(os.replace, tmp, ruta)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# =====================================================================================================================
# Version del codigo y parametros
# =====================================================================================================================
_VERSION: dict[str, str] = {}
_lock_version = threading.Lock()


def _archivos_codigo(raiz: str) -> list[str]:
    out = [os.path.join(raiz, "main.py")]
    for sub in ("data", "levels", "validation", "reporting"):
        d = os.path.join(raiz, "src", sub)
        try:
            out += [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith((".py", ".json"))]
        except OSError:
            pass
    return out


def version_codigo() -> str:
    """``<version app>+<sha1[:10] del codigo de main.py y src/>``. Empaquetado (sin fuentes .py) solo la version de la
    app (cada instalador nuevo trae otra version). Se calcula una vez por proceso."""
    with _lock_version:
        if "v" in _VERSION:
            return _VERSION["v"]
        try:
            from src.__version__ import __version__ as app
        except Exception:  # noqa: BLE001
            app = "0"
        h = hashlib.sha1(f"esquema{ESQUEMA_RESULTADOS}".encode())
        n = 0
        if not userdata.congelado():
            raiz = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            for ruta in _archivos_codigo(raiz):
                # los propios almacenes no cambian resultados: excluirlos evita invalidar todo al tocar la UI del historial
                if os.path.basename(ruta) in ("historial.py", "cache_resultados.py", "userdata.py", "exporter.py"):
                    continue
                try:
                    with open(ruta, "rb") as f:
                        h.update(f.read())
                    n += 1
                except OSError:
                    pass
        _VERSION["v"] = f"{app}+{h.hexdigest()[:10]}" if n else f"{app}+e{ESQUEMA_RESULTADOS}"
        return _VERSION["v"]


def parametros_analisis(periodo: str = "10y", anios_backtest: int = 5, backtest: bool = True, sec: bool = True,
                        valor_justo: bool = True) -> dict:
    """Parametros que cambian el resultado de ``main.analizar_ticker`` (el capital no: la UI lo reparte al pintar)."""
    return {"periodo": str(periodo), "anios_backtest": int(anios_backtest), "backtest": bool(backtest), "sec": bool(sec),
            "valor_justo": bool(valor_justo)}


def tipo_de(params: dict) -> str:
    """``completo`` (backtest + SEC) o ``rapido`` (cualquier otra combinacion: el calculo rapido de valor justo)."""
    return "completo" if params.get("backtest") and params.get("sec") else "rapido"


def parametros_compatibles(guardado: dict | None, pedido: dict | None) -> tuple[bool, str | None]:
    g, p = guardado or {}, pedido or {}
    if not g:
        return False, "sin parámetros guardados"
    if str(g.get("periodo")) != str(p.get("periodo", g.get("periodo"))):
        return False, f"periodo distinto ({g.get('periodo')} → {p.get('periodo')})"
    for k, nombre in (("backtest", "backtest"), ("sec", "SEC"), ("valor_justo", "valor justo")):
        if p.get(k) and not g.get(k):
            return False, f"el guardado no incluye {nombre}"
    if p.get("backtest") and int(g.get("anios_backtest", -1)) != int(p.get("anios_backtest", g.get("anios_backtest", -1))):
        return False, "años de backtest distintos"
    return True, None


# =====================================================================================================================
# Politica configurable
# =====================================================================================================================
REGLAS_FRESCURA = ("cierre", "dia", "horas", "manual")


@dataclasses.dataclass
class Politica:
    frescura: str = "cierre"          # cierre | dia | horas | manual (ver docstring del modulo)
    horas_max: float = 24.0           # solo con frescura="horas"
    # Al abrir un ticker desactualizado: False (defecto) = se muestra al instante con el aviso y el boton Actualizar;
    # True = se recalcula solo. Era True, pero un analisis completo (30-90 s) al abrir hacia que la app pareciera
    # tardar minutos en arrancar.
    auto_recalcular: bool = False
    dias_pesados: int = 30            # calculos pesados (precios + resultado detallado) mas viejos se borran
    max_pesados_por_ticker: int = 5   # ... y mas alla de los ultimos K por ticker
    limite_mb: float = 500.0          # tope del historial + caches de la app; se purga lo mas antiguo (nunca PNG/resumen)
    historial: bool = True            # guardar historial (en la nube siempre en memoria y sin PNG)

    def normalizada(self) -> "Politica":
        p = dataclasses.replace(self)
        if p.frescura not in REGLAS_FRESCURA:
            p.frescura = "cierre"
        p.horas_max = max(0.01, float(p.horas_max))
        p.dias_pesados = max(0, int(p.dias_pesados))
        p.max_pesados_por_ticker = max(1, int(p.max_pesados_por_ticker))
        p.limite_mb = max(0.0, float(p.limite_mb))
        return p


_ENV_POLITICA = {"NIVELES_FRESCURA": ("frescura", str), "NIVELES_HORAS_MAX": ("horas_max", float),
                 "NIVELES_AUTO_RECALCULAR": ("auto_recalcular", lambda v: v.strip().lower() in ("1", "true", "si", "sí")),
                 "NIVELES_DIAS_PESADOS": ("dias_pesados", int), "NIVELES_MAX_PESADOS": ("max_pesados_por_ticker", int),
                 "NIVELES_LIMITE_MB": ("limite_mb", float),
                 "NIVELES_HISTORIAL": ("historial", lambda v: v.strip().lower() not in ("0", "false", "no"))}


def cargar_politica(directorio: str | None = None, env: dict | None = None) -> Politica:
    """Politica por defecto, sobrescrita por ``<datos>/config_almacenamiento.json`` (claves = campos de ``Politica``) y
    luego por variables ``NIVELES_FRESCURA``, ``NIVELES_DIAS_PESADOS``, ``NIVELES_MAX_PESADOS``, ``NIVELES_LIMITE_MB``,
    ``NIVELES_AUTO_RECALCULAR``, ``NIVELES_HORAS_MAX``, ``NIVELES_HISTORIAL``. Valores invalidos se ignoran."""
    env = os.environ if env is None else env
    campos = {f.name: f.type for f in dataclasses.fields(Politica)}
    valores: dict[str, Any] = {}
    ruta = os.path.join(directorio or userdata.directorio_datos(), ARCHIVO_CONFIG)
    try:
        with open(ruta, encoding="utf-8") as f:
            cfg = json.load(f)
        if isinstance(cfg, dict):
            valores.update({k: v for k, v in cfg.items() if k in campos})
    except (OSError, ValueError):
        pass
    for var, (campo, conv) in _ENV_POLITICA.items():
        if env.get(var):
            try:
                valores[campo] = conv(env[var])
            except (TypeError, ValueError):
                pass
    try:
        return Politica(**valores).normalizada()
    except (TypeError, ValueError):
        return Politica()


def guardar_politica(p: Politica, directorio: str | None = None) -> str:
    d = directorio or userdata.directorio_datos()
    ruta = os.path.join(d, ARCHIVO_CONFIG)
    escribir_atomico(ruta, json.dumps(dataclasses.asdict(p.normalizada()), indent=1).encode("utf-8"))
    return ruta


# =====================================================================================================================
# Frescura
# =====================================================================================================================
HORA_CIERRE = (16, 30)    # 16:00 cierre NYSE/Nasdaq + 30 min para que yfinance publique la vela diaria definitiva


def _tz_ny():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/New_York")
    except Exception:  # noqa: BLE001  (sin base tz: aproximacion EST fija)
        return _dt.timezone(_dt.timedelta(hours=-5), "EST")


def ahora_utc() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _a_utc(t: Any) -> _dt.datetime:
    if isinstance(t, str):
        t = _dt.datetime.fromisoformat(t)
    if t.tzinfo is None:            # hora local ingenua -> se asume la zona del sistema
        t = t.astimezone()
    return t.astimezone(_dt.timezone.utc)


def ultimo_cierre(ahora: Any = None) -> _dt.datetime:
    """Instante (UTC) del ultimo cierre de mercado de EE. UU. <= ``ahora``: dia habil a las 16:30 de Nueva York.
    Sin calendario de festivos (en un festivo se considera que hubo cierre: recalcula una vez de mas, nunca de menos)."""
    ny = _tz_ny()
    t = _a_utc(ahora or ahora_utc()).astimezone(ny)
    d = t.date()
    for _ in range(8):
        if d.weekday() < 5:
            c = _dt.datetime(d.year, d.month, d.day, *HORA_CIERRE, tzinfo=ny)
            if c <= t:
                return c.astimezone(_dt.timezone.utc)
        d -= _dt.timedelta(days=1)
    return (t - _dt.timedelta(days=7)).astimezone(_dt.timezone.utc)


def evaluar_frescura(meta: dict | None, requeridos: dict | None = None, politica: Politica | None = None,
                     ahora: Any = None, version: str | None = None) -> tuple[bool, str]:
    """(fresco, motivo legible). ``meta``: resumen guardado (``calculado_en`` ISO con zona, ``version``, ``parametros``)."""
    if not meta:
        return False, "sin cálculo guardado"
    p = (politica or Politica()).normalizada()
    v = version or version_codigo()
    if meta.get("version") != v:
        return False, "versión del código distinta"
    if int(meta.get("esquema", 0)) != ESQUEMA_RESULTADOS:
        return False, "formato guardado antiguo"
    ok, motivo = parametros_compatibles(meta.get("parametros"), requeridos)
    if not ok:
        return False, f"parámetros distintos: {motivo}"
    try:
        calc = _a_utc(meta["calculado_en"])
    except (KeyError, TypeError, ValueError):
        return False, "fecha de cálculo ilegible"
    ahora_u = _a_utc(ahora or ahora_utc())
    if p.frescura == "manual":
        return True, "regla manual: solo se recalcula con «Actualizar»"
    if p.frescura == "horas":
        edad = (ahora_u - calc).total_seconds() / 3600.0
        return (edad <= p.horas_max, f"edad {edad:.1f} h (máx. {p.horas_max:g} h)")
    if p.frescura == "dia":
        hoy, dia_calc = ahora_u.astimezone().date(), calc.astimezone().date()
        return (dia_calc == hoy, "mismo día" if dia_calc == hoy else "calculado otro día")
    c = ultimo_cierre(ahora_u)
    if calc >= c:
        return True, "sin cierre de mercado nuevo desde el cálculo"
    return False, "hay un cierre de mercado nuevo desde el cálculo"


# =====================================================================================================================
# Reutilizacion parcial: backtest memoizado por huella de precios
# =====================================================================================================================
TTL_BACKTEST = 7 * 24 * 3600.0


def huella_df(df: pd.DataFrame | None) -> str | None:
    """SHA-1 de las columnas OHLCV (bytes float64) + indice (ns). Mismos precios -> misma huella."""
    if df is None or len(df) == 0:
        return None
    h = hashlib.sha1()
    h.update(np.asarray(pd.DatetimeIndex(df.index).asi8, dtype="int64").tobytes())
    for c in ("Open", "High", "Low", "Close", "Volume"):
        if c in df.columns:
            h.update(c.encode())
            h.update(np.ascontiguousarray(df[c].to_numpy(dtype="float64")).tobytes())
    return h.hexdigest()


def backtest_cacheado(ticker: str, anios: int, df: pd.DataFrame, calcular: Callable[[], dict],
                      cache: Any = None) -> tuple[dict, bool]:
    """(resumen del backtest, desde_cache). ``calcular()`` devuelve el resumen (dict). Clave = ticker + anios + huella de
    precios; version = ``version_codigo()``. Solo en local (``cache_local`` deshabilitado en la nube). El resumen se guarda
    con ``a_json`` (ida y vuelta exacta). Si la cache falla, se calcula (nunca lanza por la cache)."""
    if cache is None:
        from src.reporting import cache_local as cache
    h = huella_df(df)
    clave = f"backtest:{ticker.upper()}:{int(anios)}:{h}" if h else None
    ver = version_codigo()
    if clave:
        try:
            previo = cache.obtener(clave, ver)
            if isinstance(previo, dict) and "j" in previo:
                return de_json(previo["j"]), True
        except Exception:  # noqa: BLE001
            pass
    bt = calcular()
    if clave and isinstance(bt, dict):
        try:
            cache.guardar(clave, {"j": a_json(bt)}, "backtest", ticker, TTL_BACKTEST, ver)
        except Exception:  # noqa: BLE001
            pass
    return bt, False


def png_data_url(datos: bytes | None) -> str | None:
    return None if not datos else "data:image/png;base64," + base64.b64encode(datos).decode("ascii")


def finito(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None
