"""Cachés de rendimiento de src/data (13F y Form 4 por accesión, índice del STOCK Act desde el ZIP), memo de facts XBRL,
modo nube sin 13F/STOCK Act y liberación de memoria. Sin red: todo con fakes y archivos temporales.

Cada prueba compara el resultado con caché contra el camino sin caché (``NIVELES_CACHE_SEC=0`` o la lectura de la
carpeta descomprimida de la versión anterior) con igualdad EXACTA."""
import glob
import gzip
import io
import json
import os
import zipfile

import pandas as pd
import pytest

from src.data import sec_edgar as se
from src.data import stock_act as sa


# =====================================================================================================================
# Fakes de edgartools (con número de accesión, para que se cacheen)
# =====================================================================================================================
class _Filing:
    def __init__(self, acc, obj=None, error=None, contador=None):
        self.accession_no = acc
        self._obj, self._error, self._contador = obj, error, contador

    def obj(self):
        if self._contador is not None:
            self._contador.append(self.accession_no)
        if self._error is not None:
            raise self._error
        return self._obj


class _Filings(list):
    def latest(self, n):
        return _Filings(self[:n])


class _Empresa:
    def __init__(self, filings, llamadas=None):
        self._filings, self._llamadas = filings, llamadas

    def get_filings(self, form=None, filing_date=None, **kw):
        if self._llamadas is not None:
            self._llamadas.append(form)
        return _Filings(self._filings)


class _F4:
    def __init__(self, df):
        self._df = df

    def to_dataframe(self):
        return self._df


class _F13:
    def __init__(self, filas, periodo="2026-09-30", dtype_valor="int64"):
        it = pd.DataFrame(filas, columns=["Ticker", "SharesPrnAmount", "Value"])
        it["Value"] = it["Value"].astype(dtype_valor)
        self.infotable = it
        self.report_period = periodo


def _acc(i):
    return f"0000000000-26-{i:06d}"


@pytest.fixture
def ident(monkeypatch):
    monkeypatch.setattr(se, "_asegurar_identidad", lambda: None)
    monkeypatch.delenv("NIVELES_CACHE_SEC", raising=False)


def _df_f4(i):
    return pd.DataFrame({"Code": ["P", "S"], "Shares": [10 + i, 5], "Price": [1.1 * i, 2.0],
                         "Value": [0.1 + i, float("nan")], "Date": pd.to_datetime(["2026-01-02", "2026-01-03"]),
                         "Insider": ["Ana", None]})


# =====================================================================================================================
# Form 4
# =====================================================================================================================
def _empresa_f4(contador, n=8, fallo=None, vacio=None):
    fs = []
    for i in range(n):
        if i == fallo:
            fs.append(_Filing(_acc(i), error=ValueError("xml roto"), contador=contador))
        elif i == vacio:
            fs.append(_Filing(_acc(i), _F4(pd.DataFrame()), contador=contador))
        else:
            fs.append(_Filing(_acc(i), _F4(_df_f4(i)), contador=contador))
    return _Empresa(fs)


def test_form4_cache_por_accesion_identico_al_camino_sin_cache(monkeypatch, ident):
    descargas = []
    monkeypatch.setattr(se, "Company", lambda t: _empresa_f4(descargas, fallo=None, vacio=3))
    monkeypatch.setenv("NIVELES_CACHE_SEC", "0")
    base = se.compras_insiders("AAA")
    assert len(descargas) == 8
    monkeypatch.delenv("NIVELES_CACHE_SEC")
    descargas.clear()
    frio = se.compras_insiders("AAA")
    assert sorted(descargas) == [_acc(i) for i in range(8)]          # en frío se descarga todo (en paralelo)
    descargas.clear()
    caliente = se.compras_insiders("AAA")
    assert descargas == []                                            # en caliente, nada
    for r in (frio, caliente):
        pd.testing.assert_frame_equal(r[0], base[0], check_exact=True)
        assert r[1] == base[1]
    assert len(os.listdir(se.dir_cache_sec("form4"))) == 8           # el vacío también se recuerda


def test_form4_fallo_no_se_cachea_y_conserva_conteo(monkeypatch, ident):
    descargas = []
    monkeypatch.setattr(se, "Company", lambda t: _empresa_f4(descargas, fallo=2))
    with pytest.warns(RuntimeWarning, match="1 de 8"):
        _, r1 = se.compras_insiders("AAA")
    descargas.clear()
    with pytest.warns(RuntimeWarning, match="1 de 8"):
        _, r2 = se.compras_insiders("AAA")
    assert descargas == [_acc(2)]                                     # solo se reintenta el que falló
    assert r1 == r2 and r1["filings_fallidos"] == 1 and r1["filings_total"] == 8


def test_form4_cache_corrupta_se_borra_y_recalcula(monkeypatch, ident):
    descargas = []
    monkeypatch.setattr(se, "Company", lambda t: _empresa_f4(descargas, n=2))
    base = se.compras_insiders("AAA")
    ruta = se.dir_cache_sec("form4", _acc(1) + ".json.gz")
    with open(ruta, "wb") as f:
        f.write(b"no es gzip")
    descargas.clear()
    r = se.compras_insiders("AAA")
    assert descargas == [_acc(1)]
    pd.testing.assert_frame_equal(r[0], base[0], check_exact=True)
    with gzip.open(ruta) as f:                                        # reescrito y legible
        assert json.loads(f.read())["esquema"] == se.ESQUEMA_CACHE_SEC


def test_form4_otra_version_de_edgartools_invalida(monkeypatch, ident):
    descargas = []
    monkeypatch.setattr(se, "Company", lambda t: _empresa_f4(descargas, n=2))
    se.compras_insiders("AAA")
    monkeypatch.setattr(se, "_version_edgar", lambda: "otra")
    descargas.clear()
    se.compras_insiders("AAA")
    assert sorted(descargas) == [_acc(0), _acc(1)]


def test_form4_sin_accesion_no_cachea(monkeypatch, ident):
    class SinAcc(_Filing):
        accession_no = None
    descargas = []
    f = SinAcc(None, _F4(_df_f4(1)), contador=descargas)
    f.accession_no = None
    monkeypatch.setattr(se, "Company", lambda t: _Empresa([f]))
    se.compras_insiders("AAA")
    se.compras_insiders("AAA")
    assert len(descargas) == 2 and not os.path.exists(se.dir_cache_sec("form4"))


def test_form4_serie_si_el_limitador_global_no_respeta_la_sec(monkeypatch, ident):
    monkeypatch.setattr(se, "limite_peticiones_sec", lambda: 50)
    assert se.descarga_paralela_permitida() is False
    monkeypatch.setattr(se, "limite_peticiones_sec", lambda: 9)
    assert se.descarga_paralela_permitida() is True
    monkeypatch.setattr(se, "limite_peticiones_sec", lambda: None)
    assert se.descarga_paralela_permitida() is False


def test_limite_global_de_edgartools_no_supera_la_sec():
    limite = se.limite_peticiones_sec()
    assert limite is not None and limite <= se.LIMITE_SEC_POR_SEGUNDO


def test_listar_form4_solo_bloque_reciente_cuando_no_cambia_el_resultado():
    import datetime as dt

    import pyarrow as pa

    class Datos:
        def __init__(self, mas_antiguo, paginas):
            self._loaded_all_filings = False
            self._files = paginas
            self.filings = type("F", (), {"data": pa.table({"filing_date": pa.array([mas_antiguo], pa.date32())})})()

    class Emp:
        _predecessor_chain = []

        def __init__(self, datos, n_parcial):
            self.data, self.n, self.llamadas = datos, n_parcial, []

        def get_filings(self, form=None, filing_date=None, trigger_full_load=True):
            self.llamadas.append(trigger_full_load)
            return list(range(self.n if not trigger_full_load else self.n + 5))

    # (c) el bloque reciente empieza antes de la ventana: basta
    e = Emp(Datos(dt.date(2025, 1, 1), [{"name": "p1"}]), 3)
    assert se._listar_form4(e, "2025-06-01", 60) == [0, 1, 2] and e.llamadas == [False]
    # misma fecha que ``desde``: podría haber más en las páginas -> llamada completa
    e = Emp(Datos(dt.date(2025, 6, 1), [{"name": "p1"}]), 3)
    assert len(se._listar_form4(e, "2025-06-01", 60)) == 8 and e.llamadas == [False, True]
    # (b) ya hay max_filings en el bloque reciente
    e = Emp(Datos(dt.date(2025, 6, 1), [{"name": "p1"}]), 60)
    assert len(se._listar_form4(e, "2025-06-01", 60)) == 60 and e.llamadas == [False]
    # (a) sin páginas
    e = Emp(Datos(dt.date(2025, 6, 1), []), 3)
    assert len(se._listar_form4(e, "2025-06-01", 60)) == 3
    # con predecesoras: siempre la llamada de siempre
    e = Emp(Datos(dt.date(2025, 1, 1), []), 3)
    e._predecessor_chain = [1]
    assert len(se._listar_form4(e, "2025-06-01", 60)) == 8 and e.llamadas == [True]


# =====================================================================================================================
# 13F
# =====================================================================================================================
def _gestores_fake(contador, llamadas, dtype_valor="int64"):
    # valores float cuya suma depende del orden: la caché debe dar el mismo float bit a bit
    v = [0.1, 0.2, 0.3, 1e16, -1e16, 0.7]
    por_cik = {
        1: _Empresa([_Filing(_acc(101), _F13([("AAPL", 150, v[0]), ("MSFT", 1, 1), ("AAPL", 7, v[1]), ("AAPL", 3, v[2])],
                                             dtype_valor=dtype_valor), contador=contador),
                     _Filing(_acc(100), _F13([("AAPL", 100, 9)], dtype_valor=dtype_valor), contador=contador)], llamadas),
        2: _Empresa([_Filing(_acc(201), _F13([("AAPL", 5, v[3]), ("AAPL", 5, v[4]), ("AAPL", 5, v[5]), (None, 9, 9)],
                                             dtype_valor=dtype_valor), contador=contador),
                     _Filing(_acc(200), _F13([("AAPL", 10, 1)], dtype_valor=dtype_valor), contador=contador)], llamadas),
        3: _Empresa([_Filing(_acc(301), _F13([("MSFT", 1, 1)], dtype_valor=dtype_valor), contador=contador)], llamadas),
    }
    return lambda cik: por_cik[cik]


GEST = {"Berkshire Hathaway": 1, "Vanguard Group": 2, "Solo Uno": 3}


@pytest.mark.parametrize("dtype_valor", ["int64", "float64"])
def test_13f_cache_identico_y_sin_red_en_caliente(monkeypatch, ident, dtype_valor):
    contador, llamadas = [], []
    monkeypatch.setattr(se, "Company", _gestores_fake(contador, llamadas, dtype_valor))
    monkeypatch.setenv("NIVELES_CACHE_SEC", "0")
    base = se.obtener_13f_ticker("AAPL", GEST)
    monkeypatch.delenv("NIVELES_CACHE_SEC")
    frio = se.obtener_13f_ticker("AAPL", GEST)
    contador.clear(), llamadas.clear()
    caliente = se.obtener_13f_ticker("AAPL", GEST)
    otro = se.obtener_13f_ticker("MSFT", GEST)                    # otro ticker: mismas tenencias, sin red
    assert contador == [] and llamadas == []
    for r in (frio, caliente):
        pd.testing.assert_frame_equal(r, base, check_exact=True)
        assert r.attrs == base.attrs
    assert otro.attrs["respondieron"] == 3 and len(otro) == 2


def test_13f_lista_vencida_vuelve_a_consultar_la_lista_pero_no_las_tenencias(monkeypatch, ident):
    contador, llamadas = [], []
    monkeypatch.setattr(se, "Company", _gestores_fake(contador, llamadas))
    base = se.obtener_13f_ticker("AAPL", GEST)
    monkeypatch.setattr(se, "TTL_LISTA_13F_HORAS", 0)
    contador.clear(), llamadas.clear()
    r = se.obtener_13f_ticker("AAPL", GEST)
    assert len(llamadas) == 3 and contador == []                  # lista refrescada; filings ya parseados
    pd.testing.assert_frame_equal(r, base, check_exact=True)


def test_13f_cache_corrupta_se_recalcula(monkeypatch, ident):
    contador, llamadas = [], []
    monkeypatch.setattr(se, "Company", _gestores_fake(contador, llamadas))
    base = se.obtener_13f_ticker("AAPL", GEST)
    with open(se.dir_cache_sec("13f", _acc(101) + ".json.gz"), "wb") as f:
        f.write(b"\x1f\x8b roto")
    with open(se.dir_cache_sec("13f", "listas.json"), "w") as f:
        f.write("{roto")
    contador.clear()
    r = se.obtener_13f_ticker("AAPL", GEST)
    assert contador == [_acc(101)]
    pd.testing.assert_frame_equal(r, base, check_exact=True)


def test_13f_tabla_ilegible_no_se_cachea(monkeypatch, ident):
    malo = _F13([])
    malo.infotable = None
    monkeypatch.setattr(se, "Company", lambda cik: _Empresa([_Filing(_acc(1), _F13([("AAPL", 1, 1)])),
                                                              _Filing(_acc(2), malo)]))
    with pytest.warns(RuntimeWarning):
        df = se.obtener_13f_ticker("AAPL", {"X": 1})
    assert df.attrs["fallidos"] == ["X"] and "infotable" in df.attrs["errores"]["X"]
    assert not os.path.exists(se.dir_cache_sec("13f", _acc(2) + ".json.gz"))
    assert not os.path.exists(se.dir_cache_sec("13f", "listas.json"))


def test_caches_sec_bajo_directorio_cache_de_usuario(tmp_path, monkeypatch):
    monkeypatch.setenv("NIVELES_DATA_DIR", str(tmp_path / "u"))
    monkeypatch.delenv("NIVELES_CACHE_DIR", raising=False)
    assert se.dir_cache_sec("form4").startswith(str(tmp_path / "u"))


# =====================================================================================================================
# STOCK Act: índice desde el ZIP frente a la carpeta descomprimida (lectura anterior)
# =====================================================================================================================
def _tx(tk, tipo, fecha, i, filer="P1"):
    return {"id": f"id{i}", "ticker": tk, "transaction_type": tipo, "transaction_date": fecha, "filer_name": filer,
            "amount_range_label": "$1,001 - $15,000", "chamber": "house"}


def _zip_repo():
    ops = [_tx("AAPL", "Purchase", "2025-03-01", 1), _tx("AAPL", "Sale (Full)", "2025-03-01", 2),
           _tx("AAPL", "Purchase", "2025-02-01", 3), _tx("MSFT", "Purchase", "2025-01-01", 4),
           _tx("CON", "Purchase", "2025-01-01", 5), _tx("META", "Sale", "2025-01-01", 6)]
    dup = dict(ops[0], filer_name="Otro nombre")                       # mismo id, otro texto: gana el primero leído
    archivos = {
        "trades.json": ops[:4],
        "ticker/AAPL.json": {"ticker": "AAPL", "trades": [dup, _tx("AAPL", "Sale", "2025-03-01", 7)]},
        "ticker/aapl_b.json": {"trades": [_tx("AAPL", "Purchase", "2025-03-01", 8)]},
        "ticker/CON.json": {"trades": [ops[4]]},                       # reservado en Windows: se omitía
        "ticker/META.json": {"trades": [ops[5]]},                      # contiene "meta": se omitía
        "filer/_p1.json": {"filer": "P1", "trades": [_tx("AAPL", "Purchase", "2025-03-01", 9)]},
        "filer/Zeta.json": {"trades": [], "NVDA": [_tx("NVDA", "Purchase", "2025-05-05", 10)]},
        "por_ticker.json": {"MSFT": [_tx("MSFT", "Sale", "2025-04-04", 11)], "lower": [_tx("X", "Sale", "2025", 12)]},
        "roto.json": "{ no es json",
        "prices.json": {"AAPL": {"p": 1}},
        ".oculto.json": [_tx("AAPL", "Purchase", "2030-01-01", 13)],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("repo-main/README.md", "x")
        for rel, c in archivos.items():
            z.writestr("repo-main/public/data/" + rel, c if isinstance(c, str) else json.dumps(c))
    return buf.getvalue()


def _extraer_como_antes(datos, destino):
    """Extracción de la versión anterior (sincronizar_repo de git HEAD), para comparar."""
    with zipfile.ZipFile(io.BytesIO(datos)) as z:
        for nombre in z.namelist():
            partes = nombre.split("/", 1)
            if len(partes) < 2 or not partes[1].startswith("public/data/") or nombre.endswith("/"):
                continue
            if os.path.splitext(os.path.basename(partes[1]))[0].upper() in sa._RESERVADOS_WIN:
                continue
            ruta = os.path.join(destino, *partes[1].split("/"))
            os.makedirs(os.path.dirname(ruta), exist_ok=True)
            with open(ruta, "wb") as f:
                f.write(z.read(nombre))


@pytest.fixture
def zip_falso(monkeypatch):
    datos = _zip_repo()
    descargas = []

    def bajar():
        descargas.append(1)
        return datos
    monkeypatch.setattr(sa, "_descargar_zip", bajar)
    return datos, descargas


def test_stock_act_indice_identico_a_la_carpeta_descomprimida(zip_falso, tmp_path, monkeypatch):
    datos, _ = zip_falso
    viejo = tmp_path / "viejo"
    _extraer_como_antes(datos, str(viejo))
    nuevo = str(tmp_path / "nuevo")
    sa.sincronizar_repo(nuevo)
    for tk in ("AAPL", "MSFT", "NVDA", "CON", "META", "LOWER", "ZZZ"):
        a = sa._evaluar_flujo(tk, str(viejo / "public" / "data"))
        b = sa.consultar_flujo_congreso_stock_act(tk, repo_dir=nuevo)
        assert json.dumps(a) == json.dumps(b), tk
    aapl = sa.consultar_flujo_congreso_stock_act("AAPL", repo_dir=nuevo)
    assert aapl["ultimas_tx"][0]["politico"] in ("P1", "Otro nombre")
    assert not os.path.exists(os.path.join(nuevo, "public"))


def test_stock_act_orden_de_archivos_igual_al_glob(zip_falso, tmp_path):
    datos, _ = zip_falso
    _extraer_como_antes(datos, str(tmp_path))
    dd = str(tmp_path / "public" / "data")
    g = [os.path.relpath(p, dd).replace("\\", "/") for p in glob.glob(os.path.join(dd, "**", "*.json"), recursive=True)]
    e = [rel for _, rel in sa._rutas_json_en_orden(zipfile.ZipFile(io.BytesIO(datos)).namelist())]
    if os.name == "nt":
        assert e == g                     # orden NTFS (la versión anterior corría así en Windows)
    assert sorted(e) == sorted(g)


def test_stock_act_borra_la_carpeta_descomprimida_antigua(zip_falso, tmp_path):
    repo = tmp_path / "repo"
    (repo / "public" / "data").mkdir(parents=True)
    (repo / "public" / "data" / "x.json").write_text("[]")
    (repo / ".sync").write_text("1")
    (tmp_path / "repo.tmp").mkdir()
    r = sa.consultar_flujo_congreso_stock_act("AAPL", repo_dir=str(repo))
    assert r["disponible"] is True
    assert not (repo / "public").exists() and not (repo / ".sync").exists() and not (tmp_path / "repo.tmp").exists()
    assert (repo / sa.ARCHIVO_ACTUAL).exists()


def test_stock_act_cache_vigente_no_descarga_y_vencida_si(zip_falso, tmp_path):
    _, descargas = zip_falso
    repo = str(tmp_path / "r")
    for _ in range(3):
        sa.consultar_flujo_congreso_stock_act("AAPL", repo_dir=repo)
    assert len(descargas) == 1
    sa.sincronizar_repo(repo, max_edad_horas=0)
    assert len(descargas) == 2
    assert len([n for n in os.listdir(repo) if n.startswith("indice-")]) == 1     # el índice viejo se borró


def test_stock_act_indice_corrupto_se_reconstruye(zip_falso, tmp_path):
    _, descargas = zip_falso
    repo = str(tmp_path / "r")
    base = sa.consultar_flujo_congreso_stock_act("AAPL", repo_dir=repo)
    actual = json.load(open(os.path.join(repo, sa.ARCHIVO_ACTUAL)))
    shard = os.path.join(repo, actual["carpeta"], f"s{sa._shard('AAPL'):02d}.json.gz")
    with open(shard, "wb") as f:
        f.write(b"roto")
    assert sa.consultar_flujo_congreso_stock_act("AAPL", repo_dir=repo) == base
    assert len(descargas) == 2
    with open(os.path.join(repo, sa.ARCHIVO_ACTUAL), "w") as f:
        f.write("{roto")
    assert sa.consultar_flujo_congreso_stock_act("AAPL", repo_dir=repo) == base
    assert len(descargas) == 3


def test_stock_act_fallo_de_descarga_sin_indice_no_disponible(monkeypatch, tmp_path):
    monkeypatch.setattr(sa, "_descargar_zip", lambda: (_ for _ in ()).throw(OSError("sin red")))
    r = sa.consultar_flujo_congreso_stock_act("AAPL", repo_dir=str(tmp_path / "r"))
    assert r["disponible"] is False and "OSError" in r["motivo"]


# =====================================================================================================================
# Memo de facts XBRL (valuation_floors <-> fair_value) y liberación de memoria
# =====================================================================================================================
def test_memo_facts_una_descarga_por_analisis(monkeypatch):
    from src.levels import valuation_floors as vf
    vf.vaciar_memo_facts()
    n = []
    df = pd.DataFrame({"concept": ["a"], "numeric_value": [1.5]})
    monkeypatch.setattr(vf, "_facts_edgar", lambda t: n.append(t) or df.copy())
    a = vf._facts("nvda")
    a.loc[0, "numeric_value"] = 99.0                  # el consumidor muta su copia: no afecta a la siguiente
    b = vf._facts("NVDA")
    assert n == ["nvda"]
    pd.testing.assert_frame_equal(b, df)
    vf._facts("NVDA")                                 # el memo se consumió: tercera llamada descarga
    assert len(n) == 2
    vf.vaciar_memo_facts()
    vf._facts("NVDA")
    assert len(n) == 3
    vf.vaciar_memo_facts()


def test_memo_facts_no_memoriza_errores_y_caduca(monkeypatch):
    from src.levels import valuation_floors as vf
    vf.vaciar_memo_facts()
    n = []

    def falla(t):
        n.append(t)
        raise ConnectionError("x")
    monkeypatch.setattr(vf, "_facts_edgar", falla)
    for _ in range(2):
        with pytest.raises(ConnectionError):
            vf._facts("AAA")
    assert len(n) == 2
    monkeypatch.setattr(vf, "_facts_edgar", lambda t: n.append(t) or pd.DataFrame({"x": [1]}))
    monkeypatch.setattr(vf, "TTL_MEMO_FACTS_S", -1.0)
    vf._facts("AAA")
    vf._facts("AAA")
    assert len(n) == 4
    vf.vaciar_memo_facts()


def test_liberar_memoria_sec_vacia_memos(monkeypatch):
    from src.levels import valuation_floors as vf
    monkeypatch.setattr(vf, "_facts_edgar", lambda t: pd.DataFrame({"x": [1]}))
    vf._facts("AAA")
    assert vf._memo_facts
    r = se.liberar_memoria_sec()
    assert not vf._memo_facts and isinstance(r["lru_vaciadas"], int) and isinstance(r["gc"], int)


# =====================================================================================================================
# main: modo nube sin 13F ni STOCK Act por defecto
# =====================================================================================================================
def _sec_falsa(monkeypatch, llamadas):
    import src.data.sec_edgar as sem
    import src.data.stock_act as sam
    monkeypatch.setattr(sem, "compras_insiders", lambda t: llamadas.append("form4") or (pd.DataFrame(), {"valor_usd": 0.0}))
    monkeypatch.setattr(sem, "obtener_13f_ticker", lambda t: llamadas.append("13f") or pd.DataFrame())
    monkeypatch.setattr(sam, "consultar_flujo_congreso_stock_act", lambda t: llamadas.append("stock") or {})


def test_nube_no_lanza_13f_ni_stock_act(monkeypatch):
    import main
    llamadas = []
    _sec_falsa(monkeypatch, llamadas)
    monkeypatch.setenv("PORT", "10000")
    monkeypatch.delenv("NIVELES_NUBE_SEC_COMPLETO", raising=False)
    p = main._lanzar_consultas_sec("AAA")
    p["form4"].result()
    assert set(p) == {"form4"} and llamadas == ["form4"]
    monkeypatch.setenv("NIVELES_NUBE_SEC_COMPLETO", "1")
    assert set(main._lanzar_consultas_sec("AAA")) == {"form4", "13f", "stock_act"}
    monkeypatch.delenv("PORT")
    monkeypatch.delenv("NIVELES_NUBE_SEC_COMPLETO")
    assert main.consultas_sec_activas() == (True, True)


def test_nube_analisis_avisa_y_excluye_13f_y_stock_act(monkeypatch, df_sintetico):
    import main
    from test_main_fixes import _simular
    _simular(monkeypatch, df_sintetico)
    liberada = []
    monkeypatch.setattr(se, "liberar_memoria_sec", lambda: liberada.append(1) or {})
    monkeypatch.setenv("PORT", "10000")
    monkeypatch.delenv("NIVELES_NUBE_SEC_COMPLETO", raising=False)
    res = main.analizar_ticker("AAA", 1000, verbose=False, backtest=False, valor_justo=False)
    assert main.AVISO_NUBE_SEC in res["avisos"]
    assert res["r13f"] is None and res["respaldo13f"]["n_con_posicion"] is None
    assert res["stock_act"]["disponible"] is False and res["stock_act"]["pts"] is None
    assert res["respaldo13f"]["compras_form4_usd"] == 250_000.0        # Form 4 sí se consulta
    assert not any(e.startswith(("13f", "stock_act")) for e in res["errores"])
    assert liberada == [1]


def test_local_sin_cambios(monkeypatch, df_sintetico):
    import main
    from test_main_fixes import _simular
    _simular(monkeypatch, df_sintetico)
    monkeypatch.delenv("PORT", raising=False)
    res = main.analizar_ticker("AAA", 1000, verbose=False, backtest=False, valor_justo=False)
    assert main.AVISO_NUBE_SEC not in res["avisos"]
    assert res["r13f"] is not None and res["stock_act"]["pts"] == 7.5
