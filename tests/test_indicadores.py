"""Indicadores en pandas/numpy puro verificados contra pandas-ta SIN instalarla.

Las fixtures ``tests/fixtures/indicadores_referencia_pandas_ta.json`` se generaron con pandas-ta 0.4.71b0 (sin TA-Lib)
en un entorno aislado sobre una serie sintetica (con una barra sin rango y un gap) y 160 ruedas congeladas de AAPL y XOM.
Tolerancia: 1e-9 relativa + 1e-9 absoluta (las fixtures guardan 13 cifras significativas; las diferencias observadas son
<= 1e-12 relativas) y el patron de NaN de calentamiento debe coincidir EXACTAMENTE.
"""
import json
import os

import numpy as np
import pandas as pd
import pytest

from src.levels import indicadores as ind
from src.levels import volume_liquidity as vl

RUTA = os.path.join(os.path.dirname(__file__), "fixtures", "indicadores_referencia_pandas_ta.json")
RTOL, ATOL = 1e-9, 1e-9

with open(RUTA, encoding="utf-8") as _f:
    FIX = json.load(_f)
CASOS = sorted(FIX["casos"])


def _df(caso: str) -> pd.DataFrame:
    c = FIX["casos"][caso]
    return pd.DataFrame({k.capitalize(): c[k] for k in ("open", "high", "low", "close", "volume")},
                        index=pd.to_datetime(c["index"]))


def _arr(x) -> np.ndarray:
    return np.array([np.nan if v is None else v for v in x], dtype=float)


def _igual(serie: pd.Series, esperado, idx=None):
    a, b = np.asarray(serie, dtype=float), _arr(esperado)
    assert a.shape == b.shape
    assert np.array_equal(np.isnan(a), np.isnan(b)), "patron de NaN (calentamiento) distinto de pandas-ta"
    np.testing.assert_allclose(a[~np.isnan(b)], b[~np.isnan(b)], rtol=RTOL, atol=ATOL)
    if idx is not None:
        assert serie.index.equals(idx)


def test_fixture_documentada():
    assert "pandas-ta" in FIX["meta"]["referencia"]
    assert set(CASOS) == {"AAPL", "XOM", "sintetico"}


@pytest.mark.parametrize("caso", CASOS)
@pytest.mark.parametrize("n", [10, 30])
def test_sma_wma(caso, n):
    df = _df(caso)
    e = FIX["casos"][caso]["esperado"]
    _igual(ind.sma(df["Close"], n), e[f"sma_{n}"], df.index)
    _igual(ind.wma(df["Close"], n), e[f"wma_{n}"], df.index)


@pytest.mark.parametrize("caso", CASOS)
def test_ema(caso):
    df = _df(caso)
    e = FIX["casos"][caso]["esperado"]
    for n in (10, 20):
        _igual(ind.ema(df["Close"], n), e[f"ema_{n}"], df.index)  # presma=True (semilla SMA, NaN n-1)
    _igual(ind.ema(df["Close"], 20, semilla="primer_valor"), e["ema_20_presma_false"], df.index)


@pytest.mark.parametrize("caso", CASOS)
def test_rma_convencion_pandas_ta(caso):
    """``pandas_ta.rma`` = ewm(alpha=1/n, adjust=False) sembrada en el primer valor, sin NaN."""
    df = _df(caso)
    _igual(ind.rma(df["Close"], 14, semilla="primer_valor"), FIX["casos"][caso]["esperado"]["rma_14"], df.index)


@pytest.mark.parametrize("caso", CASOS)
def test_true_range_y_atr(caso):
    df = _df(caso)
    e = FIX["casos"][caso]["esperado"]
    _igual(ind.true_range(df), e["true_range"], df.index)
    _igual(ind.true_range(df, "nan"), e["true_range_prenan"], df.index)
    _igual(ind.atr(df, 14), e["atr_14"], df.index)                                   # presma=True (Wilder)
    _igual(ind.atr(df, 14, semilla="primer_valor"), e["atr_14_presma_false"], df.index)


@pytest.mark.parametrize("caso", CASOS)
@pytest.mark.parametrize("mamode", ["ema", "sma"])
def test_keltner(caso, mamode):
    df = _df(caso)
    e = FIX["casos"][caso]["esperado"][f"kc_20_2_{mamode}"]
    k = ind.bandas_keltner(df, 20, 2.0, mamode)
    assert list(k.columns) == ["kc_inf", "kc_media", "kc_sup"]
    _igual(k["kc_inf"], e["inf"], df.index)
    _igual(k["kc_media"], e["media"])
    _igual(k["kc_sup"], e["sup"])


@pytest.mark.parametrize("caso", CASOS)
@pytest.mark.parametrize("ddof", [1, 0])
def test_bollinger(caso, ddof):
    df = _df(caso)
    e = FIX["casos"][caso]["esperado"][f"bb_20_2_ddof{ddof}"]
    b = ind.bollinger(df["Close"], 20, 2.0, ddof=ddof)
    for col, clave in [("bb_inf", "inf"), ("bb_media", "media"), ("bb_sup", "sup"), ("bb_ancho_pct", "ancho_pct"),
                       ("bb_pct", "pct")]:
        _igual(b[col], e[clave], df.index)


@pytest.mark.parametrize("caso", CASOS)
def test_vwap_periodo_y_anclado(caso):
    df = _df(caso)
    e = FIX["casos"][caso]["esperado"]
    for a in ("D", "W", "M"):
        _igual(ind.vwap_periodo(df, a), e[f"vwap_{a}"], df.index)
    # En datos diarios el VWAP de sesion ("D") es el precio tipico de la barra.
    np.testing.assert_allclose(ind.vwap_periodo(df, "D"), ind.precio_tipico(df), rtol=1e-12)
    desde = e["vwap_anclado"]["desde"]
    va = ind.vwap_anclado(df, desde)
    _igual(va, e["vwap_anclado"]["valores"], df.index)
    # Coherencia con la implementacion historica del repo (ultimo valor = anchored_vwap).
    assert va.iloc[-1] == pytest.approx(vl.anchored_vwap(df, desde), rel=1e-12)


# --- Convenciones no cubiertas por pandas-ta (referencias independientes) ----------------------------------
def _wilder_lazo(x: np.ndarray, n: int, inicio: int) -> np.ndarray:
    """Recurrencia de Wilder escrita a mano: semilla = media de x[inicio:inicio+n]; y_t = (y_{t-1}(n-1) + x_t)/n."""
    out = np.full(x.size, np.nan)
    k = inicio + n - 1
    out[k] = x[inicio:k + 1].mean()
    for t in range(k + 1, x.size):
        out[t] = (out[t - 1] * (n - 1) + x[t]) / n
    return out


@pytest.mark.parametrize("caso", CASOS)
def test_atr_convencion_talib_y_wilder(caso):
    """``tr_inicial="nan"``: TA-Lib (descarta TR[0]; primer ATR en la posicion n = media de TR[1..n])."""
    df = _df(caso)
    tr = ind.true_range(df).to_numpy()
    np.testing.assert_allclose(ind.atr(df, 14, tr_inicial="nan"), _wilder_lazo(tr, 14, 1), rtol=1e-12)
    np.testing.assert_allclose(ind.atr(df, 14), _wilder_lazo(tr, 14, 0), rtol=1e-12)
    a = ind.atr(df, 14, tr_inicial="nan")
    assert a.iloc[:14].isna().all() and not np.isnan(a.iloc[14])


def test_semillas_rma_convergen():
    """La semilla solo afecta al arranque: la diferencia decae como (1 - 1/n)^t."""
    rng = np.random.default_rng(1)
    s = pd.Series(10 + rng.normal(0, 1, 600).cumsum() * 0.1)
    a, b = ind.rma(s, 14), ind.rma(s, 14, semilla="primer_valor")
    assert a.iloc[:13].isna().all() and not b.isna().any()
    rel = ((a - b).abs() / b.abs()).to_numpy()
    assert rel[100] < 1e-2 and rel[-1] < 1e-9


def test_atr_semanal_historico_equivale_a_semilla_primer_valor(df_sintetico):
    """``volume_liquidity.atr_estructural_semanal`` = ATR(14) de Wilder sembrado en el primer TR sobre velas 1W."""
    w = vl.a_semanal(df_sintetico)
    esperado = ind.atr(w, 14, semilla="primer_valor").iloc[-1]
    assert vl.atr_estructural_semanal(df_sintetico) == pytest.approx(esperado, rel=1e-12)


def test_causalidad_e_indices():
    """Alterar el futuro no cambia ningun valor pasado y el indice se preserva."""
    df = _df("sintetico")
    corte = 180
    df2 = df.copy()
    df2.iloc[corte:, :4] *= 1.7
    df2.iloc[corte:, 4] *= 3.0
    funciones = {
        "sma": lambda d: ind.sma(d["Close"], 20), "wma": lambda d: ind.wma(d["Close"], 20),
        "ema": lambda d: ind.ema(d["Close"], 20), "rma": lambda d: ind.rma(d["Close"], 14),
        "atr": lambda d: ind.atr(d, 14), "kc": lambda d: ind.bandas_keltner(d, 20, 2.0),
        "bb": lambda d: ind.bollinger(d["Close"], 20, 2.0),
        "vwap_anclado": lambda d: ind.vwap_anclado(d, "2025-03-03"), "vwap_W": lambda d: ind.vwap_periodo(d, "W"),
    }
    for nombre, f in funciones.items():
        a, b = f(df), f(df2)
        assert a.index.equals(df.index), nombre
        pd.testing.assert_index_equal(a.index, b.index)
        np.testing.assert_array_equal(np.asarray(a)[:corte], np.asarray(b)[:corte], err_msg=nombre)


def test_vwap_anclado_nan_antes_del_ancla_y_tz():
    df = _df("XOM")
    desde = df.index[50]
    va = ind.vwap_anclado(df, desde)
    assert va.iloc[:50].isna().all() and va.iloc[50:].notna().all()
    assert va.iloc[50] == pytest.approx(ind.precio_tipico(df).iloc[50])
    dtz = df.tz_localize("America/New_York")
    np.testing.assert_allclose(ind.vwap_anclado(dtz, desde).to_numpy(), va.to_numpy(), equal_nan=True)


def test_entradas_invalidas():
    s = pd.Series([1.0, 2.0, 3.0])
    with pytest.raises(ValueError):
        ind.sma(s, 0)
    with pytest.raises(ValueError):
        ind.rma(s, 2, semilla="otra")
    with pytest.raises(ValueError):
        ind.media_movil(s, 2, "kama")
    assert ind.wma(s, 5).isna().all() and ind.ema(s, 5).isna().all()
