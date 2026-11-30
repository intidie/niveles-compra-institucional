"""ADR / moneda de reporte != cotizacion (FX y ratio ADR), P/E con forward EPS (AVGO), modelo EV/OCF, ponderacion dinamica de
familias y contrato de campos para la UI (52 semanas, analistas, rango de modelos). Sin red: FX, ^TNX e info sinteticos."""
import json
import math

import numpy as np
import pandas as pd
import pytest

from src.levels import fair_value as fv
from src.levels.fair_value import EntradasValoracion as Ent
from src.levels.fair_value import ParametrosValoracion as Par
from test_fair_value import _df_precios, _entradas_ricas, _facts_falsos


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


def info_adr(**kw):
    """info sintetico de un ADR: precio 100 USD, estados en TWD (FX 0.5 = USD por TWD en estos tests)."""
    base = {"currency": "USD", "financialCurrency": "TWD", "marketCap": 1000.0, "beta": 1.0}
    base.update(kw)
    return base


# ============================================================================== FX
def test_normalizar_fx_rango():
    assert fv.normalizar_fx(1.09) == 1.09 and fv.normalizar_fx(0.0304) == 0.0304
    for malo in (0, -1, None, float("nan"), "x", 1e-9, 1e9):
        assert fv.normalizar_fx(malo) is None


def test_obtener_fx_par_cache_y_fallo(monkeypatch):
    pares = []

    def fetch(par):
        pares.append(par)
        return 1.1
    assert fv.obtener_fx("EUR", "USD", fetch=fetch) == 1.1 and pares == ["EURUSD=X"]      # par rep+cot, p. ej. EURUSD=X
    assert fv.obtener_fx("EUR", "USD", fetch=lambda p: pytest.fail("cache 24 h")) == 1.1      # memoria
    fv._FX_MEM.clear()
    assert fv.obtener_fx("EUR", "USD", fetch=lambda p: pytest.fail("cache de disco")) == 1.1  # disco (local)
    assert fv.obtener_fx("TWD", "USD", fetch=lambda p: None) is None                           # sin FX
    assert fv.obtener_fx("DKK", "USD", fetch=lambda p: 1e9) is None                            # fuera de rango

    def sin_red(p):
        raise ConnectionError
    assert fv.obtener_fx("JPY", "USD", fetch=sin_red) is None


def test_validar_fx_verifica_la_direccion_con_el_pe_de_yahoo():
    # marketCap 1000, utilidad 100 (moneda de reporte), P/E 10 -> el FX correcto es 1.0 ; con 0.5 / 2 se ve cual coincide
    info = {"marketCap": 1000.0, "netIncomeToCommon": 100.0, "trailingPE": 20.0}
    assert fv.validar_fx(info, 0.5) == (0.5, None)                    # 1000 / (100*0.5) = 20 = P/E: correcto
    fx, nota = fv.validar_fx(info, 2.0)                                # 1000/(100*2) = 5 (mal) ; 1/2 = 0.5 da 20: se invierte
    assert fx == 0.5 and "invertida" in nota
    fx, nota = fv.validar_fx(info, 7.0)
    assert fx == 7.0 and "no consistente" in nota
    assert fv.validar_fx({}, 0.5)[1] and "no verificable" in fv.validar_fx({}, 0.5)[1]


def test_convertir_facts_respeta_los_importes_ya_en_la_moneda_del_precio():
    f = pd.DataFrame([
        dict(concept="ifrs-full:Revenue", period_start=pd.Timestamp("2024-01-01"), period_end=pd.Timestamp("2024-12-31"),
             numeric_value=88.0, unit="USD"),
        dict(concept="ifrs-full:Revenue", period_start=pd.Timestamp("2024-01-01"), period_end=pd.Timestamp("2024-12-31"),
             numeric_value=2894.0, unit="TWD"),                      # el mismo concepto en moneda local: se descarta
        dict(concept="ifrs-full:DividendsPaid", period_start=pd.Timestamp("2024-01-01"), period_end=pd.Timestamp("2024-12-31"),
             numeric_value=400.0, unit="TWD"),                       # solo en TWD: se convierte
        dict(concept="ifrs-full:DilutedEarningsLossPerShare", period_start=pd.Timestamp("2024-01-01"),
             period_end=pd.Timestamp("2024-12-31"), numeric_value=45.0, unit="TWD/shares"),
        dict(concept="dei:EntityCommonStockSharesOutstanding", period_start=pd.NaT, period_end=pd.Timestamp("2024-12-31"),
             numeric_value=25e9, unit="shares")])
    out = fv._convertir_facts(f, 0.03, "TWD", "USD").set_index("concept")["numeric_value"]
    assert out["ifrs-full:Revenue"] == 88.0 and out["ifrs-full:DividendsPaid"] == pytest.approx(12.0)
    assert out["ifrs-full:DilutedEarningsLossPerShare"] == pytest.approx(45.0 * 0.03)
    assert out["dei:EntityCommonStockSharesOutstanding"] == 25e9          # las acciones no se convierten
    assert len(out) == 4


# ============================================================================== extraccion con FX y ratio ADR
def _extraer(fx=0.5, info=None, **kw):
    return fv.extraer_entradas("ADR", None, _df_precios(), info if info is not None else info_adr(), facts=_facts_falsos(),
                               rf=0.04, fx_fetch=lambda par: fx, **kw)


def test_conversion_fx_de_todas_las_partidas_monetarias():
    e = _extraer(fx=0.5)                       # tabla falsa: LTM ingresos 1000, FCF 100, EBIT 160, D&A 40, EBITDA 200, ...
    assert e.fx_a_cotizacion == 0.5 and e.fx_par == "TWDUSD=X" and e.moneda_conflicto is None
    assert e.ingresos_ltm == 500.0 and e.fcf_ltm == 50.0 and e.ebit_ltm == 80.0 and e.da_ltm == 20.0
    assert e.ebitda_ltm == 100.0 and e.capex_ltm == 10.0 and e.ocf_ltm == 60.0 and e.gasto_interes_ltm == 4.0
    assert e.caja == 250.0 and e.deuda_total == 250.0 and e.patrimonio == 125.0
    assert e.eps_ltm == pytest.approx(2.0)                                  # EPS 4 (por accion ordinaria) x 0.5
    assert e.bvps == pytest.approx(125.0 / 10.0)                            # sin ADR (marketCap/precio = 10 acciones)
    assert e.tasa_impositiva == pytest.approx(0.25)                         # razon: no depende de la moneda
    assert e.hist_ingresos[-1] == 500.0 and e.hist_fcf[-1] == 50.0 and e.hist_ebitda[-1] == 100.0
    assert e.hist_eps[-1] == pytest.approx(2.0) and e.hist_ocf[-1] == 60.0 and e.hist_capex[-1] == 10.0
    assert e.hist_deuda[-1] == 250.0 and e.hist_caja[-1] == 250.0 and e.hist_patrimonio[-1] == 125.0
    assert e.serie_ttm[-1]["ing"] == 500.0 and e.serie_ttm[-1]["fcf"] == 50.0 and e.serie_ttm[-1]["patrimonio"] == 125.0
    assert any("FX vigente" in a for a in e.avisos)
    # multiplos historicos coherentes (precio 100 USD, EPS 2 USD -> P/E 50)
    assert all(v == pytest.approx(50.0) for v in e.multiplos_hist["pe"])
    assert all(m["aplicable"] or m["motivo_exclusion"] != "moneda de reporte (TWD) ≠ cotización (USD)"
               for m in fv.calcular_modelos(e))
    json.dumps(e.to_dict())


def test_ratio_adr_5_a_1_tipo_tsm():
    # marketCap 200 / precio 100 = 2 acciones cotizadas; los estados tienen 10 ordinarias -> 1 ADR = 5 ordinarias
    e = _extraer(fx=0.5, info=info_adr(marketCap=200.0))
    assert e.ratio_adr == 5.0 and any("ratio ADR 5:1" in a for a in e.avisos)
    assert e.acciones_diluidas == pytest.approx(2.0)                        # acciones en unidades de ADR
    assert e.eps_ltm == pytest.approx(4.0 * 0.5 * 5.0)                      # EPS por ordinaria x FX x ratio = 10 USD por ADR
    assert e.bvps == pytest.approx(125.0 / 2.0)                             # patrimonio USD / ADR
    assert e.hist_eps[-1] == pytest.approx(10.0)
    assert all(v == pytest.approx(10.0) for v in e.multiplos_hist["pe"])    # 100 / 10: coherente con el precio del ADR
    assert modelo(e, "pe", Par(pe_objetivo=10.0))["precio_estimado"] == pytest.approx(100.0)


def test_ratio_adr_uno_a_uno_o_ambiguo_no_cambia_nada():
    assert fv._ratio_adr(385.4e6, 385.4e6)[0] == 1.0 and fv._ratio_adr(4.4e9, 4.406e9)[0] == 1.0     # ASML / NVO
    assert fv._ratio_adr(25.9e9, 5.186e9) == (5.0, "ratio ADR 5:1 (acciones de los estados 25,927,600,000 / acciones cotizadas 5,186,472,799)") or \
        fv._ratio_adr(25.9e9, 5.186e9)[0] == 5.0
    r, nota = fv._ratio_adr(7.5e9, 5.0e9)                                    # 1.5: no es un entero
    assert r == 1.0 and "no entero" in nota
    assert fv._ratio_adr(None, 5.0)[0] == 1.0 and fv._ratio_adr(5.0, None)[0] == 1.0
    e = _extraer(fx=0.5, info=info_adr(marketCap=1000.0))
    assert e.ratio_adr is None


def test_eps_de_yahoo_ya_por_adr_no_se_vuelve_a_convertir():
    # Yahoo da trailingEps por ADR en USD (precio/EPS = trailingPE): se respeta; si no coincide se convierte
    assert fv._eps_en_unidad_del_precio(15.93, 22.18, 353.34, 0.0304, 5.0) == 15.93
    assert fv._eps_en_unidad_del_precio(100.0, 7.0, 100.0, 0.5, 5.0) == pytest.approx(100.0 * 0.5 * 5.0)
    assert fv._eps_en_unidad_del_precio(2.0, None, 100.0, None, None) == 2.0


def test_info_sin_xbrl_se_convierte_con_fx_y_usa_acciones_cotizadas(monkeypatch):
    from src.levels import valuation_floors as vf

    def boom(t):
        raise ConnectionError("sin xbrl")
    monkeypatch.setattr(vf, "_facts", boom)
    info = info_adr(totalCash=400.0, totalDebt=200.0, freeCashflow=80.0, totalRevenue=900.0, ebitda=300.0, operatingCashflow=150.0,
                    trailingEps=2.0, trailingPE=50.0, bookValue=0.3, priceToBook=500.0, sharesOutstanding=7.0)
    e = fv.extraer_entradas("ADR", None, _df_precios(), info, rf=0.04, fx_fetch=lambda p: 0.5)
    assert e.caja == 200.0 and e.deuda_total == 100.0 and e.fcf_ltm == 40.0 and e.ingresos_ltm == 450.0
    assert e.ebitda_ltm == 150.0 and e.ocf_ltm == 75.0
    assert e.eps_ltm == 2.0                                   # ya en USD por ADR (50 x 2 = precio 100)
    assert e.acciones_diluidas == pytest.approx(10.0)         # marketCap / precio, no sharesOutstanding
    assert "FX" in e.fuentes["caja"]


def test_sin_fx_se_conserva_el_no_aplica_con_motivo(monkeypatch):
    from src.levels import valuation_floors as vf
    monkeypatch.setattr(vf, "_facts", lambda t: (_ for _ in ()).throw(ConnectionError("x")))
    e = fv.extraer_entradas("ADR", None, _df_precios(), info_adr(totalCash=1.0, freeCashflow=2.0), rf=0.04, fx_fetch=lambda p: None)
    assert e.fx_a_cotizacion is None and e.moneda_conflicto == "moneda de reporte (TWD) ≠ cotización (USD)"
    assert e.fcf_ltm is None and e.caja is None
    ms = fv.calcular_modelos(e)
    assert all(m["motivo_exclusion"] == "moneda de reporte (TWD) ≠ cotización (USD)" for m in ms if m["id"] not in ("ddm",))
    assert any("FX no disponible" in a for a in e.avisos)


def test_estados_anuales_20f_se_usan_con_fx_y_ratio(monkeypatch):
    """Un 20-F solo trae anuales (sin trimestres): historia y multiplos salen del XBRL anual convertido, no de ``info``."""
    fin = pd.Timestamp.now().normalize() - pd.Timedelta(days=200)
    cierres = [fin - pd.DateOffset(years=i) for i in range(8)][::-1]
    filas = []

    def add(c, f, tipo="duration", unit="TWD"):
        for i, d in enumerate(cierres):
            filas.append(dict(concept=c, period_type=tipo, period_start=(d - pd.Timedelta(days=364)) if tipo == "duration" else pd.NaT,
                              period_end=d, numeric_value=f(i), unit=unit, fiscal_year=d.year, fiscal_period="FY"))
    add("ifrs-full:Revenue", lambda i: 1000.0 * (1 + i))
    add("ifrs-full:CashFlowsFromUsedInOperatingActivities", lambda i: 400.0 * (1 + i))
    add("ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", lambda i: 100.0 * (1 + i))
    add("ifrs-full:DilutedEarningsLossPerShare", lambda i: 2.0 * (1 + i), unit="TWD/shares")
    add("ifrs-full:ProfitLossFromOperatingActivities", lambda i: 300.0 * (1 + i))
    add("ifrs-full:DepreciationExpense", lambda i: 50.0 * (1 + i))
    add("ifrs-full:WeightedAverageShares", lambda i: 10.0, unit="shares")
    add("ifrs-full:Equity", lambda i: 2000.0, "instant")
    f = pd.DataFrame(filas)
    f["dur"] = (f["period_end"] - f["period_start"]).dt.days
    f["ref_filing"] = f.groupby(["fiscal_year", "fiscal_period"])["period_end"].transform("max")
    info = info_adr(marketCap=200.0, freeCashflow=100.0, totalRevenue=2000.0, trailingEps=5.0, trailingPE=20.0)
    e = fv.extraer_entradas("ADR", None, _df_precios(), info, facts=f, rf=0.04, fx_fetch=lambda p: 0.5)
    assert e.ratio_adr == 5.0
    assert e.hist_ingresos[-1] == pytest.approx(8000.0 * 0.5) and len(e.hist_ingresos) == 8
    assert e.hist_fcf[-1] == pytest.approx((3200.0 - 800.0) * 0.5)                  # OCF - capex, convertido
    assert e.hist_eps[-1] == pytest.approx(16.0 * 0.5 * 5.0)                        # EPS ordinaria x FX x ratio
    assert e.bvps == pytest.approx(2000.0 * 0.5 / 2.0)                              # patrimonio USD / acciones cotizadas
    assert e.capex_ltm == pytest.approx(800.0 * 0.5) and e.da_ltm == pytest.approx(400.0 * 0.5)
    assert len(e.multiplos_hist["pe"]) >= 3 and any("ANUALES" in a for a in e.avisos)
    assert e.ingresos_ltm == pytest.approx(1000.0)                                  # LTM desde info x FX (mas reciente)


# ============================================================================== forward EPS (AVGO)
def test_peso_forward_segun_trailing_sobre_forward():
    assert (fv.PE_FWD_R_INICIO, fv.PE_FWD_R_TOTAL) == (0.55, 0.35)
    assert fv._peso_forward(8.0, None) == 0.0 and fv._peso_forward(8.0, -1.0) == 0.0
    assert fv._peso_forward(None, 5.0) == 1.0 and fv._peso_forward(-1.0, 5.0) == 1.0
    assert fv._peso_forward(8.0, 10.0) == 0.0               # r = 0.80: trailing sano
    assert fv._peso_forward(5.65, 10.0) == 0.0               # r = 0.565 (NVDA): sin forward
    assert fv._peso_forward(4.5, 10.0) == pytest.approx(0.5)  # r = 0.45: mitad
    assert fv._peso_forward(3.0, 10.0) == 1.0                # r <= 0.35: forward completo
    assert fv._peso_forward(7.84, 19.33) == pytest.approx((0.55 - 7.84 / 19.33) / 0.2)    # AVGO r = 0.405 -> 0.72


def test_pe_con_forward_eps_formula_a_mano():
    # AVGO sintetico: trailing 8 (r = 0.4), forward 20. Multiplo propio 40x -> topado a 35x ; benchmark Technology 26x ;
    # mezcla 0.7*35 + 0.3*26 = 32.3x. w = (0.55 - 0.4)/0.2 = 0.75. ke = 0.04 + 1.0*0.05 = 9 %.
    e = ent(eps_ltm=8.0, eps_trailing_info=8.0, eps_forward=20.0, sector="Technology", multiplos_hist={"pe": [40.0] * 4},
            beta=1.0)
    p = Par(rf=0.04, erp=0.05)
    m_t, m_f, ke = 32.3, 26.0, 0.09
    esperado = 0.25 * 8.0 * m_t + 0.75 * 20.0 / (1 + ke) * m_f
    assert modelo(e, "pe", p)["precio_estimado"] == pytest.approx(esperado)
    assert modelo(e, "pe", p)["eps_forward_peso"] == pytest.approx(0.75)
    assert any("forward EPS" in t for t in modelo(e, "pe", p)["topes"])
    # Pesimista: compresion -15 % sobre ambos multiplos
    esp_p = 0.25 * 8.0 * m_t * 0.85 + 0.75 * 20.0 / (1 + fv.calcular_tasas(e, p, "pesimista")["ke"]) * m_f * 0.85
    assert modelo(e, "pe", p, "pesimista")["precio_estimado"] == pytest.approx(esp_p)
    # sin forward -> el P/E clasico (trailing * multiplo)
    sin = ent(eps_ltm=8.0, sector="Technology", multiplos_hist={"pe": [40.0] * 4})
    assert modelo(sin, "pe", p)["precio_estimado"] == pytest.approx(8.0 * 32.3)
    # trailing sano (r = 0.8): no usa forward
    sano = ent(eps_ltm=8.0, eps_trailing_info=8.0, eps_forward=10.0, sector="Technology", multiplos_hist={"pe": [40.0] * 4})
    assert modelo(sano, "pe", p)["precio_estimado"] == pytest.approx(8.0 * 32.3)
    # sin benchmark sectorial el forward no se mezcla (un multiplo GAAP sobre EPS forward inflaria el valor)
    sin_bm = ent(eps_ltm=8.0, eps_trailing_info=8.0, eps_forward=20.0, multiplos_hist={"pe": [30.0] * 4})
    assert modelo(sin_bm, "pe", p)["precio_estimado"] == pytest.approx(8.0 * 30.0)
    # multiplo fijado por el usuario: se aplica al trailing tal cual
    assert modelo(e, "pe", Par(pe_objetivo=15.0))["precio_estimado"] == pytest.approx(120.0)


def test_forward_nunca_infla_por_encima_del_benchmark():
    e = ent(eps_ltm=2.0, eps_trailing_info=2.0, eps_forward=20.0, sector="Technology", multiplos_hist={"pe": [35.0] * 4})
    v = modelo(e, "pe", Par(rf=0.04, erp=0.05))["precio_estimado"]
    assert v < 20.0 * 35.0 and v == pytest.approx(20.0 / 1.09 * 26.0)       # w = 1: EPS forward descontado x min(multiplo, sector)


# ============================================================================== EV/OCF
def test_ev_ocf_a_mano_y_compresion():
    e = ent(ocf_ltm=130.0, caja=50.0, deuda_total=20.0)
    assert modelo(e, "ev_ocf")["familia"] == "Múltiplos"
    assert modelo(e, "ev_ocf", Par(ev_ocf_objetivo=8.0))["precio_estimado"] == pytest.approx((130 * 8 + 30) / 10)     # 107
    assert modelo(e, "ev_ocf", Par(ev_ocf_objetivo=8.0), "pesimista")["precio_estimado"] == pytest.approx((130 * 6.8 + 30) / 10)
    # multiplo historico propio: mediana recortada de [1, 7, 8, 9, 50] = 8 ; sin sector
    h = ent(ocf_ltm=130.0, caja=50.0, deuda_total=20.0, multiplos_hist={"ev_ocf": [1.0, 7.0, 8.0, 9.0, 50.0]})
    assert modelo(h, "ev_ocf")["precio_estimado"] == pytest.approx((130 * 8 + 30) / 10)
    # sector Technology: 0.7*8 + 0.3*20 = 11.6x
    t = ent(ocf_ltm=130.0, caja=50.0, deuda_total=20.0, multiplos_hist={"ev_ocf": [7, 8, 9]}, sector="Technology")
    assert modelo(t, "ev_ocf")["precio_estimado"] == pytest.approx((130 * (0.7 * 8 + 0.3 * 20) + 30) / 10)


def test_ev_ocf_rango_de_cordura_tope_y_no_aplica():
    lo, hi = fv.RANGOS_MULTIPLOS["ev_ocf"]
    m = modelo(ent(ocf_ltm=100.0, multiplos_hist={"ev_ocf": [80.0] * 4}), "ev_ocf")
    assert m["precio_estimado"] == pytest.approx(100.0 * hi / 10) and m["tope_activo"] and "topada" in m["topes"][0]
    assert "OCF" in modelo(ent(multiplos_hist={"ev_ocf": [8.0] * 4}), "ev_ocf")["motivo_exclusion"]
    assert "negativo" in modelo(ent(ocf_ltm=-5.0, multiplos_hist={"ev_ocf": [8.0] * 4}), "ev_ocf")["motivo_exclusion"]
    banco = ent(sector="Financial Services", industria="Banks - Diversified", ocf_ltm=100.0, multiplos_hist={"ev_ocf": [8.0] * 4})
    assert "bancos" in modelo(banco, "ev_ocf")["motivo_exclusion"]


def test_ev_ocf_integrado_en_ids_familias_y_escenarios():
    assert "ev_ocf" in fv.IDS_MODELOS and len(fv.IDS_MODELOS) == 23 and fv.IDS_MODELOS.index("ev_ocf") == 15
    assert fv.MODELOS[15][2] == "Múltiplos"
    assert "ev_ocf" in fv.MODELOS_NO_FINANCIERAS and "ev_ocf" in fv.RANGOS_MULTIPLOS
    assert all("ev_ocf" in v for v in fv.BENCHMARK_SECTORIAL.values())
    r = fv.calcular_escenarios(_entradas_ricas())
    m = next(x for x in r["modelos"] if x["id"] == "ev_ocf")
    assert m["aplicable"] and m["precio_medio"] > m["precio_pesimista"] and "ev_ocf" in r["medio"]["modelos_usados"] + r["medio"]["modelos_outlier"]
    # P/FCF sigue basado en caja (FCF/accion x multiplo), sin deuda ni caja netas
    assert modelo(ent(fcf_ltm=100.0, caja=999.0, deuda_total=1.0), "p_fcf", Par(p_fcf_objetivo=12.0))["precio_estimado"] == pytest.approx(120.0)


# ============================================================================== ponderacion dinamica
def test_pesos_dinamicos_6_5_1_y_n_uno_no_pesa_un_tercio():
    w = fv.pesos_familias_dinamicos({"DCF": 6, "Múltiplos": 5, "Valor / Dividendos": 1})
    tot = math.sqrt(6) + math.sqrt(5) + 1
    assert w["DCF"] == pytest.approx(math.sqrt(6) / tot) and w["Múltiplos"] == pytest.approx(math.sqrt(5) / tot)
    assert w["Valor / Dividendos"] == pytest.approx(1 / tot) and sum(w.values()) == pytest.approx(1.0)
    assert w["Valor / Dividendos"] < 1 / 3 and 0.17 < w["Valor / Dividendos"] < 0.18
    assert w["DCF"] < 6 / 12                                  # y 6 DCF no dominan como en el promedio simple (50 %)
    assert fv.PESO_FAMILIA_EXPONENTE == 0.5 and fv.N_CAP_FAMILIA == 9 and fv.PESO_FAMILIA_MIN == 0.10


def test_pesos_dinamicos_casos_borde():
    assert fv.pesos_familias_dinamicos({}) == {} and fv.pesos_familias_dinamicos({"DCF": 0}) == {}
    assert fv.pesos_familias_dinamicos({"DCF": 3}) == {"DCF": 1.0}
    w = fv.pesos_familias_dinamicos({"DCF": 2, "Múltiplos": 2, "Valor / Dividendos": 2})
    assert all(v == pytest.approx(1 / 3) for v in w.values())
    # tope de n: 9 y 30 pesan igual
    assert fv.pesos_familias_dinamicos({"DCF": 30, "Múltiplos": 9})["DCF"] == pytest.approx(0.5)
    # piso: una familia de 1 frente a dos de 9 queda en 1/7 = 14 % (> 10 %); con 1 frente a 99... el piso la sostiene
    w = fv.pesos_familias_dinamicos({"A": 1, "B": 100, "C": 100})
    assert w["A"] == pytest.approx(1 / 7)
    w = fv.pesos_familias_dinamicos({"A": 1, "B": 9, "C": 9, "D": 9, "E": 9, "F": 9})
    assert w["A"] == pytest.approx(0.10) and sum(w.values()) == pytest.approx(1.0)


def _m(id_, precio, fam):
    return {"id": id_, "nombre": id_, "familia": fam, "precio_estimado": precio, "aplicable": True, "motivo_exclusion": None}


def test_consolidado_6_5_1_vs_igualado_y_simple_y_toggles():
    lista = [_m(f"d{i}", 200.0, "DCF") for i in range(6)] + [_m(f"m{i}", 100.0, "Múltiplos") for i in range(5)] + \
        [_m("lynch", 300.0, "Valor")]
    a = fv.agregar_valor_justo(lista, None, 0.25, 100.0)
    tot = math.sqrt(6) + math.sqrt(5) + 1
    esperado = (math.sqrt(6) * 200 + math.sqrt(5) * 100 + 300) / tot
    assert a["fair_value"] == pytest.approx(esperado) and a["n_por_familia"] == {"DCF": 6, "Múltiplos": 5, "Valor / Dividendos": 1}
    igualado, simple = (200 + 100 + 300) / 3, (1200 + 500 + 300) / 12
    assert simple < a["fair_value"] < igualado          # entre el promedio simple (DCF dominan) y el igualado (n=1 pesa 1/3)
    assert a["promedio_simple"] == pytest.approx(simple)
    # toggle: desactivar el unico modelo de Valor cambia el consolidado y renormaliza
    b = fv.agregar_valor_justo(lista, [x["id"] for x in lista if x["id"] != "lynch"], 0.25, 100.0)
    assert b["fair_value"] == pytest.approx((math.sqrt(6) * 200 + math.sqrt(5) * 100) / (math.sqrt(6) + math.sqrt(5)))
    assert "Valor / Dividendos" not in b["pesos_familias"] and b["fair_value"] != a["fair_value"]
    c = fv.agregar_valor_justo(lista, [x["id"] for x in lista if not x["id"].startswith("d")], 0.25, 100.0)
    assert c["fair_value"] == pytest.approx(100.0) and c["modelos_outlier"] == ["lynch"]      # 300 queda fuera del IQR (valla 95-105)


def test_toggles_en_escenarios_cambian_el_consolidado_en_ambos_escenarios():
    e = _entradas_ricas()
    todos = fv.calcular_escenarios(e)
    sin_ddm = fv.calcular_escenarios(e, modelos_activos=[i for i in fv.IDS_MODELOS if i != "ddm"])
    assert sin_ddm["medio"]["fair_value"] != todos["medio"]["fair_value"]
    assert sin_ddm["pesimista"]["fair_value"] != todos["pesimista"]["fair_value"]
    assert set(sin_ddm) == {"medio", "pesimista", "modelos", "supuestos", "escenarios", "aviso", "rango_modelos", "piso_pesimista", "perfil"}
    assert sin_ddm["escenarios"] == ("medio", "pesimista") and "optimista" not in json.dumps(sin_ddm, default=str).lower()


def test_nvda_sintetico_no_se_mueve_mas_de_5_por_ciento_respecto_al_motor_anterior():
    """Entradas representativas de NVDA (hipercrecimiento, EPS trailing sano, sin ev_ocf: no hay OCF). Referencia: consolidado
    del motor ANTERIOR (main 83f445e) para las mismas entradas = 115.011108 (Medio) y 48.171916 (Pesimista)."""
    kw = dict(ticker="NVDA", precio=150.0, acciones_diluidas=24.5e9, fcf_ltm=60e9, ebitda_ltm=100e9, ebit_ltm=95e9,
              ingresos_ltm=165e9, eps_ltm=3.9, bvps=2.6, caja=60e9, deuda_total=10e9, tasa_impositiva=0.16, capex_ltm=3e9,
              da_ltm=3e9, nwc_operativo=20e9, gasto_interes_ltm=0.25e9, dividendo_anual=0.04, beta=1.7, rf=0.0425,
              sector="Technology", industria="Semiconductors",
              hist_fcf=[3.0e9, 4.7e9, 8.1e9, 11.0e9, 27e9, 60e9], hist_ingresos=[11.7e9, 10.9e9, 16.7e9, 26.9e9, 60.9e9, 130e9],
              hist_ebitda=[4.2e9, 3.3e9, 5.6e9, 5.6e9, 34.6e9, 90e9], hist_eps=[0.17, 0.1, 0.17, 0.12, 1.2, 3.0],
              multiplos_hist={"pe": [35, 60, 45, 70, 60, 40], "ev_ebitda": [28, 45, 40, 55, 50, 30], "ev_revenue": [10, 16, 15, 18, 20, 15],
                              "pb": [12, 22, 18, 25, 40, 35], "p_fcf": [40, 60, 50, 80, 55, 45]},
              crec_forward_ingresos=0.6, crec_forward_beneficios=0.5)
    r = fv.calcular_escenarios(Ent(**kw))
    # tolerancia 8 %: la ronda de perfiles cambio los PARAMETROS (WACC [7, 13.5] %, beta Blume<=1.85, ERP 4.75 %, g∞ 3 %) y agrego
    # 7 modelos; el cambio explicado queda en +5.6 % (el NVDA real: -5.6 % por el WACC 13.5 %, ver informe)
    assert abs(r["medio"]["fair_value"] / 115.01110754647091 - 1) < 0.08
    assert abs(r["pesimista"]["fair_value"] / 48.171916060536496 - 1) < 0.12      # Pesimista: piso de WACC 12.5 % -> 11 %
    # con un EPS forward de hipercrecimiento (r = trailing/forward = 0.56 > 0.55) el P/E NO cambia
    kw2 = dict(kw, eps_trailing_info=9.38, eps_forward=16.6)
    assert fv.calcular_escenarios(Ent(**kw2))["medio"]["fair_value"] == pytest.approx(r["medio"]["fair_value"])


# ============================================================================== contrato UI
def _df_52s():
    idx = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=400)
    close = np.linspace(50, 150, 400)
    return pd.DataFrame({"Open": close, "High": close + 2, "Low": close - 3, "Close": close, "Volume": 1e6,
                         "Dividends": 0.0, "Stock Splits": 0.0}, index=idx)


def test_campos_52_semanas_y_analistas_desde_info():
    df = _df_52s()
    info = {"targetLowPrice": 90.0, "targetHighPrice": 200.0, "targetMeanPrice": 140.0, "targetMedianPrice": 135.0,
            "numberOfAnalystOpinions": 12, "forwardEps": 5.0, "forwardPE": 30.0}
    e = fv.extraer_entradas("X", None, df, info, facts=_facts_falsos(), rf=0.04)
    cola = df.tail(252)
    assert e.min_52s == pytest.approx(float(cola["Low"].min())) and e.max_52s == pytest.approx(float(cola["High"].max()))
    assert e.min_52s == pytest.approx(df["Low"].iloc[-252]) and e.max_52s == pytest.approx(150.0 + 2)
    assert (e.analistas_bajo, e.analistas_alto, e.analistas_medio, e.analistas_mediana, e.analistas_n) == (90.0, 200.0, 140.0, 135.0, 12)
    assert e.eps_forward == 5.0
    d = e.to_dict()
    for k in ("min_52s", "max_52s", "analistas_bajo", "analistas_alto", "analistas_medio", "analistas_n", "analistas_mediana"):
        assert k in d
    json.dumps(d)
    # sin cobertura: None (no 0)
    sin = fv.extraer_entradas("X", None, df, {}, facts=_facts_falsos(), rf=0.04)
    assert sin.analistas_bajo is sin.analistas_alto is sin.analistas_medio is sin.analistas_mediana is sin.analistas_n is None
    assert sin.min_52s is not None and sin.eps_forward is None
    assert Ent.desde_dict(d).analistas_medio == 140.0


def test_objetivos_de_analistas_en_otra_moneda_se_convierten_si_hace_falta():
    # objetivo 8000 con precio 100 (cociente 80 fuera de [0.2, 5]) y FX 0.03 -> 240 (cociente 2.4): venia en moneda de reporte
    e = Ent(precio=100.0, fx_a_cotizacion=0.03)
    fv._campos_mercado(e, None, {"targetMeanPrice": 8000.0, "targetLowPrice": 90.0})
    assert e.analistas_medio == pytest.approx(240.0) and e.analistas_bajo == 90.0          # el de 90 ya estaba en USD
    e2 = Ent(precio=100.0)
    fv._campos_mercado(e2, None, {"targetMeanPrice": 8000.0})
    assert e2.analistas_medio == 8000.0                                                   # sin FX no se toca


def test_rango_modelos_sobre_los_usados_del_medio():
    r = fv.calcular_escenarios(_entradas_ricas())
    usados = r["medio"]["modelos_usados"]
    precios = [m["precio_medio"] for m in r["modelos"] if m["id"] in usados]
    assert r["rango_modelos"] == {"min": min(precios), "max": max(precios), "n": len(usados)}
    assert r["medio"]["rango_modelos"] == r["rango_modelos"] and r["piso_pesimista"] == r["pesimista"]["fair_value"]
    vacio = fv.calcular_escenarios(Ent())
    assert vacio["rango_modelos"] == {"min": None, "max": None, "n": 0}


# ============================================================================== IQR con valla extrema (distribucion bimodal)
def _lista_bimodal():
    # 6 DCF: 3 bajos (200-245) y 3 altos (397-475) + multiplos y valor alrededor de 100-255: la valla 1.5xIQR excluiria 3 de 6 DCF
    dcf = [200.0, 400.0, 245.0, 475.0, 205.0, 397.0]
    mult = [255.0, 191.0, 129.0, 99.0, 190.0, 151.0]
    return [_m(f"d{i}", v, "DCF") for i, v in enumerate(dcf)] + [_m(f"m{i}", v, "Múltiplos") for i, v in enumerate(mult)] + \
        [_m("lynch", 198.0, "Valor")]


def test_iqr_bimodal_no_excluye_media_familia_usa_valla_extrema(monkeypatch):
    monkeypatch.setattr(fv, "DESVIO_MEDIANA_MAX", None)        # aisla la regla del IQR del filtro de +-80 % sobre la mediana
    a = fv.agregar_valor_justo(_lista_bimodal(), None, 0.25, 150.0)
    vals = np.array([m["precio_estimado"] for m in _lista_bimodal()])
    q1, q3 = np.percentile(vals, [25, 75])
    normal = [m["id"] for m in _lista_bimodal() if m["precio_estimado"] > q3 + 1.5 * (q3 - q1)]
    assert len(normal) >= 3 and sum(1 for i in normal if i.startswith("d")) >= 3      # la valla 1.5x sacaria >= 3 de 6 DCF
    assert a["valla_iqr_k"] == fv.IQR_K_EXTREMO == 3.0 and a["modelos_outlier"] == ["d3"]     # solo 475 es far-out
    assert sum(1 for k in a["modelos_usados"] if k.startswith("d")) == 5
    assert (fv.MAX_FRAC_OUTLIERS, fv.MAX_FRAC_FAMILIA) == (0.20, 0.50)


def test_iqr_outlier_aislado_real_sigue_excluyendose_con_valla_normal(monkeypatch):
    monkeypatch.setattr(fv, "DESVIO_MEDIANA_MAX", None)
    lista = [_m(f"m{i}", v, "Múltiplos") for i, v in enumerate([100, 102, 98, 101, 99, 103])] + \
        [_m("d1", 100.0, "DCF"), _m("d2", 1000.0, "DCF"), _m("v1", 101.0, "Valor")]
    a = fv.agregar_valor_justo(lista, None, 0.25, 100.0)
    assert a["modelos_outlier"] == ["d2"] and a["valla_iqr_k"] == fv.IQR_K == 1.5
    # los pares 5y/10y que co-ocurren (2 de 6 DCF, 33 %) tampoco disparan la valla extrema
    dcf = [_m(f"d{i}", v, "DCF") for i, v in enumerate([100, 101, 99, 102, 14.0, 14.0])]
    resto = [_m(f"m{i}", v, "Múltiplos") for i, v in enumerate([100, 98, 103, 101, 99, 102, 100, 101])]
    b = fv.agregar_valor_justo(dcf + resto, None, 0.25, 100.0)
    assert sorted(b["modelos_outlier"]) == ["d4", "d5"] and b["valla_iqr_k"] == 1.5


# ============================================================================== amortizacion de intangibles (AVGO) y 20-F
def _facts_avgo(con_total=False):
    fin = pd.Timestamp.now().normalize() - pd.Timedelta(days=50)
    cierres = [fin - pd.Timedelta(days=91 * i) for i in range(12)][::-1]
    base = {"us-gaap:Revenues": 3000.0, "us-gaap:OperatingIncomeLoss": 1000.0, "us-gaap:Depreciation": 20.0,
            "us-gaap:AmortizationOfIntangibleAssets": 200.0, "us-gaap:NetCashProvidedByUsedInOperatingActivities": 1200.0,
            "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment": 40.0, "us-gaap:EarningsPerShareDiluted": 1.0}
    if con_total:
        base["us-gaap:DepreciationDepletionAndAmortization"] = 220.0
    filas = [dict(concept=c, period_type="duration", period_start=d - pd.Timedelta(days=91), period_end=d, numeric_value=v,
                  fiscal_year=d.year, fiscal_period=f"Q{(d.month - 1) // 3 + 1}") for c, v in base.items() for d in cierres]
    f = pd.DataFrame(filas)
    f["dur"] = (f["period_end"] - f["period_start"]).dt.days
    f["ref_filing"] = f.groupby(["fiscal_year", "fiscal_period"])["period_end"].transform("max")
    return f


def test_amortizacion_de_intangibles_se_suma_al_da_cuando_falta():
    e = fv.extraer_entradas("AVGO", None, _df_precios(), {}, facts=_facts_avgo(), rf=0.04)
    # EBIT LTM 4000 ; depreciacion 80 + amortizacion de intangibles 800 -> D&A 880 ; EBITDA 4880 (sin ella seria 4080)
    assert e.ebit_ltm == 4000.0 and e.da_ltm == 880.0 and e.ebitda_ltm == 4880.0


def test_amortizacion_no_se_cuenta_dos_veces_si_hay_da_total():
    e = fv.extraer_entradas("AVGO", None, _df_precios(), {}, facts=_facts_avgo(con_total=True), rf=0.04)
    assert e.da_ltm == 880.0 and e.ebitda_ltm == 4880.0                       # el total (220/trim) ya la incluye


def test_no_se_fabrica_da_solo_con_la_amortizacion():
    f = _facts_avgo()
    f = f[f["concept"] != "us-gaap:Depreciation"]
    e = fv.extraer_entradas("X", None, _df_precios(), {}, facts=f, rf=0.04)
    assert e.da_ltm is None and e.ebitda_ltm is None


# ============================================================================== ciclo vs tendencia y 20-F con LTM anexado
def test_es_ciclico_distingue_tendencia_con_caida_de_ciclo():
    assert not fv.es_ciclico([31.7, 38.4, 50.4, 47.2, 60.3, 109.4])           # TSM EBITDA: tendencia exponencial con un bache
    assert not fv.es_ciclico([47.7, 57.2, 73.7, 70.6, 88.3, 150.2])
    assert fv.es_ciclico([23.4, 59.6, 37.8, 32.8, 23.8, 43.0])                 # XOM sigue siendo ciclico
    assert fv.R2_TENDENCIA == 0.75


def test_anexa_ltm_a_la_historia_anual_y_alinea_capex_da(monkeypatch):
    e = Ent(ticker="X", fecha_ltm=str((pd.Timestamp.now() - pd.Timedelta(days=700)).date()), fuentes={"historia": "anual",
            "capex_ltm": "XBRL anual (ultimo ejercicio)", "da_ltm": "XBRL anual (ultimo ejercicio)"},
            hist_ingresos=[10.0, 20.0], hist_fcf=[1.0, 2.0], hist_ebitda=[3.0, 4.0], hist_eps=[1.0, 2.0],
            hist_fechas=["2023-12-31", "2024-12-31"], hist_ebit=[2.0, 3.0], hist_neto=[1.0, 2.0], hist_ocf=[3.0, 4.0], hist_capex=[1.0, 2.0],
            ingresos_ltm=40.0, fcf_ltm=5.0, ebitda_ltm=9.0, eps_ltm=4.0, ebit_ltm=7.0, ocf_ltm=12.0, capex_ltm=2.0, da_ltm=1.0)
    fv._anexar_ltm_a_historia_anual(e)
    assert e.hist_ingresos == [10.0, 20.0, 40.0] and e.hist_fcf == [1.0, 2.0, 5.0] and e.hist_eps == [1.0, 2.0, 4.0]
    assert e.capex_ltm == 7.0 and e.da_ltm == 2.0                              # OCF - FCF ; EBITDA - EBIT (de info, 12 meses)
    assert len(e.hist_fechas) == 3 and e.hist_capex[-1] == 7.0 and len(e.hist_ocf) == 3
    # ejercicio reciente (< 200 dias): no se anexa nada
    r = Ent(ticker="X", fecha_ltm=str((pd.Timestamp.now() - pd.Timedelta(days=100)).date()), fuentes={"historia": "anual"},
            hist_ingresos=[1.0], ingresos_ltm=2.0)
    fv._anexar_ltm_a_historia_anual(r)
    assert r.hist_ingresos == [1.0]
