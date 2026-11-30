"""Fair Value al estilo InvestingPro / Finbox (modo "investingpro"): reproduce el METODO publicado, no sus cifras.

Fuentes del metodo ([IP] = InvestingPro Help Center, [FB] = Finbox, [INF] = inferido por este modulo):
* 16 modelos con nombres de InvestingPro (``MODELOS_IP``): 6 multiplos, 6 DCF (3 horizontes x exit/growth), 2 DDM, EPV (desactivado por
  defecto) y P/FFO (REIT) [IP].
* Agregacion [IP]: se excluye todo modelo con FV > 2.0 x precio o FV < 0.4 x precio ("100 % above / 60 % below"); sigue visible y
  reactivable. Fair Value = MEDIA ARITMETICA SIMPLE de los modelos restantes (sin pesos por familia, sin IQR, sin filtro de mediana).
  Upside = FV/P - 1; spread = min-max de los modelos usados.
* Multiplos [FB; INF para los modelos de multiplos]: multiplo elegido = MEDIA de (multiplo actual propio, mediana de 4 pares, mediana
  del sector); FV del modelo = media simple de (metrica LTM x multiplo, metrica Forward x multiplo) cuando hay forward.
  Equity bridge de los EV/*: EV - deuda + caja, entre acciones diluidas. Los pares (4, los mas cercanos en capitalizacion de la industria)
  y el sector se obtienen de yfinance (``Industry``/``Sector.top_companies``) con cache de 24 h en disco (solo local).
* DCF [FB]: ingresos de consenso (anios 1-2; ver ``_trayectoria_ingresos``) y convergencia a g; margen EBITDA, D&A, capex y NWC como % de
  ingresos y tasa impositiva -> UFCF; mitad de anio; valor terminal descontado al FINAL del anio N (para TODOS los DCF, tambien Gordon:
  es lo que publica Finbox y es conservador; ver docstring de ``_dcf``); D&A terminal = 95 % del capex; exit = media de tres multiplos.
* WACC [FB]: CAPM con Rf = ^TNX, beta de yfinance re-apalancada con la mediana de pares si se puede, MRP; Kd efectivo o sintetico por
  cobertura de intereses; pesos de mercado.
* DDM (stable growth y multi-stage) y EPV [FB].
* Escenario PESIMISTA (piso de la tarjeta; interpretacion del rango bajo de Finbox [INF]): DCF con WACC +0.5 pp y g -0.5 pp (los exit
  ademas con el multiplo de salida -0.5x en vez de g); multiplos con el MINIMO de los tres multiplos; DDM con ke +0.5 pp y g -0.5 pp.

Parametros NO publicados (elegidos aqui; los calibrables estan en ``ParamsIP``): MRP, g terminal, beta re-apalancada, extension de los
anios sin consenso, aproximacion del forward de EV/* (ver ``_metrica_forward``). No hay ajustes por ticker.

Validaciones que EXCLUYEN un modelo (con motivo): faltan datos (IPO reciente, sin metrica); metrica base <= 0 (EPS, EBITDA, EBIT,
ingresos, valor contable, FFO); WACC - g < 1 pp; EBITDA o UFCF terminal <= 0; valor por accion <= 0 (equity negativo); multiplo no
significativo (<= 0 o por encima de su tope en todos los componentes); DDM sin dividendos regulares; bancos/financieras sin DCF ni EV/*
(quedan P/E, P/B, P/S y DDM); P/FFO solo en REIT.

Es ADITIVO: no modifica ``fair_value`` ni los niveles tecnicos.
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from src.levels import fair_value as fv
from src.levels.fair_value import EntradasValoracion
from src.reporting import cache_local

# --- Constantes (la UI/los tests las leen de aqui) -------------------------------------------------------------------
OUTLIER_ALTO = 2.0                  # FV > 2.0 x precio => outlier ("100 % above") [IP]
OUTLIER_BAJO = 0.4                  # FV < 0.4 x precio => outlier ("60 % below") [IP]
N_PARES = 4                         # pares por modelo de multiplos [FB]
D_A_TERMINAL_SOBRE_CAPEX = 0.95     # D&A terminal = 95 % del capex [FB]
PESIMISTA_WACC_PP = 0.005           # Pesimista: WACC +0.5 pp ...
PESIMISTA_G_PP = 0.005              # ... y g -0.5 pp
PESIMISTA_EXIT_X = 0.5              # ... o multiplo de salida -0.5x
DIF_MIN_WACC_G = 0.01               # WACC - g minimo para que el DCF/DDM sea valido
WACC_RANGO = (0.06, 0.15)
BETA_RANGO = (0.6, 2.0)
KD_RANGO = (0.02, 0.12)
MARGEN_EBITDA_TOPE = 0.60           # tope del margen EBITDA proyectado
TOPES_MULTIPLO = {"pe": 150.0, "ev_ebitda": 100.0, "ev_ebit": 120.0, "ev_revenue": 100.0, "ps": 100.0, "pb": 100.0, "p_ffo": 80.0}
CRECIMIENTO_MIN, CRECIMIENTO_MAX = -0.30, 0.60      # recorte del crecimiento de ingresos usado en el DCF
INCERT_NIVELES = ("Baja", "Media", "Alta", "Muy alta")
VOL_RANGO_52S = 1.0                 # (max-min)/punto medio de 52 semanas > 1.0 => volatilidad alta (+1 nivel de incertidumbre)
CV_MARGEN_INESTABLE = 0.6           # CV del margen EBITDA historico > 0.6 (o margen <= 0) => margenes inestables (+1 nivel)
DESACTIVADOS_DEFECTO = frozenset({"ip_epv"})        # EPV: se observa desactivado en InvestingPro (AAPL) [IP]
# Pares/sector con cache
PARES_FETCH_MAX_HILOS = 8
VERSION_IP = "ip-1"


@dataclass
class ParamsIP:
    """Parametros NO publicados (calibrables) y overrides del usuario."""
    mrp: float = 0.055                  # prima de riesgo de mercado (Finbox usa Duff & Phelps ~ 5.5 %)
    g: float = 0.0275                   # crecimiento terminal (2.5-3.0 %)
    ext_k: float = 1.0                  # forma de la convergencia del crecimiento tras los anios de consenso: ((t-k0)/(N-k0))**ext_k
    wacc: float | None = None           # override del usuario (slider)
    rf: float | None = None
    margen_seguridad: float = 0.25

    def con(self, **kw) -> "ParamsIP":
        return ParamsIP(**{**asdict(self), **kw})


# (id, nombre exacto de InvestingPro, familia)
MODELOS_IP: tuple[tuple[str, str, str], ...] = (
    ("ip_pe", "P/E Multiples", "Múltiplos"),
    ("ip_ev_ebitda", "EV / EBITDA Multiples", "Múltiplos"),
    ("ip_ev_ebit", "EV / EBIT Multiples", "Múltiplos"),
    ("ip_ev_revenue", "EV / Revenue Multiples", "Múltiplos"),
    ("ip_ps", "Price / Sales Multiples", "Múltiplos"),
    ("ip_pb", "Price / Book Multiples", "Múltiplos"),
    ("ip_dcf5_ebitda_exit", "5Y DCF EBITDA Exit", "DCF"),
    ("ip_dcf5_growth_exit", "5Y DCF Growth Exit", "DCF"),
    ("ip_dcf5_revenue_exit", "5Y DCF Revenue Exit", "DCF"),
    ("ip_dcf10_growth_exit", "10Y DCF Growth Exit", "DCF"),
    ("ip_dcf10_revenue_exit", "10Y DCF Revenue Exit", "DCF"),
    ("ip_dcf10_ebitda_exit", "10Y DCF EBITDA Exit", "DCF"),
    ("ip_ddm_multi", "DDM Multi Stage", "Dividendos"),
    ("ip_ddm_stable", "DDM Stable Growth", "Dividendos"),
    ("ip_epv", "Earnings Power Value", "Valor"),
    ("ip_p_ffo", "P/FFO Multiples", "Múltiplos"),
)
IDS_IP = tuple(m[0] for m in MODELOS_IP)
_META = {m[0]: m for m in MODELOS_IP}
AVISO_IP = ("Valor estimado con el METODO publicado por InvestingPro/Finbox (media simple de modelos, outliers 2.0x/0.4x, multiplos "
            "propio-pares-sector, DCF con multiplo de salida). No replica sus cifras (pares, consenso y parametros internos no son "
            "publicos), no es una prediccion ni asesoria financiera. Los escenarios Medio y Pesimista son supuestos.")


def _f(x: Any) -> float | None:
    return fv._f(x)


def _res(id_: str, precio: float | None = None, motivo: str | None = None, **extra) -> dict:
    """Resultado de un modelo (precio por accion o motivo de exclusion)."""
    precio = _f(precio)
    ok = precio is not None and motivo is None
    if ok and precio <= 0:
        ok, motivo = False, "valor estimado <= 0 (equity negativo o flujos negativos)"
    if precio is None and motivo is None:
        motivo = "no se pudo calcular"
    return {"id": id_, "nombre": _META[id_][1], "familia": _META[id_][2], "precio": precio if ok else None, "aplicable": ok,
            "motivo": None if ok else motivo, **extra}


# --- Pares y sector ---------------------------------------------------------------------------------------------------
_CLAVES_MULT = ("pe", "fpe", "ev_ebitda", "ev_ebit", "ev_revenue", "ps", "pb")


def _multiplos_de_info(info: dict) -> dict:
    """Multiplos de mercado de un ``info`` de yfinance (None si faltan o no son positivos)."""
    def pos(k):
        v = _f(info.get(k))
        return v if v is not None and v > 0 else None
    ev, rev, om = _f(info.get("enterpriseValue")), _f(info.get("totalRevenue")), _f(info.get("operatingMargins"))
    ev_ebit = ev / (om * rev) if ev and rev and om and om * rev > 0 else None
    return {"pe": pos("trailingPE"), "fpe": pos("forwardPE"), "ev_ebitda": pos("enterpriseToEbitda"), "ev_ebit": ev_ebit,
            "ev_revenue": pos("enterpriseToRevenue"), "ps": pos("priceToSalesTrailing12Months"), "pb": pos("priceToBook")}


def _mediana_multiplos(lista: list[dict]) -> dict:
    out = {}
    for k in _CLAVES_MULT:
        v = [m[k] for m in lista if m.get(k) is not None]
        out[k] = float(np.median(v)) if v else None
    return out


def _simbolos_top(obj: Any) -> list[str]:
    try:
        tc = obj.top_companies
        if tc is None or len(tc) == 0:
            return []
        if "symbol" in getattr(tc, "columns", []):
            return [str(s) for s in tc["symbol"]]
        return [str(s) for s in tc.index]
    except Exception:  # noqa: BLE001
        return []


def _info_par(sym: str) -> dict | None:
    try:
        import yfinance as yf
        i = yf.Ticker(sym).info
        return i if i else None
    except Exception:  # noqa: BLE001
        return None


def obtener_pares(ticker: str, info: dict | None, n: int = N_PARES, fetch_info: Any = None, industry_symbols: Any = None,
                  sector_symbols: Any = None, usar_cache: bool = True) -> dict:
    """Pares (los ``n`` mas cercanos en capitalizacion dentro de la industria) y sector (top companies del sector) desde yfinance.

    Devuelve ``{"pares": [{"symbol","mcap","mult"}], "mult_pares": {...medianas}, "mult_sector": {...}, "betas_pares": [(beta, d/e)],
    "n_pares": int, "fuente": str}``. Cache 24 h en disco (solo local). ``fetch_info(sym)``, ``industry_symbols``, ``sector_symbols``
    son inyectables (tests). Sin industria/sector o sin red, devuelve estructuras vacias (el motor usa propio + sector de respaldo)."""
    clave = f"pares_ip:{ticker.upper()}"
    if usar_cache:
        previo = cache_local.obtener(clave, fv.VERSION_CODIGO + VERSION_IP)
        if isinstance(previo, dict) and "mult_pares" in previo:
            return previo
    vacio = {"pares": [], "mult_pares": {}, "mult_sector": {}, "betas_pares": [], "n_pares": 0, "fuente": "sin pares (no disponibles)"}
    info = info or {}
    try:
        import yfinance as yf
        ik, sk = info.get("industryKey"), info.get("sectorKey")
        ind = industry_symbols if industry_symbols is not None else (_simbolos_top(yf.Industry(ik)) if ik else [])
        sec = sector_symbols if sector_symbols is not None else (_simbolos_top(yf.Sector(sk)) if sk else [])
    except Exception:  # noqa: BLE001
        ind, sec = list(industry_symbols or []), list(sector_symbols or [])
    ind = [s for s in ind if s.upper() != ticker.upper()][:12]
    sec = [s for s in sec if s.upper() != ticker.upper()][:12]
    if not ind and not sec:
        return vacio
    getter = fetch_info or _info_par
    syms = list(dict.fromkeys(ind + sec))
    infos: dict[str, dict] = {}
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=PARES_FETCH_MAX_HILOS) as ex:
        for s, i in zip(syms, ex.map(getter, syms)):
            if i:
                infos[s] = i
    mc0 = _f(info.get("marketCap"))

    def cap(s):
        return _f(infos[s].get("marketCap")) or 0.0
    cand = [s for s in ind if s in infos and cap(s) > 0]
    if mc0 and mc0 > 0:
        cand.sort(key=lambda s: abs(math.log(cap(s) / mc0)))
    else:
        cand.sort(key=lambda s: -cap(s))
    elegidos = cand[:n]
    pares = [{"symbol": s, "mcap": cap(s), "mult": _multiplos_de_info(infos[s])} for s in elegidos]
    mult_sec = _mediana_multiplos([_multiplos_de_info(infos[s]) for s in sec if s in infos])
    betas = []
    for s in elegidos:
        b, de = _f(infos[s].get("beta")), _f(infos[s].get("debtToEquity"))
        if b is not None:
            betas.append((b, (de or 0.0) / 100.0))
    out = {"pares": pares, "mult_pares": _mediana_multiplos([p["mult"] for p in pares]), "mult_sector": mult_sec, "betas_pares": betas,
           "n_pares": len(pares), "fuente": f"yfinance Industry/Sector top_companies ({len(pares)} pares)"}
    if usar_cache and (pares or any(mult_sec.values())):
        cache_local.guardar(clave, out, "entradas", ticker, version=fv.VERSION_CODIGO + VERSION_IP)
    return out


# --- WACC ---------------------------------------------------------------------------------------------------------------
_COBERTURA_SPREAD = ((8.5, 0.007), (6.5, 0.009), (5.5, 0.011), (4.25, 0.014), (3.0, 0.019), (2.5, 0.026), (2.0, 0.031), (1.5, 0.042),
                     (1.25, 0.052), (0.8, 0.070))


def kd_sintetico(rf: float, cobertura: float | None) -> float:
    """Costo de deuda sintetico = Rf + spread segun cobertura de intereses (EBIT / gasto por intereses; tabla estilo Damodaran)."""
    if cobertura is None:
        return rf + 0.02
    for tope, spread in _COBERTURA_SPREAD:
        if cobertura >= tope:
            return rf + spread
    return rf + 0.09


def calcular_wacc_ip(e: EntradasValoracion, p: ParamsIP, pares: dict | None = None) -> dict:
    """WACC por CAPM: ke = Rf + beta x MRP. Rf = ^TNX (``e.rf``) o 4.2 %. Beta: la mediana de los betas de los pares DES-apalancada
    (beta/(1+(1-t)D/E)) y RE-apalancada con la estructura de capital de la empresa; sin pares, la beta propia de yfinance; acotada a
    [0.6, 2.0]. Kd: efectivo (intereses/deuda) si esta en [2 %, 12 %], si no sintetico por cobertura. Pesos de mercado E/(D+E)."""
    rf = _f(p.rf) if p.rf is not None else (_f(e.rf) if _f(e.rf) is not None else fv.RF_DEFECTO)
    t = fv._clip(_f(e.tasa_impositiva) if _f(e.tasa_impositiva) is not None else fv.TASA_IMPOSITIVA_DEFECTO, fv.TASA_MIN, fv.TASA_IMPOSITIVA_MAX)
    cap = (_f(e.precio) or 0.0) * (_f(e.acciones_diluidas) or 0.0)
    deuda = max(_f(e.deuda_total) or 0.0, 0.0)
    de = deuda / cap if cap > 0 else 0.0
    beta_p, origen = _f(e.beta), "beta propia de yfinance"
    bp = (pares or {}).get("betas_pares") or []
    if bp:
        des = [b / (1.0 + (1.0 - t) * d) for b, d in bp]
        beta_p = float(np.median(des)) * (1.0 + (1.0 - t) * de)
        origen = f"mediana de {len(bp)} pares des-apalancada y re-apalancada (D/E {de:.2f})"
    if beta_p is None:
        beta_p, origen = 1.0, "beta por defecto (sin dato)"
    beta = fv._clip(beta_p, *BETA_RANGO)
    ke = rf + beta * p.mrp
    interes, ebit = _f(e.gasto_interes_ltm), _f(e.ebit_ltm)
    kd, kd_origen = None, "sintetico por cobertura"
    if deuda > 0 and interes and interes > 0 and KD_RANGO[0] <= interes / deuda <= KD_RANGO[1]:
        kd, kd_origen = interes / deuda, "efectivo (intereses/deuda)"
    if kd is None:
        kd = kd_sintetico(rf, ebit / interes if ebit is not None and interes and interes > 0 else None)
    w_d = deuda / (deuda + cap) if cap > 0 and deuda > 0 else 0.0
    wacc_calc = (1.0 - w_d) * ke + w_d * kd * (1.0 - t)
    wacc = _f(p.wacc) if p.wacc is not None else fv._clip(wacc_calc, *WACC_RANGO)
    return {"rf": rf, "mrp": p.mrp, "beta": beta, "beta_origen": origen, "ke": ke, "kd": kd, "kd_origen": kd_origen, "tasa": t,
            "peso_deuda": w_d, "wacc": wacc, "wacc_calculado": wacc_calc, "wacc_origen": "usuario" if p.wacc is not None else "CAPM"}


# --- Multiplos ------------------------------------------------------------------------------------------------------------
_BENCH_CLAVE = {"pe": "pe", "ev_ebitda": "ev_ebitda", "ev_revenue": "ev_revenue", "ps": "p_s", "pb": "pb", "p_ffo": "p_ffo"}


def _ev(e: EntradasValoracion) -> float | None:
    px, acc = _f(e.precio), _f(e.acciones_diluidas)
    if not px or not acc:
        return None
    return px * acc + (_f(e.deuda_total) or 0.0) - (_f(e.caja) or 0.0)


def multiplos_propios(e: EntradasValoracion) -> dict:
    """Multiplos ACTUALES de la propia empresa (precio actual / metrica): pe, fpe, ev_ebitda, ev_ebit, ev_revenue, ps, pb."""
    px, acc = _f(e.precio), _f(e.acciones_diluidas)
    ev = _ev(e)
    cap = px * acc if px and acc else None

    def div(a, b):
        return a / b if a is not None and b is not None and b > 0 else None
    return {"pe": div(px, _f(e.eps_ltm)), "fpe": div(px, _f(e.eps_forward)), "ev_ebitda": div(ev, _f(e.ebitda_ltm)),
            "ev_ebit": div(ev, _f(e.ebit_ltm)), "ev_revenue": div(ev, _f(e.ingresos_ltm)), "ps": div(cap, _f(e.ingresos_ltm)),
            "pb": div(px, _f(e.bvps))}


def multiplo_elegido(clave: str, e: EntradasValoracion, pares: dict | None, minimo: bool = False, propio: dict | None = None) -> dict:
    """Multiplo elegido = MEDIA de (propio actual, mediana de los pares, mediana del sector) [FB]; con ``minimo`` (Pesimista) el MINIMO.
    Los componentes no significativos (None, <= 0 o por encima de ``TOPES_MULTIPLO``) se omiten. Sin mediana de sector de yfinance se usa
    la tabla de respaldo de ``fair_value.BENCHMARK_SECTORIAL``. ``valor`` None si no queda ninguno."""
    propio = propio if propio is not None else multiplos_propios(e)
    pares = pares or {}
    base = "pe" if clave == "fpe" else clave
    tope = TOPES_MULTIPLO.get(base, 100.0)
    comp = {"propio": propio.get(clave), "pares": (pares.get("mult_pares") or {}).get(clave),
            "sector": (pares.get("mult_sector") or {}).get(clave)}
    if comp["sector"] is None and clave in _BENCH_CLAVE:
        bm = (fv.BENCHMARK_SECTORIAL.get(e.sector or "") or {}).get(_BENCH_CLAVE[clave])
        comp["sector"] = bm
    if clave == "fpe" and comp["sector"] is None:
        comp["sector"] = (fv.BENCHMARK_SECTORIAL.get(e.sector or "") or {}).get("pe")
    val = {k: v for k, v in comp.items() if v is not None and 0 < v <= tope}
    nota = None if len(val) == 3 else ("sin pares: propio + sector" if "pares" not in val and val else None)
    if not val:
        return {"valor": None, "componentes": comp, "validos": val, "nota": "multiplo no significativo en todos los componentes"}
    v = min(val.values()) if minimo else float(np.mean(list(val.values())))
    return {"valor": v, "componentes": comp, "validos": val, "nota": nota}


def _crec_forward(e: EntradasValoracion, tipo: str) -> float | None:
    """Crecimiento de consenso del siguiente ejercicio ("+1y"; si solo hay "0y", ese) para la metrica forward [INF]."""
    lst = [c for c in (_f(x) for x in (e.consenso_ing if tipo == "ing" else e.consenso_ben) or []) if c is not None]
    return fv._clip(lst[-1], -0.5, 1.0) if lst else None


def _puente(e: EntradasValoracion) -> float | None:
    """Equity bridge: caja - deuda (la caja ya incluye inversiones corrientes)."""
    if _f(e.caja) is None or _f(e.deuda_total) is None:
        return None
    return float(e.caja) - float(e.deuda_total)


def _modelo_multiplo(id_: str, clave: str, e: EntradasValoracion, pares: dict | None, minimo: bool) -> dict:
    acc = _f(e.acciones_diluidas)
    if not acc or acc <= 0:
        return _res(id_, motivo="acciones diluidas no disponibles")
    propio = multiplos_propios(e)
    legs: list[float] = []
    det: dict[str, Any] = {}
    if clave == "pe":
        eps, ef = _f(e.eps_ltm), _f(e.eps_forward)
        m = multiplo_elegido("pe", e, pares, minimo, propio)
        if eps is not None and eps > 0 and m["valor"]:
            legs.append(eps * m["valor"])
        mf = multiplo_elegido("fpe", e, pares, minimo, propio)
        if ef is not None and ef > 0 and mf["valor"]:
            legs.append(ef * mf["valor"])
        det = {"multiplo": m["valor"], "multiplo_forward": mf["valor"], "componentes": m["componentes"]}
        if not legs:
            return _res(id_, motivo="EPS <= 0 o multiplo P/E no significativo")
    elif clave == "pb":
        bv = _f(e.bvps)
        if bv is None:
            return _res(id_, motivo="valor contable por accion no disponible")
        if bv <= 0:
            return _res(id_, motivo="valor contable negativo (equity negativo)")
        m = multiplo_elegido("pb", e, pares, minimo, propio)
        if not m["valor"]:
            return _res(id_, motivo="multiplo P/B no significativo")
        legs.append(bv * m["valor"])
        det = {"multiplo": m["valor"], "componentes": m["componentes"]}
    elif clave == "ps":
        rev = _f(e.ingresos_ltm)
        if rev is None or rev <= 0:
            return _res(id_, motivo="ingresos no disponibles o <= 0")
        m = multiplo_elegido("ps", e, pares, minimo, propio)
        if not m["valor"]:
            return _res(id_, motivo="multiplo P/S no significativo")
        legs.append(rev / acc * m["valor"])
        g = _crec_forward(e, "ing")
        if g is not None:
            legs.append(rev * (1.0 + g) / acc * m["valor"])
        det = {"multiplo": m["valor"], "componentes": m["componentes"]}
    elif clave == "p_ffo":
        ffo = fv._ffo(e, acc)
        if ffo is None:
            return _res(id_, motivo="FFO no disponible (beneficio neto + D&A)")
        if ffo <= 0:
            return _res(id_, motivo="FFO <= 0")
        px = _f(e.precio)
        hist = [v for v in fv._limpiar((e.multiplos_hist or {}).get("p_ffo")) if v > 0]
        comp = {"propio": px / (ffo / acc) if px else None, "historico": fv.mediana_recortada(hist) if len(hist) >= 3 else None,
                "sector": (fv.BENCHMARK_SECTORIAL.get(e.sector or "") or {}).get("p_ffo", 16.0)}
        val = {k: v for k, v in comp.items() if v is not None and 0 < v <= TOPES_MULTIPLO["p_ffo"]}
        if not val:
            return _res(id_, motivo="multiplo P/FFO no significativo")
        mm = min(val.values()) if minimo else float(np.mean(list(val.values())))
        legs.append(ffo / acc * mm)
        det = {"multiplo": mm, "componentes": comp}
    else:   # ev_ebitda | ev_ebit | ev_revenue
        puente = _puente(e)
        if puente is None:
            return _res(id_, motivo="caja o deuda no disponibles")
        campo, tipo = {"ev_ebitda": ("ebitda_ltm", "ben"), "ev_ebit": ("ebit_ltm", "ben"), "ev_revenue": ("ingresos_ltm", "ing")}[clave]
        met = _f(getattr(e, campo))
        if met is None:
            return _res(id_, motivo="metrica no disponible")
        if met <= 0:
            return _res(id_, motivo="metrica <= 0 (EBITDA/EBIT/ingresos negativos): multiplo no significativo")
        m = multiplo_elegido(clave, e, pares, minimo, propio)
        if not m["valor"]:
            return _res(id_, motivo="multiplo no significativo")
        legs.append((met * m["valor"] + puente) / acc)
        g = _crec_forward(e, tipo)
        if g is not None:
            legs.append((met * (1.0 + g) * m["valor"] + puente) / acc)
        det = {"multiplo": m["valor"], "componentes": m["componentes"]}
    return _res(id_, float(np.mean(legs)), n_legs=len(legs), **det)


# --- DCF ----------------------------------------------------------------------------------------------------------------------
def _trayectoria_ingresos(e: EntradasValoracion, p: ParamsIP, n: int, g: float) -> tuple[list[float], str]:
    """Crecimiento de ingresos t=1..n. Anios con consenso (0y y +1y) = consenso (recortado a [-30 %, 60 %]); los demas CONVERGEN a g con
    forma ``g + (c_k - g) * (1 - ((t-k)/(n-k))**ext_k)`` (ext_k = 1: lineal) [INF: Finbox no publica la extension; ``ext_k`` se calibra].
    Sin consenso: el crecimiento fundamental (CAGR winsorizado + momentum) como primer anio; sin ningun dato, g (nunca 0 silencioso)."""
    cons = [fv._clip(c, CRECIMIENTO_MIN, CRECIMIENTO_MAX) for c in (_f(x) for x in (e.consenso_ing or [])) if c is not None][:2]
    nota = "consenso de analistas"
    if not cons:
        fund = fv.crecimiento_fundamental(e.hist_ingresos, e.crec_forward_ingresos)["valor"]
        if fund is None:
            return [g] * n, "sin consenso ni historia: g terminal"
        cons, nota = [fv._clip(fund, CRECIMIENTO_MIN, CRECIMIENTO_MAX)], "crecimiento fundamental (sin consenso)"
    k = len(cons)
    out = list(cons[:n])
    ult = out[-1]
    for t in range(k + 1, n + 1):
        x = (t - k) / (n - k)
        out.append(g + (ult - g) * (1.0 - x ** p.ext_k))
    return out, nota


def _dcf(id_: str, metodo: str, n: int, e: EntradasValoracion, p: ParamsIP, pares: dict | None, wd: dict, minimo: bool) -> dict:
    """DCF de ``n`` anios. ``metodo``: "ebitda_exit" | "revenue_exit" | "growth_exit". UFCF = EBITDA - impuestos sobre EBIT - capex - dNWC con
    EBITDA, D&A, capex y NWC como % de ingresos (margen EBITDA: LTM, expandido con el consenso de beneficios en los anios con consenso; tope 60 %). Flujos a MITAD de anio; el valor terminal se
    descuenta al FINAL del anio N [FB] (para Gordon es conservador frente al N-0.5 teorico). Equity = EV + caja - deuda; por accion diluida.
    Pesimista: WACC +0.5 pp y g -0.5 pp (exit: tambien multiplo -0.5x)."""
    acc, puente = _f(e.acciones_diluidas), _puente(e)
    if not acc or acc <= 0:
        return _res(id_, motivo="acciones diluidas no disponibles")
    if puente is None:
        return _res(id_, motivo="caja o deuda no disponibles")
    rev0, ebitda0 = _f(e.ingresos_ltm), _f(e.ebitda_ltm)
    if rev0 is None or rev0 <= 0:
        return _res(id_, motivo="ingresos no disponibles")
    if ebitda0 is None:
        return _res(id_, motivo="EBITDA no disponible")
    if ebitda0 <= 0:
        return _res(id_, motivo="EBITDA <= 0: el DCF por margen no es valido")
    capex0, da0 = _f(e.capex_ltm), _f(e.da_ltm)
    if capex0 is None and da0 is None:
        return _res(id_, motivo="capex y D&A no disponibles")
    capex0 = abs(capex0) if capex0 is not None else (da0 or 0.0)
    da0 = da0 if da0 is not None else capex0 * D_A_TERMINAL_SOBRE_CAPEX
    wacc = wd["wacc"] + (PESIMISTA_WACC_PP if minimo else 0.0)
    g = p.g - (PESIMISTA_G_PP if (minimo and metodo == "growth_exit") else 0.0)
    g_tray = p.g - (PESIMISTA_G_PP if minimo else 0.0)
    if wacc - g < DIF_MIN_WACC_G:
        return _res(id_, motivo=f"WACC ({wacc * 100:.1f} %) - g ({g * 100:.1f} %) < {DIF_MIN_WACC_G * 100:g} pp: el DCF no es valido")
    t = wd["tasa"]
    nwc = _f(e.nwc_operativo)
    nwc_pct = fv._clip(nwc / rev0, fv.NWC_RATIO_MIN, fv.NWC_RATIO_MAX) if nwc is not None else 0.0
    m_ebitda = min(ebitda0 / rev0, MARGEN_EBITDA_TOPE)
    capex_pct, da_pct = capex0 / rev0, da0 / rev0
    tray, nota = _trayectoria_ingresos(e, p, n, g_tray)
    # EBITDA: en los anios con consenso de beneficios crece con ese consenso (el margen se expande/contrae); luego el margen se mantiene [INF]
    ben = [fv._clip(c, CRECIMIENTO_MIN, CRECIMIENTO_MAX) for c in (_f(x) for x in (e.consenso_ben or [])) if c is not None][:2]
    rev_prev, vp = rev0, 0.0
    rev, ebitda_prev, m_corr = rev0, ebitda0, m_ebitda
    for i, gt in enumerate(tray, 1):
        rev = rev_prev * (1.0 + gt)
        if i <= len(ben):
            ebitda = min(ebitda_prev * (1.0 + ben[i - 1]), rev * MARGEN_EBITDA_TOPE)
            m_corr = ebitda / rev
        else:
            ebitda = rev * m_corr
        ebitda_prev = ebitda
        ebit = ebitda - rev * da_pct
        ufcf = ebitda - max(ebit, 0.0) * t - rev * capex_pct - nwc_pct * (rev - rev_prev)
        vp += ufcf / (1.0 + wacc) ** (i - 0.5)
        rev_prev = rev
    ebitda_n = ebitda_prev
    det: dict[str, Any] = {"wacc": wacc, "g": g, "nota_crecimiento": nota}
    if metodo == "growth_exit":
        capex_n = rev * capex_pct
        da_n = D_A_TERMINAL_SOBRE_CAPEX * capex_n
        ebit_n = ebitda_n - da_n
        ufcf_n = ebitda_n - max(ebit_n, 0.0) * t - capex_n - nwc_pct * rev * g / (1.0 + g)
        if ufcf_n <= 0:
            return _res(id_, motivo="UFCF terminal <= 0")
        tv = ufcf_n * (1.0 + g) / (wacc - g)
        det["ufcf_terminal"] = ufcf_n
    else:
        clave = "ev_ebitda" if metodo == "ebitda_exit" else "ev_revenue"
        m = multiplo_elegido(clave, e, pares, False)
        if not m["valor"]:
            return _res(id_, motivo="multiplo de salida no significativo")
        mult = m["valor"] - (PESIMISTA_EXIT_X if minimo else 0.0)
        if mult <= 0:
            return _res(id_, motivo="multiplo de salida <= 0")
        met_n = ebitda_n if metodo == "ebitda_exit" else rev
        if met_n <= 0:
            return _res(id_, motivo="metrica terminal <= 0")
        tv = met_n * mult
        det.update(multiplo_salida=mult, componentes_salida=m["componentes"])
    ev = vp + tv / (1.0 + wacc) ** n
    return _res(id_, (ev + puente) / acc, horizonte=n, ev=ev, **det)


# --- DDM y EPV ------------------------------------------------------------------------------------------------------------------
def _dividendo_ajustado(e: EntradasValoracion) -> float | None:
    """D0 con payout acotado al 100 % del EPS cuando hay EPS positivo (un dividendo > beneficios no es sostenible)."""
    d0, eps = _f(e.dividendo_anual), _f(e.eps_ltm)
    if d0 is None or d0 <= 0:
        return None
    return min(d0, eps) if eps is not None and eps > 0 else d0


def _modelo_ddm(id_: str, e: EntradasValoracion, p: ParamsIP, wd: dict, minimo: bool) -> dict:
    d0 = _dividendo_ajustado(e)
    if d0 is None:
        return _res(id_, motivo="sin dividendos regulares")
    ke = wd["ke"] + (PESIMISTA_WACC_PP if minimo else 0.0)
    g = p.g - (PESIMISTA_G_PP if minimo else 0.0)
    if ke - g < DIF_MIN_WACC_G:
        return _res(id_, motivo=f"ke ({ke * 100:.1f} %) - g ({g * 100:.1f} %) < {DIF_MIN_WACC_G * 100:g} pp")
    if id_ == "ip_ddm_stable":
        return _res(id_, d0 * (1.0 + g) / (ke - g), ke=ke, g=g)
    ben = [c for c in (_f(x) for x in (e.consenso_ben or [])) if c is not None]
    g1 = fv._clip(ben[0] if ben else (fv.crecimiento_fundamental(e.hist_eps, e.crec_forward_beneficios)["valor"] or g), 0.0, 0.15)
    vp, d = 0.0, d0
    for t in range(1, 6):                     # 5 anios: el crecimiento del dividendo decae linealmente de g1 a g
        gt = g1 + (g - g1) * (t - 1) / 4.0
        d *= 1.0 + gt
        vp += d / (1.0 + ke) ** t
    vp += d * (1.0 + g) / (ke - g) / (1.0 + ke) ** 5
    return _res(id_, vp, ke=ke, g=g, g1=g1)


def _mediana_hist(hist: list | None, den: list | None = None, n: int = 5) -> float | None:
    h = list(hist or [])[-n:]
    if den is not None:
        d = list(den or [])[-n:]
        k = min(len(h), len(d))
        v = [a / b for a, b in zip(h[-k:], d[-k:]) if a is not None and b and b > 0] if k else []
    else:
        v = [abs(a) for a in h if a is not None]
    return float(np.median(v)) if v else None


def _modelo_epv(e: EntradasValoracion, p: ParamsIP, wd: dict, minimo: bool) -> dict:
    """EPV [FB]: margen EBIT ajustado = mediana de 5 anios, capex mediano, D&A = 95 % del capex, ingresos LTM; beneficio ajustado =
    EBIT(1-t) + D&A - capex; EV = beneficio ajustado / WACC; + caja - deuda, por accion."""
    acc, puente, rev = _f(e.acciones_diluidas), _puente(e), _f(e.ingresos_ltm)
    if not acc or puente is None or rev is None or rev <= 0:
        return _res("ip_epv", motivo="datos insuficientes (ingresos, caja, deuda o acciones)")
    m = _mediana_hist(e.hist_ebit, e.hist_ingresos)
    if m is None and _f(e.ebit_ltm) is not None:
        m = e.ebit_ltm / rev
    cx = _mediana_hist(e.hist_capex)
    if cx is None and _f(e.capex_ltm) is not None:
        cx = abs(e.capex_ltm)
    if m is None or cx is None:
        return _res("ip_epv", motivo="EBIT o capex no disponibles")
    if m <= 0:
        return _res("ip_epv", motivo="margen EBIT <= 0")
    wacc = wd["wacc"] + (PESIMISTA_WACC_PP if minimo else 0.0)
    ben = m * rev * (1.0 - wd["tasa"]) + D_A_TERMINAL_SOBRE_CAPEX * cx - cx
    if ben <= 0:
        return _res("ip_epv", motivo="beneficio ajustado <= 0")
    return _res("ip_epv", (ben / wacc + puente) / acc, wacc=wacc)


# --- Elegibilidad y calculo de todos los modelos ---------------------------------------------------------------------------------
_DCF_IDS = tuple(i for i in IDS_IP if i.startswith("ip_dcf"))
_EV_IDS = ("ip_ev_ebitda", "ip_ev_ebit", "ip_ev_revenue")


def _como_params(p: Any) -> ParamsIP:
    """Acepta ``ParamsIP``, dict o ``fair_value.ParametrosValoracion`` (solo se toman wacc, rf y margen_seguridad)."""
    if p is None:
        return ParamsIP()
    if isinstance(p, ParamsIP):
        return p
    if isinstance(p, dict):
        return ParamsIP(**{k: v for k, v in p.items() if k in ParamsIP.__dataclass_fields__})
    return ParamsIP(wacc=getattr(p, "wacc", None), rf=getattr(p, "rf", None),
                    margen_seguridad=getattr(p, "margen_seguridad", 0.25) or 0.25)


def reglas_elegibilidad(e: EntradasValoracion) -> tuple[dict[str, str], list[str]]:
    """({id: motivo} de los modelos NO elegibles/desactivados por defecto, reglas aplicadas). Bancos/financieras (``es_financiera``,
    sin procesadores de pago): sin DCF ni EV/*; REIT (sector Real Estate): P/FFO y sin P/E GAAP; DDM solo con dividendos regulares;
    P/FFO solo en REIT; EPV desactivado por defecto [IP]."""
    off: dict[str, str] = {}
    reglas: list[str] = []
    fin = fv.es_financiera(e.sector, e.industria, e.ticker)
    reit = (e.sector or "") == "Real Estate"
    if fin:
        for i in _DCF_IDS + _EV_IDS + ("ip_epv",):
            off[i] = "no aplica a bancos/financieras (EBITDA y FCF no son significativos)"
        reglas.append("financiera: sin DCF unlevered ni multiplos EV; quedan P/E, P/B, P/S y DDM")
    if reit:
        off["ip_pe"] = "REIT: el EPS GAAP incluye la depreciacion inmobiliaria; se usa P/FFO"
        reglas.append("REIT: P/FFO (beneficio neto + D&A, aproximacion) y sin P/E")
    else:
        off["ip_p_ffo"] = "P/FFO solo aplica a REITs"
    if _dividendo_ajustado(e) is None:
        for i in ("ip_ddm_multi", "ip_ddm_stable"):
            off[i] = "sin dividendos regulares"
        reglas.append("DDM solo si la empresa paga dividendos regulares")
    off.setdefault("ip_epv", "Earnings Power Value: desactivado por defecto (como InvestingPro)")
    reglas.append("EPV desactivado por defecto")
    return off, reglas


def calcular_modelos_ip(e: EntradasValoracion, p: ParamsIP, pares: dict | None = None, minimo: bool = False,
                        wd: dict | None = None) -> list[dict]:
    """Los 16 modelos (orden de ``MODELOS_IP``). ``minimo`` = escenario Pesimista (rango bajo estilo Finbox). Nunca lanza."""
    wd = wd or calcular_wacc_ip(e, p, pares)
    off, _ = reglas_elegibilidad(e)
    fin = fv.es_financiera(e.sector, e.industria, e.ticker)
    out = []
    for id_, _, _ in MODELOS_IP:
        try:
            if fin and id_ in off and id_ in _DCF_IDS + _EV_IDS + ("ip_epv",):
                r = _res(id_, motivo=off[id_])
            elif id_ == "ip_p_ffo" and (e.sector or "") != "Real Estate":
                r = _res(id_, motivo=off[id_])
            elif id_ == "ip_pe":
                r = _modelo_multiplo(id_, "pe", e, pares, minimo)
            elif id_ == "ip_ev_ebitda":
                r = _modelo_multiplo(id_, "ev_ebitda", e, pares, minimo)
            elif id_ == "ip_ev_ebit":
                r = _modelo_multiplo(id_, "ev_ebit", e, pares, minimo)
            elif id_ == "ip_ev_revenue":
                r = _modelo_multiplo(id_, "ev_revenue", e, pares, minimo)
            elif id_ == "ip_ps":
                r = _modelo_multiplo(id_, "ps", e, pares, minimo)
            elif id_ == "ip_pb":
                r = _modelo_multiplo(id_, "pb", e, pares, minimo)
            elif id_ == "ip_p_ffo":
                r = _modelo_multiplo(id_, "p_ffo", e, pares, minimo)
            elif id_.startswith("ip_dcf"):
                n = 5 if id_.startswith("ip_dcf5") else 10
                metodo = "growth_exit" if "growth" in id_ else ("revenue_exit" if "revenue" in id_ else "ebitda_exit")
                r = _dcf(id_, metodo, n, e, p, pares, wd, minimo)
            elif id_.startswith("ip_ddm"):
                r = _modelo_ddm(id_, e, p, wd, minimo)
            else:
                r = _modelo_epv(e, p, wd, minimo)
        except Exception as ex:  # noqa: BLE001  (un modelo roto no tumba al resto)
            r = _res(id_, motivo=f"error de calculo: {type(ex).__name__}")
        out.append(r)
    return out


# --- Agregacion ----------------------------------------------------------------------------------------------------------------
def es_outlier_precio(fv_i: float, precio: float | None) -> bool:
    """FV > 2.0 x precio o FV < 0.4 x precio ("100 % above / 60 % below") [IP]. Sin precio valido no hay outlier."""
    px = _f(precio)
    return bool(px and px > 0 and (fv_i > OUTLIER_ALTO * px or fv_i < OUTLIER_BAJO * px))


def incertidumbre_ip(n_usados: int, e: EntradasValoracion | None = None, cv: float | None = None) -> str:
    """Nivel base por numero de modelos validos [FB/IP]: > 8 Baja, 5-8 Media, 3-4 Alta, < 3 Muy alta. Se EMPEORA un nivel por cada factor:
    (1) volatilidad del precio: (max-min)/punto medio de 52 semanas > 1.0; (2) margenes inestables: EBITDA/EBIT <= 0 o CV del margen
    EBITDA historico > 0.6. Maximo "Muy alta". (``cv`` entre modelos solo se informa; no entra en el nivel.)"""
    if n_usados > 8:
        i = 0
    elif n_usados >= 5:
        i = 1
    elif n_usados >= 3:
        i = 2
    else:
        i = 3
    if e is not None:
        lo, hi = _f(e.min_52s), _f(e.max_52s)
        if lo is not None and hi is not None and hi + lo > 0 and (hi - lo) / ((hi + lo) / 2.0) > VOL_RANGO_52S:
            i += 1
        rev, eb = _f(e.ingresos_ltm), _f(e.ebitda_ltm)
        m = [a / b for a, b in zip(e.hist_ebitda or [], e.hist_ingresos or []) if a is not None and b and b > 0][-5:]
        inestable = (eb is not None and eb <= 0) or (_f(e.ebit_ltm) is not None and e.ebit_ltm <= 0)
        if len(m) >= 3 and abs(float(np.mean(m))) > 0 and float(np.std(m)) / abs(float(np.mean(m))) > CV_MARGEN_INESTABLE:
            inestable = True
        if inestable:
            i += 1
    return INCERT_NIVELES[min(i, 3)]


def agregar_ip(modelos: list[dict], activos: set[str] | None, precio: float | None, margen_seguridad: float = 0.25,
               e: EntradasValoracion | None = None, reactivar: set[str] | None = None) -> dict:
    """Fair Value = MEDIA ARITMETICA SIMPLE de los modelos activos, aplicables y no outliers [IP]; outlier = FV > 2.0P o < 0.4P (salvo los
    ``reactivar``). Sin pesos por familia, sin IQR, sin filtro de mediana. Upside = FV/P - 1 (en %); spread = min-max de los usados."""
    reactivar = reactivar or set()
    validos = {m["id"]: m["precio"] for m in modelos if (activos is None or m["id"] in activos) and m["aplicable"] and (m["precio"] or 0) > 0}
    outliers = [k for k, v in validos.items() if es_outlier_precio(v, precio) and k not in reactivar]
    usados = {k: v for k, v in validos.items() if k not in outliers}
    base = {"fair_value": None, "upside_pct": None, "margin_of_safety_price": None, "incertidumbre": "Muy alta", "cv": None,
            "n_validos": len(validos), "n_usados": len(usados), "modelos_usados": list(usados), "modelos_outlier": outliers,
            "modelos_no_aplicables": [m["id"] for m in modelos if not m["aplicable"]],
            "modelos_desactivados": [m["id"] for m in modelos if m["aplicable"] and activos is not None and m["id"] not in activos],
            "familias_usadas": sorted({_META[k][2] for k in usados}), "margen_seguridad": margen_seguridad, "precio_actual": _f(precio),
            "motivo": None, "rango": None, "rango_modelos": {"min": None, "max": None, "n": 0}, "metodo": "promedio_simple_investingpro",
            "promedio_simple": None, "mediana": None, "submedias": {}, "pesos_familias": {}, "n_por_familia": {},
            "modelos_outlier_mediana": [], "valla_iqr_k": None}
    if not usados:
        base["motivo"] = "ningun modelo valido: todos desactivados, no aplicables u outliers"
        return base
    v = np.array(list(usados.values()), dtype=float)
    mu = float(v.mean())
    px = _f(precio)
    pf: dict[str, list[float]] = {}
    for k, val in usados.items():
        pf.setdefault(_META[k][2], []).append(val)
    cv = float(v.std(ddof=0) / mu) if mu > 0 else None
    base.update(fair_value=mu, promedio_simple=mu, mediana=float(np.median(v)), cv=cv, rango=(float(v.min()), float(v.max())),
                rango_modelos={"min": float(v.min()), "max": float(v.max()), "n": len(usados)},
                upside_pct=(mu / px - 1.0) * 100.0 if px and px > 0 else None, margin_of_safety_price=mu * (1.0 - margen_seguridad),
                incertidumbre=incertidumbre_ip(len(usados), e, cv), submedias={f: float(np.mean(x)) for f, x in pf.items()},
                n_por_familia={f: len(x) for f, x in pf.items()})
    return base


def _complementarias(agg: dict) -> dict | None:
    if agg["fair_value"] is None:
        return None
    px = agg["precio_actual"]
    up = (lambda x: (x / px - 1.0) * 100.0 if px and px > 0 else None)  # noqa: E731
    return {"mediana": agg["mediana"], "promedio_simple": agg["promedio_simple"], "submedias": agg["submedias"],
            "n_por_grupo": agg["n_por_familia"], "promedio_familias": agg["promedio_simple"], "upside_mediana": up(agg["mediana"]),
            "upside_promedio_simple": up(agg["promedio_simple"]), "upside_promedio_familias": up(agg["promedio_simple"])}


def calcular_escenarios_ip(entradas: Any, ticker: str | None = None, tk_obj: Any = None, params: Any = None,
                           modelos_activos: list[str] | None = None, margen_seguridad: float | None = None,
                           precio_actual: float | None = None, pares: dict | None = None,
                           reactivar_outliers: list[str] | None = None) -> dict:
    """Fair Value estilo InvestingPro en dos escenarios (mismo formato que ``fair_value.calcular_escenarios``).

    ``pares``: dict de ``obtener_pares`` (inyectable). Sin ``pares`` y con ``tk_obj``, se obtienen (cache 24 h local); sin ninguno, solo
    propio + sector de respaldo. ``modelos_activos`` None = defaults del perfil (todos menos EPV y los no elegibles); una lista sobrescribe.
    ``reactivar_outliers``: ids que el usuario reactiva aunque excedan 2.0x/0.4x (siguen marcados ``outlier_precio``)."""
    e = fv._como_entradas(entradas)
    ticker = ticker or e.ticker or ""
    p = _como_params(params)
    if tk_obj is not None and not (e.consenso_ing or e.consenso_ben):
        c = fv.obtener_consenso(ticker, tk_obj)
        e = EntradasValoracion.desde_dict({**e.to_dict(), "consenso_ing": c.get("ing") or [], "consenso_ben": c.get("ben") or []})
    if pares is None:
        if tk_obj is not None and ticker:
            try:
                pares = obtener_pares(ticker, getattr(tk_obj, "info", None) or {})
            except Exception:  # noqa: BLE001
                pares = {}
        else:
            pares = {}
    wd = calcular_wacc_ip(e, p, pares)
    px = precio_actual if precio_actual is not None else e.precio
    mos = margen_seguridad if margen_seguridad is not None else p.margen_seguridad
    off, reglas = reglas_elegibilidad(e)
    defecto = [i for i in IDS_IP if i not in off]
    activos_lista = list(modelos_activos) if modelos_activos is not None else defecto
    activos = set(activos_lista)
    reac = set(reactivar_outliers or [])
    ms = {"medio": calcular_modelos_ip(e, p, pares, False, wd), "pesimista": calcular_modelos_ip(e, p, pares, True, wd)}
    out: dict[str, Any] = {}
    for esc in ("medio", "pesimista"):
        agg = agregar_ip(ms[esc], activos, px, mos, e, reac)
        agg["modelos"] = ms[esc]
        agg["complementarias"] = _complementarias(agg)
        agg["escenario"] = esc
        out[esc] = agg
    out_m = set(out["medio"]["modelos_outlier"]) | set(out["pesimista"]["modelos_outlier"])
    filas = []
    for m, q in zip(ms["medio"], ms["pesimista"]):
        filas.append({"id": m["id"], "nombre": m["nombre"], "familia": m["familia"], "aplicable": bool(m["aplicable"] or q["aplicable"]),
                      "motivo": m["motivo"] or q["motivo"], "aplicable_medio": m["aplicable"], "aplicable_pesimista": q["aplicable"],
                      "motivo_medio": m["motivo"], "motivo_pesimista": q["motivo"], "precio_medio": m["precio"],
                      "precio_pesimista": q["precio"], "topes_medio": [], "topes_pesimista": [], "activo": m["id"] in activos,
                      "activo_por_defecto": m["id"] not in off, "motivo_perfil": off.get(m["id"]),
                      "outlier_precio": m["id"] in out["medio"]["modelos_outlier"],
                      "outlier_precio_pesimista": q["id"] in out["pesimista"]["modelos_outlier"]})
    sup_base = {"wacc": wd["wacc"], "mrp": p.mrp, "beta": wd["beta"], "beta_origen": wd["beta_origen"], "rf": wd["rf"], "ke": wd["ke"],
                "kd": wd["kd"], "kd_origen": wd["kd_origen"], "tasa_impositiva": wd["tasa"], "peso_deuda": wd["peso_deuda"],
                "wacc_origen": wd["wacc_origen"], "margen_seguridad": mos, "ext_k": p.ext_k}
    avisos = []
    if not (pares or {}).get("n_pares"):
        avisos.append("sin pares disponibles: el multiplo elegido usa propio + sector (o la tabla de respaldo)")
    if not (e.consenso_ing or e.consenso_ben):
        avisos.append("sin consenso de analistas: el DCF usa el crecimiento fundamental")
    sup = {"medio": {**sup_base, "escenario": "medio", "g": p.g, "wacc": wd["wacc"]},
           "pesimista": {**sup_base, "escenario": "pesimista", "g": p.g - PESIMISTA_G_PP, "wacc": wd["wacc"] + PESIMISTA_WACC_PP},
           "avisos": avisos + list(e.avisos or []), "nota": AVISO_IP, "modo": e.modo, "anios_historia": e.anios_historia,
           "pares": {"n": (pares or {}).get("n_pares", 0), "simbolos": [x["symbol"] for x in (pares or {}).get("pares", [])],
                     "fuente": (pares or {}).get("fuente"), "mult_pares": (pares or {}).get("mult_pares"),
                     "mult_sector": (pares or {}).get("mult_sector")},
           "outliers": sorted(out_m)}
    out["modelos"] = filas
    out["supuestos"] = sup
    out["perfil"] = {"id": "investingpro", "nombre": "InvestingPro / Finbox",
                     "descripcion": "Metodo InvestingPro/Finbox: media simple de multiplos (propio-pares-sector), DCF con multiplo de salida y DDM.",
                     "modelos_por_defecto": defecto, "desactivados_por_defecto": dict(off), "reglas_aplicadas": reglas}
    out["rango_modelos"] = out["medio"]["rango_modelos"]
    out["piso_pesimista"] = out["pesimista"]["fair_value"]
    out["escenarios"] = ("medio", "pesimista")
    out["aviso"] = AVISO_IP
    return out


# --- Serie historica del Fair Value IP (linea azul escalonada sobre las velas) ------------------------------------------------------
def serie_fair_value_ip_historica(entradas: Any, df: pd.DataFrame, ticker: str | None = None, pares: dict | None = None,
                                  modelos_activos: list[str] | None = None, modo: str | None = None, anios: int | None = None,
                                  usar_cache: bool = True, params: Any = None, paso_dias: int = fv.PASO_SERIE_DIAS) -> dict:
    """Fair Value IP (escenario Medio) en cada cierre trimestral PUBLICADO (cierre + 45 dias), ESCALONADO: el valor se mantiene entre
    reportes, como en InvestingPro. Cada punto aplica el metodo IP con los fundamentales TTM de EDGAR disponibles ese dia y el precio de
    ese dia (el multiplo propio sale de ese dia); sin look-ahead en los fundamentales (``fair_value._entradas_en``: solo filas y precios
    publicados hasta la fecha). NO point-in-time (se usan los VIGENTES y se declara en ``notas``): medianas de pares y sector, WACC (Rf,
    MRP, beta, pesos de deuda de pares) y el perfil de modelos activos. El consenso de analistas NO se usa en fechas pasadas (seria
    look-ahead): el DCF extrapola la tendencia historica disponible ese dia (crecimiento fundamental) y los multiplos no tienen leg forward.
    El ULTIMO punto es el Fair Value IP actual (ancla, marcado en ``ancla`` y ``marcas``).

    Devuelve ``{"ticker", "fechas" (cuadricula semanal ISO), "valor_justo", "n_modelos", "marcas" (True = ancla), "precio", "puntos"
    ([{fecha_cierre, fecha_publicacion, valor_justo, n_modelos}] uno por reporte), "ancla" ({fecha, valor_justo}), "notas",
    "desde_cache", "tiempo_s", "modo", "anios"}``. Cache de disco 24 h (solo local)."""
    t0 = time.time()
    e = fv._como_entradas(entradas)
    ticker = (ticker or e.ticker or "").upper()
    p = _como_params(params)
    modo, anios = fv._resolver_modo(modo or e.modo, anios or (None if modo else e.anios_historia))
    base = {"ticker": ticker, "fechas": [], "valor_justo": [], "n_modelos": [], "marcas": [], "precio": [], "puntos": [], "ancla": None,
            "notas": [], "desde_cache": False, "tiempo_s": 0.0, "modo": modo, "anios": anios, "metodo": "investingpro"}
    notas = base["notas"]
    if df is None or len(df) == 0 or "Close" not in df.columns:
        notas.append("sin precios: no se puede construir la serie")
        return base
    if pares is None:
        previo = cache_local.obtener("pares_ip:" + ticker, fv.VERSION_CODIGO + VERSION_IP) if ticker else None
        pares = previo if isinstance(previo, dict) else {}
    off, _ = reglas_elegibilidad(e)
    activos = set(modelos_activos) if modelos_activos is not None else {i for i in IDS_IP if i not in off}
    cachear = bool(usar_cache and modo == "local" and cache_local.habilitado() and ticker)
    clave = ("serie_ip:%s:%s:%s:%s" % (ticker, anios, fv._ultima_fecha(df), fv._hash_estable(
        asdict(p), sorted(activos), paso_dias, e.fecha_ltm, e.precio, pares.get("mult_pares"), pares.get("mult_sector"))))
    if cachear:
        previo = cache_local.obtener(clave, fv.VERSION_CODIGO + VERSION_IP)
        if isinstance(previo, dict) and previo.get("fechas"):
            previo["desde_cache"], previo["tiempo_s"] = True, round(time.time() - t0, 4)
            return previo
    idx = pd.DatetimeIndex(df.index)
    idx = idx.tz_localize(None) if idx.tz is not None else idx
    px_raw = fv._precio_sin_ajuste_dividendos(df)
    px_raw.index = idx
    div = None
    if "Dividends" in df.columns:
        div = df["Dividends"].fillna(0.0).astype(float).copy()
        div.index = idx
        div = div[div > 0]
    ultima = idx[-1]
    inicio = ultima - pd.DateOffset(years=anios)
    rows = [r for r in (e.serie_ttm or []) if r.get("fecha")]
    fechas_rows = np.array([np.datetime64(pd.Timestamp(r["fecha"])) for r in rows])
    notas.append("NO point-in-time (valores vigentes): medianas de pares y sector, WACC (Rf, MRP, beta, pesos de deuda de pares) y perfil "
                 "de modelos activos.")
    notas.append("Sin consenso en fechas pasadas (seria look-ahead): el DCF extrapola la tendencia historica disponible ese dia; los "
                 "multiplos usan solo la metrica LTM (sin leg forward).")
    notas.append("Serie escalonada: el valor se mantiene entre reportes (cierre + 45 dias). El ultimo punto es el Fair Value IP actual (ancla).")
    if not (pares.get("mult_pares") or pares.get("mult_sector")):
        notas.append("sin pares/sector de yfinance: se usa la tabla sectorial de respaldo para el multiplo de sector")
    puntos: list[dict] = []
    k_max = min(anios, 10)
    for i, r in enumerate(rows):
        t = pd.Timestamp(r["fecha"]) + pd.Timedelta(days=fv.REZAGO_PUBLICACION_DIAS)
        if t < inicio - pd.Timedelta(days=100) or t > ultima - pd.Timedelta(days=fv.ANCLA_SEPARACION_DIAS):
            continue
        ent = fv._entradas_en(e, rows, fechas_rows, i, t, px_raw, div, k_max)
        if ent is None:
            continue
        ent.ticker = ticker
        wd = calcular_wacc_ip(ent, p, pares)
        ms = calcular_modelos_ip(ent, p, pares, False, wd)
        agg = agregar_ip(ms, activos, ent.precio, p.margen_seguridad, None)
        if agg["fair_value"] is None:
            continue
        puntos.append({"fecha_cierre": r["fecha"], "fecha_publicacion": str(t.date()), "valor_justo": float(agg["fair_value"]),
                       "n_modelos": agg["n_usados"]})
    r_act = calcular_escenarios_ip(e, ticker, None, p, sorted(activos), None, None, pares)
    v_act, n_act = r_act["medio"]["fair_value"], r_act["medio"]["n_usados"]
    if v_act is None and not puntos:
        notas.append("sin Fair Value calculable (datos insuficientes)")
        base["tiempo_s"] = round(time.time() - t0, 4)
        return base
    # Cuadricula semanal escalonada: valor = ultimo reporte publicado <= fecha (nada antes del primer reporte)
    pub = [pd.Timestamp(x["fecha_publicacion"]) for x in puntos]
    ini = max(pub[0], inicio) if pub else ultima
    grilla = pd.date_range(ini, ultima, freq="%dD" % max(1, int(paso_dias)))
    if len(grilla) == 0 or grilla[-1] != ultima:
        grilla = grilla.append(pd.DatetimeIndex([ultima]))
    vals, ns = [], []
    for d in grilla:
        k = max((j for j, t_ in enumerate(pub) if t_ <= d), default=None)
        if k is None:
            vals.append(None)
            ns.append(None)
        else:
            vals.append(round(puntos[k]["valor_justo"], 4))
            ns.append(puntos[k]["n_modelos"])
    marcas = [False] * len(grilla)
    if v_act is not None:
        vals[-1], ns[-1], marcas[-1] = round(float(v_act), 4), n_act, True
        base["ancla"] = {"fecha": str(ultima.date()), "valor_justo": float(v_act), "precio": _f(e.precio), "n_modelos": n_act}
    ok = [j for j, v in enumerate(vals) if v is not None]
    base.update(fechas=[str(grilla[j].date()) for j in ok], valor_justo=[vals[j] for j in ok], n_modelos=[ns[j] for j in ok],
                marcas=[marcas[j] for j in ok], puntos=puntos)
    base["precio"] = [(round(v, 4) if v is not None else None) for v in (fv._px_asof(px_raw, grilla[j]) for j in ok)]
    base["tiempo_s"] = round(time.time() - t0, 4)
    if cachear:
        cache_local.guardar(clave, base, "serie_vj", ticker, version=fv.VERSION_CODIGO + VERSION_IP)
    if modo == "nube":
        import gc
        gc.collect()
    return base
