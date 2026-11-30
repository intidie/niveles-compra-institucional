"""Modo InvestingPro (Finbox) de la pestana Valor Justo y linea azul de valor justo historico en Analisis. Sin red: el
modulo ``fair_value_ip`` se SIMULA con el contrato acordado (mismo formato que ``fair_value.calcular_escenarios``)."""
import re
import types
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import app_ui as ui_mod
from test_fair_value import _anot_fair, _clic, _entradas_ricas, _sin_red_ni_disco, cliente  # noqa: F401

RAIZ = Path(__file__).resolve().parent.parent
# (id, nombre como en InvestingPro, familia, valor con precio 100): ps es outlier (> 2x), epv desactivado por defecto,
# ddm no aplica
MODS = [("ip_pe", "P/E Multiples", "Múltiplos", 95.0), ("ip_ev_ebitda", "EV / EBITDA Multiples", "Múltiplos", 110.0),
        ("ip_ps", "Price / Sales Multiples", "Múltiplos", 250.0), ("ip_dcf5_ebitda_exit", "5Y DCF EBITDA Exit", "DCF", 120.0),
        ("ip_ddm_stable", "DDM Stable Growth", "Dividendos", None), ("ip_epv", "Earnings Power Value", "Valor", 80.0)]


def _agg(vals: dict, px: float, mos: float, outl: list, act: set) -> dict:
    usados = {k: v for k, v in vals.items() if k not in outl}
    if not usados:
        return {"fair_value": None, "upside_pct": None, "margin_of_safety_price": None, "incertidumbre": "Muy alta", "cv": None,
                "n_validos": len(vals), "n_usados": 0, "modelos_usados": [], "modelos_outlier": outl,
                "metodo": ui_mod.METODO_IP, "rango_modelos": {"min": None, "max": None, "n": 0}, "motivo": "ninguno"}
    v = np.array(list(usados.values()))
    mu = float(v.mean())
    return {"fair_value": mu, "upside_pct": (mu / px - 1) * 100, "margin_of_safety_price": mu * (1 - mos),
            "incertidumbre": "Media", "cv": float(v.std() / mu), "n_validos": len(vals), "n_usados": len(usados),
            "modelos_usados": list(usados), "modelos_outlier": outl, "metodo": ui_mod.METODO_IP,
            "rango_modelos": {"min": float(v.min()), "max": float(v.max()), "n": len(usados)}, "motivo": None,
            "modelos_desactivados": [i for i, *_ in MODS if i not in act], "familias_usadas": []}


def _fabrica(llamadas: list, falla: bool = False):
    def calcular_escenarios_ip(entradas, ticker=None, tk_obj=None, params=None, modelos_activos=None, margen_seguridad=None,
                               precio_actual=None, pares=None, reactivar_outliers=None):
        llamadas.append({"activos": None if modelos_activos is None else list(modelos_activos),
                         "reactivar": list(reactivar_outliers or []), "params": params})
        if falla:
            raise ConnectionError("sin pares (simulado)")
        px = precio_actual or 100.0
        mos = 0.25 if margen_seguridad is None else margen_seguridad
        defecto = [i for i, *_ in MODS if i != "ip_epv"]
        act = set(modelos_activos if modelos_activos is not None else defecto)
        reac = set(reactivar_outliers or [])
        out = {}
        for esc, f in (("medio", 1.0), ("pesimista", 0.9)):
            vals = {i: v * f for i, _n, _fa, v in MODS if i in act and v}
            outl = [i for i, v in vals.items() if (v > 2 * px or v < 0.4 * px) and i not in reac]
            out[esc] = _agg(vals, px, mos, outl, act)
        outl_m = set(out["medio"]["modelos_outlier"])
        out["modelos"] = [{"id": i, "nombre": n, "familia": fa, "aplicable": v is not None,
                           "motivo": None if v is not None else "sin dividendos regulares", "precio_medio": v,
                           "precio_pesimista": None if v is None else v * 0.9, "activo": i in act,
                           "activo_por_defecto": i != "ip_epv", "motivo_perfil": None if i != "ip_epv" else None,
                           "outlier_precio": i in outl_m} for i, n, fa, v in MODS]
        out["supuestos"] = {"medio": {"wacc": 0.09, "g": 0.03}, "pesimista": {"wacc": 0.095}, "avisos": []}
        out["perfil"] = {"id": "investingpro", "nombre": "InvestingPro / Finbox", "descripcion": "Metodo IP.",
                         "modelos_por_defecto": defecto, "desactivados_por_defecto": {"ip_epv": ""}, "reglas_aplicadas": []}
        out["rango_modelos"] = out["medio"]["rango_modelos"]
        out["piso_pesimista"] = out["pesimista"]["fair_value"]
        return out

    def serie_fair_value_ip_historica(entradas, df, ticker=None, pares=None, modelos_activos=None, modo=None, anios=None,
                                      usar_cache=True, params=None):
        fechas = [str(d.date()) for d in pd.date_range(df.index[-300], df.index[-1], freq="7D")]
        vj = [90.0 if i < len(fechas) // 3 else (100.0 if i < 2 * len(fechas) // 3 else 108.33) for i in range(len(fechas))]
        return {"fechas": fechas, "valor_justo": vj, "n_modelos": [3] * len(fechas), "notas": ["no PIT"],
                "desde_cache": False, "tiempo_s": 0.0}
    return types.SimpleNamespace(calcular_escenarios_ip=calcular_escenarios_ip, OUTLIER_ALTO=2.0, OUTLIER_BAJO=0.4,
                                 MODELOS_IP=tuple((i, n, fa) for i, n, fa, _v in MODS), N_PARES=4,
                                 serie_fair_value_ip_historica=serie_fair_value_ip_historica)


def _instalar(monkeypatch, mod):
    monkeypatch.setattr(ui_mod, "VJ_METODO_DEFECTO", "ip")
    monkeypatch.setattr(ui_mod, "modulo_ip", lambda: mod)
    monkeypatch.setitem(ui_mod._MODULO_IP, "mod", mod)


def _res(t, df, px=100.0):
    e = _entradas_ricas()
    e.ticker = t
    return {"ticker": t, "precio_actual": px, "df": df, "zonas": [], "errores": [], "avisos": [], "form4": None, "r13f": None,
            "confluencia_score": 50.0, "confiabilidad": {"indice": 40.0, "cobertura": 0.5}, "entradas_valoracion": e.to_dict()}


@pytest.fixture
def ip(cliente, df_sintetico, monkeypatch):
    llamadas = []
    mod = _fabrica(llamadas)
    _instalar(monkeypatch, mod)
    monkeypatch.setattr(ui_mod, "CACHE", ui_mod.CacheLRU(None))
    monkeypatch.setattr(ui_mod, "CACHE_SERIES", ui_mod.CacheLRU(None))
    ui_mod.CACHE["RICA"] = _res("RICA", df_sintetico)
    ui_mod.CACHE["OTRA"] = _res("OTRA", df_sintetico, 80.0)
    v = ui_mod.Vista()
    v.construir()
    enviados = []
    v._grafico_js = enviados.append
    v.ticker = "RICA"
    v.refrescar()
    v._llamadas, v._enviados = llamadas, enviados
    return v


def _media(*vals):
    return sum(vals) / len(vals)


# ============================================================================== selector y modo por defecto
def test_investingpro_es_el_metodo_por_defecto_en_la_app():
    src = (RAIZ / "app_ui.py").read_text(encoding="utf-8")
    assert re.search(r'^VJ_METODO_DEFECTO = "ip"', src, re.M)              # los tests del motor propio lo fijan a mano
    assert list(ui_mod.VJ_METODOS) == ["ip", "propio"] and ui_mod.VJ_METODOS["ip"].startswith("InvestingPro")


def test_vista_arranca_en_modo_investingpro(ip):
    assert ip.vj_sel_metodo.value == "ip" and ip.vj_metodo_efectivo == "ip"
    assert ip.vj_agg["metodo"] == ui_mod.METODO_IP
    assert ip.vj_agg["fair_value"] == pytest.approx(_media(95, 110, 120))   # media simple sin ps (outlier) ni epv
    assert ip.vj_kpi["fair"].text == f"${_media(95, 110, 120):,.2f}"
    assert ip.vj_pesos.text.startswith("Media simple de 3 modelos") and "1 excluido por precio" in ip.vj_pesos.text
    assert ip.vj_chip.text == "Metodología: InvestingPro (Finbox)" and "PÚBLICA" in ip.vj_chip_tip.text
    assert ip.vj_ip_box.visible is True and ip.vj_propio_box.visible is False
    assert ip.vj_aviso_metodo.visible is False and ip._llamadas[0]["activos"] is None
    assert f"${_media(95, 110, 120):,.2f}" in _anot_fair(ip)[0]                # la linea de Analisis sigue al modo IP


# ============================================================================== desplegable estilo InvestingPro
def test_casillas_con_nombres_orden_estado_y_valor(ip):
    assert list(ip.vj_ip_rows) == [i for i, *_ in MODS]
    fila = lambda i: ip.vj_ip_rows[i]  # noqa: E731
    assert fila("ip_pe")["chk"].text == "P/E Multiples" and fila("ip_pe")["chk"].value is True
    assert fila("ip_pe")["precio"].text == "$95.00" and fila("ip_pe")["estado"].text == "Incluido en la media"
    assert fila("ip_ps")["chk"].value is False and fila("ip_ps")["estado"].text == "Excluido: >2× el precio (regla de InvestingPro)"
    assert fila("ip_ps")["chk"].enabled is True                              # se puede volver a marcar
    assert fila("ip_epv")["chk"].value is False and fila("ip_epv")["estado"].text.startswith("Desactivado por defecto")
    assert fila("ip_ddm_stable")["chk"].enabled is False and fila("ip_ddm_stable")["estado"].text.startswith("No aplica:")


def test_casillas_recalculan_la_media_simple_y_reactivan_outliers(ip):
    ip.vj_ip_rows["ip_pe"]["chk"].value = False
    assert ip.vj_agg["fair_value"] == pytest.approx(_media(110, 120))
    assert "ip_pe" not in ip._llamadas[-1]["activos"] and "ip_ps" in ip._llamadas[-1]["activos"]   # el motor aparta el outlier
    ip.vj_ip_rows["ip_ps"]["chk"].value = True                               # reactivar el outlier
    assert ip._llamadas[-1]["reactivar"] == ["ip_ps"]
    assert ip.vj_agg["fair_value"] == pytest.approx(_media(110, 250, 120))
    assert ip.vj_ip_rows["ip_ps"]["estado"].text.startswith("Incluido en la media (reactivado por ti")
    ip.vj_ip_rows["ip_epv"]["chk"].value = True
    assert ip.vj_agg["fair_value"] == pytest.approx(_media(110, 250, 120, 80))
    _clic(ip.vj_ip_box.client, "vj-ip-restaurar")
    assert ip.vj_ip_activos is None and ip.vj_agg["fair_value"] == pytest.approx(_media(95, 110, 120))


def test_spread_y_n_modelos_usados(ip):
    assert ip.vj_kpi["piso"].text == "$95.00" and ip.vj_techo.text == "$120.00"
    assert "Mínimo – máximo de los 3 modelos usados" in ip.vj_kpi_sub["piso"].text
    assert ip.vj_pista_sub["modelos"].text == "3 modelos usados (media simple)"
    pista = next(p for p in ip.vj_pistas["pistas"] if p["id"] == "modelos")
    assert (pista["min"], pista["max"]) == (95.0, 120.0)


def test_cambio_de_metodo_sin_perder_estado_y_por_ticker(ip):
    ip.vj_ip_rows["ip_pe"]["chk"].value = False
    ip.vj_sel_metodo.value = "propio"
    assert ip.vj_metodo_efectivo == "propio" and ip.vj_agg["metodo"] == "familias_ponderadas"
    assert ip.vj_propio_box.visible is True and ip.vj_ip_box.visible is False
    assert ip.vj_pesos.text.startswith("Peso de cada familia") and "estrés duro" in ip.vj_kpi_sub["piso"].text
    ip.vj_sel_metodo.value = "ip"
    assert ip.vj_agg["fair_value"] == pytest.approx(_media(110, 120))       # la casilla IP se conserva
    ip.vj_sel_metodo.value = "propio"
    ip.ticker = "OTRA"
    ip.refrescar()
    assert ip.vj_sel_metodo.value == "ip" and ip.vj_metodo_efectivo == "ip"   # ticker nuevo: metodo por defecto
    ip.ticker = "RICA"
    ip.refrescar()
    assert ip.vj_sel_metodo.value == "propio" and ip.vj_metodo_efectivo == "propio"   # recordado por ticker


def test_sliders_en_modo_ip(ip):
    assert ip.vj_sl["g"].enabled is False and ip.vj_sl["wacc"].enabled is True
    assert "g no" in ip.vj_sl_nota.text
    ip.vj_sl["wacc"].value = 11.0
    assert ip._llamadas[-1]["params"].wacc == pytest.approx(0.11)


def test_fallback_si_el_modulo_ip_falla(cliente, df_sintetico, monkeypatch):
    llamadas = []
    _instalar(monkeypatch, _fabrica(llamadas, falla=True))
    monkeypatch.setattr(ui_mod, "CACHE", ui_mod.CacheLRU(None))
    ui_mod.CACHE["RICA"] = _res("RICA", df_sintetico)
    v = ui_mod.Vista()
    v.construir()
    v.ticker = "RICA"
    v.refrescar()
    assert v.vj_sel_metodo.value == "ip" and v.vj_metodo_efectivo == "propio" and v.vj_agg["fair_value"]
    assert v.vj_aviso_metodo.visible and "No se pudo calcular el modo InvestingPro" in v.vj_aviso_metodo.text
    assert "sin pares (simulado)" in v.vj_aviso_metodo.text and v.vj_propio_box.visible is True


def test_fallback_sin_modulo(cliente, df_sintetico, monkeypatch):
    monkeypatch.setattr(ui_mod, "VJ_METODO_DEFECTO", "ip")
    monkeypatch.setattr(ui_mod, "modulo_ip", lambda: None)
    monkeypatch.setattr(ui_mod, "error_modulo_ip", lambda: "módulo fair_value_ip no disponible")
    monkeypatch.setattr(ui_mod, "CACHE", ui_mod.CacheLRU(None))
    ui_mod.CACHE["RICA"] = _res("RICA", df_sintetico)
    v = ui_mod.Vista()
    v.construir()
    v.ticker = "RICA"
    v.refrescar()
    assert v.vj_metodo_efectivo == "propio" and "no disponible" in v.vj_aviso_metodo.text


def test_argumentos_y_estados_puros():
    esc = {"modelos": [{"id": "a", "precio_medio": 250.0, "aplicable": True}, {"id": "b", "precio_medio": 90.0, "aplicable": True}]}
    assert ui_mod.argumentos_ip(None, esc, 100.0) == (None, [])
    assert ui_mod.argumentos_ip({"a": False, "b": True}, esc, 100.0) == (["a", "b"], [])
    assert ui_mod.argumentos_ip({"a": True, "b": False}, esc, 100.0) == (["a"], ["a"])
    assert ui_mod.estado_modelo_ip({"id": "x", "precio_medio": 30.0, "aplicable": True}, False, 100.0)[1] == \
        "Excluido: <0,4× el precio (regla de InvestingPro)"
    assert ui_mod.estado_modelo_ip({"id": "x", "aplicable": False, "motivo": "m"}, False, 100.0) == ("no_aplica", "No aplica: m")


# ============================================================================== linea azul de valor justo historico
def test_linea_historica_escalonada_y_ultimo_punto():
    idx = pd.bdate_range("2024-01-01", "2024-03-29")
    datos = {"t": ui_mod._segundos(idx)}
    serie = {"fechas": ["2023-12-30", "2024-01-06", "2024-01-13", "2024-02-03", "2024-03-29"],
             "valor_justo": [50.0, 50.0, None, 60.0, 60.0]}
    ln = ui_mod.linea_vj_historica(serie, datos, metodo="ip")
    t = dict(zip([str(d.date()) for d in idx], datos["t"]))
    assert ln["t"] == [t["2024-01-01"], t["2024-02-05"], t["2024-03-29"]]     # cada punto rige desde la primera vela >= fecha
    assert ln["v"] == [50.0, 60.0, 60.0]                                       # solo escalones + el ultimo
    assert ln["ultimo"] == {"t": t["2024-03-29"], "v": 60.0, "etiqueta": "Fair Value $60.00"}
    assert ln["nota"] == ui_mod.NOTA_VJ_HIST and "no son point-in-time" in ln["nota"] and ln["metodo"] == "ip"
    assert ui_mod.linea_vj_historica(serie, datos, etiqueta_ultimo=False)["ultimo"]["etiqueta"] == ""
    assert ui_mod.linea_vj_historica(None, datos) is None and ui_mod.linea_vj_historica(serie, {"vacio": "x"}) is None
    assert ui_mod.linea_vj_historica({"fechas": ["2030-01-01"], "valor_justo": [5.0]}, datos) is None   # fuera de las velas


def test_payload_ligero_toggle_y_modo(ip):
    ov = ip.grafico_overlays["vj_hist"]
    assert ov and ov["metodo"] == "ip" and ov["v"][-1] == pytest.approx(108.33) and len(ov["v"]) >= 3
    assert ov["ultimo"]["etiqueta"] == ""                                     # la linea horizontal ya rotula el valor de hoy
    assert set(ov["t"]) <= set(ip.grafico_datos["t"])
    n = len(ip._enviados)
    ip.sw_vj_hist.value = False
    assert ip.grafico_overlays["vj_hist"] is None and len(ip._enviados) == n + 1 and '"datos"' not in ip._enviados[-1]
    ip.sw_vj_hist.value = True
    ip.sw_vj.value = False                                                     # el interruptor principal tambien la oculta
    assert ip.grafico_overlays["vj_hist"] is None
    ip.sw_vj.value = True
    assert ip.grafico_overlays["vj_hist"]["ultimo"]["etiqueta"] == ""
    ip.vj_sel_metodo.value = "propio"                                          # sigue al modo: serie propia
    assert ip.grafico_overlays["vj_hist"] is None or ip.grafico_overlays["vj_hist"]["metodo"] == "propio"


def test_js_linea_azul_escalonada_con_marcador_y_autoescala():
    js = (RAIZ / "static" / "charts" / "grafico_analisis.js").read_text(encoding="utf-8")
    bloque = js[js.index("st.fvh = st.chart.addSeries"):js.index("st.fvhClave = null;")]
    assert "LC.LineType.WithSteps" in bloque and "T.color_fv_hist" in bloque
    assert "autoscaleInfoProvider" not in bloque and "autoscale" not in bloque.lower().replace("autoscaleinfoprovider", "")
    assert "createSeriesMarkers" in js and "shape: 'circle'" in js and "o.vj_hist" in js and "fvhNota" in js
    assert not re.findall(r"#[0-9a-fA-F]{6}\b", js)
    assert ui_mod.tema_grafico()["color_fv_hist"] == ui_mod.COLOR_FV_HIST


def test_azul_con_contraste_sobre_el_fondo_del_grafico():
    from test_app_ui import contraste
    assert contraste(ui_mod.COLOR_FV_HIST, ui_mod.BG_PANEL) >= 4.5


# ============================================================================== textos
def test_textos_explican_investingpro_y_la_diferencia():
    guia = " ".join(ui_mod.texto_guia_tarjeta())
    for clave in ("metodología PÚBLICA", "MEDIA SIMPLE", "2×", "0,4×", "pares", "no coincidirá", "motor propio"):
        assert clave in guia, clave
    sec = ui_mod.texto_seccion(next(s for s in ui_mod.contenido_modelo() if s["id"] == "valor_justo"))
    assert "Método InvestingPro (Finbox) frente al motor propio" in sec and "media simple de los modelos" in sec
    assert "no publica" in sec and "reproducción de su método, no sus cifras" in sec
    assert "valor_justo_hist" in ui_mod.AYUDAS and "point-in-time" in ui_mod.AYUDAS["valor_justo_hist"]
