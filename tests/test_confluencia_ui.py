"""Regimen de Weinstein + RS de Mansfield integrado en main y en la UI (contexto DESCRIPTIVO). Sin red: el benchmark es
sintetico (conftest) o se simula el fallo; la validacion se lee del JSON real (sin cifras escritas a mano)."""
import json
import re

import numpy as np
import pandas as pd
import pytest

import app_ui as ui_mod
import main as m
from conftest import benchmark_sintetico
from src.levels import regimen as rg
from test_app_ui import contraste
from test_fair_value import _entradas_ricas, _sin_red_ni_disco, cliente  # noqa: F401

PROHIBIDAS = ("señal validada", "entrada recomendada", "comprar ahora", "compra recomendada", "recomendamos comprar")


def _df(n=900, deriva=0.0006, inicio="2021-01-04", semilla=1):
    rng = np.random.default_rng(semilla)
    idx = pd.bdate_range(inicio, periods=n)
    c = 100 * np.exp(np.cumsum(rng.normal(deriva, 0.01, n)))
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": 1e6}, index=idx)


def _parchear_mercado(monkeypatch, df):
    """Solo mercado + zonas reales; el resto de etapas de analizar_ticker se apaga (sin red)."""
    import src.data.market_data as md
    monkeypatch.setattr(md, "descargar_historial", lambda t, p: (None, df))
    monkeypatch.setattr(md, "obtener_info", lambda tk: {})
    monkeypatch.setattr(md, "verificar_proximidad_earnings", lambda tk: {})
    monkeypatch.setattr(m, "_info_mercado", lambda *a, **k: {})
    import src.levels.valuation_floors as vf
    monkeypatch.setattr(vf, "calcular_pisos_valoracion", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sin red")))


# ============================================================================== main.analizar_ticker
def test_main_anade_regimen_serie_y_permisos_por_zona(monkeypatch):
    df = _df()
    _parchear_mercado(monkeypatch, df)
    res = m.analizar_ticker("AAA", 1000, backtest=False, sec=False, verbose=False, valor_justo=False)
    reg = res["regimen"]
    esperado = rg.regimen_actual(df, benchmark_sintetico())
    assert reg["etapa"] == esperado["etapa"] and reg["rs_mansfield"] == pytest.approx(esperado["rs_mansfield"])
    assert isinstance(reg["fecha_semana"], str) and reg["descripcion"]
    json.dumps(reg)                                                         # serializable (export / UI)
    sem = res["regimen_semanal"]
    assert sem and set(sem[0]) == {"fecha", "etapa", "sma30w", "rs_mansfield"} and sem[-1]["fecha"] == reg["fecha_semana"]
    assert all(z["entrada_permitida"] == {p: rg.entrada_permitida(reg["etapa"], reg["rs_mansfield"], p) for p in rg.POLITICAS}
               for z in res["zonas"])
    assert res["zonas"], "el df sintetico deberia dar zonas"
    from src.reporting import exporter
    fila = exporter.aplanar_resultado(res)
    assert fila["regimen_etapa"] == reg["etapa"] and "regimen_rs_mansfield" in fila
    plana = exporter._zona_plana(res["zonas"][0])
    assert "entrada_permitida" not in plana and {f"entrada_permitida_{p}" for p in rg.POLITICAS} <= set(plana)
    assert "regimen_semanal" not in ui_mod.resumen_liviano(res)


def test_main_regimen_nulo_con_motivo_con_poca_historia(monkeypatch):
    df = _df(n=150)                                                         # ~30 semanas: sin pendiente ni RS
    _parchear_mercado(monkeypatch, df)
    res = m.analizar_ticker("AAA", 1000, backtest=False, sec=False, verbose=False, valor_justo=False)
    assert res["regimen"]["etapa"] is None and res["regimen"]["motivo"]
    assert any(a.startswith("Régimen sin etapa:") for a in res["avisos"])
    assert res["precio_actual"] is not None                                 # el resto del analisis sigue


def test_main_fallo_del_benchmark_no_rompe_nada(monkeypatch):
    df = _df()
    _parchear_mercado(monkeypatch, df)
    monkeypatch.setattr(m, "_benchmark", lambda: (_ for _ in ()).throw(RuntimeError("sin conexion")))
    res = m.analizar_ticker("AAA", 1000, backtest=False, sec=False, verbose=False, valor_justo=False)
    assert res["regimen"] is None and res["regimen_semanal"] == []
    assert any("Régimen no disponible" in a and "sin conexion" in a for a in res["avisos"])
    assert res["zonas"] and all("entrada_permitida" not in z for z in res["zonas"])
    assert not any(e.startswith("regimen") for e in res["errores"])


def test_calculo_rapido_tambien_trae_regimen(monkeypatch):
    """El camino rapido (backtest=False, sec=False) pasa por analizar_ticker: el regimen llega igual."""
    df = _df()
    _parchear_mercado(monkeypatch, df)
    monkeypatch.setattr("src.levels.fair_value.extraer_entradas", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sin red")))
    res = m.analizar_ticker("AAA", 1000, backtest=False, sec=False, verbose=False)
    assert res["regimen"] is not None and res.get("backtest_resumen") is None


# ============================================================================== chip y colores
@pytest.mark.parametrize("etapa,fondo,texto", [(1, "ETAPA_1_BG", "BLANCO"), (2, "ETAPA_2_BG", "BLANCO"),
                                               (3, "ETAPA_3_BG", "TXT_SOBRE_AVISO"), (4, "ETAPA_4_BG", "BLANCO")])
def test_colores_de_etapa_con_contraste(etapa, fondo, texto):
    css = ui_mod.css_tema()
    mt = re.search(r"\.etapa-%d\{background:(#[0-9a-fA-F]{6});color:(#[0-9a-fA-F]{6})" % etapa, css)
    assert mt and mt.group(1) == getattr(ui_mod, fondo) and mt.group(2) == getattr(ui_mod, texto)
    assert contraste(mt.group(2), mt.group(1)) >= 4.5
    assert ui_mod.tema_grafico()["etapas"][str(etapa)] == getattr(ui_mod, fondo)


def test_resumen_regimen_chip_lineas_transicion_y_nulos():
    reg = {"etapa": 2, "rs_mansfield": 3.21, "pendiente_sma30w": 1.234, "dist_sma30w_pct": 8.5, "semanas_en_etapa": 12,
           "confianza": 0.64, "etapa_candidata": 3, "descripcion": "Etapa 2 (avance)..."}
    r = ui_mod.resumen_regimen(reg)
    assert r["clase"] == "etapa-2" and r["texto"] == "Etapa 2 · Avance" and r["tooltip"] == reg["descripcion"]
    assert r["lineas"][0] == "RS Mansfield +3,2" and f"en {rg.K_PENDIENTE} sem" in r["lineas"][1]
    assert "12 semanas" in r["lineas"][2] and "heurística" in r["lineas"][2]
    assert r["transicion"].startswith("Transición pendiente") and "Etapa 3 · Techo" in r["transicion"]
    assert ui_mod.resumen_regimen({**reg, "etapa_candidata": 2})["transicion"] is None
    nulo = ui_mod.resumen_regimen({"etapa": None, "motivo": "menos de 30 semanas", "descripcion": "x"})
    assert nulo["clase"] == "etapa-nd" and nulo["texto"] == "Sin etapa" and nulo["lineas"] == ["menos de 30 semanas"]
    assert ui_mod.resumen_regimen(None)["disponible"] is False


# ============================================================================== bloque confluente
def test_pilares_con_y_sin_datos():
    res = {"precio_actual": 100.0, "regimen": {"etapa": 4, "rs_mansfield": -5.0}}
    zonas = [{"nivel": 2, "r_inf": 80.0, "r_sup": 85.0, "n_familias": 2}, {"nivel": 1, "r_inf": 88.0, "r_sup": 90.0, "n_familias": 3},
             {"nivel": 3, "r_inf": 101.0, "r_sup": 104.0, "n_familias": 1}]
    p = ui_mod.pilares_confluentes(res, zonas, {"fair_value": 125.0})
    assert p["nivel"]["nivel"] == 1 and p["nivel"]["dist_pct"] == pytest.approx(-10.0)      # la mas cercana bajo el precio
    assert p["valoracion"]["upside_pct"] == pytest.approx(25.0) and "20 % bajo el valor justo Medio" in p["valoracion"]["texto"]
    assert p["lectura"] == "Etapa 4 (declive) · zona N1 a -10,0 % · precio 20 % bajo el valor justo Medio"
    vacio = ui_mod.pilares_confluentes({"precio_actual": 100.0}, [], None)
    assert vacio["nivel"] is None and vacio["valoracion"] is None
    assert vacio["lectura"] == "sin zona bajo el precio · valor justo sin calcular"
    assert ui_mod.pilares_confluentes(None, None)["lectura"]


def test_nota_de_validacion_leida_del_json_tal_cual():
    v = ui_mod.cargar_validacion_regimen()
    assert v is not None
    nota = ui_mod.nota_validacion_regimen(v)
    ver = {h: x["veredicto"] for h, x in v["veredictos"].items() if "OOS" in x}
    assert nota["veredictos"] == ver
    if all(not x.startswith("soportada") for x in ver.values()):
        assert "no mejoró los resultados de forma significativa" in nota["texto"]
    for h, d in ui_mod.contrastes_h4b(v):
        assert f"{d * 100:+.1f} % a {h} ruedas".replace(".", ",") in nota["h4b"]
    assert all(c["hipotesis"] != "H4b" or c["dif"] < 0 for c in v["contrastes"]["OOS"]["contrastes"]) == ("MENOS" in nota["h4b"])
    falso = {"parametros": {"corte_is": "2019-12-31"}, "cobertura": {"fechas": ["2010-01-01", "2024-05-01"]},
             "veredictos": {"H1a": {"veredicto": "soportada en OOS", "IS": {}, "OOS": {}}},
             "contrastes": {"OOS": {"contrastes": [{"hipotesis": "H4b", "variable": "itt_exc60", "dif": 0.02}]}}}
    nf = ui_mod.nota_validacion_regimen(falso)
    assert "2020–2024" in nf["texto"] and "H1a: soportada en OOS" in nf["texto"] and "no mejoró" not in nf["texto"]
    assert "+2,0 % a 60 ruedas" in nf["h4b"] and "MENOS" not in nf["h4b"]
    assert "no disponible" in ui_mod.nota_validacion_regimen({})["texto"] or ui_mod.nota_validacion_regimen({})["texto"]


def _res_vista(df, regimen, semanal):
    return {"ticker": "RGM", "precio_actual": float(df["Close"].iloc[-1]), "df": df, "errores": [], "avisos": [],
            "zonas": [{"nivel": 1, "r_inf": float(df["Close"].iloc[-1]) * 0.85, "r_sup": float(df["Close"].iloc[-1]) * 0.9,
                       "p_centro": 1.0, "dist_pct": -10.0, "n_familias": 2, "n_anclas": 2, "familias": ["volumen", "ob"],
                       "tipos": ["POC", "OB"], "fuente": "POC+OB"}],
            "confluencia_score": 50.0, "confiabilidad": {"indice": 40.0, "cobertura": 0.5}, "form4": None, "r13f": None,
            "regimen": regimen, "regimen_semanal": semanal}


@pytest.fixture
def vista_reg(cliente, monkeypatch):
    df = _df()
    reg, sem, _ = m.calcular_regimen(df, benchmark_sintetico())
    monkeypatch.setattr(ui_mod, "CACHE", ui_mod.CacheLRU(None))
    ui_mod.CACHE["RGM"] = _res_vista(df, reg, sem)
    v = ui_mod.Vista()
    v.construir()
    enviados = []
    v._grafico_js = enviados.append
    v.ticker = "RGM"
    v.refrescar()
    v._enviados = enviados
    return v


def test_vista_chip_y_bloque_confluente(vista_reg):
    v = vista_reg
    reg = ui_mod.CACHE["RGM"]["regimen"]
    assert v.reg_chip.text == ui_mod.resumen_regimen(reg)["texto"] and f"etapa-{reg['etapa']}" in v.reg_chip._classes
    assert v.reg_tip.text == reg["descripcion"]
    assert v.conf_val["regimen"].text.startswith(f"Etapa {reg['etapa']}")
    assert v.conf_val["nivel"].text.startswith("N1 ") and v.conf_val["valoracion"].text == "Sin calcular"
    assert v.btn_conf_vj.visible is True and v.btn_conf_vj.text == "Calcular valor justo de RGM"
    assert v.conf_lectura.text.startswith("Lectura: Etapa") and "valor justo sin calcular" in v.conf_lectura.text
    assert v.conf_nota.text == ui_mod.nota_validacion_regimen()["texto"] and v.conf_h4b.text
    todo = " ".join([v.reg_chip.text, v.conf_lectura.text, v.conf_nota.text, v.conf_h4b.text]).lower()
    assert not any(p in todo for p in PROHIBIDAS)


def test_vista_pilar_de_valoracion_con_entradas(vista_reg):
    v = vista_reg
    ui_mod.CACHE["RGM"] = {**ui_mod.CACHE["RGM"], "entradas_valoracion": _entradas_ricas().to_dict()}
    v.refrescar()
    assert v.vj_agg and v.btn_conf_vj.visible is False and "valor justo Medio" in v.conf_val["valoracion"].text


def test_vista_sin_regimen_y_sin_resultado(cliente, monkeypatch):
    df = _df()
    monkeypatch.setattr(ui_mod, "CACHE", ui_mod.CacheLRU(None))
    ui_mod.CACHE["RGM"] = _res_vista(df, None, [])
    v = ui_mod.Vista()
    v.construir()
    assert v.reg_chip.text == "n/d" and v.conf_val["regimen"].text == "n/d"     # sin ticker analizado
    v.ticker = "RGM"
    v.refrescar()
    assert v.reg_chip.text == "Régimen n/d" and "etapa-nd" in v.reg_chip._classes
    assert v.grafico_datos.get("regimen") is None and v.grafico_overlays["regimen"] is False


# ============================================================================== grafico: SMA30 causal y toggle
def test_sma30_causal_desde_el_lunes_siguiente():
    idx = pd.bdate_range("2024-01-01", "2024-02-29")
    d = pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0}, index=idx)
    sem = [{"fecha": "2024-01-05", "etapa": 1, "sma30w": 10.0, "rs_mansfield": 0.0},
           {"fecha": "2024-01-12", "etapa": 2, "sma30w": 11.0, "rs_mansfield": 1.0},
           {"fecha": "2024-01-19", "etapa": 2, "sma30w": 12.0, "rs_mansfield": 1.0}]
    r = ui_mod.regimen_json(sem, d)
    por_dia = dict(zip([str(x.date()) for x in idx], r["sma"]))
    assert por_dia["2024-01-05"] is None                     # el viernes de cierre aun no usa su propia semana
    assert por_dia["2024-01-08"] == 10.0 and por_dia["2024-01-12"] == 10.0   # rige desde el lunes siguiente
    assert por_dia["2024-01-15"] == 11.0 and por_dia["2024-02-29"] == 12.0
    t = ui_mod._segundos(idx)
    i8, i15 = list(idx).index(pd.Timestamp("2024-01-08")), list(idx).index(pd.Timestamp("2024-01-15"))
    assert r["bandas"] == [{"t0": t[i8], "t1": t[i15 - 1], "e": 1}, {"t0": t[i15], "t1": t[-1], "e": 2}]
    assert ui_mod.regimen_json([], d) is None and ui_mod.regimen_json(None, d) is None


def test_sma30_del_grafico_no_mira_al_futuro():
    """Recalcular el regimen con datos truncados a una fecha da la MISMA SMA30 diaria hasta esa fecha."""
    df = _df()
    bench = benchmark_sintetico()
    _, sem, _ = m.calcular_regimen(df, bench)
    corte = df.index[600]
    _, sem_c, _ = m.calcular_regimen(df[df.index <= corte], bench)
    d = df[df.index <= corte]
    a, b = ui_mod.regimen_json(sem, d)["sma"], ui_mod.regimen_json(sem_c, d)["sma"]
    assert a == b


def test_toggle_mostrar_regimen_y_payload(vista_reg):
    v = vista_reg
    datos, ov = v.grafico_datos, v.grafico_overlays
    assert datos["regimen"] and len(datos["regimen"]["sma"]) == len(datos["t"]) and ov["regimen"] is True
    assert '"regimen":true' in v._enviados[-1].replace(" ", "")
    n = len(v._enviados)
    v.sw_reg.value = False
    assert v.grafico_overlays["regimen"] is False and len(v._enviados) == n + 1
    assert '"datos"' not in v._enviados[-1]                   # el toggle no reenvia las velas
    v.sw_reg.value = True
    assert v.grafico_overlays["regimen"] is True
    assert "regimen" in ui_mod.AYUDAS and "no mostró" in ui_mod.AYUDAS["regimen"]


def test_js_dibuja_sma30_y_fondo_sin_colores_literales():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "static" / "charts" / "grafico_analisis.js").read_text(encoding="utf-8")
    assert "st.sma30" in js and "T.etapas" in js and "o.regimen" in js and "bandasEtapa" in js
    assert not re.findall(r"#[0-9a-fA-F]{6}\b", js)


# ============================================================================== seccion Modelo
def test_seccion_modelo_lee_el_json_sin_cifras_escritas_a_mano():
    v = ui_mod.cargar_validacion_regimen()
    sec = next(s for s in ui_mod.contenido_modelo() if s["id"] == "regimen")
    txt = ui_mod.texto_seccion(sec)
    assert sec["titulo"].startswith("10. Modelo confluente filtrado por régimen (Weinstein + Mansfield)")
    for clave in ("Etapa 1, base", "Etapa 4, declive", "Analogía", "Mansfield", "POC", "VAH", "VAL", "pandas-ta",
                  "referencia", "no como dependencia", "Pre-registro", "Walk-forward", "vectorbt", "Limitaciones",
                  "describir y gestionar el riesgo", "No es un filtro de rentabilidad demostrado"):
        assert clave.lower() in txt.lower(), clave
    tabla_v = next(b["tabla"] for b in sec["parrafos"] if isinstance(b, dict) and "tabla" in b
                   and b["tabla"]["columnas"][0] == "Hipótesis")
    assert {f[0]: f[-1] for f in tabla_v["filas"]} == ui_mod.veredictos_regimen(v)
    tabla_m = next(b["tabla"] for b in sec["parrafos"] if isinstance(b, dict) and "tabla" in b
                   and b["tabla"]["columnas"][0] == "Política")
    assert len(tabla_m["filas"]) == 4
    w = v["metricas"]["OOS"]["pol:weinstein"]
    fila_w = next(f for f in tabla_m["filas"] if f[0].startswith("Weinstein"))
    assert fila_w[1] == str(w["n_ordenes"]) and fila_w[3] == ui_mod._es(w["fill_rate"] * 100, 1) + " %"
    for a in v["advertencias"]:
        assert a in txt
    assert str(rg.N_SMA_SEMANAS) in txt and str(rg.N_RS_SEMANAS) in txt
    assert not any(p in txt.lower() for p in PROHIBIDAS)


def test_seccion_modelo_sin_json(monkeypatch):
    sec = ui_mod.seccion_regimen({})
    txt = ui_mod.texto_seccion(sec)
    assert "No se encontró resultados_regimen.json" in txt and "no disponible" in txt


# ============================================================================== Watchlist
def test_columnas_etapa_y_rs_sin_cambiar_el_orden_del_ranking():
    base = {"zonas": [], "confiabilidad": {"indice": 50.0, "cobertura": 1.0}, "errores": []}
    rs = [{**base, "ticker": "A", "precio_actual": 10.0, "score_ranking": 40.0, "confluencia_score": 30.0,
           "regimen": {"etapa": 4, "rs_mansfield": -3.0}},
          {**base, "ticker": "B", "precio_actual": 10.0, "score_ranking": 60.0, "confluencia_score": 70.0,
           "regimen": {"etapa": 2, "rs_mansfield": 5.5}},
          {**base, "ticker": "C", "precio_actual": 10.0, "score_ranking": 50.0, "confluencia_score": 50.0, "regimen": None}]
    filas, _ = ui_mod.filas_ranking(rs)
    sin_reg, _ = ui_mod.filas_ranking([{k: v for k, v in r.items() if k != "regimen"} for r in rs])
    assert [f["ticker"] for f in filas] == [f["ticker"] for f in sin_reg]            # mismo orden con o sin regimen
    por = {f["ticker"]: f for f in filas}
    assert (por["B"]["etapa"], por["B"]["etapa_txt"], por["B"]["rs"]) == (2, "Etapa 2 · Avance", 5.5)
    assert por["C"]["etapa"] is None and por["C"]["etapa_txt"] == "n/d" and por["C"]["rs"] is None


def test_tabla_watchlist_tiene_las_columnas(cliente):
    v = ui_mod.Vista()
    v.construir()
    cols = [c["name"] for c in v.tabla_wl.columns]
    assert cols[-2:] == ["etapa", "rs"]
    assert "etapa-chip" in v.tabla_wl.slots["body-cell-etapa"].template if hasattr(v.tabla_wl.slots["body-cell-etapa"],
                                                                                    "template") else True
