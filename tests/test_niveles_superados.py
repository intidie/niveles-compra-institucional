"""Niveles superados (zonas que el precio ya atraveso a la baja) y nucleo ponderado por volumen. Sin red."""
import os

import numpy as np
import pandas as pd
import pytest

import app_ui as ui_mod
import main as m
from src.levels import niveles_superados as ns
from src.levels import volume_liquidity as vl
from src.validation import backtest_ranges as br


def _df_caida(n_arriba=200, n_caida=60, n_abajo=40, alto=120.0, bajo=100.0):
    """Cierres planos en ``alto``, caida lineal a ``bajo`` y lateral en ``bajo`` (OHLC +-0.5 %)."""
    c = np.r_[np.full(n_arriba, alto), np.linspace(alto, bajo, n_caida), np.full(n_abajo, bajo)]
    idx = pd.bdate_range("2024-01-02", periods=len(c))
    return pd.DataFrame({"Open": c, "High": c * 1.005, "Low": c * 0.995, "Close": c,
                         "Volume": np.full(len(c), 1e6)}, index=idx)


def _a(tipo, centro, semi=0.5, familia=None):
    return {"tipo": tipo, "familia": familia or br.FAMILIAS[tipo], "lo": centro - semi, "hi": centro + semi,
            "centro": float(centro), "puntual": True}


# --- fecha_cruce -----------------------------------------------------------------------------------------
def test_fecha_cruce_primer_cierre_bajo_r_inf_tras_estar_por_encima():
    df = _df_caida()
    f = ns.fecha_cruce(df, 109.0, 111.0)
    assert f is not None
    t = pd.Timestamp(f)
    assert df.loc[t, "Close"] < 109.0
    previo = df[df.index < t]
    assert (previo["Close"] >= 109.0).iloc[-1]   # el dia anterior aun no la habia cruzado


def test_fecha_cruce_none_si_el_precio_nunca_estuvo_encima_o_no_la_cruzo():
    df = _df_caida()
    assert ns.fecha_cruce(df, 125.0, 130.0) is None     # nunca cerro por encima de r_sup
    assert ns.fecha_cruce(df, 95.0, 98.0) is None       # sigue por encima: no atravesada
    assert ns.fecha_cruce(None, 1.0, 2.0) is None


def test_fecha_cruce_desde_un_calculo_guardado():
    df = _df_caida()
    assert ns.fecha_cruce(df, 95.0, 98.0, desde=df.index[150]) is None           # nunca cerro bajo r_inf despues
    assert ns.fecha_cruce(df, 109.0, 111.0, desde=df.index[150]) is not None


# --- niveles_superados_pit ----------------------------------------------------------------------------------
def test_superados_solo_sobre_el_precio_y_atravesados():
    df = _df_caida()
    px, atr = 100.0, 2.0
    anclas = [_a("SWING", 110.0), _a("AVWAP", 110.3), _a("LOG", 126.0), _a("POC", 92.0)]
    sup = ns.niveles_superados_pit(anclas, px, atr, df)
    assert len(sup) == 1                                    # 126: nunca por encima; 92: zona activa bajo el precio
    c = sup[0]
    assert c["lo"] < 110.0 < c["hi"] and c["n_familias"] == 2 and c["fecha_cruce"]
    activas = br.clusters_pit(anclas, px, atr)
    assert all(z["hi"] < px for z in activas) and not any(z["lo"] <= 110.0 <= z["hi"] for z in activas)
    z = ns.zona_superada(c, px, 1)
    assert z["superada"] and z["origen"] == "anclas" and z["dist_pct"] > 0 and z["fuente"] == "AVWAP+SWING"


def test_clusters_banda_reproduce_clusters_pit():
    anclas = [_a("SWING", 90.0), _a("AVWAP", 90.4), _a("LOG", 80.0), _a("POC", 99.9)]
    a = br.clusters_pit(anclas, 100.0, 2.0)
    b = br.clusters_banda(anclas, 100.0, 2.0, 100.0 * (1 - br.DIST_MAX), 100.0 * (1 - br.DIST_MIN))
    assert [(c["lo"], c["hi"], c["tipos"]) for c in a] == [(c["lo"], c["hi"], c["tipos"]) for c in b]


# --- historial ---------------------------------------------------------------------------------------------
def _resumen(id_, fecha, zonas):
    return {"id": id_, "calculado_en": fecha + "T10:00:00+00:00", "fecha_ultimo_cierre": fecha, "zonas": zonas}


def test_superadas_desde_historial_filtra_cruce_posterior_precio_y_solapes():
    df = _df_caida()
    f_antes = str(df.index[150].date())       # antes de la caida
    resumenes = [
        _resumen("b", f_antes, [{"nivel": 1, "r_inf": 112.0, "r_sup": 114.0, "familias": ["volumen"]},
                                {"nivel": 2, "r_inf": 104.0, "r_sup": 106.0, "familias": ["swing"]},
                                {"nivel": 3, "r_inf": 90.0, "r_sup": 92.0, "familias": ["ob"]}]),   # sigue bajo el precio
        _resumen("a", f_antes, [{"nivel": 1, "r_inf": 113.0, "r_sup": 115.0, "familias": ["avwap"]}]),  # solapa a b/N1
    ]
    excluir = [{"r_inf": 103.0, "r_sup": 105.0}]                       # solapa con b/N2 -> se omite
    out = ns.superadas_desde_historial(resumenes, df, 100.0, excluir=excluir)
    assert [(z["r_inf"], z["calculo_id"]) for z in out] == [(112.0, "b")]
    assert out[0]["origen"] == "historial" and out[0]["fecha_cruce"] > f_antes
    assert ns.superadas_desde_historial(resumenes, df, 100.0, calculo_actual="b", excluir=excluir)[0]["calculo_id"] == "a"
    assert ns.superadas_desde_historial(None, df, 100.0) == [] and ns.superadas_desde_historial(resumenes, None, 1.0) == []


# --- main.analizar_ticker: informativos, fuera de capital / scores ------------------------------------------
def _parchear_main(monkeypatch, df, con_anclas: bool):
    import src.data.market_data as md
    import src.levels.fair_value as fvm
    import src.levels.valuation_floors as vf
    px = float(df["Close"].iloc[-1])
    monkeypatch.setattr(fvm, "extraer_entradas", lambda t, *a, **k: fvm.EntradasValoracion(ticker=t, precio=px))
    monkeypatch.setattr(md, "descargar_historial", lambda t, p: (object(), df))
    monkeypatch.setattr(md, "obtener_info", lambda tk: {})
    monkeypatch.setattr(md, "verificar_proximidad_earnings", lambda tk: {"alerta_activa": False, "mensaje": ""})
    monkeypatch.setattr(vf, "calcular_pisos_valoracion", lambda *a, **k: {"anclas": [], "pe": None})
    anclas = [_a("SWING", 110.0), _a("AVWAP", 110.3), _a("POC", 92.0), _a("HVN", 85.0)]
    cl = br.clusters_pit(anclas, px, 2.0)
    z = {"px": px, "atr_semanal": 2.0, "clusters": cl, "primario": br.rango_primario(cl)}
    if con_anclas:
        z["anclas"] = anclas
    monkeypatch.setattr(br, "calcular_zonas_pit", lambda d: z)


def test_main_zonas_superadas_no_entran_en_capital_ni_scores(monkeypatch):
    df = _df_caida()
    _parchear_main(monkeypatch, df, con_anclas=False)
    sin = m.analizar_ticker("AAA", 1000, verbose=False, backtest=False, sec=False, valor_justo=False)
    _parchear_main(monkeypatch, df, con_anclas=True)
    con = m.analizar_ticker("AAA", 1000, verbose=False, backtest=False, sec=False, valor_justo=False)
    assert sin["zonas_superadas"] == [] and len(con["zonas_superadas"]) == 1
    s = con["zonas_superadas"][0]
    assert s["superada"] and s["nivel"] == 1 and s["r_inf"] > con["precio_actual"] and s["fecha_cruce"]
    assert "capital_asignado" not in s and "acciones" not in s
    assert not any(z.get("superada") for z in con["zonas"])
    assert [(z["r_inf"], z["r_sup"], z.get("capital_asignado")) for z in con["zonas"]] == \
        [(z["r_inf"], z["r_sup"], z.get("capital_asignado")) for z in sin["zonas"]]
    assert con["confluencia_score"] == sin["confluencia_score"]
    assert con["confiabilidad"]["indice"] == sin["confiabilidad"]["indice"]
    assert not any("superad" in e for e in con["errores"])
    for z in con["zonas"]:                                   # trazabilidad del nucleo
        assert z["r_inf_amplio"] <= z["r_inf"] <= z["r_sup"] <= z["r_sup_amplio"]


# --- nucleo ponderado por volumen ---------------------------------------------------------------------------
def test_nucleo_sin_volumen_en_el_perfil_usa_peso_por_ancla():
    a1, a2 = _a("SWING", 110.0), _a("AVWAP", 110.3)               # sin peso_volumen (0): como peso 1 por ancla
    v = br.clusters_pit([a1, a2], 120.0, 2.0)[0]
    n = br.clusters_pit([dict(a1), dict(a2)], 120.0, 2.0, br.params_zonas(nucleo_ponderacion="anclas"))[0]
    assert (v["lo"], v["hi"]) == (n["lo"], n["hi"]) and v["anclas_nucleo"] == ["AVWAP", "SWING"]


def test_nucleo_ponderado_por_volumen_elige_el_ancla_con_mas_volumen():
    p = br.params_zonas(nucleo=True, nucleo_ponderacion="volumen")
    a1, a2 = _a("SWING", 90.0), _a("AVWAP", 90.8)               # puntuales +-0.5 (0.25 ATR): se solapan
    a1["peso_volumen"], a2["peso_volumen"] = 1.0, 9.0          # 90 % del volumen en el AVWAP
    c = br.clusters_pit([a1, a2], 100.0, 2.0, p)[0]
    assert c["lo_amplio"] < 90.0 and c["hi"] <= c["hi_amplio"]
    assert c["lo"] > 90.0 and c["lo"] <= 90.8 <= c["hi"]       # el nucleo es el AVWAP (>= 60 % del peso)
    assert c["anclas_nucleo"] == ["AVWAP"] and c["nucleo_ponderacion"] == "volumen"
    pesos = {a["tipo"]: a["peso_nucleo"] for a in c["anclas"]}
    assert pesos == pytest.approx({"SWING": 0.1, "AVWAP": 0.9})
    c_a = br.clusters_pit([dict(a1), dict(a2)], 100.0, 2.0, br.params_zonas(nucleo=True, nucleo_ponderacion="anclas"))[0]
    assert (c_a["lo"], c_a["hi"]) != (c["lo"], c["hi"])       # con peso 1 por ancla el nucleo no es el mismo


def test_defaults_vigentes_y_reproduccion_historica():
    p = br.params_zonas()
    assert p.nucleo is True and p.nucleo_ponderacion == "volumen"
    h = br.params_zonas(**br.PARAMS_HISTORICOS)
    assert h.nucleo is False and h.nucleo_ponderacion == "anclas"


def test_peso_volumen_en_anclas_pit_y_densidad_sin_look_ahead(df_sintetico):
    anclas, px, atr = br.anclas_pit(df_sintetico)
    assert anclas and all("peso_volumen" in a and a["peso_volumen"] >= 0 for a in anclas)
    corte = df_sintetico.iloc[:400]
    d1 = vl.densidad_volumen(corte, atr)
    futuro = df_sintetico.copy()
    futuro.iloc[400:, futuro.columns.get_loc("Volume")] *= 50       # cambiar el futuro no cambia la densidad en t
    d2 = vl.densidad_volumen(futuro.iloc[:400], atr)
    assert d1[0] == d2[0] and np.allclose(d1[2], d2[2])
    assert vl.peso_volumen(d1, d1[0] - 10.0) == 0.0


def test_backtest_rellena_peso_volumen_de_anclas_cacheadas(df_sintetico):
    cache = {}
    o1 = br.backtest_ticker("T", anios=1, paso=63, df=df_sintetico, verbose=False, anclas_cache=cache)
    for k in cache:                                               # simula una cache anterior a la ponderacion
        for a in cache[k][0]:
            a.pop("peso_volumen", None)
    o2 = br.backtest_ticker("T", anios=1, paso=63, df=df_sintetico, verbose=False, anclas_cache=cache)
    assert o1["r_sup"].tolist() == o2["r_sup"].tolist()


# --- UI: vista, grafico y tabla ----------------------------------------------------------------------------
def test_zonas_superadas_vista_une_calculo_e_historial_y_numera():
    df = _df_caida()
    res = {"ticker": "AAA", "precio_actual": 100.0, "df": df, "zonas": [{"r_inf": 92.0, "r_sup": 94.0}],
           "zonas_superadas": [{"nivel": 1, "r_inf": 109.5, "r_sup": 110.8, "familias": ["avwap", "swing"],
                                "fuente": "AVWAP+SWING", "fecha_cruce": "2024-11-01", "superada": True}]}
    hist = [_resumen("x", str(df.index[150].date()), [{"nivel": 1, "r_inf": 104.0, "r_sup": 106.0, "familias": ["ob"]}])]
    v = ui_mod.zonas_superadas_vista(res, hist)
    assert [z["nivel"] for z in v] == [1, 2] and [z["r_inf"] for z in v] == [104.0, 109.5]
    assert v[0]["origen"] == "historial"
    assert ui_mod.zonas_superadas_vista(None) == []


def test_overlays_y_filas_de_superadas(df_sintetico):
    datos = ui_mod.datos_grafico(df_sintetico, "AAA", None, None, 3)
    px = float(df_sintetico["Close"].iloc[-1])
    sup = [{"nivel": 1, "r_inf": px * 1.02, "r_sup": px * 1.04, "fuente": "SWING", "fecha_cruce": "2025-03-10",
            "familias": ["swing"]}]
    o = ui_mod.overlays_grafico(datos, "AAA", [], px, superadas=sup, nivel_seleccionado=101)
    assert len(o["superadas"]) == 1 and o["superadas"][0]["superada"] and o["superadas"][0]["sel"]
    assert o["superadas"][0]["etiqueta"].startswith("S1 superado 2025-03-10: $")
    assert round(px * 1.04, 4) in o["extras"]
    assert ui_mod.overlays_grafico(datos, "AAA", [], px)["superadas"] == []
    f = ui_mod.filas_superadas(sup, px)[0]
    assert f["id"] == 101 and f["nivel"] == "S1" and f["superado"] and f["capital"] is None and f["entrada"] is None
    assert f["dist_pct"] == pytest.approx(4.0)


@pytest.fixture
def cliente():
    from nicegui.client import Client
    from nicegui.page import page
    with Client(page("/")) as c:
        yield c


def test_vista_toggle_muestra_y_oculta_superadas(cliente, monkeypatch):
    df = _df_caida()
    res = {"ticker": "SUP", "precio_actual": 100.0, "df": df, "errores": [], "form4": None, "r13f": None,
           "confluencia_score": 20.0, "confiabilidad": {"indice": 40.0, "cobertura": 0.8}, "backtest_resumen": None,
           "zonas": [{"nivel": 1, "r_inf": 90.0, "r_sup": 94.0, "p_centro": 92.0, "dist_pct": -6.0, "n_familias": 1,
                      "n_anclas": 1, "familias": ["volumen"], "tipos": ["HVN"], "fuente": "HVN"}],
           "zonas_superadas": [{"nivel": 1, "r_inf": 109.5, "r_sup": 110.8, "p_centro": 110.15, "dist_pct": 10.8,
                                "n_familias": 2, "n_anclas": 2, "familias": ["avwap", "swing"], "tipos": ["AVWAP", "SWING"],
                                "fuente": "AVWAP+SWING", "fecha_cruce": "2024-11-01", "superada": True}]}
    monkeypatch.setitem(ui_mod.CACHE, "SUP", res)
    v = ui_mod.Vista()
    v.construir()
    assert v.sw_sup.value is ui_mod.MOSTRAR_SUPERADOS_POR_DEFECTO is True
    v.ticker = "SUP"
    v.refrescar()
    sup_rows = [r for r in v.tabla.rows if r.get("superado")]
    assert len(sup_rows) == 1 and sup_rows[0]["nivel"] == "S1" and sup_rows[0]["capital"] is None
    assert len([r for r in v.tabla.rows if not r.get("superado")]) == 1
    assert len(v.grafico_overlays["superadas"]) == 1
    assert sum(z.get("capital_asignado", 0) for z in v._zonas_vista) > 0      # el capital va solo a las activas
    assert "fila-superada" in str(v.tabla.props.get(":table-row-class-fn"))
    v.sw_sup.value = False                                                     # on_change -> refrescar()
    v.refrescar()
    assert not any(r.get("superado") for r in v.tabla.rows)
    assert v.grafico_overlays["superadas"] == []


def test_js_dibuja_superadas_discontinuas_y_las_reporta():
    ruta = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "charts",
                        "grafico_analisis.js")
    js = open(ruta, encoding="utf-8").read()
    assert "o.superadas" in js and "setLineDash([6, 4])" in js and "color_superado" in js
    assert "superadas: (o.superadas || []).length" in js                       # estado() para pruebas
    assert ui_mod.tema_grafico()["color_superado"] == ui_mod.MUTED
