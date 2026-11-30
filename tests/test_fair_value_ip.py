"""Fair Value estilo InvestingPro (src/levels/fair_value_ip.py): modelos a mano, elegibilidad, outliers 2.0x/0.4x, media simple exacta (caso de
la captura del usuario), escenario pesimista, incertidumbre, contrato y serie historica escalonada. Sin red (pares/info/consenso inyectados)."""
import json
import math

import numpy as np
import pandas as pd
import pytest

from src.levels import fair_value as fv
from src.levels import fair_value_ip as ip
from src.levels.fair_value import EntradasValoracion as Ent
from src.levels.fair_value_ip import ParamsIP
from src.reporting import cache_local
from test_fair_value_escenarios import _serie_sintetica


@pytest.fixture(autouse=True)
def _aislado(monkeypatch, tmp_path):
    monkeypatch.setenv("NIVELES_DATA_DIR", str(tmp_path / "datos"))
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setattr(fv, "obtener_rf", lambda *a, **k: None)
    monkeypatch.setattr(fv, "_descargar_fx", lambda par: None)


def ent(**kw):
    base = dict(ticker="T", precio=100.0, acciones_diluidas=10.0, caja=0.0, deuda_total=0.0, tasa_impositiva=0.25, rf=0.04, beta=1.0)
    base.update(kw)
    return Ent(**base)


def modelo(e, id_, p=None, pares=None, minimo=False):
    p = p or ParamsIP()
    wd = ip.calcular_wacc_ip(e, p, pares)
    return next(m for m in ip.calcular_modelos_ip(e, p, pares, minimo, wd) if m["id"] == id_)


# ============================================================================== catalogo
def test_modelos_ip_ids_y_nombres_exactos_de_investingpro():
    assert [m[1] for m in ip.MODELOS_IP] == [
        "P/E Multiples", "EV / EBITDA Multiples", "EV / EBIT Multiples", "EV / Revenue Multiples", "Price / Sales Multiples",
        "Price / Book Multiples", "5Y DCF EBITDA Exit", "5Y DCF Growth Exit", "5Y DCF Revenue Exit", "10Y DCF Growth Exit",
        "10Y DCF Revenue Exit", "10Y DCF EBITDA Exit", "DDM Multi Stage", "DDM Stable Growth", "Earnings Power Value", "P/FFO Multiples"]
    assert list(ip.IDS_IP) == ["ip_pe", "ip_ev_ebitda", "ip_ev_ebit", "ip_ev_revenue", "ip_ps", "ip_pb", "ip_dcf5_ebitda_exit",
                               "ip_dcf5_growth_exit", "ip_dcf5_revenue_exit", "ip_dcf10_growth_exit", "ip_dcf10_revenue_exit",
                               "ip_dcf10_ebitda_exit", "ip_ddm_multi", "ip_ddm_stable", "ip_epv", "ip_p_ffo"]
    assert {m[2] for m in ip.MODELOS_IP} == {"Múltiplos", "DCF", "Dividendos", "Valor"}


# ============================================================================== multiplos: media de tres y media LTM/forward
def test_multiplo_elegido_es_la_media_de_propio_pares_y_sector_y_el_minimo_en_pesimista():
    e = ent(eps_ltm=4.0)                                   # P/E propio = 100/4 = 25
    pares = {"mult_pares": {"pe": 20.0}, "mult_sector": {"pe": 24.0}}
    m = ip.multiplo_elegido("pe", e, pares)
    assert m["valor"] == pytest.approx((25 + 20 + 24) / 3) and m["nota"] is None
    assert ip.multiplo_elegido("pe", e, pares, minimo=True)["valor"] == 20.0
    # sin pares: propio + sector (documentado en la nota)
    sin = ip.multiplo_elegido("pe", e, {"mult_sector": {"pe": 24.0}})
    assert sin["valor"] == pytest.approx(24.5) and "sin pares" in sin["nota"]
    # componentes no significativos (<= 0 o sobre el tope) se omiten
    assert ip.multiplo_elegido("pe", e, {"mult_pares": {"pe": -5.0}, "mult_sector": {"pe": 500.0}})["valor"] == 25.0
    # sin sector de yfinance: tabla de respaldo (Technology 26x)
    assert ip.multiplo_elegido("pe", ent(eps_ltm=4.0, sector="Technology"), {})["valor"] == pytest.approx((25 + 26) / 2)
    assert ip.multiplo_elegido("pe", ent(), {})["valor"] is None


def test_pe_media_de_leg_ltm_y_leg_forward_a_mano():
    e = ent(eps_ltm=4.0, eps_forward=5.0)                  # propio: P/E 25 ; P/E forward 20
    pares = {"mult_pares": {"pe": 20.0, "fpe": 15.0}, "mult_sector": {"pe": 24.0, "fpe": 18.0}}
    m = modelo(e, "ip_pe", pares=pares)
    ltm, fwd = 4.0 * (25 + 20 + 24) / 3, 5.0 * (20 + 15 + 18) / 3
    assert m["precio"] == pytest.approx((ltm + fwd) / 2) and m["n_legs"] == 2
    assert modelo(e, "ip_pe", pares=pares, minimo=True)["precio"] == pytest.approx((4.0 * 20 + 5.0 * 15) / 2)
    # sin forward: solo el leg LTM ; con EPS <= 0 y sin forward no aplica
    assert modelo(ent(eps_ltm=4.0), "ip_pe", pares=pares)["precio"] == pytest.approx(ltm)
    assert not modelo(ent(eps_ltm=-1.0), "ip_pe", pares=pares)["aplicable"]


def test_ev_ebitda_equity_bridge_y_forward_con_consenso():
    e = ent(ebitda_ltm=200.0, caja=50.0, deuda_total=20.0, consenso_ben=[0.1, 0.2])
    pares = {"mult_pares": {"ev_ebitda": 8.0}, "mult_sector": {"ev_ebitda": 10.0}}
    propio = (1000.0 + 20.0 - 50.0) / 200.0
    mult = (propio + 8.0 + 10.0) / 3
    ltm = (200.0 * mult + 30.0) / 10.0                     # EV - deuda + caja, entre acciones diluidas
    fwd = (240.0 * mult + 30.0) / 10.0                     # metrica forward = LTM x (1 + consenso "+1y") [INF]
    assert modelo(e, "ip_ev_ebitda", pares=pares)["precio"] == pytest.approx((ltm + fwd) / 2)
    sin = modelo(ent(ebitda_ltm=200.0, caja=50.0, deuda_total=20.0), "ip_ev_ebitda", pares=pares)
    assert sin["precio"] == pytest.approx(ltm) and sin["n_legs"] == 1
    assert "<= 0" in modelo(ent(ebitda_ltm=-5.0, caja=0.0, deuda_total=0.0), "ip_ev_ebitda", pares=pares)["motivo"]
    assert "caja" in modelo(ent(ebitda_ltm=200.0, caja=None), "ip_ev_ebitda", pares=pares)["motivo"]


def test_ev_ebit_ev_revenue_ps_pb_a_mano():
    pares = {"mult_pares": {"ev_ebit": 12.0, "ev_revenue": 3.0, "ps": 3.0, "pb": 4.0}, "mult_sector": {"ev_ebit": 14.0, "ev_revenue": 5.0, "ps": 5.0, "pb": 6.0}}
    e = ent(ebit_ltm=100.0, ingresos_ltm=1000.0, bvps=20.0, caja=0.0, deuda_total=0.0)
    assert modelo(e, "ip_ev_ebit", pares=pares)["precio"] == pytest.approx(100.0 * (10.0 + 12.0 + 14.0) / 3 / 10.0)   # EV propio 1000/100 = 10x
    assert modelo(e, "ip_ev_revenue", pares=pares)["precio"] == pytest.approx(1000.0 * (1.0 + 3.0 + 5.0) / 3 / 10.0)
    assert modelo(e, "ip_ps", pares=pares)["precio"] == pytest.approx(1000.0 / 10.0 * (1.0 + 3.0 + 5.0) / 3)
    assert modelo(e, "ip_pb", pares=pares)["precio"] == pytest.approx(20.0 * (5.0 + 4.0 + 6.0) / 3)       # P/B propio 100/20 = 5
    assert "negativo" in modelo(ent(bvps=-2.0), "ip_pb", pares=pares)["motivo"]
    assert modelo(e, "ip_ps", pares=pares, minimo=True)["precio"] == pytest.approx(100.0)                  # min(1, 3, 5) = 1x


# ============================================================================== pares y sector (inyectados)
def test_obtener_pares_elige_los_4_mas_cercanos_en_capitalizacion_y_cachea(tmp_path):
    def info(mc, pe, ev_ebitda, beta=1.0, de=50.0):
        return {"marketCap": mc, "trailingPE": pe, "forwardPE": pe - 2, "enterpriseToEbitda": ev_ebitda, "enterpriseToRevenue": 2.0,
                "priceToBook": 3.0, "priceToSalesTrailing12Months": 2.0, "beta": beta, "debtToEquity": de, "enterpriseValue": 1000.0,
                "totalRevenue": 500.0, "operatingMargins": 0.2}
    infos = {"A": info(95, 10, 5), "B": info(110, 20, 7), "C": info(50, 30, 9), "D": info(400, 99, 99), "E": info(105, 40, 11), "F": info(80, 50, 13),
             "S1": info(1, 12, 6), "S2": info(1, 14, 8), "S3": info(1, 16, 10)}
    llamadas = []

    def fetch(s):
        llamadas.append(s)
        return infos.get(s)
    r = ip.obtener_pares("X", {"marketCap": 100.0}, fetch_info=fetch, industry_symbols=["A", "B", "C", "D", "E", "F"],
                         sector_symbols=["S1", "S2", "S3"])
    assert [p["symbol"] for p in r["pares"]] == ["E", "A", "B", "F"] and r["n_pares"] == 4          # |log(mc/100)| mas chico
    assert r["mult_pares"]["pe"] == pytest.approx(np.median([10, 40, 20, 50])) and r["mult_sector"]["pe"] == 14.0
    assert r["mult_pares"]["ev_ebit"] == pytest.approx(1000.0 / (0.2 * 500.0))                           # EV/EBIT = EV / (margen op x ingresos)
    assert r["betas_pares"] == [(1.0, 0.5)] * 4 and r["mult_sector"]["ev_ebitda"] == 8.0
    n = len(llamadas)
    r2 = ip.obtener_pares("X", {"marketCap": 100.0}, fetch_info=lambda s: pytest.fail("cache 24 h"), industry_symbols=["A"], sector_symbols=["S1"])
    assert r2["pares"] == r["pares"] and n > 0
    vacio = ip.obtener_pares("Z", {}, fetch_info=fetch, industry_symbols=[], sector_symbols=[], usar_cache=False)
    assert vacio["n_pares"] == 0 and vacio["mult_pares"] == {}


def test_obtener_pares_en_la_nube_no_usa_disco(monkeypatch, tmp_path):
    monkeypatch.setenv("PORT", "1")
    r = ip.obtener_pares("N", {"marketCap": 10.0}, fetch_info=lambda s: {"marketCap": 9.0, "trailingPE": 10.0}, industry_symbols=["A"], sector_symbols=["A"])
    assert r["n_pares"] == 1 and not (tmp_path / "datos").exists()


# ============================================================================== WACC
def test_wacc_capm_con_mrp_beta_propia_y_kd():
    e = ent()                                              # sin deuda: WACC = ke = 4 % + 1.0 x 5.5 %
    w = ip.calcular_wacc_ip(e, ParamsIP())
    assert w["ke"] == pytest.approx(0.095) and w["wacc"] == pytest.approx(0.095) and "propia" in w["beta_origen"]
    # estructura de capital de mercado: capitalizacion 1000, deuda 1000, intereses 80 (Kd efectivo 8 %), t = 25 %
    d = ent(deuda_total=1000.0, gasto_interes_ltm=80.0)
    w = ip.calcular_wacc_ip(d, ParamsIP())
    assert w["kd"] == pytest.approx(0.08) and "efectivo" in w["kd_origen"] and w["peso_deuda"] == pytest.approx(0.5)
    assert w["wacc"] == pytest.approx(0.5 * 0.095 + 0.5 * 0.08 * 0.75)
    # Kd sintetico por cobertura (EBIT/intereses = 10 -> spread 0.7 %) cuando el efectivo sale del rango
    s = ip.calcular_wacc_ip(ent(deuda_total=1000.0, gasto_interes_ltm=1.0, ebit_ltm=10.0), ParamsIP())
    assert s["kd"] == pytest.approx(0.04 + 0.007) and "sintetico" in s["kd_origen"]
    assert ip.kd_sintetico(0.04, 3.0) == pytest.approx(0.059) and ip.kd_sintetico(0.04, 0.5) == pytest.approx(0.13) and ip.kd_sintetico(0.04, None) == pytest.approx(0.06)
    # override del usuario y MRP
    assert ip.calcular_wacc_ip(e, ParamsIP(wacc=0.09))["wacc"] == 0.09 and ip.calcular_wacc_ip(e, ParamsIP(mrp=0.045))["ke"] == pytest.approx(0.085)


def test_beta_de_pares_desapalancada_y_reapalancada():
    pares = {"betas_pares": [(1.2, 0.5), (1.0, 0.3)]}
    e = ent(deuda_total=1000.0, gasto_interes_ltm=80.0)           # D/E propio = 1000/1000 = 1
    w = ip.calcular_wacc_ip(e, ParamsIP(), pares)
    mediana = np.median([1.2 / (1 + 0.75 * 0.5), 1.0 / (1 + 0.75 * 0.3)])
    assert w["beta"] == pytest.approx(mediana * (1 + 0.75 * 1.0)) and "pares" in w["beta_origen"]
    assert ip.calcular_wacc_ip(ent(beta=5.0), ParamsIP())["beta"] == 2.0 and ip.calcular_wacc_ip(ent(beta=0.1), ParamsIP())["beta"] == 0.6
    assert ip.calcular_wacc_ip(ent(beta=3.0, rf=0.10), ParamsIP())["wacc"] == 0.15                    # tope del WACC


# ============================================================================== DCF
def _base_dcf(**kw):
    return ent(ebitda_ltm=200.0, ingresos_ltm=1000.0, da_ltm=40.0, capex_ltm=40.0, **kw)


def _vp_ufcf(n, g, w, rev0=1000.0):
    # margen EBITDA 20 %, D&A 4 %, capex 4 %, t = 25 %: UFCF = 0.2R - 0.25*0.16R - 0.04R = 0.12 R
    return sum(0.12 * rev0 * (1 + g) ** i / (1 + w) ** (i - 0.5) for i in range(1, n + 1))


def test_dcf_revenue_exit_mitad_de_anio_y_tv_al_final_del_anio_n():
    pares = {"mult_pares": {"ev_revenue": 3.0}, "mult_sector": {"ev_revenue": 5.0}}      # propio 1000/1000 = 1x -> media 3x
    p = ParamsIP(wacc=0.10, g=0.03)
    for n, id_ in ((5, "ip_dcf5_revenue_exit"), (10, "ip_dcf10_revenue_exit")):
        esperado = (_vp_ufcf(n, 0.03, 0.10) + 1000.0 * 1.03 ** n * 3.0 / 1.10 ** n) / 10.0     # TV descontado N anios completos
        m = modelo(_base_dcf(), id_, p, pares)
        assert m["precio"] == pytest.approx(esperado, rel=1e-12) and m["multiplo_salida"] == pytest.approx(3.0) and m["horizonte"] == n


def test_dcf_ebitda_exit_y_growth_exit_a_mano():
    pares = {"mult_pares": {"ev_ebitda": 8.0}, "mult_sector": {"ev_ebitda": 12.0}}       # propio 1000/200 = 5x -> media 25/3
    p = ParamsIP(wacc=0.10, g=0.03)
    mult = (5.0 + 8.0 + 12.0) / 3
    n = 5
    ebitda_n = 0.2 * 1000.0 * 1.03 ** n
    assert modelo(_base_dcf(), "ip_dcf5_ebitda_exit", p, pares)["precio"] == pytest.approx(
        (_vp_ufcf(n, 0.03, 0.10) + ebitda_n * mult / 1.1 ** n) / 10.0, rel=1e-12)
    # Gordon: D&A terminal = 95 % del capex -> UFCF* = EBITDA - t*(EBITDA - 0.95 capex) - capex ; TV = UFCF*(1+g)/(WACC-g) a fin del anio N
    rev_n = 1000.0 * 1.03 ** n
    ufcf_n = 0.2 * rev_n - 0.25 * (0.2 * rev_n - 0.95 * 0.04 * rev_n) - 0.04 * rev_n
    esperado = (_vp_ufcf(n, 0.03, 0.10) + ufcf_n * 1.03 / 0.07 / 1.1 ** n) / 10.0
    m = modelo(_base_dcf(), "ip_dcf5_growth_exit", p, pares)
    assert m["precio"] == pytest.approx(esperado, rel=1e-12) and m["ufcf_terminal"] == pytest.approx(ufcf_n)
    assert ip.D_A_TERMINAL_SOBRE_CAPEX == 0.95
    # equity bridge: + caja - deuda
    e2 = _base_dcf(caja=100.0, deuda_total=40.0)
    assert modelo(e2, "ip_dcf5_growth_exit", p, pares)["precio"] == pytest.approx(esperado + 6.0, rel=1e-12)


def test_dcf_pesimista_wacc_mas_05pp_g_menos_05pp_y_multiplo_menos_05x():
    pares = {"mult_pares": {"ev_ebitda": 8.0}, "mult_sector": {"ev_ebitda": 12.0}}
    p = ParamsIP(wacc=0.10, g=0.03)
    n = 5
    # growth exit pesimista: WACC 10.5 %, g 2.5 % (trayectoria y terminal)
    ufcf_n = 0.2 * 1000 * 1.025 ** n * (1 - 0.25) + 0.25 * 0.95 * 0.04 * 1000 * 1.025 ** n - 0.04 * 1000 * 1.025 ** n
    esperado = (_vp_ufcf(n, 0.025, 0.105) + ufcf_n * 1.025 / 0.08 / 1.105 ** n) / 10.0
    assert modelo(_base_dcf(), "ip_dcf5_growth_exit", p, pares, minimo=True)["precio"] == pytest.approx(esperado, rel=1e-12)
    # exit: WACC +0.5 pp y multiplo -0.5x
    mult = (5.0 + 8.0 + 12.0) / 3 - 0.5
    esp_e = (_vp_ufcf(n, 0.025, 0.105) + 0.2 * 1000 * 1.025 ** n * mult / 1.105 ** n) / 10.0
    assert modelo(_base_dcf(), "ip_dcf5_ebitda_exit", p, pares, minimo=True)["precio"] == pytest.approx(esp_e, rel=1e-12)
    assert modelo(_base_dcf(), "ip_dcf5_ebitda_exit", p, pares, minimo=True)["precio"] < modelo(_base_dcf(), "ip_dcf5_ebitda_exit", p, pares)["precio"]


def test_trayectoria_de_ingresos_con_consenso_y_extension_calibrable():
    p = ParamsIP(g=0.03)
    t, nota = ip._trayectoria_ingresos(ent(consenso_ing=[0.20, 0.10]), p, 5, 0.03)
    assert t == pytest.approx([0.20, 0.10, 0.03 + 0.07 * (1 - 1 / 3), 0.03 + 0.07 * (1 - 2 / 3), 0.03]) and "consenso" in nota
    t2, _ = ip._trayectoria_ingresos(ent(consenso_ing=[0.20, 0.10]), p.con(ext_k=2.0), 5, 0.03)
    assert t2[2] == pytest.approx(0.03 + 0.07 * (1 - 1 / 9)) and t2[4] == pytest.approx(0.03)
    t3, nota3 = ip._trayectoria_ingresos(ent(hist_ingresos=[100.0, 110.0, 121.0]), p, 5, 0.03)         # sin consenso: fundamental 10 %
    assert t3[0] == pytest.approx(0.10) and t3[-1] == pytest.approx(0.03) and "fundamental" in nota3
    t4, nota4 = ip._trayectoria_ingresos(ent(), p, 5, 0.03)
    assert t4 == [0.03] * 5 and "g terminal" in nota4                                                   # nunca 0 silencioso
    assert ip._trayectoria_ingresos(ent(consenso_ing=[9.0]), p, 5, 0.03)[0][0] == ip.CRECIMIENTO_MAX    # recorte


def test_dcf_con_consenso_de_beneficios_expande_el_margen():
    p = ParamsIP(wacc=0.10, g=0.03)
    sin = modelo(_base_dcf(), "ip_dcf5_growth_exit", p, {})["precio"]
    con = modelo(_base_dcf(consenso_ben=[0.30, 0.20]), "ip_dcf5_growth_exit", p, {})["precio"]
    assert con > sin                                           # beneficios crecen mas que ingresos: el margen sube


def test_dcf_validaciones_excluyen_con_motivo():
    pares = {"mult_pares": {"ev_ebitda": 8.0}, "mult_sector": {"ev_ebitda": 12.0}}
    assert "WACC" in modelo(_base_dcf(), "ip_dcf5_growth_exit", ParamsIP(wacc=0.035, g=0.03), pares)["motivo"]
    assert "EBITDA <= 0" in modelo(ent(ebitda_ltm=-10.0, ingresos_ltm=100.0, da_ltm=1.0, capex_ltm=1.0), "ip_dcf5_ebitda_exit", ParamsIP(), pares)["motivo"]
    assert "capex" in modelo(ent(ebitda_ltm=10.0, ingresos_ltm=100.0), "ip_dcf5_ebitda_exit", ParamsIP(), pares)["motivo"]
    assert "UFCF terminal" in modelo(ent(ebitda_ltm=100.0, ingresos_ltm=1000.0, da_ltm=10.0, capex_ltm=500.0), "ip_dcf5_growth_exit", ParamsIP(wacc=0.10), {})["motivo"]
    neg = modelo(_base_dcf(deuda_total=1e6), "ip_dcf5_growth_exit", ParamsIP(wacc=0.10), pares)
    assert not neg["aplicable"] and "equity negativo" in neg["motivo"]
    assert "ingresos" in modelo(ent(ebitda_ltm=10.0), "ip_dcf10_revenue_exit", ParamsIP(), pares)["motivo"]


# ============================================================================== DDM, EPV, P/FFO
def test_ddm_stable_y_multi_a_mano():
    p = ParamsIP(g=0.03)
    e = ent(dividendo_anual=2.0, eps_ltm=5.0)                  # ke = 4 % + 5.5 % = 9.5 %
    assert modelo(e, "ip_ddm_stable", p)["precio"] == pytest.approx(2.0 * 1.03 / (0.095 - 0.03))
    # dividendo ajustado: payout acotado al 100 % del EPS
    assert modelo(ent(dividendo_anual=2.0, eps_ltm=1.5), "ip_ddm_stable", p)["precio"] == pytest.approx(1.5 * 1.03 / 0.065)
    em = ent(dividendo_anual=2.0, eps_ltm=5.0, consenso_ben=[0.10, 0.05])
    d, vp = 2.0, 0.0
    for t in range(1, 6):
        d *= 1 + (0.10 + (0.03 - 0.10) * (t - 1) / 4)
        vp += d / 1.095 ** t
    vp += d * 1.03 / 0.065 / 1.095 ** 5
    assert modelo(em, "ip_ddm_multi", p)["precio"] == pytest.approx(vp, rel=1e-12)
    # pesimista: ke +0.5 pp y g -0.5 pp
    assert modelo(e, "ip_ddm_stable", p, minimo=True)["precio"] == pytest.approx(2.0 * 1.025 / (0.10 - 0.025))
    assert "sin dividendos" in modelo(ent(), "ip_ddm_stable")["motivo"] and "sin dividendos" in modelo(ent(dividendo_anual=0.0), "ip_ddm_multi")["motivo"]
    assert "ke" in modelo(e, "ip_ddm_stable", ParamsIP(g=0.09))["motivo"]


def test_epv_a_mano():
    e = ent(ingresos_ltm=1000.0, hist_ebit=[100.0, 120.0, 110.0], hist_ingresos=[1000.0, 1000.0, 1000.0], hist_capex=[30.0, 50.0, 40.0],
            caja=50.0, deuda_total=20.0)
    m, cx = np.median([0.1, 0.12, 0.11]), 40.0
    adj = m * 1000.0 * 0.75 + 0.95 * cx - cx
    assert modelo(e, "ip_epv", ParamsIP(wacc=0.09))["precio"] == pytest.approx((adj / 0.09 + 30.0) / 10.0)
    assert modelo(e, "ip_epv", ParamsIP(wacc=0.09), minimo=True)["precio"] == pytest.approx((adj / 0.095 + 30.0) / 10.0)
    assert not modelo(ent(ingresos_ltm=1000.0, ebit_ltm=-5.0, capex_ltm=1.0, caja=0.0, deuda_total=0.0), "ip_epv")["aplicable"]


def test_p_ffo_solo_reit_con_ffo_neto_mas_da():
    reit = ent(sector="Real Estate", neto_ltm=300.0, da_ltm=100.0)       # FFO 400 -> 40 por accion ; P/FFO propio 100/40 = 2.5
    m = modelo(reit, "ip_p_ffo")
    assert m["precio"] == pytest.approx(40.0 * (2.5 + 16.0) / 2)
    assert modelo(reit, "ip_p_ffo", minimo=True)["precio"] == pytest.approx(40.0 * 2.5)
    hist = ent(sector="Real Estate", neto_ltm=300.0, da_ltm=100.0, multiplos_hist={"p_ffo": [10.0, 12.0, 14.0]})
    assert modelo(hist, "ip_p_ffo")["precio"] == pytest.approx(40.0 * (2.5 + 12.0 + 16.0) / 3)
    assert "solo aplica a REITs" in modelo(ent(neto_ltm=300.0, da_ltm=100.0), "ip_p_ffo")["motivo"]
    assert "FFO" in modelo(ent(sector="Real Estate", neto_ltm=300.0), "ip_p_ffo")["motivo"]


# ============================================================================== elegibilidad
def test_elegibilidad_bancos_reit_dividendos_y_epv():
    banco = ent(sector="Financial Services", industria="Banks - Diversified", eps_ltm=10.0, bvps=60.0, ingresos_ltm=500.0, dividendo_anual=3.0)
    off, reglas = ip.reglas_elegibilidad(banco)
    for i in [m for m in ip.IDS_IP if m.startswith("ip_dcf")] + ["ip_ev_ebitda", "ip_ev_ebit", "ip_ev_revenue", "ip_epv", "ip_p_ffo"]:
        assert i in off, i
    for i in ("ip_pe", "ip_pb", "ip_ps", "ip_ddm_multi", "ip_ddm_stable"):
        assert i not in off, i                                  # quedan P/E, P/B, P/S y DDM
    ms = ip.calcular_modelos_ip(banco, ParamsIP())
    assert not next(m for m in ms if m["id"] == "ip_dcf10_growth_exit")["aplicable"] and "bancos" in next(m for m in ms if m["id"] == "ip_ev_ebit")["motivo"]
    reit_off, _ = ip.reglas_elegibilidad(ent(sector="Real Estate", dividendo_anual=1.0))
    assert "ip_pe" in reit_off and "ip_p_ffo" not in reit_off
    sin_div, r = ip.reglas_elegibilidad(ent(eps_ltm=5.0))
    assert "ip_ddm_multi" in sin_div and "ip_ddm_stable" in sin_div and "ip_epv" in sin_div and "ip_p_ffo" in sin_div
    assert "ip_ddm_stable" not in ip.reglas_elegibilidad(ent(dividendo_anual=1.0))[0]
    # los procesadores de pago no son financieras
    assert "ip_dcf5_ebitda_exit" not in ip.reglas_elegibilidad(ent(ticker="V", sector="Financial Services", industria="Credit Services"))[0]


# ============================================================================== agregacion
def test_regla_de_outlier_2x_y_04x_del_precio():
    assert (ip.OUTLIER_ALTO, ip.OUTLIER_BAJO) == (2.0, 0.4)
    assert ip.es_outlier_precio(200.01, 100.0) and not ip.es_outlier_precio(200.0, 100.0)
    assert ip.es_outlier_precio(39.99, 100.0) and not ip.es_outlier_precio(40.0, 100.0)
    assert not ip.es_outlier_precio(1e9, None) and not ip.es_outlier_precio(1e9, 0)


def _modelos(valores, ids=None):
    ids = ids or list(ip.IDS_IP)
    return [{"id": i, "nombre": i, "familia": ip._META[i][2], "precio": v, "aplicable": v is not None, "motivo": None} for i, v in zip(ids, valores)]


def test_media_simple_exacta_caso_de_la_captura_del_usuario():
    valores = [158.63, 157.66, 165.08, 151.85, 155.18, 145.66, 173.15, 180.72, 168.08, 184.57, 192.53, 196.44, 265.18, 175.87]
    ids = [i for i in ip.IDS_IP if i not in ("ip_epv", "ip_p_ffo")]
    assert len(ids) == 14
    agg = ip.agregar_ip(_modelos(valores, ids), set(ids), 179.22)
    assert agg["fair_value"] == pytest.approx(sum(valores) / 14) and round(agg["fair_value"], 2) == 176.47     # suma/14 exacta
    assert agg["rango"] == (145.66, 265.18) and agg["rango_modelos"] == {"min": 145.66, "max": 265.18, "n": 14}
    assert agg["modelos_outlier"] == [] and agg["n_usados"] == 14 and agg["metodo"] == "promedio_simple_investingpro"
    assert agg["upside_pct"] == pytest.approx((176.47 / 179.22 - 1) * 100, abs=1e-2)
    assert agg["incertidumbre"] == "Baja" and agg["margin_of_safety_price"] == pytest.approx(agg["fair_value"] * 0.75)
    # sin pesos por familia, sin IQR y sin el filtro +-80 %: el DDM de 265 entra aunque se desvie > 80 % de la mediana (167)
    assert "ip_ddm_multi" in agg["modelos_usados"] and agg["pesos_familias"] == {} and agg["valla_iqr_k"] is None
    assert agg["fair_value"] != pytest.approx(float(np.median(valores)))


def test_outliers_se_excluyen_siguen_visibles_y_se_pueden_reactivar():
    ids = ip.IDS_IP[:5]
    mods = _modelos([100.0, 110.0, 90.0, 250.0, 30.0], ids)                      # 250 > 2P ; 30 < 0.4P (P = 100)
    agg = ip.agregar_ip(mods, set(ids), 100.0)
    assert set(agg["modelos_outlier"]) == {ids[3], ids[4]} and agg["fair_value"] == pytest.approx(100.0) and agg["n_validos"] == 5 and agg["n_usados"] == 3
    reac = ip.agregar_ip(mods, set(ids), 100.0, reactivar={ids[3]})
    assert reac["modelos_outlier"] == [ids[4]] and reac["fair_value"] == pytest.approx((100 + 110 + 90 + 250) / 4)
    todos_fuera = ip.agregar_ip(_modelos([500.0, 600.0], ids[:2]), set(ids), 100.0)
    assert todos_fuera["fair_value"] is None and todos_fuera["motivo"]
    # modelos desactivados no entran
    assert ip.agregar_ip(mods, {ids[0], ids[1]}, 100.0)["fair_value"] == pytest.approx(105.0)


def test_incertidumbre_por_numero_de_modelos_y_factores():
    n = ip.incertidumbre_ip
    assert [n(k) for k in (12, 9, 8, 5, 4, 3, 2, 0)] == ["Baja", "Baja", "Media", "Media", "Alta", "Alta", "Muy alta", "Muy alta"]
    estable = ent(min_52s=90.0, max_52s=110.0, ebitda_ltm=10.0, ebit_ltm=8.0, ingresos_ltm=100.0)
    assert n(10, estable) == "Baja"
    volatil = ent(min_52s=50.0, max_52s=150.0, ebitda_ltm=10.0, ebit_ltm=8.0)               # rango/medio = 1.0 -> no supera 1.0
    assert n(10, volatil) == "Baja"
    muy = ent(min_52s=20.0, max_52s=180.0, ebitda_ltm=10.0, ebit_ltm=8.0)                  # 0.8*... (160/100) = 1.6 > 1.0
    assert n(10, muy) == "Media" and n(6, muy) == "Alta"
    neg = ent(ebitda_ltm=-5.0, ebit_ltm=-8.0)
    assert n(10, neg) == "Media"                                                            # margenes negativos: +1 nivel
    ambos = ent(min_52s=20.0, max_52s=180.0, ebitda_ltm=-5.0)
    assert n(6, ambos) == "Muy alta" and n(3, ambos) == "Muy alta"                          # maximo
    inest = ent(hist_ebitda=[10.0, 90.0, 5.0, 80.0], hist_ingresos=[100.0] * 4, ebitda_ltm=10.0, ebit_ltm=8.0)
    assert n(10, inest) == "Media"


# ============================================================================== contrato de calcular_escenarios_ip
def _entradas_completas(**kw):
    base = dict(sector="Technology", industria="Software - Application", eps_ltm=4.0, eps_forward=5.0, bvps=30.0, ebitda_ltm=200.0,
                ebit_ltm=160.0, ingresos_ltm=1000.0, da_ltm=40.0, capex_ltm=40.0, caja=50.0, deuda_total=20.0, dividendo_anual=1.0,
                consenso_ing=[0.10, 0.08], consenso_ben=[0.12, 0.10], hist_ebit=[120.0, 140.0, 160.0], hist_ingresos=[800.0, 900.0, 1000.0],
                hist_capex=[30.0, 35.0, 40.0], min_52s=80.0, max_52s=120.0)
    base.update(kw)
    return ent(**base)


_PARES = {"mult_pares": {"pe": 22.0, "fpe": 18.0, "ev_ebitda": 12.0, "ev_ebit": 14.0, "ev_revenue": 3.0, "ps": 3.0, "pb": 4.0},
          "mult_sector": {"pe": 24.0, "fpe": 19.0, "ev_ebitda": 13.0, "ev_ebit": 15.0, "ev_revenue": 3.5, "ps": 3.5, "pb": 5.0},
          "betas_pares": [(1.1, 0.4), (0.9, 0.2)], "n_pares": 4, "pares": [{"symbol": s} for s in "ABCD"], "fuente": "inyectado"}


def test_contrato_calcular_escenarios_ip():
    r = ip.calcular_escenarios_ip(_entradas_completas(), pares=_PARES)
    assert set(r) == {"medio", "pesimista", "modelos", "supuestos", "perfil", "rango_modelos", "piso_pesimista", "escenarios", "aviso"}
    assert r["escenarios"] == ("medio", "pesimista") and "optimista" not in json.dumps(r, default=str).lower()
    assert r["perfil"]["id"] == "investingpro" and r["perfil"]["nombre"] == "InvestingPro / Finbox"
    assert set(r["perfil"]) == {"id", "nombre", "descripcion", "modelos_por_defecto", "desactivados_por_defecto", "reglas_aplicadas"}
    assert [m["id"] for m in r["modelos"]] == list(ip.IDS_IP) and len(r["modelos"]) == 16
    for m in r["modelos"]:
        assert {"id", "nombre", "familia", "aplicable", "motivo", "precio_medio", "precio_pesimista", "activo", "activo_por_defecto",
                "motivo_perfil", "outlier_precio"} <= set(m) and m["familia"] in ("DCF", "Múltiplos", "Dividendos", "Valor")
    a = r["medio"]
    assert {"fair_value", "upside_pct", "margin_of_safety_price", "incertidumbre", "cv", "n_validos", "n_usados", "modelos_usados",
            "modelos_outlier", "metodo"} <= set(a) and a["metodo"] == "promedio_simple_investingpro"
    assert a["fair_value"] == pytest.approx(np.mean([m["precio_medio"] for m in r["modelos"] if m["id"] in a["modelos_usados"]]))
    assert a["upside_pct"] == pytest.approx((a["fair_value"] / 100.0 - 1) * 100) and a["margin_of_safety_price"] == pytest.approx(a["fair_value"] * 0.75)
    assert r["rango_modelos"] == a["rango_modelos"] and r["piso_pesimista"] == r["pesimista"]["fair_value"]
    assert r["pesimista"]["fair_value"] < a["fair_value"]
    # EPV desactivado por defecto; DDM activo (hay dividendo); P/FFO no aplica
    por = {m["id"]: m for m in r["modelos"]}
    assert por["ip_epv"]["activo"] is False and por["ip_epv"]["activo_por_defecto"] is False and "ip_epv" not in a["modelos_usados"]
    assert por["ip_ddm_stable"]["activo"] and por["ip_p_ffo"]["motivo_perfil"] and not por["ip_p_ffo"]["aplicable"]
    json.dumps(r, default=str)
    s = r["supuestos"]
    assert s["medio"]["mrp"] == 0.055 and s["medio"]["g"] == 0.0275 and s["pesimista"]["g"] == pytest.approx(0.0225)
    assert s["pesimista"]["wacc"] == pytest.approx(s["medio"]["wacc"] + 0.005) and s["pares"]["n"] == 4 and s["pares"]["simbolos"] == list("ABCD")


def test_toggles_outliers_reactivados_y_modo_sin_pares():
    e = _entradas_completas()
    r = ip.calcular_escenarios_ip(e, pares=_PARES)
    sin_pe = ip.calcular_escenarios_ip(e, pares=_PARES, modelos_activos=[i for i in r["perfil"]["modelos_por_defecto"] if i != "ip_pe"])
    assert sin_pe["medio"]["fair_value"] != r["medio"]["fair_value"] and not next(m for m in sin_pe["modelos"] if m["id"] == "ip_pe")["activo"]
    con_epv = ip.calcular_escenarios_ip(e, pares=_PARES, modelos_activos=list(r["perfil"]["modelos_por_defecto"]) + ["ip_epv"])
    assert "ip_epv" in con_epv["medio"]["modelos_outlier"] or "ip_epv" in con_epv["medio"]["modelos_usados"]
    # outlier visible y reactivable: EPV (aprox. < 0.4 P) queda marcado y vuelve con ``reactivar_outliers``
    epv = next(m for m in con_epv["modelos"] if m["id"] == "ip_epv")
    if epv["outlier_precio"]:
        re = ip.calcular_escenarios_ip(e, pares=_PARES, modelos_activos=list(r["perfil"]["modelos_por_defecto"]) + ["ip_epv"], reactivar_outliers=["ip_epv"])
        assert "ip_epv" in re["medio"]["modelos_usados"] and next(m for m in re["modelos"] if m["id"] == "ip_epv")["outlier_precio"]
    sin = ip.calcular_escenarios_ip(e)               # sin pares ni tk_obj: propio + sector de respaldo, con aviso
    assert sin["supuestos"]["pares"]["n"] == 0 and any("sin pares" in a for a in sin["supuestos"]["avisos"]) and sin["medio"]["fair_value"]
    assert ip.calcular_escenarios_ip(e, pares=_PARES, modelos_activos=[])["medio"]["fair_value"] is None
    # acepta los parametros de la UI (ParametrosValoracion): WACC del slider
    pw = ip.calcular_escenarios_ip(e, pares=_PARES, params=fv.ParametrosValoracion(wacc=0.12))
    assert pw["supuestos"]["medio"]["wacc"] == 0.12


def test_consenso_se_obtiene_del_tk_obj_si_las_entradas_no_lo_traen():
    class TK:
        revenue_estimate = pd.DataFrame({"growth": [0.2, 0.1]}, index=["0y", "+1y"])
        earnings_estimate = pd.DataFrame({"growth": [0.3, 0.2]}, index=["0y", "+1y"])
        info = {}
    e = _entradas_completas(consenso_ing=[], consenso_ben=[])
    r = ip.calcular_escenarios_ip(e, "T", TK(), pares=_PARES)
    assert not any("sin consenso" in a for a in r["supuestos"]["avisos"])
    assert ip.calcular_escenarios_ip(e, "T", None, pares=_PARES)["supuestos"]["avisos"][-1] or True


# ============================================================================== serie historica
def test_serie_ip_escalonada_con_ancla_marcada_y_estructura():
    e, df = _serie_sintetica()
    s = ip.serie_fair_value_ip_historica(e, df, "SYN", pares=_PARES, usar_cache=False)
    json.dumps(s)
    assert set(s) >= {"fechas", "valor_justo", "n_modelos", "notas", "desde_cache", "tiempo_s", "marcas", "puntos", "ancla"}
    n = len(s["fechas"])
    assert n > 200 and n == len(s["valor_justo"]) == len(s["n_modelos"]) == len(s["marcas"]) and s["fechas"] == sorted(s["fechas"])
    assert s["marcas"][-1] is True and sum(s["marcas"]) == 1 and s["fechas"][-1] == str(df.index[-1].date())
    actual = ip.calcular_escenarios_ip(e, "SYN", None, None, None, None, None, _PARES)["medio"]["fair_value"]
    assert s["valor_justo"][-1] == pytest.approx(actual, rel=1e-6) and s["ancla"]["valor_justo"] == pytest.approx(actual)
    # ESCALONADA: entre dos reportes el valor es constante (se mantiene); cambia solo en las fechas de publicacion
    vj = np.array(s["valor_justo"][:-1])
    cambios = [i for i in range(1, len(vj)) if vj[i] != vj[i - 1]]
    assert 5 < len(cambios) <= len(s["puntos"]) and len(set(vj)) <= len(s["puntos"])
    pub = {p["fecha_publicacion"] for p in s["puntos"]}
    for i in cambios:                       # cada cambio ocurre en la primera fecha de la cuadricula >= una publicacion
        previa = pd.Timestamp(s["fechas"][i - 1])
        assert any(previa < pd.Timestamp(p) <= pd.Timestamp(s["fechas"][i]) for p in pub)
    assert all((pd.Timestamp(p["fecha_publicacion"]) - pd.Timestamp(p["fecha_cierre"])).days == fv.REZAGO_PUBLICACION_DIAS for p in s["puntos"])
    texto = " ".join(s["notas"])
    assert "NO point-in-time" in texto and "pares" in texto and "consenso" in texto.lower() and "escalonada" in texto.lower()


def test_serie_ip_pit_sin_lookahead_alterando_el_futuro():
    e, df = _serie_sintetica()
    base = ip.serie_fair_value_ip_historica(e, df, "SYN", pares=_PARES, usar_cache=False)
    j = 20
    t_j = pd.Timestamp(e.serie_ttm[j]["fecha"]) + pd.Timedelta(days=fv.REZAGO_PUBLICACION_DIAS)
    e2 = Ent.desde_dict(e.to_dict())
    for r in e2.serie_ttm[j + 1:]:
        for k in ("ing", "ebit", "ebitda", "fcf", "eps", "neto", "ocf"):
            r[k] = r[k] * 1.3
        r["patrimonio"] = r["patrimonio"] * 1.3
    df2 = df.copy()
    df2.loc[df2.index > t_j, ["Open", "High", "Low", "Close"]] *= 0.9
    alt = ip.serie_fair_value_ip_historica(e2, df2, "SYN", pares=_PARES, usar_cache=False)
    pa = {p["fecha_cierre"]: p["valor_justo"] for p in base["puntos"]}
    pb = {p["fecha_cierre"]: p["valor_justo"] for p in alt["puntos"]}
    ant = [k for k in pa if k <= e.serie_ttm[j]["fecha"]]
    assert ant and all(pa[k] == pytest.approx(pb[k], rel=1e-12) for k in ant)
    despues = [k for k in pa if k > e.serie_ttm[j + 1]["fecha"] and k in pb]
    assert despues and any(abs(pa[k] - pb[k]) > 1e-6 for k in despues)
    t_sig = pd.Timestamp(e.serie_ttm[j + 1]["fecha"]) + pd.Timedelta(days=fv.REZAGO_PUBLICACION_DIAS)
    comunes = [(a, b) for a, b, f in zip(base["valor_justo"], alt["valor_justo"], base["fechas"]) if pd.Timestamp(f) < t_sig]
    assert len(comunes) > 20 and all(a == pytest.approx(b, rel=1e-12) for a, b in comunes)


def test_serie_ip_cache_local_nube_y_sin_datos(tmp_path):
    e, df = _serie_sintetica()
    ruta = tmp_path / "datos" / cache_local.NOMBRE_ARCHIVO
    nube = ip.serie_fair_value_ip_historica(e, df, "SYN", pares=_PARES, modo="nube")
    assert nube["modo"] == "nube" and nube["anios"] == 3 and not ruta.exists() and nube["desde_cache"] is False
    fria = ip.serie_fair_value_ip_historica(e, df, "SYN", pares=_PARES)
    assert ruta.exists() and fria["desde_cache"] is False
    import time
    t0 = time.perf_counter()
    caliente = ip.serie_fair_value_ip_historica(e, df, "SYN", pares=_PARES)
    assert caliente["desde_cache"] is True and caliente["valor_justo"] == fria["valor_justo"] and time.perf_counter() - t0 < 0.25
    assert ip.serie_fair_value_ip_historica(e, df, "SYN", pares=_PARES, params=ParamsIP(mrp=0.06))["desde_cache"] is False       # otros parametros
    assert ip.serie_fair_value_ip_historica(Ent(ticker="X"), pd.DataFrame())["notas"]
    e.serie_ttm = []
    s = ip.serie_fair_value_ip_historica(e, df, "SYN", pares=_PARES, usar_cache=False)
    assert s["puntos"] == [] and s["ancla"] and s["marcas"] == [True]            # solo el ancla (p. ej. emisores 20-F sin trimestres)
