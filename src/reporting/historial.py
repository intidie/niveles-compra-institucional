"""Historial de analisis por ticker: resultado persistido (para no calcular dos veces), ficha PNG y resumen JSON.

Almacen en disco (local y app instalada): ``userdata.directorio_datos()/historial/<TICKER>/`` (``%APPDATA%\\
NivelesInstitucionales`` en Windows; ``NIVELES_DATA_DIR`` en tests). Cada calculo es una ENTRADA con id
``AAAAMMDD-HHMMSS-mmm-<c|r>`` (c = completo, r = rapido) y hasta cinco archivos:

==========================  ==============  =====================================================================
archivo                     tipo            contenido
==========================  ==============  =====================================================================
``<id>.resumen.json``       permanente      cifras clave (~2-4 KB): fecha y hora, precio, valor justo IP y propio,
                                            upside, etapa de regimen, zonas N1-N4, scores, version y parametros
``<id>.png``                permanente      ficha de una imagen (Agg, sin navegador): minigrafico de precio + zonas +
                                            valor justo, regimen y tabla de cifras, con la fecha bien visible
``<id>.min.png``            permanente      miniatura de la misma ficha para la lista del historial
``<id>.res.json.gz``        pesado          ``res`` completo sin precios (JSON etiquetado, ``cache_resultados.a_json``)
                                            + escenarios de valor justo IP y propio + serie historica ligera
``<id>.ohlcv.npz``          pesado          precios OHLCV (``np.savez_compressed``, sin pickle)
==========================  ==============  =====================================================================

El PNG es la vista; el JSON es el dato. El resultado vigente de un ticker es su entrada mas reciente con archivos
pesados: al abrir el ticker se carga desde ahi (``cargar_ultimo``) y ``cache_resultados.evaluar_frescura`` decide si hay
que recalcular.

Limpieza (``purgar_automatico``; tras cada guardado y al pulsar «Liberar espacio»): se borran los archivos PESADOS de las
entradas con mas de ``Politica.dias_pesados`` dias o fuera de las ultimas ``max_pesados_por_ticker`` del ticker, y luego,
si el total (historial + ``cache_local.sqlite`` + benchmark) supera ``limite_mb``, los pesados mas antiguos. El resumen y
los PNG NUNCA se borran automaticamente (solo con ``purgar(fichas=True)``, accion explicita del usuario).

Robustez: escrituras atomicas (temporal + ``os.replace``); un archivo pesado ilegible se borra y el calculo se rehace;
un resumen ilegible se ignora en la lista. Datos de terceros: el resumen y la ficha solo llevan cifras agregadas (sin
nombres de insiders ni de congresistas); el detalle de Form 4 vive solo en el archivo pesado, que se purga.

En la nube (``userdata.en_nube()``): ``AlmacenMemoria`` (sin disco, solo los ultimos resumenes por ticker, sin PNG).
"""
from __future__ import annotations

import datetime as _dt
import glob
import io
import json
import os
import re
import threading
from collections import OrderedDict
from typing import Any

import numpy as np
import pandas as pd

from src.reporting import cache_resultados as cr
from src.reporting import userdata

CARPETA = "historial"
SUF_RESUMEN, SUF_PNG, SUF_MIN = ".resumen.json", ".png", ".min.png"
SUF_RES, SUF_OHLCV = ".res.json.gz", ".ohlcv.npz"
SUFIJOS_PESADOS = (SUF_RES, SUF_OHLCV)
SUFIJOS_FICHA = (SUF_RESUMEN, SUF_PNG, SUF_MIN)
ID_RE = re.compile(r"^\d{8}-\d{6}-\d{3}-[cr]$")
_RESERVADOS_WIN = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
ETAPAS = {1: "Base", 2: "Avance", 3: "Techo", 4: "Declive"}
COLORES_NIVEL = {1: "#2ea043", 2: "#00b4d8", 3: "#f59e0b", 4: "#a371f7"}   # mismos que app_ui
FICHA_PULGADAS, FICHA_DPI, MINI_DPI = (8.0, 4.5), 110, 34
ANIOS_MINIGRAFICO = 2
MAX_NUBE_POR_TICKER, MAX_NUBE_TICKERS = 5, 30


# =====================================================================================================================
# Resumen (el dato) -- funcion pura
# =====================================================================================================================
def _fair(esc: dict | None) -> float | None:
    med = (esc or {}).get("medio") if isinstance(esc, dict) else None
    v = cr.finito((med or {}).get("fair_value"))
    return v if v is not None and v > 0 else None


def _i(v: Any) -> int | None:
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None


def _txt(v: Any) -> str | None:
    return None if v is None else str(v)


def _upside(fair: float | None, px: float | None) -> float | None:
    return None if fair is None or not px else (fair - px) / px * 100.0


def _fecha_ultimo_cierre(res: dict) -> str | None:
    df = res.get("df")
    try:
        return pd.Timestamp(df.index[-1]).strftime("%Y-%m-%d") if df is not None and len(df) else None
    except Exception:  # noqa: BLE001
        return None


def resumen_de(res: dict, parametros: dict, esc_propio: dict | None = None, esc_ip: dict | None = None,
               ahora: _dt.datetime | None = None, version: str | None = None, id_: str | None = None) -> dict:
    """Cifras clave de un analisis (JSON pequeno, sin datos de terceros)."""
    ahora = (ahora or _dt.datetime.now().astimezone())
    if ahora.tzinfo is None:
        ahora = ahora.astimezone()
    tipo = cr.tipo_de(parametros)
    px = cr.finito(res.get("precio_actual"))
    f_ip, f_pr = _fair(esc_ip), _fair(esc_propio)
    reg = res.get("regimen") or {}
    etapa = reg.get("etapa")
    conf = res.get("confiabilidad") or {}
    bt = res.get("backtest_resumen") or {}
    zonas = [{"nivel": int(z.get("nivel", i + 1)), "r_inf": cr.finito(z.get("r_inf")), "r_sup": cr.finito(z.get("r_sup")),
              "dist_pct": cr.finito(z.get("dist_pct")), "n_familias": _i(z.get("n_familias")),
              "familias": [str(f) for f in z.get("familias") or []]}
             for i, z in enumerate(res.get("zonas") or [])][:4]
    return {
        "esquema": cr.ESQUEMA_RESULTADOS, "id": id_ or nuevo_id(ahora, tipo), "ticker": str(res.get("ticker") or "").upper(),
        "calculado_en": ahora.isoformat(timespec="seconds"), "tipo": tipo, "version": version or cr.version_codigo(),
        "parametros": dict(parametros), "precio": px, "fecha_ultimo_cierre": _fecha_ultimo_cierre(res),
        "vj_ip": f_ip, "vj_propio": f_pr, "upside_ip_pct": _upside(f_ip, px), "upside_propio_pct": _upside(f_pr, px),
        "incertidumbre_ip": _txt(((esc_ip or {}).get("medio") or {}).get("incertidumbre")) if f_ip else None,
        "incertidumbre_propio": _txt(((esc_propio or {}).get("medio") or {}).get("incertidumbre")) if f_pr else None,
        "regimen": {"etapa": None if etapa is None else int(etapa), "nombre": ETAPAS.get(etapa),
                    "rs_mansfield": cr.finito(reg.get("rs_mansfield")),
                    "fecha_semana": None if reg.get("fecha_semana") is None else str(reg.get("fecha_semana"))},
        "zonas": zonas,
        "confluencia": cr.finito(res.get("confluencia_score")), "confiabilidad": cr.finito(conf.get("indice")),
        "cobertura": cr.finito(conf.get("cobertura")),
        "backtest": ({"fill_rate": cr.finito(bt.get("fill_rate")), "bounce": cr.finito(bt.get("bounce")),
                      "n_fills": _i(bt.get("n_fills")), "anios": _i(res.get("anios_backtest"))} if bt else None),
        "n_avisos": len(res.get("avisos") or []), "n_errores": len(res.get("errores") or []),
    }


def comparar(anterior: dict | None, actual: dict | None) -> dict:
    """Cambio entre dos resumenes: valor justo (IP y propio, absoluto y %), precio y zonas N1-N4 (r_inf / r_sup)."""
    a, b = anterior or {}, actual or {}

    def delta(k):
        x, y = cr.finito(a.get(k)), cr.finito(b.get(k))
        if x is None or y is None:
            return None
        return {"antes": x, "ahora": y, "dif": y - x, "pct": (y / x - 1.0) * 100.0 if x else None}
    za = {z["nivel"]: z for z in a.get("zonas") or []}
    zb = {z["nivel"]: z for z in b.get("zonas") or []}
    zonas = []
    for n in sorted(set(za) | set(zb)):
        x, y = za.get(n) or {}, zb.get(n) or {}
        zonas.append({"nivel": n, "antes": [x.get("r_inf"), x.get("r_sup")] if x else None,
                      "ahora": [y.get("r_inf"), y.get("r_sup")] if y else None,
                      "cambio_r_sup_pct": ((y["r_sup"] / x["r_sup"] - 1) * 100.0
                                           if x.get("r_sup") and y.get("r_sup") else None)})
    ea, eb = (a.get("regimen") or {}).get("etapa"), (b.get("regimen") or {}).get("etapa")
    return {"precio": delta("precio"), "vj_ip": delta("vj_ip"), "vj_propio": delta("vj_propio"),
            "etapa": {"antes": ea, "ahora": eb, "cambio": ea != eb}, "zonas": zonas}


def nuevo_id(ahora: _dt.datetime, tipo: str) -> str:
    return f"{ahora:%Y%m%d-%H%M%S}-{ahora.microsecond // 1000:03d}-{'c' if tipo == 'completo' else 'r'}"


def fecha_legible(iso: str | None) -> str:
    """"05/12/2026 14:30" en la hora local del equipo."""
    try:
        t = _dt.datetime.fromisoformat(str(iso))
        if t.tzinfo is not None:
            t = t.astimezone()
        return t.strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return "fecha n/d"


# =====================================================================================================================
# Ficha PNG (la vista) -- matplotlib Agg sin pyplot (seguro en hilos, sin navegador)
# =====================================================================================================================
def _m(v: float | None, dec: int = 2) -> str:
    return "n/d" if v is None else f"${v:,.{dec}f}"


def _p(v: float | None) -> str:
    return "n/d" if v is None else f"{v:+.1f} %"


def cierres_minigrafico(df: pd.DataFrame | None, anios: int = ANIOS_MINIGRAFICO) -> pd.Series | None:
    """Cierres semanales de los ultimos ``anios`` (unos 100 puntos: ligero y suficiente para la ficha)."""
    if df is None or len(df) == 0 or "Close" not in df.columns:
        return None
    s = df["Close"].astype(float)
    idx = pd.DatetimeIndex(s.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    s = pd.Series(s.to_numpy(), index=idx)
    s = s[s.index >= s.index[-1] - pd.DateOffset(years=anios)]
    w = s.resample("W-FRI").last().dropna()
    if len(w) and w.index[-1] < s.index[-1]:
        w.loc[s.index[-1]] = s.iloc[-1]
    return w


def generar_ficha(resumen: dict, cierres: pd.Series | None = None) -> tuple[bytes, bytes]:
    """(png de la ficha, png de la miniatura). Fondo oscuro como la app; la fecha va en la cabecera."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    bg, panel, txt, muted, grid = "#0d1117", "#131722", "#e6edf3", "#a8b3c1", "#232936"
    fig = Figure(figsize=FICHA_PULGADAS, dpi=FICHA_DPI, facecolor=bg)
    FigureCanvasAgg(fig)
    tk = resumen.get("ticker") or "?"
    fecha = fecha_legible(resumen.get("calculado_en"))
    tipo = "análisis completo" if resumen.get("tipo") == "completo" else "cálculo rápido"
    fig.text(0.02, 0.93, tk, color=txt, fontsize=20, fontweight="bold", va="center", parse_math=False)
    fig.text(0.98, 0.93, fecha, color="#ffd866", fontsize=17, fontweight="bold", va="center", ha="right", parse_math=False)
    fig.text(0.02, 0.855, f"{tipo} · cierre {resumen.get('fecha_ultimo_cierre') or 'n/d'}", color=muted, fontsize=9,
             va="center")
    px = cr.finito(resumen.get("precio"))
    ax = fig.add_axes((0.06, 0.10, 0.52, 0.70), facecolor=panel)
    for sp in ax.spines.values():
        sp.set_color(grid)
    ax.tick_params(colors=muted, labelsize=7)
    ax.grid(True, color=grid, lw=0.5)
    if cierres is not None and len(cierres) > 1:
        ax.plot(cierres.index, cierres.to_numpy(), color="#f0f6fc", lw=1.3)
        ax.set_xlim(cierres.index[0], cierres.index[-1])
        lo, hi = float(np.nanmin(cierres)), float(np.nanmax(cierres))
    else:
        ax.text(0.5, 0.5, "sin precios", color=muted, ha="center", va="center", transform=ax.transAxes, parse_math=False)
        lo = hi = px or 1.0
    vals = [v for v in (lo, hi, px) if v]
    for z in resumen.get("zonas") or []:
        if z.get("r_inf") and z.get("r_sup"):
            c = COLORES_NIVEL.get(z["nivel"], "#888888")
            ax.axhspan(z["r_inf"], z["r_sup"], color=c, alpha=0.28, lw=0)
            ax.text(0.005, z["r_sup"], f"N{z['nivel']}", color=c, fontsize=7, transform=ax.get_yaxis_transform(),
                    va="bottom")
            vals += [z["r_inf"], z["r_sup"]]
    for clave, color, nombre in (("vj_ip", "#4493f8", "VJ IP"), ("vj_propio", "#ff7eb6", "VJ propio")):
        v = cr.finito(resumen.get(clave))
        if v and px and 0.3 * px <= v <= 3 * px:
            ax.axhline(v, color=color, lw=1.1, ls="--")
            ax.text(0.995, v, nombre, color=color, fontsize=7, transform=ax.get_yaxis_transform(), ha="right",
                    va="bottom")
            vals.append(v)
    if vals:
        a, b = min(vals), max(vals)
        m = (b - a) * 0.06 or a * 0.05
        ax.set_ylim(a - m, b + m)
    ax.xaxis.set_major_locator(__import__("matplotlib.dates", fromlist=["AutoDateLocator"]).AutoDateLocator(maxticks=5))
    ax.xaxis.set_major_formatter(__import__("matplotlib.dates", fromlist=["DateFormatter"]).DateFormatter("%m/%y"))

    reg = resumen.get("regimen") or {}
    etapa = reg.get("etapa")
    filas = [("Precio", _m(px)),
             ("VJ InvestingPro", f"{_m(resumen.get('vj_ip'))}  {_p(resumen.get('upside_ip_pct'))}"),
             ("VJ motor propio", f"{_m(resumen.get('vj_propio'))}  {_p(resumen.get('upside_propio_pct'))}"),
             ("Régimen", "n/d" if etapa is None else f"Etapa {etapa} · {ETAPAS.get(etapa, '')}"),
             ("Confluencia", "n/d" if resumen.get("confluencia") is None else f"{resumen['confluencia']:.0f}/100"),
             ("Confiabilidad", "n/d" if resumen.get("confiabilidad") is None else f"{resumen['confiabilidad']:.0f}/100")]
    for z in resumen.get("zonas") or []:
        filas.append((f"N{z['nivel']}", f"{_m(z.get('r_inf'))} - {_m(z.get('r_sup'))}  {_p(z.get('dist_pct'))}"))
    y = 0.79
    for k, v in filas:
        color = COLORES_NIVEL.get(int(k[1])) if k.startswith("N") and k[1:].isdigit() else muted
        fig.text(0.62, y, k, color=color, fontsize=9, va="top", parse_math=False)
        fig.text(0.98, y, v, color=txt, fontsize=9, va="top", ha="right", parse_math=False)
        y -= 0.07
    fig.text(0.62, 0.04, "No es asesoría financiera", color=muted, fontsize=7, parse_math=False)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=FICHA_DPI, facecolor=bg)
    mini = io.BytesIO()
    fig.savefig(mini, format="png", dpi=MINI_DPI, facecolor=bg)
    fig.clear()
    return buf.getvalue(), mini.getvalue()


# =====================================================================================================================
# Almacen en disco
# =====================================================================================================================
def _nombre_dir(ticker: str) -> str:
    t = userdata.normalizar_ticker(ticker)
    if t is None:
        raise ValueError(f"ticker invalido: {ticker!r}")
    return t + "_" if t.split(".")[0] in _RESERVADOS_WIN else t


def _tam(ruta: str) -> int:
    try:
        return os.path.getsize(ruta)
    except OSError:
        return 0


def _listar(d: str) -> list[str]:
    """Nombres del directorio, incluidos los ocultos (``glob`` omite los que empiezan por punto)."""
    try:
        return os.listdir(d)
    except OSError:
        return []


def _tam_dir(ruta: str) -> int:
    tot = 0
    for r, _d, fs in os.walk(ruta):
        tot += sum(_tam(os.path.join(r, f)) for f in fs)
    return tot


class Almacen:
    """Historial y resultados persistidos en ``<base>/historial``. Thread-safe (un ``RLock`` por instancia)."""

    en_disco = True

    def __init__(self, base: str | None = None):
        self.base = base or userdata.directorio_datos()
        self.raiz = os.path.join(self.base, CARPETA)
        self._lock = threading.RLock()

    # ---- rutas
    def dir_ticker(self, ticker: str) -> str:
        return os.path.join(self.raiz, _nombre_dir(ticker))

    def ruta(self, ticker: str, id_: str, suf: str) -> str:
        if not ID_RE.match(id_ or ""):
            raise ValueError(f"id invalido: {id_!r}")
        return os.path.join(self.dir_ticker(ticker), id_ + suf)

    # ---- escritura
    def guardar(self, res: dict, parametros: dict, esc_propio: dict | None = None, esc_ip: dict | None = None,
                serie: dict | None = None, ahora: _dt.datetime | None = None, ficha: bool = True,
                politica: cr.Politica | None = None) -> dict | None:
        """Guarda una entrada (pesados + resumen + ficha) y purga segun la politica. Devuelve el resumen o None si
        ``res`` no tiene precio. Escritura atomica por archivo; el resumen se escribe el ULTIMO (una entrada sin resumen
        es invisible y la purga la elimina)."""
        if not res or res.get("precio_actual") is None or not userdata.normalizar_ticker(res.get("ticker")):
            return None
        tk = userdata.normalizar_ticker(res.get("ticker"))
        res = {**res, "ticker": tk}
        if ahora is None and res.get("calculado_en"):       # misma fecha que el sello en memoria (app_ui.sellar_resultado)
            try:
                ahora = _dt.datetime.fromisoformat(str(res["calculado_en"]))
            except ValueError:
                ahora = None
        resumen = resumen_de(res, parametros, esc_propio, esc_ip, ahora)
        with self._lock:
            id_ = resumen["id"] = self._id_libre(tk, resumen["id"])
            df = res.get("df")
            pesado = {"res": {k: v for k, v in res.items() if k not in ("df", "calculado_en", "calculo_id")},
                      "esc_propio": esc_propio, "esc_ip": esc_ip, "serie": serie}
            cr.escribir_atomico(self.ruta(tk, id_, SUF_RES), cr.a_json_gz(pesado))
            if df is not None and len(df):
                cr.escribir_atomico(self.ruta(tk, id_, SUF_OHLCV), cr.df_a_npz(df))
            if ficha:
                try:
                    png, mini = generar_ficha(resumen, cierres_minigrafico(df))
                    cr.escribir_atomico(self.ruta(tk, id_, SUF_PNG), png)
                    cr.escribir_atomico(self.ruta(tk, id_, SUF_MIN), mini)
                    resumen["png_kb"] = round(len(png) / 1024, 1)
                except Exception as e:  # noqa: BLE001  (la ficha es opcional: el dato es el resumen)
                    resumen["ficha_error"] = f"{type(e).__name__}: {e}"
            cr.escribir_atomico(self.ruta(tk, id_, SUF_RESUMEN),
                                json.dumps(resumen, ensure_ascii=False, indent=1, allow_nan=False,
                                           default=str).encode("utf-8"))
            try:
                self.purgar_automatico(politica or cr.cargar_politica(self.base))
            except Exception:  # noqa: BLE001  (la purga nunca impide guardar)
                pass
        return resumen

    def _id_libre(self, ticker: str, id_: str) -> str:
        """El mismo id o, si ya existe (dos calculos en el mismo segundo), el siguiente milisegundo libre: nunca se pisa
        una entrada anterior."""
        base, ms, tipo = id_[:-6], int(id_[-5:-2]), id_[-1]
        for k in range(1000):
            c = f"{base}-{(ms + k) % 1000:03d}-{tipo}"
            if not os.path.exists(self.ruta(ticker, c, SUF_RESUMEN)):
                return c
        return id_

    # ---- lectura
    def _leer_resumen(self, ruta: str) -> dict | None:
        try:
            with cr.con_reintentos(lambda: open(ruta, encoding="utf-8")) as f:
                d = json.load(f)
            return d if isinstance(d, dict) and ID_RE.match(str(d.get("id"))) else None
        except (OSError, ValueError):
            return None

    def listar(self, ticker: str) -> list[dict]:
        """Resumenes del ticker, del mas reciente al mas antiguo, con ``tiene_pesado`` y ``tiene_png``."""
        try:
            d = self.dir_ticker(ticker)
        except ValueError:
            return []
        out = []
        for ruta in glob.glob(os.path.join(glob.escape(d), "*" + SUF_RESUMEN)):
            r = self._leer_resumen(ruta)
            if r is None:
                continue
            base = ruta[: -len(SUF_RESUMEN)]
            r["tiene_pesado"] = os.path.exists(base + SUF_RES)
            r["tiene_png"] = os.path.exists(base + SUF_PNG)
            out.append(r)
        out.sort(key=lambda r: (str(r.get("calculado_en")), r["id"]), reverse=True)
        return out

    def tickers(self) -> list[str]:
        try:
            return sorted(n.rstrip("_") for n in os.listdir(self.raiz) if os.path.isdir(os.path.join(self.raiz, n)))
        except OSError:
            return []

    def leer_png(self, ticker: str, id_: str, mini: bool = False) -> bytes | None:
        try:
            with open(self.ruta(ticker, id_, SUF_MIN if mini else SUF_PNG), "rb") as f:
                return f.read()
        except (OSError, ValueError):
            return None

    def cargar(self, ticker: str, id_: str) -> dict | None:
        """``{"res": res (con df), "esc_propio", "esc_ip", "serie", "resumen"}`` o None. Si los archivos pesados estan
        corruptos se borran (el calculo se rehace) y devuelve None."""
        try:
            r_res, r_px, r_sum = (self.ruta(ticker, id_, s) for s in (SUF_RES, SUF_OHLCV, SUF_RESUMEN))
        except ValueError:
            return None
        resumen = self._leer_resumen(r_sum)
        if resumen is None or not os.path.exists(r_res):
            return None
        try:
            with open(r_res, "rb") as f:
                pesado = cr.de_json_gz(f.read())
            df = None
            if os.path.exists(r_px):
                with open(r_px, "rb") as f:
                    df = cr.npz_a_df(f.read())
            res = pesado["res"]
            if not isinstance(res, dict):
                raise ValueError("res no es un dict")
        except Exception:  # noqa: BLE001  (gzip/json/npz/clave corruptos: se descarta y se recalcula)
            self._borrar(ticker, id_, SUFIJOS_PESADOS)
            return None
        res["df"] = df
        res["calculado_en"], res["calculo_id"] = resumen.get("calculado_en"), id_
        return {"res": res, "esc_propio": pesado.get("esc_propio"), "esc_ip": pesado.get("esc_ip"),
                "serie": pesado.get("serie"), "resumen": resumen}

    def ultimo_resumen(self, ticker: str, con_pesado: bool = True) -> dict | None:
        for r in self.listar(ticker):
            if r.get("tiene_pesado") or not con_pesado:
                return r
        return None

    def cargar_ultimo(self, ticker: str) -> dict | None:
        """Entrada mas reciente con archivos pesados legibles (salta las corruptas)."""
        for r in self.listar(ticker):
            if not r.get("tiene_pesado"):
                continue
            c = self.cargar(ticker, r["id"])
            if c is not None:
                return c
        return None

    # ---- borrado y purga
    def _borrar(self, ticker: str, id_: str, sufijos) -> int:
        n = 0
        for s in sufijos:
            try:
                ruta = self.ruta(ticker, id_, s)
                tam = _tam(ruta)
                os.remove(ruta)
                n += tam
            except (OSError, ValueError):
                pass
        return n

    def _entradas_pesadas(self) -> list[tuple[str, dict]]:
        out = []
        for t in self.tickers():
            out += [(t, r) for r in self.listar(t) if r.get("tiene_pesado")]
        return out

    def _limpiar_huerfanos(self) -> int:
        """Borra temporales a medias y pesados sin resumen (escritura interrumpida). Nunca toca PNG con resumen."""
        n = 0
        for t in self.tickers():
            d = self.dir_ticker(t)
            ids_ok = {os.path.basename(p)[: -len(SUF_RESUMEN)] for p in glob.glob(os.path.join(glob.escape(d), "*" + SUF_RESUMEN))}
            for nom in _listar(d):
                p = os.path.join(d, nom)
                if nom.startswith(".tmp_"):
                    n += _tam(p)
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                    continue
                for s in SUFIJOS_PESADOS:
                    if nom.endswith(s) and nom[: -len(s)] not in ids_ok:
                        n += _tam(p)
                        try:
                            os.remove(p)
                        except OSError:
                            pass
        return n

    def purgar_automatico(self, politica: cr.Politica | None = None, ahora: _dt.datetime | None = None) -> dict:
        """Aplica la politica: edad, cantidad por ticker y limite total. Solo borra archivos PESADOS."""
        p = (politica or cr.cargar_politica(self.base)).normalizada()
        ahora = ahora or _dt.datetime.now().astimezone()
        if ahora.tzinfo is None:
            ahora = ahora.astimezone()
        info = {"por_edad": 0, "por_cantidad": 0, "por_limite": 0, "bytes": 0}
        with self._lock:
            info["bytes"] += self._limpiar_huerfanos()
            for t in self.tickers():
                pesadas = [r for r in self.listar(t) if r.get("tiene_pesado")]
                for i, r in enumerate(pesadas):
                    try:
                        edad = (ahora - _dt.datetime.fromisoformat(r["calculado_en"]).astimezone()).total_seconds() / 86400
                    except (KeyError, TypeError, ValueError):
                        edad = float("inf")
                    motivo = "por_cantidad" if i >= p.max_pesados_por_ticker else ("por_edad" if edad > p.dias_pesados else None)
                    if motivo:
                        info["bytes"] += self._borrar(t, r["id"], SUFIJOS_PESADOS)
                        info[motivo] += 1
            limite = p.limite_mb * 1024 * 1024
            total = self.uso()["total"]
            if total > limite:
                pesadas = sorted(self._entradas_pesadas(), key=lambda tr: (str(tr[1].get("calculado_en")), tr[1]["id"]))
                for t, r in pesadas:
                    if total <= limite:
                        break
                    b = self._borrar(t, r["id"], SUFIJOS_PESADOS)
                    total -= b
                    info["bytes"] += b
                    info["por_limite"] += 1
        return info

    def purgar(self, pesados: bool = True, fichas: bool = False, ticker: str | None = None, cache: bool = False) -> int:
        """Purga MANUAL («Liberar espacio»): pesados, fichas (PNG + resumen: solo si el usuario lo pide), y la cache
        SQLite de datos (``cache=True``). Devuelve los bytes liberados."""
        n = 0
        with self._lock:
            for t in ([ticker] if ticker else self.tickers()):
                try:
                    d = self.dir_ticker(t)
                except ValueError:
                    continue
                sufijos = (SUFIJOS_PESADOS if pesados else ()) + (SUFIJOS_FICHA if fichas else ())
                for nom in _listar(d):
                    p = os.path.join(d, nom)
                    if nom.endswith(sufijos) or nom.startswith(".tmp_"):
                        n += _tam(p)
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                try:
                    if not os.listdir(d):
                        os.rmdir(d)
                except OSError:
                    pass
            if cache:
                n += purgar_caches_datos(self.base)
        return n

    def uso(self) -> dict:
        """Bytes por categoria: ``pesados``, ``fichas`` (PNG + resumen), ``cache_sqlite``, ``benchmark`` y ``total`` (lo
        que cuenta para el limite), mas ``n_entradas`` y ``n_pesados``."""
        pes = fic = n_ent = n_pes = 0
        for r, _d, fs in os.walk(self.raiz):
            for f in fs:
                t = _tam(os.path.join(r, f))
                if f.endswith(SUFIJOS_PESADOS):
                    pes += t
                    n_pes += f.endswith(SUF_RES)
                else:
                    fic += t
                    n_ent += f.endswith(SUF_RESUMEN)
        sq = sum(_tam(os.path.join(self.base, "cache_local.sqlite" + s)) for s in ("", "-wal", "-shm"))
        bench = sum(_tam(p) for p in glob.glob(os.path.join(glob.escape(self.base), "benchmark_*.csv")))
        return {"pesados": pes, "fichas": fic, "cache_sqlite": sq, "benchmark": bench, "total": pes + fic + sq + bench,
                "n_entradas": n_ent, "n_pesados": n_pes, "ruta": self.raiz}


def purgar_caches_datos(base: str | None = None) -> int:
    """Vacía la cache SQLite (``cache_local``) y el CSV del benchmark. Se regeneran solos con la proxima consulta."""
    from src.reporting import cache_local
    base = base or userdata.directorio_datos()
    antes = sum(_tam(os.path.join(base, "cache_local.sqlite" + s)) for s in ("", "-wal", "-shm"))
    c = cache_local.CacheLocal(os.path.join(base, cache_local.NOMBRE_ARCHIVO))
    c.purgar(todo=True)
    try:
        import sqlite3
        con = sqlite3.connect(c.ruta)
        con.execute("VACUUM")
        con.close()
    except Exception:  # noqa: BLE001
        pass
    despues = sum(_tam(os.path.join(base, "cache_local.sqlite" + s)) for s in ("", "-wal", "-shm"))
    n = max(0, antes - despues)
    for p in glob.glob(os.path.join(glob.escape(base), "benchmark_*.csv")):
        n += _tam(p)
        try:
            os.remove(p)
        except OSError:
            pass
    return n


def caches_externas() -> dict[str, dict]:
    """Tamano de caches que la app usa pero no gestiona el historial (informativo en «Liberar espacio»)."""
    out = {}
    try:
        from src.data import stock_act
        out["stock_act"] = {"ruta": stock_act.REPO_DIR_DEFAULT, "bytes": _tam_dir(stock_act.REPO_DIR_DEFAULT)}
    except Exception:  # noqa: BLE001
        pass
    edgar = os.environ.get("EDGAR_LOCAL_DATA_DIR") or os.path.join(os.path.expanduser("~"), ".edgar")
    out["edgartools"] = {"ruta": edgar, "bytes": _tam_dir(os.path.join(edgar, "_tcache"))}
    return out


# =====================================================================================================================
# Nube: historial minimo en memoria (sin disco ni PNG)
# =====================================================================================================================
class AlmacenMemoria:
    """Solo los ultimos ``MAX_NUBE_POR_TICKER`` resumenes de ``MAX_NUBE_TICKERS`` tickers, en memoria del proceso."""

    en_disco = False

    def __init__(self):
        self._d: "OrderedDict[str, list[dict]]" = OrderedDict()
        self._lock = threading.Lock()

    def guardar(self, res: dict, parametros: dict, esc_propio: dict | None = None, esc_ip: dict | None = None,
                serie: dict | None = None, ahora: _dt.datetime | None = None, ficha: bool = False,
                politica: Any = None) -> dict | None:
        tk = userdata.normalizar_ticker((res or {}).get("ticker"))
        if not tk or res.get("precio_actual") is None:
            return None
        r = resumen_de({**res, "ticker": tk}, parametros, esc_propio, esc_ip, ahora)
        r["tiene_pesado"] = r["tiene_png"] = False
        with self._lock:
            lst = self._d.setdefault(tk, [])
            lst.insert(0, r)
            del lst[MAX_NUBE_POR_TICKER:]
            self._d.move_to_end(tk)
            while len(self._d) > MAX_NUBE_TICKERS:
                self._d.popitem(last=False)
        return r

    def listar(self, ticker: str) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._d.get((ticker or "").upper(), [])]

    def tickers(self) -> list[str]:
        return list(self._d)

    def leer_png(self, ticker: str, id_: str, mini: bool = False) -> bytes | None:
        return None

    def cargar(self, ticker: str, id_: str) -> dict | None:
        return None

    def cargar_ultimo(self, ticker: str) -> dict | None:
        return None

    def ultimo_resumen(self, ticker: str, con_pesado: bool = True) -> dict | None:
        lst = self.listar(ticker)
        return None if con_pesado or not lst else lst[0]

    def purgar_automatico(self, politica: Any = None, ahora: Any = None) -> dict:
        return {"por_edad": 0, "por_cantidad": 0, "por_limite": 0, "bytes": 0}

    def purgar(self, pesados: bool = True, fichas: bool = False, ticker: str | None = None, cache: bool = False) -> int:
        if fichas:
            with self._lock:
                if ticker:
                    self._d.pop(ticker.upper(), None)
                else:
                    self._d.clear()
        return 0

    def uso(self) -> dict:
        n = sum(len(v) for v in self._d.values())
        return {"pesados": 0, "fichas": 0, "cache_sqlite": 0, "benchmark": 0, "total": 0, "n_entradas": n,
                "n_pesados": 0, "ruta": "(memoria)"}


_ALMACENES: dict[str, Any] = {}
_lock_alm = threading.Lock()


def almacen_por_defecto() -> Almacen | AlmacenMemoria:
    """Disco en local/instalada (por directorio de datos: respeta ``NIVELES_DATA_DIR``); memoria en la nube."""
    clave = "__nube__" if userdata.en_nube() else userdata.directorio_datos()
    with _lock_alm:
        a = _ALMACENES.get(clave)
        if a is None:
            a = _ALMACENES[clave] = AlmacenMemoria() if clave == "__nube__" else Almacen(clave)
        return a


def mb(n: int | float) -> str:
    return f"{n / 1024 / 1024:,.1f} MB" if n >= 1024 * 1024 else f"{n / 1024:,.0f} KB"
