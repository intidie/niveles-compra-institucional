"""Las versiones rapidas del motor de zonas dan EXACTAMENTE (bit a bit) lo mismo que las originales.

Las implementaciones de referencia (bucle por vela, resample de pandas, scipy) viven aqui: si una optimizacion cambiara un
solo bit de un nivel, estos tests fallan."""
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest
from scipy.ndimage import gaussian_filter1d as gf_scipy
from scipy.signal import find_peaks as fp_scipy

from src.levels import senal
from src.levels import volume_liquidity as vl
from src.validation import backtest_ranges as br


def _precios(rng, n, inicio="2015-01-02", vol_float=False, tz=None):
    """OHLCV sintetico con festivos (dias que faltan) y alguna vela sin rango."""
    c = 50 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, n)))
    o = c * (1 + rng.normal(0, 0.008, n))
    h, l = np.maximum(o, c) * (1 + rng.random(n) * 0.02), np.minimum(o, c) * (1 - rng.random(n) * 0.02)
    planas = rng.random(n) < 0.01
    h[planas] = l[planas] = o[planas] = c[planas]
    v = rng.integers(1, 10 ** 9, n)
    ix = pd.bdate_range(inicio, periods=int(n * 1.05) + 5, tz=tz)
    ix = ix[np.sort(rng.choice(len(ix), n, replace=False))]
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": v.astype(float) if vol_float else v}, index=ix)


def _histograma_original(lows, highs, vols, lo_g, paso, n, reparto):
    hist = np.zeros(n)
    for l, h, v in zip(lows, highs, vols):
        i0 = min(int((l - lo_g) // paso), n - 1)
        i1 = min(int((h - lo_g) // paso), n - 1)
        if reparto == "bins" or h <= l or i0 == i1:
            hist[i0:i1 + 1] += v / (i1 - i0 + 1)
            continue
        bordes = lo_g + paso * np.arange(i0, i1 + 2)
        solape = np.clip(np.minimum(bordes[1:], h) - np.maximum(bordes[:-1], l), 0.0, None)
        if solape.sum() <= 0:
            hist[i0:i1 + 1] += v / (i1 - i0 + 1)
        else:
            hist[i0:i1 + 1] += v * solape / solape.sum()
    return hist


@pytest.mark.parametrize("reparto", vl.REPARTOS)
def test_histograma_identico_al_bucle_original(reparto):
    rng = np.random.default_rng(1)
    for k in range(60):
        df = _precios(rng, int(rng.integers(1, 900)), vol_float=bool(k % 2))
        l, h, v = df["Low"].values, df["High"].values, df["Volume"].values
        lo = float(l.min())
        paso = float((h.max() - lo) / rng.integers(3, 500)) or 0.1
        n = max(int(np.ceil((h.max() - lo) / paso)), 10)
        a, b = _histograma_original(l, h, v, lo, paso, n, reparto), vl.histograma_volumen(l, h, v, lo, paso, n, reparto)
        assert a.tobytes() == b.tobytes()


def test_gaussiano_identico_a_scipy():
    rng = np.random.default_rng(2)
    for _ in range(400):
        x = rng.random(int(rng.integers(10, 700))) * 10 ** rng.integers(0, 10)
        for sigma in (1.5, 2.0):
            assert senal.gaussian_filter1d(x, sigma).tobytes() == gf_scipy(x, sigma).tobytes()


def test_find_peaks_identico_a_scipy():
    rng = np.random.default_rng(3)
    for k in range(1500):
        n = int(rng.integers(1, 300))
        x = rng.integers(0, 6, n).astype(float) if k % 2 else gf_scipy(rng.random(n), 2.0)   # con mesetas / suave
        prom = float(rng.random() * (3 if k % 2 else 0.3))
        p1, d1 = fp_scipy(x, prominence=prom)
        p2, d2 = senal.find_peaks(x, prominence=prom)
        assert p1.tolist() == p2.tolist() and d1["prominences"].tobytes() == d2["prominences"].tobytes()


def test_semanal_y_atr_identicos_a_pandas():
    rng = np.random.default_rng(4)
    for k in range(80):
        df = _precios(rng, int(rng.integers(1, 1500)), vol_float=bool(k % 2), tz="America/New_York" if k % 3 == 0 else None)
        d = vl._normalizar(df)
        ref, w = vl._semanal_pandas(d), vl.a_semanal(df)
        pd.testing.assert_frame_equal(ref, w, check_exact=True, check_freq=False)
        if len(w) >= vl.ATR_PERIODO_SEMANAL:
            pc = ref["Close"].shift(1)
            tr = pd.concat([ref["High"] - ref["Low"], (ref["High"] - pc).abs(), (ref["Low"] - pc).abs()], axis=1).max(axis=1)
            esperado = tr.ewm(alpha=1.0 / 14, adjust=False, min_periods=14).mean().dropna().iloc[-1]
            assert vl.atr_estructural_semanal(df) == float(esperado)


def test_semanal_con_volumen_fraccionario_usa_pandas():
    df = _precios(np.random.default_rng(5), 200, vol_float=True)
    df["Volume"] += 0.3
    pd.testing.assert_frame_equal(vl._semanal_pandas(vl._normalizar(df)), vl.a_semanal(df), check_exact=True)


def test_normalizar_camino_rapido_no_cambia_nada():
    df = _precios(np.random.default_rng(6), 300)
    lento = df[vl.COLUMNAS_OHLCV].apply(pd.to_numeric, errors="coerce").dropna().sort_index()
    assert vl._ya_normalizado(df)
    pd.testing.assert_frame_equal(lento, vl._normalizar(df.assign(Extra=1)), check_exact=True, check_freq=False)
    con_nan = df.copy()
    con_nan.loc[con_nan.index[5], "Close"] = np.nan
    assert not vl._ya_normalizado(con_nan) and len(vl._normalizar(con_nan)) == 299
    assert not vl._ya_normalizado(df.iloc[::-1]) and vl._normalizar(df.iloc[::-1]).index.is_monotonic_increasing
    copia = vl._normalizar(df)
    copia.iloc[0, 0] = -1.0
    assert df.iloc[0, 0] != -1.0     # sigue devolviendo una copia


def test_swing_lows_identicos_al_bucle_original():
    df = _precios(np.random.default_rng(7), 1500)
    lows, n = vl.a_semanal(df)["Low"].values, vl.OB_SWING_SEMANAL
    ref = [float(lows[i]) for i in range(n, len(lows) - n) if lows[i] == lows[i - n:i + n + 1].min()]
    assert ref and br.swing_lows_semanales(df) == ref
    assert br.swing_lows_semanales(df.iloc[:40]) == []


def test_calcular_una_accion_no_carga_scipy():
    """Memoria: scipy (~47 MB y ~1.5 s por proceso) solo se usa en la calibracion sin conexion."""
    cod = ("import sys, numpy as np, pandas as pd, main;"
           "from src.validation import backtest_ranges as br, scoring;"
           "ix = pd.bdate_range('2018-01-01', periods=900); c = 50 + np.cumsum(np.sin(np.arange(900) / 9.0));"
           "df = pd.DataFrame({'Open': c, 'High': c + 1, 'Low': c - 1, 'Close': c, 'Volume': 1000}, index=ix);"
           "br.calcular_zonas_pit(df); assert 'scipy' not in sys.modules, 'scipy cargado'")
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", cod], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
