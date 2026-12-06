"""Validaciones estaticas (sin red) del instalador de Inno Setup, del workflow de release y del README.

Si hay un ``ISCC.exe`` disponible (variable ``NIVELES_ISCC`` o instalacion estandar de Inno Setup 6) se compila ademas
el ``.iss`` contra una carpeta ``dist`` falsa en un directorio temporal; si no, esa prueba se omite.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ISS = os.path.join(RAIZ, "installer", "NivelesInstitucionales.iss")
HUMO = os.path.join(RAIZ, "installer", "humo_health.ps1")
WORKFLOW = os.path.join(RAIZ, ".github", "workflows", "release-windows.yml")
README = os.path.join(RAIZ, "README.md")
VERSION_PY = os.path.join(RAIZ, "src", "__version__.py")

APP_ID = "{5A9A13BC-4077-46F3-A474-A350A2AB87EC}"
EXE = "NivelesInstitucionales.exe"
SETUP_FIJO = "NivelesInstitucionales-Setup.exe"
URL_ESTABLE = ("https://github.com/intidie/niveles-compra-institucional/releases/latest/download/"
               + SETUP_FIJO)


def _leer(ruta: str) -> str:
    with open(ruta, encoding="utf-8-sig") as f:
        return f.read()


@pytest.fixture(scope="module")
def iss() -> str:
    return _leer(ISS)


@pytest.fixture(scope="module")
def wf_texto() -> str:
    return _leer(WORKFLOW)


@pytest.fixture(scope="module")
def wf(wf_texto):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(wf_texto)


def _seccion(iss: str, nombre: str) -> str:
    m = re.search(r"^\[" + re.escape(nombre) + r"\]\s*$(.*?)(?=^\[[A-Za-z]+\]\s*$|\Z)", iss, re.M | re.S)
    assert m, f"falta la seccion [{nombre}]"
    return m.group(1)


def _directivas(iss: str) -> dict[str, str]:
    out = {}
    for linea in _seccion(iss, "Setup").splitlines():
        linea = linea.strip()
        if linea and not linea.startswith((";", "#")) and "=" in linea:
            k, v = linea.split("=", 1)
            out[k.strip()] = v.strip()
    return out


# --------------------------------------------------------------------------------------------- .iss

def test_iss_utf8_con_bom():
    # Inno Setup solo interpreta como UTF-8 (tildes de los mensajes) los scripts con BOM.
    with open(ISS, "rb") as f:
        assert f.read(3) == b"\xef\xbb\xbf"


def test_iss_appid_fijo_y_privilegios(iss):
    d = _directivas(iss)
    assert f'#define MyAppId "{APP_ID}"' in iss
    assert d["AppId"] == "{{#MyAppId}"  # "{{" escapa la llave del GUID
    assert d["PrivilegesRequired"] == "lowest"
    assert d["DefaultDirName"] == r"{localappdata}\Programs\{#MyAppName}"
    assert '#define MyAppName "Niveles Institucionales"' in iss
    assert d["DisableDirPage"] == "no"
    assert d["Uninstallable"] == "yes" and d["CreateUninstallRegKey"] == "yes"


def test_iss_rutas_y_nombres_del_contrato(iss):
    d = _directivas(iss)
    assert f'#define MyAppExeName "{EXE}"' in iss
    assert r'"..\dist\NivelesInstitucionales"' in iss  # entrada: salida de build_nuitka.py
    assert r'"..\dist\installer"' in iss  # salida del instalador
    assert d["OutputDir"] == "{#OutDir}"
    assert d["OutputBaseFilename"] == "NivelesInstitucionales-Setup-{#MyAppVersion}"
    assert r"..\src\__version__.py" in iss  # version por defecto (el workflow pasa /DMyAppVersion=)
    assert r"..\assets\icon.ico" in iss and "#if FileExists(" in iss  # icono opcional


def test_iss_compresion_cierre_e_idiomas(iss):
    d = _directivas(iss)
    assert d["Compression"].startswith("lzma2")
    assert d["SolidCompression"] == "yes"
    assert d["CloseApplications"] == "yes"
    assert "IsAppRunning" in iss and "function InitializeSetup" in iss
    idiomas = _seccion(iss, "Languages")
    assert "Spanish.isl" in idiomas and "Default.isl" in idiomas
    assert d["ShowLanguageDialog"] == "yes"


def test_iss_accesos_y_lanzar_al_terminar(iss):
    tarea = next(linea for linea in _seccion(iss, "Tasks").splitlines() if linea.startswith('Name: "desktopicon"'))
    assert "unchecked" not in tarea  # marcada por defecto
    iconos = _seccion(iss, "Icons")
    assert r"{autoprograms}\{#MyAppName}" in iconos
    assert r"{autodesktop}\{#MyAppName}" in iconos and "Tasks: desktopicon" in iconos
    assert iconos.count(r"{app}\{#MyAppExeName}") == 2
    run = _seccion(iss, "Run")
    assert "postinstall" in run and "skipifsilent" in run


def test_iss_no_borra_datos_de_usuario_por_defecto(iss):
    borrar = _seccion(iss, "UninstallDelete")
    assert "{userappdata}" not in borrar and "{localappdata}" not in borrar
    assert "DeleteUserData := False" in iss
    assert "Check.Checked := False" in iss  # casilla "Eliminar tambien mis datos" desmarcada
    assert "/DELETEUSERDATA" in iss  # equivalente explicito en modo silencioso
    assert '#define MyAppDataDirName "NivelesInstitucionales"' in iss


def test_iss_carpeta_de_datos_coincide_con_userdata():
    texto = _leer(os.path.join(RAIZ, "src", "reporting", "userdata.py"))
    assert re.search(r'^NOMBRE_APP\s*=\s*"NivelesInstitucionales"', texto, re.M)


def test_iss_comprueba_webview2(iss):
    assert "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" in iss  # GUID de cliente del WebView2 Runtime
    assert "developer.microsoft.com/microsoft-edge/webview2" in iss


def test_version_unica_semver():
    m = re.search(r'^__version__\s*=\s*["\'](\d+\.\d+\.\d+)["\']', _leer(VERSION_PY), re.M)
    assert m, "src/__version__.py debe definir __version__ = \"X.Y.Z\""


# ----------------------------------------------------------------------------------------- workflow

def test_workflow_disparadores_y_timeout(wf):
    on = wf.get("on", wf.get(True))  # PyYAML 1.1 interpreta la clave "on" como True
    assert on["push"]["tags"] == ["v*"]
    assert "workflow_dispatch" in on
    job = wf["jobs"]["build-windows"]
    assert job["runs-on"] == "windows-latest"
    assert job["timeout-minutes"] >= 90
    assert job["permissions"] == {"contents": "write"}


def _pasos(wf):
    return wf["jobs"]["build-windows"]["steps"]


def test_workflow_actions_fijadas_por_sha(wf):
    usos = [p["uses"] for p in _pasos(wf) if "uses" in p]
    assert usos
    for u in usos:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", u), f"action sin fijar por SHA: {u}"


def test_workflow_sin_pyinstaller_ni_secretos(wf_texto):
    assert "pyinstaller" not in wf_texto.lower()
    assert "build.spec" not in wf_texto
    assert "secrets." not in wf_texto


def test_workflow_verifica_version(wf):
    paso = next(p for p in _pasos(wf) if p.get("id") == "version")
    assert "src/__version__.py" in paso["run"]
    assert "GITHUB_REF_NAME" in paso["run"] and "throw" in paso["run"]
    nombres = [p.get("name", "") for p in _pasos(wf)]
    i_version = nombres.index(paso["name"])
    i_nuitka = next(i for i, p in enumerate(_pasos(wf)) if "build_nuitka.py" in p.get("run", ""))
    assert i_version < i_nuitka  # falla antes de la compilacion larga


def test_workflow_tests_nuitka_y_cache(wf, wf_texto):
    runs = [p.get("run", "") for p in _pasos(wf)]
    assert any("pip install -r requirements-build.txt" in r for r in runs)
    assert any("pytest" in r for r in runs)
    assert any("python build_nuitka.py" in r for r in runs)
    assert "NUITKA_CACHE_DIR" in wf_texto
    usos = [p.get("uses", "") for p in _pasos(wf)]
    assert any(u.startswith("actions/cache/restore@") for u in usos)
    assert any(u.startswith("actions/cache/save@") for u in usos)
    setup_py = next(p for p in _pasos(wf) if p.get("uses", "").startswith("actions/setup-python@"))
    assert str(setup_py["with"]["python-version"]) == "3.12" and setup_py["with"]["cache"] == "pip"


def test_workflow_iscc_y_humo_del_instalador(wf_texto):
    assert "choco install innosetup" in wf_texto
    assert "installer\\NivelesInstitucionales.iss" in wf_texto and "/DMyAppVersion=" in wf_texto
    for marca in ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/DIR=", "!desktopicon", "unins000.exe", "humo_health.ps1"):
        assert marca in wf_texto, marca
    assert wf_texto.count("humo_health.ps1") >= 2  # exe compilado y exe instalado
    assert os.path.isfile(HUMO)
    humo = _leer(HUMO)
    assert "/health" in humo and "$env:PORT" in humo


def test_workflow_publica_los_dos_nombres(wf):
    pub = next(p for p in _pasos(wf) if p.get("uses", "").startswith("softprops/action-gh-release@"))
    assert pub["if"] == "startsWith(github.ref, 'refs/tags/v')"
    archivos = pub["with"]["files"]
    assert "NivelesInstitucionales-Setup-${{ steps.version.outputs.version }}.exe" in archivos
    assert f"dist/installer/{SETUP_FIJO}" in archivos.splitlines()
    assert str(pub["with"]["make_latest"]).lower() == "true"


# ------------------------------------------------------------------------------------------- README

def test_readme_descarga_directa_del_instalador():
    texto = _leer(README)
    primera = texto.split("\n## ", 1)[0]
    assert URL_ESTABLE in primera  # boton arriba -> instalador mas reciente
    assert "pyinstaller" not in texto.lower()
    assert "SmartScreen" in texto and "Ejecutar de todas formas" in texto
    assert "solo para quien ejecuta desde el código" in texto.lower()


# ------------------------------------------------------------------------- compilacion real (opcional)

def _buscar_iscc() -> str | None:
    candidatos = [os.environ.get("NIVELES_ISCC", "")]
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            candidatos.append(os.path.join(base, "Inno Setup 6", "ISCC.exe"))
            candidatos.append(os.path.join(base, "Programs", "Inno Setup 6", "ISCC.exe"))
    candidatos.append(shutil.which("iscc") or "")
    return next((c for c in candidatos if c and os.path.isfile(c)), None)


@pytest.mark.skipif(sys.platform != "win32", reason="Inno Setup solo en Windows")
def test_iss_compila_contra_dist_falso(tmp_path):
    iscc = _buscar_iscc()
    if not iscc:
        pytest.skip("ISCC.exe no disponible (define NIVELES_ISCC para activar esta prueba)")
    dist = tmp_path / "dist" / "NivelesInstitucionales"
    (dist / "sub").mkdir(parents=True)
    (dist / EXE).write_bytes(b"MZ prueba")  # Inno Setup no valida el contenido de los archivos
    (dist / "sub" / "dato.txt").write_text("x", encoding="utf-8")
    salida = tmp_path / "out"
    r = subprocess.run([iscc, "/Q", "/DMyAppVersion=9.9.9", f"/DDistDir={dist}", f"/DOutDir={salida}", ISS],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (salida / "NivelesInstitucionales-Setup-9.9.9.exe").is_file()
