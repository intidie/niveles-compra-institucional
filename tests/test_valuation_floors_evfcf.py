"""EV/FCF: causa raiz del ``__rmul__ ... DatetimeArray`` (acciones diluidas trimestrales ausentes) y fallback actual."""
import warnings
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.levels import fair_value as fv
from src.levels import valuation_floors as vf
from tests.test_valuation_floors_dupes import _facts_sinteticos, _mk, _precios, SH, TK


def _sin_acciones_trimestrales():
    f = _facts_sinteticos()
    return f[f["concept"] != SH]


def test_sin_acciones_trimestrales_no_avisa_y_devuelve_none():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert vf.ev_fcf_historico("SYN", TK, _precios(), _sin_acciones_trimestrales()) is None


def test_solo_acciones_anuales_no_avisa():
    f = _facts_sinteticos()
    f = f[f["concept"] != SH]
    anual = _mk([[SH, "duration", "2023-01-01", "2023-12-31", 1.0e9, 2023, "FY", "2024-02-01"]])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert vf.ev_fcf_historico("SYN", TK, _precios(), pd.concat([f, anual], ignore_index=True)) is None


def test_series_vacia_apply_reproduce_la_causa():
    """Documenta el mecanismo: apply sobre Series vacio de fechas conserva dtype datetime64."""
    vacia = pd.Series([], dtype="datetime64[ns]").apply(lambda t: 1.0)
    assert str(vacia.dtype).startswith("datetime64")
    with pytest.raises(TypeError):
        pd.Series([], dtype=float) * vacia


INFO = {"marketCap": 1000.0, "totalDebt": 200.0, "totalCash": 100.0, "freeCashflow": 50.0, "currency": "USD",
        "financialCurrency": "USD", "sector": "Technology", "industry": "Software"}


def test_ev_fcf_actual_misma_moneda():
    r = vf.ev_fcf_actual("X", INFO)
    assert r["ev"] == 1100.0 and r["ev_fcf"] == pytest.approx(22.0) and r["fx"] == 1.0


def test_ev_fcf_actual_convierte_moneda_de_reporte(monkeypatch):
    monkeypatch.setattr(fv, "obtener_fx", lambda rep, cot, **k: 2.0 if (rep, cot) == ("EUR", "USD") else None)
    r = vf.ev_fcf_actual("X", INFO | {"financialCurrency": "EUR"})
    # deuda, caja y FCF (EUR) x2 -> EV = 1000 + (200-100)*2 = 1200; FCF = 100 -> 12x
    assert r["ev"] == 1200.0 and r["fcf"] == 100.0 and r["ev_fcf"] == pytest.approx(12.0)


def test_ev_fcf_actual_sin_fx_se_omite(monkeypatch):
    monkeypatch.setattr(fv, "obtener_fx", lambda *a, **k: None)
    assert vf.ev_fcf_actual("X", INFO | {"financialCurrency": "EUR"}) is None


def test_ev_fcf_actual_financiera_y_fcf_negativo_se_omiten_sin_aviso():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        banco = vf.ev_fcf_actual("JPM", INFO | {"sector": "Financial Services", "industry": "Banks - Diversified"})
        neg = vf.ev_fcf_actual("X", INFO | {"freeCashflow": -5.0})
        falta = vf.ev_fcf_actual("X", {"marketCap": 10.0})
    assert banco["ev_fcf"] is None and "bancos" in banco["nota"]
    assert neg["ev_fcf"] is None and "FCF" in neg["nota"]
    assert falta is None


def test_orquestador_usa_fallback_cuando_no_hay_historico(monkeypatch):
    monkeypatch.setattr(vf, "_facts", lambda t: _sin_acciones_trimestrales())
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        r = vf.calcular_pisos_valoracion("SYN", TK, _precios(), dict(INFO))
    assert r["ev_fcf"] is None and r["ev_fcf_actual"]["ev_fcf"] == pytest.approx(22.0)
    assert not any(a["tipo"].startswith("EVFCF") for a in r["anclas"])


def test_dcf_sin_fcf_trimestral_va_a_fallback_sin_aviso():
    f = _facts_sinteticos()
    f = f[~f["concept"].isin([vf_ocf for vf_ocf in ("us-gaap:NetCashProvidedByUsedInOperatingActivities",)])]
    info = {"freeCashflow": 50.0, "sharesOutstanding": 10.0, "totalCash": 5.0, "totalDebt": 1.0}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        r = vf.dcf_conservador("SYN", TK, info, f)
    assert r["fuente"] == "FALLBACK yfinance info" and "sin FCF trimestral" in r["nota"]
    assert r["valor_intrinseco"] > 0
