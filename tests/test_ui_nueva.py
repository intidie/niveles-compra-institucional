"""Interfaz v2.2: lista lateral, plan de compra, estado vacio, vista previa, atajos, proceso de calculo y una sola instancia."""
import asyncio
import datetime as dt
import http.server
import json
import socket
import threading
import types

import pytest

import app_ui as ui_mod
from src.reporting import userdata


@pytest.fixture
def cliente():
    from nicegui.client import Client
    from nicegui.page import page
    with Client(page("/")) as c:
        yield c


@pytest.fixture(autouse=True)
def limpio(monkeypatch):
    monkeypatch.setattr(ui_mod, "CACHE", ui_mod.CacheLRU(None))
    monkeypatch.setattr(ui_mod.hist, "_ALMACENES", {})


def _res(t="AAA", precio=100.0, **kw):
    z = lambda n, lo, hi, fams: {"nivel": n, "r_inf": lo, "r_sup": hi, "p_centro": (lo + hi) / 2, "dist_pct": 0.0,  # noqa: E731
                                 "n_familias": len(fams), "n_anclas": len(fams), "familias": fams, "tipos": ["POC"], "fuente": "x"}
    r = {"ticker": t, "precio_actual": precio, "df": None, "errores": [], "avisos": [], "form4": None, "r13f": None,
         "zonas": [z(1, 80.0, 84.0, ["volumen", "avwap"]), z(2, 90.0, 95.0, ["swing"])], "confluencia_score": 50.0,
         "confiabilidad": {"indice": 40.0, "cobertura": 1.0}, "backtest_resumen": {"fill_rate": 0.4, "bounce": 0.55},
         "anios_backtest": 8}
    return {**r, **kw}


def _vista(tickers=("AAA", "BBB")):
    userdata.guardar(list(tickers))
    v = ui_mod.Vista()
    v.construir()
    return v


def _correr(cliente, coro_fn):
    async def _c():
        with cliente:
            await coro_fn()
            for _ in range(100):
                if not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]:
                    break
                await asyncio.sleep(0.03)
    asyncio.run(_c())


# ------------------------------------------------------------------ datos puros
def test_fila_lateral_usa_el_nivel_mas_cercano_bajo_el_precio():
    r = {"precio": 100.0, "calculado_en": dt.datetime(2026, 12, 1, 10, 0).astimezone().isoformat(), "regimen": {"etapa": 2},
         "zonas": [{"nivel": 1, "r_inf": 70, "r_sup": 75}, {"nivel": 2, "r_inf": 95, "r_sup": 98}, {"nivel": 3, "r_inf": 101, "r_sup": 103}],
         "upside_ip_pct": 12.0, "upside_propio_pct": -3.0}
    f = ui_mod.fila_lateral("AAA", r)
    assert f["dist"] == pytest.approx(-2.0) and f["cerca"] and f["etapa"] == 2 and f["calculado"]
    assert f["upside"] == (12.0 if ui_mod.VJ_METODO_DEFECTO == "ip" else -3.0)
    lejos = ui_mod.fila_lateral("BBB", {**r, "zonas": r["zonas"][:1]})
    nada = ui_mod.fila_lateral("CCC", None)
    assert not lejos["cerca"] and not nada["calculado"] and nada["dist"] is None
    assert [x["ticker"] for x in ui_mod.ordenar_por_cercania([nada, lejos, f])] == ["AAA", "BBB", "CCC"]


def test_plan_ordena_del_nivel_mas_cercano_al_mas_lejano():
    plan = ui_mod.tarjetas_plan(_res()["zonas"], 100.0)
    assert [p["id"] for p in plan] == [2, 1] and plan[0]["dist"] == pytest.approx(-5.0)
    assert plan[1]["familias"] == ["Volumen", "AVWAP"]


def test_frase_backtest_solo_con_datos():
    assert ui_mod.frase_backtest(None) == "" and ui_mod.frase_backtest(_res(backtest_resumen={})) == ""
    t = ui_mod.frase_backtest(_res())
    assert "8 años" in t and "40 %" in t and "55 %" in t


def test_nota_breve_dice_que_no_es_una_senal():
    n = ui_mod.nota_validacion_regimen()
    assert "no señal" in n["breve"] or "no una señal" in n["breve"]
    if "MENOS" in n["h4b"]:
        assert "rindió menos que comprar al cierre" in n["breve"]     # el resultado desfavorable se ve sin abrir nada


# ------------------------------------------------------------------ vista
def test_estado_vacio_y_resultado(cliente):
    v = _vista()
    assert v.caja_vacia.visible and not v.caja_res.visible and "AAA" in v.btn_vacio.text
    ui_mod.CACHE["AAA"] = _res()
    v.refrescar()
    assert v.caja_res.visible and not v.caja_vacia.visible
    assert v.heroe["compra"].text == "$90.00 – $95.00" and "−5,0 %" in v.heroe_sub["compra"].text
    assert v.tarj["precio"].text == "$100.00" and v.lbl_ticker.text == "AAA"
    v.sel_ticker.value = None
    assert "Busca una acción" in v.vacio_titulo.text and not v.btn_vacio.visible


def test_elegir_nivel_en_el_plan_resalta_grafico_y_tabla(cliente):
    ui_mod.CACHE["AAA"] = _res()
    v = _vista()
    v.elegir_nivel(2)
    assert v.nivel_sel == 2 and [f["id"] for f in v.tabla.selected] == [2]
    v.elegir_nivel(2)
    assert v.nivel_sel is None and v.tabla.selected == []


def test_lista_lateral_abre_el_ticker(cliente):
    ui_mod.CACHE["BBB"] = _res("BBB", 200.0)
    v = _vista()
    v.tabs.set_value("watchlist")
    v.abrir_ticker("BBB")
    assert v.ticker == "BBB" and v._pestana() == "analisis" and v.tarj["precio"].text == "$200.00"


def test_la_guia_del_modelo_se_construye_al_abrirla(cliente):
    v = _vista()
    assert not v.cont_modelo.default_slot.children
    v.tabs.set_value("modelo")
    n = len(v.cont_modelo.default_slot.children)
    v.tabs.set_value("analisis")
    v.tabs.set_value("modelo")
    assert n > 0 and len(v.cont_modelo.default_slot.children) == n


def test_ranking_columnas_esenciales_y_todas(cliente):
    v = _vista()
    assert not set(ui_mod.COLUMNAS_AVANZADAS_WL) & set(v.tabla_wl.props["visible-columns"])
    v.sw_cols_wl.value = True
    assert set(ui_mod.COLUMNAS_AVANZADAS_WL) <= set(v.tabla_wl.props["visible-columns"])


def test_ticker_sin_calculo_muestra_primero_la_vista_previa(cliente, monkeypatch):
    llamadas, vistas = [], []

    async def falso(t, cap, backtest=True, sec=True, valor_justo=True):
        llamadas.append((t, backtest, sec))
        vistas.append(v.caja_res.visible)
        return _res(t)
    async def previa(t, cap):
        return await falso(t, cap, False, False)
    monkeypatch.setattr(ui_mod, "calcular_ticker", falso)
    monkeypatch.setattr(ui_mod, "calcular_niveles", previa)
    v = _vista()
    _correr(cliente, v.recalcular)
    assert llamadas == [("AAA", False, False), ("AAA", True, True)]
    assert vistas == [False, True]                                  # con la previa ya se ven los niveles
    assert ui_mod.CACHE["AAA"]["parametros_calculo"] == ui_mod.parametros_ui(True, True) and v.lbl_estado.text == ""
    llamadas.clear()
    _correr(cliente, v.recalcular)
    assert llamadas == [("AAA", True, True)]                        # ya habia resultado: sin previa


def test_elegir_un_ticker_nuevo_lo_analiza_una_sola_vez(cliente, monkeypatch):
    llamadas = []

    async def falla(t, cap, backtest=True, sec=True, valor_justo=True):
        llamadas.append(t)
        return {"ticker": t, "precio_actual": None, "errores": ["sin datos"], "zonas": []}
    monkeypatch.setattr(ui_mod, "calcular_ticker", falla)
    monkeypatch.setattr(ui_mod, "calcular_niveles", falla)
    v = _vista()

    async def elegir():
        v.sel_ticker.set_options(["AAA", "BBB", "ZZZ"])
        v.sel_ticker.value = "ZZZ"
        await asyncio.sleep(0.2)
        n = len(llamadas)
        v.sel_ticker.value = "BBB"
        v.sel_ticker.value = "ZZZ"
        await asyncio.sleep(0.2)
        assert n == 1 and llamadas == ["ZZZ"]       # sin precios: ni analisis completo, ni reintentos, ni el ya descartado
    _correr(cliente, elegir)


def test_accion_elegida_durante_un_calculo_espera_su_turno(cliente, monkeypatch):
    llamadas, textos = [], []

    async def lento(t, cap, backtest=True, sec=True, valor_justo=True):
        llamadas.append((t, sec))
        if t == "AAA" and sec:
            v.sel_ticker.value = "BBB"              # el usuario cambia de accion a mitad del calculo
            textos.append(v.vacio_titulo.text)
        await asyncio.sleep(0.01)
        return _res(t)
    monkeypatch.setattr(ui_mod, "calcular_ticker", lento)
    monkeypatch.setattr(ui_mod, "calcular_niveles", lambda t, cap: lento(t, cap, False, False))
    v = _vista()
    _correr(cliente, v.recalcular)
    assert textos == ["BBB espera su turno"]
    assert llamadas == [("AAA", False), ("AAA", True), ("BBB", False), ("BBB", True)]
    assert set(ui_mod.CACHE) == {"AAA", "BBB"} and v.ticker == "BBB" and v.caja_res.visible


def test_atajos(cliente):
    v = _vista()
    tecla = lambda k, **m: types.SimpleNamespace(action=types.SimpleNamespace(keydown=True, repeat=False), key=k,  # noqa: E731
                                                 modifiers=types.SimpleNamespace(**{"ctrl": False, "alt": False, "meta": False, **m}))
    v._tecla(tecla("3"))
    assert v._pestana() == "watchlist"
    v._tecla(tecla("1", ctrl=True))
    assert v._pestana() == "watchlist"
    assert len(ui_mod.PESTANAS) == 5


# ------------------------------------------------------------------ proceso de calculo y una sola instancia
def test_proceso_de_calculo_se_cierra_solo_cuando_nadie_lo_usa(monkeypatch):
    from nicegui import run
    cerrados = []
    pool = types.SimpleNamespace(_processes={1: object()}, shutdown=lambda wait: cerrados.append(wait))
    monkeypatch.setattr(run, "process_pool", pool)
    monkeypatch.setattr(run, "_create_process_pool", lambda: types.SimpleNamespace(_processes={}))

    async def en_linea(fn, *a, **k):
        assert not pc.cerrar_si_inactivo()                          # nunca con un calculo en curso
        return fn(*a, **k)
    monkeypatch.setattr(run, "cpu_bound", en_linea)
    pc = ui_mod.ProcesoCalculo(espera_s=0.05)

    async def _c():
        assert await pc.ejecutar(lambda x: x + 1, 1) == 2
        assert not cerrados
        await asyncio.sleep(0.15)
    asyncio.run(_c())
    assert cerrados == [False] and run.process_pool is not pool
    assert not pc.cerrar_si_inactivo()                              # pool vacio: nada que cerrar


def test_puerto_ocupado_no_impide_abrir_la_app():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        ocupado = s.getsockname()[1]
        libre = ui_mod.puerto_disponible(ocupado)
        assert libre != ocupado and not ui_mod.otra_instancia(ocupado, timeout=0.3)
    assert ui_mod.puerto_disponible(libre) == libre


@pytest.mark.parametrize("nombre, esperado", [(ui_mod.NOMBRE_INSTANCIA, True), ("otra", False)])
def test_segunda_apertura_reconoce_a_la_primera(nombre, esperado):
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            c = json.dumps({"app": nombre}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(c)))
            self.end_headers()
            self.wfile.write(c)

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    try:
        assert ui_mod.otra_instancia(srv.server_port) is esperado
    finally:
        srv.server_close()


def test_anios_medidos_refleja_la_historia_disponible():
    m = ui_mod.nucleo
    assert m.anios_medidos(2513, 8) == 8 and m.anios_medidos(504 + 252 * 3, 8) == 3 and m.anios_medidos(300, 8) == 8


def test_buscar_un_ticker_no_lo_mete_en_la_lista_del_usuario(cliente):
    v = _vista()
    v.sel_ticker.options.append("KO")            # lo que hace "add-unique" al escribir un simbolo nuevo
    v.sel_ticker.value = "KO"
    assert v.watchlist == ["AAA", "BBB"] and v.btn_wl.text == "Guardar en tu lista"


def test_solidez_provisional_en_la_vista_previa(cliente):
    ui_mod.CACHE["AAA"] = _res(confiabilidad={"indice": 60.0, "cobertura": 0.13})
    v = _vista()
    assert "provisional" in v.senal_nota.text
    ui_mod.CACHE["AAA"] = _res()
    v.refrescar()
    assert v.senal_nota.text == ""


def test_solo_niveles_da_las_mismas_zonas_sin_consultar_nada_mas(monkeypatch, df_sintetico):
    m = ui_mod.nucleo
    from src.data import market_data as md
    prohibido = lambda *a, **k: pytest.fail("la vista previa solo necesita precios")  # noqa: E731
    monkeypatch.setattr(md, "descargar_historial", lambda t, p: (object(), df_sintetico))
    for n in ("_info_mercado", "_lanzar_valoracion", "_lanzar_consultas_sec"):
        monkeypatch.setattr(m, n, prohibido)
    monkeypatch.setattr(md, "verificar_proximidad_earnings", prohibido)
    r = m.analizar_ticker("AAA", 1000, verbose=False, solo_niveles=True)
    from src.validation.backtest_ranges import calcular_zonas_pit
    esperadas = {(c["lo"], c["hi"]) for c in calcular_zonas_pit(df_sintetico)["clusters"]}
    assert r["zonas"] and {(z["r_inf"], z["r_sup"]) for z in r["zonas"]} <= esperadas
    assert r["errores"] == [] and r["precio_actual"] == float(df_sintetico["Close"].iloc[-1]) and r["regimen"]
