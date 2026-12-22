"""Fuentes de respaldo (Tesoro/FRED, Frankfurter), CIK predecesor en la SEC y defectos de datos del XBRL. Todo SIN red."""
import json
import sys
import types

import pandas as pd
import pytest

from src.data import fuentes_alternativas as fa
from src.data import sec_edgar
from src.levels import fair_value as fv
from src.levels import valuation_floors as vf
from test_fair_value import _df_precios, _facts_falsos

TESORO = 'Date,"1 Mo","10 Yr","30 Yr"\n12/21/2026,3.9,5.02,5.4\n12/18/2026,3.9,4.98,5.3\n'
FRED = "observation_date,DGS10\n2026-12-17,4.99\n2026-12-18,4.98\n2026-12-25,\n"


@pytest.fixture(autouse=True)
def _aislado(monkeypatch, tmp_path):
    monkeypatch.setenv("NIVELES_DATA_DIR", str(tmp_path / "datos"))
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setattr(fa, "_ORIGEN", {})
    monkeypatch.setattr(fa, "_get", lambda url: pytest.fail("sin red en los tests: " + url))
    monkeypatch.setattr(fv, "_FX_MEM", {})
    monkeypatch.setattr(fv, "_RF_MEM", {"t": 0.0, "v": None, "ttl": 0.0})


def _yf(monkeypatch, cierre):
    """yfinance falso: ``cierre`` None = sin red; numero = ultimo cierre."""
    class T:
        def __init__(self, s):
            pass

        def history(self, period):
            if cierre is None:
                raise ConnectionError
            return pd.DataFrame({"Close": [cierre]})
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=T))


def _cae(url):
    raise OSError("sin red")


# ============================================================================== Rf y FX
def test_rf_tesoro_toma_la_fila_mas_reciente_y_el_anio_anterior_si_el_actual_esta_vacio():
    assert fa.rf_tesoro(lambda u: TESORO) == 5.02
    urls = []

    def get(u):
        urls.append(u)
        return TESORO if len(urls) == 2 else 'Date,"10 Yr"\n'
    assert fa.rf_tesoro(get) == 5.02 and len(urls) == 2
    assert fa.rf_tesoro(_cae) is None and fa.rf_tesoro(lambda u: "<html>") is None


def test_rf_fred_salta_festivos_y_no_lanza():
    assert fa.rf_fred(lambda u: FRED) == 4.98
    assert fa.rf_fred(_cae) is None and fa.rf_fred(lambda u: "") is None


def test_fx_frankfurter_valida_codigos_y_respuesta():
    r = json.dumps([{"date": "2026-12-21", "base": "TWD", "quote": "USD", "rate": 0.0302}])
    assert fa.fx_frankfurter("TWD", "USD", lambda u: r) == 0.0302
    assert fa.fx_frankfurter("EUR", "USD", lambda u: r) is None                       # otro par: no se acepta
    assert fa.fx_frankfurter("GBp", "USD") is None                                    # peniques: ni siquiera consulta
    assert fa.fx_frankfurter("TWD", "USD", _cae) is None and fa.fx_frankfurter("TWD", "USD", lambda u: "{") is None


def test_rf_usa_yfinance_y_solo_si_falla_el_tesoro_o_fred(monkeypatch):
    _yf(monkeypatch, 4.4)
    assert fv.obtener_rf(usar_cache=False) == pytest.approx(0.044) and fa.origen("rf", "?") == "^TNX (yfinance)"      # sin consultar nada mas
    _yf(monkeypatch, None)
    monkeypatch.setattr(fa, "_get", lambda u: TESORO if "treasury" in u else FRED)
    assert fv.obtener_rf(usar_cache=False) == pytest.approx(0.0502) and "Tesoro" in fa.origen("rf", "?")
    monkeypatch.setattr(fa, "_get", lambda u: _cae(u) if "treasury" in u else FRED)
    assert fv.obtener_rf(usar_cache=False) == pytest.approx(0.0498) and "FRED" in fa.origen("rf", "?")
    fa._ORIGEN.clear()
    assert "FRED" in fa.origen("rf", "?")                                             # el origen sobrevive en el cache de disco
    monkeypatch.setattr(fa, "_get", _cae)
    assert fv.obtener_rf(usar_cache=False) is None


def test_fx_usa_frankfurter_solo_si_falla_yfinance(monkeypatch):
    r = json.dumps([{"base": "EUR", "quote": "USD", "rate": 1.07}])
    _yf(monkeypatch, 1.09)
    assert fv.obtener_fx("EUR", "USD", usar_cache=False) == 1.09
    _yf(monkeypatch, None)
    monkeypatch.setattr(fa, "_get", lambda u: r)
    assert fv.obtener_fx("EUR", "USD", usar_cache=False) == 1.07 and "Frankfurter" in fa.origen("fx:EURUSD=X", "?")


# ============================================================================== CIK predecesor
def _edgar(monkeypatch, tablas):
    class F:
        def __init__(self, t):
            self.t = t

        def to_pandas(self, include_metadata=False, columns=None):
            return self.t.copy()

    class C:
        def __init__(self, clave):
            if clave not in tablas:
                raise ValueError(clave)
            self.t = tablas[clave]

        def get_facts(self):
            return F(self.t)
    monkeypatch.setitem(sys.modules, "edgar", types.SimpleNamespace(Company=C))
    monkeypatch.setattr(sec_edgar, "_asegurar_identidad", lambda: None)


def _tabla(anio, valor):
    return pd.DataFrame({"concept": ["us-gaap:Revenues"], "numeric_value": [valor], "period_start": [f"{anio}-01-01"], "period_end": [f"{anio}-12-31"],
                         "fiscal_year": [anio], "fiscal_period": ["FY"], "filing_date": [f"{anio + 1}-02-10"]})


def test_facts_une_la_historia_del_cik_anterior(monkeypatch):
    _edgar(monkeypatch, {"SYY": _tabla(2026, 90.0), 96021: _tabla(2020, 50.0), "KO": _tabla(2025, 45.0)})
    f = vf._facts_edgar("SYY")
    assert sorted(f["period_end"].dt.year) == [2020, 2026] and f["ref_filing"].notna().all() and f["filed"].notna().all()
    assert len(vf._facts_edgar("KO")) == 1                                            # sin predecesor: igual que antes
    _edgar(monkeypatch, {"SYY": _tabla(2026, 90.0)})                                  # el CIK antiguo no responde
    assert len(vf._facts_edgar("SYY")) == 1


# ============================================================================== Defectos del XBRL
def test_una_fecha_centinela_no_borra_la_historia():
    """ORCL publica un hecho con period_end 2199-12-31: la ventana de ``anios + 3`` se contaba desde ahi y quedaba vacia."""
    f = _facts_falsos()
    df = _df_precios()
    ref = fv.extraer_entradas("T", None, df, {}, facts=f, rf=0.04)
    malo = f.iloc[[0]].assign(period_end=pd.Timestamp("2199-12-31"), concept="us-gaap:Otro")
    e = fv.extraer_entradas("T", None, df, {}, facts=pd.concat([f, malo], ignore_index=True), rf=0.04)
    assert e.hist_ingresos and e.hist_ingresos == ref.hist_ingresos and e.fecha_ltm == ref.fecha_ltm


def test_ingresos_usa_el_total_si_revenues_es_un_subtotal(monkeypatch):
    idx = pd.date_range("2025-03-31", periods=4, freq="QE")
    series = {"rev": pd.Series([10.0, 100.0, 100.0, 100.0], index=idx), "con": pd.Series([90.0, 99.0, 60.0, 104.0], index=idx)}
    monkeypatch.setattr(fv, "_flujo", lambda facts, c, *a: series["rev" if c is fv._REV else "con"])
    assert fv._ingresos_q(None).tolist() == [90.0, 100.0, 100.0, 100.0]               # solo cambia donde Revenues es claramente menor


def test_factor_escala_solo_corrige_potencias_de_mil():
    assert fv._factor_escala(300e9, 310e6) == 1e-3 and fv._factor_escala(300e3, 310e6) == 1e3
    for x, ref in ((300e6, 310e6), (3e9, 310e6), (300e6 * 70, 310e6), (None, 1.0), (1.0, None)):      # split, ADR o dato raro: no se toca
        assert fv._factor_escala(x, ref) == 1.0


def test_emisor_sin_sec_se_completa_con_los_estados_de_yfinance():
    q = pd.date_range("2025-12-31", periods=4, freq="QE")
    a = pd.date_range("2022-12-31", periods=4, freq="YE")
    tk = types.SimpleNamespace(
        quarterly_cashflow=pd.DataFrame({c: [-5.0, 3.0] for c in q}, index=["Capital Expenditure", "Depreciation And Amortization"]),
        cashflow=pd.DataFrame({c: [7.0 + i] for i, c in enumerate(a)}, index=["Free Cash Flow"]),
        quarterly_income_stmt=pd.DataFrame({c: [2.0, 10.0] for c in q}, index=["Tax Provision", "Pretax Income"]),
        income_stmt=pd.DataFrame({c: [100.0 + i, 9.0] for i, c in enumerate(a)}, index=["Total Revenue", "Interest Expense"]))
    e = fv.EntradasValoracion(ticker="X", fx_a_cotizacion=2.0)
    fv._completar_con_estados(e, tk)
    assert e.capex_ltm == 40.0 and e.da_ltm == 24.0 and e.tasa_impositiva == pytest.approx(0.2) and e.gasto_interes_ltm == 18.0
    assert e.hist_ingresos == [200.0, 202.0, 204.0, 206.0] and e.hist_fcf == [14.0, 16.0, 18.0, 20.0]
    e2 = fv.EntradasValoracion(ticker="X", capex_ltm=1.0, moneda_conflicto="EUR/USD")
    fv._completar_con_estados(e2, tk)                                                # sin FX no se mezclan monedas
    assert e2.capex_ltm == 1.0 and e2.da_ltm is None


def _entradas_info(**fuentes):
    from src.levels import fair_value as fv
    e = fv.EntradasValoracion(ticker="ASML", precio=100.0)
    e.fx_a_cotizacion, e.ocf_ltm, e.fcf_ltm = 1.1, 24_000.0, 11_000.0
    e.fuentes.update({"ocf_ltm": "yfinance info x FX 1.1", "fcf_ltm": "yfinance info x FX 1.1", "historia": "anual", **fuentes})
    return e


def _trimestres(fechas=("2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31")):
    from types import SimpleNamespace
    import pandas as pd
    t = pd.DataFrame([[10.0, 20.0, 30.0, 40.0], [-1.0, -2.0, -3.0, -4.0]], index=["Operating Cash Flow", "Capital Expenditure"],
                     columns=pd.to_datetime(list(fechas)))
    return SimpleNamespace(quarterly_cashflow=t)


def test_fcf_de_emisor_extranjero_sale_de_cuatro_trimestres_reportados():
    from src.levels import fair_value as fv
    e = _entradas_info()
    fv._flujo_ltm_de_trimestres(e, _trimestres())
    assert (round(e.ocf_ltm, 6), round(e.capex_ltm, 6), round(e.fcf_ltm, 6)) == (110.0, 11.0, 99.0)
    assert "4 trimestres" in e.fuentes["fcf_ltm"]


def test_fcf_no_se_toca_con_trimestres_salteados_ni_con_datos_trimestrales_de_la_sec():
    from src.levels import fair_value as fv
    salteado = _entradas_info()
    fv._flujo_ltm_de_trimestres(salteado, _trimestres(("2026-09-30", "2026-06-30", "2025-12-31", "2025-09-30")))
    con_sec = _entradas_info(historia="trimestral")
    con_sec.fecha_ltm = "2026-09-30"
    fv._flujo_ltm_de_trimestres(con_sec, _trimestres())
    assert salteado.fcf_ltm == con_sec.fcf_ltm == 11_000.0
