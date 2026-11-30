"""Tests sin red de src/validation/regimen_backtest.py (stub de regimen y datos sinteticos)."""
import json
import types

import numpy as np
import pandas as pd
import pytest

from src.validation import regimen_backtest as rb


# --- Stub del contrato de src/levels/regimen.py ------------------------------------------------------------------------
def _stub_regimen():
    def etapa_en(etapas, fecha):
        """Ultima semana CERRADA estrictamente antes de ``fecha`` (contrato PIT)."""
        prev = etapas[etapas.index < pd.Timestamp(fecha)]
        if prev.empty:
            return None
        fila = prev.iloc[-1]
        return {"etapa": int(fila["etapa"]), "etapa_nombre": f"etapa {int(fila['etapa'])}",
                "rs_mansfield": float(fila["rs_mansfield"]), "confianza": 0.8, "semanas_en_etapa": 3,
                "semana": prev.index[-1]}

    def entrada_permitida(etapa, rs_mansfield=None, politica="weinstein"):
        if politica == "sin_filtro":
            return True
        if politica == "evitar_declive":
            return etapa != 4
        return etapa == 2 and (rs_mansfield is None or rs_mansfield > 0)  # (etapa None -> False)

    return types.SimpleNamespace(etapa_en=etapa_en, entrada_permitida=entrada_permitida)


def _etapas_semanales(inicio="2019-01-04", n=300, seed=0):
    idx = pd.date_range(inicio, periods=n, freq="W-FRI")
    rng = np.random.default_rng(seed)
    etapa = np.repeat(rng.integers(1, 5, n // 10 + 1), 10)[:n]
    rs = rng.normal(0, 1, n)
    return pd.DataFrame({"etapa": etapa, "rs_mansfield": rs}, index=idx)


def _ordenes_sinteticas(fechas, ticker="AAA"):
    n = len(fechas)
    return pd.DataFrame({"ticker": ticker, "fecha": pd.DatetimeIndex(fechas), "sin_rango": False,
                         "ventana_completa": True, "llenada": [i % 2 == 0 for i in range(n)]})


# --- Etiquetado PIT -----------------------------------------------------------------------------------------------------
def test_etiquetado_pit_usa_ultima_semana_cerrada_antes_de_la_fecha():
    reg = _stub_regimen()
    et = _etapas_semanales()
    fechas = pd.bdate_range("2019-03-01", periods=400, freq="7B")[:50]
    o = rb.etiquetar_regimen(_ordenes_sinteticas(fechas), et, reg)
    for _, r in o.iterrows():
        esperada = et[et.index < r["fecha"]].iloc[-1]
        assert r["etapa"] == esperada["etapa"]
        assert r["rs_mansfield"] == pytest.approx(esperada["rs_mansfield"])
        assert r["semana_regimen"] < r["fecha"]
        assert r["perm_sin_filtro"] is True or r["perm_sin_filtro"] == True  # noqa: E712
        assert r["perm_evitar_declive"] == (esperada["etapa"] != 4)
        assert r["perm_weinstein"] == (esperada["etapa"] == 2 and esperada["rs_mansfield"] > 0)


def test_etiquetado_pit_no_cambia_si_se_altera_el_futuro():
    reg = _stub_regimen()
    et = _etapas_semanales()
    fechas = pd.DatetimeIndex(["2020-03-11", "2020-06-17", "2021-01-13"])
    base = rb.etiquetar_regimen(_ordenes_sinteticas(fechas), et, reg)
    for k, f in enumerate(fechas):
        alterado = et.copy()
        alterado.loc[alterado.index >= f, "etapa"] = 4          # cambia todo lo que no es PIT en esa fecha
        alterado.loc[alterado.index >= f, "rs_mansfield"] = -9.0
        o2 = rb.etiquetar_regimen(_ordenes_sinteticas(fechas[k:k + 1]), alterado, reg)
        assert o2["etapa"].iloc[0] == base["etapa"].iloc[k]
        assert o2["perm_weinstein"].iloc[0] == base["perm_weinstein"].iloc[k]


def test_etiquetado_sin_etapa_delega_en_la_politica():
    reg = _stub_regimen()
    vistos = []
    original = reg.entrada_permitida
    reg.entrada_permitida = lambda e, rs_mansfield=None, politica="weinstein": vistos.append(e) or original(e, rs_mansfield, politica)
    et = _etapas_semanales(inicio="2020-01-03")
    o = rb.etiquetar_regimen(_ordenes_sinteticas(["2019-06-03", "2019-07-01"]), et, reg)
    assert o["etapa"].isna().all() and vistos and all(v is None for v in vistos)
    assert o["perm_sin_filtro"].all() and not o["perm_weinstein"].any()
    assert o["perm_evitar_declive"].all()          # el stub (como regimen.py) no ve declive sin etapa


def test_etiquetado_acepta_series_como_retorno_de_etapa_en():
    et = _etapas_semanales()
    reg = types.SimpleNamespace(
        etapa_en=lambda e, f: e[e.index < f].iloc[-1],
        entrada_permitida=lambda etapa, rs_mansfield=None, politica="weinstein": politica == "sin_filtro" or etapa == 2)
    o = rb.etiquetar_regimen(_ordenes_sinteticas(["2020-05-06"]), et, reg)
    assert o["etapa"].iloc[0] == et[et.index < "2020-05-06"]["etapa"].iloc[-1]
    assert o["semana_regimen"].iloc[0] == et[et.index < "2020-05-06"].index[-1]


# --- ITT y columnas derivadas ------------------------------------------------------------------------------------------
def test_agregar_itt_llenada_no_llenada_y_tardia():
    idx = pd.bdate_range("2020-01-01", periods=400)
    close = np.linspace(100, 140, len(idx))
    d = pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close, "Volume": 1.0}, index=idx)
    o = pd.DataFrame({"ticker": "AAA", "fecha": [idx[10], idx[20], idx[30]], "llenada": [True, False, True],
                      "idx_fill": [15, np.nan, 10 + 100], "entrada": [90.0, np.nan, 95.0],
                      "base_ret60": [close[70] / close[10] - 1, close[80] / close[20] - 1, close[90] / close[30] - 1],
                      "ret252": [-0.3, np.nan, 0.1], "mae60": [-0.25, np.nan, -0.05]})
    o["ret60"] = [close[75] / 90 - 1, np.nan, np.nan]
    r = rb.agregar_itt(o, d)
    assert r["itt60"].iloc[0] == pytest.approx(close[70] / 90 - 1)           # llenada en 15 <= 10 + 60
    assert r["itt60"].iloc[1] == 0.0                                          # no llenada: efectivo
    assert r["itt60"].iloc[2] == 0.0                                          # llenada en 110 > 30 + 60: efectivo a 60
    assert r["itt120"].iloc[2] == pytest.approx(close[150] / 95 - 1)          # pero si a 120 (110 <= 150)
    assert r["itt_exc60"].iloc[1] == pytest.approx(-o["base_ret60"].iloc[1])
    assert r["exc60"].iloc[0] == pytest.approx(o["ret60"].iloc[0] - o["base_ret60"].iloc[0])
    assert list(r["perdida20"].iloc[[0, 2]]) == [1.0, 0.0] and np.isnan(r["perdida20"].iloc[1])
    assert list(r["mae60_20"].iloc[[0, 2]]) == [1.0, 0.0]
    assert r["itt252"].iloc[2] == pytest.approx(close[282] / 95 - 1)


def test_agregar_itt_sin_horizonte_es_nan():
    idx = pd.bdate_range("2020-01-01", periods=100)
    d = pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0, "Volume": 1.0}, index=idx)
    o = pd.DataFrame({"ticker": "A", "fecha": [idx[90]], "llenada": [False], "idx_fill": [np.nan],
                      "entrada": [np.nan]})
    r = rb.agregar_itt(o, d)
    assert np.isnan(r["itt60"].iloc[0])


# --- Particion, preparacion y agregacion -------------------------------------------------------------------------------
def test_particion_is_oos():
    assert rb.particion("2021-12-31") == "IS"
    assert rb.particion("2022-01-03") == "OOS"
    assert rb.particion(pd.Timestamp("2016-12-01")) == "IS"


def test_preparar_valida_bloques_y_orden():
    o = pd.DataFrame({"ticker": ["B", "A", "A", "A"],
                      "fecha": pd.to_datetime(["2021-05-03", "2022-02-01", "2021-12-30", "2021-11-01"]),
                      "sin_rango": [False, False, True, False], "ventana_completa": [True, False, np.nan, True],
                      "llenada": [True, True, np.nan, False]})
    p = rb.preparar(o)
    assert list(p["ticker"]) == ["A", "A", "A", "B"] and p["fecha"].is_monotonic_increasing is False
    assert list(p["bloque"]) == ["A-2021", "A-2021", "A-2022", "B-2021"]
    assert list(p["particion"]) == ["IS", "IS", "OOS", "IS"]
    assert list(p["valida"]) == [True, False, False, True]
    assert p["perm_sin_filtro"].all()


def _universo_sintetico(n_tk=12, n_fechas=120, efecto=0.0, seed=1):
    """Ordenes sinteticas con etiquetas de regimen autocorrelacionadas y retornos con ``efecto`` en weinstein."""
    rng = np.random.default_rng(seed)
    filas = []
    fechas = pd.bdate_range("2016-12-01", periods=n_fechas * 21)[::21][:n_fechas]
    for t in range(n_tk):
        etapa = np.repeat(rng.integers(1, 5, n_fechas // 6 + 1), 6)[:n_fechas]
        for i, f in enumerate(fechas):
            perm_w = etapa[i] == 2
            llen = rng.random() < 0.4
            r = {"ticker": f"T{t}", "fecha": f, "sin_rango": False, "ventana_completa": True, "llenada": llen,
                 "etapa": float(etapa[i]), "perm_sin_filtro": True, "perm_evitar_declive": etapa[i] != 4,
                 "perm_weinstein": perm_w, "bajo_vj": float(rng.random() < 0.5), "dias_hasta_fill": 10.0}
            for h in rb.HORIZ:
                r[f"base_ret{h}"] = rng.normal(0.01 + (efecto if perm_w else 0.0), 0.05)
                r[f"itt_exc{h}"] = rng.normal(efecto if perm_w else 0.0, 0.05)
                r[f"itt{h}"] = r[f"itt_exc{h}"] + r[f"base_ret{h}"]
            if llen:
                for h in (20, 60, 120, 252):
                    r[f"ret{h}"] = rng.normal(0.02 + (efecto if perm_w else 0.0), 0.08)
                r["mae60"] = -abs(rng.normal(0.08 - (efecto / 2 if perm_w else 0.0), 0.04))
                r["mae252"] = r["mae60"] - 0.05
                r["bounce"] = float(rng.random() < 0.6)
                r["perdida20"] = float(r["ret252"] < -0.2)
                r["mae60_20"] = float(r["mae60"] < -0.2)
                for h in rb.HORIZ:
                    r[f"exc{h}"] = r[f"ret{h}"] - r[f"base_ret{h}"]
            filas.append(r)
    return pd.DataFrame(filas)


def test_agregacion_por_politica_coincide_con_calculo_manual():
    o = rb.preparar(_universo_sintetico(n_tk=4, n_fechas=60))
    tabla = rb.tabla_metricas(o, grupos=["pol:sin_filtro", "pol:weinstein", "etapa:4"])
    w = o[o["perm_weinstein"] & o["valida"]]
    wf = w[w["llenada"]]
    m = tabla["TOTAL"]["pol:weinstein"]
    assert m["n_ordenes"] == len(w) and m["n_fills"] == len(wf)
    assert m["fill_rate"] == pytest.approx(len(wf) / len(w))
    assert m["ret60_media"] == pytest.approx(wf["ret60"].mean())
    assert m["ret252_mediana"] == pytest.approx(wf["ret252"].median())
    assert m["mae60_media"] == pytest.approx(wf["mae60"].mean())
    assert m["itt_exc60_media"] == pytest.approx(w["itt_exc60"].mean())
    s = tabla["TOTAL"]["pol:sin_filtro"]
    assert s["n_ordenes"] == int(o["valida"].sum())
    e4 = tabla["IS"]["etapa:4"]
    sub = o[(o["particion"] == "IS") & (o["etapa"] == 4) & o["valida"]]
    assert e4["n_ordenes"] == len(sub)
    assert tabla["IS"]["pol:sin_filtro"]["n_fechas"] + tabla["OOS"]["pol:sin_filtro"]["n_fechas"] == len(o)


# --- Estadistica ----------------------------------------------------------------------------------------------------------
def test_bootstrap_efecto_conocido_y_nulo():
    rng = np.random.default_rng(0)
    n = 2000
    bloques = np.repeat(np.arange(100), n // 100)
    a = rng.random(n) < 0.5
    y = rng.normal(0, 1, n) + np.where(a, 0.3, 0.0)
    r = rb.bootstrap_diferencia(y, a, ~a, bloques, n_boot=1000)
    assert r["ic"][0] > 0.1 and r["ic"][1] < 0.5 and r["ic"][0] < 0.3 < r["ic"][1]
    assert r["n_bloques"] == 100
    y0 = rng.normal(0, 1, n)
    r0 = rb.bootstrap_diferencia(y0, a, ~a, bloques, n_boot=1000)
    assert r0["ic"][0] < 0 < r0["ic"][1]
    r1 = rb.bootstrap_diferencia(y0 + 0.5, a, None, bloques, n_boot=500)        # una muestra
    assert r1["ic"][0] > 0.3


def test_bootstrap_bloques_ensancha_ic_con_correlacion_intra_bloque():
    rng = np.random.default_rng(1)
    bloques = np.repeat(np.arange(40), 50)
    efecto_bloque = rng.normal(0, 1, 40)[bloques]
    y = efecto_bloque + rng.normal(0, 0.1, len(bloques))
    a = np.ones(len(y), bool)
    ancho_bloque = np.diff(rb.bootstrap_diferencia(y, a, None, bloques, n_boot=800)["ic"])[0]
    ancho_iid = np.diff(rb.bootstrap_diferencia(y, a, None, np.arange(len(y)), n_boot=800)["ic"])[0]
    assert ancho_bloque > 3 * ancho_iid


def test_permutacion_desplazamiento_detecta_efecto_y_no_el_nulo():
    o = rb.preparar(_universo_sintetico(n_tk=10, n_fechas=60, efecto=0.06, seed=3))
    y, el = rb.valores(o, "ret60"), rb.elegibles(o, "ret60")
    a, b = rb.mascara(o, "pol:weinstein"), rb.mascara(o, "etapa:4")
    p = rb.p_permutacion(y, el, a, b, o["ticker"].to_numpy(), "mayor", n_perm=400)
    assert p < 0.01
    p_menor = rb.p_permutacion(y, el, a, b, o["ticker"].to_numpy(), "menor", n_perm=400)
    assert p_menor > 0.9
    p_c = rb.p_permutacion(y, el, a, b, o["ticker"].to_numpy(), "mayor", comun=True)
    assert 1 / 60 <= p_c <= 0.1
    o0 = rb.preparar(_universo_sintetico(n_tk=10, n_fechas=60, efecto=0.0, seed=4))
    ps = [rb.p_permutacion(rb.valores(o0, "ret60"), rb.elegibles(o0, "ret60"), rb.mascara(o0, "pol:weinstein"),
                           rb.mascara(o0, "etapa:4"), o0["ticker"].to_numpy(), "mayor", n_perm=200, semilla=s)
          for s in range(3)]
    assert all(0.02 < p_ for p_ in ps)


def test_indices_desplazados_es_rotacion_dentro_de_cada_ticker():
    tk = np.array(["A"] * 4 + ["B"] * 3)
    ix = rb._indices_desplazados(tk, {"A": 1, "B": 2})
    assert list(ix) == [1, 2, 3, 0, 6, 4, 5]
    assert sorted(ix[:4]) == [0, 1, 2, 3] and sorted(ix[4:]) == [4, 5, 6]


def test_signo_por_bloques():
    rng = np.random.default_rng(5)
    bloques = np.repeat(np.arange(60), 20)
    m = np.ones(len(bloques), bool)
    assert rb.p_signo_bloques(rng.normal(0.2, 1, len(bloques)), m, bloques, n_perm=1000) < 0.01
    assert rb.p_signo_bloques(rng.normal(0.0, 1, len(bloques)), m, bloques, n_perm=1000) > 0.02
    assert rb.p_signo_bloques(rng.normal(-0.2, 1, len(bloques)), m, bloques, "menor", n_perm=1000) < 0.01


def test_holm_valores_conocidos_y_none():
    adj = rb.holm([0.01, 0.04, 0.03, 0.005])
    assert adj == pytest.approx([0.03, 0.06, 0.06, 0.02])
    adj2 = rb.holm([0.2, None, 0.01, float("nan")])
    assert adj2[1] is None and adj2[3] is None
    assert adj2[2] == pytest.approx(0.02) and adj2[0] == pytest.approx(0.2)
    assert rb.holm([0.9, 0.8]) == pytest.approx([1.0, 1.0])          # acotado en 1
    assert rb.holm([0.02, 0.03]) == pytest.approx([0.04, 0.04])       # monotono (step-down)
    assert rb.holm([0.6, 0.7, 0.8]) == pytest.approx([1.0, 1.0, 1.0])


def test_tamano_del_efecto():
    rng = np.random.default_rng(7)
    xa, xb = rng.normal(0.5, 1, 4000), rng.normal(0, 1, 4000)
    assert rb.hedges_g(xa, xb) == pytest.approx(0.5, abs=0.06)
    assert rb.hedges_g(rng.normal(0.3, 1, 4000)) == pytest.approx(0.3, abs=0.05)
    assert rb.cohen_h(0.5, 0.5) == 0.0 and rb.cohen_h(0.6, 0.4) > 0.3


# --- Contrastes, veredictos y extremo a extremo ----------------------------------------------------------------------
def _c(hip, dir_ok, fav, insuf=False, alt="mayor"):
    return {"hipotesis": hip, "direccion_ok": dir_ok, "favorable": fav, "insuficiente": insuf, "alternativa": alt}


def test_criterios_y_veredictos():
    fill_ok, fill_mal = {"no_inferior": True}, {"no_inferior": False}
    h1a_ok = [_c("H1a", True, True), _c("H1a", True, False), _c("H1a", True, False), _c("H1a", False, False)]
    h1a_dir = [_c("H1a", True, False)] * 3 + [_c("H1a", False, False)]
    assert rb.cumple_hipotesis("H1a", h1a_ok)["cumple"]
    assert not rb.cumple_hipotesis("H1a", h1a_dir)["cumple"]                   # sin contraste favorable
    assert not rb.cumple_hipotesis("H1a", [_c("H1a", True, True)] + [_c("H1a", False, False)] * 3)["cumple"]
    h2 = [_c("H2", True, True), _c("H2", True, False, alt="menor")]
    assert rb.cumple_hipotesis("H2", h2, fill_ok)["cumple"]
    assert not rb.cumple_hipotesis("H2", h2, fill_mal)["cumple"]              # destruye el fill
    assert not rb.cumple_hipotesis("H2", [_c("H2", True, True), _c("H2", False, False)], fill_ok)["cumple"]
    si = {"cumple": True, "insuficiente": False}
    no = {"cumple": False, "insuficiente": False}
    ins = {"cumple": True, "insuficiente": True}
    assert rb.veredicto(no, si) == "soportada en OOS"
    assert rb.veredicto(si, si) == "soportada en OOS"
    assert rb.veredicto(si, no) == "solo IS"
    assert rb.veredicto(no, no) == "no soportada"
    assert rb.veredicto(si, ins) == "datos insuficientes"


def test_favorable_exige_holm_e_ic():
    base = {"alternativa": "mayor", "p_holm": 0.01, "ic95": [0.001, 0.02]}
    assert rb._favorable(base)
    assert not rb._favorable({**base, "p_holm": 0.06})
    assert not rb._favorable({**base, "ic95": [-0.001, 0.02]})
    assert rb._favorable({"alternativa": "menor", "p_holm": 0.01, "ic95": [-0.05, -0.01]})
    assert not rb._favorable({"alternativa": "menor", "p_holm": 0.01, "ic95": [-0.05, 0.01]})


def test_contrastes_efecto_conocido_soportado_y_nulo_no():
    o = rb.preparar(_universo_sintetico(n_tk=16, n_fechas=120, efecto=0.05, seed=11))
    # con Holm sobre 16 contrastes el p minimo de una permutacion es 16 / (n_perm + 1): hace falta n_perm >= ~400
    r = rb.ejecutar_contrastes(o[o["particion"] == "OOS"], n_boot=300, n_perm=800)
    c = {x["id"]: x for x in r["contrastes"]}
    assert c["H1a_ret60"]["direccion_ok"] and c["H1a_ret60"]["favorable"]
    assert c["H4b_itt60"]["favorable"] and c["H4b_itt60"]["n_b"] is None
    assert all(x["p_holm"] is not None and x["p_holm"] >= x["p"] for x in r["contrastes"])
    assert {x["familia"] for x in r["contrastes"]} == {"primaria", "secundaria"}
    assert len([x for x in r["contrastes"] if x["familia"] == "primaria"]) == 16
    o0 = rb.preparar(_universo_sintetico(n_tk=16, n_fechas=120, efecto=0.0, seed=12))
    r0 = rb.ejecutar_contrastes(o0[o0["particion"] == "OOS"], n_boot=300, n_perm=300)
    assert sum(x["favorable"] for x in r0["contrastes"]) <= 1


def test_datos_insuficientes_con_pocos_llenados():
    o = rb.preparar(_universo_sintetico(n_tk=2, n_fechas=30, efecto=0.05, seed=2))
    r = rb.ejecutar_contrastes(o, n_boot=100, n_perm=100)
    v = rb.cumple_hipotesis("H1a", r["contrastes"])
    assert v["insuficiente"]


def test_analizar_extremo_a_extremo_serializable():
    o = _universo_sintetico(n_tk=8, n_fechas=120, efecto=0.03, seed=21)
    an = rb.analizar(o, n_boot=100, n_perm=100)
    assert set(an["veredictos"]) >= {"H1", "H1a", "H1b", "H2", "H3", "H4a", "H4b", "H4"}
    validos = {"soportada en OOS", "solo IS", "no soportada", "datos insuficientes"}
    assert all(an["veredictos"][h]["veredicto"] in validos for h in ("H1", "H1a", "H1b", "H2", "H3", "H4a", "H4b"))
    assert {f["particion"] for f in an["walk_forward"]} == {"IS", "OOS"}
    assert set(an["metricas"]) == {"IS", "OOS", "TOTAL"}
    txt = json.dumps(rb._redondear(an))
    assert "NaN" not in txt and len(txt) < 400_000
    est = an["estabilidad_walk_forward"]["H1a_ret60"]
    assert set(est) == {"IS", "OOS"} and "/" in est["OOS"]


# --- Valor justo PIT (H3) -------------------------------------------------------------------------------------------------
def test_etiquetar_valor_justo_pit_y_caducidad():
    idx = pd.bdate_range("2020-01-01", periods=500)
    px = pd.Series(100.0, index=idx)
    puntos = [{"fecha_publicacion": "2020-02-14", "valor_justo": 120.0},
              {"fecha_publicacion": "2020-05-15", "valor_justo": 80.0}]
    o = _ordenes_sinteticas(["2020-02-13", "2020-02-14", "2020-05-14", "2020-05-18", "2021-03-01"])
    r = rb.etiquetar_valor_justo(o, puntos, px)
    assert np.isnan(r["vj_medio"].iloc[0])                       # antes de la primera publicacion
    assert r["vj_medio"].iloc[1] == 120.0 and r["bajo_vj"].iloc[1] == 1.0
    assert r["vj_medio"].iloc[2] == 120.0                         # el punto de mayo aun no esta publicado
    assert r["vj_medio"].iloc[3] == 80.0 and r["bajo_vj"].iloc[3] == 0.0
    assert np.isnan(r["vj_medio"].iloc[4])                        # > 200 dias desde la ultima publicacion
    assert r["px_vj"].iloc[3] == pytest.approx(100 / 80)


def test_mascara_combinada_y_grupos():
    o = pd.DataFrame({"perm_weinstein": [True, True, False], "etapa": [2.0, np.nan, 4.0],
                      "bajo_vj": [1.0, 0.0, np.nan], "perm_sin_filtro": True})
    assert list(rb.mascara(o, "pol:weinstein&vj:bajo")) == [True, False, False]
    assert list(rb.mascara(o, "pol:weinstein&vj:sobre")) == [False, True, False]
    assert list(rb.mascara(o, "etapa:nd")) == [False, True, False]
    assert list(rb.mascara(o, "etapa:4")) == [False, False, True]
    with pytest.raises(ValueError):
        rb.mascara(o, "x:1")


# --- Integracion opcional con el modulo real de regimen (si existe) ----------------------------------------------------------
def test_integracion_regimen_real_pit(df_sintetico):
    reg = pytest.importorskip("src.levels.regimen")
    rng = np.random.default_rng(3)
    idx = pd.bdate_range("2015-01-02", periods=1500)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.015, len(idx))))
    b = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, len(idx))))
    mk = lambda x: pd.DataFrame({"Open": x, "High": x * 1.01, "Low": x * 0.99, "Close": x, "Volume": 1e6}, index=idx)  # noqa: E731
    df, bench = mk(c), mk(b)
    etapas = reg.etapas_weinstein(df, bench)
    fechas = idx[[900, 1100, 1300]]
    o = rb.etiquetar_regimen(_ordenes_sinteticas(fechas), etapas, reg)
    for k, f in enumerate(fechas):
        corte = idx.get_loc(f)
        et_trunc = reg.etapas_weinstein(df.iloc[:corte + 1], bench.iloc[:corte + 1])   # solo datos <= fecha
        o2 = rb.etiquetar_regimen(_ordenes_sinteticas([f]), et_trunc, reg)
        assert o2["etapa"].iloc[0] == o["etapa"].iloc[k]
        assert o2["perm_weinstein"].iloc[0] == o["perm_weinstein"].iloc[k]
