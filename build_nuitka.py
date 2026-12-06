"""Compila la app de escritorio con Nuitka (standalone, sin consola) -> dist/NivelesInstitucionales/NivelesInstitucionales.exe

Uso (desde la raiz del repo, Python 3.12, ``pip install -r requirements-build.txt``)::

    python build_nuitka.py                       # salida en dist/NivelesInstitucionales
    python build_nuitka.py --salida C:/tmp/out   # otra carpeta de salida (se crea <salida>/NivelesInstitucionales)
    python build_nuitka.py --solo-comando        # imprime el comando de Nuitka sin compilar
    python build_nuitka.py --icono               # solo (re)genera assets/icon.ico

Decisiones (ver tambien el docstring de ``opciones_nuitka``):

* ``--standalone`` y NO ``--onefile``: el instalador de Inno Setup ya empaqueta la carpeta; standalone arranca mas rapido
  (no hay extraccion a %TEMP%), NiceGUI nativo relanza el exe con multiprocessing para abrir la ventana pywebview y en
  onefile cada proceso hijo volveria a extraer; ademas da menos falsos positivos de antivirus.
* Compilador: MSVC si esta instalado (runner ``windows-latest`` de GitHub: Visual Studio 2022 viene preinstalado; se
  detecta con ``vswhere``) y si no, el MinGW64 que Nuitka descarga solo (``--mingw64`` + ``--assume-yes-for-downloads``,
  se guarda en la cache de Nuitka). Se puede forzar con la variable ``NUITKA_COMPILADOR=msvc|mingw64|zig``.
* La cache de Nuitka (``NUITKA_CACHE_DIR``; por defecto %LOCALAPPDATA%\\Nuitka\\Nuitka\\Cache) guarda el compilador
  descargado, ccache/clcache y los modulos ya compilados: en CI conviene cachear esa carpeta con actions/cache.
* Datos: los recursos del repo se copian JUNTO al exe con la misma estructura relativa que en el repo
  (``userdata.recurso()`` resuelve la raiz con ``__compiled__.containing_dir``). Nada se escribe en esa carpeta en
  tiempo de ejecucion: datos de usuario en %APPDATA%\\NivelesInstitucionales y caches en
  %LOCALAPPDATA%\\NivelesInstitucionales\\cache (``src/reporting/userdata.py``).
* Version unica: ``src/__version__.py`` (la lee tambien el instalador).
"""
from __future__ import annotations

import argparse
import glob
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import zlib

RAIZ = os.path.dirname(os.path.abspath(__file__))
NOMBRE_EXE = "NivelesInstitucionales"
PRODUCTO = "Niveles Institucionales"
DESCRIPCION = "Niveles de compra institucional (screener de largo plazo)"
EMPRESA = "Niveles Institucionales"
ICONO = os.path.join(RAIZ, "assets", "icon.ico")
SCRIPT = "app_ui.py"

# Recursos del repo que la app lee en tiempo de ejecucion (ruta relativa en el repo == ruta relativa junto al exe).
DATOS_DIRS = ["static"]
DATOS_ARCHIVOS = [
    "watchlist.csv",
    "docs/METODOLOGIA.md",
    "docs/GUIA_POST_RESULTADOS.md",
    "src/validation/pesos_calibrados.json",
    "src/validation/resultados_regimen.json",
]
OBLIGATORIOS = [
    "static/vendor/lightweight-charts.standalone.production.js",
    "static/charts/grafico_analisis.js",
]

# Paquetes con datos no-Python que hay que copiar (iconos/JS/CSS de NiceGUI -incluido ECharts y Quasar-, JS de
# pywebview, tablas de referencia de edgartools, certificados de certifi y curl_cffi, zonas horarias de yfinance).
PAQUETES_CON_DATOS = ["nicegui", "webview", "edgar", "certifi", "curl_cffi", "yfinance"]
# Paquetes con imports dinamicos/perezosos que el analisis estatico no ve completos.
PAQUETES_COMPLETOS = ["src", "uvicorn"]
MODULOS = ["main", "multiprocessing"]
# Fuera del ejecutable: herramientas de test/compilacion y librerias que la app NO importa en tiempo de ejecucion
# (verificado con ``python -X importtime``): numba/llvmlite los declara smartmoneyconcepts pero su smc.py no los
# importa; plotly ya no se usa; matplotlib SI se usa (src/reporting/charts.py) con backend Agg.
NO_SEGUIR = [
    "tests", "pytest", "_pytest", "py", "pluggy", "hypothesis",
    "numba", "llvmlite", "plotly", "_plotly_utils", "playwright", "IPython", "jupyter_client", "ipykernel", "notebook",
    "tkinter", "_tkinter", "PyInstaller", "nuitka", "setuptools", "pip",
    "matplotlib.tests", "matplotlib.testing", "matplotlib.backends.backend_tkagg", "matplotlib.backends.backend_tkcairo",
    "matplotlib.backends.backend_qtagg", "matplotlib.backends.backend_qt", "matplotlib.backends.backend_wx",
    "matplotlib.backends.backend_wxagg", "matplotlib.backends.backend_gtk3", "matplotlib.backends.backend_gtk4",
    "matplotlib.backends.backend_webagg", "matplotlib.backends.backend_nbagg",
    "numpy.tests", "numpy.testing.tests", "scipy.conftest", "pandas.tests", "pandas.conftest",
    "pyarrow.tests", "PIL.ImageQt", "qtpy", "PyQt5", "PyQt6", "PySide2", "PySide6", "gi",
    # webview.platforms.* NO se toca: el plugin pywebview de Nuitka ya elige solo el backend de Windows (WinForms +
    # WebView2) y aborta si el usuario contradice su decision.
]


# --------------------------------------------------------------------------------------------------------------------
# Version
# --------------------------------------------------------------------------------------------------------------------
def leer_version(ruta: str | None = None) -> str:
    """``__version__`` de ``src/__version__.py`` (sin importar el paquete)."""
    ruta = ruta or os.path.join(RAIZ, "src", "__version__.py")
    with open(ruta, encoding="utf-8") as f:
        m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', f.read(), re.M)
    if not m:
        raise ValueError(f"no se encontro __version__ en {ruta}")
    return m.group(1)


def version_windows(version: str) -> str:
    """Version de 4 enteros para el recurso VERSIONINFO del exe ("2.0.0" -> "2.0.0.0"; "2.1.0rc1" -> "2.1.0.0")."""
    nums = [int(x) for x in re.findall(r"\d+", version.split("+")[0])[:3]]
    nums += [0] * (4 - len(nums))
    return ".".join(str(n) for n in nums[:4])


# --------------------------------------------------------------------------------------------------------------------
# Icono (generado por codigo, sin dependencias: PNG dentro de ICO)
# --------------------------------------------------------------------------------------------------------------------
def _png(ancho: int, alto: int, rgba: bytes) -> bytes:
    def trozo(tipo: bytes, datos: bytes) -> bytes:
        return struct.pack(">I", len(datos)) + tipo + datos + struct.pack(">I", zlib.crc32(tipo + datos) & 0xFFFFFFFF)
    filas = b"".join(b"\x00" + rgba[y * ancho * 4:(y + 1) * ancho * 4] for y in range(alto))
    return (b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", struct.pack(">IIBBBBB", ancho, alto, 8, 6, 0, 0, 0))
            + trozo(b"IDAT", zlib.compress(filas, 9)) + trozo(b"IEND", b""))


def _pintar(n: int) -> bytes:
    """Icono n x n: cuadrado redondeado oscuro, velas verdes ascendentes y una linea de nivel azul (supermuestreo 4x)."""
    fondo, verde, azul = (13, 17, 23), (38, 166, 91), (88, 166, 255)
    ss = 4
    barras = [(0.20, 0.34, 0.52, 0.80), (0.42, 0.56, 0.38, 0.80), (0.64, 0.78, 0.22, 0.80)]  # x0, x1, y0, y1
    nivel_y, nivel_g = 0.62, 0.045
    radio = 0.18
    px = bytearray()
    for y in range(n):
        for x in range(n):
            acc = [0.0, 0.0, 0.0, 0.0]
            for sy in range(ss):
                for sx in range(ss):
                    u, v = (x + (sx + 0.5) / ss) / n, (y + (sy + 0.5) / ss) / n
                    # cuadrado redondeado
                    dx, dy = max(radio - u, 0, u - (1 - radio)), max(radio - v, 0, v - (1 - radio))
                    if math.hypot(dx, dy) > radio:
                        continue
                    col = fondo
                    if any(x0 <= u <= x1 and y0 <= v <= y1 for x0, x1, y0, y1 in barras):
                        col = verde
                    if abs(v - nivel_y) <= nivel_g / 2 and 0.12 <= u <= 0.88:
                        col = azul
                    acc[0] += col[0]
                    acc[1] += col[1]
                    acc[2] += col[2]
                    acc[3] += 255
            k = ss * ss
            a = acc[3] / k
            if a > 0:
                px += bytes((round(acc[0] / (acc[3] / 255)), round(acc[1] / (acc[3] / 255)),
                             round(acc[2] / (acc[3] / 255)), round(a)))
            else:
                px += b"\x00\x00\x00\x00"
    return bytes(px)


def generar_icono(ruta: str = ICONO, tamanos: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)) -> str:
    """Escribe un .ico multi-tamano (entradas PNG, soportadas desde Windows Vista). Pocos KB."""
    imagenes = [_png(t, t, _pintar(t)) for t in tamanos]
    cab = struct.pack("<HHH", 0, 1, len(imagenes))
    offset = 6 + 16 * len(imagenes)
    dirs, datos = b"", b""
    for t, img in zip(tamanos, imagenes):
        dirs += struct.pack("<BBBBHHII", t % 256, t % 256, 0, 0, 1, 32, len(img), offset + len(datos))
        datos += img
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "wb") as f:
        f.write(cab + dirs + datos)
    return ruta


# --------------------------------------------------------------------------------------------------------------------
# Compilador y opciones
# --------------------------------------------------------------------------------------------------------------------
def hay_msvc() -> bool:
    """True si hay Visual Studio con herramientas C++ (vswhere), como en el runner windows-latest."""
    if sys.platform != "win32":
        return False
    vswhere = os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                           "Microsoft Visual Studio", "Installer", "vswhere.exe")
    if not os.path.isfile(vswhere):
        return False
    try:
        r = subprocess.run([vswhere, "-latest", "-products", "*", "-requires",
                            "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
                           capture_output=True, text=True, timeout=60)
        return bool(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def opcion_compilador(env: dict | None = None, msvc: bool | None = None) -> list[str]:
    """``NUITKA_COMPILADOR`` (msvc|mingw64|zig) o, por defecto, MSVC si existe y si no MinGW64 (descarga automatica)."""
    env = os.environ if env is None else env
    forzado = (env.get("NUITKA_COMPILADOR") or "").strip().lower()
    if forzado == "msvc":
        return ["--msvc=latest"]
    if forzado in ("mingw64", "mingw"):
        return ["--mingw64"]
    if forzado == "zig":
        return ["--zig"]
    if forzado:
        raise ValueError(f"NUITKA_COMPILADOR desconocido: {forzado!r} (msvc|mingw64|zig)")
    return ["--msvc=latest"] if (hay_msvc() if msvc is None else msvc) else ["--mingw64"]


def opciones_nuitka(dir_trabajo: str, version: str, compilador: list[str] | None = None,
                    icono: str | None = ICONO, jobs: int | None = None) -> list[str]:
    """Argumentos de ``python -m nuitka`` (funcion pura salvo la deteccion del compilador si no se pasa).

    - plugin ``pywebview`` de Nuitka (siempre activo en Nuitka 4.x, no hace falta ``--enable-plugin``): copia el JS de
      pywebview y solo el backend de la plataforma (WinForms + WebView2 via pythonnet).
    - anti-bloat esta activo por defecto en Nuitka; ademas se cortan pytest/setuptools/IPython/unittest-like via
      ``--noinclude-*-mode=nofollow`` y ``--nofollow-import-to`` (tests, numba, plotly, tkinter...).
    - matplotlib: plugin de Nuitka (automatico); toma el backend de ``MPLBACKEND`` del entorno de compilacion, que
      ``compilar`` fija a ``Agg`` (el unico que usa la app; sin tkinter/Qt).
    - multiprocessing: Nuitka activa su plugin solo; NiceGUI nativo y ``run.cpu_bound`` lo usan (spawn en Windows).
    """
    vwin = version_windows(version)
    op = [
        sys.executable, "-m", "nuitka", SCRIPT,
        "--standalone",
        "--assume-yes-for-downloads",
        "--windows-console-mode=disable",
        f"--output-dir={dir_trabajo}",
        f"--output-filename={NOMBRE_EXE}.exe",
        "--remove-output",
        "--lto=no",  # LTO alarga mucho el enlazado de ~100 MB de modulos; el exe no lo necesita
        f"--product-name={PRODUCTO}",
        f"--company-name={EMPRESA}",
        f"--file-description={DESCRIPCION}",
        f"--product-version={vwin}",
        f"--file-version={vwin}",
        f"--copyright=(c) {time.strftime('%Y')} {EMPRESA}",
        "--noinclude-pytest-mode=nofollow",
        "--noinclude-setuptools-mode=nofollow",
        "--noinclude-IPython-mode=nofollow",
        "--noinclude-dask-mode=nofollow",
        "--noinclude-numba-mode=nofollow",
        "--report=" + os.path.join(dir_trabajo, "nuitka-report.xml"),
    ]
    op += list(compilador if compilador is not None else opcion_compilador())
    if jobs:
        op.append(f"--jobs={int(jobs)}")
    if icono and os.path.isfile(icono):
        op.append(f"--windows-icon-from-ico={icono}")
    for p in PAQUETES_COMPLETOS:
        op.append(f"--include-package={p}")
    for m in MODULOS:
        op.append(f"--include-module={m}")
    for p in PAQUETES_CON_DATOS:
        op.append(f"--include-package-data={p}")
    for d in DATOS_DIRS:
        op.append(f"--include-data-dir={os.path.join(RAIZ, d)}={d}")
    for a in DATOS_ARCHIVOS:
        op.append(f"--include-data-files={os.path.join(RAIZ, *a.split('/'))}={a}")
    for m in NO_SEGUIR:
        op.append(f"--nofollow-import-to={m}")
    return op


def verificar_recursos() -> None:
    faltan = [r for r in OBLIGATORIOS + DATOS_ARCHIVOS if not os.path.isfile(os.path.join(RAIZ, *r.split("/")))]
    faltan += [d for d in DATOS_DIRS if not os.path.isdir(os.path.join(RAIZ, d))]
    if faltan:
        raise SystemExit(f"faltan recursos del repo: {faltan}")


def _carpeta_dist(dir_trabajo: str) -> str:
    """Carpeta ``*.dist`` que deja Nuitka (``app_ui.dist``)."""
    cands = glob.glob(os.path.join(dir_trabajo, "*.dist"))
    if len(cands) != 1:
        raise SystemExit(f"no se encontro una unica carpeta .dist en {dir_trabajo}: {cands}")
    return cands[0]


def tamano_carpeta(ruta: str) -> int:
    total = 0
    for base, _, archivos in os.walk(ruta):
        for a in archivos:
            try:
                total += os.path.getsize(os.path.join(base, a))
            except OSError:
                pass
    return total


def compilar(salida: str, dir_trabajo: str, jobs: int | None = None, solo_comando: bool = False) -> str:
    version = leer_version()
    verificar_recursos()
    if not os.path.isfile(ICONO):
        print(f"[icono] generando {ICONO}")
        generar_icono()
    cmd = opciones_nuitka(dir_trabajo, version, jobs=jobs)
    print("[nuitka] " + " ".join(f'"{c}"' if " " in c else c for c in cmd), flush=True)
    if solo_comando:
        return ""
    shutil.rmtree(os.path.join(dir_trabajo, "app_ui.dist"), ignore_errors=True)
    os.makedirs(dir_trabajo, exist_ok=True)
    t0 = time.time()
    env = dict(os.environ, PYTHONUTF8="1", MPLBACKEND="Agg")
    r = subprocess.run(cmd, cwd=RAIZ, env=env)
    if r.returncode != 0:
        raise SystemExit(f"Nuitka fallo (codigo {r.returncode})")
    origen = _carpeta_dist(dir_trabajo)
    destino = os.path.join(salida, NOMBRE_EXE)
    shutil.rmtree(destino, ignore_errors=True)
    os.makedirs(salida, exist_ok=True)
    shutil.move(origen, destino)
    exe = os.path.join(destino, NOMBRE_EXE + ".exe")
    if not os.path.isfile(exe):
        raise SystemExit(f"no se genero {exe}")
    faltan = [a for a in OBLIGATORIOS + DATOS_ARCHIVOS if not os.path.isfile(os.path.join(destino, *a.split("/")))]
    if faltan:
        raise SystemExit(f"la carpeta compilada no contiene: {faltan}")
    mb = tamano_carpeta(destino) / 1e6
    print(f"[ok] {exe}  version {version}  {mb:.0f} MB  en {(time.time() - t0) / 60:.1f} min", flush=True)
    return exe


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--salida", default=os.path.join(RAIZ, "dist"), help="carpeta de salida (def. dist/)")
    ap.add_argument("--trabajo", default=os.path.join(RAIZ, "build", "nuitka"),
                    help="carpeta de trabajo de Nuitka (def. build/nuitka)")
    ap.add_argument("--jobs", type=int, default=None, help="procesos del compilador C (def. los de Nuitka)")
    ap.add_argument("--solo-comando", action="store_true", help="imprime el comando de Nuitka sin compilar")
    ap.add_argument("--icono", action="store_true", help="solo (re)genera assets/icon.ico")
    a = ap.parse_args(argv)
    if a.icono:
        print(generar_icono())
        return 0
    compilar(os.path.abspath(a.salida), os.path.abspath(a.trabajo), jobs=a.jobs, solo_comando=a.solo_comando)
    return 0


if __name__ == "__main__":
    sys.exit(main())
