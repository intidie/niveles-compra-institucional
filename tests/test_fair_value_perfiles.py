"""Ronda de perfiles: DCF con multiplo de salida, consenso forward, WACC de mercado, enrutador por sector, modelos nuevos (EV/FCF,
P/S, P/FFO, retorno en exceso), normalizacion de capex y filtro de +-80 % sobre la mediana. Casos a mano; sin red."""
import math

import numpy as np
import pandas as pd
import pytest

from src.levels import fair_value as fv
from src.levels.fair_value import EntradasValoracion as Ent
from src.levels.fair_value import ParametrosValoracion as Par


@pytest.fixture(autouse=True)
def _aislado(monkeypatch, tmp_path):
    monkeypatch.setenv("NIVELES_DATA_DIR", str(tmp_path / "datos"))
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setattr(fv, "obtener_rf", lambda *a, **k: None)
    monkeypatch.setattr(fv, "_descargar_fx", lambda par: None)
    monkeypatch.setattr(fv, "_FX_MEM", {})


def ent(**kw):
    base = dict(ticker="T", precio=100.0, acciones_diluidas=10.0, caja=0.0, deuda_total=0.0, tasa_impositiva=0.25)
    base.update(kw)
    return Ent(**base)


def modelo(e, id_, params=None, esc="medio"):
    return next(m for m in fv.calcular_modelos(e, params, esc) if m["id"] == id_)


def px(e, id_, params=None, esc="medio"):
    return modelo(e, id_, params, esc)["precio_estimado"]


# ============================================================================== ids y contrato
def test_ids_nuevos_al_final_y_familias():
    ids = list(fv.IDS_MODELOS)
    assert ids[:16] == ["dcf_5y_fcf", "dcf_10y_fcf", "dcf_5y_ebitda", "dcf_10y_ebitda", "dcf_5y_revenue", "dcf_10y_revenue", "pe",
                        "ev_ebitda", "ev_revenue", "pb", "p_fcf", "ddm", "epv", "graham", "lynch", "ev_ocf"]
    assert ids[16:] == ["dcf_5y_ebitda_exit", "dcf_10y_ebitda_exit", "dcf_10y_revenue_exit", "ev_fcf", "p_s", "p_ffo", "exceso_retorno"]
    fam = {i: fv._META[i][2] for i in ids}
    assert [fam[i] for i in ids[16:]] == ["DCF", "DCF", "DCF", "Múltiplos", "Múltiplos", "Múltiplos", "Valor"]
    assert "ev_fcf" in fv.MODELOS_NO_FINANCIERAS and all(k in fv.RANGOS_MULTIPLOS for k in ("ev_fcf", "p_s", "p_ffo"))


# ============================================================================== WACC de mercado
def test_wacc_capm_de_mercado_constantes_y_beta_acotada():
    assert (fv.RF_DEFECTO, fv.ERP_DEFECTO, fv.BETA_MIN, fv.BETA_MAX) == (0.042, 0.0475, 0.65, 1.85)
    assert (fv.WACC_MIN, fv.WACC_MAX, fv.WACC_PESIMISTA_MIN, fv.WACC_PESIMISTA_SPREAD) == (0.07, 0.135, 0.11, 0.02)
    # beta_raw 1.2 -> Blume 2/3*1.2+1/3 = 1.1333 ; ke = 4.2 % + 1.1333*4.75 % = 9.5833 % ; sin deuda WACC = ke
    t = fv.calcular_tasas(ent(beta=1.2), Par())
    assert t["rf"] == 0.042 and t["erp"] == 0.0475 and t["beta"] == pytest.approx(1.133333, abs=1e-6)
    assert t["ke"] == pytest.approx(0.042 + (2 / 3 * 1.2 + 1 / 3) * 0.0475) and t["wacc"] == pytest.approx(t["ke"])
    # beta de Blume acotada a [0.65, 1.85]
    assert fv.calcular_tasas(ent(beta=3.0), Par())["beta"] == 1.85 and fv.calcular_tasas(ent(beta=0.1), Par())["beta"] == 0.65
    # WACC Medio acotado a [7 %, 13.5 %] y Pesimista = Medio + 200 pb con minimo 11 %
    assert fv.calcular_tasas(ent(beta=3.0), Par(rf=0.08))["wacc"] == 0.135
    assert fv.calcular_tasas(ent(beta=0.65), Par(rf=0.02, erp=0.03))["wacc"] == 0.07
    assert fv.calcular_tasas(ent(beta=1.0), Par(wacc=0.08), "pesimista")["wacc"] == 0.11
    assert fv.calcular_tasas(ent(beta=1.0), Par(wacc=0.12), "pesimista")["wacc"] == pytest.approx(0.14)


# ============================================================================== DCF con multiplo de salida
def _exit_ebitda_a_mano(n, g, w, c=0.75, e0=200.0, m_salida=None, neto=0.0, acc=10.0):
    eb = [e0 * (1 + g) ** t for t in range(1, n + 1)]
    flujos = [c * x for x in eb]
    vp = sum(f / (1 + w) ** (t - 0.5) for t, f in enumerate(flujos, 1))
    m = m_salida if m_salida is not None else c * (1 + g) / (w - g)
    return (vp + eb[-1] * m / (1 + w) ** n + neto) / acc          # TV al FINAL del anio N: (1+w)^-N


def test_dcf_exit_ebitda_mitad_de_anio_y_tv_al_final_del_anio_n():
    # EBITDA 200 sin D&A ni capex ni historia: conversion FCFF/EBITDA = 1 - 25 % = 0.75 ; crecimiento = g = 2 % ; WACC 10 %.
    # Multiplo implicito = 0.75*1.02/0.08 = 9.5625x (dentro de [8, 28]) ; sin multiplo propio ni sector => M = M_impl.
    e = ent(ebitda_ltm=200.0, da_ltm=0.0, capex_ltm=0.0)
    p = Par(wacc=0.10, g=0.02)
    assert px(e, "dcf_5y_ebitda_exit", p) == pytest.approx(_exit_ebitda_a_mano(5, 0.02, 0.10), rel=1e-12)
    assert px(e, "dcf_10y_ebitda_exit", p) == pytest.approx(_exit_ebitda_a_mano(10, 0.02, 0.10), rel=1e-12)
    m = modelo(e, "dcf_10y_ebitda_exit", p)
    assert m["multiplo_salida"] == pytest.approx(9.5625) and m["horizonte"] == 10
    # descontar el TV en N-0.5 (como Gordon) daria un valor mayor: el multiplo valora una venta en N
    mal = (_exit_ebitda_a_mano(10, 0.02, 0.10) * 10 - 200 * 1.02 ** 10 * 9.5625 / 1.1 ** 10 + 200 * 1.02 ** 10 * 9.5625 / 1.1 ** 9.5) / 10
    assert mal > px(e, "dcf_10y_ebitda_exit", p)


def test_multiplo_de_salida_mezcla_empresa_sector_e_implicito_y_rango():
    e = ent(ebitda_ltm=200.0, da_ltm=0.0, capex_ltm=0.0)
    p = Par(wacc=0.10, g=0.02, ev_ebitda_objetivo=12.0)       # multiplo normalizado de empresa/sector = 12x
    m = modelo(e, "dcf_5y_ebitda_exit", p)
    assert m["multiplo_salida"] == pytest.approx(0.5 * 12.0 + 0.5 * 9.5625)
    assert px(e, "dcf_5y_ebitda_exit", p) == pytest.approx(_exit_ebitda_a_mano(5, 0.02, 0.10, m_salida=10.78125), rel=1e-12)
    # Pesimista: compresion -15 % sobre el multiplo normalizado y WACC/g propios
    mp = modelo(e, "dcf_5y_ebitda_exit", p, "pesimista")
    tp = fv.calcular_tasas(e, p, "pesimista")
    assert mp["multiplo_salida"] == pytest.approx(0.5 * 12.0 * 0.85 + 0.5 * 0.75 * (1 + tp["g"]) / (tp["wacc"] - tp["g"]))
    # rangos: 8x piso y 28x techo
    bajo = modelo(ent(ebitda_ltm=200.0, da_ltm=0.0, capex_ltm=100.0), "dcf_5y_ebitda_exit", Par(wacc=0.10, g=0.02))   # conversion 0.25 -> M_impl 3.2x
    assert bajo["multiplo_salida"] == fv.EXIT_EV_EBITDA_RANGO[0] == 8.0
    alto = modelo(e, "dcf_5y_ebitda_exit", Par(wacc=0.10, g=0.02, ev_ebitda_objetivo=60.0))
    assert alto["multiplo_salida"] <= fv.EXIT_EV_EBITDA_RANGO[1] == 28.0


def test_dcf_exit_ingresos_margen_alto_admite_multiplo_mayor():
    p = Par(wacc=0.10, g=0.02)
    e = ent(ingresos_ltm=1000.0, fcf_ltm=100.0)               # margen FCF 10 % -> M_impl = 0.1*1.02/0.08 = 1.275x
    m = modelo(e, "dcf_10y_revenue_exit", p)
    assert m["multiplo_salida"] == pytest.approx(1.275)
    rev = [1000.0 * 1.02 ** t for t in range(1, 11)]
    vp = sum(0.10 * r / 1.1 ** (t - 0.5) for t, r in enumerate(rev, 1))
    assert m["precio_estimado"] == pytest.approx((vp + rev[-1] * 1.275 / 1.1 ** 10) / 10, rel=1e-12)
    alto = modelo(ent(ingresos_ltm=1000.0, fcf_ltm=400.0), "dcf_10y_revenue_exit", p)       # margen 40 % (< tope 55 %)
    assert alto["multiplo_salida"] == pytest.approx(0.4 * 1.02 / 0.08) and alto["multiplo_salida"] == pytest.approx(4 * m["multiplo_salida"])
    assert fv.EXIT_EV_REVENUE_RANGO == (0.5, 15.0)


def test_los_dcf_de_perpetuidad_no_cambian_y_conviven():
    e = ent(fcf_ltm=100.0)
    p = Par(wacc=0.10, g=0.02)
    assert px(e, "dcf_5y_fcf", p) == pytest.approx(127.5 * 1.1 ** 0.5, rel=1e-12)
    assert not modelo(e, "dcf_10y_ebitda_exit", p)["aplicable"]           # sin EBITDA


# ============================================================================== consenso forward
def test_trayectoria_con_consenso_converge_linealmente_a_g_terminal():
    assert fv._trayectoria_consenso([0.20, 0.10], 0.03, 5) == pytest.approx([0.20, 0.10, 0.10 - 0.07 / 3, 0.10 - 0.14 / 3, 0.03])
    t10 = fv._trayectoria_consenso([0.20, 0.10], 0.03, 10)
    assert t10[:2] == [0.20, 0.10] and t10[-1] == pytest.approx(0.03) and all(a > b for a, b in zip(t10[1:], t10[2:]))
    assert fv._trayectoria_consenso([0.15], 0.03, 5) == pytest.approx([0.15, 0.12, 0.09, 0.06, 0.03])      # un solo ano de consenso


def test_dcf_usa_el_consenso_en_los_primeros_anios_y_cae_a_la_fundamental_sin_el():
    p = Par(wacc=0.10, g=0.03)
    e = ent(fcf_ltm=100.0, consenso_ben=[0.20, 0.10])
    tray = fv._trayectoria_consenso([0.20, 0.10], 0.03, 5)
    f, flujos = 100.0, []
    for g_ in tray:
        f *= 1 + g_
        flujos.append(f)
    esperado = (fv._valor_flujos(flujos, 0.10, 0.03)) / 10
    assert px(e, "dcf_5y_fcf", p) == pytest.approx(esperado, rel=1e-12)
    assert modelo(e, "dcf_5y_fcf", p)["g1"] == 0.20 and "consenso" in modelo(e, "dcf_5y_fcf", p)["crecimiento_nota"]
    # sin consenso: crecimiento fundamental (no 0 silencioso); sin ninguno: g∞ (con nota)
    sin = ent(fcf_ltm=100.0, hist_fcf=[100.0, 110.0, 121.0])
    assert modelo(sin, "dcf_5y_fcf", p)["g1"] == pytest.approx(0.065)
    assert modelo(ent(fcf_ltm=100.0), "dcf_5y_fcf", p)["crecimiento_nota"].startswith("sin datos")
    # consenso por base: los ingresos usan consenso_ing, FCF y EBITDA usan consenso_ben
    e2 = ent(ingresos_ltm=1000.0, fcf_ltm=100.0, consenso_ing=[0.30, 0.20], consenso_ben=[0.05, 0.05])
    assert modelo(e2, "dcf_5y_revenue", p)["g1"] == 0.30 and modelo(e2, "dcf_5y_fcf", p)["g1"] == 0.05


def test_consenso_respeta_topes_y_el_pesimista_lo_recorta():
    e = ent(fcf_ltm=100.0, consenso_ben=[0.90, 0.60])
    assert fv._consenso_lista(e, "fcf", "medio") == [0.42, 0.42]                          # tope de la etapa 1 del Medio
    assert fv._consenso_lista(e, "fcf", "pesimista") == [0.15, 0.15]                      # 0.9*0.65 = 0.585 -> tope 15 %
    assert fv._consenso_lista(ent(consenso_ben=[0.10, 0.08]), "fcf", "pesimista") == pytest.approx([0.065, 0.052])
    assert fv._consenso_lista(ent(consenso_ben=[-0.9]), "fcf", "medio") == [fv.CONSENSO_CRECIMIENTO_MIN]
    assert fv._consenso_lista(ent(), "fcf", "medio") is None
    # un flujo ciclico (base normalizada) ignora el consenso
    ci = ent(fcf_ltm=43.0, hist_fcf=[23.4, 59.6, 37.8, 32.8, 23.8, 43.0], consenso_ben=[0.5, 0.5])
    assert modelo(ci, "dcf_5y_fcf", Par(wacc=0.10, g=0.02))["ciclico"] is True and modelo(ci, "dcf_5y_fcf", Par(wacc=0.10, g=0.02))["g1"] == 0.02


def test_consenso_desde_yfinance_con_cache_y_sin_cache_en_nube(tmp_path, monkeypatch):
    class TK:
        revenue_estimate = pd.DataFrame({"growth": [0.11, 0.10, 0.13, 0.107]}, index=["0q", "+1q", "0y", "+1y"])
        earnings_estimate = pd.DataFrame({"growth": [0.2, -0.2, 0.41, 0.05]}, index=["0q", "+1q", "0y", "+1y"])
    assert fv._consenso_desde_tk(TK()) == {"ing": [0.13, 0.107], "ben": [0.41, 0.05]}
    assert fv._consenso_desde_tk(object()) == {"ing": [], "ben": []}
    llamadas = []

    def fetch(tk):
        llamadas.append(1)
        return fv._consenso_desde_tk(tk)
    assert fv.obtener_consenso("X", TK(), fetch)["ing"] == [0.13, 0.107] and len(llamadas) == 1
    assert fv.obtener_consenso("X", TK(), fetch)["ing"] == [0.13, 0.107] and len(llamadas) == 1          # cache 6 h en disco (local)
    assert fv.obtener_consenso("X", TK(), fetch, usar_cache=False)["ben"] == [0.41, 0.05] and len(llamadas) == 2
    e = fv.extraer_entradas("Y", TK(), _df(), {}, modo="nube", facts=None, rf=0.04) if False else None
    assert e is None
    monkeypatch.setenv("PORT", "1")                                                                      # nube: sin disco
    assert fv.obtener_consenso("Z", TK(), fetch)["ing"] == [0.13, 0.107] and len(llamadas) == 3
    assert fv.obtener_consenso("Z", TK(), fetch)["ing"] == [0.13, 0.107] and len(llamadas) == 4


def _df(dividendo=0.0):
    idx = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=2300)
    return pd.DataFrame({"Open": 100.0, "High": 100.0, "Low": 100.0, "Close": 100.0, "Volume": 1e6, "Dividends": 0.0,
                         "Stock Splits": 0.0}, index=idx).assign(Dividends=lambda d: np.where(np.arange(len(d)) % 63 == 0, dividendo, 0.0))


def test_extraer_entradas_carga_consenso_y_dividend_yield():
    from test_fair_value import _facts_falsos

    class TK:
        revenue_estimate = pd.DataFrame({"growth": [0.13, 0.107]}, index=["0y", "+1y"])
        earnings_estimate = pd.DataFrame({"growth": [0.41, 0.05]}, index=["0y", "+1y"])
    e = fv.extraer_entradas("X", TK(), _df(dividendo=0.5), {}, facts=_facts_falsos(), rf=0.04)
    assert e.consenso_ing == [0.13, 0.107] and e.consenso_ben == [0.41, 0.05] and "consenso" in e.fuentes
    pagos = _df(0.5)["Dividends"].iloc[-252:].sum()
    assert e.dividend_yield == pytest.approx(e.dividendo_anual / 100.0) and e.dividend_yield > 0 and pagos > 0
    sin = fv.extraer_entradas("X", None, _df(), {}, facts=_facts_falsos(), rf=0.04)
    assert sin.consenso_ing == [] and sin.consenso_ben == []


# ============================================================================== capex: sin doble resta y normalizacion
def test_capex_no_se_resta_dos_veces():
    p = Par(wacc=0.10, g=0.02)
    # FCF ya es neto de capex: el capex informado no cambia el DCF por FCF ni el de ingresos (margen FCF)
    a = ent(fcf_ltm=100.0, ingresos_ltm=1000.0, capex_ltm=0.0)
    b = ent(fcf_ltm=100.0, ingresos_ltm=1000.0, capex_ltm=500.0)
    assert px(a, "dcf_5y_fcf", p) == px(b, "dcf_5y_fcf", p) and px(a, "dcf_10y_revenue", p) == px(b, "dcf_10y_revenue", p)
    # el DCF por EBITDA SI resta el capex (una sola vez): conversion 0.75 -> 0.75 - 0.2 con capex 40 sobre EBITDA 200
    e0 = ent(ebitda_ltm=200.0, da_ltm=0.0, capex_ltm=0.0)
    e1 = ent(ebitda_ltm=200.0, da_ltm=0.0, capex_ltm=40.0)
    assert px(e1, "dcf_5y_ebitda", p) == pytest.approx(px(e0, "dcf_5y_ebitda", p) * (0.75 - 0.2) / 0.75, rel=1e-12)


def test_capex_inicial_se_normaliza_en_intensivos_con_pico_de_capex():
    p = Par(wacc=0.10, g=0.02)
    base = dict(fcf_ltm=100.0, ingresos_ltm=1000.0, capex_ltm=60.0, hist_capex=[10.0, 20.0, 60.0])     # promedio 3 anios = 30 ; 60 > 1.4*30
    inten = ent(sector="Energy", **base)
    cn = fv._capex_normalizado(inten)
    assert cn == {"capex_norm": pytest.approx(30.0), "exceso": pytest.approx(30.0)}
    # FCF DCF: se suma de vuelta el exceso (30) a la base: equivale a un FCF de 130
    assert px(inten, "dcf_5y_fcf", p) == pytest.approx(px(ent(fcf_ltm=130.0), "dcf_5y_fcf", p), rel=1e-12)
    assert any("capex normalizado" in t for t in modelo(inten, "dcf_5y_fcf", p)["topes"])
    # DCF por EBITDA: el capex base pasa a 30
    eb = dict(ebitda_ltm=200.0, da_ltm=0.0, capex_ltm=60.0, hist_capex=[10.0, 20.0, 60.0])
    assert px(ent(sector="Energy", **eb), "dcf_5y_ebitda", p) == pytest.approx(px(ent(ebitda_ltm=200.0, da_ltm=0.0, capex_ltm=30.0), "dcf_5y_ebitda", p))
    # no intensivo, sin pico o con poca historia: no se normaliza
    assert fv._capex_normalizado(ent(sector="Technology", **base)) is None
    assert fv._capex_normalizado(ent(sector="Energy", **dict(base, capex_ltm=40.0, hist_capex=[30.0, 30.0, 40.0]))) is None    # 40 < 1.4*33.3
    assert fv._capex_normalizado(ent(sector="Energy", capex_ltm=60.0, hist_capex=[10.0, 60.0])) is None
    # semiconductores: intensivos solo con capex/ingresos >= 15 % (TSM si, NVDA no)
    tsm = ent(industria="Semiconductors", sector="Technology", capex_ltm=63.0, ingresos_ltm=150.0, hist_capex=[31.0, 29.0, 63.0])
    nvda = ent(industria="Semiconductors", sector="Technology", capex_ltm=3.0, ingresos_ltm=165.0, hist_capex=[1.0, 1.0, 3.0])
    assert fv._es_intensivo(tsm) and not fv._es_intensivo(nvda) and fv._capex_normalizado(tsm) is not None


# ============================================================================== enrutador de perfiles
def test_perfil_tech_asset_light_desactiva_graham_y_pb():
    e = ent(sector="Technology", industria="Software - Application", eps_ltm=5.0, fcf_ltm=50.0, capex_ltm=5.0, ingresos_ltm=500.0)
    pf = fv.perfil_valoracion(e)
    assert pf["id"] == "tech_asset_light" and pf["nombre"] == "Tech / asset-light"
    assert {"graham", "pb"} <= set(pf["desactivados_por_defecto"]) and "graham" not in pf["modelos_por_defecto"]
    assert all(i in pf["modelos_por_defecto"] for i in ("dcf_10y_fcf", "dcf_10y_ebitda_exit", "pe", "ev_fcf", "ev_ebitda"))
    assert pf["reglas_aplicadas"] and all(pf["desactivados_por_defecto"][i] for i in pf["desactivados_por_defecto"])
    assert set(pf) == {"id", "nombre", "descripcion", "modelos_por_defecto", "desactivados_por_defecto", "reglas_aplicadas"}
    # P/B > 7x con FCF > 0 sin manufactura pesada (sector sin regla propia) tambien; con capex pesado (>= 12 % de ingresos) no
    pb = ent(sector="Consumer Cyclical", precio=100.0, bvps=10.0, eps_ltm=5.0, fcf_ltm=50.0, capex_ltm=5.0, ingresos_ltm=500.0)
    assert fv.perfil_valoracion(pb)["id"] == "tech_asset_light"
    pesada = ent(sector="Technology", eps_ltm=5.0, fcf_ltm=50.0, capex_ltm=100.0, ingresos_ltm=500.0)       # 20 % de ingresos
    assert fv.perfil_valoracion(pesada)["id"] == "general"
    defensivo = ent(sector="Consumer Defensive", precio=100.0, bvps=10.0, eps_ltm=5.0, fcf_ltm=50.0, capex_ltm=5.0, ingresos_ltm=500.0)
    assert fv.perfil_valoracion(defensivo)["id"] == "general"                                          # KO: P/B alto, pero no asset-light
    assert fv.perfil_valoracion(ent(sector="Communication Services", eps_ltm=1.0, fcf_ltm=1.0))["id"] == "tech_asset_light"


def test_perfil_financiero_retorno_en_exceso_pb_pe_y_ddm():
    e = ent(sector="Financial Services", industria="Banks - Diversified", eps_ltm=10.0, bvps=60.0, dividendo_anual=5.0, fcf_ltm=1.0)
    pf = fv.perfil_valoracion(e)
    assert pf["id"] == "financiero" and pf["nombre"] == "Financiero"
    assert pf["modelos_por_defecto"] == ["pe", "pb", "ddm", "exceso_retorno"]
    assert "dcf_10y_fcf" in pf["desactivados_por_defecto"] and "ev_ebitda" in pf["desactivados_por_defecto"]
    # los procesadores de pago (V) no son financieros
    assert fv.perfil_valoracion(ent(ticker="V", sector="Financial Services", industria="Credit Services", eps_ltm=5.0, fcf_ltm=5.0))["id"] != "financiero"


def test_perfil_reit_ffo_ddm_ev_ebitda_sin_pe_ni_graham():
    e = ent(sector="Real Estate", industria="REIT - Retail", eps_ltm=1.0, fcf_ltm=2.0, dividendo_anual=3.0)
    pf = fv.perfil_valoracion(e)
    assert pf["id"] == "reit" and pf["nombre"] == "REIT"
    assert "p_ffo" in pf["modelos_por_defecto"] and "ddm" in pf["modelos_por_defecto"] and "ev_ebitda" in pf["modelos_por_defecto"]
    assert "pe" in pf["desactivados_por_defecto"] and "graham" in pf["desactivados_por_defecto"]
    assert "p_ffo" in fv.perfil_valoracion(ent(sector="Technology", eps_ltm=1.0, fcf_ltm=1.0))["desactivados_por_defecto"]       # solo REIT


def test_perfil_pre_rentable_solo_multiplos_de_ingresos():
    pf = fv.perfil_valoracion(ent(sector="Technology", eps_ltm=-1.0, fcf_ltm=-5.0, ingresos_ltm=100.0))
    assert pf["id"] == "pre_rentable" and pf["nombre"] == "Pre-rentable" and pf["modelos_por_defecto"] == ["ev_revenue", "p_s"]
    assert fv.perfil_valoracion(ent(eps_ltm=-1.0, fcf_ltm=5.0))["id"] != "pre_rentable"          # basta un flujo positivo
    assert fv.perfil_valoracion(ent(eps_ltm=None, fcf_ltm=None))["id"] == "general"             # sin dato no se asume
    r = fv.calcular_escenarios(ent(sector="Technology", eps_ltm=-1.0, fcf_ltm=-5.0, ingresos_ltm=100.0, ebitda_ltm=-2.0, caja=50.0, deuda_total=0.0,
                                   multiplos_hist={"ev_revenue": [4.0, 5.0, 6.0], "p_s": [4.0, 5.0, 6.0]}))
    assert r["perfil"]["id"] == "pre_rentable" and set(r["medio"]["modelos_usados"]) <= {"ev_revenue", "p_s"} and r["medio"]["fair_value"]


def test_perfil_intensivo_en_capital_y_general():
    assert fv.perfil_valoracion(ent(sector="Energy", eps_ltm=5.0, fcf_ltm=5.0))["id"] == "intensivo_capital"
    assert fv.perfil_valoracion(ent(sector="Industrials", eps_ltm=5.0, fcf_ltm=5.0))["nombre"] == "Intensivo en capital"
    pf = fv.perfil_valoracion(ent(sector="Basic Materials", eps_ltm=5.0, fcf_ltm=5.0, capex_ltm=60.0, hist_capex=[10.0, 20.0, 60.0]))
    assert any("capex normalizado" in r for r in pf["reglas_aplicadas"])
    g = fv.perfil_valoracion(ent(sector="Consumer Defensive", eps_ltm=5.0, fcf_ltm=5.0))
    assert g["id"] == "general" and g["nombre"] == "General"
    assert "graham" in g["modelos_por_defecto"] and "p_s" in g["desactivados_por_defecto"] and "exceso_retorno" in g["desactivados_por_defecto"]


def test_regla_global_ddm_desactivado_si_yield_menor_a_1_5_por_ciento():
    assert fv.DDM_YIELD_MIN_PERFIL == 0.015
    bajo = fv.perfil_valoracion(ent(sector="Consumer Defensive", eps_ltm=5.0, fcf_ltm=5.0, dividendo_anual=1.0))       # 1 % de 100
    assert "ddm" in bajo["desactivados_por_defecto"] and "1.00 %" in bajo["desactivados_por_defecto"]["ddm"] and "ddm" not in bajo["modelos_por_defecto"]
    alto = fv.perfil_valoracion(ent(sector="Consumer Defensive", eps_ltm=5.0, fcf_ltm=5.0, dividendo_anual=2.0))
    assert "ddm" in alto["modelos_por_defecto"]
    limite = fv.perfil_valoracion(ent(sector="Consumer Defensive", eps_ltm=5.0, fcf_ltm=5.0, dividendo_anual=1.5))
    assert "ddm" in limite["modelos_por_defecto"]                                                   # 1.5 % exacto no se desactiva
    assert "ddm" in fv.perfil_valoracion(ent(sector="Consumer Defensive", eps_ltm=5.0, fcf_ltm=5.0, dividend_yield=0.005))["desactivados_por_defecto"]


# ============================================================================== modelos nuevos
def test_exceso_de_retorno_a_mano():
    ke = fv.calcular_tasas(ent(beta=1.0), Par(rf=0.04, erp=0.05))["ke"]
    assert ke == pytest.approx(0.09)
    # ROE = ke: no hay exceso -> valor = BVPS
    assert px(ent(bvps=20.0, eps_ltm=1.8, beta=1.0), "exceso_retorno", Par(rf=0.04, erp=0.05)) == pytest.approx(20.0)
    # ROE 18 %, payout 50 %: se calcula la formula explicita
    e = ent(bvps=20.0, eps_ltm=3.6, dividendo_anual=1.8, beta=1.0)
    roe0, roe_h, bv, vp = 0.18, 0.09 + 0.25 * 0.09, 20.0, 0.0
    for t in range(1, 11):
        roe_t = roe0 + (roe_h - roe0) * t / 10
        vp += (roe_t - 0.09) * bv / 1.09 ** t
        bv *= 1 + 0.5 * roe_t
    vp += (roe_h - 0.09) * bv / 0.09 / 1.09 ** 10
    assert px(e, "exceso_retorno", Par(rf=0.04, erp=0.05)) == pytest.approx(20.0 + vp, rel=1e-12)
    assert 20.0 < 20.0 + vp
    assert modelo(e, "exceso_retorno", Par(rf=0.04, erp=0.05))["familia"] == "Valor"
    # ROE bajo ke destruye valor; el Pesimista (ke mayor) vale menos
    assert px(ent(bvps=20.0, eps_ltm=0.5, beta=1.0), "exceso_retorno", Par(rf=0.04, erp=0.05)) < 20.0
    assert px(e, "exceso_retorno", Par(rf=0.04, erp=0.05), "pesimista") < px(e, "exceso_retorno", Par(rf=0.04, erp=0.05))
    # tope del ROE inicial y no aplica sin BVPS
    assert "topado" in modelo(ent(bvps=1.0, eps_ltm=5.0), "exceso_retorno")["topes"][0]
    assert not modelo(ent(eps_ltm=5.0), "exceso_retorno")["aplicable"] and not modelo(ent(bvps=-1.0, eps_ltm=5.0), "exceso_retorno")["aplicable"]


def test_p_ffo_ev_fcf_y_p_s_a_mano():
    # FFO = beneficio neto + D&A (aproximacion) = 300 + 100 = 400 ; por accion 40 ; x 12 = 480
    e = ent(neto_ltm=300.0, da_ltm=100.0)
    assert px(e, "p_ffo", Par(p_ffo_objetivo=12.0)) == pytest.approx(480.0)
    assert px(e, "p_ffo", Par(p_ffo_objetivo=12.0), "pesimista") == pytest.approx(480.0 * 0.85)
    assert fv._ffo(ent(eps_ltm=30.0, da_ltm=100.0), 10.0) == pytest.approx(400.0)                  # sin neto XBRL: EPS x acciones
    assert "FFO" in modelo(ent(neto_ltm=300.0), "p_ffo", Par(p_ffo_objetivo=12.0))["motivo_exclusion"]
    # EV/FCF = (FCF * m + caja - deuda)/acciones ; P/S = ingresos/acciones * m
    e2 = ent(fcf_ltm=100.0, caja=50.0, deuda_total=20.0, ingresos_ltm=1000.0)
    assert px(e2, "ev_fcf", Par(ev_fcf_objetivo=15.0)) == pytest.approx((100 * 15 + 30) / 10)
    assert px(e2, "ev_fcf", Par(ev_fcf_objetivo=15.0), "pesimista") == pytest.approx((100 * 12.75 + 30) / 10)
    assert px(e2, "p_s", Par(p_s_objetivo=3.0)) == pytest.approx(300.0)
    # multiplo propio recortado + benchmark sectorial (REIT p_ffo 16x)
    r = ent(neto_ltm=300.0, da_ltm=100.0, sector="Real Estate", multiplos_hist={"p_ffo": [10.0, 12.0, 14.0]})
    assert px(r, "p_ffo") == pytest.approx(40.0 * (0.7 * 12.0 + 0.3 * 16.0))
    assert fv.BENCHMARK_SECTORIAL["Real Estate"]["p_ffo"] == 16.0
    assert "FCF" in modelo(ent(fcf_ltm=-5.0, multiplos_hist={"ev_fcf": [10.0] * 3}), "ev_fcf")["motivo_exclusion"]


def test_financieras_siguen_sin_dcf_ni_ev_aunque_se_activen():
    b = ent(sector="Financial Services", industria="Banks - Regional", fcf_ltm=1.0, ebitda_ltm=1.0, da_ltm=1.0, capex_ltm=1.0)
    ms = {m["id"]: m for m in fv.calcular_modelos(b)}
    for i in ("dcf_10y_ebitda_exit", "dcf_10y_revenue_exit", "ev_fcf"):
        assert not ms[i]["aplicable"] and "bancos" in ms[i]["motivo_exclusion"]


# ============================================================================== filtro +-80 % sobre la mediana
def _m(id_, precio, fam="DCF"):
    return {"id": id_, "nombre": id_, "familia": fam, "precio_estimado": precio, "aplicable": True, "motivo_exclusion": None}


def test_filtro_80_por_ciento_sobre_la_mediana_y_luego_iqr():
    assert fv.DESVIO_MEDIANA_MAX == 0.80
    lista = [_m("a", 100.0), _m("b", 100.0, "Múltiplos"), _m("c", 100.0, "Valor"), _m("d", 100.0, "DCF"), _m("x", 300.0, "Múltiplos"),
             _m("y", 15.0, "Valor")]
    a = fv.agregar_valor_justo(lista, None, 0.25, 100.0)
    assert set(a["modelos_outlier_mediana"]) == {"x", "y"} and set(a["modelos_outlier"]) == {"x", "y"}       # 300 > 1.8x ; 15 < 0.2x
    assert a["fair_value"] == pytest.approx(100.0) and a["n_validos"] == 6 and a["n_usados"] == 4
    # exactamente 80 % de desvio (180) se conserva ; 79 % tambien ; 81 % no
    dentro = fv.agregar_valor_justo([_m("a", 100.0), _m("b", 100.0), _m("c", 100.0), _m("d", 100.0), _m("e", 180.0, "Valor")], None, 0.25, 100.0)
    assert dentro["modelos_outlier_mediana"] == []
    fuera = fv.agregar_valor_justo([_m("a", 100.0), _m("b", 100.0), _m("c", 100.0), _m("d", 100.0), _m("e", 181.0, "Valor")], None, 0.25, 100.0)
    assert fuera["modelos_outlier_mediana"] == ["e"]
    # con menos de 4 modelos validos no se filtra
    assert fv.agregar_valor_justo([_m("a", 10.0), _m("b", 100.0), _m("c", 500.0)], None, 0.25, 100.0)["modelos_outlier"] == []
    # el IQR sigue actuando sobre lo que queda (outlier moderado dentro de +-80 %)
    iqr = fv.agregar_valor_justo([_m(f"m{i}", v, "Múltiplos") for i, v in enumerate([100, 101, 99, 100, 102, 98])] + [_m("z", 170.0, "DCF")], None, 0.25, 100.0)
    assert iqr["modelos_outlier_mediana"] == [] and iqr["modelos_outlier"] == ["z"]


def test_filtro_de_mediana_se_puede_desactivar_y_modo_por_familias(monkeypatch):
    lista = [_m("a", 100.0), _m("b", 100.0), _m("c", 100.0), _m("d", 100.0), _m("x", 300.0, "Múltiplos")]
    assert fv.agregar_valor_justo(lista, None, 0.25, 100.0)["modelos_outlier_mediana"] == ["x"]
    monkeypatch.setattr(fv, "DESVIO_MEDIANA_MAX", None)
    assert fv.agregar_valor_justo(lista, None, 0.25, 100.0)["modelos_outlier_mediana"] == []
    monkeypatch.setattr(fv, "DESVIO_MEDIANA_MAX", 0.80)
    monkeypatch.setattr(fv, "FILTRO_MEDIANA_MODO", "familias")
    # mediana de las medianas por familia: DCF 100 y Multiplos 300 -> 200 ; todos a +-80 % de 200 (40..360)
    assert fv.agregar_valor_justo(lista, None, 0.25, 100.0)["modelos_outlier_mediana"] == []


def test_nvda_bimodal_el_filtro_de_mediana_excluye_los_dcf_altos_documentado():
    """Distribucion bimodal tipo NVDA (3 DCF bajos, 3 altos): el filtro literal +-80 % de la mediana excluye los DCF altos que el
    IQR con valla extrema conservaba. Se documenta con alternativas en el informe; aqui se fija el comportamiento."""
    lista = [_m(f"d{i}", v) for i, v in enumerate([200.0, 400.0, 245.0, 475.0, 205.0, 397.0])] + \
        [_m(f"m{i}", v, "Múltiplos") for i, v in enumerate([255.0, 191.0, 129.0, 99.0, 190.0, 151.0])] + [_m("lynch", 198.0, "Valor")]
    con = fv.agregar_valor_justo(lista, None, 0.25, 150.0)
    assert {"d1", "d3", "d5"} <= set(con["modelos_outlier_mediana"])
    ante = fv.DESVIO_MEDIANA_MAX
    try:
        fv.DESVIO_MEDIANA_MAX = None
        sin = fv.agregar_valor_justo(lista, None, 0.25, 150.0)
    finally:
        fv.DESVIO_MEDIANA_MAX = ante
    assert sin["modelos_outlier"] == ["d3"] and sin["fair_value"] > con["fair_value"]


# ============================================================================== contrato de calcular_escenarios
def test_calcular_escenarios_usa_el_perfil_por_defecto_y_los_toggles_lo_sobrescriben():
    e = ent(sector="Technology", industria="Software - Application", eps_ltm=5.0, bvps=8.0, fcf_ltm=50.0, capex_ltm=5.0, ingresos_ltm=500.0,
            ebitda_ltm=80.0, da_ltm=10.0, ebit_ltm=70.0, multiplos_hist={"pe": [20.0, 22.0, 24.0], "pb": [3.0, 3.5, 4.0]})
    r = fv.calcular_escenarios(e)
    assert r["perfil"]["id"] == "tech_asset_light"
    por_id = {m["id"]: m for m in r["modelos"]}
    assert por_id["graham"]["activo"] is False and por_id["graham"]["activo_por_defecto"] is False
    assert "valor contable" in por_id["graham"]["motivo_perfil"] and por_id["pe"]["motivo_perfil"] is None and por_id["pe"]["activo_por_defecto"] is True
    assert "graham" not in r["medio"]["modelos_usados"] and "pb" not in r["medio"]["modelos_usados"]
    assert por_id["pb"]["precio_medio"] is not None                       # sigue calculandose y visible
    # un toggle manual explicito sobrescribe el perfil: activar P/B cambia el consolidado
    manual = fv.calcular_escenarios(e, modelos_activos=list(r["perfil"]["modelos_por_defecto"]) + ["pb", "graham"])
    assert por_id["pb"]["activo"] is False and next(m for m in manual["modelos"] if m["id"] == "pb")["activo"] is True
    # entran al conjunto evaluado (aqui el IQR los marca outliers, de ahi que el consolidado no cambie); con el perfil ni se evaluan
    assert {"pb", "graham"} <= set(manual["medio"]["modelos_outlier"]) and not {"pb", "graham"} & set(r["medio"]["modelos_outlier"])
    assert manual["perfil"] == r["perfil"]
    sin_pe = fv.calcular_escenarios(e, modelos_activos=[i for i in r["perfil"]["modelos_por_defecto"] if i != "pe"])
    assert sin_pe["medio"]["fair_value"] != r["medio"]["fair_value"]          # los toggles manuales cambian el consolidado
    # el perfil no depende de los toggles; las claves nuevas del contrato existen
    assert {"perfil", "rango_modelos", "piso_pesimista", "medio", "pesimista"} <= set(r)
    assert all({"activo", "activo_por_defecto", "motivo_perfil"} <= set(m) for m in r["modelos"])
    # lista vacia = ningun modelo (no vuelve al perfil)
    assert fv.calcular_escenarios(e, modelos_activos=[])["medio"]["fair_value"] is None


def test_solo_existen_los_escenarios_medio_y_pesimista():
    r = fv.calcular_escenarios(ent(fcf_ltm=100.0, ingresos_ltm=1000.0, ebitda_ltm=200.0, da_ltm=20.0, capex_ltm=20.0))
    assert r["escenarios"] == ("medio", "pesimista") and "optimista" not in repr(r).lower()
    with pytest.raises(ValueError):
        fv.calcular_modelos(ent(), None, "optimista")
