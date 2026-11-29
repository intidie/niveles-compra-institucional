"""Tarjeta "Fair Value" de la pestana Valor Justo (estilo InvestingPro): 4 KPIs, 3 pistas de rango con escala comun,
detalle de modelos desplegable, grafica historica compacta (interpolada, sombreada, con ancla), avisos de datos y CSS
responsivo. Sin red: entradas sinteticas y ``CACHE`` en memoria."""
import json
import re

import numpy as np
import pandas as pd
import pytest

import app_ui as ui_mod
from src.levels import fair_value as fv
from test_app_ui import contraste
from test_fair_value import _anot_fair, _clic, _entradas_ricas, _sin_red_ni_disco, cliente, vista  # noqa: F401


# ============================================================================== utilidades
def _esc(medio=130.0, piso=80.0, modelos=None, usados=None, incert="Media", n_usados=6, cv=0.2):
    modelos = modelos if modelos is not None else [
        {"id": f"m{i}", "aplicable": True, "aplicable_medio": True, "precio_medio": v} for i, v in enumerate((90.0, 120.0, 170.0))]
    usados = usados if usados is not None else [m["id"] for m in modelos]
    return {"medio": {"fair_value": medio, "upside_pct": None, "margin_of_safety_price": None if medio is None else medio * 0.75, "incertidumbre": incert,
                      "n_usados": n_usados, "cv": cv, "modelos_usados": usados},
            "pesimista": {"fair_value": piso, "upside_pct": None}, "modelos": modelos}


def _intervalos(pista):
    w = ui_mod.PISTA_ANCHO_CIFRA_PCT
    return [(c["fila"], ui_mod._intervalo(c["pct"], c["ancla"], w)) for c in pista["cifras"]]


def _sin_solapes(pista):
    iv = _intervalos(pista)
    for i in range(len(iv)):
        for j in range(i + 1, len(iv)):
            (fa, (a0, a1)), (fb, (b0, b1)) = iv[i], iv[j]
            if fa == fb:
                assert a1 <= b0 or b1 <= a0, (pista["id"], iv)


def _df(precios):
    idx = pd.bdate_range("2024-01-02", periods=len(precios))
    c = np.asarray(precios, dtype=float)
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": 1e6}, index=idx)


# ============================================================================== 1. KPIs: calculo y colores
def test_resumen_tarjeta_upside_colores_rango_y_margen():
    k = ui_mod.resumen_tarjeta(_esc(medio=130.0, piso=80.0), 100.0, 0.25)
    assert k["fair"] == 130.0 and k["upside_pct"] == pytest.approx(30.0) and k["clase_up"] == "vj-up-pos"
    assert k["mos_precio"] == pytest.approx(97.5) and k["mos_pct"] == pytest.approx(25.0)
    assert k["piso"] == 80.0 and k["techo"] == 170.0 and k["n_rango"] == 3       # techo = maximo de los modelos usados
    assert k["diag"]["clave"] == "infra" and k["debil"] is False and k["incertidumbre"] == "Media" and k["cv"] == 0.2
    neg = ui_mod.resumen_tarjeta(_esc(medio=80.0), 100.0)
    assert neg["upside_pct"] == pytest.approx(-20.0) and neg["clase_up"] == "vj-up-neg" and neg["diag"]["clave"] == "sobre"
    nd = ui_mod.resumen_tarjeta(_esc(medio=None), 100.0)
    assert nd["upside_pct"] is None and nd["clase_up"] == "vj-up-nd" and nd["incertidumbre"] is None
    assert ui_mod.resumen_tarjeta(None, None)["fair"] is None


def test_regla_de_baja_confianza_atenua():
    assert ui_mod.resumen_tarjeta(_esc(n_usados=2), 100.0)["debil"] is True            # n < 3
    assert ui_mod.resumen_tarjeta(_esc(incert="Alta"), 100.0)["debil"] is True         # incertidumbre Alta
    assert ui_mod.resumen_tarjeta(_esc(incert="Baja", n_usados=5), 100.0)["debil"] is False


def test_frase_del_diagnostico():
    f = lambda px, v, *a: ui_mod.frase_diagnostico(ui_mod.diagnostico_valoracion(px, v, *a))  # noqa: E731
    assert f(187.0, 100.0) == "Sobrevalorada · precio 87 % sobre el valor justo"
    assert f(68.0, 100.0) == "Infravalorada · precio 32 % bajo el valor justo"
    assert f(105.0, 100.0).startswith("En línea · precio +5 % vs valor justo (±10 %)")
    assert f(68.0, 100.0, "Alta", 9).endswith(" · incert. Alta") and f(None, 100.0) == "n/d"


def test_kpis_de_la_vista_coinciden_y_cambian_de_color(vista):
    esc, k = vista.vj_esc, ui_mod.resumen_tarjeta(vista.vj_esc, 100.0, vista.vj_params.margen_seguridad)
    assert vista.vj_kpi["fair"].text == f"${k['fair']:,.2f}" and "vj-fair" in vista.vj_kpi["fair"]._classes
    assert f"${esc['medio']['margin_of_safety_price']:,.2f}" in vista.vj_kpi_sub["fair"].text and "25 %" in vista.vj_kpi_sub["fair"].text
    assert vista.vj_up.text == f"{k['upside_pct']:+.1f} %" and k["clase_up"] in vista.vj_up._classes
    assert vista.vj_kpi["precio"].text == "$100.00"
    assert vista.vj_kpi["incert"].text == f"Incertidumbre {k['incertidumbre']}" and "vj-mayus" in vista.vj_kpi["incert"]._classes
    assert re.search(r"CV \d,\d\d · \d+ modelos usados", vista.vj_kpi_sub["incert"].text)
    assert vista.vj_kpi["piso"].text == f"${k['piso']:,.2f}" and vista.vj_techo.text == f"${k['techo']:,.2f}"
    assert "estrés duro" in vista.vj_kpi_sub["piso"].text and "techo" in vista.vj_kpi_sub["piso"].text
    # margen de seguridad del slider: solo cambia el subtexto
    vista.vj_sl["mos"].value = 40
    assert "40 %" in vista.vj_kpi_sub["fair"].text and vista.vj_kpi["fair"].text == f"${k['fair']:,.2f}"
    # precio por encima del valor justo: rojo
    ui_mod.CACHE["RICA"]["precio_actual"] = vista.vj_agg["fair_value"] * 1.5
    vista._vj_aplicar()
    assert "vj-up-neg" in vista.vj_up._classes and vista.vj_up.text.startswith("-")
    assert vista.vj_kpi["diag"].text.startswith("Sobrevalorada") and "vj-mini" in vista.vj_kpi["diag"]._classes


def test_upside_atenuado_con_pocos_modelos(vista):
    vista._vj_seleccionar(["pe", "pb"])
    assert vista.vj_agg["n_usados"] == 2 and "vj-tenue" in vista.vj_up._classes
    assert "vj-dx-debil" in vista.vj_kpi["diag"]._classes and vista.vj_kpi["diag"].text.endswith("n=2")
    vista._vj_seleccionar(list(fv.IDS_MODELOS))
    k = ui_mod.resumen_tarjeta(vista.vj_esc, 100.0)
    assert ("vj-tenue" in vista.vj_up._classes) is k["debil"]                 # solo si el soporte sigue siendo debil


@pytest.mark.parametrize("clase,fondo,texto", [("vj-baja", "OK_BG", "BLANCO"), ("vj-media", "AVISO_BG", "TXT_SOBRE_AVISO"),
                                               ("vj-alta", "ERROR_BG", "BLANCO")])
def test_badges_de_incertidumbre_contraste(clase, fondo, texto):
    css = ui_mod.css_tema()
    m = re.search(r"\." + clase + r"\{background:(#[0-9a-fA-F]{6});color:(#[0-9a-fA-F]{6})", css)
    assert m and m.group(1) == getattr(ui_mod, fondo) and m.group(2) == getattr(ui_mod, texto)
    assert contraste(m.group(2), m.group(1)) >= 4.5


@pytest.mark.parametrize("color", ["OK_TXT", "ERROR_TXT", "MUTED", "COLOR_FAIR_VALUE"])
def test_cifras_de_color_legibles_incluso_atenuadas(color):
    c = getattr(ui_mod, color)
    assert contraste(c, ui_mod.BG_TARJETA) >= 4.5
    assert contraste(ui_mod.con_alfa(c, 0.8), ui_mod.BG_TARJETA, ui_mod.BG_TARJETA) >= 4.5      # .vj-tenue = opacidad .8
    css = ui_mod.css_tema()
    assert ".vj-tenue{opacity:.8}" in css


# ============================================================================== 2. pistas de rango
def test_fuentes_de_las_pistas_contrato_y_respaldos():
    df = _df(list(range(1, 400)))
    assert ui_mod.rango_52_semanas({"min_52s": 50.0, "max_52s": 90.0}, df) == {"min": 50.0, "max": 90.0, "origen": "motor"}
    r = ui_mod.rango_52_semanas({}, df)                                          # respaldo: ultimas 252 sesiones
    assert r["origen"] == "precios" and r["min"] == pytest.approx(148 * 0.99) and r["max"] == pytest.approx(399 * 1.01)
    assert ui_mod.rango_52_semanas(None, None) == {"min": None, "max": None, "origen": None}
    e = {"analistas_bajo": 90.0, "analistas_alto": 150.0, "analistas_medio": 120.0, "analistas_mediana": 118.0, "analistas_n": 31}
    assert ui_mod.objetivos_analistas(e) == {"bajo": 90.0, "alto": 150.0, "medio": 120.0, "mediana": 118.0, "n": 31}
    info = {"info": {"targetLowPrice": 80, "targetHighPrice": 100, "targetMeanPrice": 95, "numberOfAnalystOpinions": 12}}
    assert ui_mod.objetivos_analistas({}, info)["n"] == 12
    assert ui_mod.objetivos_analistas({"analistas_bajo": None, "analistas_n": None}) is None
    assert ui_mod.objetivos_analistas({"analistas_bajo": 9.0, "analistas_alto": 5.0, "analistas_medio": 7.0}) is None
    assert ui_mod.rango_modelos({"rango_modelos": {"min": 10.0, "max": 30.0, "n": 4}}) == {"min": 10.0, "max": 30.0, "n": 4}
    esc = _esc(usados=["m0", "m1"])                                               # m2 (170) fuera: outlier o desactivado
    assert ui_mod.rango_modelos(esc) == {"min": 90.0, "max": 120.0, "n": 2}
    assert ui_mod.rango_modelos(None) == {"min": None, "max": None, "n": 0}


def test_pistas_escala_comun_y_posiciones_en_porcentaje():
    e = {"min_52s": 80.0, "max_52s": 140.0, "analistas_bajo": 100.0, "analistas_alto": 200.0, "analistas_medio": 150.0,
         "analistas_n": 20}
    d = ui_mod.datos_pistas(_esc(medio=130.0, piso=60.0), 100.0, e)
    lo, hi = d["escala"]
    span = 200.0 - 60.0
    assert lo == pytest.approx(60.0 - span * ui_mod.PISTA_PAD) and hi == pytest.approx(200.0 + span * ui_mod.PISTA_PAD)
    pct = lambda v: (v - lo) / (hi - lo) * 100  # noqa: E731
    p = {x["id"]: x for x in d["pistas"]}
    assert [x["id"] for x in d["pistas"]] == ["mercado", "analistas", "modelos"]
    assert p["mercado"]["pct_marca"] == pytest.approx(pct(100.0), abs=1e-3) == pytest.approx(d["precio_pct"], abs=1e-3)
    assert p["analistas"]["pct_min"] == pytest.approx(pct(100.0), abs=1e-3)          # misma escala: 100 USD en el mismo %
    assert p["analistas"]["pct_marca"] == pytest.approx(pct(150.0), abs=1e-3) and p["analistas"]["subtitulo"] == "20 analistas"
    assert p["modelos"]["min"] == 60.0 and p["modelos"]["max"] == 170.0 and p["modelos"]["marca"] == 130.0
    assert p["modelos"]["subtitulo"] == "3 modelos activos"
    assert all(0 <= x[k] <= 100 for x in d["pistas"] for k in ("pct_min", "pct_max", "pct_marca"))
    for x in d["pistas"]:
        _sin_solapes(x)
        html = ui_mod.html_pista(x, d["precio_pct"])
        assert f'left:{d["precio_pct"]}%' in html                                      # linea del precio en las 3 pistas
        assert f'${x["marca"]:,.2f}' in html and "mín $" in html and "máx $" in html
    assert not re.findall(r"#[0-9a-fA-F]{6}\b", json.dumps(d))                          # sin colores en los datos


def test_pista_de_analistas_sin_cobertura_es_neutra_y_conserva_alineacion():
    d = ui_mod.datos_pistas(_esc(), 100.0, {"min_52s": 90.0, "max_52s": 110.0})
    an = next(x for x in d["pistas"] if x["id"] == "analistas")
    assert an["vacio"] == "Sin cobertura de analistas" and an["subtitulo"] == "sin cobertura" and an["cifras"] == []
    html = ui_mod.html_pista(an, d["precio_pct"])
    assert 'data-vacio="1"' in html and "Sin cobertura de analistas" in html and "vj-pista-base" in html
    assert f'left:{d["precio_pct"]}%' in html                                          # la marca del precio sigue alineada
    assert ui_mod.alto_pista(an) == ui_mod.PISTA_ALTO_BASE_PX + ui_mod.PISTA_FILA_PX       # mismo alto que una pista simple


def test_valores_cercanos_no_se_pisan():
    """Analistas casi iguales y el rango de 52 semanas en un extremo: las cifras se escalonan en filas distintas."""
    e = {"min_52s": 99.0, "max_52s": 101.0, "analistas_bajo": 100.5, "analistas_alto": 101.5, "analistas_medio": 101.0}
    esc = _esc(medio=500.0, piso=98.0, modelos=[{"id": "a", "aplicable": True, "precio_medio": 499.0},
                                                 {"id": "b", "aplicable": True, "precio_medio": 501.0}])
    d = ui_mod.datos_pistas(esc, 100.0, e)
    for x in d["pistas"]:
        _sin_solapes(x)
        if len(x["cifras"]) == 2:
            a, b = (ui_mod._intervalo(c["pct"], c["ancla"]) for c in x["cifras"])
            assert (a[1] <= b[0] or b[1] <= a[0]) or x["cifras"][0]["fila"] != x["cifras"][1]["fila"]
    mer = next(x for x in d["pistas"] if x["id"] == "mercado")
    assert [c["fila"] for c in mer["cifras"]] == [0, 1] and ui_mod.alto_pista(mer) > ui_mod.alto_pista(
        {"cifras": [{"fila": 0}]})
    # las cifras de los bordes se anclan hacia dentro (no se salen de la pista)
    for x in d["pistas"]:
        for c in x["cifras"]:
            ini, fin = ui_mod._intervalo(c["pct"], c["ancla"])
            assert ini >= -1e-9 and fin <= 100 + 1e-9, (x["id"], c)
        if x.get("ancla_marca"):
            assert x["ancla_marca"] == ("start" if x["pct_marca"] < 7.5 else "end" if x["pct_marca"] > 92.5 else "center")


def test_pistas_robustas_sin_datos_y_con_cero_a_dos_modelos():
    d = ui_mod.datos_pistas(None, None)
    assert d["escala"] is None and all(x["vacio"] for x in d["pistas"])
    assert all(ui_mod.html_pista(x, d["precio_pct"]) for x in d["pistas"])
    uno = _esc(medio=120.0, piso=None, modelos=[{"id": "a", "aplicable": True, "precio_medio": 120.0}], n_usados=1)
    d = ui_mod.datos_pistas(uno, 100.0, {})
    mod = next(x for x in d["pistas"] if x["id"] == "modelos")
    assert mod["min"] == mod["max"] == 120.0 and len(mod["cifras"]) == 1 and mod["subtitulo"] == "1 modelo activo"
    igual = ui_mod.datos_pistas(_esc(medio=100.0, piso=None, modelos=[]), 100.0, {})
    assert igual["escala"][0] < 100.0 < igual["escala"][1]                       # todo igual: la escala no colapsa


def test_vista_pinta_las_pistas_y_el_respaldo_de_52_semanas(vista, df_sintetico):
    d = vista.vj_pistas
    mer = next(x for x in d["pistas"] if x["id"] == "mercado")
    cola = df_sintetico.tail(ui_mod.SESIONES_52S)
    assert mer["min"] == pytest.approx(cola["Low"].min()) and mer["max"] == pytest.approx(cola["High"].max())
    assert mer["marca"] == 100.0 and "Sin cobertura de analistas" in vista.vj_pista_html["analistas"].content
    assert vista.vj_pista_sub["modelos"].text.endswith("activos") or "usados" in vista.vj_pista_sub["modelos"].text
    assert vista.vj_escala.text.startswith("escala común $")
    assert all(f'left:{d["precio_pct"]}%' in vista.vj_pista_html[i].content for i in ("mercado", "analistas", "modelos"))


def test_vista_usa_los_campos_del_contrato_si_el_motor_los_trae(vista):
    d = dict(ui_mod.CACHE["RICA"]["entradas_valoracion"])
    d.update(min_52s=70.0, max_52s=130.0, analistas_bajo=90.0, analistas_alto=160.0, analistas_medio=125.0, analistas_n=7)
    ui_mod.CACHE["RICA"]["entradas_valoracion"] = d                 # nuevas entradas (como un nuevo calculo)
    vista.refrescar()
    p = {x["id"]: x for x in vista.vj_pistas["pistas"]}
    assert (p["mercado"]["min"], p["mercado"]["max"]) == (70.0, 130.0)
    assert p["analistas"]["marca"] == 125.0 and vista.vj_pista_sub["analistas"].text == "7 analistas"
    assert "$125.00" in vista.vj_pista_html["analistas"].content


# ============================================================================== 3. detalle de modelos y toggles
def test_clic_en_n_modelos_activos_despliega_el_detalle(cliente, vista):
    assert vista.vj_exp_modelos.value is False
    _clic(cliente, "vj-ver-modelos")
    assert vista.vj_exp_modelos.value is True
    assert vista.vj_exp_modelos.props.get("data-exp") == "vj-modelos"


def test_toggles_recalculan_kpis_pistas_y_linea_de_analisis(vista):
    antes = (vista.vj_kpi["fair"].text, vista.vj_up.text, vista.vj_pista_html["modelos"].content, _anot_fair(vista)[0])
    sub0 = vista.vj_pista_sub["modelos"].text
    vista.vj_rows["dcf_5y_fcf"]["chk"].value = False
    med = vista.vj_agg["fair_value"]
    despues = (vista.vj_kpi["fair"].text, vista.vj_up.text, vista.vj_pista_html["modelos"].content, _anot_fair(vista)[0])
    assert all(a != b for a, b in zip(antes, despues))
    assert vista.vj_kpi["fair"].text == f"${med:,.2f}" and f"${med:,.2f}" in vista.vj_pista_html["modelos"].content
    assert f"${med:,.2f}" in _anot_fair(vista)[0] and vista.vj_pista_sub["modelos"].text != sub0
    vista.vj_sl["wacc"].value = 12.0                                    # slider: tambien KPIs + pistas + linea
    assert f"${vista.vj_agg['fair_value']:,.2f}" in vista.vj_pista_html["modelos"].content
    assert f"${vista.vj_agg['fair_value']:,.2f}" in _anot_fair(vista)[0]


def test_estado_vacio_reinicia_la_tarjeta(cliente):
    v = ui_mod.Vista()
    v.construir()
    assert v.vj_up.text == "n/d" and v.vj_techo.text == "n/d" and "vj-up-nd" in v.vj_up._classes
    assert all('data-vacio="1"' in v.vj_pista_html[i].content for i in ("mercado", "analistas", "modelos"))
    assert v.vj_escala.text == "" and not list(v.vj_avisos_datos.default_slot.children)


def test_con_cero_modelos_validos_no_falla(cliente, df_sintetico, monkeypatch):
    e = fv.EntradasValoracion(ticker="VACIA", precio=50.0, acciones_diluidas=10.0)
    monkeypatch.setitem(ui_mod.CACHE, "VACIA", {"ticker": "VACIA", "precio_actual": 50.0, "df": df_sintetico, "zonas": [],
                                                 "errores": [], "entradas_valoracion": e.to_dict()})
    v = ui_mod.Vista()
    v.construir()
    v.ticker = "VACIA"
    v.refrescar()
    assert v.vj_kpi["fair"].text == "n/d" and v.vj_up.text == "n/d" and v.vj_techo.text == "n/d"
    assert 'data-vacio="1"' in v.vj_pista_html["modelos"].content and v.vj_kpi["precio"].text == "$50.00"


# ============================================================================== 4. avisos de datos (ADRs: FX / ratio)
def test_avisos_de_datos_compactos(vista):
    d = dict(ui_mod.CACHE["RICA"]["entradas_valoracion"])
    d.update(moneda_conflicto="Reporta en EUR y cotiza en USD: se convierte con FX", avisos=[
        "ADR: 1 ADR = 1 acción ordinaria", "caja: XBRL difiere 29 % de yfinance", "otro aviso"])
    ui_mod.CACHE["RICA"]["entradas_valoracion"] = d
    vista.refrescar()
    hijos = list(vista.vj_avisos_datos.default_slot.children)
    visibles = [h.text for h in hijos if hasattr(h, "text") and h.text.startswith("Aviso: ")]
    assert visibles == ["Aviso: Reporta en EUR y cotiza en USD: se convierte con FX", "Aviso: ADR: 1 ADR = 1 acción ordinaria"]
    mas = [h for h in hijos if h.props.get("data-exp") == "vj-avisos-mas"]
    assert len(mas) == 1 and mas[0].props["label"] == "2 aviso(s) más"


# ============================================================================== 5. grafica historica compacta
def _serie_trimestral():
    fechas = [str(d.date()) for d in pd.date_range("2024-01-01", "2024-12-31", freq="7D")]
    return {"fechas": fechas, "valor_justo": [100.0] * len(fechas), "precio": [90.0 + i for i in range(len(fechas))],
            "puntos_trimestrales": [{"fecha_publicacion": "2024-01-15", "valor_justo": 100.0},
                                    {"fecha_publicacion": "2024-07-15", "valor_justo": 160.0}],
            "ancla": {"fecha": fechas[-1], "valor_justo": 130.0}, "notas": []}


def test_interpolacion_lineal_entre_reportes_y_ancla():
    s = _serie_trimestral()
    vj = ui_mod.interpolar_valor_justo(s)
    f = s["fechas"]
    assert vj[0] is None                                                         # antes del primer reporte: sin dato
    i_med = f.index("2024-04-15")                                                # a mitad de camino entre 100 y 160
    dias = (pd.Timestamp("2024-04-15") - pd.Timestamp("2024-01-15")).days / (pd.Timestamp("2024-07-15") - pd.Timestamp("2024-01-15")).days
    assert vj[i_med] == pytest.approx(100 + 60 * dias, abs=1e-3)
    assert vj[-1] == pytest.approx(130.0)                                        # termina en el ancla
    sin_puntos = {**s, "puntos_trimestrales": [], "valor_justo": [1.0] * len(f)}
    assert ui_mod.interpolar_valor_justo(sin_puntos) == [1.0] * len(f)           # < 2 nodos: la curva del motor
    assert ui_mod.interpolar_valor_justo(None) == []
    difs = np.diff([v for v in vj if v is not None])
    assert np.count_nonzero(np.abs(np.diff(difs)) > 1e-2) <= 3                   # rectas por tramos: sin escalones


def test_compacto_sombreado_verde_rojo_ancla_y_estructura():
    s = _serie_trimestral()
    opc = ui_mod.opciones_historico_compacto(s)
    nombres = [x["name"] for x in opc["series"]]
    assert nombres == ["_base", ui_mod.SERIE_INFRA, ui_mod.SERIE_SOBRE, ui_mod.SERIE_VJ, ui_mod.SERIE_PRECIO]
    ser = {x["name"]: x for x in opc["series"]}
    vj = [v for _, v in ser[ui_mod.SERIE_VJ]["data"]]
    px = [v for _, v in ser[ui_mod.SERIE_PRECIO]["data"]]
    for i, (p, v) in enumerate(zip(px, vj)):
        b, g, r = (ser[n]["data"][i][1] for n in ("_base", ui_mod.SERIE_INFRA, ui_mod.SERIE_SOBRE))
        if p is None or v is None:
            assert b is g is r is None
            continue
        assert b == pytest.approx(min(p, v), abs=0.01) and g == pytest.approx(max(v - p, 0), abs=0.01)
        assert r == pytest.approx(max(p - v, 0), abs=0.01)
    assert all(ser[n]["stack"] == "sombra" for n in ("_base", ui_mod.SERIE_INFRA, ui_mod.SERIE_SOBRE))
    assert ser[ui_mod.SERIE_INFRA]["areaStyle"]["color"].startswith("rgba(86,211,100")       # OK_TXT
    assert ser[ui_mod.SERIE_SOBRE]["areaStyle"]["color"].startswith("rgba(255,139,129")      # ERROR_TXT
    mp = ser[ui_mod.SERIE_VJ]["markPoint"]["data"][0]
    assert mp["coord"] == [s["fechas"][-1], 130.0] and mp["label"]["formatter"] == "Hoy $130.00"
    assert "bandas" not in json.dumps(opc) and "dataZoom" in opc and len(opc["dataZoom"]) == 1
    raw = json.dumps(opc)
    assert set(re.findall(r"#[0-9a-fA-F]{6}\b", raw)) <= {v for v in ui_mod.PALETA.values() if v.startswith("#")}
    vacio = ui_mod.opciones_historico_compacto(None, None, "Sin datos")
    assert vacio["title"]["text"] == "Sin datos" and [x["name"] for x in vacio["series"]] == nombres


def test_vista_usa_la_grafica_compacta_con_ancla_y_resize(cliente, vista, monkeypatch):
    from nicegui import ui
    assert vista.vj_hist.props["data-grafico"] == "vj-historico" and "250px" in vista.vj_hist._style.get("height", "")
    assert len(vista.vj_hist.options["series"]) == 5
    vj = [v for _, v in next(x for x in vista.vj_hist.options["series"] if x["name"] == ui_mod.SERIE_VJ)["data"] if v is not None]
    assert vj[-1] == pytest.approx(vista.vj_agg["fair_value"], abs=0.01)
    textos = [getattr(e, "text", "") for e in cliente.elements.values()]
    assert ui_mod.TEXTO_ILUSTRATIVA in textos and "interpolada entre reportes" in ui_mod.TEXTO_ILUSTRATIVA
    llamadas = []
    monkeypatch.setattr(ui.echart, "run_chart_method", lambda self, n, *a, **k: llamadas.append(self.props.get("data-grafico")))
    vista.tabs.set_value("valor_justo")
    assert "vj-historico" in llamadas                                               # resize al mostrar la pestana


# ============================================================================== 6. responsivo
def test_css_responsivo_4_2_1_columnas_con_container_queries(cliente):
    css = ui_mod.css_tema()
    assert ".vj-tarjeta{container-type:inline-size" in css
    assert ".vj-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr))" in css
    m2 = re.search(r"@container \(max-width: (\d+)px\)\{\.vj-kpis\{grid-template-columns:repeat\(2,minmax\(0,1fr\)\)\}", css)
    m1 = re.search(r"@container \(max-width: (\d+)px\)\{\.vj-kpis\{grid-template-columns:minmax\(0,1fr\)\}", css)
    assert m2 and m1 and int(m1.group(1)) < int(m2.group(1))
    assert ".vj-pistas-fila{grid-template-columns:minmax(0,1fr)}" in css            # estrecho: etiqueta encima de la pista
    v = ui_mod.Vista()
    v.construir()
    from nicegui import ui
    panel = next(e for e in cliente.elements.values() if isinstance(e, ui.tab_panel) and "vj-tarjeta" in e._classes)
    assert panel.props["name"] == "valor_justo"
    assert [e.props["data-kpi"] for e in cliente.elements.values() if e.props.get("data-kpi")] == ["fair", "upside", "incert", "rango"]
    grid = next(e for e in cliente.elements.values() if e.props.get("data-bloque") == "kpis")
    assert "vj-kpis" in grid._classes


def test_seccion_modelo_y_guia_describen_la_tarjeta():
    txt = ui_mod.texto_seccion(next(s for s in ui_mod.contenido_modelo() if s["id"] == "valor_justo"))
    for clave in ("La tarjeta de la pestaña Valor Justo", "misma escala", "52 semanas", "objetivos de analistas",
                  "interpola en línea recta", "compacta"):
        assert clave in txt, clave
    guia = " ".join(ui_mod.texto_guia_tarjeta())
    for clave in ("Upside", "Incertidumbre", "Rango (Spread)", "misma escala", "precio actual", "no un precio objetivo"):
        assert clave in guia, clave


# ============================================================================== 7. ponderacion dinamica de familias y textos
def test_regla_de_pesos_lee_las_constantes_del_motor(monkeypatch):
    txt = ui_mod.regla_pesos_familias()
    assert "raíz cuadrada" in txt and f"máximo {fv.N_CAP_FAMILIA}" in txt and "10 %" in txt
    ej = fv.pesos_familias_dinamicos({"DCF": 6, "Múltiplos": 5, "Valor / Dividendos": 1})
    assert all(f"{g} {ui_mod._pct(w, 0)}" in txt for g, w in ej.items())
    monkeypatch.setattr(fv, "N_CAP_FAMILIA", 7)
    monkeypatch.setattr(fv, "PESO_FAMILIA_MIN", 0.12)
    monkeypatch.setattr(fv, "PESO_FAMILIA_EXPONENTE", 0.6)
    otro = ui_mod.regla_pesos_familias()
    assert "máximo 7" in otro and "12 %" in otro and "potencia 0,6" in otro


def test_texto_pesos_familias_con_los_pesos_reales():
    agg = {"fair_value": 100.0, "metodo": "familias_ponderadas", "n_por_familia": {"DCF": 6, "Múltiplos": 5, "Valor / Dividendos": 1},
           "pesos_familias": fv.pesos_familias_dinamicos({"DCF": 6, "Múltiplos": 5, "Valor / Dividendos": 1})}
    t = ui_mod.texto_pesos_familias(agg)
    assert t.startswith("Peso de cada familia en el valor justo: DCF ") and "(n=6)" in t and "Valor / Dividendos" in t
    assert ui_mod.texto_pesos_familias({"fair_value": 1.0, "metodo": "promedio_simple"}).startswith("Consolidado: promedio simple")
    assert ui_mod.texto_pesos_familias({"fair_value": None}) == "" and ui_mod.texto_pesos_familias(None) == ""


def test_la_tarjeta_muestra_los_pesos_y_siguen_a_los_toggles(vista):
    med = vista.vj_agg
    assert med["metodo"] == "familias_ponderadas" and vista.vj_pesos.text == ui_mod.texto_pesos_familias(med)
    for g, w in med["pesos_familias"].items():
        assert f"{g} {ui_mod._es(w * 100, 0)} %" in vista.vj_pesos.text
    vista._vj_seleccionar(ui_mod.ids_por_familia("DCF"))
    assert vista.vj_pesos.text == "Peso de cada familia en el valor justo: DCF 100 % (n=" + str(vista.vj_agg["n_usados"]) + ")"
    textos = [e.text for e in vista.vj_comp.default_slot.children if hasattr(e, "text")]
    assert any("Promedio igualado (1/3 por familia, informativo)" in t for t in textos)
    assert not any("1/3 cada una" in t for t in textos)


def test_textos_sin_igualacion_obsoleta_y_con_ev_ocf_forward_y_adr():
    sec = ui_mod.texto_seccion(next(s for s in ui_mod.contenido_modelo() if s["id"] == "valor_justo"))
    assert "promedio ponderado por familias" in sec and "un tercio DCF" not in sec
    assert "EV/OCF" in sec and "EPS forward" in sec and "amortización" in sec
    assert "ratio ADR" in sec and "tipo de cambio vigente" in sec and "histórico" in sec
    assert f"{len([m for m in fv.MODELOS if m[2] == 'Múltiplos'])} modelos: " in sec
    guia = " ".join(ui_mod.texto_guia_tarjeta())
    assert "iguala el peso" not in guia and "ratio ADR" in guia and "rendimientos decrecientes" in guia
    expl = {m["id"]: m["linea"] for m in ui_mod.explicacion_modelos()["modelos"]}
    assert len(expl) == len(fv.MODELOS) and "amortización" in expl["pe"] and "forward" in expl["pe"]
    assert "OCF" in expl.get("ev_ocf", "OCF")
    fam = dict(ui_mod.explicacion_modelos()["familias"])
    assert all(n in fam["Múltiplos"] for _i, n, f in fv.MODELOS if f == "Múltiplos")
    from pathlib import Path
    raiz = Path(__file__).resolve().parent.parent
    for doc in ("README.md", "docs/GUIA_POST_RESULTADOS.md"):
        txt = (raiz / doc).read_text(encoding="utf-8")
        assert "15 modelos" not in txt and "iguala el peso de las familias" not in txt, doc
