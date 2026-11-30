"""Indicadores tecnicos basicos en pandas/numpy puro (sin pandas-ta ni TA-Lib en tiempo de ejecucion).

Todas las funciones son **causales** (el valor en t solo usa datos <= t), **preservan el indice** de entrada y
devuelven NaN durante el periodo de calentamiento con la misma convencion que la referencia indicada. Se verifican
numericamente contra ``pandas-ta`` 0.4.71b0 (twopirllc; instalada solo en un entorno aislado para generar las
fixtures ``tests/fixtures/indicadores_referencia_pandas_ta.json``): ver ``tests/test_indicadores.py``.

Referencias metodologicas
-------------------------
* SMA / WMA / EMA: definiciones de libro (p. ej. Murphy, *Technical Analysis of the Financial Markets*, 1999).
  WMA = pesos lineales 1..n (el mas reciente pesa n). EMA con alpha = 2 / (n + 1).
* RMA / ATR: J. Welles Wilder, *New Concepts in Technical Trading Systems* (1978). RMA = EMA con alpha = 1 / n.
  True Range = max(H - L, |H - C[t-1]|, |L - C[t-1]|).
* VWAP: precio tipico (H + L + C) / 3 ponderado por volumen. VWAP anclado: Brian Shannon, *Maximum Trading Gains With
  Anchored VWAP* (2023).
* Bandas de Keltner: Chester Keltner (1960), version moderna con EMA del precio +- mult x media del True Range
  (convencion de pandas-ta: la misma media movil para la linea central y para el rango).
* Bandas de Bollinger: John Bollinger, *Bollinger on Bollinger Bands* (2001). SMA(n) +- k x desviacion estandar.

Diferencias de convencion documentadas (todas parametrizadas; los valores por defecto reproducen pandas-ta)
---------------------------------------------------------------------------------------------------------
* **Semilla de la RMA de Wilder.** ``pandas_ta.rma`` es ``ewm(alpha=1/n, adjust=False)`` sembrada en el PRIMER
  valor y sin NaN de calentamiento (``rma(..., semilla="primer_valor")``). Wilder (y TA-Lib, y el ATR de pandas-ta con
  ``presma=True``) siembra con la SMA de los n primeros valores y devuelve NaN en las n - 1 primeras posiciones
  (``semilla="sma"``, valor por defecto de ``rma`` en este modulo porque es la definicion de Wilder). Ambas convergen:
  la diferencia inicial se multiplica por (1 - 1/n) en cada barra (con n = 14: factor < 1 % tras ~62 barras y
  < 1e-8 tras ~250).
* **ATR.** Por defecto igual que ``pandas_ta.atr`` sin TA-Lib: TR[0] = H[0] - L[0] (no hay cierre previo; pandas-ta
  lo incluye), semilla = media de TR[0..n-1], primer valor valido en la posicion n - 1. TA-Lib en cambio descarta TR[0]
  y su primer ATR (posicion n) es la media de TR[1..n]: ``atr(..., tr_inicial="nan")``. El ATR semanal historico de
  ``volume_liquidity.atr_estructural_semanal`` equivale a ``semilla="primer_valor"`` con NaN en las n - 1 primeras.
  pandas-ta suma ``sys.float_info.epsilon`` a H - L cuando H == L (``non_zero_range``); aqui no (diferencia 2.2e-16).
* **Bollinger.** pandas-ta usa ``ddof=1`` (desviacion muestral) por defecto; Bollinger y TA-Lib usan la poblacional
  (``ddof=0``). Aqui ``ddof=1`` por defecto para coincidir con la referencia verificada; ``ddof=0`` disponible.
* **VWAP de sesion en datos diarios.** Con barras diarias el VWAP de sesion ("D") de pandas-ta es simplemente el
  precio tipico de la barra (el VWAP real de la sesion requiere datos intradia, que el proyecto no usa). Por eso
  ``vwap_periodo`` se ofrece con anclas de periodo (``"W"``, ``"M"``, ``"Q"``, ``"Y"``) y ``"D"`` solo por
  compatibilidad; para niveles institucionales se usa ``vwap_anclado`` desde un evento estructural.
* **EMA con NaN iniciales.** La semilla SMA usa los n primeros valores NO nulos (pandas-ta usa ``iloc[0:n]``, que
  coincide cuando la serie no empieza con NaN, como en todas las fixtures).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

SEMILLAS_RMA = ("sma", "primer_valor")
MAMODES = ("ema", "sma", "rma", "wma")


# --- Utilidades -----------------------------------------------------------------------------------
def _serie(s) -> pd.Series:
    if isinstance(s, pd.Series):
        return s.astype(float)
    return pd.Series(np.asarray(s, dtype=float))


def _validar_n(n: int) -> int:
    n = int(n)
    if n < 1:
        raise ValueError(f"periodo invalido: {n}")
    return n


def _ohlcv(df: pd.DataFrame) -> dict[str, pd.Series]:
    """Acceso a columnas OHLCV tolerante a mayusculas/minusculas (``High``/``high``)."""
    cols = {c.lower(): c for c in df.columns}
    out = {}
    for k in ("open", "high", "low", "close", "volume"):
        if k in cols:
            out[k] = df[cols[k]].astype(float)
    return out


# --- Medias moviles -------------------------------------------------------------------------------
def sma(s, n: int) -> pd.Series:
    """Media simple de n barras; NaN en las n - 1 primeras (``pandas_ta.sma``)."""
    s, n = _serie(s), _validar_n(n)
    return s.rolling(n, min_periods=n).mean()


def wma(s, n: int) -> pd.Series:
    """Media ponderada lineal: pesos 1..n, el mas reciente pesa n; NaN en las n - 1 primeras (``pandas_ta.wma``)."""
    s, n = _serie(s), _validar_n(n)
    x = s.to_numpy(dtype=float)
    out = np.full(x.size, np.nan)
    if x.size >= n:
        w = np.arange(1, n + 1, dtype=float)
        # Ventanas deslizantes: sum(w * x[i-n+1..i]) / sum(w).
        ventanas = np.lib.stride_tricks.sliding_window_view(x, n)
        out[n - 1:] = ventanas @ w / w.sum()
    return pd.Series(out, index=s.index)


def _ewm_sembrada(s: pd.Series, n: int, alpha: float) -> pd.Series:
    """EMA recursiva ``y_t = alpha x_t + (1 - alpha) y_{t-1}`` sembrada con la SMA de los n primeros valores
    validos (posicion de la n-esima observacion valida); NaN antes de la semilla."""
    out = pd.Series(np.nan, index=s.index)
    validos = np.flatnonzero(s.notna().to_numpy())
    if validos.size < n:
        return out
    i0, isem = validos[0], validos[n - 1]
    x = s.iloc[i0:].copy()
    semilla = float(s.iloc[validos[:n]].mean())
    k = isem - i0
    x.iloc[:k] = np.nan
    x.iloc[k] = semilla
    out.iloc[i0:] = x.ewm(alpha=alpha, adjust=False).mean().to_numpy()
    out.iloc[:isem] = np.nan
    return out


def ema(s, n: int, semilla: str = "sma") -> pd.Series:
    """EMA (alpha = 2/(n+1)). ``semilla="sma"`` (defecto, ``pandas_ta.ema`` con ``presma=True`` y TA-Lib): NaN en las
    n - 1 primeras y primer valor = SMA(n). ``semilla="primer_valor"``: ``ewm(span=n, adjust=False)`` sin NaN."""
    s, n = _serie(s), _validar_n(n)
    alpha = 2.0 / (n + 1.0)
    if semilla == "sma":
        return _ewm_sembrada(s, n, alpha)
    if semilla == "primer_valor":
        return s.ewm(alpha=alpha, adjust=False).mean()
    raise ValueError(f"semilla desconocida: {semilla!r}")


def rma(s, n: int, semilla: str = "sma") -> pd.Series:
    """Media de Wilder (alpha = 1/n).

    ``semilla="sma"`` (defecto, definicion de Wilder / TA-Lib / ATR de pandas-ta): NaN en las n - 1 primeras, primer
    valor = SMA(n). ``semilla="primer_valor"``: identico a ``pandas_ta.rma`` (``ewm(alpha=1/n, adjust=False)``,
    sembrada en el primer valor, sin NaN de calentamiento)."""
    s, n = _serie(s), _validar_n(n)
    if semilla == "sma":
        return _ewm_sembrada(s, n, 1.0 / n)
    if semilla == "primer_valor":
        return s.ewm(alpha=1.0 / n, adjust=False).mean()
    raise ValueError(f"semilla desconocida: {semilla!r}; opciones {SEMILLAS_RMA}")


def media_movil(s, n: int, mamode: str = "ema") -> pd.Series:
    """Despachador de medias (``ema``, ``sma``, ``rma``, ``wma``), con la semilla por defecto de cada una."""
    if mamode == "ema":
        return ema(s, n)
    if mamode == "sma":
        return sma(s, n)
    if mamode == "rma":
        return rma(s, n)
    if mamode == "wma":
        return wma(s, n)
    raise ValueError(f"mamode desconocido: {mamode!r}; opciones {MAMODES}")


# --- Volatilidad ----------------------------------------------------------------------------------
def true_range(df: pd.DataFrame, tr_inicial: str = "hl") -> pd.Series:
    """True Range de Wilder con el cierre PREVIO. ``tr_inicial="hl"``: TR[0] = H[0] - L[0] (pandas-ta);
    ``"nan"``: TR[0] = NaN (TA-Lib)."""
    c = _ohlcv(df)
    pc = c["close"].shift(1)
    tr = pd.concat([c["high"] - c["low"], (c["high"] - pc).abs(), (c["low"] - pc).abs()], axis=1).max(axis=1)
    if tr_inicial == "nan":
        tr.iloc[:1] = np.nan
    elif tr_inicial != "hl":
        raise ValueError(f"tr_inicial desconocido: {tr_inicial!r}")
    return tr


def atr(df: pd.DataFrame, n: int = 14, semilla: str = "sma", tr_inicial: str = "hl") -> pd.Series:
    """Average True Range de Wilder = RMA(TR, n).

    Defecto = ``pandas_ta.atr`` (sin TA-Lib, ``presma=True``): primer valor en la posicion n - 1 = media de TR[0..n-1]
    con TR[0] = H - L. ``tr_inicial="nan"`` reproduce TA-Lib (primer valor en la posicion n). ``semilla="primer_valor"``
    reproduce ``pandas_ta.atr(..., presma=False)`` (sin NaN de calentamiento)."""
    n = _validar_n(n)
    return rma(true_range(df, tr_inicial), n, semilla=semilla)


def bandas_keltner(df: pd.DataFrame, n: int = 20, mult: float = 2.0, mamode: str = "ema") -> pd.DataFrame:
    """Canal de Keltner: media(close, n) +- mult x media(TR, n) con la misma ``mamode`` (``pandas_ta.kc``,
    ``tr=True``). Columnas ``kc_inf``, ``kc_media``, ``kc_sup``. Con ``mamode="rma"`` el ancho es mult x ATR de
    Wilder."""
    c = _ohlcv(df)
    base = media_movil(c["close"], n, mamode)
    banda = media_movil(true_range(df), n, mamode)
    return pd.DataFrame({"kc_inf": base - mult * banda, "kc_media": base, "kc_sup": base + mult * banda},
                        index=df.index)


def bollinger(s, n: int = 20, k: float = 2.0, ddof: int = 1) -> pd.DataFrame:
    """Bandas de Bollinger: SMA(n) +- k x desviacion estandar movil (``ddof=1`` = pandas-ta; ``ddof=0`` = Bollinger
    y TA-Lib). Columnas ``bb_inf``, ``bb_media``, ``bb_sup``, ``bb_ancho_pct`` (100 x (sup - inf) / media) y
    ``bb_pct`` ((close - inf) / (sup - inf))."""
    s, n = _serie(s), _validar_n(n)
    media = sma(s, n)
    sd = s.rolling(n, min_periods=n).std(ddof=ddof)
    inf, sup = media - k * sd, media + k * sd
    rango = (sup - inf).replace(0.0, np.nan)
    return pd.DataFrame({"bb_inf": inf, "bb_media": media, "bb_sup": sup,
                         "bb_ancho_pct": 100.0 * (sup - inf) / media, "bb_pct": (s - inf) / rango},
                        index=s.index)


# --- VWAP -----------------------------------------------------------------------------------------
def precio_tipico(df: pd.DataFrame) -> pd.Series:
    c = _ohlcv(df)
    return (c["high"] + c["low"] + c["close"]) / 3.0


def vwap_anclado(df: pd.DataFrame, desde) -> pd.Series:
    """VWAP anclado (Shannon): sum(TP x V) / sum(V) acumulado desde la primera barra con fecha >= ``desde``.

    Serie con el indice de ``df``; NaN antes del ancla (y mientras el volumen acumulado sea 0). Causal: el valor en t
    solo usa barras en [desde, t]. Su ultimo valor coincide con ``volume_liquidity.anchored_vwap(df, desde)``."""
    c = _ohlcv(df)
    idx = df.index
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    desde = pd.Timestamp(desde)
    if desde.tzinfo is not None:
        desde = desde.tz_localize(None)
    activo = np.asarray(idx >= desde)
    tp, v = precio_tipico(df).where(activo), c["volume"].where(activo)
    num, den = (tp * v).cumsum(), v.cumsum()
    return (num / den.where(den > 0)).where(activo)


def vwap_periodo(df: pd.DataFrame, ancla: str = "W") -> pd.Series:
    """VWAP que se reinicia al inicio de cada periodo calendario (``pandas_ta.vwap(anchor=...)``): ``"W"``, ``"M"``,
    ``"Q"``, ``"Y"`` (o ``"D"``: con barras diarias equivale al precio tipico de cada barra; ver el docstring del
    modulo). Requiere indice de fechas ordenado."""
    if not isinstance(df.index, pd.DatetimeIndex):
        raise TypeError("vwap_periodo requiere DatetimeIndex")
    if not df.index.is_monotonic_increasing:
        raise ValueError("vwap_periodo requiere el indice ordenado")
    c = _ohlcv(df)
    idx = df.index.tz_localize(None) if df.index.tz is not None else df.index
    grupos = idx.to_period(ancla.upper())
    wp = precio_tipico(df) * c["volume"]
    return wp.groupby(grupos).cumsum() / c["volume"].groupby(grupos).cumsum()
