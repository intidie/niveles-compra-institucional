"""Perfil sectorial del motor en la pestana Valor Justo: chip de metodologia, casillas por defecto del perfil, override
manual, reaplicacion al cambiar de ticker, boton «Restaurar perfil», motivos diferenciados y textos. Sin red.

El perfil se SIMULA envolviendo ``fv.calcular_escenarios`` con el contrato acordado (``perfil`` + ``activo_por_defecto`` /
``motivo_perfil`` por fila; ``modelos_activos=None`` = los del perfil), asi las pruebas valen con o sin el enrutador real."""
import pytest

import app_ui as ui_mod
from src.levels import fair_value as fv
from test_fair_value import _clic, _entradas_ricas, _sin_red_ni_disco, cliente  # noqa: F401

APAGADOS = {"RICA": {"ddm": "dividendo simbólico en tecnología", "graham": "P/B alto: el valor contable no informa"},
            "BANCO": {"dcf_5y_fcf": "el FCF de un banco no es flujo libre", "ev_ebitda": "EBITDA sin sentido en bancos"}}
NOMBRES = {"RICA": "Tech / asset-light", "BANCO": "Bancos"}


def _perfil_simulado(monkeypatch, con_perfil=True):
    orig = fv.calcular_escenarios
    llamadas = []

    def falso(e, p=None, activos=None, mos=None, px=None):
        t = getattr(e, "ticker", None) or "RICA"
        apag = APAGADOS.get(t, {})
        llamadas.append(None if activos is None else list(activos))
        defecto = [i for i in fv.IDS_MODELOS if i not in apag]
        esc = orig(e, p, defecto if activos is None else activos, mos, px)
        esc.pop("perfil", None)
        for m in esc["modelos"]:
            m.pop("activo_por_defecto", None)
            m.pop("motivo_perfil", None)
        if con_perfil:
            esc["perfil"] = {"id": t.lower(), "nombre": NOMBRES.get(t, "General"), "descripcion": f"Perfil de {t}.",
                             "modelos_por_defecto": defecto,
                             "desactivados_por_defecto": [{"id": k, "motivo": v} for k, v in apag.items()],
                             "reglas_aplicadas": [f"regla {t} 1", f"regla {t} 2"]}
            for m in esc["modelos"]:
                m["activo_por_defecto"] = m["id"] not in apag
                m["motivo_perfil"] = apag.get(m["id"])
        return esc
    monkeypatch.setattr(fv, "calcular_escenarios", falso)
    return llamadas


def _res(t, df, precio=100.0):
    e = _entradas_ricas()
    e.ticker = t
    return {"ticker": t, "precio_actual": precio, "df": df, "zonas": [], "errores": [], "entradas_valoracion": e.to_dict()}


@pytest.fixture
def vp(cliente, df_sintetico, monkeypatch):
    """Vista con dos tickers en CACHE (RICA: perfil tech; BANCO: perfil bancos) y el perfil simulado."""
    llamadas = _perfil_simulado(monkeypatch)
    monkeypatch.setattr(ui_mod, "CACHE", ui_mod.CacheLRU(None))
    ui_mod.CACHE["RICA"] = _res("RICA", df_sintetico)
    ui_mod.CACHE["BANCO"] = _res("BANCO", df_sintetico, 50.0)
    v = ui_mod.Vista()
    v.construir()
    llamadas.clear()                       # la pestana Modelo calcula un ejemplo propio al construirse
    v.ticker = "RICA"
    v.refrescar()
    v._llamadas = llamadas
    return v


def _estado(v, i):
    return v.vj_rows[i]["estado"].props.get("data-estado"), v.vj_rows[i]["estado"].text


# ============================================================================== helpers puros
def test_perfil_de_normaliza_lista_o_dict_y_sin_perfil_es_none():
    base = {"id": "x", "nombre": "X", "descripcion": "d", "modelos_por_defecto": ["pe"], "reglas_aplicadas": "una regla"}
    a = ui_mod.perfil_de({"perfil": {**base, "desactivados_por_defecto": [{"id": "ddm", "motivo": "m1"}, ("graham", "m2"), "lynch"]}})
    assert a["desactivados_por_defecto"] == {"ddm": "m1", "graham": "m2", "lynch": ""} and a["reglas_aplicadas"] == ["una regla"]
    b = ui_mod.perfil_de({"perfil": {**base, "desactivados_por_defecto": {"ddm": "m1"}}})
    assert b["desactivados_por_defecto"] == {"ddm": "m1"}
    assert ui_mod.perfil_de({}) is None and ui_mod.perfil_de(None) is None and ui_mod.perfil_de({"perfil": {}}) is None


def test_activos_por_defecto_y_motivos_con_y_sin_perfil():
    ids = list(fv.IDS_MODELOS)
    assert ui_mod.activos_por_defecto(None) == {i: True for i in ids}                  # motor sin perfil: todos
    fila = {"modelos": [{"id": ids[0], "activo_por_defecto": False, "motivo_perfil": "no encaja"}]}
    d = ui_mod.activos_por_defecto(fila)
    assert d[ids[0]] is False and all(d[i] for i in ids[1:])
    assert ui_mod.motivos_perfil(fila) == {ids[0]: "no encaja"}
    solo_perfil = {"perfil": {"nombre": "P", "modelos_por_defecto": ids[:3], "desactivados_por_defecto": {ids[3]: "m"}}}
    d = ui_mod.activos_por_defecto(solo_perfil)
    assert [i for i, v in d.items() if v] == ids[:3] and ui_mod.motivos_perfil(solo_perfil) == {ids[3]: "m"}


def test_estado_modelo_distingue_perfil_usuario_y_no_aplica():
    agg = {"modelos_outlier": []}
    m = {"id": "ddm", "aplicable": True}
    assert ui_mod.estado_modelo(m, agg, False, "dividendo simbólico") == ("desactivado_perfil",
                                                                         "Desactivado por perfil: dividendo simbólico")
    assert ui_mod.estado_modelo(m, agg, False) == ("desactivado", "Desactivado por usuario")
    assert ui_mod.estado_modelo({"id": "ddm", "aplicable": False, "motivo": "sin dividendo"}, agg, False, "x")[0] == "no_aplica"
    assert ui_mod.estado_modelo(m, agg, False, "")[1] == "Desactivado por perfil: no encaja con el sector"
    assert "desactivado_perfil" in ui_mod.ESTADOS_MODELO


def test_texto_del_chip_con_descripcion_y_reglas():
    esc = {"perfil": {"nombre": "Bancos", "descripcion": "Valora por patrimonio.", "reglas_aplicadas": ["sin DCF de FCF"],
                      "desactivados_por_defecto": {"dcf_5y_fcf": "m"}}}
    chip, tip = ui_mod.texto_chip_metodologia(esc)
    assert chip == "Metodología: Bancos" and "Valora por patrimonio." in tip and "Reglas aplicadas: sin DCF de FCF." in tip
    assert "desactivados por defecto: 1" in tip
    assert ui_mod.texto_chip_metodologia({}) == ("", "")


# ============================================================================== Vista: perfil por defecto, override, cambio de ticker
def test_perfil_por_defecto_al_cargar_el_ticker(vp):
    assert vp._llamadas[0] is None                                       # primera vez: modelos_activos=None (el perfil)
    assert vp.vj_activos["ddm"] is False and vp.vj_activos["graham"] is False and vp.vj_activos["pe"] is True
    assert _estado(vp, "ddm") == ("desactivado_perfil", "Desactivado por perfil: dividendo simbólico en tecnología")
    assert vp.vj_rows["ddm"]["chk"].value is False and vp.vj_rows["ddm"]["chk"].enabled is True   # se puede activar
    assert "ddm" in vp.vj_agg["modelos_desactivados"] and "ddm" not in vp.vj_agg["modelos_usados"]
    assert vp.vj_chip.visible is True and vp.vj_chip.text == "Metodología: Tech / asset-light"
    assert "Perfil de RICA." in vp.vj_chip_tip.text and "regla RICA 1" in vp.vj_chip_tip.text
    assert vp._vj_sigue_perfil() is True


def test_override_manual_prevalece_en_el_ticker(vp):
    antes = vp.vj_agg["fair_value"]
    vp.vj_rows["graham"]["chk"].value = True                             # activar un modelo que el perfil apaga
    assert vp.vj_activos["graham"] is True and vp._vj_sigue_perfil() is False
    clave, texto = _estado(vp, "graham")
    assert clave == "activo" and "activado por ti" in texto and "P/B alto" in texto
    assert "graham" in vp.vj_agg["modelos_usados"] and vp.vj_agg["fair_value"] != antes
    assert vp._llamadas[-1] is not None and "graham" in vp._llamadas[-1]  # ahora el motor recibe la lista del usuario
    vp.vj_rows["pe"]["chk"].value = False                                # apagar uno que el perfil activa
    assert _estado(vp, "pe") == ("desactivado", "Desactivado por usuario")
    assert _estado(vp, "ddm")[0] == "desactivado_perfil"                 # el resto sigue como lo dejo el perfil
    vp.vj_sl["wacc"].value = 11.0                                        # otro control: el override se mantiene
    assert vp.vj_activos["graham"] is True and vp.vj_activos["pe"] is False


def test_cambiar_de_ticker_reaplica_el_perfil_del_nuevo(vp):
    vp.vj_rows["graham"]["chk"].value = True
    vp.ticker = "BANCO"
    vp.refrescar()
    assert vp.vj_activos["dcf_5y_fcf"] is False and vp.vj_activos["ev_ebitda"] is False
    assert vp.vj_activos["graham"] is True and vp.vj_activos["ddm"] is True   # el perfil de bancos no los apaga
    assert vp.vj_chip.text == "Metodología: Bancos" and _estado(vp, "dcf_5y_fcf")[0] == "desactivado_perfil"
    vp.ticker = "RICA"
    vp.refrescar()                                                       # al volver: perfil de RICA, sin el override
    assert vp.vj_activos["graham"] is False and vp._vj_sigue_perfil() is True


def test_boton_restaurar_perfil(cliente, vp):
    vp._vj_seleccionar(ui_mod.ids_por_familia("DCF"))
    assert vp._vj_sigue_perfil() is False and vp.vj_activos["pe"] is False
    _clic(cliente, "vj-perfil")
    assert vp._vj_sigue_perfil() is True and vp.vj_activos["pe"] is True and vp.vj_activos["ddm"] is False
    assert vp._llamadas[-1] is None


def test_sin_perfil_la_ui_funciona_como_antes(cliente, df_sintetico, monkeypatch):
    _perfil_simulado(monkeypatch, con_perfil=False)
    monkeypatch.setattr(ui_mod, "CACHE", ui_mod.CacheLRU(None))
    ui_mod.CACHE["RICA"] = _res("RICA", df_sintetico)
    v = ui_mod.Vista()
    v.construir()
    v.ticker = "RICA"
    v.refrescar()
    assert all(v.vj_activos.values()) and v.vj_chip.visible is False and v.vj_chip.text == ""
    assert not [i for i in fv.IDS_MODELOS if _estado(v, i)[0] == "desactivado_perfil"]
    v.vj_rows["ddm"]["chk"].value = False
    assert _estado(v, "ddm") == ("desactivado", "Desactivado por usuario")


def test_nota_y_boton_del_detalle_de_modelos(cliente, vp):
    textos = [getattr(e, "text", "") for e in cliente.elements.values()]
    nota = next(t for t in textos if "Restaurar perfil" in t and "Solo DCF" in t)
    assert "ya no se mantienen al cambiar de ticker" in nota and "«Todos»" in nota
    assert any(e.props.get("data-accion") == "vj-perfil" for e in cliente.elements.values())


# ============================================================================== textos
def test_explicacion_cubre_todos_los_modelos_del_motor_y_los_nuevos():
    ex = {m["id"]: m["linea"] for m in ui_mod.explicacion_modelos()["modelos"]}
    assert set(ex) == set(fv.IDS_MODELOS) and all(ex.values())
    expl = ui_mod._expl_modelos()
    for i in ("dcf_5y_ebitda_exit", "dcf_10y_ebitda_exit", "dcf_10y_revenue_exit", "ev_fcf", "exceso_retorno", "p_ffo", "p_s"):
        assert expl[i]
        if i in fv.IDS_MODELOS:
            assert ex[i] == expl[i]
    assert "múltiplo de salida" in expl["dcf_10y_ebitda_exit"] and "ROE" in expl["exceso_retorno"] and "FFO" in expl["p_ffo"]


def test_textos_de_wacc_filtro_y_perfiles_leen_el_motor(monkeypatch):
    w = ui_mod.texto_wacc()
    assert ui_mod._pct(fv.ERP_DEFECTO, 2) in w and ui_mod._pct(fv.WACC_MIN, 1) in w and ui_mod._pct(fv.WACC_MAX, 1) in w
    monkeypatch.setattr(fv, "DESVIO_MEDIANA_MAX", 0.8, raising=False)
    assert "±80 %" in ui_mod.texto_filtro_mediana()
    monkeypatch.setattr(fv, "DESVIO_MEDIANA_MAX", 80.0, raising=False)
    assert "±80 %" in ui_mod.texto_filtro_mediana()
    monkeypatch.setattr(fv, "DESVIO_MEDIANA_MAX", 0.65, raising=False)
    assert "±65 %" in ui_mod.texto_filtro_mediana()
    monkeypatch.setattr(fv, "DESVIO_MEDIANA_MAX", 0.8, raising=False)
    monkeypatch.setattr(fv, "PERFILES", {**getattr(fv, "PERFILES", {}), "financiero": "Financiero",
                                         "otro": {"nombre": "Otro", "descripcion": "desc"}}, raising=False)
    lineas = ui_mod.texto_perfiles()
    assert "perfil sectorial" in lineas[0] and any(l.startswith("**Financiero**: bancos") for l in lineas)
    assert "**Otro**: desc" in lineas and lineas[-1].startswith("Reglas para todos los perfiles")
    sec = ui_mod.texto_seccion(next(s for s in ui_mod.contenido_modelo() if s["id"] == "valor_justo"))
    assert "Modelos por sector (perfil)" in sec and "Restaurar perfil" in sec and "±80 %" in sec
    guia = " ".join(ui_mod.texto_guia_tarjeta())
    assert "Metodología" in guia and "Restaurar perfil" in guia
