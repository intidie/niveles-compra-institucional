"""Persistencia de resultados, frescura, historial por ticker (PNG + resumen JSON), purga y UI. Sin red: datos
sinteticos y ``NIVELES_DATA_DIR`` temporal (conftest)."""
from __future__ import annotations

import datetime as dt
import gzip
import json
import os

import numpy as np
import pandas as pd
import pytest

from src.reporting import cache_resultados as cr
from src.reporting import historial as hi

UTC = dt.timezone.utc
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PARAMS_COMPLETO = cr.parametros_analisis("10y", 5, True, True, True)
PARAMS_RAPIDO = cr.parametros_analisis("10y", 5, False, False, True)


# ---- datos sinteticos --------------------------------------------------------------------------------------------
def _df(n=900, tz="America/New_York", semilla=0):
    rng = np.random.default_rng(semilla)
    idx = pd.bdate_range("2022-01-03", periods=n, tz=tz)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.015, n)))
    return pd.DataFrame({"Open": c * 0.998, "High": c * 1.01, "Low": c * 0.99, "Close": c,
                         "Volume": rng.integers(1_000_000, 5_000_000, n).astype("int64"),
                         "Dividends": np.zeros(n), "Stock Splits": np.zeros(n)}, index=idx)


def _res(ticker="AAPL", semilla=0, precio=None):
    df = _df(semilla=semilla)
    px = float(df["Close"].iloc[-1]) if precio is None else precio
    form4 = pd.DataFrame({"fecha": pd.to_datetime(["2024-03-01", "2024-06-03"]), "precio": [101.5, np.nan],
                          "acciones": np.array([100, 250], dtype="int64"), "insider": ["A", "B"],
                          "Code": ["P", "P"]})
    r13 = pd.DataFrame({"gestor": ["X"], "periodo": [pd.Timestamp("2024-03-31")], "acciones": [1.5e6],
                        "pasivo": [False]})
    return {"ticker": ticker, "fecha": "2026-12-04", "capital": 1000.0, "precio_actual": px, "df": df,
            "form4": form4, "r13f": r13,
            "zonas": [{"nivel": i, "r_inf": px * (1 - 0.06 * i), "r_sup": px * (1 - 0.06 * i + 0.03),
                       "p_centro": px, "dist_pct": -6.0 * i, "n_familias": np.int64(3), "n_anclas": 4,
                       "familias": ["volumen", "avwap"], "tipos": ("POC", "AVWAP"), "fuente": "POC+AVWAP",
                       "entrada_permitida": {"weinstein": True}} for i in range(1, 5)],
            "errores": [], "avisos": ["muestra pequena"], "regimen": {"etapa": 2, "rs_mansfield": np.float64(1.25),
                                                                    "fecha_semana": "2026-11-28"},
            "regimen_semanal": [{"fecha": "2026-11-28", "etapa": 2, "sma30w": 95.0, "rs_mansfield": None}],
            "confluencia_score": 71.5, "confiabilidad": {"indice": 55.0, "cobertura": 0.8, "componentes": {"x": np.nan}},
            "backtest_resumen": {"n_ordenes": 30, "n_fills": 12, "fill_rate": np.float64(0.4), "bounce": np.nan},
            "earnings": {"alerta_activa": False, "proxima": dt.date(2027, 1, 28)},
            "entradas_valoracion": {"ticker": ticker, "precio": px, "eps_ttm": 6.1},
            "valoracion": {"pe": {"precio": 90.0}}, "n_valoracion_en_zona": 1}


ESC_P = {"medio": {"fair_value": 130.0, "incertidumbre": "Media"}, "pesimista": {"fair_value": 100.0}}
ESC_IP = {"medio": {"fair_value": 120.0, "incertidumbre": "Baja"}, "modelos": []}


@pytest.fixture
def almacen(tmp_path):
    return hi.Almacen(str(tmp_path / "datos"))


def _hora(d=5, h=14, m=30, s=0):
    return dt.datetime(2026, 12, d, h, m, s, tzinfo=UTC)


# ---- serializacion exacta ----------------------------------------------------------------------------------------
def test_json_etiquetado_ida_y_vuelta_exacta():
    r = _res()
    r.pop("df")
    back = cr.de_json(cr.a_json(r))
    pd.testing.assert_frame_equal(back["form4"], r["form4"])
    pd.testing.assert_frame_equal(back["r13f"], r["r13f"])
    assert back["zonas"][0]["tipos"] == ("POC", "AVWAP")
    assert back["earnings"]["proxima"] == dt.date(2027, 1, 28)
    assert np.isnan(back["backtest_resumen"]["bounce"]) and back["backtest_resumen"]["fill_rate"] == 0.4
    assert back["regimen"]["rs_mansfield"] == 1.25
    assert back["zonas"][2]["r_sup"] == r["zonas"][2]["r_sup"]          # float bit a bit


def test_json_etiquetado_timestamp_tz_y_claves_no_texto():
    x = {"t": pd.Timestamp("2026-12-04 16:00", tz="America/New_York"), 1: "uno", "s": {1, 2}, "nat": pd.NaT}
    back = cr.de_json(cr.a_json(x))
    assert back["t"] == x["t"] and str(back["t"].tz) == "America/New_York"
    assert back[1] == "uno" and back["s"] == {1, 2} and back["nat"] is pd.NaT


def test_precios_npz_bit_a_bit_y_sin_pickle():
    df = _df()
    back = cr.npz_a_df(cr.df_a_npz(df))
    pd.testing.assert_frame_equal(back, df, check_freq=False)
    assert cr.huella_df(back) == cr.huella_df(df)


def test_precios_npz_rechaza_columnas_no_numericas():
    df = _df().assign(texto="x")
    with pytest.raises(ValueError):
        cr.df_a_npz(df)


def test_escritura_atomica_no_deja_temporales(tmp_path):
    ruta = tmp_path / "a" / "x.bin"
    cr.escribir_atomico(str(ruta), b"hola")
    cr.escribir_atomico(str(ruta), b"adios")
    assert ruta.read_bytes() == b"adios"
    assert [p.name for p in ruta.parent.iterdir()] == ["x.bin"]


# ---- frescura y reglas de recalculo --------------------------------------------------------------------------------
def _meta(calc, params=PARAMS_COMPLETO, version=None):
    return {"esquema": cr.ESQUEMA_RESULTADOS, "calculado_en": calc.isoformat(), "version": version or cr.version_codigo(),
            "parametros": params}


def test_ultimo_cierre_dias_habiles():
    # sabado 2026-12-05 -> viernes 2026-12-04 16:30 NY (21:30 UTC)
    assert cr.ultimo_cierre(_hora(5, 12)) == dt.datetime(2026, 12, 4, 21, 30, tzinfo=UTC)
    # lunes 2026-12-07 10:00 NY (15:00 UTC): sigue siendo el viernes
    assert cr.ultimo_cierre(dt.datetime(2026, 12, 7, 15, 0, tzinfo=UTC)) == dt.datetime(2026, 12, 4, 21, 30, tzinfo=UTC)
    # lunes 2026-12-07 17:00 NY (22:00 UTC): el cierre del lunes
    assert cr.ultimo_cierre(dt.datetime(2026, 12, 7, 22, 0, tzinfo=UTC)) == dt.datetime(2026, 12, 7, 21, 30, tzinfo=UTC)


def test_frescura_regla_cierre():
    p = cr.Politica()
    sab = _hora(5, 12)
    assert cr.evaluar_frescura(_meta(sab), PARAMS_COMPLETO, p, ahora=_hora(6, 20))[0]        # domingo: sin cierre nuevo
    lunes_tarde = dt.datetime(2026, 12, 7, 22, 0, tzinfo=UTC)
    fresco, motivo = cr.evaluar_frescura(_meta(sab), PARAMS_COMPLETO, p, ahora=lunes_tarde)
    assert not fresco and "cierre" in motivo
    # calculado en plena sesion del lunes: caduca al cierre de ese dia
    sesion = dt.datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
    assert cr.evaluar_frescura(_meta(sesion), PARAMS_COMPLETO, p, ahora=sesion + dt.timedelta(hours=2))[0]
    assert not cr.evaluar_frescura(_meta(sesion), PARAMS_COMPLETO, p, ahora=lunes_tarde)[0]


def test_frescura_reglas_configurables():
    calc = _hora(5, 10)
    assert cr.evaluar_frescura(_meta(calc), None, cr.Politica(frescura="horas", horas_max=2), ahora=_hora(5, 11))[0]
    assert not cr.evaluar_frescura(_meta(calc), None, cr.Politica(frescura="horas", horas_max=2), ahora=_hora(5, 13))[0]
    assert cr.evaluar_frescura(_meta(calc), None, cr.Politica(frescura="manual"), ahora=_hora(25, 10))[0]
    assert not cr.evaluar_frescura(_meta(calc), None, cr.Politica(frescura="dia"), ahora=calc + dt.timedelta(days=2))[0]


def test_frescura_parametros_y_tipo():
    calc, ahora = _hora(5, 10), _hora(5, 11)
    # un completo sirve para un rapido; un rapido no sirve para un completo
    assert cr.evaluar_frescura(_meta(calc, PARAMS_COMPLETO), PARAMS_RAPIDO, ahora=ahora)[0]
    fresco, motivo = cr.evaluar_frescura(_meta(calc, PARAMS_RAPIDO), PARAMS_COMPLETO, ahora=ahora)
    assert not fresco and "backtest" in motivo
    otro = cr.parametros_analisis("3y", 5, True, True, True)
    assert not cr.evaluar_frescura(_meta(calc), otro, ahora=ahora)[0]
    assert not cr.evaluar_frescura(_meta(calc), cr.parametros_analisis("10y", 3, True, True), ahora=ahora)[0]


def test_invalidacion_por_version():
    calc, ahora = _hora(5, 10), _hora(5, 11)
    fresco, motivo = cr.evaluar_frescura(_meta(calc, version="0.0.1+viejo"), PARAMS_COMPLETO, ahora=ahora)
    assert not fresco and "versión" in motivo
    assert cr.evaluar_frescura(_meta(calc), PARAMS_COMPLETO, ahora=ahora)[0]
    assert cr.version_codigo().startswith(__import__("src.__version__", fromlist=["x"]).__version__ + "+")


def test_politica_desde_json_y_entorno(tmp_path):
    (tmp_path / cr.ARCHIVO_CONFIG).write_text(json.dumps({"dias_pesados": 7, "frescura": "dia", "desconocida": 1}))
    p = cr.cargar_politica(str(tmp_path), env={"NIVELES_LIMITE_MB": "50", "NIVELES_MAX_PESADOS": "x"})
    assert (p.dias_pesados, p.frescura, p.limite_mb, p.max_pesados_por_ticker) == (7, "dia", 50.0, 5)
    (tmp_path / cr.ARCHIVO_CONFIG).write_text("{corrupto")
    assert cr.cargar_politica(str(tmp_path), env={}) == cr.Politica()
    cr.guardar_politica(cr.Politica(frescura="xx", limite_mb=0), str(tmp_path))
    p2 = cr.cargar_politica(str(tmp_path), env={})
    assert p2.frescura == "cierre" and p2.limite_mb == 0.0


# ---- reutilizacion parcial: backtest memoizado ---------------------------------------------------------------------
def test_backtest_cacheado_misma_huella_mismo_resultado(tmp_path):
    from src.reporting.cache_local import CacheLocal

    class _C:   # adaptador con la API del modulo cache_local
        def __init__(self):
            self.c = CacheLocal(str(tmp_path / "c.sqlite"))

        def obtener(self, k, v):
            return self.c.obtener(k, v)

        def guardar(self, k, val, tipo, tk, ttl, v):
            return self.c.guardar(k, val, tipo, tk, ttl, v)
    cache, llamadas = _C(), []
    bt = {"n_ordenes": 30, "fill_rate": np.float64(0.4), "bounce": np.nan, "ret60_media": 0.0123456789012345}

    def calc():
        llamadas.append(1)
        return dict(bt)
    df = _df()
    a, desde_a = cr.backtest_cacheado("AAPL", 5, df, calc, cache)
    b, desde_b = cr.backtest_cacheado("AAPL", 5, df.copy(), calc, cache)
    assert (desde_a, desde_b, len(llamadas)) == (False, True, 1)
    assert b["ret60_media"] == bt["ret60_media"] and np.isnan(b["bounce"]) and b["fill_rate"] == 0.4
    df2 = df.copy()
    df2.iloc[-1, df2.columns.get_loc("Close")] *= 1.001                   # otro cierre: se recalcula
    _c, desde_c = cr.backtest_cacheado("AAPL", 5, df2, calc, cache)
    assert not desde_c and len(llamadas) == 2
    _d, desde_d = cr.backtest_cacheado("AAPL", 3, df, calc, cache)       # otros anios: se recalcula
    assert not desde_d


# ---- almacen: guardado, carga, corrupcion -------------------------------------------------------------------------
def test_guardar_y_cargar_resultado_identico(almacen):
    r = _res()
    resumen = almacen.guardar(r, PARAMS_COMPLETO, ESC_P, ESC_IP, ahora=_hora(), politica=cr.Politica(dias_pesados=10**6))
    assert resumen["tipo"] == "completo" and resumen["vj_ip"] == 120.0 and resumen["vj_propio"] == 130.0
    c = almacen.cargar_ultimo("AAPL")
    assert c is not None and c["esc_ip"] == ESC_IP and c["resumen"]["id"] == resumen["id"]
    back = c["res"]
    pd.testing.assert_frame_equal(back["df"], r["df"], check_freq=False)
    pd.testing.assert_frame_equal(back["form4"], r["form4"])
    for k in ("zonas", "regimen", "regimen_semanal", "entradas_valoracion", "avisos", "precio_actual"):
        assert back[k] == r[k], k
    assert back["calculado_en"] == resumen["calculado_en"] and back["calculo_id"] == resumen["id"]


def test_resultado_cargado_pinta_igual_en_la_ui(almacen):
    import app_ui
    r = _res()
    almacen.guardar(r, PARAMS_COMPLETO, ahora=_hora(), politica=cr.Politica(dias_pesados=10**6))
    back = almacen.cargar_ultimo("AAPL")["res"]
    act = app_ui.familias_activas(app_ui.TOGGLES)
    za = app_ui.filtrar_zonas(r["zonas"], act, app_ui.anclas_valoracion(r), 1000.0)
    zb = app_ui.filtrar_zonas(back["zonas"], act, app_ui.anclas_valoracion(back), 1000.0)
    assert za == zb
    assert app_ui.filas_tabla(za, r["backtest_resumen"], r["precio_actual"]) == \
        app_ui.filas_tabla(zb, back["backtest_resumen"], back["precio_actual"])
    ra, rb = app_ui.resumen_tarjetas(r, za), app_ui.resumen_tarjetas(back, zb)
    assert ra == rb
    assert app_ui.datos_grafico(r["df"], "AAPL", r["form4"], r["r13f"]) == \
        app_ui.datos_grafico(back["df"], "AAPL", back["form4"], back["r13f"])


def test_archivo_pesado_corrupto_se_descarta(almacen):
    r1 = almacen.guardar(_res(), PARAMS_COMPLETO, ahora=_hora(5, 10), politica=cr.Politica(dias_pesados=10**6))
    r2 = almacen.guardar(_res(semilla=1), PARAMS_COMPLETO, ahora=_hora(5, 11), politica=cr.Politica(dias_pesados=10**6))
    ruta = almacen.ruta("AAPL", r2["id"], hi.SUF_RES)
    with open(ruta, "wb") as f:
        f.write(b"\x1f\x8b basura")
    c = almacen.cargar_ultimo("AAPL")                 # salta la corrupta y cae a la anterior
    assert c is not None and c["resumen"]["id"] == r1["id"]
    assert not os.path.exists(ruta)                    # la corrupta se borro (se recalculara)
    assert os.path.exists(almacen.ruta("AAPL", r2["id"], hi.SUF_PNG))   # su ficha se conserva
    # npz corrupto
    with open(almacen.ruta("AAPL", r1["id"], hi.SUF_OHLCV), "wb") as f:
        f.write(b"no es npz")
    assert almacen.cargar_ultimo("AAPL") is None


def test_resumen_corrupto_se_ignora_y_gzip_valido_con_json_roto(almacen):
    r1 = almacen.guardar(_res(), PARAMS_COMPLETO, ahora=_hora(5, 10), politica=cr.Politica(dias_pesados=10**6))
    with open(almacen.ruta("AAPL", r1["id"], hi.SUF_RESUMEN), "w") as f:
        f.write("{roto")
    assert almacen.listar("AAPL") == [] and almacen.cargar_ultimo("AAPL") is None
    r2 = almacen.guardar(_res(), PARAMS_COMPLETO, ahora=_hora(5, 11), politica=cr.Politica(dias_pesados=10**6))
    with open(almacen.ruta("AAPL", r2["id"], hi.SUF_RES), "wb") as f:
        f.write(gzip.compress(b'{"res": 3}'))
    assert almacen.cargar_ultimo("AAPL") is None


def test_sin_precio_no_guarda(almacen):
    assert almacen.guardar({"ticker": "AAPL", "precio_actual": None}, PARAMS_COMPLETO) is None
    assert almacen.listar("AAPL") == []


def test_ticker_reservado_de_windows(almacen):
    r = almacen.guardar(_res("CON"), PARAMS_RAPIDO, ahora=_hora(), politica=cr.Politica(dias_pesados=10**6))
    assert r is not None and almacen.listar("CON")[0]["id"] == r["id"]
    assert os.path.basename(almacen.dir_ticker("CON")) == "CON_"


# ---- PNG y resumen JSON -------------------------------------------------------------------------------------------
def test_ficha_png_valida_y_en_rango(almacen):
    r = almacen.guardar(_res(), PARAMS_COMPLETO, ESC_P, ESC_IP, ahora=_hora(), politica=cr.Politica(dias_pesados=10**6))
    png = almacen.leer_png("AAPL", r["id"])
    mini = almacen.leer_png("AAPL", r["id"], mini=True)
    assert png[:8] == PNG_MAGIC and mini[:8] == PNG_MAGIC
    assert 40 * 1024 <= len(png) <= 120 * 1024, len(png)
    assert len(mini) < len(png) // 2
    from PIL import Image
    import io
    im = Image.open(io.BytesIO(png))
    im.verify()
    assert Image.open(io.BytesIO(png)).size == (880, 495)


def test_ficha_sin_precios_ni_valor_justo():
    png, mini = hi.generar_ficha({"ticker": "X", "calculado_en": "2026-12-05T10:00:00+00:00", "zonas": []}, None)
    assert png[:8] == PNG_MAGIC and mini[:8] == PNG_MAGIC


def test_resumen_json_pequeno_y_sin_terceros(almacen):
    r = almacen.guardar(_res(), PARAMS_COMPLETO, ESC_P, ESC_IP, ahora=_hora(), politica=cr.Politica(dias_pesados=10**6))
    ruta = almacen.ruta("AAPL", r["id"], hi.SUF_RESUMEN)
    with open(ruta, encoding="utf-8") as f:
        txt = f.read()
    d = json.loads(txt)
    assert len(txt.encode()) < 6 * 1024
    for k in ("calculado_en", "precio", "vj_ip", "vj_propio", "upside_ip_pct", "regimen", "zonas", "version",
              "parametros", "tipo"):
        assert k in d
    assert d["regimen"]["etapa"] == 2 and [z["nivel"] for z in d["zonas"]] == [1, 2, 3, 4]
    assert d["upside_ip_pct"] == pytest.approx((120.0 - d["precio"]) / d["precio"] * 100)
    assert "insider" not in txt and '"A"' not in txt          # sin nombres de insiders


def test_comparar_resumenes():
    a = hi.resumen_de(_res(precio=100.0), PARAMS_COMPLETO, ESC_P, ESC_IP)
    b = hi.resumen_de(_res(precio=110.0), PARAMS_COMPLETO, {"medio": {"fair_value": 143.0}}, ESC_IP)
    c = hi.comparar(a, b)
    assert c["vj_propio"]["pct"] == pytest.approx(10.0) and c["vj_ip"]["dif"] == 0
    assert c["zonas"][0]["cambio_r_sup_pct"] == pytest.approx(10.0)
    assert c["etapa"]["cambio"] is False


# ---- purga --------------------------------------------------------------------------------------------------------
def _existe(alm, t, id_, suf):
    return os.path.exists(alm.ruta(t, id_, suf))


def test_purga_por_edad_conserva_png_y_resumen(almacen):
    sin = cr.Politica(dias_pesados=10**6, max_pesados_por_ticker=100)
    viejo = almacen.guardar(_res(), PARAMS_COMPLETO, ahora=_hora(1, 10) - dt.timedelta(days=40), politica=sin)
    nuevo = almacen.guardar(_res(), PARAMS_COMPLETO, ahora=_hora(1, 10), politica=sin)
    info = almacen.purgar_automatico(cr.Politica(dias_pesados=30), ahora=_hora(2, 10))
    assert info["por_edad"] == 1
    assert not _existe(almacen, "AAPL", viejo["id"], hi.SUF_RES) and not _existe(almacen, "AAPL", viejo["id"], hi.SUF_OHLCV)
    for s in hi.SUFIJOS_FICHA:
        assert _existe(almacen, "AAPL", viejo["id"], s)
    assert _existe(almacen, "AAPL", nuevo["id"], hi.SUF_RES)
    lst = almacen.listar("AAPL")
    assert [x["tiene_pesado"] for x in lst] == [True, False]


def test_purga_por_cantidad_por_ticker(almacen):
    sin = cr.Politica(dias_pesados=10**6, max_pesados_por_ticker=100)
    ids = [almacen.guardar(_res(), PARAMS_RAPIDO, ahora=_hora(5, 10 + i), politica=sin)["id"] for i in range(5)]
    otro = almacen.guardar(_res("NVDA"), PARAMS_RAPIDO, ahora=_hora(5, 9), politica=sin)["id"]
    info = almacen.purgar_automatico(cr.Politica(dias_pesados=10**6, max_pesados_por_ticker=2), ahora=_hora(5, 20))
    assert info["por_cantidad"] == 3
    assert [x["tiene_pesado"] for x in almacen.listar("AAPL")] == [True, True, False, False, False]
    assert all(x["tiene_png"] for x in almacen.listar("AAPL"))
    assert _existe(almacen, "NVDA", otro, hi.SUF_RES)
    assert len(ids) == 5


def test_purga_por_limite_total_borra_lo_mas_antiguo(almacen):
    sin = cr.Politica(dias_pesados=10**6, max_pesados_por_ticker=100, limite_mb=10**6)
    ids = [almacen.guardar(_res(t), PARAMS_COMPLETO, ahora=_hora(5, 10 + i), politica=sin)["id"]
           for i, t in enumerate(("AAPL", "NVDA", "MELI"))]
    u = almacen.uso()
    fichas, pesado_uno = u["fichas"], u["pesados"] / 3
    limite_mb = (u["total"] - pesado_uno * 1.5) / 1024 / 1024       # hay que borrar 2 pesados
    info = almacen.purgar_automatico(cr.Politica(dias_pesados=10**6, max_pesados_por_ticker=100, limite_mb=limite_mb),
                                     ahora=_hora(5, 20))
    assert info["por_limite"] == 2
    assert not _existe(almacen, "AAPL", ids[0], hi.SUF_RES) and not _existe(almacen, "NVDA", ids[1], hi.SUF_RES)
    assert _existe(almacen, "MELI", ids[2], hi.SUF_RES)
    assert almacen.uso()["fichas"] == fichas                        # nunca se borran PNG ni resumenes


def test_limite_minimo_nunca_borra_fichas(almacen):
    sin = cr.Politica(dias_pesados=10**6, max_pesados_por_ticker=100)
    for i in range(3):
        almacen.guardar(_res(), PARAMS_COMPLETO, ahora=_hora(5, 10 + i), politica=sin)
    almacen.purgar_automatico(cr.Politica(limite_mb=0.01), ahora=_hora(5, 20))  # limite imposible de cumplir con fichas
    u = almacen.uso()
    assert u["n_pesados"] == 0 and u["n_entradas"] == 3
    assert all(x["tiene_png"] for x in almacen.listar("AAPL"))


def test_guardar_aplica_la_politica(almacen):
    pol = cr.Politica(dias_pesados=10**6, max_pesados_por_ticker=1)
    for i in range(3):
        almacen.guardar(_res(), PARAMS_RAPIDO, ahora=_hora(5, 10 + i), politica=pol)
    assert [x["tiene_pesado"] for x in almacen.listar("AAPL")] == [True, False, False]


def test_huerfanos_y_temporales_se_limpian(almacen):
    r = almacen.guardar(_res(), PARAMS_RAPIDO, ahora=_hora(), politica=cr.Politica(dias_pesados=10**6))
    d = almacen.dir_ticker("AAPL")
    for nom in (".tmp_abc.part", "20260101-000000-000-c" + hi.SUF_RES):     # temporal y pesado sin resumen
        with open(os.path.join(d, nom), "wb") as f:
            f.write(b"x" * 10)
    almacen.purgar_automatico(cr.Politica(dias_pesados=10**6))
    assert sorted(os.listdir(d)) == sorted(r["id"] + s for s in hi.SUFIJOS_FICHA + hi.SUFIJOS_PESADOS)


def test_purga_manual_y_uso(almacen, tmp_path):
    almacen.guardar(_res(), PARAMS_COMPLETO, ahora=_hora(), politica=cr.Politica(dias_pesados=10**6))
    u = almacen.uso()
    assert u["pesados"] > 0 and u["fichas"] > 0 and u["total"] >= u["pesados"] + u["fichas"]
    liberado = almacen.purgar(pesados=True)
    assert liberado > 0 and almacen.uso()["pesados"] == 0 and almacen.uso()["fichas"] == u["fichas"]
    almacen.purgar(pesados=True, fichas=True)
    assert almacen.listar("AAPL") == [] and almacen.uso()["total"] == almacen.uso()["cache_sqlite"]


def test_purga_manual_de_caches_de_datos(tmp_path, monkeypatch):
    from src.reporting import cache_local
    base = str(tmp_path / "d")
    c = cache_local.CacheLocal(os.path.join(base, cache_local.NOMBRE_ARCHIVO))
    c.guardar("k", {"x": "y" * 5000}, "info")
    with open(os.path.join(base, "benchmark_GSPC.csv"), "w", encoding="utf-8") as f:
        f.write("a,b\n" * 100)
    n = hi.purgar_caches_datos(base)
    assert n > 0 and c.obtener("k") is None and not os.path.exists(os.path.join(base, "benchmark_GSPC.csv"))


# ---- nube ---------------------------------------------------------------------------------------------------------
def test_nube_historial_en_memoria_sin_disco(monkeypatch, tmp_path):
    monkeypatch.setenv("PORT", "8000")
    monkeypatch.setenv("NIVELES_DATA_DIR", str(tmp_path / "nube"))
    a = hi.almacen_por_defecto()
    assert isinstance(a, hi.AlmacenMemoria) and not a.en_disco
    for i in range(hi.MAX_NUBE_POR_TICKER + 2):
        a.guardar(_res(), PARAMS_RAPIDO, ESC_P, ahora=_hora(5, 1 + i))
    assert len(a.listar("AAPL")) == hi.MAX_NUBE_POR_TICKER
    assert a.cargar_ultimo("AAPL") is None and a.leer_png("AAPL", "x") is None
    assert not os.path.exists(tmp_path / "nube" / hi.CARPETA)


def test_almacen_por_defecto_en_directorio_de_datos(tmp_path, monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setenv("NIVELES_DATA_DIR", str(tmp_path / "dd"))
    a = hi.almacen_por_defecto()
    assert isinstance(a, hi.Almacen) and a.raiz == os.path.join(str(tmp_path / "dd"), hi.CARPETA)


# ---- UI: carga al abrir, rotulo + Actualizar, seccion de historial, liberar espacio, escaneo, nube ---------------------
import asyncio  # noqa: E402

import app_ui as ui_mod  # noqa: E402
from src.reporting import userdata  # noqa: E402


@pytest.fixture
def cliente():
    from nicegui.client import Client
    from nicegui.page import page
    with Client(page("/")) as c:
        yield c


@pytest.fixture
def cache_vacia(monkeypatch):
    monkeypatch.setattr(ui_mod, "CACHE", ui_mod.CacheLRU(None))
    monkeypatch.setattr(ui_mod, "CACHE_SERIES", ui_mod.CacheLRU(None))
    monkeypatch.setattr(ui_mod.hist, "_ALMACENES", {})


def _vista(tickers=("AAPL",)):
    userdata.guardar(list(tickers))
    v = ui_mod.Vista()
    v.construir()
    return v


def _correr(cliente, coro_fn):
    async def _c():
        with cliente:
            await coro_fn()
            for _ in range(200):                 # espera el guardado en segundo plano (hilo)
                pend = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
                if not pend:
                    break
                await asyncio.sleep(0.05)
    asyncio.run(_c())


def _guardar_en_disco(res, ahora=None, params=PARAMS_COMPLETO):
    alm = hi.almacen_por_defecto()
    return alm.guardar(res, params, ESC_P, ESC_IP, ahora=ahora or dt.datetime.now().astimezone(),
                       politica=cr.Politica(dias_pesados=10**6, max_pesados_por_ticker=100))


def _textos(contenedor):
    out = []

    def rec(e):
        out.append(getattr(e, "text", "") or "")
        for h in e.default_slot.children:
            rec(h)
    rec(contenedor)
    return [t for t in out if t]


def test_ui_abre_ticker_guardado_al_instante_sin_recalcular(cliente, cache_vacia, monkeypatch):
    llamadas = []

    async def no_calcular(*a, **k):
        llamadas.append(a)
        return {}
    monkeypatch.setattr(ui_mod, "calcular_ticker", no_calcular)
    r = _res()
    _guardar_en_disco(r)
    v = _vista(("AAPL",))                                   # "reabrir la app": CACHE vacia, el disco tiene AAPL
    assert v.ticker == "AAPL" and "AAPL" in ui_mod.CACHE
    assert v.tarj["precio"].text == f"${r['precio_actual']:,.2f}" and len(v.tabla.rows) == 4
    assert v.lbl_calculado.text.startswith("Calculado el ") and "análisis completo" in v.lbl_calculado.text
    assert "desactualizado" not in v.lbl_calculado.text
    assert v.btn_actualizar.visible is True
    assert llamadas == []                                   # no se recalculo nada
    assert v.grafico_datos["c"][-1] == pytest.approx(r["precio_actual"])


def test_ui_seccion_historial_con_miniaturas_y_dialogo(cliente, cache_vacia):
    from nicegui import ui
    a = _guardar_en_disco(_res(precio=100.0), ahora=dt.datetime.now().astimezone() - dt.timedelta(hours=2))
    b = _guardar_en_disco(_res(precio=110.0))
    v = _vista(("AAPL",))
    assert [x["id"] for x in v.hist_lista] == [b["id"], a["id"]]
    assert not v.hist_cont.default_slot.children            # las miniaturas no se envian hasta abrir la pestana
    v.tabs.set_value("historial")
    tarjetas = [e for e in v.hist_cont.default_slot.children]
    assert len(tarjetas) == 2 and tarjetas[0].props["data-hist-id"] == b["id"]
    imgs = [e for t in tarjetas for e in t.default_slot.children if isinstance(e, ui.image)]
    assert len(imgs) == 2 and all(i.source.startswith("data:image/png;base64,") for i in imgs)
    assert "2 cálculos guardados" in v.lbl_hist.text
    textos = _textos(v.hist_cont)
    assert any("Etapa 2" in t for t in textos) and any("VJ IP $120.00" in t for t in textos)
    v.abrir_historial(a["id"])                              # ficha grande + cifras + comparacion con el actual
    assert v.dlg_hist_img.source.startswith("data:image/png;base64,") and v.dlg_hist_img.visible
    comp = _textos(v.dlg_hist_comp)
    assert any("Precio: $100.00 → $110.00" in t for t in comp)
    assert any(t.startswith("N1:") for t in comp)
    assert any("Valor justo IP" in t for t in _textos(v.dlg_hist_cifras)) is False   # cifras en lineas de texto
    assert any("InvestingPro" in t for t in _textos(v.dlg_hist_cifras))


def test_politica_por_defecto_no_recalcula_al_abrir():
    # Abrir la app debe ser instantaneo: un resultado desactualizado se muestra con aviso y boton, sin recalcular solo.
    assert cr.Politica().auto_recalcular is False


def test_ui_resultado_desactualizado_se_marca_y_se_recalcula_solo(cliente, cache_vacia, monkeypatch):
    cr.guardar_politica(cr.Politica(auto_recalcular=True))   # opcion activable en config_almacenamiento.json
    viejo = dt.datetime.now().astimezone() - dt.timedelta(days=9)
    _guardar_en_disco(_res(), ahora=viejo)
    llamadas = []

    async def falso(t, cap, backtest=True, sec=True, valor_justo=True):
        llamadas.append((t, backtest, sec))
        return {**_res(t, semilla=3)}
    monkeypatch.setattr(ui_mod, "calcular_ticker", falso)

    async def abrir():
        v = _vista(("AAPL",))
        assert "desactualizado" in v.lbl_calculado.text and "cierre" in v.lbl_calculado.text
        abrir.v = v
    _correr(cliente, abrir)
    v = abrir.v
    assert llamadas == [("AAPL", True, True)]               # un solo recalculo automatico (completo)
    assert "desactualizado" not in v.lbl_calculado.text
    assert len(hi.almacen_por_defecto().listar("AAPL")) == 2   # el nuevo quedo en el historial


def test_ui_sin_recalculo_automatico_si_la_politica_lo_desactiva(cliente, cache_vacia, monkeypatch):
    cr.guardar_politica(cr.Politica(auto_recalcular=False))
    _guardar_en_disco(_res(), ahora=dt.datetime.now().astimezone() - dt.timedelta(days=9))
    llamadas = []

    async def falso(*a, **k):
        llamadas.append(a)
        return {}
    monkeypatch.setattr(ui_mod, "calcular_ticker", falso)

    async def abrir():
        abrir.v = _vista(("AAPL",))
    _correr(cliente, abrir)
    assert llamadas == [] and "desactualizado" in abrir.v.lbl_calculado.text


def test_ui_boton_actualizar_recalcula_y_anade_entrada(cliente, cache_vacia, monkeypatch):
    _guardar_en_disco(_res())
    llamadas = []

    async def falso(t, cap, backtest=True, sec=True, valor_justo=True):
        llamadas.append((t, backtest, sec))
        return _res(t, semilla=5)
    monkeypatch.setattr(ui_mod, "calcular_ticker", falso)
    v = _vista(("AAPL",))
    assert llamadas == []
    _correr(cliente, v.actualizar)
    assert llamadas == [("AAPL", True, True)]
    lista = hi.almacen_por_defecto().listar("AAPL")
    assert len(lista) == 2 and all(x["tiene_png"] for x in lista)
    v.tabs.set_value("historial")
    assert len(v.hist_cont.default_slot.children) == 2
    assert ui_mod.CACHE["AAPL"]["parametros_calculo"] == ui_mod.parametros_ui(True, True)


def test_ui_actualizar_un_calculo_rapido_rehace_el_rapido(cliente, cache_vacia, monkeypatch):
    _guardar_en_disco(_res(), params=PARAMS_RAPIDO)
    llamadas = []

    async def falso(t, cap, backtest=True, sec=True, valor_justo=True):
        llamadas.append((t, backtest, sec))
        return _res(t, semilla=6)
    monkeypatch.setattr(ui_mod, "calcular_ticker", falso)
    v = _vista(("AAPL",))
    assert "cálculo rápido" in v.lbl_calculado.text
    _correr(cliente, v.actualizar)
    assert llamadas == [("AAPL", False, False)]
    r = ui_mod.CACHE["AAPL"]
    assert r["calculo_rapido"] is True and r["precio_actual"] == _res(semilla=6)["precio_actual"]   # no fusionado
    assert [x["tipo"] for x in hi.almacen_por_defecto().listar("AAPL")] == ["rapido", "rapido"]


def test_ui_recalcular_guarda_en_historial(cliente, cache_vacia, monkeypatch):
    async def falso(t, cap, backtest=True, sec=True, valor_justo=True):
        return _res(t)
    monkeypatch.setattr(ui_mod, "calcular_ticker", falso)
    v = _vista(("NVDA",))
    assert v.lbl_calculado.text == "" and v.hist_cont.default_slot.children == []
    v.sel_ticker.value = "NVDA"
    _correr(cliente, v.recalcular)
    lista = hi.almacen_por_defecto().listar("NVDA")
    assert len(lista) == 1 and lista[0]["tipo"] == "completo" and lista[0]["vj_propio"] is None   # entradas sinteticas
    assert v.lbl_calculado.text.startswith("Calculado el ")


def test_ui_escaneo_reutiliza_resultados_vigentes(cliente, cache_vacia, monkeypatch):
    vistos = []

    async def falso(t, cap, bt, sec, vj=True):
        vistos.append(t)
        return _res(t)
    monkeypatch.setattr(ui_mod, "calcular_ticker", falso)
    v = _vista(("AAPL", "NVDA"))
    v.sw_bt_wl.value, v.sw_vj_wl.value = True, False

    async def escanear():
        with cliente:
            await v.escanear()
    asyncio.run(escanear())
    assert sorted(vistos) == ["AAPL", "NVDA"]
    asyncio.run(escanear())                                 # segundo escaneo: nada que recalcular
    assert sorted(vistos) == ["AAPL", "NVDA"] and "2 reutilizado(s)" in v.lbl_scan.text
    ui_mod.CACHE.clear()                                    # "reabrir": desde disco tampoco se recalcula
    v._hist_intentado.clear()
    asyncio.run(escanear())
    assert len(vistos) == 2


def test_ui_liberar_espacio_muestra_tamanos_y_purga_sin_tocar_fichas(cliente, cache_vacia):
    _guardar_en_disco(_res())
    v = _vista(("AAPL",))
    v.abrir_espacio()
    textos = _textos(v.esp_tabla)
    assert any("Cálculos guardados" in t for t in textos) and any("fichas PNG" in t for t in textos)
    assert "30 días" in v.esp_nota.text and "500 MB" in v.esp_nota.text
    n = v.liberar_espacio("pesados")
    assert n > 0
    lista = hi.almacen_por_defecto().listar("AAPL")
    assert len(lista) == 1 and lista[0]["tiene_png"] and not lista[0]["tiene_pesado"]
    v.liberar_espacio("todo")
    assert hi.almacen_por_defecto().listar("AAPL") == []


def test_ui_nube_sin_historial_en_disco(cliente, cache_vacia, monkeypatch, tmp_path):
    monkeypatch.setenv("PORT", "10000")
    monkeypatch.setenv("NIVELES_DATA_DIR", str(tmp_path / "nube"))

    async def falso(t, cap, backtest=True, sec=True, valor_justo=True):
        return _res(t)
    monkeypatch.setattr(ui_mod, "calcular_ticker", falso)
    v = _vista(("AAPL",))
    v.sel_ticker.value = "AAPL"
    _correr(cliente, v.recalcular)
    assert not os.path.exists(tmp_path / "nube" / hi.CARPETA)
    lista = hi.almacen_por_defecto().listar("AAPL")
    assert len(lista) == 1 and lista[0]["tiene_png"] is False
    assert "solo en memoria" not in v.lbl_hist.text and "1 cálculo guardado" in v.lbl_hist.text
    assert all(not isinstance(e, type(v.dlg_hist_img)) for c in v.hist_cont.default_slot.children
               for e in c.default_slot.children)       # sin miniaturas en la nube


def test_helpers_puros_de_la_ui():
    r = {"calculado_en": "2026-12-05T14:30:00+00:00", "parametros_calculo": PARAMS_RAPIDO}
    t = ui_mod.texto_calculado(r, False, "hay un cierre de mercado nuevo desde el cálculo")
    assert t.startswith("Calculado el ") and "cálculo rápido" in t and "desactualizado" in t
    assert ui_mod.texto_calculado(None) == ""
    filas = ui_mod.filas_uso_disco({"pesados": 3 * 2**20, "fichas": 70 * 1024, "total": 4 * 2**20},
                                   {"stock_act": {"bytes": 150 * 2**20}})
    assert ("Cálculos guardados (precios + resultados detallados)", "3.0 MB") in filas
    assert any("STOCK Act" in f[0] and f[1] == "150.0 MB" for f in filas)
    d = ui_mod.tarjeta_historial(hi.resumen_de(_res(precio=100.0), PARAMS_COMPLETO, ESC_P, ESC_IP))
    assert d["vj_ip"] == "$120.00" and d["up_ip"] == "+20.0 %" and d["etapa"] == "Etapa 2 · Avance"
    assert d["zonas"].startswith("N1 $94.00-$97.00")


# ---- main.py: SEC en paralelo (mismo resultado y orden), backtest memoizado y --historial ----------------------------
def _pipeline_sin_red(monkeypatch, df, contador, retraso=0.0):
    import time as _time
    import src.data.market_data as md
    import src.data.sec_edgar as se
    import src.data.stock_act as sa
    import src.levels.fair_value as fvm
    import src.levels.valuation_floors as vf
    import src.validation.backtest_ranges as br
    px = float(df["Close"].iloc[-1])
    monkeypatch.setattr(fvm, "extraer_entradas", lambda t, *a, **k: fvm.EntradasValoracion(ticker=t, precio=px))
    monkeypatch.setattr(md, "descargar_historial", lambda t, p: (object(), df))
    monkeypatch.setattr(md, "obtener_info", lambda tk: {})
    monkeypatch.setattr(md, "verificar_proximidad_earnings", lambda tk: {"alerta_activa": False, "mensaje": "-"})
    cl = {"lo": px * 0.85, "hi": px * 0.90, "n_familias": 3, "n_anclas": 4, "dist_pct": 0.1,
          "familias": ["avwap", "ob", "volumen"], "tipos": ["AVWAP", "OB", "POC"]}
    monkeypatch.setattr(br, "calcular_zonas_pit", lambda d: {"px": px, "atr_semanal": 1.0, "clusters": [cl], "primario": cl})
    monkeypatch.setattr(vf, "calcular_pisos_valoracion", lambda *a, **k: {"anclas": [], "pe": None})

    def lento(nombre, valor=None, error=None):
        def f(ticker):
            contador[nombre] = contador.get(nombre, 0) + 1
            ini = _time.perf_counter()
            _time.sleep(retraso)
            contador.setdefault("_ventanas", {})[nombre] = (ini, _time.perf_counter())
            if error:
                raise error
            return valor
        return f
    monkeypatch.setattr(se, "compras_insiders", lento("form4", error=ConnectionError("sec caida")))
    monkeypatch.setattr(se, "obtener_13f_ticker", lento("13f", error=TimeoutError("13f caido")))
    monkeypatch.setattr(sa, "consultar_flujo_congreso_stock_act",
                        lento("stock", {"pts": None, "disponible": False, "motivo": "x", "compras": 0, "ventas": 0,
                                        "resumen": "no", "ultimas_tx": []}))

    def bt(*a, **k):
        contador["backtest"] = contador.get("backtest", 0) + 1
        return pd.DataFrame({"x": [1]})
    monkeypatch.setattr(br, "backtest_ticker", bt)
    monkeypatch.setattr(br, "resumen", lambda o: {"n_ordenes": 40, "n_fills": 12, "fill_rate": 0.3, "bounce": np.nan,
                                                   "ret60_mediana": 0.0123456789})


def test_sec_en_paralelo_conserva_orden_de_errores_y_avisos(monkeypatch):
    import time as _time
    import main as m
    cont = {}
    _pipeline_sin_red(monkeypatch, _df(), cont, retraso=0.3)
    t0 = _time.perf_counter()
    r = m.analizar_ticker("AAA", 1000.0, verbose=False)
    dur = _time.perf_counter() - t0
    assert [e.split(":")[0] for e in r["errores"]] == ["form4", "13f"]       # mismo orden que el pipeline secuencial
    assert r["form4"] is None and r["r13f"] is None and r["stock_act"]["disponible"] is False
    assert r["respaldo13f"] is not None and {k: v for k, v in cont.items() if k != "_ventanas"} ==         {"form4": 1, "13f": 1, "stock": 1, "backtest": 1}
    # Paralelismo comprobado por solapamiento de ventanas (no por tiempo total, que depende de la maquina):
    # en serie, cada consulta empieza cuando termina la anterior.
    v = cont["_ventanas"]
    (ini_a, fin_a), (ini_b, fin_b) = v["form4"], v["13f"]
    assert max(ini_a, ini_b) < min(fin_a, fin_b)
    sin_sec = m.analizar_ticker("AAA", 1000.0, verbose=False, sec=False)
    assert cont["form4"] == 1 and sin_sec["form4"] is None   # sec=False no lanza consultas


def test_backtest_memoizado_en_analizar_ticker(monkeypatch):
    import main as m
    cont = {}
    _pipeline_sin_red(monkeypatch, _df(), cont)
    r1 = m.analizar_ticker("AAA", 1000.0, verbose=False)
    r2 = m.analizar_ticker("AAA", 1000.0, verbose=False)
    assert cont["backtest"] == 1                             # el segundo reutiliza (mismos precios)
    assert r1["backtest_resumen"]["ret60_mediana"] == r2["backtest_resumen"]["ret60_mediana"]
    assert np.isnan(r2["backtest_resumen"]["bounce"])
    for k in ("confluencia_score", "confiabilidad", "score_ranking", "n_fills", "avisos", "zonas"):
        assert r1[k] == r2[k], k
    _pipeline_sin_red(monkeypatch, _df(semilla=7), cont)    # otros precios: se recalcula
    m.analizar_ticker("AAA", 1000.0, verbose=False)
    assert cont["backtest"] == 2


def test_cli_historial_reutiliza_y_guarda(monkeypatch, capsys):
    import main as m
    cont = {}
    _pipeline_sin_red(monkeypatch, _df(), cont)
    kw = dict(periodo="10y", anios_backtest=5, backtest=True, sec=True, verbose=False)
    r1 = m.analizar_con_historial("AAA", 1000.0, kw)
    lista = hi.almacen_por_defecto().listar("AAA")
    assert len(lista) == 1 and lista[0]["tiene_png"] and lista[0]["tipo"] == "completo"
    r2 = m.analizar_con_historial("AAA", 2000.0, kw)        # vigente: no recalcula; el capital se reasigna
    assert cont["form4"] == 1 and "no se recalcula" in capsys.readouterr().out
    assert sum(z["capital_asignado"] for z in r2["zonas"]) == pytest.approx(2000.0)
    assert r2["zonas"][0]["r_sup"] == r1["zonas"][0]["r_sup"]
    rap = dict(kw, backtest=False, sec=False)
    m.analizar_con_historial("AAA", 1000.0, rap)            # un completo sirve para un rapido
    assert cont["form4"] == 1 and len(hi.almacen_por_defecto().listar("AAA")) == 1
    assert m.parse_args(["--ticker", "AAA", "--historial"]).historial is True


def test_dos_calculos_en_el_mismo_instante_no_se_pisan(tmp_path):
    alm, t = hi.Almacen(str(tmp_path)), dt.datetime(2026, 12, 22, 13, 0, 0).astimezone()
    ids = [alm.guardar(_res(precio=p), PARAMS_RAPIDO, ESC_P, ESC_IP, ahora=t, ficha=False)["id"] for p in (100.0, 101.0, 102.0)]
    lista = alm.listar("AAPL")
    assert len(set(ids)) == 3 and [x["id"] for x in lista] == ids[::-1]
    assert all(hi.ID_RE.match(i) for i in ids)


def test_un_bloqueo_pasajero_de_archivo_no_pierde_el_calculo(tmp_path, monkeypatch):
    real, fallos = os.replace, []

    def bloqueado(a, b):                       # el antivirus retiene el archivo la primera vez que se toca cada destino
        if b not in fallos:
            fallos.append(b)
            raise PermissionError(5, "Acceso denegado", b)
        return real(a, b)
    monkeypatch.setattr(os, "replace", bloqueado)
    alm = hi.Almacen(str(tmp_path))
    assert alm.guardar(_res(), PARAMS_RAPIDO, ESC_P, ESC_IP, ficha=False)
    assert len(fallos) >= 2 and len(alm.listar("AAPL")) == 1


def test_un_bloqueo_permanente_si_se_informa(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    with pytest.raises(PermissionError):
        cr.con_reintentos(lambda: (_ for _ in ()).throw(PermissionError(5, "x")))
