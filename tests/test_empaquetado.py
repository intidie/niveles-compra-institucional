"""Empaquetado (Nuitka standalone / PyInstaller / codigo fuente): deteccion de modo, rutas de recursos y de datos de
usuario, que ningun modulo escriba junto a ``__file__`` cuando esta empaquetado, version unica y build_nuitka.py.
Sin red y sin compilar nada."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import types

import pytest

from src.reporting import userdata

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _sin_empaquetar(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.delattr(userdata, "__compiled__", raising=False)


def _nuitka(monkeypatch, containing_dir, standalone=True, onefile=False):
    _sin_empaquetar(monkeypatch)
    info = types.SimpleNamespace(standalone=standalone, onefile=onefile, containing_dir=str(containing_dir),
                                 main="app_ui", original_argv0=None)
    monkeypatch.setattr(userdata, "__compiled__", info, raising=False)
    return info


def _cargar_build():
    spec = importlib.util.spec_from_file_location("build_nuitka_t", os.path.join(RAIZ, "build_nuitka.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------------------------------------------------
# Deteccion de modo y raiz de recursos
# ---------------------------------------------------------------------------------------------------------------------
def test_modo_codigo_fuente(monkeypatch):
    _sin_empaquetar(monkeypatch)
    assert userdata.modo_empaquetado() is None
    assert not userdata.congelado()
    assert os.path.normcase(userdata.raiz_recursos()) == os.path.normcase(RAIZ)
    assert os.path.isfile(userdata.recurso("watchlist.csv"))


def test_modo_pyinstaller(monkeypatch, tmp_path):
    _sin_empaquetar(monkeypatch)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert userdata.modo_empaquetado() == "pyinstaller"
    assert userdata.congelado()
    assert userdata.recurso("static", "x.js") == os.path.join(str(tmp_path), "static", "x.js")


def test_modo_nuitka_standalone(monkeypatch, tmp_path):
    _nuitka(monkeypatch, tmp_path)
    assert userdata.modo_empaquetado() == "nuitka"
    assert userdata.congelado()
    assert userdata.raiz_recursos() == str(tmp_path)
    assert userdata.recurso("src", "validation", "pesos_calibrados.json") == \
        os.path.join(str(tmp_path), "src", "validation", "pesos_calibrados.json")


def test_modo_nuitka_onefile_tambien_es_empaquetado(monkeypatch, tmp_path):
    _nuitka(monkeypatch, tmp_path, standalone=False, onefile=True)
    assert userdata.modo_empaquetado() == "nuitka"


def test_nuitka_acelerado_no_standalone_usa_el_repo(monkeypatch, tmp_path):
    """``python -m nuitka app_ui.py`` sin --standalone: corre junto al codigo, los recursos son los del repo."""
    _nuitka(monkeypatch, tmp_path, standalone=False)
    assert userdata.modo_empaquetado() is None
    assert os.path.normcase(userdata.raiz_recursos()) == os.path.normcase(RAIZ)


def test_nuitka_sin_containing_dir_usa_carpeta_del_exe(monkeypatch, tmp_path):
    _sin_empaquetar(monkeypatch)
    monkeypatch.setattr(userdata, "__compiled__", types.SimpleNamespace(standalone=True), raising=False)
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "NivelesInstitucionales.exe")])
    assert userdata.raiz_recursos() == str(tmp_path)


def test_otro_congelador_usa_carpeta_del_ejecutable(monkeypatch, tmp_path):
    _sin_empaquetar(monkeypatch)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "app.exe"))
    assert userdata.modo_empaquetado() == "congelado"
    assert userdata.raiz_recursos() == str(tmp_path)


# ---------------------------------------------------------------------------------------------------------------------
# Datos de usuario y caches: siempre fuera de la carpeta del programa
# ---------------------------------------------------------------------------------------------------------------------
def _entorno_windows(monkeypatch, tmp_path):
    for v in ("NIVELES_DATA_DIR", "NIVELES_CACHE_DIR", "PORT"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))


def test_directorios_windows_en_appdata(monkeypatch, tmp_path):
    _entorno_windows(monkeypatch, tmp_path)
    assert userdata.directorio_datos() == os.path.join(str(tmp_path / "Roaming"), "NivelesInstitucionales")
    assert userdata.directorio_cache() == os.path.join(str(tmp_path / "Local"), "NivelesInstitucionales", "cache")


def test_directorio_cache_variables_y_nube(monkeypatch, tmp_path):
    _entorno_windows(monkeypatch, tmp_path)
    monkeypatch.setenv("NIVELES_DATA_DIR", str(tmp_path / "d"))
    assert userdata.directorio_cache() == os.path.join(str(tmp_path / "d"), "cache")
    monkeypatch.setenv("NIVELES_CACHE_DIR", str(tmp_path / "c"))
    assert userdata.directorio_cache() == str(tmp_path / "c")
    monkeypatch.delenv("NIVELES_CACHE_DIR")
    monkeypatch.delenv("NIVELES_DATA_DIR")
    monkeypatch.setenv("PORT", "8080")
    assert userdata.directorio_cache().startswith(os.path.join(__import__("tempfile").gettempdir(),
                                                               "NivelesInstitucionales"))


def test_directorio_cache_linux(monkeypatch, tmp_path):
    for v in ("NIVELES_DATA_DIR", "NIVELES_CACHE_DIR", "PORT"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert userdata.directorio_cache() == os.path.join(str(tmp_path / "xdg"), "NivelesInstitucionales")


def test_dir_cache_modulo_codigo_vs_empaquetado(monkeypatch, tmp_path):
    archivo = os.path.join(RAIZ, "src", "data", "stock_act.py")
    _sin_empaquetar(monkeypatch)
    assert userdata.dir_cache_modulo(archivo, "x") == os.path.join(RAIZ, "src", "data", "_cache", "x")
    _nuitka(monkeypatch, tmp_path / "Program Files" / "NivelesInstitucionales")
    monkeypatch.setenv("NIVELES_CACHE_DIR", str(tmp_path / "cache"))
    assert userdata.dir_cache_modulo(archivo, "x") == os.path.join(str(tmp_path / "cache"), "x")


def test_exporter_empaquetado_escribe_en_datos_de_usuario(monkeypatch, tmp_path):
    from src.reporting import exporter
    _nuitka(monkeypatch, tmp_path / "prog")
    monkeypatch.setenv("NIVELES_DATA_DIR", str(tmp_path / "datos"))
    monkeypatch.chdir(tmp_path)
    assert exporter.directorio_salida() == os.path.join(str(tmp_path / "datos"), "resultados")
    assert not (tmp_path / "resultados").exists()
    assert exporter.directorio_salida(str(tmp_path / "otro")) == str(tmp_path / "otro")


def test_exporter_codigo_fuente_sigue_en_resultados_relativo(monkeypatch, tmp_path):
    from src.reporting import exporter
    _sin_empaquetar(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert exporter.directorio_salida() == "resultados"


_SONDA = r"""
import json, os, sys
sys.frozen = True
sys._MEIPASS = sys.argv[1]
sys.path.insert(0, sys.argv[2])
os.environ["MPLBACKEND"] = "Agg"
from src.reporting import userdata, cache_local, exporter
from src.data import stock_act
from src.validation import backtest_ranges as br, case_studies as cs, regimen_backtest as rb, scoring
from src.levels import regimen as rg, fair_value as fv
import app_ui
rutas = {
    "stock_act": stock_act.REPO_DIR_DEFAULT,
    "backtest_cache": br.CACHE_DIR,
    "case_studies_13f": cs.RUTA_13F,
    "regimen_cache": rb.CACHE_REG,
    "scoring_cache": scoring.CACHE,
    "benchmark": rg._ruta_cache_bench("^GSPC"),
    "cache_local": cache_local.CacheLocal().ruta,
    "exporter": os.path.abspath(exporter.directorio_salida()),
    "nicegui_storage": os.environ.get("NICEGUI_STORAGE_PATH"),
}
print(json.dumps({"rutas": rutas, "congelado": userdata.congelado(), "version_codigo": fv.VERSION_CODIGO,
                  "raiz": userdata.raiz_recursos(), "static": app_ui.DIR_STATIC}))
"""


def test_empaquetado_ningun_modulo_escribe_junto_al_codigo(tmp_path):
    """Proceso aparte simulando el exe (sys.frozen): TODAS las rutas de escritura quedan bajo los directorios de
    usuario y ninguna dentro del repo ni de la carpeta del programa (que en Program Files es de solo lectura)."""
    prog = tmp_path / "Program Files" / "NivelesInstitucionales"
    prog.mkdir(parents=True)
    usuario = tmp_path / "usuario"
    env = {k: v for k, v in os.environ.items() if k not in ("PORT", "NIVELES_CACHE_DIR", "NICEGUI_STORAGE_PATH")}
    env["NIVELES_DATA_DIR"] = str(usuario)
    env["APP_UI_NATIVE"] = "0"
    sonda = tmp_path / "sonda.py"
    sonda.write_text(_SONDA, encoding="utf-8")
    r = subprocess.run([sys.executable, str(sonda), str(prog), RAIZ], capture_output=True, text=True, env=env,
                       cwd=str(prog), timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]
    datos = json.loads(r.stdout.strip().splitlines()[-1])
    assert datos["congelado"] is True
    assert datos["raiz"] == str(prog)
    assert datos["static"] == os.path.join(str(prog), "static")
    base = os.path.normcase(str(usuario))
    for nombre, ruta in datos["rutas"].items():
        assert ruta, nombre
        r_n = os.path.normcase(os.path.abspath(ruta))
        assert r_n.startswith(base), (nombre, ruta)
        assert not r_n.startswith(os.path.normcase(RAIZ)), (nombre, ruta)
        assert not r_n.startswith(os.path.normcase(str(prog))), (nombre, ruta)
    assert list(prog.iterdir()) == [], "no debe crearse nada en la carpeta del programa"


def test_version_cache_valor_justo_sin_fuente_usa_version_app(monkeypatch, tmp_path):
    """Empaquetado no hay .py: la version del cache del valor justo incorpora la de la app (invalida al actualizar)."""
    from src.levels import fair_value as fv
    assert fv._version_codigo().startswith("fv-esc-1-")
    monkeypatch.setattr(fv, "__file__", str(tmp_path / "no_existe.py"))
    assert fv._version_codigo() == "fv-esc-1-app" + userdata_version()


def test_codigo_fuente_mantiene_caches_historicas():
    """Desde codigo fuente las caches de los scripts de validacion siguen en src/*/_cache (no cambia el flujo dev)."""
    from src.data import stock_act
    from src.validation import backtest_ranges as br
    assert os.path.normcase(br.CACHE_DIR) == os.path.normcase(os.path.join(RAIZ, "src", "validation", "_cache"))
    assert os.path.normcase(stock_act.REPO_DIR_DEFAULT) == os.path.normcase(
        os.path.join(RAIZ, "src", "data", "_cache", "congress-trading-monitor"))


# ---------------------------------------------------------------------------------------------------------------------
# app_ui: arranque empaquetado
# ---------------------------------------------------------------------------------------------------------------------
def test_preparar_entorno_empaquetado(monkeypatch, tmp_path):
    import app_ui
    env: dict = {}
    _sin_empaquetar(monkeypatch)
    app_ui.preparar_entorno_empaquetado(env)
    assert env == {}
    _nuitka(monkeypatch, tmp_path / "prog")
    monkeypatch.setenv("NIVELES_DATA_DIR", str(tmp_path / "datos"))
    app_ui.preparar_entorno_empaquetado(env)
    assert env["NICEGUI_STORAGE_PATH"] == os.path.join(str(tmp_path / "datos"), "nicegui")
    env2 = {"NICEGUI_STORAGE_PATH": "x"}
    app_ui.preparar_entorno_empaquetado(env2)
    assert env2["NICEGUI_STORAGE_PATH"] == "x"


def test_log_empaquetado_rota_y_no_falla(tmp_path, monkeypatch):
    import app_ui
    f = app_ui.abrir_log_empaquetado(str(tmp_path / "logs"))
    f.write("hola\n")
    f.close()
    ruta = tmp_path / "logs" / "app.log"
    assert ruta.read_text(encoding="utf-8") == "hola\n"
    monkeypatch.setattr(app_ui, "LOG_MAX_BYTES", 2)
    app_ui.abrir_log_empaquetado(str(tmp_path / "logs")).close()
    assert (tmp_path / "logs" / "app.log.1").exists()
    bloqueo = tmp_path / "es_un_archivo"
    bloqueo.write_text("x")
    g = app_ui.abrir_log_empaquetado(str(bloqueo / "sub"))   # no se puede crear: cae a devnull sin lanzar
    g.write("x")
    g.close()


def test_config_ejecucion_port_es_servidor_sin_ventana():
    """Contrato de la prueba de humo: con PORT el exe arranca como servidor (sin ventana nativa)."""
    import app_ui
    cfg = app_ui.config_ejecucion({"PORT": "8123"}, pywebview_ok=True)
    assert cfg["native"] is False and cfg["port"] == 8123 and cfg["show"] is False
    cfg = app_ui.config_ejecucion({}, pywebview_ok=True)
    assert cfg["native"] is True and cfg["host"] == "127.0.0.1"


def test_health_contrato():
    import app_ui
    assert app_ui.health() == {"status": "ok"}


# ---------------------------------------------------------------------------------------------------------------------
# Version unica y build_nuitka.py
# ---------------------------------------------------------------------------------------------------------------------
def userdata_version() -> str:
    from src.__version__ import __version__
    return __version__


def test_version_unica():
    v = userdata_version()
    assert re.fullmatch(r"\d+\.\d+\.\d+", v)
    b = _cargar_build()
    assert b.leer_version() == v
    assert b.version_windows(v) == v + ".0"
    assert b.version_windows("2.1.0rc1") == "2.1.0.0"


def test_icono_existe_y_es_ico_valido():
    ruta = os.path.join(RAIZ, "assets", "icon.ico")
    with open(ruta, "rb") as f:
        cab = f.read(6)
    assert cab[:4] == b"\x00\x00\x01\x00" and int.from_bytes(cab[4:6], "little") >= 4
    assert os.path.getsize(ruta) < 64 * 1024


def test_generar_icono(tmp_path):
    b = _cargar_build()
    ruta = b.generar_icono(str(tmp_path / "i.ico"), tamanos=(16, 32))
    with open(ruta, "rb") as f:
        data = f.read()
    assert data[:6] == b"\x00\x00\x01\x00\x02\x00"
    assert b"\x89PNG" in data


def test_opciones_nuitka_contrato(tmp_path):
    b = _cargar_build()
    op = b.opciones_nuitka(str(tmp_path), "2.0.0", compilador=["--mingw64"])
    assert op[1:4] == ["-m", "nuitka", "app_ui.py"]
    for o in ("--standalone", "--assume-yes-for-downloads", "--windows-console-mode=disable",
              "--product-name=Niveles Institucionales", "--product-version=2.0.0.0",
              "--file-version=2.0.0.0", "--output-filename=NivelesInstitucionales.exe", "--mingw64",
              "--include-package=src", "--include-module=main", "--lto=no", "--include-package-data=nicegui",
              "--nofollow-import-to=numba", "--nofollow-import-to=pytest", "--nofollow-import-to=plotly"):
        assert o in op, o
    assert "--onefile" not in op
    assert not any(o.startswith("--nofollow-import-to=matplotlib") and o.count(".") == 0 for o in op), \
        "matplotlib se usa en tiempo de ejecucion (charts.py)"
    datos = [o for o in op if o.startswith("--include-data")]
    for rel in ("watchlist.csv", "docs/METODOLOGIA.md", "src/validation/pesos_calibrados.json",
                "src/validation/resultados_regimen.json"):
        assert any(o.endswith("=" + rel) for o in datos), rel
    assert any(o.endswith("=static") for o in datos)
    assert not any("fixtures" in o or "tests" + os.sep in o for o in datos)
    for o in datos:   # todas las rutas de origen existen en el repo
        origen = o.split("=", 1)[1].rsplit("=", 1)[0]
        assert os.path.exists(origen), origen


def test_opcion_compilador():
    b = _cargar_build()
    assert b.opcion_compilador({}, msvc=True) == ["--msvc=latest"]
    assert b.opcion_compilador({}, msvc=False) == ["--mingw64"]
    assert b.opcion_compilador({"NUITKA_COMPILADOR": "MinGW64"}, msvc=True) == ["--mingw64"]
    assert b.opcion_compilador({"NUITKA_COMPILADOR": "msvc"}, msvc=False) == ["--msvc=latest"]
    with pytest.raises(ValueError):
        b.opcion_compilador({"NUITKA_COMPILADOR": "tcc"})


def test_recursos_del_build_existen():
    b = _cargar_build()
    b.verificar_recursos()   # lanza SystemExit si falta alguno
    # los recursos que la app pide con userdata.recurso() estan todos en la lista de datos del build
    with open(os.path.join(RAIZ, "app_ui.py"), encoding="utf-8") as f:
        texto = f.read()
    pedidos = set(re.findall(r'userdata\.recurso\(([^)]*)\)', texto))
    rels = {"/".join(re.findall(r'"([^"]+)"', p)) for p in pedidos}
    rels.discard("src/levels/fair_value_ip.py")   # solo se usa su mtime (tolera que no exista empaquetado)
    incluidos = set(b.DATOS_ARCHIVOS) | set(b.DATOS_DIRS)
    assert rels <= incluidos, rels - incluidos


def test_build_spec_pyinstaller_usa_el_lanzador_ligero():
    ruta = os.path.join(RAIZ, "build.spec")
    with open(ruta, encoding="utf-8") as f:
        spec = f.read()
    compile(spec, "build.spec", "exec")
    assert '"lanzador.py"' in spec and '"static"' in spec and "icon.ico" in spec


def test_lanzador_no_importa_la_app_en_procesos_hijos():
    """El lanzador solo importa app_ui dentro de ``if __name__ == "__main__"``: un hijo de multiprocessing (spawn) lo
    ejecuta como ``__mp_main__`` y no paga la importacion de toda la app (ventana nativa mas rapida)."""
    import ast
    with open(os.path.join(RAIZ, "lanzador.py"), encoding="utf-8") as f:
        arbol = ast.parse(f.read())
    nivel_superior = [n for n in arbol.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    nombres = {a.name for n in nivel_superior for a in n.names}
    assert nombres == {"multiprocessing"}


def test_gitignore_salidas_de_compilacion():
    with open(os.path.join(RAIZ, ".gitignore"), encoding="utf-8-sig") as f:
        lineas = {linea.strip() for linea in f}
    for patron in ("dist/", "build/", "*.build/", "*.dist/"):
        assert patron in lineas, patron


def test_autotest_empaquetado_desde_codigo(tmp_path):
    """El autodiagnostico que se ejecuta contra el exe (NIVELES_AUTOTEST) pasa tambien desde codigo fuente, incluido el
    savefig de matplotlib con backend Agg."""
    import app_ui
    salida = tmp_path / "autotest.json"
    ok = app_ui.autotest_empaquetado(str(salida), dir_tmp=str(tmp_path))
    datos = json.loads(salida.read_text(encoding="utf-8"))
    assert ok, {k: v for k, v in datos["checks"].items() if not v.startswith("ok")}
    assert datos["checks"]["matplotlib Agg savefig"].lower().startswith("ok: agg")
    assert (tmp_path / "autotest.png").stat().st_size > 100
    assert datos["version"] == userdata_version()
