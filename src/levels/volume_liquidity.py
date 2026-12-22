"""Anclas de liquidez institucional: Volume Profile, Anchored VWAP multi-ciclo y Order Blocks semanales.

Referencias metodologicas
-------------------------
* Volume Profile (POC / HVN / VAL / VAH): Market Profile de J. Peter Steidlmayer (CBOT, 1985) y
  James Dalton, *Mind Over Markets* (1990/2013). El Value Area contiene el 70 % del volumen
  alrededor del POC (convencion de Dalton, ~1 desviacion estandar).
* Anchored VWAP: Brian Shannon, *Maximum Trading Gains With Anchored VWAP* (2023). El VWAP anclado a un
  evento estructural (minimo de ciclo, minimo de correccion mayor, reporte anual) es el costo medio
  ponderado por volumen de quienes compraron desde ese evento.
* Order Blocks no mitigados: conceptos Smart Money / ICT, implementados en la libreria
  ``smartmoneyconcepts`` (joshyattridge). Se usan velas semanales (1W) para evitar ruido intradia.
* ATR estructural: J. Welles Wilder, *New Concepts in Technical Trading Systems* (1978).

Todas las funciones son puras respecto a ``df`` (OHLCV ajustado, indice fecha); la unica E/S de red
es la consulta de la fecha del ultimo 10-K en SEC EDGAR (con fallback documentado).
"""
from __future__ import annotations

import contextlib
import io
import warnings

import numpy as np
import pandas as pd

from src.levels.senal import find_peaks, gaussian_filter1d

# --- Parametros (cada uno justificado; no son niveles de precio) -------------------------------
ATR_PERIODO_SEMANAL = 14          # Wilder (1978): periodo canonico de 14 barras.
BIN_ATR_FRAC = 0.2                # Resolucion del perfil: 1 bin = 0.2 ATR semanal (resolucion, no nivel).
SUAVIZADO_BINS = 2.0              # Sigma gaussiana (en bins) para eliminar picos de ruido del histograma.
VALUE_AREA_PCT = 0.70             # Dalton: Value Area = 70 % del volumen.
HVN_PROMINENCIA_FRAC = 0.25       # Un HVN debe sobresalir >= 25 % del volumen del POC suavizado.
VP_ANIOS = 5                      # Ventana del perfil: 5 anios (requisito 3-5 anios).
AVWAP_MIN_ESTRUCTURAL_DIAS = 730  # Minimo estructural de 2 anios.
CORRECCION_MAYOR_PCT = 0.20       # Convencion bear market: caida >= 20 % desde maximo previo.
OB_SWING_SEMANAL = 10             # Pivotes semanales de +-10 semanas (~2.5 meses) = estructura macro.


# --- Utilidades ---------------------------------------------------------------------------------
COLUMNAS_OHLCV = ["Open", "High", "Low", "Close", "Volume"]


def _ya_normalizado(df: pd.DataFrame) -> bool:
    """True si ``_normalizar`` no cambiaria nada: indice de fechas naive y ordenado, OHLCV int64/float64 y sin NaN."""
    ix = df.index
    if not isinstance(ix, pd.DatetimeIndex) or ix.tz is not None or not ix.is_monotonic_increasing or not ix.is_unique:
        return False
    if not df.columns.is_unique or any(c not in df.columns for c in COLUMNAS_OHLCV):
        return False
    for c in COLUMNAS_OHLCV:
        v = df[c].to_numpy()
        if v.dtype == np.float64:
            if np.isnan(v).any():
                return False
        elif v.dtype != np.int64:
            return False
    return True


def _normalizar(df: pd.DataFrame) -> pd.DataFrame:
    """Copia con indice naive y columnas OHLCV numericas, sin NaN."""
    if _ya_normalizado(df):     # camino rapido (cada fecha del backtest renormaliza el mismo historial): misma salida
        return df[COLUMNAS_OHLCV].copy()
    d = df.copy()
    if getattr(d.index, "tz", None) is not None:
        d.index = d.index.tz_localize(None)
    d = d[COLUMNAS_OHLCV].apply(pd.to_numeric, errors="coerce").dropna()
    return d.sort_index()


def _semanal_pandas(d: pd.DataFrame) -> pd.DataFrame:
    return d.resample("W-FRI").agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    ).dropna()


def _semanal(d: pd.DataFrame) -> pd.DataFrame:
    """Velas W-FRI de ``d`` ya normalizado. Con fechas sin hora y volumen entero (suma exacta) agrega con numpy, con el
    mismo resultado que ``resample("W-FRI").agg(...).dropna()`` y ~20 veces mas rapido; si no, usa pandas."""
    if d.empty:
        return _semanal_pandas(d)
    dias = d.index.to_numpy().astype("datetime64[D]")
    vol = d["Volume"].to_numpy()
    entero = vol.dtype == np.int64 or bool(np.isfinite(vol).all() and (vol == np.floor(vol)).all()
                                           and np.abs(vol).sum() < 2 ** 53)
    if not entero or not (dias == d.index.to_numpy()).all():
        return _semanal_pandas(d)
    n_dia = dias.astype(np.int64)
    viernes = n_dia + (1 - n_dia) % 7             # dia 0 = jueves 1970-01-01: el viernes que cierra la semana
    ini = np.concatenate(([0], np.flatnonzero(viernes[1:] != viernes[:-1]) + 1))
    fin = np.concatenate((ini[1:], [len(d)])) - 1
    ix = pd.DatetimeIndex(viernes[ini].astype("datetime64[D]").astype(d.index.dtype), name=d.index.name)
    return pd.DataFrame({"Open": d["Open"].to_numpy()[ini], "High": np.maximum.reduceat(d["High"].to_numpy(), ini),
                         "Low": np.minimum.reduceat(d["Low"].to_numpy(), ini), "Close": d["Close"].to_numpy()[fin],
                         "Volume": np.add.reduceat(vol, ini)}, index=ix)


def a_semanal(df: pd.DataFrame) -> pd.DataFrame:
    """Resample 1W (semana terminada en viernes) conservando OHLCV."""
    return _semanal(_normalizar(df))


def atr_estructural_semanal(df: pd.DataFrame, periodo: int = ATR_PERIODO_SEMANAL,
                            semanal: pd.DataFrame | None = None) -> float:
    """ATR de Wilder sobre velas semanales; unidad de 'ruido estructural' para bins y clustering. ``semanal``: velas de
    ``a_semanal(df)`` ya calculadas (evita repetir el resampleo)."""
    w = a_semanal(df) if semanal is None else semanal
    h, l, c = (w[k].to_numpy(dtype=float) for k in ("High", "Low", "Close"))
    tr = h - l
    if len(tr) > 1:   # la primera semana no tiene cierre previo: solo High - Low
        tr[1:] = np.maximum(np.maximum(tr[1:], np.abs(h[1:] - c[:-1])), np.abs(l[1:] - c[:-1]))
    atr = pd.Series(tr).ewm(alpha=1.0 / periodo, adjust=False, min_periods=periodo).mean()
    return float(atr.dropna().iloc[-1])


def _ancla(tipo, nombre, lo, hi=None, **meta):
    hi = lo if hi is None else hi
    return {"tipo": tipo, "clase": "liquidez", "nombre": nombre,
            "lo": float(min(lo, hi)), "hi": float(max(lo, hi)),
            "precio": float((lo + hi) / 2.0), "meta": meta}


# --- 1. Volume Profile --------------------------------------------------------------------------
# Convenciones del perfil (auditadas contra el estandar CBOT/Dalton y contra srlcarlg/srl-python-indicators; ver
# tests/test_perfil_volumen_referencia.py). Los valores por defecto son los HISTORICOS, con los que se calibraron las
# zonas (docs/METODOLOGIA.md); cambiarlos mueve POC/VAL/VAH y por tanto las zonas.
SUAVIZAR_POC_VA = True   # True (historico): POC y Value Area sobre el histograma suavizado (sigma = SUAVIZADO_BINS).
                         # False: POC = bin de mayor volumen CRUDO y VA sobre el histograma crudo (estandar Dalton).
REPARTO_VOLUMEN = "bins"  # "bins" (historico): volumen de la vela a partes iguales entre los bins que toca [Low, High].
                          # "solape": proporcional a la fraccion de [Low, High] que cae en cada bin (uniforme exacto).
REPARTOS = ("bins", "solape")


def histograma_volumen(lows, highs, vols, lo_g: float, paso: float, n: int,
                       reparto: str = REPARTO_VOLUMEN) -> np.ndarray:
    """Histograma de volumen por precio (``n`` bins de ancho ``paso`` desde ``lo_g``). Conserva el volumen total.

    * ``"bins"``: cada vela reparte su volumen a partes iguales entre los bins i0..i1 que toca su rango (un bin tocado
      solo en el borde recibe la misma parte que uno cubierto entero).
    * ``"solape"``: reparte en proporcion a la longitud de [Low, High] dentro de cada bin (distribucion uniforme del
      volumen en el rango de la vela); una vela sin rango (High == Low) asigna todo a su bin.
    """
    if reparto not in REPARTOS:
        raise ValueError(f"reparto desconocido: {reparto!r}; opciones {REPARTOS}")
    l, h = np.asarray(lows, dtype=float), np.asarray(highs, dtype=float)
    v = np.asarray(vols)
    if l.size == 0:
        return np.zeros(n)
    i0 = np.minimum(((l - lo_g) // paso).astype(np.int64), n - 1)
    i1 = np.minimum(((h - lo_g) // paso).astype(np.int64), n - 1)
    if i0.min() < 0 or i1.min() < 0:
        raise ValueError("histograma_volumen: hay precios por debajo de lo_g")
    m = i1 - i0 + 1                                   # bins que toca cada vela
    # Una fila por (vela, bin tocado), en el orden de las velas: ``bincount`` acumula en ese orden, asi que cada bin suma
    # exactamente lo mismo (hasta el ultimo bit) que recorrer las velas una a una.
    fila = np.repeat(np.arange(l.size), m)
    pos = np.arange(fila.size) - np.repeat(np.cumsum(m) - m, m)
    bins = i0[fila] + pos
    parte = (v / m)[fila]
    if reparto == "solape":
        ancha = (h > l) & (m > 1)
        sel = ancha[fila]
        f, b = fila[sel], bins[sel]
        solape = np.clip(np.minimum(lo_g + paso * (b + 1), h[f]) - np.maximum(lo_g + paso * b, l[f]), 0.0, None)
        # Suma por vela con ``np.sum`` por filas (velas agrupadas por numero de bins): mismo redondeo que vela a vela.
        ms = m[ancha]
        ini = np.cumsum(ms) - ms
        total = np.empty(ms.size)
        for k in np.unique(ms):
            q = np.flatnonzero(ms == k)
            total[q] = solape[ini[q, None] + np.arange(k)].sum(axis=1)
        tot = np.repeat(total, ms)
        with np.errstate(divide="ignore", invalid="ignore"):
            parte[sel] = np.where(tot > 0, v[f] * solape / tot, parte[sel])
    return np.bincount(bins, weights=parte, minlength=n)


def value_area(hist: np.ndarray, pct: float = VALUE_AREA_PCT, i_poc: int | None = None) -> tuple[int, int]:
    """Indices (a, b) del Value Area (Steidlmayer/Dalton): desde el POC se anade, fila a fila, el bin adyacente con
    mas volumen (empate: hacia arriba) hasta reunir ``pct`` del total. Variante de una fila; la del CBOT compara pares
    de filas (diferencia tipica <= 1 bin en cada borde)."""
    hist = np.asarray(hist, dtype=float)
    n = hist.size
    i_poc = int(np.argmax(hist)) if i_poc is None else int(i_poc)
    total, acum = hist.sum(), hist[i_poc]
    a = b = i_poc
    while acum < pct * total and (a > 0 or b < n - 1):
        up = hist[b + 1] if b < n - 1 else -1.0
        dn = hist[a - 1] if a > 0 else -1.0
        if up >= dn:
            b += 1
            acum += hist[b]
        else:
            a -= 1
            acum += hist[a]
    return a, b


def volume_profile(df: pd.DataFrame, anios: int = VP_ANIOS, atr: float | None = None,
                   suavizar_poc_va: bool | None = None, reparto: str | None = None) -> dict:
    """Perfil de volumen de ``anios`` anios: POC, HVN, VAL y VAH.

    El volumen de cada vela se reparte entre los bins que cubre [Low, High]
    (no se usa solo el cierre, para no depender de un precio puntual: Regla de Invarianza).
    ``suavizar_poc_va`` y ``reparto`` (None = constantes del modulo ``SUAVIZAR_POC_VA`` / ``REPARTO_VOLUMEN``) fijan las
    convenciones; ``poc_crudo``/``val_crudo``/``vah_crudo`` dan siempre el POC y el Value Area estandar (histograma
    crudo) como referencia, sin afectar a las anclas.
    """
    suavizar_poc_va = SUAVIZAR_POC_VA if suavizar_poc_va is None else suavizar_poc_va
    reparto = REPARTO_VOLUMEN if reparto is None else reparto
    d = _normalizar(df)
    d = d[d.index >= d.index[-1] - pd.DateOffset(years=anios)]
    atr = atr or atr_estructural_semanal(df)
    paso = BIN_ATR_FRAC * atr
    lo_g, hi_g = float(d["Low"].min()), float(d["High"].max())
    n = max(int(np.ceil((hi_g - lo_g) / paso)), 10)
    edges = lo_g + paso * np.arange(n + 1)
    hist = histograma_volumen(d["Low"].values, d["High"].values, d["Volume"].values, lo_g, paso, n, reparto)
    suav = gaussian_filter1d(hist, SUAVIZADO_BINS)
    centros = (edges[:-1] + edges[1:]) / 2.0

    # POC y Value Area (Dalton: expandir desde el POC hacia el lado con mas volumen hasta 70 %).
    base = suav if suavizar_poc_va else hist
    i_poc = int(np.argmax(base))
    a, b = value_area(base, VALUE_AREA_PCT, i_poc)
    val, vah = float(edges[a]), float(edges[b + 1])
    i_poc_c = int(np.argmax(hist))
    a_c, b_c = value_area(hist, VALUE_AREA_PCT, i_poc_c)

    i_poc_s = int(np.argmax(suav))
    total = suav.sum()
    picos, props = find_peaks(suav, prominence=HVN_PROMINENCIA_FRAC * suav[i_poc_s])
    hvn = []
    for p, w_ in zip(picos, props["prominences"]):
        # Rango del HVN = ancho a media altura (FWHM) del pico suavizado.
        mitad = suav[p] / 2.0
        l = p
        while l > 0 and suav[l] > mitad:
            l -= 1
        r = p
        while r < n - 1 and suav[r] > mitad:
            r += 1
        hvn.append({"precio": float(centros[p]), "lo": float(edges[l]), "hi": float(edges[r + 1]),
                    "pct_volumen": float(suav[p] / total * 100.0), "prominencia": float(w_)})
    return {"poc": float(centros[i_poc]), "val": val, "vah": vah, "hvn": hvn,
            "bin": float(paso), "anios": anios, "atr_semanal": float(atr),
            "poc_crudo": float(centros[i_poc_c]), "val_crudo": float(edges[a_c]), "vah_crudo": float(edges[b_c + 1]),
            "suavizar_poc_va": bool(suavizar_poc_va), "reparto": reparto}


# Densidad fina del perfil para ponderar anclas en el nucleo de una zona (backtest_ranges, NUCLEO_PONDERACION="volumen").
# Resolucion, no niveles: bin = 0.05 ATR semanal (4x mas fino que el perfil de anclas para distinguir anclas a < 0.2 ATR)
# y suavizado gaussiano de 2 bins (= 0.1 ATR); reparto "solape" (volumen uniforme en [Low, High] de cada vela).
DENSIDAD_BIN_ATR_FRAC = 0.05
DENSIDAD_SUAVIZADO_BINS = 2.0


def densidad_volumen(df: pd.DataFrame, atr: float, anios: int = VP_ANIOS) -> tuple[float, float, np.ndarray]:
    """(lo_g, paso, densidad) del perfil de volumen fino de ``anios`` anios (Steidlmayer/Dalton: el volumen negociado
    en cada precio mide la aceptacion del mercado en ese precio). Solo usa ``df`` (sin look-ahead)."""
    d = _normalizar(df)
    d = d[d.index >= d.index[-1] - pd.DateOffset(years=anios)]
    paso = DENSIDAD_BIN_ATR_FRAC * atr
    lo_g, hi_g = float(d["Low"].min()), float(d["High"].max())
    n = max(int(np.ceil((hi_g - lo_g) / paso)), 10)
    h = histograma_volumen(d["Low"].values, d["High"].values, d["Volume"].values, lo_g, paso, n, "solape")
    return lo_g, float(paso), gaussian_filter1d(h.astype(float), DENSIDAD_SUAVIZADO_BINS)


def peso_volumen(densidad: tuple[float, float, np.ndarray], precio: float) -> float:
    """Densidad de volumen en ``precio`` (0 fuera del rango del perfil, p. ej. una banda log-reg bajo el minimo de 5a)."""
    lo_g, paso, h = densidad
    k = int((precio - lo_g) // paso)
    return float(h[k]) if 0 <= k < len(h) else 0.0


# --- 2. Anchored VWAP ---------------------------------------------------------------------------
def anchored_vwap(df: pd.DataFrame, fecha_ancla) -> float:
    """AVWAP = sum(precio_tipico * volumen) / sum(volumen) desde ``fecha_ancla`` hasta hoy (Shannon)."""
    d = _normalizar(df)
    d = d[d.index >= pd.Timestamp(fecha_ancla)]
    tp = (d["High"] + d["Low"] + d["Close"]) / 3.0
    return float((tp * d["Volume"]).sum() / d["Volume"].sum())


def _minimo_ultima_correccion_mayor(d: pd.DataFrame):
    """Fecha del minimo de la ultima correccion >= 20 % (maximo -> minimo previo a nuevo maximo)."""
    pico = d["High"].cummax()
    dd = d["Low"] / pico - 1.0
    en_correccion = dd <= -CORRECCION_MAYOR_PCT
    if not en_correccion.any():
        return None
    # Episodio = tramo contiguo en que el precio no recupera el maximo previo.
    bajo_agua = d["High"] < pico
    grupo = (~bajo_agua).cumsum()
    ult_fin = en_correccion[en_correccion].index[-1]
    episodio = d[grupo == grupo.loc[ult_fin]]
    return episodio["Low"].idxmin()


def fecha_ultimo_10k(ticker_symbol: str, df: pd.DataFrame, info: dict | None = None):
    """(fecha, fuente). Fecha de presentacion del ultimo 10-K en SEC EDGAR.

    Fallback documentado si EDGAR falla: yfinance ``lastFiscalYearEnd`` + 60 dias (plazo maximo de
    presentacion del 10-K para large accelerated filers); si tampoco existe, el 31-dic previo + 60 dias.
    """
    try:
        from src.data.sec_edgar import _asegurar_identidad  # identidad SEC obligatoria
        from edgar import Company
        _asegurar_identidad()
        f = Company(ticker_symbol).get_filings(form="10-K").latest(1)
        f = f[0] if hasattr(f, "__getitem__") and not hasattr(f, "filing_date") else f
        return pd.Timestamp(f.filing_date), "SEC EDGAR 10-K filing_date"
    except Exception as e:  # noqa: BLE001
        warnings.warn(f"EDGAR 10-K no disponible ({e}); usando fallback")
    fy = (info or {}).get("lastFiscalYearEnd")
    if fy:
        return pd.Timestamp(fy, unit="s") + pd.Timedelta(days=60), "FALLBACK yfinance lastFiscalYearEnd+60d"
    hoy = _normalizar(df).index[-1]
    dic31 = pd.Timestamp(year=hoy.year - (0 if hoy > pd.Timestamp(year=hoy.year, month=3, day=1) else 1),
                         month=12, day=31)
    return dic31 + pd.Timedelta(days=60), "FALLBACK 31-dic previo+60d"


def avwap_multiciclo(df: pd.DataFrame, ticker_symbol: str | None = None, info: dict | None = None) -> dict:
    """AVWAP anclado a: (1) minimo estructural de 2 anios, (2) minimo de la ultima correccion mayor
    (>=20 %), (3) fecha de presentacion del ultimo 10-K."""
    d = _normalizar(df)
    res = {}
    ventana = d[d.index >= d.index[-1] - pd.Timedelta(days=AVWAP_MIN_ESTRUCTURAL_DIAS)]
    f1 = ventana["Low"].idxmin()
    res["avwap_min_2a"] = {"fecha_ancla": f1, "avwap": anchored_vwap(d, f1), "fuente": "Minimo 2 anios (Low)"}
    f2 = _minimo_ultima_correccion_mayor(d)
    if f2 is not None:
        res["avwap_correccion"] = {"fecha_ancla": f2, "avwap": anchored_vwap(d, f2),
                                   "fuente": f"Minimo ultima correccion >= {CORRECCION_MAYOR_PCT:.0%}"}
    if ticker_symbol:
        f3, fuente = fecha_ultimo_10k(ticker_symbol, d, info)
        res["avwap_10k"] = {"fecha_ancla": f3, "avwap": anchored_vwap(d, f3), "fuente": fuente}
    return res


# --- 3. Order Blocks semanales no mitigados ------------------------------------------------------
def _importar_smc():
    # smartmoneyconcepts imprime un emoji al importar: puede romper consolas cp1252 en Windows.
    with contextlib.redirect_stdout(io.StringIO()):
        from smartmoneyconcepts import smc
    return smc


def order_blocks_semanales(df: pd.DataFrame, precio_actual: float | None = None,
                           swing_length: int = OB_SWING_SEMANAL, semanal: pd.DataFrame | None = None) -> list[dict]:
    """OB alcistas semanales no mitigados cuyo Top esta por debajo del precio actual.

    API verificada (smartmoneyconcepts instalada): ``smc.swing_highs_lows(ohlc, swing_length)`` ->
    DataFrame[HighLow, Level]; ``smc.ob(ohlc, swing_hl, close_mitigation=False)`` ->
    DataFrame[OB, Top, Bottom, OBVolume, MitigatedIndex, Percentage]. Mitigado = el Low semanal
    perforo el Bottom (MitigatedIndex != 0). Se re-verifica de forma independiente contra los Low posteriores.
    """
    smc = _importar_smc()
    w = a_semanal(df) if semanal is None else semanal
    ohlc = w.rename(columns=str.lower)
    precio_actual = float(precio_actual if precio_actual is not None else w["Close"].iloc[-1])
    sw = smc.swing_highs_lows(ohlc, swing_length=swing_length)
    ob = smc.ob(ohlc, sw, close_mitigation=False)
    out = []
    for i in np.flatnonzero((ob["OB"] == 1).values):
        top, bot = float(ob["Top"].iloc[i]), float(ob["Bottom"].iloc[i])
        if ob["MitigatedIndex"].iloc[i] != 0:
            continue  # smartmoneyconcepts lo marca mitigado
        if i + 1 < len(w) and w["Low"].iloc[i + 1:].min() < bot:
            continue  # verificacion independiente de mitigacion
        if top >= precio_actual:
            continue
        out.append({"fecha": w.index[i], "top": top, "bottom": bot,
                    "volumen": float(ob["OBVolume"].iloc[i]),
                    "fuerza": float(ob["Percentage"].iloc[i])})
    return sorted(out, key=lambda x: -x["top"])


# --- Orquestacion del modulo ---------------------------------------------------------------------
def calcular_anclas_liquidez(df: pd.DataFrame, ticker_symbol: str | None = None,
                             info: dict | None = None) -> dict:
    """Devuelve {'precio_actual', 'atr_semanal', 'volume_profile', 'avwap', 'order_blocks', 'anclas'}."""
    d = _normalizar(df)
    px = float(d["Close"].iloc[-1])
    w = _semanal(d)
    atr = atr_estructural_semanal(d, semanal=w)
    vp = volume_profile(d, atr=atr)
    av = avwap_multiciclo(d, ticker_symbol, info)
    obs = order_blocks_semanales(d, px, semanal=w)

    anclas = [_ancla("POC", "Volume Profile POC", vp["poc"]),
              _ancla("VAL", "Volume Profile VAL", vp["val"]),
              _ancla("VAH", "Volume Profile VAH", vp["vah"])]
    for h in vp["hvn"]:
        anclas.append(_ancla("HVN", f"HVN {h['precio']:.2f} ({h['pct_volumen']:.2f}% vol)", h["lo"], h["hi"],
                             pct_volumen=h["pct_volumen"]))
    for k, v in av.items():
        anclas.append(_ancla("AVWAP", f"{k} (ancla {v['fecha_ancla']:%Y-%m-%d})", v["avwap"],
                             fecha_ancla=str(v["fecha_ancla"].date()), fuente=v["fuente"]))
    for o in obs:
        anclas.append(_ancla("OB", f"OB semanal {o['fecha']:%Y-%m-%d}", o["bottom"], o["top"],
                             fecha=str(o["fecha"].date()), fuerza=o["fuerza"]))
    return {"precio_actual": px, "atr_semanal": atr, "volume_profile": vp, "avwap": av,
            "order_blocks": obs, "anclas": anclas}
