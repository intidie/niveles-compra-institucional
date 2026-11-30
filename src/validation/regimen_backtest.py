"""Modelo confluente filtrado por regimen (Weinstein + Mansfield): validacion IS / OOS / walk-forward.

Que se prueba (pre-registro en docs/METODOLOGIA.md, seccion 9.1; las reglas NO se optimizan)
------------------------------------------------------------------------------------------
Las ordenes limite GTC en el rango primario de confluencia (``backtest_ranges.backtest_ticker``, sin modificar, con
``params_zonas()`` vigentes) se etiquetan con el regimen de Stan Weinstein PIT en la fecha de colocacion
(``src.levels.regimen.etapa_en``: ultima semana cerrada antes de la fecha) y con ``entrada_permitida`` para tres politicas
(``sin_filtro``, ``evitar_declive``, ``weinstein``). Opcionalmente (H3) se etiquetan con el valor justo Medio
reconstruido (solo ``puntos_trimestrales`` publicados; el ancla final no se usa).

* H1: weinstein mejor que etapa 4 (H1a) y que sin filtro (H1b) en ret60/120/252 y MAE60.
* H2: evitar_declive reduce MAE60 y la cola (ret252 < -20 %) sin destruir el fill rate (no inferioridad -5 pp).
* H3 (secundaria, no plenamente PIT): dentro de weinstein, bajo el valor justo mejor que sobre el valor justo.
* H4: (a) valor del regimen = linea base (compra al cierre) en fechas weinstein frente a todas;
      (b) valor del nivel = ITT de la orden limite menos la linea base, dentro de weinstein.

Inferencia: bootstrap por bloques ticker-anio de las diferencias (IC95 percentil), p unilateral por permutacion con
desplazamiento circular de las etiquetas de regimen dentro de cada ticker (robustez: desplazamiento comun a todos los
tickers), inversion de signo por bloques para diferencias pareadas, g de Hedges / h de Cohen y Holm por familia.

Ejecutar:  python -m src.validation.regimen_backtest [--tickers T1 T2 ...] [--sin-vj] [--procesos N] [--refrescar]
Salida:    src/validation/resultados_regimen.json (liviano, para la UI). Caches en src/validation/_cache/regimen (ignorado).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pickle
import sys
import time
import warnings
from datetime import datetime

import numpy as np
import pandas as pd

from src.levels import volume_liquidity as vl
from src.validation import backtest_ranges as br

AQUI = os.path.dirname(os.path.abspath(__file__))
CACHE_REG = os.path.join(br.CACHE_DIR, "regimen")
RUTA_JSON = os.path.join(AQUI, "resultados_regimen.json")
RUTA_VBT = os.path.join(CACHE_REG, "cross_check_vectorbt.json")

# --- Parametros pre-registrados (docs/METODOLOGIA.md 9.1); cambiar => documentar en 9.8 --------------------------------
VERSION_PARAMS = "regimen-v1 (pre-registro 2026-11-29)"
UNIVERSO = ["AAPL", "ADBE", "AMD", "AMZN", "BAC", "CAT", "COST", "CRM", "CSCO", "CVX", "DIS", "GOOGL", "HD", "INTC",
            "JNJ", "JPM", "KO", "META", "MRK", "MSFT", "NFLX", "NVDA", "ORCL", "OXY", "PEP", "PFE", "PG", "TSLA",
            "UNH", "V", "WMT", "XOM"]
CORTE_IS = pd.Timestamp("2021-12-31")          # IS: colocacion <= corte; OOS: colocacion > corte (desde 2022-01-01)
POLITICAS = ("sin_filtro", "evitar_declive", "weinstein")
HORIZ = (60, 120, 252)
UMBRAL_PERDIDA = -0.20
N_BOOT = 2000
N_PERM = 2000
SEMILLA = 20261129
ALFA = 0.05
MARGEN_FILL = 0.05                             # no inferioridad del fill rate (H2): lim. inf. IC95 > -5 pp
MIN_FILLS, MIN_FECHAS, MIN_BLOQUES = 20, 30, 8
VJ_MAX_DIAS = 200                              # H3: punto trimestral publicado como maximo 200 dias antes

# Variables: columna -> nivel ("fill": ordenes validas llenadas; "orden": ordenes validas; "fecha": todas las fechas)
NIVEL_VAR = {**{f"ret{h}": "fill" for h in (20, 60, 120, 252)}, "mae60": "fill", "mae252": "fill",
             "perdida20": "fill", "mae60_20": "fill", "bounce": "fill",
             **{f"exc{h}": "fill" for h in HORIZ}, "llenada": "orden",
             **{f"itt{h}": "orden" for h in HORIZ}, **{f"itt_exc{h}": "orden" for h in HORIZ},
             **{f"base_ret{h}": "fecha" for h in HORIZ}}

# Contrastes pre-registrados: (id, hipotesis, familia, variable, grupo_a, grupo_b | None (una muestra), alternativa)
CONTRASTES = (
    [(f"H1a_{v}", "H1a", "primaria", v, "pol:weinstein", "etapa:4", "mayor") for v in ("ret60", "ret120", "ret252", "mae60")]
    + [(f"H1b_{v}", "H1b", "primaria", v, "pol:weinstein", "pol:sin_filtro", "mayor")
       for v in ("ret60", "ret120", "ret252", "mae60")]
    + [("H2_mae60", "H2", "primaria", "mae60", "pol:evitar_declive", "pol:sin_filtro", "mayor"),
       ("H2_perdida20", "H2", "primaria", "perdida20", "pol:evitar_declive", "pol:sin_filtro", "menor")]
    + [(f"H4a_base{h}", "H4a", "primaria", f"base_ret{h}", "pol:weinstein", "pol:sin_filtro", "mayor") for h in HORIZ]
    + [(f"H4b_itt{h}", "H4b", "primaria", f"itt_exc{h}", "pol:weinstein", None, "mayor") for h in HORIZ]
    + [(f"H3_ret{h}", "H3", "secundaria", f"ret{h}", "pol:weinstein&vj:bajo", "pol:weinstein&vj:sobre", "mayor")
       for h in HORIZ]
)
# Chequeo de no inferioridad (H2): diferencia de fill rate evitar_declive - sin_filtro, IC95 inferior > -MARGEN_FILL
CHEQUEO_FILL = ("H2_fill", "llenada", "pol:evitar_declive", "pol:sin_filtro")

GRUPOS_TABLA = (["pol:" + p for p in POLITICAS] + [f"etapa:{k}" for k in (1, 2, 3, 4)] + ["etapa:nd"]
                + ["pol:weinstein&vj:bajo", "pol:weinstein&vj:sobre"])


# =====================================================================================================================
# Datos y caches
# =====================================================================================================================
def _ruta(nombre: str) -> str:
    os.makedirs(CACHE_REG, exist_ok=True)
    return os.path.join(CACHE_REG, nombre)


def _nombre_seguro(tk: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in tk)


def cargar_precios(tk: str, refrescar: bool = False, intentos: int = 3) -> pd.DataFrame:
    """Historial diario completo (``max``) de yfinance, ajustado, CONGELADO en cache (sin caducidad: las anclas cacheadas
    por posicion i0 dependen de esta serie exacta). Conserva Dividends / Stock Splits (los usa el valor justo, H3)."""
    ruta = _ruta(f"px_{_nombre_seguro(tk)}.pkl")
    if os.path.exists(ruta) and not refrescar:
        return pd.read_pickle(ruta)
    from src.data.market_data import descargar_historial
    df, err = pd.DataFrame(), None
    for k in range(intentos):
        try:
            _, df = descargar_historial(tk, "max")
            if not df.empty:
                break
        except Exception as e:  # noqa: BLE001
            err = e
        time.sleep(3 * (k + 1))
    if df.empty:
        raise RuntimeError(f"sin datos de mercado para {tk}: {err}")
    df = df.copy()
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_localize(None)
    df = df.sort_index()
    df.to_pickle(ruta)
    return df


def _clave_df(d: pd.DataFrame) -> tuple:
    return (len(d), str(d.index[0].date()), str(d.index[-1].date()), round(float(d["Close"].iloc[-1]), 6))


def _cargar_anclas(tk: str, d: pd.DataFrame) -> dict:
    ruta = _ruta(f"anclas_{_nombre_seguro(tk)}.pkl")
    if os.path.exists(ruta):
        try:
            with open(ruta, "rb") as f:
                obj = pickle.load(f)
            if obj.get("clave") == _clave_df(d):
                return obj["anclas"]
        except Exception:  # noqa: BLE001
            pass
    return {}


def _guardar_anclas(tk: str, d: pd.DataFrame, cache: dict) -> None:
    with open(_ruta(f"anclas_{_nombre_seguro(tk)}.pkl"), "wb") as f:
        pickle.dump({"clave": _clave_df(d), "anclas": cache}, f)


def agregar_itt(o: pd.DataFrame, d: pd.DataFrame) -> pd.DataFrame:
    """Columnas derivadas por orden.

    * ``itt{h}`` (intencion de operar, H4b): desde la colocacion t (barra i0) hasta i0 + h. Si la orden se lleno en
      k <= i0 + h vale Close[i0 + h] / entrada - 1; si no, 0 (efectivo). NaN si i0 + h no existe.
    * ``itt_exc{h}`` = ``itt{h}`` - ``base_ret{h}`` (misma fecha final: comparacion pareada con comprar al cierre de t).
    * ``exc{h}`` = ``ret{h}`` - ``base_ret{h}`` (condicional al llenado; ventanas distintas, como en la seccion 2.3).
    * ``perdida20`` = ret252 < -20 %; ``mae60_20`` = MAE60 < -20 % (NaN si no hay dato)."""
    o = o.copy()
    if o.empty:
        return o
    C = d["Close"].to_numpy(dtype=float)
    n = len(C)
    pos = d.index.get_indexer(pd.DatetimeIndex(o["fecha"]))
    llen = o["llenada"].fillna(False).astype(bool).to_numpy() if "llenada" in o else np.zeros(len(o), bool)
    kf = pd.to_numeric(o["idx_fill"], errors="coerce").to_numpy() if "idx_fill" in o else np.full(len(o), np.nan)
    ent = pd.to_numeric(o["entrada"], errors="coerce").to_numpy() if "entrada" in o else np.full(len(o), np.nan)
    for h in HORIZ:
        e = pos + h
        ok = (pos >= 0) & (e <= n - 1)
        ce = np.where(ok, C[np.clip(e, 0, n - 1)], np.nan)
        lleno_a_tiempo = llen & np.isfinite(kf) & (kf <= e)
        itt = np.where(lleno_a_tiempo, ce / ent - 1.0, 0.0)
        itt = np.where(ok, itt, np.nan)
        o[f"itt{h}"] = itt
        base = pd.to_numeric(o.get(f"base_ret{h}"), errors="coerce") if f"base_ret{h}" in o else np.nan
        o[f"itt_exc{h}"] = itt - base
        if f"ret{h}" in o:
            o[f"exc{h}"] = pd.to_numeric(o[f"ret{h}"], errors="coerce") - base
    if "ret252" in o:
        r = pd.to_numeric(o["ret252"], errors="coerce")
        o["perdida20"] = np.where(r.notna(), (r < UMBRAL_PERDIDA).astype(float), np.nan)
    if "mae60" in o:
        m = pd.to_numeric(o["mae60"], errors="coerce")
        o["mae60_20"] = np.where(m.notna(), (m < UMBRAL_PERDIDA).astype(float), np.nan)
    return o


def ordenes_ticker(tk: str, df: pd.DataFrame | None = None, params: br.ParamsZonas | None = None,
                   usar_cache: bool = True) -> pd.DataFrame:
    """Ordenes walk-forward del ticker con ``backtest_ranges.backtest_ticker`` (motor sin modificar) + columnas ITT.
    Las anclas (lo costoso: perfil de volumen y OB) se cachean por posicion i0 junto con la huella de la serie."""
    df_raw = cargar_precios(tk) if df is None else df
    d = vl._normalizar(df_raw)
    cache = _cargar_anclas(tk, d) if usar_cache else {}
    n0 = len(cache)
    o = br.backtest_ticker(tk, df=d, verbose=False, params=params or br.params_zonas(), anclas_cache=cache)
    if usar_cache and len(cache) != n0:
        _guardar_anclas(tk, d, cache)
    return agregar_itt(o, d)


# =====================================================================================================================
# Etiquetado PIT: regimen y valor justo
# =====================================================================================================================
def _modulo_regimen():
    from src.levels import regimen  # noqa: WPS433 (import diferido: lo escribe otro modulo)
    return regimen


def _campo(e, clave: str):
    """Lee ``clave`` de lo que devuelva ``etapa_en`` (dict, Series, objeto con atributos o un escalar = etapa)."""
    if e is None:
        return None
    if isinstance(e, dict):
        return e.get(clave)
    if isinstance(e, pd.Series):
        return e.get(clave)
    if isinstance(e, pd.DataFrame):
        return e[clave].iloc[-1] if clave in e and len(e) else None
    if np.isscalar(e):
        return e if clave == "etapa" else None
    return getattr(e, clave, None)


def _fecha_semana(e):
    for c in ("semana", "fecha_semana", "fecha"):
        v = _campo(e, c)
        if v is not None:
            return v
    return e.name if isinstance(e, pd.Series) else None


def _num(x):
    try:
        x = float(x)
        return x if math.isfinite(x) else np.nan
    except (TypeError, ValueError):
        return np.nan


def etiquetar_regimen(o: pd.DataFrame, etapas: pd.DataFrame, reg=None) -> pd.DataFrame:
    """Anade a cada orden la etapa PIT en su fecha de colocacion (``reg.etapa_en(etapas, fecha)``), el RS de Mansfield,
    y ``perm_<politica>`` = ``reg.entrada_permitida(etapa, rs, politica)``. Sin etapa (historia insuficiente) se pasa
    ``etapa=None`` y decide la politica (en ``regimen.py``: weinstein -> False, evitar_declive -> True)."""
    reg = reg or _modulo_regimen()
    o = o.copy()
    cols = {k: [] for k in ("etapa", "etapa_nombre", "rs_mansfield", "confianza", "semanas_en_etapa", "semana_regimen")}
    perms = {p: [] for p in POLITICAS}
    for f in pd.DatetimeIndex(o["fecha"]):
        e = reg.etapa_en(etapas, f)
        et = _num(_campo(e, "etapa"))
        rs = _num(_campo(e, "rs_mansfield"))
        cols["etapa"].append(et)
        cols["etapa_nombre"].append(_campo(e, "etapa_nombre"))
        cols["rs_mansfield"].append(rs)
        cols["confianza"].append(_num(_campo(e, "confianza")) if not isinstance(_campo(e, "confianza"), str)
                                 else _campo(e, "confianza"))
        cols["semanas_en_etapa"].append(_num(_campo(e, "semanas_en_etapa")))
        sem = _fecha_semana(e)
        cols["semana_regimen"].append(pd.Timestamp(sem) if sem is not None else pd.NaT)
        for p in POLITICAS:   # la politica decide tambien con etapa nula (contrato de regimen.entrada_permitida)
            perms[p].append(bool(reg.entrada_permitida(None if np.isnan(et) else int(et),
                                                       None if np.isnan(rs) else rs, politica=p)))
    for k, v in cols.items():
        o[k] = v
    for p in POLITICAS:
        o[f"perm_{p}"] = perms[p]
    return o


def puntos_valor_justo(tk: str, df_raw: pd.DataFrame, usar_cache: bool = True) -> dict:
    """Puntos trimestrales PIT del valor justo Medio (``fair_value.serie_valor_justo_historica``) y el precio sin ajuste
    por dividendos (misma base que el valor justo). El ancla final (valor justo actual) NO se devuelve ni se usa.
    Cache JSON en ``_cache/regimen/vj_<tk>.json``. Requiere red (EDGAR + yfinance) la primera vez."""
    ruta = _ruta(f"vj_{_nombre_seguro(tk)}.json")
    if usar_cache and os.path.exists(ruta):
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    from src.levels import fair_value as fv
    try:
        import yfinance as yf
        info = fv.obtener_info_mercado(tk, fetch=lambda t: yf.Ticker(t).info)
    except Exception:  # noqa: BLE001
        info = {}
    e = fv.extraer_entradas(tk, None, df_raw, info, modo="local")
    serie = fv.serie_valor_justo_historica(e, df_raw, modo="local", anios=12, usar_cache=False)
    out = {"ticker": tk, "puntos": [{"fecha_publicacion": p["fecha_publicacion"], "valor_justo": p["valor_justo"]}
                                    for p in serie.get("puntos_trimestrales", [])],
           "notas": [n for n in serie.get("notas", []) if isinstance(n, str)][:6],
           "calculado": datetime.now().isoformat(timespec="seconds")}
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    return out


def precio_sin_dividendos(df_raw: pd.DataFrame) -> pd.Series:
    from src.levels import fair_value as fv
    s = fv._precio_sin_ajuste_dividendos(df_raw)
    s.index = pd.DatetimeIndex(s.index).tz_localize(None) if getattr(s.index, "tz", None) is not None else s.index
    return s


def etiquetar_valor_justo(o: pd.DataFrame, puntos: list[dict], px_raw: pd.Series,
                          max_dias: int = VJ_MAX_DIAS) -> pd.DataFrame:
    """``vj_medio`` = ultimo punto trimestral PUBLICADO en o antes de la fecha de colocacion (y como mucho ``max_dias``
    antes); ``px_vj`` = precio sin ajuste por dividendos ese dia / valor justo; ``bajo_vj`` = px_vj < 1 (NaN sin dato)."""
    o = o.copy()
    pts = sorted(((pd.Timestamp(p["fecha_publicacion"]), float(p["valor_justo"])) for p in puntos or []
                  if p.get("valor_justo") is not None), key=lambda x: x[0])
    fechas_p = np.array([p[0] for p in pts], dtype="datetime64[ns]")
    vj, ratio = [], []
    for f in pd.DatetimeIndex(o["fecha"]):
        k = int(np.searchsorted(fechas_p, np.datetime64(f), side="right")) - 1 if len(pts) else -1
        if k < 0 or (f - pts[k][0]).days > max_dias or pts[k][1] <= 0:
            vj.append(np.nan)
            ratio.append(np.nan)
            continue
        px = px_raw.asof(f) if len(px_raw) else np.nan
        vj.append(pts[k][1])
        ratio.append(float(px) / pts[k][1] if px is not None and np.isfinite(px) else np.nan)
    o["vj_medio"] = vj
    o["px_vj"] = ratio
    r = pd.Series(ratio, index=o.index, dtype=float)
    o["bajo_vj"] = np.where(r.notna(), (r < 1.0).astype(float), np.nan)
    return o


# =====================================================================================================================
# Preparacion, grupos y metricas
# =====================================================================================================================
def particion(fecha) -> str:
    return "IS" if pd.Timestamp(fecha) <= CORTE_IS else "OOS"


def preparar(o: pd.DataFrame) -> pd.DataFrame:
    """Anade ``valida`` (con rango y vida completa), ``particion``, ``anio`` y ``bloque`` (ticker-anio)."""
    o = o.copy()
    o["fecha"] = pd.to_datetime(o["fecha"])
    sin_rango = o["sin_rango"].fillna(False).astype(bool) if "sin_rango" in o else pd.Series(False, index=o.index)
    vc = o["ventana_completa"].fillna(False).astype(bool) if "ventana_completa" in o else pd.Series(False, index=o.index)
    o["valida"] = (~sin_rango) & vc
    o["llenada"] = o["llenada"].astype("boolean").fillna(False).astype(bool) if "llenada" in o else False
    o["particion"] = [particion(f) for f in o["fecha"]]
    o["anio"] = o["fecha"].dt.year
    o["bloque"] = o["ticker"].astype(str) + "-" + o["anio"].astype(str)
    if "bounce" in o:
        b = o["bounce"]
        o["bounce"] = np.where(b.isna(), np.nan, b.astype("boolean").fillna(False).astype(float))
    if "etapa" not in o:
        o["etapa"] = np.nan
    if "bajo_vj" not in o:
        o["bajo_vj"] = np.nan
    for p in POLITICAS:
        if f"perm_{p}" not in o:
            o[f"perm_{p}"] = p == "sin_filtro"
    return o.sort_values(["ticker", "fecha"]).reset_index(drop=True)


def mascara(o: pd.DataFrame, grupo: str) -> np.ndarray:
    """Mascara de etiquetas (lado del regimen / valoracion) para ``grupo``: "pol:<politica>", "etapa:<1-4|nd>",
    "vj:bajo" / "vj:sobre", "todo", o combinaciones con "&"."""
    m = np.ones(len(o), dtype=bool)
    for parte in grupo.split("&"):
        tipo, _, val = parte.partition(":")
        if tipo == "todo":
            continue
        if tipo == "pol":
            m &= o[f"perm_{val}"].fillna(False).astype(bool).to_numpy()
        elif tipo == "etapa":
            et = pd.to_numeric(o["etapa"], errors="coerce").to_numpy(dtype=float)
            m &= np.isnan(et) if val == "nd" else (et == float(val))
        elif tipo == "vj":
            b = pd.to_numeric(o["bajo_vj"], errors="coerce").to_numpy(dtype=float)
            m &= (b == 1.0) if val == "bajo" else (b == 0.0)
        else:
            raise ValueError(f"grupo desconocido: {grupo}")
    return m


def elegibles(o: pd.DataFrame, var: str) -> np.ndarray:
    """Filas donde la variable de resultado existe segun su nivel (fill / orden / fecha)."""
    nivel = NIVEL_VAR[var]
    y = pd.to_numeric(o[var], errors="coerce").to_numpy(dtype=float) if var in o else np.full(len(o), np.nan)
    if var == "llenada":
        y = o["llenada"].astype(float).to_numpy()
    m = np.isfinite(y)
    if nivel in ("fill", "orden"):
        m &= o["valida"].to_numpy(dtype=bool)
    if nivel == "fill":
        m &= o["llenada"].to_numpy(dtype=bool)
    return m


def valores(o: pd.DataFrame, var: str) -> np.ndarray:
    if var == "llenada":
        return o["llenada"].astype(float).to_numpy()
    return pd.to_numeric(o[var], errors="coerce").to_numpy(dtype=float) if var in o else np.full(len(o), np.nan)


def _media(s):
    s = pd.Series(s, dtype=float).dropna()
    return float(s.mean()) if len(s) else None


def _mediana(s):
    s = pd.Series(s, dtype=float).dropna()
    return float(s.median()) if len(s) else None


def metricas_grupo(o: pd.DataFrame) -> dict:
    """Metricas descriptivas de un subconjunto de filas (ya filtrado por grupo)."""
    v = o[o["valida"]]
    f = v[v["llenada"]]
    r = {"n_fechas": int(len(o)), "n_ordenes": int(len(v)), "n_fills": int(len(f)),
         "n_tickers": int(o["ticker"].nunique()) if len(o) else 0,
         "fill_rate": float(len(f) / len(v)) if len(v) else None,
         "bounce": _media(f["bounce"]) if "bounce" in f else None,
         "dias_fill": _media(f["dias_hasta_fill"]) if "dias_hasta_fill" in f else None}
    for h in HORIZ:
        s = f[f"ret{h}"] if f"ret{h}" in f else pd.Series(dtype=float)
        r[f"ret{h}_n"] = int(pd.Series(s, dtype=float).notna().sum())
        r[f"ret{h}_media"], r[f"ret{h}_mediana"] = _media(s), _mediana(s)
        r[f"exc{h}_media"] = _media(f[f"exc{h}"]) if f"exc{h}" in f else None
        r[f"base{h}_media"] = _media(o[f"base_ret{h}"]) if f"base_ret{h}" in o else None
        r[f"base{h}_mediana"] = _mediana(o[f"base_ret{h}"]) if f"base_ret{h}" in o else None
        r[f"itt{h}_media"] = _media(v[f"itt{h}"]) if f"itt{h}" in v else None
        r[f"itt_exc{h}_media"] = _media(v[f"itt_exc{h}"]) if f"itt_exc{h}" in v else None
    for h in (60, 252):
        s = f[f"mae{h}"] if f"mae{h}" in f else pd.Series(dtype=float)
        r[f"mae{h}_media"], r[f"mae{h}_mediana"] = _media(s), _mediana(s)
    r["pct_perdida20"] = _media(f["perdida20"]) if "perdida20" in f else None
    r["pct_mae60_20"] = _media(f["mae60_20"]) if "mae60_20" in f else None
    return r


def tabla_metricas(o: pd.DataFrame, grupos=GRUPOS_TABLA) -> dict:
    """{particion: {grupo: metricas}} con particiones IS, OOS y TOTAL."""
    out = {}
    for part in ("IS", "OOS", "TOTAL"):
        sub = o if part == "TOTAL" else o[o["particion"] == part]
        out[part] = {g: metricas_grupo(sub[mascara(sub, g)]) for g in grupos}
    return out


# =====================================================================================================================
# Estadistica: bootstrap por bloques, permutacion por desplazamiento circular, signo por bloques, Holm, efecto
# =====================================================================================================================
def _sumas_bloque(codes: np.ndarray, nb: int, y: np.ndarray, m: np.ndarray):
    w = m.astype(float)
    return np.bincount(codes, weights=np.where(m, y, 0.0), minlength=nb), np.bincount(codes, weights=w, minlength=nb)


def bootstrap_diferencia(y: np.ndarray, a: np.ndarray, b: np.ndarray | None, bloques, n_boot: int = N_BOOT,
                         semilla: int = SEMILLA, nivel: float = 0.95) -> dict:
    """Bootstrap de bloques (remuestreo con reemplazo de bloques enteros) de mean(y|a) - mean(y|b) (o mean(y|a) si
    ``b`` es None). ``a``/``b`` deben venir ya intersecadas con la elegibilidad de ``y``. Devuelve dif observada, IC
    percentil, error estandar y n de bloques con datos."""
    y = np.asarray(y, dtype=float)
    a = np.asarray(a, dtype=bool) & np.isfinite(y)
    b = None if b is None else (np.asarray(b, dtype=bool) & np.isfinite(y))
    codes, uniq = pd.factorize(pd.Series(bloques).astype(str))
    nb = len(uniq)
    usados = a if b is None else (a | b)
    out = {"dif": None, "ic": [None, None], "ee": None, "n_a": int(a.sum()), "n_b": None if b is None else int(b.sum()),
           "n_bloques": int(len(np.unique(codes[usados]))) if usados.any() else 0}
    if a.sum() == 0 or (b is not None and b.sum() == 0):
        return out
    obs = float(y[a].mean() - (0.0 if b is None else y[b].mean()))
    sa, na = _sumas_bloque(codes, nb, y, a)
    rng = np.random.default_rng(semilla)
    cnt = rng.multinomial(nb, np.full(nb, 1.0 / nb), size=n_boot).astype(float)
    with np.errstate(invalid="ignore", divide="ignore"):
        ma = (cnt @ sa) / (cnt @ na)
        if b is not None:
            sb, nbb = _sumas_bloque(codes, nb, y, b)
            ma = ma - (cnt @ sb) / (cnt @ nbb)
    d = ma[np.isfinite(ma)]
    if len(d) < 10:
        out["dif"] = obs
        return out
    al = (1 - nivel) / 2
    out.update(dif=obs, ic=[float(np.quantile(d, al)), float(np.quantile(d, 1 - al))], ee=float(d.std(ddof=1)))
    return out


def _grupos_ticker(tickers: np.ndarray) -> dict:
    idx = np.arange(len(tickers))
    return {t: idx[tickers == t] for t in pd.unique(tickers)}


def _indices_desplazados(tickers: np.ndarray, desplaz: dict, grupos: dict | None = None) -> np.ndarray:
    """Para filas ordenadas por (ticker, fecha): indice de origen de la etiqueta tras desplazar circularmente cada
    ticker ``desplaz[ticker]`` posiciones (la fila j recibe la etiqueta de la fila j + s, modulo el largo)."""
    grupos = grupos if grupos is not None else _grupos_ticker(np.asarray(tickers))
    out = np.arange(len(tickers))
    for t, pos in grupos.items():
        s = desplaz.get(t, 0) % len(pos)
        out[pos] = np.roll(pos, -s)
    return out


def _estadistico(y, elig, a, b):
    ma, mb = a & elig, (None if b is None else b & elig)
    if ma.sum() == 0 or (mb is not None and mb.sum() == 0):
        return np.nan
    return float(y[ma].mean() - (0.0 if mb is None else y[mb].mean()))


def p_permutacion(y: np.ndarray, elig: np.ndarray, a: np.ndarray, b: np.ndarray, tickers, alternativa: str = "mayor",
                  n_perm: int = N_PERM, semilla: int = SEMILLA, comun: bool = False) -> float | None:
    """p unilateral por permutacion con desplazamiento circular de las ETIQUETAS (a, b) dentro de cada ticker; ``y`` y
    la elegibilidad (lado del resultado) quedan fijos. Las filas deben estar ordenadas por (ticker, fecha).
    ``comun=True``: el mismo desplazamiento para todos los tickers (conserva la sincronia de mercado) y se enumeran
    todos los desplazamientos posibles (robustez; p minimo = 1 / n_fechas)."""
    y = np.asarray(y, dtype=float)
    elig = np.asarray(elig, dtype=bool) & np.isfinite(y)
    a, b = np.asarray(a, dtype=bool), np.asarray(b, dtype=bool)
    tickers = np.asarray(tickers)
    obs = _estadistico(y, elig, a, b)
    if not np.isfinite(obs):
        return None
    signo = 1.0 if alternativa == "mayor" else -1.0
    grupos = _grupos_ticker(tickers)
    largos = {t: len(p) for t, p in grupos.items()}
    stats = []
    if comun:
        for s in range(max(largos.values())):
            ix = _indices_desplazados(tickers, {t: s for t in grupos}, grupos)
            stats.append(_estadistico(y, elig, a[ix], b[ix]))
        stats = np.array(stats, dtype=float)
        stats = stats[np.isfinite(stats)]
        return float(np.mean(signo * stats >= signo * obs - 1e-12)) if len(stats) else None
    rng = np.random.default_rng(semilla)
    for _ in range(n_perm):
        ix = _indices_desplazados(tickers, {t: int(rng.integers(0, largos[t])) for t in grupos}, grupos)
        stats.append(_estadistico(y, elig, a[ix], b[ix]))
    stats = np.array(stats, dtype=float)
    stats = stats[np.isfinite(stats)]
    return float((1 + np.sum(signo * stats >= signo * obs - 1e-12)) / (1 + len(stats)))


def p_signo_bloques(y: np.ndarray, m: np.ndarray, bloques, alternativa: str = "mayor", n_perm: int = N_PERM,
                    semilla: int = SEMILLA) -> float | None:
    """p unilateral de mean(y|m) > 0 por inversion de signo de bloques enteros (diferencias pareadas, H4b)."""
    y = np.asarray(y, dtype=float)
    m = np.asarray(m, dtype=bool) & np.isfinite(y)
    if m.sum() == 0:
        return None
    codes, uniq = pd.factorize(pd.Series(bloques).astype(str)[m])
    yb = np.bincount(codes, weights=y[m], minlength=len(uniq))
    n = m.sum()
    obs = yb.sum() / n
    signo = 1.0 if alternativa == "mayor" else -1.0
    rng = np.random.default_rng(semilla)
    sg = rng.choice([-1.0, 1.0], size=(n_perm, len(uniq)))
    stats = (sg @ yb) / n
    return float((1 + np.sum(signo * stats >= signo * obs - 1e-12)) / (1 + n_perm))


def holm(pvals) -> list:
    """Ajuste de Holm-Bonferroni (step-down, monotono). Los None/NaN se ignoran (quedan None)."""
    p = [None if v is None or (isinstance(v, float) and not np.isfinite(v)) else float(v) for v in pvals]
    idx = sorted([i for i, v in enumerate(p) if v is not None], key=lambda i: p[i])
    m = len(idx)
    out: list = [None] * len(p)
    acum = 0.0
    for r, i in enumerate(idx):
        acum = max(acum, min(1.0, (m - r) * p[i]))
        out[i] = acum
    return out


def hedges_g(xa, xb=None) -> float | None:
    """g de Hedges (dos muestras) o d de una muestra corregida (``xb`` None) frente a 0."""
    xa = np.asarray(xa, dtype=float)
    xa = xa[np.isfinite(xa)]
    if xb is None:
        if len(xa) < 3 or xa.std(ddof=1) == 0:
            return None
        j = 1 - 3 / (4 * (len(xa) - 1) - 1)
        return float(j * xa.mean() / xa.std(ddof=1))
    xb = np.asarray(xb, dtype=float)
    xb = xb[np.isfinite(xb)]
    na, nb = len(xa), len(xb)
    if na < 2 or nb < 2:
        return None
    sp = math.sqrt(((na - 1) * xa.var(ddof=1) + (nb - 1) * xb.var(ddof=1)) / (na + nb - 2))
    if sp == 0:
        return None
    j = 1 - 3 / (4 * (na + nb) - 9)
    return float(j * (xa.mean() - xb.mean()) / sp)


def cohen_h(pa: float, pb: float) -> float | None:
    if pa is None or pb is None:
        return None
    return float(2 * math.asin(math.sqrt(min(max(pa, 0), 1))) - 2 * math.asin(math.sqrt(min(max(pb, 0), 1))))


def _es_binaria(var: str) -> bool:
    return var in ("llenada", "perdida20", "mae60_20", "bounce")


def contraste(o: pd.DataFrame, cid: str, hip: str, familia: str, var: str, ga: str, gb: str | None, alternativa: str,
              n_boot: int = N_BOOT, n_perm: int = N_PERM, semilla: int = SEMILLA) -> dict:
    """Un contraste pre-registrado sobre las filas ``o`` (una particion, ordenadas por ticker y fecha)."""
    y, el = valores(o, var), elegibles(o, var)
    la, lb = mascara(o, ga), (None if gb is None else mascara(o, gb))
    a, b = la & el, (None if lb is None else lb & el)
    bs = bootstrap_diferencia(y, a, b, o["bloque"].to_numpy(), n_boot, semilla)
    if gb is None:
        p = p_signo_bloques(y, a, o["bloque"].to_numpy(), alternativa, n_perm, semilla)
        p_comun = None
        efecto = hedges_g(y[a])
    else:
        tk = o["ticker"].to_numpy()
        p = p_permutacion(y, el, la, lb, tk, alternativa, n_perm, semilla)
        p_comun = p_permutacion(y, el, la, lb, tk, alternativa, comun=True)
        efecto = (cohen_h(_media(y[a]), _media(y[b])) if _es_binaria(var) else hedges_g(y[a], y[b]))
    nivel = NIVEL_VAR[var]
    minimo = MIN_FILLS if nivel == "fill" else MIN_FECHAS
    insuf = (bs["n_a"] < minimo or (bs["n_b"] is not None and bs["n_b"] < minimo) or bs["n_bloques"] < MIN_BLOQUES)
    dif = bs["dif"]
    direccion = None if dif is None else (dif > 0 if alternativa == "mayor" else dif < 0)
    return {"id": cid, "hipotesis": hip, "familia": familia, "variable": var, "grupo_a": ga, "grupo_b": gb,
            "alternativa": alternativa, "media_a": _media(y[a]), "media_b": None if b is None else _media(y[b]),
            "dif": dif, "ic95": bs["ic"], "ee": bs["ee"], "n_a": bs["n_a"], "n_b": bs["n_b"],
            "n_bloques": bs["n_bloques"], "p": p, "p_comun": p_comun, "efecto": efecto,
            "tipo_efecto": ("h de Cohen" if _es_binaria(var) else "g de Hedges"), "direccion_ok": direccion,
            "insuficiente": bool(insuf)}


def _favorable(c: dict) -> bool:
    if c.get("p_holm") is None or c["ic95"][0] is None:
        return False
    ic_ok = c["ic95"][0] > 0 if c["alternativa"] == "mayor" else c["ic95"][1] < 0
    return bool(c["p_holm"] < ALFA and ic_ok)


def ejecutar_contrastes(o: pd.DataFrame, contrastes=CONTRASTES, n_boot: int = N_BOOT, n_perm: int = N_PERM,
                        semilla: int = SEMILLA) -> dict:
    """Contrastes + Holm por familia + chequeo de no inferioridad del fill (H2) en una particion."""
    o = o.sort_values(["ticker", "fecha"]).reset_index(drop=True)
    res = [contraste(o, *c, n_boot=n_boot, n_perm=n_perm, semilla=semilla) for c in contrastes]
    for fam in {r["familia"] for r in res}:
        idx = [i for i, r in enumerate(res) if r["familia"] == fam]
        adj = holm([res[i]["p"] for i in idx])
        for i, pa in zip(idx, adj):
            res[i]["p_holm"] = pa
    for r in res:
        r["favorable"] = _favorable(r)
    cid, var, ga, gb = CHEQUEO_FILL
    y, el = valores(o, var), elegibles(o, var)
    bs = bootstrap_diferencia(y, mascara(o, ga) & el, mascara(o, gb) & el, o["bloque"].to_numpy(), n_boot, semilla)
    fill = {"id": cid, "variable": var, "grupo_a": ga, "grupo_b": gb, "dif": bs["dif"], "ic95": bs["ic"],
            "margen": -MARGEN_FILL, "no_inferior": bool(bs["ic"][0] is not None and bs["ic"][0] > -MARGEN_FILL),
            "n_a": bs["n_a"], "n_b": bs["n_b"]}
    return {"contrastes": res, "chequeo_fill": fill}


# =====================================================================================================================
# Criterios y veredictos (pre-registrados)
# =====================================================================================================================
REGLAS = {"H1a": (3, 1), "H1b": (3, 1), "H3": (2, 1), "H4a": (2, 1), "H4b": (2, 1)}  # (min en direccion, min favorables)


def cumple_hipotesis(hip: str, contrastes: list[dict], chequeo_fill: dict | None = None) -> dict:
    """Aplica el criterio pre-registrado de ``hip`` sobre los contrastes de UNA particion."""
    cs = [c for c in contrastes if c["hipotesis"] == hip]
    if not cs:
        return {"cumple": False, "insuficiente": True, "n_direccion": 0, "n_favorables": 0, "n": 0}
    n_dir = sum(1 for c in cs if c["direccion_ok"])
    n_fav = sum(1 for c in cs if c.get("favorable"))
    insuf = any(c["insuficiente"] for c in cs)
    if hip == "H2":
        ok = n_dir == len(cs) and n_fav >= 1 and bool(chequeo_fill and chequeo_fill.get("no_inferior"))
    else:
        mdir, mfav = REGLAS[hip]
        ok = n_dir >= mdir and n_fav >= mfav
    return {"cumple": bool(ok), "insuficiente": bool(insuf), "n_direccion": n_dir, "n_favorables": n_fav, "n": len(cs)}


def veredicto(is_: dict, oos: dict) -> str:
    """"datos insuficientes" | "soportada en OOS" | "solo IS" | "no soportada" (criterio de 9.1)."""
    if oos["insuficiente"]:
        return "datos insuficientes"
    if oos["cumple"]:
        return "soportada en OOS"
    if is_["cumple"] and not is_["insuficiente"]:
        return "solo IS"
    return "no soportada"


def veredictos(res_is: dict, res_oos: dict) -> dict:
    out = {}
    for hip in ("H1a", "H1b", "H2", "H3", "H4a", "H4b"):
        ci = cumple_hipotesis(hip, res_is["contrastes"], res_is.get("chequeo_fill"))
        co = cumple_hipotesis(hip, res_oos["contrastes"], res_oos.get("chequeo_fill"))
        out[hip] = {"veredicto": veredicto(ci, co), "IS": ci, "OOS": co}
    # H1 = H1a y H1b
    a, b = out["H1a"], out["H1b"]
    ci = {"cumple": a["IS"]["cumple"] and b["IS"]["cumple"], "insuficiente": a["IS"]["insuficiente"] or b["IS"]["insuficiente"]}
    co = {"cumple": a["OOS"]["cumple"] and b["OOS"]["cumple"],
          "insuficiente": a["OOS"]["insuficiente"] or b["OOS"]["insuficiente"]}
    out["H1"] = {"veredicto": veredicto(ci, co), "IS": ci, "OOS": co}
    # H4 = resumen informativo de H4a (regimen) y H4b (nivel)
    out["H4"] = {"veredicto": f"regimen (H4a): {out['H4a']['veredicto']}; nivel (H4b): {out['H4b']['veredicto']}"}
    return out


# =====================================================================================================================
# Walk-forward anual (reglas fijas; estabilidad del signo)
# =====================================================================================================================
DIFS_WF = [("H1a", "pol:weinstein", "etapa:4", ("ret60", "ret120", "ret252", "mae60")),
           ("H1b", "pol:weinstein", "pol:sin_filtro", ("ret60", "ret120", "ret252", "mae60")),
           ("H2", "pol:evitar_declive", "pol:sin_filtro", ("mae60", "perdida20", "llenada")),
           ("H4a", "pol:weinstein", "pol:sin_filtro", tuple(f"base_ret{h}" for h in HORIZ)),
           ("H4b", "pol:weinstein", None, tuple(f"itt_exc{h}" for h in HORIZ))]


def walk_forward(o: pd.DataFrame) -> list[dict]:
    """Por anio calendario de colocacion: n y fill de cada politica y las diferencias de los contrastes (sin tests:
    con ~32 bloques por anio solo se mira la estabilidad del signo)."""
    filas = []
    for anio, sub in o.groupby("anio"):
        fila = {"anio": int(anio), "particion": "IS" if pd.Timestamp(f"{anio}-12-31") <= CORTE_IS else "OOS"}
        for p in POLITICAS:
            m = metricas_grupo(sub[mascara(sub, "pol:" + p)])
            fila[p] = {k: m[k] for k in ("n_ordenes", "n_fills", "fill_rate", "ret60_media", "ret252_media",
                                         "mae60_media")}
        m4 = metricas_grupo(sub[mascara(sub, "etapa:4")])
        fila["etapa4"] = {k: m4[k] for k in ("n_ordenes", "n_fills", "ret60_media", "mae60_media")}
        difs = {}
        for hip, ga, gb, vars_ in DIFS_WF:
            for var in vars_:
                y, el = valores(sub, var), elegibles(sub, var)
                a = mascara(sub, ga) & el
                b = None if gb is None else mascara(sub, gb) & el
                if a.sum() == 0 or (b is not None and b.sum() == 0):
                    difs[f"{hip}_{var}"] = None
                    continue
                difs[f"{hip}_{var}"] = float(y[a].mean() - (0.0 if b is None else y[b].mean()))
        fila["dif"] = difs
        filas.append(fila)
    return filas


def estabilidad_wf(wf: list[dict]) -> dict:
    """Anios con la diferencia en la direccion predicha / anios con dato, por particion."""
    signo_menor = {"H2_perdida20"}
    out = {}
    claves = sorted({k for f in wf for k in f["dif"]})
    for k in claves:
        for part in ("IS", "OOS"):
            vals = [f["dif"][k] for f in wf if f["particion"] == part and f["dif"].get(k) is not None]
            if k.endswith("_llenada"):
                buenos = sum(1 for v in vals if v > -MARGEN_FILL)
            elif k in signo_menor:
                buenos = sum(1 for v in vals if v < 0)
            else:
                buenos = sum(1 for v in vals if v > 0)
            out.setdefault(k, {})[part] = f"{buenos}/{len(vals)}"
    return out


# =====================================================================================================================
# Orquestacion
# =====================================================================================================================
def _trabajo_ticker(args):
    tk, bench_raw, con_vj = args
    warnings.filterwarnings("ignore")
    t0 = time.time()
    try:
        df_raw = cargar_precios(tk)
        o = ordenes_ticker(tk, df_raw)
        reg = _modulo_regimen()
        etapas = reg.etapas_weinstein(vl._normalizar(df_raw), vl._normalizar(bench_raw))
        o = etiquetar_regimen(o, etapas, reg)
        nota_vj = None
        if con_vj:
            try:
                pv = puntos_valor_justo(tk, df_raw)
                o = etiquetar_valor_justo(o, pv["puntos"], precio_sin_dividendos(df_raw))
            except Exception as e:  # noqa: BLE001
                nota_vj = f"{type(e).__name__}: {e}"
        return tk, o, time.time() - t0, None, nota_vj
    except Exception as e:  # noqa: BLE001
        return tk, None, time.time() - t0, f"{type(e).__name__}: {e}", None


def benchmark() -> tuple[str, pd.DataFrame]:
    """Benchmark del RS de Mansfield via ``regimen.benchmark_por_defecto`` (^GSPC, alternativa SPY), con la descarga
    inyectada desde el cache CONGELADO de este modulo (misma serie en cada ejecucion; sin escribir en el directorio de
    datos del usuario)."""
    reg = _modulo_regimen()
    nombre = getattr(reg, "BENCHMARK_DEFECTO", "^GSPC")
    usados = []

    def _desc(tk):
        usados.append(tk)
        return cargar_precios(tk)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        b = reg.benchmark_por_defecto(nombre, usar_cache=False, descargar=_desc)
    return (usados[-1] if usados else nombre), b


def construir_ordenes(tickers=UNIVERSO, con_vj: bool = True, procesos: int = 6, verbose: bool = True) -> tuple:
    """Ordenes etiquetadas de todo el universo (cache ``ordenes_etiquetadas.pkl`` por huella de tickers/version)."""
    t0 = time.time()
    nombre_b, bench_raw = benchmark()
    for tk in tickers:              # descarga secuencial (red intermitente): congela la serie antes de paralelizar
        cargar_precios(tk)
    trabajos = [(tk, bench_raw, con_vj) for tk in tickers]
    partes, tiempos, errores, notas_vj = [], {}, {}, {}
    if procesos > 1:
        import multiprocessing as mp
        with mp.get_context("spawn").Pool(procesos) as pool:
            it = pool.imap_unordered(_trabajo_ticker, trabajos)
            for tk, o, s, err, nvj in it:
                _recoger(tk, o, s, err, nvj, partes, tiempos, errores, notas_vj, verbose)
    else:
        for tr in trabajos:
            _recoger(*_trabajo_ticker(tr), partes, tiempos, errores, notas_vj, verbose)
    o = pd.concat(partes, ignore_index=True) if partes else pd.DataFrame()
    meta = {"benchmark": nombre_b, "tiempos_s": tiempos, "errores": errores, "notas_vj": notas_vj,
            "tiempo_total_s": round(time.time() - t0, 1)}
    return o, meta


def _recoger(tk, o, s, err, nvj, partes, tiempos, errores, notas_vj, verbose):
    tiempos[tk] = round(s, 1)
    if err:
        errores[tk] = err
    if nvj:
        notas_vj[tk] = nvj
    if o is not None:
        partes.append(o)
    if verbose:
        print(f"  {tk}: {'ERROR ' + err if err else str(len(o)) + ' ordenes'} ({s:.0f}s)"
              + (f" [vj: {nvj}]" if nvj else ""), flush=True)


def _redondear(x, nd: int = 5):
    if isinstance(x, dict):
        return {str(k): _redondear(v, nd) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_redondear(v, nd) for v in x]
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return None if not np.isfinite(x) else round(float(x), nd)
    return x


def analizar(o: pd.DataFrame, n_boot: int = N_BOOT, n_perm: int = N_PERM, semilla: int = SEMILLA) -> dict:
    """Todo el analisis estadistico sobre las ordenes etiquetadas (sin red)."""
    o = preparar(o)
    tablas = tabla_metricas(o)
    res = {p: ejecutar_contrastes(o[o["particion"] == p], n_boot=n_boot, n_perm=n_perm, semilla=semilla)
           for p in ("IS", "OOS")}
    wf = walk_forward(o)
    cobertura = {
        "n_filas": int(len(o)), "n_tickers": int(o["ticker"].nunique()),
        "fechas": [str(o["fecha"].min().date()), str(o["fecha"].max().date())] if len(o) else None,
        "sin_etapa": int(pd.to_numeric(o["etapa"], errors="coerce").isna().sum()),
        "con_vj": int(pd.to_numeric(o["bajo_vj"], errors="coerce").notna().sum()),
        "tickers_con_vj": int(o.loc[pd.to_numeric(o["bajo_vj"], errors="coerce").notna(), "ticker"].nunique()),
        "distribucion_etapas": {str(k): int(v) for k, v in
                                pd.to_numeric(o["etapa"], errors="coerce").value_counts(dropna=False).sort_index().items()},
    }
    return {"metricas": tablas, "contrastes": res, "veredictos": veredictos(res["IS"], res["OOS"]),
            "walk_forward": wf, "estabilidad_walk_forward": estabilidad_wf(wf), "cobertura": cobertura}


ADVERTENCIAS = [
    "Sesgo de supervivencia: universo de 32 grandes capitalizaciones elegidas hoy (ganadoras ex post).",
    "Regimen de mercado mayormente alcista (2016-2026); el OOS (2022-) contiene un unico mercado bajista (2022).",
    "Ordenes mensuales con vida de 63 ruedas y retornos a 252 ruedas se solapan: no son independientes; por eso se usan "
    "bootstrap por bloques ticker-anio y permutaciones por desplazamiento circular.",
    "El OOS es limpio para el regimen (reglas de la literatura, sin optimizar), no para las zonas: sus parametros de "
    "ancho se eligieron con un A/B que incluia 2022-2026.",
    "H3 no es plenamente PIT: Rf, ERP, beta y sector vigentes; XBRL con posibles reexpresiones; solo puntos "
    "trimestrales publicados (sin el ancla final).",
    "Sin costos de transaccion ni impuestos; efectivo sin interes en la estrategia ITT (H4b).",
]


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    warnings.filterwarnings("ignore")
    ap = argparse.ArgumentParser(description="Validacion IS/OOS del filtro de regimen Weinstein sobre zonas")
    ap.add_argument("--tickers", nargs="*", default=None)
    ap.add_argument("--sin-vj", action="store_true", help="no reconstruir el valor justo (H3 -> datos insuficientes)")
    ap.add_argument("--procesos", type=int, default=6)
    ap.add_argument("--n-boot", type=int, default=N_BOOT)
    ap.add_argument("--n-perm", type=int, default=N_PERM)
    ap.add_argument("--reusar", action="store_true", help="reusar ordenes_etiquetadas.pkl si existe")
    ap.add_argument("--salida", default=RUTA_JSON)
    a = ap.parse_args(argv)
    tickers = [t.upper() for t in a.tickers] if a.tickers else UNIVERSO
    t0 = time.time()
    ruta_o = _ruta("ordenes_etiquetadas.pkl")
    if a.reusar and os.path.exists(ruta_o):
        o, meta = pd.read_pickle(ruta_o), {"reusado": True}
        o = o[o["ticker"].isin(tickers)]
    else:
        print(f"Construyendo ordenes etiquetadas: {len(tickers)} tickers, {a.procesos} procesos", flush=True)
        o, meta = construir_ordenes(tickers, con_vj=not a.sin_vj, procesos=a.procesos)
        if o.empty:
            print("Sin ordenes (sin datos).")
            return None
        o.to_pickle(ruta_o)
    t1 = time.time()
    print(f"Analisis estadistico ({a.n_boot} bootstrap, {a.n_perm} permutaciones)...", flush=True)
    an = analizar(o, a.n_boot, a.n_perm)
    t2 = time.time()
    vbt = None
    if os.path.exists(RUTA_VBT):
        with open(RUTA_VBT, encoding="utf-8") as f:
            vbt = json.load(f)
    out = {"fecha_calculo": datetime.now().isoformat(timespec="seconds"), "version_params": VERSION_PARAMS,
           "parametros": {"universo": tickers, "corte_is": str(CORTE_IS.date()), "politicas": list(POLITICAS),
                          "horizontes": list(HORIZ), "vida_orden": br.VIDA_ORDEN, "paso": br.PASO_REBALANCEO,
                          "anios": br.ANIOS_BACKTEST, "zonas": "params_zonas() vigentes", "n_boot": a.n_boot,
                          "n_perm": a.n_perm, "semilla": SEMILLA, "alfa": ALFA, "margen_fill": MARGEN_FILL,
                          "min_fills": MIN_FILLS, "min_fechas": MIN_FECHAS, "min_bloques": MIN_BLOQUES,
                          "umbral_perdida": UMBRAL_PERDIDA, "vj_max_dias": VJ_MAX_DIAS},
           "meta": {k: v for k, v in meta.items() if k != "tiempos_s"},
           **an, "cross_check_vectorbt": vbt, "advertencias": ADVERTENCIAS,
           "tiempos_s": {"ordenes": round(t1 - t0, 1), "analisis": round(t2 - t1, 1),
                         "por_ticker": meta.get("tiempos_s")}}
    out = _redondear(out)
    with open(a.salida, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    imprimir(out)
    print(f"\nEscrito {a.salida} ({os.path.getsize(a.salida) / 1024:.0f} KB) en {time.time() - t0:.0f}s")
    return out


def _pct(x, nd=1):
    return "n/d" if x is None else f"{x * 100:.{nd}f}%"


def imprimir(out: dict) -> None:
    for part in ("IS", "OOS"):
        print(f"\n=== {part}: metricas por grupo ===")
        filas = []
        for g, m in out["metricas"][part].items():
            filas.append({"grupo": g, "ordenes": m["n_ordenes"], "fills": m["n_fills"], "fill": _pct(m["fill_rate"]),
                          "bounce": _pct(m["bounce"]), "ret60": _pct(m["ret60_media"]),
                          "ret120": _pct(m["ret120_media"]), "ret252": _pct(m["ret252_media"]),
                          "md252": _pct(m["ret252_mediana"]), "mae60": _pct(m["mae60_media"]),
                          "mae252": _pct(m["mae252_media"]), "perd20": _pct(m["pct_perdida20"]),
                          "base60": _pct(m["base60_media"]), "itt_exc60": _pct(m["itt_exc60_media"]),
                          "itt_exc252": _pct(m["itt_exc252_media"])})
        print(pd.DataFrame(filas).to_string(index=False))
        print(f"\n--- {part}: contrastes ---")
        filas = []
        for c in out["contrastes"][part]["contrastes"]:
            filas.append({"id": c["id"], "dif": _pct(c["dif"], 2),
                          "ic95": f"[{_pct(c['ic95'][0], 2)}, {_pct(c['ic95'][1], 2)}]", "n_a": c["n_a"], "n_b": c["n_b"],
                          "p": c["p"], "p_holm": c["p_holm"], "p_comun": c["p_comun"],
                          "efecto": c["efecto"], "fav": c["favorable"], "insuf": c["insuficiente"]})
        print(pd.DataFrame(filas).to_string(index=False))
        ch = out["contrastes"][part]["chequeo_fill"]
        print(f"fill evitar - sin: {_pct(ch['dif'], 2)} IC95 [{_pct(ch['ic95'][0], 2)}, {_pct(ch['ic95'][1], 2)}] "
              f"no_inferior={ch['no_inferior']}")
    print("\n=== Veredictos ===")
    for h, v in out["veredictos"].items():
        print(f"  {h}: {v['veredicto']}")


if __name__ == "__main__":
    main()
