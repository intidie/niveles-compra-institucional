"""Auditoria del perfil de volumen (``volume_liquidity.volume_profile``) contra el estandar y contra srl-python-indicators.

* Estandar (Steidlmayer / Dalton, CBOT): POC = bin de mayor volumen; Value Area = expansion desde el POC anadiendo el
  lado adyacente con mas volumen hasta reunir el 70 % del total; el volumen de cada vela se distribuye en su rango.
* Referencia de terceros: srlcarlg/srl-python-indicators (Apache-2.0), ``VolumeProfile._create_vp`` ejecutado en un
  entorno aislado; resultados congelados en ``tests/fixtures/perfil_volumen_referencia_srl.json`` (sintetico bimodal de
  150 ruedas y 252 ruedas de AAPL). srl NO calcula un Value Area de Dalton (usa una "banda simetrica" del 61.8-70 % del
  ancho de cada campana) y su distribucion uniforme asigna volumen/(High-Low) a cada NIVEL de precio contenido en la vela
  (no conserva el volumen: sobrepondera velas estrechas y omite las que no contienen ningun nivel) y etiqueta cada fila
  con el nivel inferior (tras descartar su primera fila). Por eso se compara el POC con tolerancia de 1 bin y la forma del
  perfil por correlacion, no valor a valor.
* Las convenciones del repo (POC/VA sobre histograma suavizado, reparto "bins") son las HISTORICAS con las que se
  calibraron las zonas; aqui se fijan con un test de regresion y la variante estandar queda disponible por parametro.
"""
import json
import os

import numpy as np
import pandas as pd
import pytest

from src.levels import volume_liquidity as vl

RUTA = os.path.join(os.path.dirname(__file__), "fixtures", "perfil_volumen_referencia_srl.json")
with open(RUTA, encoding="utf-8") as _f:
    SRL = json.load(_f)


def _df(caso):
    c = SRL["casos"][caso]
    return pd.DataFrame({k.capitalize(): c[k] for k in ("open", "high", "low", "close", "volume")},
                        index=pd.to_datetime(c["index"]))


def _puntual(precios_vol, inicio="2024-01-01"):
    """Velas sin rango (O = H = L = C): el histograma es exactamente conocido."""
    p = np.array([x[0] for x in precios_vol], float)
    v = np.array([x[1] for x in precios_vol], float)
    return pd.DataFrame({"Open": p, "High": p, "Low": p, "Close": p, "Volume": v},
                        index=pd.bdate_range(inicio, periods=len(p)))


# --- Estandar Dalton con histograma conocido -----------------------------------------------------------
# bins de ancho 1 desde 100.5: volumenes [5, 10, 20, 40, 25, 15, 5, 3, 0, 0] (n minimo = 10 bins); total 123, 70 % = 86.1
# POC = bin 3 (centro 104.0). Expansion: +25 (arriba, 65) -> +20 (abajo, 85) -> +15 (arriba, 100 >= 86.1).
# VA = bins 2..5 -> VAL = 102.5, VAH = 106.5.
HIST_MANUAL = [(100.5, 5), (101.5, 10), (102.5, 20), (103.5, 40), (104.5, 25), (105.5, 15), (106.5, 5), (107.5, 3)]


def test_poc_y_value_area_estandar_dalton():
    df = _puntual(HIST_MANUAL)
    vp = vl.volume_profile(df, anios=50, atr=1.0 / vl.BIN_ATR_FRAC, suavizar_poc_va=False)
    assert vp["bin"] == pytest.approx(1.0)
    assert vp["poc"] == pytest.approx(104.0)
    assert (vp["val"], vp["vah"]) == (pytest.approx(102.5), pytest.approx(106.5))
    # El POC/VA crudo se publica siempre, tambien con la convencion historica (suavizada).
    vs = vl.volume_profile(df, anios=50, atr=1.0 / vl.BIN_ATR_FRAC)
    assert (vs["poc_crudo"], vs["val_crudo"], vs["vah_crudo"]) == (pytest.approx(104.0), pytest.approx(102.5),
                                                                  pytest.approx(106.5))
    assert vs["suavizar_poc_va"] is True and vs["reparto"] == "bins"


def _va_referencia(h, pct=0.70):
    """Implementacion independiente (bucle explicito) del Value Area de una fila."""
    h = list(map(float, h))
    i = max(range(len(h)), key=lambda k: (h[k], -k))
    lo = hi = i
    acum, total = h[i], sum(h)
    while acum < pct * total and (lo > 0 or hi < len(h) - 1):
        arriba = h[hi + 1] if hi + 1 < len(h) else None
        abajo = h[lo - 1] if lo > 0 else None
        if abajo is None or (arriba is not None and arriba >= abajo):
            hi += 1
            acum += h[hi]
        else:
            lo -= 1
            acum += h[lo]
    return lo, hi


def test_value_area_contra_implementacion_independiente():
    rng = np.random.default_rng(3)
    for _ in range(300):
        h = rng.integers(0, 50, rng.integers(3, 40)).astype(float)
        if h.sum() == 0:
            continue
        assert vl.value_area(h) == _va_referencia(h)
        a, b = vl.value_area(h)
        assert h[a:b + 1].sum() >= 0.70 * h.sum() - 1e-9
        assert a <= int(np.argmax(h)) <= b


@pytest.mark.parametrize("reparto", ["bins", "solape"])
def test_histograma_conserva_volumen(reparto):
    df = _df("AAPL_1a")
    lo, paso = float(df["Low"].min()), 2.0
    n = int(np.ceil((df["High"].max() - lo) / paso))
    h = vl.histograma_volumen(df["Low"].values, df["High"].values, df["Volume"].values, lo, paso, n, reparto)
    assert h.sum() == pytest.approx(df["Volume"].sum(), rel=1e-12)
    assert (h >= 0).all()


def test_reparto_bins_frente_a_solape():
    """Vela [0.5, 2.0] con bins de ancho 1 desde 0: 'bins' da 1/2-1/2; 'solape' da 1/3-2/3 (uniforme exacto)."""
    l, h, v = np.array([0.5]), np.array([2.0 - 1e-12]), np.array([300.0])
    hb = vl.histograma_volumen(l, h, v, 0.0, 1.0, 3, "bins")
    hs = vl.histograma_volumen(l, h, v, 0.0, 1.0, 3, "solape")
    np.testing.assert_allclose(hb, [150.0, 150.0, 0.0])
    np.testing.assert_allclose(hs, [100.0, 200.0, 0.0], rtol=1e-9)
    with pytest.raises(ValueError):
        vl.histograma_volumen(l, h, v, 0.0, 1.0, 3, "otro")


# --- Contra srl-python-indicators ----------------------------------------------------------------------------
@pytest.mark.parametrize("caso", ["sintetico", "AAPL_1a"])
@pytest.mark.parametrize("reparto", ["bins", "solape"])
def test_poc_coincide_con_srl_en_un_bin(caso, reparto):
    df = _df(caso)
    rh = SRL["casos"][caso]["row_height"]
    vp = vl.volume_profile(df, anios=50, atr=rh / vl.BIN_ATR_FRAC, reparto=reparto)
    s = SRL["casos"][caso]["srl"]["Uniform_Distribution"]
    nivel_srl = s["poc"] + rh  # srl etiqueta la fila con el nivel inferior
    assert abs(vp["poc_crudo"] - nivel_srl) <= rh * (0.5 + 1e-9) + rh, (vp["poc_crudo"], nivel_srl)


@pytest.mark.parametrize("caso,corr_min", [("sintetico", 0.85), ("AAPL_1a", 0.85)])
def test_forma_del_perfil_similar_a_srl(caso, corr_min):
    """Re-agrupando los niveles de srl en los bins del repo, los perfiles correlacionan (no son identicos por la
    distribucion no conservativa de srl)."""
    df = _df(caso)
    rh = SRL["casos"][caso]["row_height"]
    lo = float(df["Low"].min())
    n = max(int(np.ceil((df["High"].max() - lo) / rh)), 10)
    h = vl.histograma_volumen(df["Low"].values, df["High"].values, df["Volume"].values, lo, rh, n, "solape")
    s = SRL["casos"][caso]["srl"]["Uniform_Distribution"]
    hs = np.zeros(n)
    for p, v in zip(s["precios"], s["volumen"]):
        k = int((p + rh - lo) // rh)
        if 0 <= k < n:
            hs[k] += v
    assert np.corrcoef(h, hs)[0, 1] >= corr_min


# --- Regresion: convencion historica (zonas calibradas) -------------------------------------------------------
# Valores obtenidos con el codigo de HEAD 16464c7 (antes de parametrizar) y verificados identicos tras el cambio.
REGRESION = {
    "sintetico": {"poc": 100.1726677346826, "val": 96.70595718065032, "vah": 103.6393782887149,
                  "hvn": [(96.70595718065032, 100.1726677346826, 102.86899816559661)]},
    "AAPL_1a": {"poc": 271.1904396560409, "val": 245.9414425563192, "vah": 320.0051673821694,
                "hvn": [(242.57490960968966, 271.1904396560409, 353.67049684846495)]},
}


@pytest.mark.parametrize("caso", sorted(REGRESION))
def test_regresion_convencion_historica(caso):
    vp = vl.volume_profile(_df(caso))
    r = REGRESION[caso]
    assert vp["poc"] == pytest.approx(r["poc"], rel=1e-12)
    assert vp["val"] == pytest.approx(r["val"], rel=1e-12)
    assert vp["vah"] == pytest.approx(r["vah"], rel=1e-12)
    assert [(h["lo"], h["precio"], h["hi"]) for h in vp["hvn"]] == [pytest.approx(x, rel=1e-12) for x in r["hvn"]]


def test_suavizado_puede_desplazar_el_poc():
    """Discrepancia documentada: con dos nodos, uno alto y estrecho y otro algo mas bajo pero ancho, el POC crudo
    (estandar) esta en el nodo estrecho y el suavizado se va al ancho."""
    filas = [(100.5, 60)] + [(104.5 + k, 45) for k in range(4)]
    df = _puntual(filas)
    vp = vl.volume_profile(df, anios=50, atr=1.0 / vl.BIN_ATR_FRAC)
    assert vp["poc_crudo"] == pytest.approx(101.0)
    assert vp["poc"] > 104.0
    assert vl.volume_profile(df, anios=50, atr=1.0 / vl.BIN_ATR_FRAC, suavizar_poc_va=False)["poc"] == \
        pytest.approx(101.0)
