"""Filtro de regimen (etapas de Weinstein + RS de Mansfield): contrato, ausencia de look-ahead, semanas cerradas,
histeresis, datos insuficientes, politicas de entrada y benchmark sin red.

La formula de la SMA30 semanal, su pendiente y la RS de Mansfield se verifican contra
``tests/fixtures/regimen_referencia_mansfield.json`` (NVDA y KO frente a ^GSPC, 2022-2026, medias calculadas con
pandas-ta en un entorno aislado; tolerancia 1e-9 relativa + 1e-9 absoluta).
"""
import json
import os
import time
import warnings

import numpy as np
import pandas as pd
import pytest

from src.levels import regimen as rg

RUTA_MANSFIELD = os.path.join(os.path.dirname(__file__), "fixtures", "regimen_referencia_mansfield.json")


# --- Series sinteticas ---------------------------------------------------------------------------------
def _diario_desde_semanal(cierres, inicio="2015-01-09"):
    """Diario (lunes-viernes) cuyo cierre semanal (viernes) es exactamente ``cierres``."""
    viernes = pd.date_range(inicio, periods=len(cierres), freq="W-FRI")
    idx = pd.bdate_range(viernes[0] - pd.Timedelta(days=4), viernes[-1])
    c = pd.Series(np.asarray(cierres, float), index=viernes).reindex(idx, method="bfill").to_numpy()
    return pd.DataFrame({"Open": c, "High": c * 1.005, "Low": c * 0.995, "Close": c, "Volume": 1e6}, index=idx)


def _bench(df, crecimiento_semanal=0.001):
    n = len(df)
    c = 1000.0 * (1 + crecimiento_semanal) ** (np.arange(n) / 5.0)
    return pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1e9}, index=df.index)


def _ciclo_completo():
    """Declive (60 sem) -> base lateral (40) -> avance (59) -> techo lateral (40) -> declive (50)."""
    osc = 1 + 0.03 * np.sin(np.arange(40) * 2 * np.pi / 8)
    w = np.concatenate([np.linspace(100, 60, 60), 60 * osc, np.linspace(60, 150, 60)[1:], 150 * osc,
                        np.linspace(150, 80, 50)])
    d = _diario_desde_semanal(w)
    return d, _bench(d)


def _rachas(etapas: pd.Series):
    out = []
    for i, v in enumerate(etapas.tolist()):
        if v is pd.NA or v is None:
            continue
        if not out or out[-1][0] != v:
            out.append([v, i, 0])
        out[-1][2] += 1
    return out


@pytest.fixture(scope="module")
def ciclo():
    d, b = _ciclo_completo()
    return d, b, rg.etapas_weinstein(d, b)


# --- Contrato ------------------------------------------------------------------------------------------
def test_columnas_del_contrato(ciclo):
    _, _, e = ciclo
    for c in ["close", "sma30w", "pendiente_sma30w", "dist_sma30w_pct", "rs_mansfield", "rs_pendiente", "etapa",
              "etapa_nombre", "confianza", "semanas_en_etapa"]:
        assert c in e.columns
    assert list(e.columns[:10]) == rg.COLUMNAS_ETAPAS
    assert str(e["etapa"].dtype) == "Int64" and str(e["semanas_en_etapa"].dtype) == "Int64"
    assert e.index.name == "semana" and (e.index.day_of_week == 4).all()
    v = e.dropna(subset=["confianza"])
    assert ((v["confianza"] >= 0) & (v["confianza"] <= 1)).all()
    assert set(e["etapa"].dropna().unique()) <= {1, 2, 3, 4}


def test_ciclo_sintetico_recorre_las_cuatro_etapas(ciclo):
    _, _, e = ciclo
    rachas = _rachas(e["etapa"])
    assert [r[0] for r in rachas] == [4, 1, 2, 3, 4]
    _, ini_base, ini_avance, ini_techo, ini_declive = [r[1] for r in rachas]
    # Tramos: base desde la semana 60, avance desde la 100, techo desde la 159, declive desde la 199.
    assert 60 <= ini_base <= 100               # la base se reconoce cuando la media deja de caer
    assert 100 <= ini_avance <= 100 + 12       # la etapa 2 se confirma pocas semanas despues de iniciar la subida
    assert 159 <= ini_techo <= 199             # el techo se reconoce cuando la media se aplana (retraso inherente)
    assert 199 <= ini_declive <= 199 + 12      # el declive se confirma pocas semanas despues de iniciar la caida
    # La primera semana con etapa es la 52 (52 semanas de RS) y antes todo es nulo con motivo.
    assert e["etapa"].iloc[:51].isna().all() and not pd.isna(e["etapa"].iloc[51])
    assert (e["motivo"].iloc[:51] != "").all() and (e["motivo"].iloc[51:] == "").all()


def test_semanas_en_etapa_cuenta_desde_el_cambio(ciclo):
    _, _, e = ciclo
    et, sem = e["etapa"].tolist(), e["semanas_en_etapa"].tolist()
    for i in range(52, len(e)):
        assert sem[i] == (sem[i - 1] + 1 if et[i] == et[i - 1] else 1)


def test_mansfield_y_sma_contra_referencia():
    with open(RUTA_MANSFIELD, encoding="utf-8") as f:
        fx = json.load(f)
    b = pd.DataFrame({"Close": fx["bench"]["close"]}, index=pd.to_datetime(fx["bench"]["index"]))
    assert "SMA(RS,52)" in fx["meta"]["formula"]
    for tk, c in fx["casos"].items():
        d = pd.DataFrame({"Close": c["diario"]["close"]}, index=pd.to_datetime(c["diario"]["index"]))
        e = rg.etapas_weinstein(d, b)
        esp = c["esperado"]
        assert e.index.equals(pd.DatetimeIndex(pd.to_datetime(esp["semana"]), name="semana")), tk
        for clave, col in [("close", "close"), ("sma30w", "sma30w"), ("pendiente_sma30w_k4", "pendiente_sma30w"),
                           ("dist_sma30w_pct", "dist_sma30w_pct"), ("rs_mansfield", "rs_mansfield")]:
            a = e[col].to_numpy(float)
            r = np.array([np.nan if x is None else x for x in esp[clave]], float)
            assert np.array_equal(np.isnan(a), np.isnan(r)), (tk, col)
            np.testing.assert_allclose(a[~np.isnan(r)], r[~np.isnan(r)], rtol=1e-9, atol=1e-9, err_msg=f"{tk} {col}")
        # Datos hasta el miercoles 2026-11-25: la semana del viernes 27 no esta cerrada.
        assert e.index[-1] == pd.Timestamp("2026-11-20")


# --- Semanas cerradas ------------------------------------------------------------------------------------
def test_semana_incompleta_se_excluye():
    idx = pd.bdate_range("2024-01-01", "2024-01-17")  # termina miercoles 17
    d = pd.DataFrame({"Close": np.arange(len(idx), dtype=float) + 1}, index=idx)
    w = rg.semanal(d)
    assert list(w.index) == [pd.Timestamp("2024-01-05"), pd.Timestamp("2024-01-12")]
    assert w["close"].iloc[-1] == d.loc["2024-01-12", "Close"]
    # Con el viernes incluido la semana cierra.
    d2 = pd.DataFrame({"Close": 1.0}, index=pd.bdate_range("2024-01-01", "2024-01-19"))
    assert rg.semanal(d2).index[-1] == pd.Timestamp("2024-01-19")
    # fecha_corte trunca (point-in-time) aunque haya datos posteriores.
    w3 = rg.semanal(d2, fecha_corte="2024-01-17")
    assert w3.index[-1] == pd.Timestamp("2024-01-12")


def test_viernes_feriado():
    """Viernes Santo 2024-03-29: la semana termina el jueves 28."""
    idx = pd.bdate_range("2024-03-18", "2024-03-28")
    d = pd.DataFrame({"Close": np.linspace(10, 20, len(idx))}, index=idx)
    assert rg.semanal(d).index[-1] == pd.Timestamp("2024-03-22")       # conservador: aun abierta
    w = rg.semanal(d, fecha_corte="2024-03-29")                          # corte = viernes -> cerrada
    assert w.index[-1] == pd.Timestamp("2024-03-29")
    assert w["fecha_ultimo_dia"].iloc[-1] == pd.Timestamp("2024-03-28") and w["n_dias"].iloc[-1] == 4
    d2 = pd.concat([d, pd.DataFrame({"Close": [21.0]}, index=[pd.Timestamp("2024-04-01")])])
    assert pd.Timestamp("2024-03-29") in rg.semanal(d2).index               # llega el lunes -> cerrada


def test_semanal_tz_y_columnas():
    idx = pd.bdate_range("2024-01-01", "2024-01-12", tz="America/New_York")
    d = pd.DataFrame({"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5, "Volume": 10.0}, index=idx)
    w = rg.semanal(d)
    assert w.index.tz is None and list(w.columns) == ["open", "high", "low", "close", "volume", "fecha_ultimo_dia",
                                                      "n_dias"]
    assert w["volume"].tolist() == [50.0, 50.0] and w["high"].tolist() == [2.0, 2.0]


# --- Sin look-ahead ----------------------------------------------------------------------------------------
def test_alterar_el_futuro_no_cambia_el_pasado(ciclo):
    d, b, e = ciclo
    corte = pd.Timestamp("2018-03-14")  # miercoles
    rng = np.random.default_rng(5)
    d2, b2 = d.copy(), b.copy()
    fut = d2.index > corte
    d2.loc[fut, ["Open", "High", "Low", "Close"]] *= rng.uniform(0.3, 3.0, fut.sum())[:, None]
    b2.loc[fut, ["Open", "High", "Low", "Close"]] *= rng.uniform(0.5, 2.0, fut.sum())[:, None]
    e2 = rg.etapas_weinstein(d2, b2)
    pasado = e.index[e.index < corte]
    pd.testing.assert_frame_equal(e.loc[pasado], e2.loc[pasado])


@pytest.mark.parametrize("corte", ["2016-09-07", "2017-02-17", "2018-08-20", "2019-03-01"])
def test_truncar_datos_reproduce_las_filas_pasadas(ciclo, corte):
    d, b, e = ciclo
    et = rg.etapas_weinstein(d.loc[:corte], b.loc[:corte])
    pd.testing.assert_frame_equal(et, e.loc[et.index])
    assert (et.index <= pd.Timestamp(corte)).all()


def test_etapa_en_es_point_in_time(ciclo):
    d, b, e = ciclo
    for f in ["2017-02-20", "2017-02-22", "2017-02-24", "2018-10-03"]:  # lunes, miercoles, viernes, miercoles
        r = rg.etapa_en(e, f)
        previo = d[d.index < pd.Timestamp(f)]
        ultima = rg.etapas_weinstein(previo, b[b.index < pd.Timestamp(f)]).iloc[-1]
        assert r["fecha_semana"] < pd.Timestamp(f)
        assert r["etapa"] == int(ultima["etapa"]) and r["rs_mansfield"] == pytest.approx(ultima["rs_mansfield"])
    # Un viernes usa la semana anterior salvo inclusive=True.
    assert rg.etapa_en(e, "2017-02-24")["fecha_semana"] == pd.Timestamp("2017-02-17")
    assert rg.etapa_en(e, "2017-02-24", inclusive=True)["fecha_semana"] == pd.Timestamp("2017-02-24")
    sin = rg.etapa_en(e, "2010-01-01")
    assert sin["etapa"] is None and "no hay semanas" in sin["motivo"]


# --- Histeresis ----------------------------------------------------------------------------------------------
def _tendencia_con_caida(semana_caida, semanas_caida=1, n=110):
    w = 50 * 1.012 ** np.arange(n)
    w[semana_caida:semana_caida + semanas_caida] *= 0.75
    return _diario_desde_semanal(w)


def test_una_semana_de_ruptura_no_cambia_la_etapa():
    d = _tendencia_con_caida(95, 1)
    b = _bench(d)
    e = rg.etapas_weinstein(d, b)
    assert e["dist_sma30w_pct"].iloc[95] < -rg.TOLERANCIA_RETROCESO_PCT  # la candidata de esa semana es 3
    assert e["etapa_candidata"].iloc[95] == 3
    assert (e["etapa"].iloc[60:] == 2).all()
    assert e["confianza"].iloc[95] < e["confianza"].iloc[94]  # transicion pendiente: confianza penalizada
    sin_hist = rg.etapas_weinstein(d, b, semanas_confirmacion=1)
    assert sin_hist["etapa"].iloc[95] == 3


def test_ruptura_sostenida_si_cambia_la_etapa():
    d = _tendencia_con_caida(95, 3)
    e = rg.etapas_weinstein(d, _bench(d))
    assert e["etapa"].iloc[95] == 2 and e["etapa"].iloc[96] == 3
    assert e["semanas_en_etapa"].iloc[96] == 1


def test_schmitt_de_la_pendiente():
    t = rg._tendencia_schmitt(np.array([np.nan, 0.1, 0.5, 0.8, 0.5, 0.3, 0.2, -0.5, -0.9, -0.4, 0.1]), 0.75, 0.25)
    np.testing.assert_array_equal(t, [np.nan, 0, 0, 1, 1, 1, 0, 0, -1, -1, 0])


# --- Datos insuficientes -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("semanas,texto", [(20, "sin SMA"), (32, "sin pendiente"), (45, "RS de Mansfield")])
def test_datos_insuficientes_etapa_nula_con_motivo(semanas, texto):
    d = _diario_desde_semanal(50 * 1.01 ** np.arange(semanas))
    e = rg.etapas_weinstein(d, _bench(d))
    assert len(e) == semanas and e["etapa"].isna().all()
    assert texto in e["motivo"].iloc[-1]
    r = rg.regimen_actual(d, _bench(d), excluir_sesion_en_curso=False)
    assert r["etapa"] is None and r["descripcion"].startswith("Sin datos suficientes")
    assert texto in r["motivo"]


def test_sin_benchmark_o_parametros_invalidos():
    d = _diario_desde_semanal(np.ones(60))
    with pytest.raises(ValueError):
        rg.etapas_weinstein(d, None)
    with pytest.raises(TypeError):
        rg.etapas_weinstein(d, _bench(d), umbral_inventado=1)
    with pytest.raises(ValueError):
        rg.etapas_weinstein(d, _bench(d), umbral_plana_pct=2.0, umbral_tendencia_pct=1.0)


# --- regimen_actual / politicas ---------------------------------------------------------------------------------
def test_regimen_actual(ciclo):
    d, b, e = ciclo
    r = rg.regimen_actual(d.loc[:"2017-06-14"], b, excluir_sesion_en_curso=False)
    for k in ["etapa", "etapa_nombre", "rs_mansfield", "pendiente_sma30w", "dist_sma30w_pct", "semanas_en_etapa",
              "confianza", "sma30w", "fecha_semana", "descripcion"]:
        assert k in r
    assert r["etapa"] == 2 and r["etapa_nombre"] == "Etapa 2 - Avance"
    assert r["fecha_semana"] == pd.Timestamp("2017-06-09")
    assert isinstance(r["semanas_en_etapa"], int) and isinstance(r["rs_mansfield"], float)
    assert "Etapa 2" in r["descripcion"] and "media de 30 semanas" in r["descripcion"]
    assert r == {**rg.etapa_en(e, "2017-06-14"), "descripcion": r["descripcion"]}


def test_regimen_actual_descarta_sesion_en_curso(monkeypatch):
    d = _diario_desde_semanal(50 * 1.01 ** np.arange(80))
    hoy = d.index[-1]  # viernes
    monkeypatch.setattr(rg.pd.Timestamp, "now", classmethod(
        lambda cls, tz=None: pd.Timestamp(hoy + pd.Timedelta(hours=11)).tz_localize(tz)))
    r = rg.regimen_actual(d, _bench(d))
    assert r["fecha_semana"] < hoy  # la barra del viernes en curso no cierra la semana
    assert rg.regimen_actual(d, _bench(d), excluir_sesion_en_curso=False)["fecha_semana"] == hoy


@pytest.mark.parametrize("etapa,rs,politica,esperado", [
    (2, None, "weinstein", True), (2, -5.0, "weinstein", True), (1, 3.0, "weinstein", True),
    (1, -1.0, "weinstein", False), (1, None, "weinstein", False), (3, 9.0, "weinstein", False),
    (4, 9.0, "weinstein", False), (None, 5.0, "weinstein", False), (pd.NA, 5.0, "weinstein", False),
    (1, None, "evitar_declive", True), (3, None, "evitar_declive", True), (4, 10.0, "evitar_declive", False),
    (None, None, "evitar_declive", True), (4, -20.0, "sin_filtro", True), (None, None, "sin_filtro", True),
])
def test_entrada_permitida(etapa, rs, politica, esperado):
    assert rg.entrada_permitida(etapa, rs, politica) is esperado


def test_politica_desconocida():
    assert rg.POLITICAS == ("weinstein", "evitar_declive", "sin_filtro")
    with pytest.raises(ValueError):
        rg.entrada_permitida(2, 1.0, "agresiva")


# --- Benchmark sin red ---------------------------------------------------------------------------------------
@pytest.fixture
def sin_red(monkeypatch):
    rg._MEMO_BENCH.clear()

    def prohibido(tk):
        raise AssertionError("los tests no deben descargar")
    monkeypatch.setattr(rg, "_descargar_bench", prohibido)
    yield
    rg._MEMO_BENCH.clear()


def _df_bench():
    idx = pd.bdate_range("2024-01-01", periods=30, tz="America/New_York")
    c = np.linspace(4000, 4300, 30)
    return pd.DataFrame({"Open": c, "High": c + 5, "Low": c - 5, "Close": c, "Volume": 1e9, "Dividends": 0.0},
                        index=idx)


def test_benchmark_cache_en_disco_y_memoria(sin_red, tmp_path):
    llamadas = []

    def fuente(tk):
        llamadas.append(tk)
        return _df_bench()
    d = rg.benchmark_por_defecto(descargar=fuente)
    assert llamadas == ["^GSPC"] and list(d.columns) == ["Open", "High", "Low", "Close", "Volume"]
    assert d.index.tz is None and len(d) == 30
    assert os.path.exists(os.path.join(os.environ["NIVELES_DATA_DIR"], "benchmark_GSPC.csv"))
    rg.benchmark_por_defecto(descargar=fuente)
    assert llamadas == ["^GSPC"]  # memoria
    rg._MEMO_BENCH.clear()
    d2 = rg.benchmark_por_defecto(descargar=fuente)
    assert llamadas == ["^GSPC"]  # disco
    np.testing.assert_allclose(d2["Close"].to_numpy(), d["Close"].to_numpy())


def test_benchmark_alternativo_y_cache_vencido(sin_red):
    def falla_gspc(tk):
        if tk == "^GSPC":
            raise ConnectionError("sin red")
        return _df_bench()
    with pytest.warns(UserWarning, match="SPY"):
        d = rg.benchmark_por_defecto(descargar=falla_gspc)
    assert len(d) == 30

    def siempre_falla(tk):
        raise ConnectionError("sin red")
    rg._MEMO_BENCH.clear()
    ruta = os.path.join(os.environ["NIVELES_DATA_DIR"], "benchmark_GSPC.csv")
    hace_dos_dias = time.time() - 48 * 3600
    os.utime(ruta, (hace_dos_dias, hace_dos_dias))  # cache vencido (TTL 12 h)
    with pytest.warns(UserWarning, match="cache vencido"):
        d3 = rg.benchmark_por_defecto(descargar=siempre_falla)
    assert len(d3) == 30
    os.remove(ruta)
    rg._MEMO_BENCH.clear()
    with pytest.raises(RuntimeError):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            rg.benchmark_por_defecto(descargar=siempre_falla)
