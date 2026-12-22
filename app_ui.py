"""UI web (NiceGUI + TradingView Lightweight Charts en Analisis, Apache ECharts en Valor Justo; modo oscuro) para el screener de niveles de compra institucionales.

Lanzar:  python app_ui.py        (puerto 8080; variables APP_UI_PORT y APP_UI_SHOW=0 para no abrir navegador)

Solo CONSUME la logica existente (``main.analizar_ticker``, ``main.leer_watchlist``, ``main.ordenar_ranking``,
``main.asignar_capital`` y las utilidades de datos de ``src.reporting.charts``); no modifica src/data, src/levels
ni src/validation. ``import app_ui`` no descarga nada ni levanta el servidor.

Mapeo de toggles -> nombres reales en ``zonas[i]["familias"]`` / ``["tipos"]``
(ver ``src/validation/backtest_ranges.py::FAMILIAS`` y ``main.analizar_ticker``):

    Toggle UI              familia real ("familias")   tipos reales ("tipos")
    ---------------------  --------------------------  -------------------------------------
    HVN / Volume Profile   "volumen"                   POC, VAL, VAH, HVN
    Order Blocks           "ob"                        OB
    AVWAP                  "avwap"                     AVWAP
    Swing Lows macro       "swing"                     SWING
    LogReg                 "logreg"                    LOG
    DCF / P/E              "valoracion" (pseudo)       PE_*, EVFCF_*, DCF_*  (de res["valoracion"])

Las zonas calculadas por ``analizar_ticker`` NO traen anclas de valoracion (el backtest las excluye por no ser
point-in-time); el toggle DCF/P/E las superpone desde ``res["valoracion"]`` como lineas de referencia y las cuenta
como una familia extra en las zonas que las contienen (misma tolerancia +-2 % que usa main.py).

Modo oscuro: TODOS los colores viven en el bloque PALETA (mas abajo). Los graficos ECharts de Valor Justo
(``opciones_historico``, ``opciones_barras``), el tema que recibe el JS del grafico de Analisis (``tema_grafico``), el CSS
inyectado (``css_tema``) y ``ui.colors`` los toman de ahi; un test impide literales de color fuera de ese bloque y
comprueba contraste WCAG >= 4.5:1 en los pares texto/fondo.

Pestana "Valor Justo": bateria de modelos de ``src/levels/fair_value.py`` (``fv.MODELOS``) (implementacion propia "estilo
InvestingPro"; no replica sus cifras) en dos ESCENARIOS (Medio y Pesimista). Recalcula en memoria con
``fv.calcular_escenarios`` sobre ``res["entradas_valoracion"]`` (sin SEC ni yfinance) y es aditiva: no toca las zonas ni
los pisos de valoracion. Estructura (tarjeta "Fair Value"): 4 KPIs en grid responsivo (``resumen_tarjeta``), 3 pistas de
rango HTML/CSS con escala comun (``datos_pistas`` / ``html_pista``), grafica compacta precio vs valor justo interpolada entre
reportes (``opciones_historico_compacto`` sobre ``fv.serie_valor_justo_historica``, fuera del hilo de eventos y cacheada por
huella) y, en acordeones colapsados, barras por modelo, controles y supuestos. ``opciones_historico`` (bandas +-10/20/30 %)
se conserva como funcion pura pero la pestana ya no la dibuja.
Con "Mostrar Valor Justo" dibuja en Analisis SOLO la linea del Escenario Medio (``valor_justo_medio`` es el unico punto de acceso).

Local vs nube (``userdata.en_nube()`` = variable PORT): local sin restricciones (10 anios, cache SQLite, escaneo completo);
nube = visor ligero (``periodo="3y"``, serie de 3 anios, un solo escaneo a la vez con ``MAX_TICKERS_ESCANEO_NUBE`` tickers y
``gc.collect()`` tras cada consulta).

Grafico de Analisis: ``static/vendor/lightweight-charts.standalone.production.js`` (v5, Apache-2.0, servido en local
con ``app.add_static_files``) y ``static/charts/grafico_analisis.js``; Python solo prepara JSON (``datos_grafico``,
``overlays_grafico``) y lo envia con ``run_javascript`` (``Vista._grafico_js``). Sin CDN: funciona offline y en el .exe.

Pestana "Modelo": ``contenido_modelo()`` devuelve la explicacion como datos (lista de secciones) leyendo pesos y
parametros del codigo en tiempo de llamada; ``renderizar_modelo()`` solo la dibuja.
"""
from __future__ import annotations

import asyncio
import copy
import gc
import inspect
import json
import math
import os
import re
import sys
from collections import OrderedDict
from concurrent.futures.process import BrokenProcessPool
from pickle import PicklingError
from string import Template
from typing import Any, Iterable

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.reporting import userdata  # noqa: E402  (ligero: solo os/sys/csv; decide rutas antes de importar NiceGUI)

LOG_MAX_BYTES = 5 * 1024 * 1024


def abrir_log_empaquetado(directorio: str | None = None):
    """Archivo de log (append, rotado a 5 MB) en ``directorio_cache()/app.log``; devnull si no se puede escribir."""
    try:
        d = directorio or userdata.directorio_cache()
        os.makedirs(d, exist_ok=True)
        ruta = os.path.join(d, "app.log")
        if os.path.exists(ruta) and os.path.getsize(ruta) > LOG_MAX_BYTES:
            os.replace(ruta, ruta + ".1")
        return open(ruta, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return open(os.devnull, "w", encoding="utf-8")


def preparar_entorno_empaquetado(env: dict | None = None) -> None:
    """Ejecutable empaquetado (PyInstaller/Nuitka): la carpeta del programa es de solo lectura (Program Files), asi que
    la persistencia de NiceGUI (``.nicegui`` relativo al directorio de trabajo) va a ``directorio_datos()/nicegui``.
    Desde codigo fuente no cambia nada (``.nicegui`` en el directorio de trabajo, como siempre)."""
    env = os.environ if env is None else env
    if userdata.congelado():
        env.setdefault("NICEGUI_STORAGE_PATH", os.path.join(userdata.directorio_datos(), "nicegui"))


if sys.stdout is None or sys.stderr is None:  # exe sin consola: print/uvicorn fallarian; se registran en app.log
    _log = abrir_log_empaquetado() if userdata.congelado() else open(os.devnull, "w", encoding="utf-8")
    sys.stdout = sys.stdout or _log
    sys.stderr = sys.stderr or _log
# Una libreria puede imprimir caracteres fuera de la codificacion de la consola (smartmoneyconcepts imprime un emoji
# al importarse y en Windows (cp1252) eso tumbaba el arranque del exe). Salida tolerante: nunca debe fallar el inicio.
for _flujo in (sys.stdout, sys.stderr):
    if _flujo is not None and hasattr(_flujo, "reconfigure"):
        try:
            _flujo.reconfigure(errors="replace")
        except (ValueError, OSError):
            pass
preparar_entorno_empaquetado()
os.environ.setdefault("MPLBACKEND", "Agg")  # charts.py importa pyplot; el servidor no necesita ventana

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from nicegui import app  # noqa: E402  (importar no abre el servidor; solo registra /health)

import main as nucleo  # noqa: E402  (analizar_ticker, leer_watchlist, ordenar_ranking, asignar_capital)
from src.levels import fair_value as fv  # noqa: E402  (valor justo: calculo puro y en memoria, sin red)
from src.reporting.charts import (ETIQUETA_DIST_RSUP, dist_a_r_sup_pct, marcadores_form4,  # noqa: E402
                                  perfil_histograma, trimestres_acumulacion)
from src.reporting import userdata  # noqa: E402
from src.reporting import cache_resultados as cres  # noqa: E402  (persistencia y frescura de resultados)
from src.reporting import historial as hist  # noqa: E402  (historial por ticker: ficha PNG + resumen JSON)

RAIZ = userdata.raiz_recursos()  # raiz del repo o sys._MEIPASS si esta congelado (PyInstaller)
RUTA_WATCHLIST = userdata.recurso("watchlist.csv")  # lista de EJEMPLO, solo lectura
RUTA_METODOLOGIA = userdata.recurso("docs", "METODOLOGIA.md")
URL_STATIC = "/static-niveles"   # ruta publica de la carpeta static/ (LW offline, sin CDN)
DIR_STATIC = userdata.recurso("static")   # recursos estaticos empaquetados (build_nuitka.py los copia): LW offline, sin CDN
if os.path.isdir(DIR_STATIC):
    app.add_static_files(URL_STATIC, DIR_STATIC)
MAX_CACHE_NUBE = 3  # tickers con resultado completo (df incluido) retenidos en la nube (512 MB)
TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,9}$")
VJ_RANGO_EJE = (0.3, 3.0)   # el valor justo fuera de [0.3x, 3x] el precio no entra en el rango del eje Y (se anota "fuera de rango")
TOLERANCIA_VALORACION = (0.98, 1.02)  # igual que main.analizar_ticker (anclas de valoracion en zona)

# ===================================== PALETA (unica fuente de colores) =====================================
# Fondos (de mas oscuro a mas claro)
BG_PAGINA = "#0d1117"      # body / area principal
BG_PAPEL = "#0d1117"       # fondo opaco de los graficos ECharts (el area de trazado usa BG_PANEL)
BG_PANEL = "#131722"       # area de trazado de los graficos
BG_DRAWER = "#10141c"      # cabecera y lista lateral
BG_TARJETA = "#161b22"     # tarjetas, expansiones, cabeceras de tabla
BG_POPUP = "#1f2735"       # menus y tooltips (Quasar y ECharts)
BG_ETIQUETA = "rgba(13,17,23,0.82)"   # fondo de las etiquetas de bandas/lineas sobre el grafico
# Bordes y rejilla
BORDE = "#3a4352"
GRILLA = "#232936"
# Texto
TXT = "#e6edf3"
BLANCO = "#ffffff"
MUTED = "#a8b3c1"          # texto secundario: >= 4.5:1 sobre todos los fondos de arriba
# Acentos y estados
ACENTO = "#1f6feb"         # fondo de botones/switches (texto blanco >= 4.5:1)
ACENTO_TXT = "#79b8ff"     # acento como TEXTO sobre fondo oscuro (foco, tab activa, item seleccionado)
OK_TXT, AVISO_TXT, ERROR_TXT = "#56d364", "#ffc83d", "#ff8b81"
OK_BG, ERROR_BG, INFO_BG, AVISO_BG = "#1a7f37", "#b42318", "#1f6feb", "#f2c037"  # ui.colors / notify
TXT_SOBRE_AVISO = "#1a1a1a"  # el amarillo de aviso lleva texto oscuro; el resto lleva blanco
HOVER_FILA = "rgba(121,184,255,0.10)"
SEL_FILA = "rgba(121,184,255,0.20)"
ACTIVO_ITEM = "rgba(121,184,255,0.14)"
# Series del grafico
VELA_ALZA, VELA_BAJA = "#2ea043", "#f85149"
COLOR_13F, COLOR_FORM4, COLOR_VALORACION, COLOR_PRECIO = "#a371f7", "#3fb950", "#e3b341", "#f0f6fc"
COLOR_HVN, COLOR_BARRA_VP = "#f59e0b", "#404a5a"
COLORES_NIVEL = {1: "#2ea043", 2: "#00b4d8", 3: "#f59e0b", 4: "#a371f7"}
COLOR_FAIR_VALUE = "#ff7eb6"            # linea del valor justo (distinta de bandas N1-N4, doradas y precio)
VJ_ACTIVO, VJ_INACTIVO = "#58a6ff", "#6e7b8f"   # barras de modelos usados / desactivados (el outlier usa AVISO_TXT)
VJ_PESIMISTA = "#f0883e"                # Escenario Pesimista: barras y linea del piso fundamental
VJ_CIAN, VJ_MAGENTA = "#22d3ee", "#e879f9"   # bandas del grafico historico: +10/20/30 % (cian) y -10/-20/-30 % (magenta)
LINEA_PRECIO_TENUE = "rgba(240,246,252,0.38)"   # marca vertical del precio que atraviesa las 3 pistas de rango
# Regimen de Weinstein: fondo del chip por etapa (texto blanco >= 4.5:1; la 3 ambar lleva TXT_SOBRE_AVISO) y SMA30
ETAPA_1_BG, ETAPA_2_BG, ETAPA_3_BG, ETAPA_4_BG = "#3d5a80", "#1a7f37", "#f2c037", "#b42318"
COLOR_FV_HIST = "#4493f8"               # valor justo historico en Analisis (azul, como InvestingPro)
COLOR_SMA30 = "#2dd4bf"                 # SMA de 30 semanas en el grafico (turquesa: distinta de valoracion, 13F y precio)
# =================================== FIN PALETA ===================================

PALETA: dict[str, str] = {k: v for k, v in dict(globals()).items()
                          if k.isupper() and isinstance(v, str) and re.match(r"^(#|rgba?\()", v)}
# Colores Quasar para ui.colors (notificaciones, botones, errores de campo); el texto de los estados es blanco
# salvo en el aviso amarillo (TXT_SOBRE_AVISO). Ver test_colores_quasar_contraste.
COLORES_QUASAR = dict(primary=ACENTO, secondary=ACENTO, accent=COLOR_13F, dark=BG_TARJETA, dark_page=BG_PAGINA,
                      positive=OK_BG, negative=ERROR_BG, info=INFO_BG, warning=AVISO_BG)

_CSS_TEMA = Template("""
html{color-scheme:dark}
html,body,body.body--dark,.q-layout,.q-page-container,.q-page{background:$BG_PAGINA;color:$TXT}
.q-drawer,.q-drawer--dark{background:$BG_DRAWER !important;color:$TXT}
.body--dark .q-card{background:$BG_TARJETA;color:$TXT;border:1px solid $BORDE;box-shadow:none}
.txt-muted{color:$MUTED !important}
.txt-aviso{color:$AVISO_TXT !important}
.txt-error{color:$ERROR_TXT !important}
.txt-ok{color:$OK_TXT !important}
.ayuda-icono{color:$MUTED;cursor:help}
.ayuda-icono:hover,.ayuda-icono:focus{color:$TXT}
.q-menu{background:$BG_POPUP;color:$TXT;border:1px solid $BORDE}
.q-tooltip{background:$BG_POPUP;color:$TXT;border:1px solid $BORDE;font-size:12.5px;line-height:1.4;max-width:300px;
  white-space:normal}
.q-dialog__inner>.q-card{background:$BG_POPUP;color:$TXT}
.q-notification{font-size:14px}
.q-notification__actions,.q-notification__actions .q-btn{color:inherit !important}
.q-item{color:$TXT}
.q-item--active{color:$ACENTO_TXT;background:$ACTIVO_ITEM}
.q-item__label--caption{color:$MUTED}
.q-field--focused .q-field__label{color:$ACENTO_TXT}
.q-field--error .q-field__label,.q-field--error .q-field__bottom,.q-field--error .q-field__marginal{color:$ERROR_TXT !important}
.q-field--error .q-field__control:after{border-color:$ERROR_TXT !important}
.q-field--dark .q-field__native,.q-field--dark .q-field__prefix,.q-field--dark .q-field__suffix{color:$TXT}
.q-tab{color:$MUTED}
.q-tab--active{color:$TXT}
.q-tab__indicator{color:$ACENTO_TXT}
.q-table{color:$TXT}
.q-table thead th{color:$TXT;font-weight:600;background:$BG_TARJETA}
.q-table tbody td{color:$TXT}
.q-table tbody tr:hover td{background:$HOVER_FILA}
.q-table tbody tr.selected td{background:$SEL_FILA}
.q-table tbody tr.fila-superada td{color:$MUTED;font-style:italic}
.chip-superado{display:inline-block;margin-left:6px;padding:0 6px;border-radius:8px;font-size:11px;font-style:normal;
  color:$MUTED;border:1px dashed $MUTED}
.q-table__bottom,.q-table__control,.q-table__bottom .q-field__native,.q-table__bottom--nodata{color:$MUTED}
.q-linear-progress__track{opacity:.35}
.modelo-sec{background:$BG_TARJETA;border:1px solid $BORDE;border-radius:6px}
.modelo-sec .q-expansion-item__container>.q-item{color:$TXT;font-weight:600}
.modelo-sec .q-item__section--side>.q-icon{color:$ACENTO_TXT}
.nicegui-markdown,.nicegui-markdown p,.nicegui-markdown li{color:$TXT;line-height:1.55}
.nicegui-markdown h1{font-size:1.25rem;line-height:1.4;font-weight:600;margin:14px 0 6px}
.nicegui-markdown h2{font-size:1.12rem;line-height:1.4;font-weight:600;margin:12px 0 6px}
.nicegui-markdown h3,.nicegui-markdown h4{font-size:1rem;line-height:1.4;font-weight:600;margin:10px 0 4px}
.nicegui-markdown strong{color:$BLANCO}
.nicegui-markdown a{color:$ACENTO_TXT}
.nicegui-markdown code{background:$BG_PAGINA;color:$ACENTO_TXT;padding:1px 4px;border-radius:3px}
.nicegui-markdown table{border-collapse:collapse;width:100%;font-size:.92rem;margin:4px 0}
.nicegui-markdown th,.nicegui-markdown td{border:1px solid $BORDE;padding:6px 10px;text-align:left;vertical-align:top}
.nicegui-markdown th{background:$BG_DRAWER;color:$TXT}
.ejemplo-box{border-left:3px solid $ACENTO_TXT;background:$BG_PAGINA;padding:8px 12px;border-radius:0 4px 4px 0}
.aviso-box{border-left:4px solid $AVISO_TXT;background:$BG_PAGINA;padding:8px 12px;border-radius:0 4px 4px 0}
.aviso-card{border:1px solid $AVISO_TXT !important;border-left-width:5px !important}
.vj-badge{display:inline-block;padding:2px 12px;border-radius:12px;font-weight:700;font-size:1.05rem}
.vj-baja{background:$OK_BG;color:$BLANCO}
.vj-media{background:$AVISO_BG;color:$TXT_SOBRE_AVISO}
.vj-alta{background:$ERROR_BG;color:$BLANCO}
.vj-dx-infra{background:$OK_BG;color:$BLANCO}
.vj-dx-linea{background:$INFO_BG;color:$BLANCO}
.vj-dx-sobre{background:$ERROR_BG;color:$BLANCO}
.vj-dx-debil{background:$BG_POPUP;color:$MUTED;border:1px dashed $MUTED}
.vj-kpi-valor{font-size:1.45rem;font-weight:600;line-height:1.2}
.vj-hist{height:250px}
.vj-fila{border-bottom:1px solid $GRILLA}
.vj-tarjeta{container-type:inline-size;width:100%}
.vj-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;width:100%}
.vj-kpi-grande{font-size:1.9rem;font-weight:700;line-height:1.15}
.vj-fair{color:$COLOR_FAIR_VALUE}
.vj-up-pos{color:$OK_TXT}
.vj-up-neg{color:$ERROR_TXT}
.vj-up-nd{color:$MUTED}
.vj-tenue{opacity:.8}
.vj-badge.vj-mini{font-size:.82rem;padding:1px 9px}
.vj-mayus{text-transform:uppercase;letter-spacing:.03em}
.vj-pistas-fila{display:grid;grid-template-columns:190px minmax(0,1fr);gap:4px 14px;align-items:center;width:100%}
.vj-pista{position:relative;width:100%}
.vj-pista-base{position:absolute;left:0;right:0;top:24px;height:8px;border-radius:4px;background:$BG_PAGINA;border:1px solid $GRILLA}
.vj-pista-rango{position:absolute;top:24px;height:8px;border-radius:4px}
.vj-pista-precio{position:absolute;top:0;bottom:0;width:0;border-left:1px dashed $LINEA_PRECIO_TENUE}
.vj-pista-marca{position:absolute;top:21px;width:14px;height:14px;margin-left:-7px;border-radius:50%;border:2px solid $BG_TARJETA}
.vj-pista-cifra{position:absolute;top:0;font-size:12.5px;font-weight:700;white-space:nowrap;line-height:18px}
.vj-pista-ext{position:absolute;font-size:11.5px;color:$MUTED;white-space:nowrap;line-height:16px}
.vj-pista-vacia{position:absolute;left:50%;top:20px;transform:translateX(-50%);font-size:12px;color:$MUTED;line-height:16px;padding:0 8px;background:$BG_TARJETA;white-space:nowrap}
.vj-pista-sub{font-size:12px;color:$MUTED}
.vj-pista-link{font-size:12px;color:$ACENTO_TXT;cursor:pointer;text-decoration:underline dotted}
.vj-pista-link:hover,.vj-pista-link:focus{color:$TXT}
.vj-desglose{display:flex;gap:16px;align-items:flex-start;width:100%}
.etapa-chip{display:inline-block;padding:2px 12px;border-radius:12px;font-weight:700;font-size:1rem;white-space:nowrap}
.etapa-chip.etapa-mini{font-size:.8rem;padding:0 8px}
.etapa-1{background:$ETAPA_1_BG;color:$BLANCO}
.etapa-2{background:$ETAPA_2_BG;color:$BLANCO}
.etapa-3{background:$ETAPA_3_BG;color:$TXT_SOBRE_AVISO}
.etapa-4{background:$ETAPA_4_BG;color:$BLANCO}
.etapa-nd{background:$BG_POPUP;color:$MUTED;border:1px dashed $MUTED}
.pilar{border:1px solid $BORDE;border-radius:6px;padding:8px 10px;background:$BG_PAGINA;min-width:0}
.nota-validacion{border-left:4px solid $AVISO_TXT;background:$BG_PAGINA;padding:6px 10px;border-radius:0 4px 4px 0}
.vj-chip{display:inline-block;padding:1px 10px;border-radius:10px;font-size:12px;font-weight:600;color:$ACENTO_TXT;
  border:1px solid $ACENTO_TXT;background:$BG_PAGINA;cursor:help}
/* ---- estructura de la app: cabecera fija, lista lateral, resumen, grafico + plan */
.q-btn,.q-tab{text-transform:none;letter-spacing:0}
.q-btn{border-radius:8px}
.body--dark .q-card{border-radius:10px}
.btn-claro{color:$TXT !important}
.q-btn__content{flex-wrap:nowrap;white-space:nowrap}
.num,.q-table td{font-variant-numeric:tabular-nums}
.cabecera{background:$BG_DRAWER !important;border-bottom:1px solid $BORDE;height:56px;padding:0 14px;gap:10px;flex-wrap:nowrap}
.cabecera .q-tab{min-height:56px;padding:0 14px}
.marca{font-size:15px;font-weight:700;white-space:nowrap;letter-spacing:-.01em}
.barra-carga{position:absolute;left:0;right:0;bottom:-3px}
.nicegui-content{padding:14px 18px}
.q-tab-panel{padding:0}
.lat-titulo{font-size:12px;font-weight:600;color:$MUTED}
.lat-fila{display:grid;grid-template-columns:4px minmax(0,1fr) auto;column-gap:10px;padding:7px 10px 7px 6px;border-radius:8px;
  cursor:pointer;align-items:center;width:100%}
.lat-fila:hover,.lat-fila:focus-visible{background:$HOVER_FILA}
.lat-fila.activa{background:$ACTIVO_ITEM}
.lat-etapa{width:4px;height:30px;border-radius:2px;grid-row:1 / span 2;background:$BORDE}
.lat-etapa.etapa-1{background:$ETAPA_1_BG}.lat-etapa.etapa-2{background:$OK_TXT}
.lat-etapa.etapa-3{background:$ETAPA_3_BG}.lat-etapa.etapa-4{background:$ERROR_TXT}
.lat-tk{font-weight:700;font-size:14px;line-height:1.25}
.lat-px{font-size:13px;text-align:right;line-height:1.25}
.lat-sub{font-size:12px;color:$MUTED;line-height:1.3;white-space:nowrap}
.lat-sub.cerca{color:$AVISO_TXT;font-weight:600}
.titulo-tk{font-size:22px;font-weight:700;line-height:1}
.titulo-px{font-size:22px;font-weight:400;line-height:1}
.an-caja{container-type:inline-size;width:100%}
.heroe{display:grid;grid-template-columns:1.25fr 1fr 1fr 1fr;gap:10px;width:100%}
.heroe>.q-card{padding:10px 14px;gap:2px}
.heroe-et{font-size:12px;color:$MUTED;line-height:1.35}
.heroe-val{font-size:21px;font-weight:700;line-height:1.3;white-space:nowrap}
.heroe-sub{font-size:12.5px;color:$MUTED;line-height:1.35}
.graf-plan{display:grid;grid-template-columns:minmax(0,1fr) 288px;gap:10px;width:100%;align-items:stretch}
.graf-alto{height:calc(100vh - 296px);min-height:430px}
.plan{display:flex;flex-direction:column;gap:8px;min-width:0;overflow-y:auto;padding-right:2px}
.plan-nivel{width:100%;border:1px solid $BORDE;border-left:4px solid $MUTED;border-radius:8px;background:$BG_TARJETA;padding:8px 10px;
  cursor:pointer}
.plan-nivel:hover,.plan-nivel:focus-visible{background:$BG_POPUP}
.plan-nivel.sel{background:$BG_POPUP;border-color:$ACENTO_TXT}
.plan-nivel.n1{border-left-color:$NIVEL_1}.plan-nivel.n2{border-left-color:$NIVEL_2}
.plan-nivel.n3{border-left-color:$NIVEL_3}.plan-nivel.n4{border-left-color:$NIVEL_4}
.plan-rango{font-weight:700;font-size:15px;line-height:1.3}
.plan-dist{font-size:13px;font-weight:600;white-space:nowrap}
.plan-sub{font-size:12px;color:$MUTED;line-height:1.4}
.nota-breve{font-size:12.5px;color:$MUTED;cursor:pointer}
.nota-breve:hover,.nota-breve:focus-visible{color:$TXT;text-decoration:underline}
.rango-graf{background:$BG_TARJETA;border:1px solid $BORDE;border-radius:8px}
.rango-graf .q-btn{padding:2px 11px;color:$MUTED}
.rango-graf .q-btn.bg-primary{color:$BLANCO}
.lista-wl{display:grid !important;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:4px 14px;width:100%}
.menu-panel{padding:12px 14px;min-width:290px;display:flex;flex-direction:column;gap:6px}
.vacio{width:100%;min-height:55vh;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:14px;
  text-align:center}
@container (max-width: 940px){.graf-plan{grid-template-columns:minmax(0,1fr)}.heroe{grid-template-columns:1fr 1fr}
  .graf-alto{height:62vh}}
@container (max-width: 460px){.heroe{grid-template-columns:minmax(0,1fr)}}
@container (max-width: 980px){.vj-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
  .vj-desglose{flex-direction:column}.vj-desglose>*{width:100%}}
@container (max-width: 560px){.vj-kpis{grid-template-columns:minmax(0,1fr)}
  .vj-pistas-fila{grid-template-columns:minmax(0,1fr)}}
""")


def css_tema() -> str:
    """CSS inyectado: fondo del body y popups de Quasar (.q-menu, .q-tooltip, .q-dialog, .q-notification), todo desde PALETA."""
    return _CSS_TEMA.substitute(PALETA, **{f"NIVEL_{k}": c for k, c in COLORES_NIVEL.items()})


HEAD_TEMA = '<meta name="color-scheme" content="dark"><meta name="theme-color" content="%s">' % BG_PAGINA

# --- Toggles de familias -------------------------------------------------------------------------------------
AYUDA_TOGGLE_SUFIJO = " Apagarla la quita del conteo y del gráfico; los límites de las zonas no se recalculan."
TOGGLES: dict[str, dict[str, Any]] = {
    "HVN": {"label": "HVN / Volume Profile", "familias": ("volumen",), "tipos": ("POC", "VAL", "VAH", "HVN"),
            "ayuda": "Zonas donde más volumen se negoció en el perfil de volumen de varios años (POC, VAL, VAH y HVN)."},
    "OB": {"label": "Order Blocks", "familias": ("ob",), "tipos": ("OB",),
           "ayuda": "Velas semanales que dieron origen a una subida fuerte y que el precio aún no ha perforado."},
    "AVWAP": {"label": "AVWAP", "familias": ("avwap",), "tipos": ("AVWAP",),
              "ayuda": "Costo medio (ponderado por volumen) de quienes compraron desde un mínimo clave."},
    "SWING": {"label": "Swing Lows macro", "familias": ("swing",), "tipos": ("SWING",),
              "ayuda": "Mínimos semanales importantes: puntos donde el precio ya rebotó antes."},
    "LOGREG": {"label": "LogReg", "familias": ("logreg",), "tipos": ("LOG",),
               "ayuda": "Bandas bajas de la tendencia de largo plazo (regresión logarítmica)."},
    "VALORACION": {"label": "DCF / P/E", "familias": ("valoracion",), "tipos": ("PE", "EVFCF", "DCF"),
                   "ayuda": "Precios de valoración (P/E, EV/FCF, DCF): líneas doradas que cuentan como una familia extra "
                            "donde caen dentro de una zona."},
}
# Ayuda contextual de los controles (tooltips legibles en oscuro; ver .q-tooltip en css_tema)
AYUDAS: dict[str, str] = {
    "ticker": "Escribe un símbolo (NVDA, BRK-B) y pulsa Enter: si no tiene un cálculo guardado, se analiza solo. Atajo: tecla /",
    "capital": "Dinero POR TICKER a repartir entre sus mejores zonas (máximo 3). En Watchlist cada activo recibe el "
               "capital completo; no se reparte entre tickers. Cambiarlo no recalcula nada.",
    **{k: t["ayuda"] + AYUDA_TOGGLE_SUFIJO for k, t in TOGGLES.items()},
    "backtest": "Simula órdenes límite de los últimos años para medir Fill rate, Bounce y MAE. Es lento; sin él esas "
                "columnas salen n/d. Se aplica al pulsar Analizar.",
    "sec": "Consulta SEC EDGAR (Form 4 y 13F) y STOCK Act. Sin esto no hay marcadores de insiders ni 13F y la "
           "cobertura de la Confiabilidad baja. Se aplica al pulsar Analizar.",
    "valor_justo": "Dibuja en el gráfico de Análisis una línea con el valor justo consolidado de los modelos activos "
                   "(pestaña Valor Justo). Activado por defecto. Es una estimación con supuestos, no un precio objetivo.",
    "valor_justo_hist": "Línea azul escalonada con el valor justo a lo largo del tiempo (método activo de la pestaña Valor "
                        "Justo) y un punto en el valor de hoy. Reconstrucción ilustrativa: no es point-in-time.",
    "regimen": "Dibuja en el gráfico la media de 30 semanas y un fondo tenue por etapa de Weinstein (1 base, 2 avance, "
               "3 techo, 4 declive). Es contexto descriptivo: la validación fuera de muestra no mostró que filtrar por etapa "
               "mejore las entradas.",
    "superados": "Muestra en gris y discontinuas las zonas que el precio ya atravesó a la baja (hoy en o sobre el "
                 "precio), con la fecha del cruce, también de cálculos guardados. Solo informativas: sin capital, "
                 "ranking, scores ni backtest.",
    "recalcular": "Descarga y calcula todo de nuevo para el ticker. Solo hace falta con un ticker nuevo o al cambiar "
                  "Backtest/SEC; capital y familias se actualizan solos.",
}
# Copia local de backtest_ranges.FAMILIAS (tipo -> familia); un test verifica que siga alineada.
TIPO_A_FAMILIA = {"POC": "volumen", "VAL": "volumen", "VAH": "volumen", "HVN": "volumen", "AVWAP": "avwap",
                  "OB": "ob", "SWING": "swing", "LOG": "logreg"}


def familias_activas(toggles: Iterable[str]) -> set[str]:
    """Nombres reales de familia habilitados por los toggles marcados."""
    out: set[str] = set()
    for t in toggles:
        out.update(TOGGLES.get(t, {}).get("familias", ()))
    return out


def _num(v: Any) -> float | None:
    """float finito o None (para mostrar 'n/d')."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# --- Logica pura: valoracion, filtrado de zonas, resumen ---------------------------------------------------
def anclas_valoracion(res: dict) -> list[dict]:
    """Anclas P/E, EV/FCF y DCF (precio por unidad) desde ``res["valoracion"]``. Lista vacia si no hay."""
    val = res.get("valoracion") or {}
    out: list[dict] = []
    fuentes = (("pe", "pisos", "PE"), ("ev_fcf", "pisos", "EVFCF"), ("dcf", "precios_mos", "DCF"))
    for clave, sub, prefijo in fuentes:
        modelo = val.get(clave)
        if not isinstance(modelo, dict):
            continue
        for k, v in (modelo.get(sub) or {}).items():
            p = _num(v)
            if p and p > 0:
                out.append({"tipo": f"{prefijo}_{k}", "familia": "valoracion", "precio": p})
    return out


def filtrar_zonas(zonas: list[dict], activas: set[str], anclas_val: list[dict] | None = None,
                  capital: float | None = None) -> list[dict]:
    """Zonas visibles segun las familias activas (copias; no muta la entrada).

    Cada zona conserva solo las familias/tipos activos y se descarta si no queda ninguna. Los limites
    [r_inf, r_sup] (nucleo operativo) no cambian; la valoracion se cuenta sobre [r_inf_amplio, r_sup_amplio]. Se reordena como main.py (mas familias,
    mas anclas, mas cercana), se renumera N1..Nk y, si se pasa ``capital``, se reasigna con
    ``main.asignar_capital`` para que acciones/capital reflejen solo lo mostrado.
    """
    anclas_val = anclas_val if "valoracion" in activas else []
    lo_t, hi_t = TOLERANCIA_VALORACION
    out: list[dict] = []
    for z in zonas:
        fams = [f for f in z.get("familias", []) if f in activas]
        tipos = [t for t in z.get("tipos", []) if TIPO_A_FAMILIA.get(t, t) in activas]
        n_filtradas = len(fams) != len(z.get("familias", []))
        # Igual que main.py: la valoracion se cuenta sobre el cluster amplio (no sobre el nucleo operativo).
        z_lo, z_hi = z.get("r_inf_amplio", z["r_inf"]), z.get("r_sup_amplio", z["r_sup"])
        val_en_zona = [a["tipo"] for a in (anclas_val or []) if z_lo * lo_t <= a["precio"] <= z_hi * hi_t]
        if val_en_zona:
            fams.append("valoracion")
            tipos += sorted(val_en_zona)
            n_filtradas = True
        if not fams:
            continue
        nz = copy.deepcopy(z)
        nz.update(familias=fams, tipos=tipos, n_familias=len(fams), fuente="+".join(tipos))
        if n_filtradas:
            nz["n_anclas"] = len(tipos)
        out.append(nz)
    out.sort(key=lambda z: (-z["n_familias"], -z.get("n_anclas", 0), -z.get("dist_pct", 0.0)))
    for i, z in enumerate(out, 1):
        z["nivel"] = i
    if capital is not None:
        nucleo.asignar_capital(out, float(capital))
    return out


def precio_promedio_ponderado(zonas: list[dict]) -> float | None:
    """Precio promedio de entrada ponderado por capital: sum(capital) / sum(acciones).

    Cada tramo se ejecuta con orden limite en ``r_sup`` (mismo supuesto que main.asignar_capital y el backtest),
    asi que equivale al promedio de r_sup ponderado por el capital asignado (media armonica ponderada).
    """
    cap = sum(z.get("capital_asignado", 0.0) for z in zonas)
    acc = sum(z.get("acciones", 0.0) for z in zonas)
    return float(cap / acc) if cap > 0 and acc > 0 else None


def metricas_auditoria(backtest_resumen: dict | None) -> dict[str, float | None]:
    """Bounce / fill / MAE60 (en %) del backtest walk-forward del ticker; None si no existe.

    Son metricas del rango primario del ticker (src/validation/backtest_ranges.resumen), no por zona.
    """
    bt = backtest_resumen or {}
    def pct(clave: str) -> float | None:
        v = _num(bt.get(clave))
        return None if v is None else v * 100.0
    return {"bounce": pct("bounce"), "fill_rate": pct("fill_rate"), "mae": pct("mae60_mediana")}


def distancia_zona(z: dict, precio_actual: float | None = None) -> float | None:
    """Distancia % de ``r_sup`` (limite GTC) al precio actual: la UNICA referencia de distancia (igual que main.py).

    Con precio se recalcula con la formula compartida (``charts.dist_a_r_sup_pct``); sin precio se usa el
    ``dist_pct`` que ya trae la zona (calculado por main.py con esa misma referencia).
    """
    d = dist_a_r_sup_pct(z["r_sup"], precio_actual) if precio_actual else None
    return d if d is not None else _num(z.get("dist_pct"))


def ancho_zona_pct(z: dict, precio_actual: float | None = None) -> float | None:
    """Ancho (r_sup - r_inf) en % del precio actual (o del centro de la zona si no hay precio)."""
    try:
        ref = precio_actual if precio_actual and precio_actual > 0 else float(z.get("p_centro") or
                                                                             (z["r_inf"] + z["r_sup"]) / 2)
        return (float(z["r_sup"]) - float(z["r_inf"])) / ref * 100.0 if ref > 0 else None
    except (KeyError, TypeError, ValueError):
        return None


def filas_tabla(zonas: list[dict], backtest_resumen: dict | None = None,
                precio_actual: float | None = None) -> list[dict]:
    """Filas para la tabla de zonas (valores numericos para ordenar; None -> 'n/d' en la plantilla)."""
    aud = metricas_auditoria(backtest_resumen)
    filas = []
    for z in zonas:
        dist = distancia_zona(z, precio_actual)
        filas.append({
            "id": int(z.get("nivel", len(filas) + 1)), "nivel": f"N{z.get('nivel', len(filas) + 1)}",
            "r_inf": float(z["r_inf"]), "r_sup": float(z["r_sup"]),
            "p_centro": float(z.get("p_centro", (z["r_inf"] + z["r_sup"]) / 2)),
            "ancho_pct": ancho_zona_pct(z, precio_actual), "dist_pct": dist, "familias": ", ".join(z.get("familias", [])),
            "bounce": aud["bounce"], "fill_rate": aud["fill_rate"], "mae": aud["mae"],
            "capital": float(z.get("capital_asignado", 0.0)), "acciones": float(z.get("acciones", 0.0)),
            "entrada": float(z["r_sup"]) if z.get("acciones", 0.0) > 0 else None})
    return filas


def nombres_sin_dato(res: dict) -> list[str]:
    """Etiquetas legibles de los componentes de la Confiabilidad excluidos por falta de dato."""
    return [ETIQUETAS_COMPONENTES.get(k, k) for k in (res.get("componentes_sin_dato")
                                                      or nucleo.componentes_sin_dato(res.get("confiabilidad")))]


def texto_alcance_backtest(res: dict) -> str:
    """Pie de la tabla de zonas: de donde salen Bounce / Fill / MAE (rango primario N1, anios, fills) y su limite."""
    if not res.get("backtest_resumen"):
        return "Sin backtest: Bounce / Fill rate / MAE 60d no disponibles (n/d)."
    n_f, n_o = res.get("n_fills"), res.get("n_ordenes")
    muestra = "" if n_f is None else f" ({n_f} fills de {n_o if n_o is not None else 'n/d'} órdenes)"
    alcance = res.get("backtest_alcance") or nucleo.alcance_backtest(res.get("anios_backtest"))
    return (f"Bounce / Fill rate / MAE 60d: {alcance}{muestra}; se repiten igual en cada fila. "
            f"Entrada = límite en r_sup; precio prom. pond. = capital total / acciones totales.")


def resumen_tarjetas(res: dict, zonas: list[dict]) -> dict[str, Any]:
    """Datos de las tarjetas superiores: precio, scores, cobertura, avisos y precio promedio ponderado.

    ``avisos`` junta los de la UI (earnings, sin SEC, sin backtest) con ``res["avisos"]`` de ``main.analizar_ticker``
    (muestra pequena, gestores 13F que no respondieron, STOCK Act no disponible); ``avisos_datos`` es este ultimo grupo.
    """
    conf = res.get("confiabilidad") or {}
    earn = res.get("earnings") or {}
    avisos: list[str] = []
    if earn.get("alerta_activa"):
        avisos.append(earn.get("mensaje", "Earnings proximos"))
    if res.get("form4") is None and res.get("r13f") is None:
        avisos.append("Sin datos SEC (Form 4 / 13F): marcadores omitidos.")
    if not res.get("backtest_resumen"):
        avisos.append("Sin backtest: Bounce/Fill/MAE no disponibles (n/d).")
    avisos_datos = [str(a) for a in (res.get("avisos") or [])]
    return {"precio": _num(res.get("precio_actual")), "confluencia": _num(res.get("confluencia_score")),
            "confiabilidad": _num(conf.get("indice")), "cobertura": _num(conf.get("cobertura")),
            "sin_dato": nombres_sin_dato(res), "alcance_backtest": texto_alcance_backtest(res),
            "score_ranking": _num(res.get("score_ranking")), "earnings": earn.get("mensaje"),
            "earnings_alerta": bool(earn.get("alerta_activa")), "errores": list(res.get("errores") or []),
            "avisos": avisos + avisos_datos, "avisos_datos": avisos_datos,
            "precio_promedio": precio_promedio_ponderado(zonas),
            "capital_total": float(sum(z.get("capital_asignado", 0.0) for z in zonas)),
            "n_zonas": len(zonas)}


# --- Regimen de Weinstein + RS de Mansfield: CONTEXTO DESCRIPTIVO (no una senal; ver la validacion del JSON) ----------
RUTA_RESULTADOS_REGIMEN = userdata.recurso("src", "validation", "resultados_regimen.json")
ETAPA_CORTA = {1: "Base", 2: "Avance", 3: "Techo", 4: "Declive"}
HIPOTESIS_REGIMEN = {   # enunciado corto (el pre-registro completo esta en docs/METODOLOGIA.md seccion 9.1)
    "H1a": "Ordenes en fechas que Weinstein permite rinden más y caen menos que las de etapa 4",
    "H1b": "Ordenes en fechas que Weinstein permite rinden más y caen menos que sin filtro",
    "H1": "H1a y H1b a la vez",
    "H2": "Evitar solo la etapa 4 reduce la caída posterior sin destruir el fill rate",
    "H3": "Con Weinstein, comprar bajo el valor justo Medio rinde más que por encima",
    "H4a": "Comprar al cierre rinde más en fechas que Weinstein permite que en todas",
    "H4b": "En esas fechas, la orden límite en la zona supera a comprar al cierre (intención de operar)"}
_CACHE_VALIDACION: dict[str, tuple[float, dict | None]] = {}


def cargar_validacion_regimen(ruta: str | None = None) -> dict | None:
    """``resultados_regimen.json`` (validacion pre-registrada del regimen) o None si falta o es ilegible. Cacheado por mtime."""
    ruta = ruta or RUTA_RESULTADOS_REGIMEN
    try:
        mt = os.path.getmtime(ruta)
    except OSError:
        return None
    previo = _CACHE_VALIDACION.get(ruta)
    if previo and previo[0] == mt:
        return previo[1]
    try:
        with open(ruta, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = None
    _CACHE_VALIDACION[ruta] = (mt, d)
    return d


def _periodo_oos(v: dict) -> str:
    ini = str((v.get("parametros") or {}).get("corte_is") or "")[:4]
    fin = str(((v.get("cobertura") or {}).get("fechas") or [None, None])[-1] or "")[:4]
    ini = str(int(ini) + 1) if ini.isdigit() else "?"
    return f"{ini}–{fin or '?'}"


def veredictos_regimen(v: dict | None) -> dict[str, str]:
    """Veredicto TAL CUAL del JSON por hipotesis con particiones (H1a, H1b, H1, H2, H3, H4a, H4b)."""
    return {h: str(x.get("veredicto")) for h, x in ((v or {}).get("veredictos") or {}).items()
            if isinstance(x, dict) and "OOS" in x}


def contrastes_h4b(v: dict | None) -> list[tuple[int, float]]:
    """[(horizonte, ITT - comprar al cierre)] de los contrastes H4b fuera de muestra (diferencia de medias)."""
    out = []
    for c in (((v or {}).get("contrastes") or {}).get("OOS") or {}).get("contrastes") or []:
        if c.get("hipotesis") == "H4b" and _num(c.get("dif")) is not None:
            h = re.findall(r"\d+", str(c.get("variable") or c.get("id")))
            if h:
                out.append((int(h[-1]), float(c["dif"])))
    return sorted(out)


NOTA_BREVE_SIN_DATOS = "Las zonas y el régimen son contexto descriptivo, no una señal de compra."


def nota_validacion_regimen(v: dict | None = None) -> dict:
    """Nota SIEMPRE visible bajo el bloque confluente, leida del JSON: ``texto`` (veredictos) y ``h4b`` (orden limite vs
    comprar al cierre por intencion de operar). Sin JSON: un texto que lo dice."""
    v = cargar_validacion_regimen() if v is None else v
    if not v:
        return {"texto": "Validación del régimen no disponible (falta src/validation/resultados_regimen.json): trátalo "
                         "como contexto descriptivo.", "h4b": "", "veredictos": {}, "breve": NOTA_BREVE_SIN_DATOS}
    ver = veredictos_regimen(v)
    periodo = _periodo_oos(v)
    soportadas = [h for h, x in ver.items() if x.startswith("soportada")]
    if ver and not soportadas:
        texto = (f"Validación fuera de muestra {periodo}: el filtro de régimen no mejoró los resultados de forma "
                 f"significativa ({len(ver)} de {len(ver)} hipótesis «{next(iter(ver.values()))}»"
                 if len(set(ver.values())) == 1 else
                 f"Validación fuera de muestra {periodo}: el filtro de régimen no mejoró los resultados de forma "
                 f"significativa (" + ", ".join(f"{h}: {x}" for h, x in ver.items()))
        texto += "; ver Modelo › Régimen). Úsalo como contexto descriptivo, no como señal."
    else:
        texto = (f"Validación fuera de muestra {periodo}: " + "; ".join(f"{h}: {x}" for h, x in ver.items())
                 + " (ver Modelo › Régimen).")
    h4 = contrastes_h4b(v)
    h4b, breve = "", NOTA_BREVE_SIN_DATOS
    if h4:
        cifras = ", ".join(f"{d * 100:+.1f} % a {h} ruedas".replace(".", ",") for h, d in h4)
        if all(d < 0 for _h, d in h4):
            h4b = ("Por intención de operar, la orden límite en la zona rindió MENOS que comprar al cierre el mismo día "
                   f"({cifras}; fuera de muestra, en fechas que Weinstein permitía).")
            hz, d = h4[-1]
            breve = ("Contexto, no señal: fuera de muestra, esperar en la zona rindió menos que comprar al cierre el mismo día "
                     f"({f'{d * 100:+.1f}'.replace('.', ',')} % a {hz} ruedas).")
        else:
            h4b = f"Orden límite en la zona frente a comprar al cierre, por intención de operar: {cifras} (fuera de muestra)."
    return {"texto": texto, "h4b": h4b, "veredictos": ver, "breve": breve}


def resumen_regimen(reg: dict | None) -> dict:
    """Datos del chip de regimen: ``clase`` (etapa-1..4 / etapa-nd), ``texto`` ("Etapa 2 · Avance"), ``lineas``
    (RS, pendiente y distancia a la SMA30, semanas, confianza heuristica), ``transicion`` y ``tooltip`` (descripcion del
    motor). Sin regimen: ``disponible`` False."""
    if not reg:
        return {"disponible": False, "clase": "etapa-nd", "texto": "Régimen n/d", "lineas": [], "transicion": None,
                "tooltip": "No se pudo calcular el régimen (benchmark o datos).", "etapa": None, "rs": None}
    e = reg.get("etapa")
    rs = _num(reg.get("rs_mansfield"))
    if e is None:
        return {"disponible": True, "clase": "etapa-nd", "texto": "Sin etapa", "etapa": None, "rs": rs,
                "lineas": [reg.get("motivo") or "historia insuficiente"], "transicion": None,
                "tooltip": reg.get("descripcion") or ""}
    pend, dist = _num(reg.get("pendiente_sma30w")), _num(reg.get("dist_sma30w_pct"))
    sem, conf = reg.get("semanas_en_etapa"), _num(reg.get("confianza"))
    fmt = lambda x: "n/d" if x is None else f"{x:+.1f}".replace(".", ",")  # noqa: E731
    from src.levels import regimen as rg
    lineas = [f"RS Mansfield {fmt(rs)}",
              f"SMA30 {fmt(pend)} % en {rg.K_PENDIENTE} sem · precio {fmt(dist)} % vs SMA30",
              f"{sem if sem is not None else 'n/d'} semana{'s' if sem != 1 else ''} en la etapa · confianza "
              f"{'n/d' if conf is None else _es(conf, 2)} (heurística, no una probabilidad)"]
    cand = reg.get("etapa_candidata")
    trans = (f"Transición pendiente: las condiciones apuntan a Etapa {cand} · {ETAPA_CORTA.get(cand, '')} (sin confirmar)"
             if cand is not None and cand != e else None)
    return {"disponible": True, "clase": f"etapa-{e}", "texto": f"Etapa {e} · {ETAPA_CORTA.get(e, '')}", "etapa": e,
            "rs": rs, "lineas": lineas, "transicion": trans, "tooltip": reg.get("descripcion") or ""}


def zona_mas_cercana_bajo_precio(zonas: list[dict] | None, precio: float | None) -> dict | None:
    """Zona con el r_sup mas alto por debajo del precio (la mas cercana), o None."""
    px = _num(precio)
    if px is None:
        return None
    bajo = [z for z in zonas or [] if _num(z.get("r_sup")) is not None and float(z["r_sup"]) < px]
    return max(bajo, key=lambda z: float(z["r_sup"])) if bajo else None


def pilares_confluentes(res: dict | None, zonas: list[dict] | None, vj_agg: dict | None = None) -> dict:
    """Los tres pilares del modelo confluente, DESCRIPTIVOS: ``regimen`` (etapa y RS), ``nivel`` (zona mas cercana bajo el
    precio, distancia a r_sup y familias) y ``valoracion`` (precio frente al valor justo Medio, o None si no se calculo),
    mas una ``lectura`` en una linea. Nada de esto es una recomendacion de compra."""
    res = res or {}
    px = _num(res.get("precio_actual"))
    rr = resumen_regimen(res.get("regimen"))
    z = zona_mas_cercana_bajo_precio(zonas, px)
    nivel = None
    if z:
        d = dist_a_r_sup_pct(float(z["r_sup"]), px)
        nivel = {"nivel": int(z.get("nivel", 1)), "r_inf": float(z["r_inf"]), "r_sup": float(z["r_sup"]), "dist_pct": d,
                 "n_familias": z.get("n_familias"),
                 "texto": f"N{int(z.get('nivel', 1))} ${float(z['r_inf']):,.2f}-${float(z['r_sup']):,.2f} · "
                          f"{'n/d' if d is None else f'{d:+.1f} %'.replace('.', ',')} a r_sup · "
                          f"{z.get('n_familias', 'n/d')} familia{'s' if z.get('n_familias') != 1 else ''}"}
    val = None
    fair = _num((vj_agg or {}).get("fair_value"))
    if fair and px:
        prem = (px / fair - 1.0) * 100.0
        val = {"fair": fair, "upside_pct": (fair - px) / px * 100.0, "premium_pct": prem,
               "texto": f"precio {abs(prem):.0f} % {'bajo' if prem < 0 else 'sobre'} el valor justo Medio ${fair:,.2f}"}
    partes = []
    if rr["etapa"] is not None:
        partes.append(f"Etapa {rr['etapa']} ({ETAPA_CORTA[rr['etapa']].lower()})")
    elif rr["disponible"]:
        partes.append("régimen sin etapa")
    if nivel:
        d = nivel["dist_pct"]
        partes.append(f"zona N{nivel['nivel']} a {'n/d' if d is None else f'{d:+.1f} %'.replace('.', ',')}")
    else:
        partes.append("sin zona bajo el precio")
    partes.append(val["texto"].replace(f" ${fair:,.2f}", "") if val else "valor justo sin calcular")
    return {"regimen": rr, "nivel": nivel, "valoracion": val, "lectura": " · ".join(partes)}


FAMILIA_CORTA = {"volumen": "Volumen", "avwap": "AVWAP", "ob": "Order Block", "swing": "Mínimo macro",
                 "logreg": "Tendencia larga", "valoracion": "Valoración"}
CERCA_PCT = 3.0     # a menos de este % por encima de su nivel, la accion se resalta en la lista lateral


def fila_lateral(ticker: str, resumen: dict | None) -> dict:
    """Datos de un ticker en la lista lateral a partir de su ultimo resumen guardado (sin red ni calculos): precio, nivel mas
    cercano bajo el precio y su distancia, potencial frente al valor justo y etapa. Sin resumen: ``calculado`` False."""
    if not resumen:
        return {"ticker": ticker, "calculado": False, "precio": None, "nivel": None, "dist": None, "upside": None,
                "etapa": None, "cerca": False, "fecha": ""}
    px = _num(resumen.get("precio"))
    z = zona_mas_cercana_bajo_precio(resumen.get("zonas"), px)
    dist = dist_a_r_sup_pct(float(z["r_sup"]), px) if z and px else None
    orden = ("upside_ip_pct", "upside_propio_pct") if VJ_METODO_DEFECTO == "ip" else ("upside_propio_pct", "upside_ip_pct")
    up = next((x for x in (_num(resumen.get(k)) for k in orden) if x is not None), None)
    return {"ticker": ticker, "calculado": True, "precio": px, "nivel": int(z["nivel"]) if z else None, "dist": dist,
            "upside": up, "etapa": (resumen.get("regimen") or {}).get("etapa"),
            "cerca": dist is not None and dist >= -CERCA_PCT, "fecha": hist.fecha_legible(resumen.get("calculado_en"))}


def ordenar_por_cercania(filas: list[dict]) -> list[dict]:
    """La mas cercana a su nivel de compra primero; sin nivel o sin calcular, al final (orden estable)."""
    return sorted(filas, key=lambda f: float("inf") if f["dist"] is None else -f["dist"])


def tarjetas_plan(zonas: list[dict], precio: float | None) -> list[dict]:
    """Plan de compra: una tarjeta por zona, de la mas cercana al precio a la mas lejana."""
    out = []
    for z in zonas:
        out.append({"id": int(z.get("nivel", len(out) + 1)), "r_inf": float(z["r_inf"]), "r_sup": float(z["r_sup"]),
                    "dist": distancia_zona(z, precio), "capital": float(z.get("capital_asignado", 0.0)),
                    "acciones": float(z.get("acciones", 0.0)),
                    "familias": [FAMILIA_CORTA.get(f, f) for f in z.get("familias", [])]})
    return sorted(out, key=lambda t: -t["r_sup"])


def frase_backtest(res: dict | None) -> str:
    """Una linea con lo que hizo el rango primario en el pasado, o "" sin backtest."""
    a = metricas_auditoria((res or {}).get("backtest_resumen"))
    if a["fill_rate"] is None:
        return ""
    t = f"En los últimos {(res or {}).get('anios_backtest') or 'n/d'} años, el nivel principal se alcanzó el {a['fill_rate']:.0f} % de las veces antes de 3 meses"
    if a["bounce"] is not None:
        t += f"; de ellas, el {a['bounce']:.0f} % rebotó un 5 % en un mes"
    return t + "."


def filas_ranking(resultados: list[dict]) -> tuple[list[dict], list[str]]:
    """(filas ordenadas por ``main.ordenar_ranking``, tickers sin datos). Una fila por activo con precio."""
    validos = [r for r in resultados if r.get("precio_actual") is not None]
    fallidos = [r["ticker"] for r in resultados if r.get("precio_actual") is None]
    filas = []
    for i, r in enumerate(nucleo.ordenar_ranking(validos), 1):
        z = r["zonas"][0] if r.get("zonas") else None
        conf = r.get("confiabilidad") or {}
        cob = _num(conf.get("cobertura"))
        filas.append({
            "id": r["ticker"], "pos": i, "ticker": r["ticker"], "precio": _num(r.get("precio_actual")),
            "score": _num(r.get("score_ranking")), "confluencia": _num(r.get("confluencia_score")),
            "confiabilidad": _num(conf.get("indice")),
            "cobertura": None if cob is None else cob * 100.0, "sin_dato": ", ".join(nombres_sin_dato(r)),
            "mejor_zona": f"${z['r_inf']:.2f} - ${z['r_sup']:.2f}" if z else "n/d",
            "dist_pct": distancia_zona(z, r.get("precio_actual")) if z else None,
            "upside": _num((r.get("valor_justo") or {}).get("upside_pct")),
            "upside_nota": nota_soporte((r.get("valor_justo") or {}).get("incertidumbre"),
                                        (r.get("valor_justo") or {}).get("n_usados")) if r.get("valor_justo") else None,
            "etapa": (r.get("regimen") or {}).get("etapa"),
            "etapa_txt": resumen_regimen(r.get("regimen"))["texto"] if r.get("regimen") else "n/d",
            "rs": _num((r.get("regimen") or {}).get("rs_mansfield"))})
    return filas, fallidos


def nota_ranking() -> str:
    """Nota visible de la pestana Watchlist: el score ordena, no predice; el peso de la confluencia se calcula al vuelo."""
    w = nucleo.peso_confluencia_ranking()
    return (f"Score de ranking = promedio de confluencia y confiabilidad: es una ayuda de organización, no una señal. "
            f"La confluencia domina el score (≈{_es(w * 100, 1)} %) y la evidencia propia no respalda que más familias "
            f"mejoren el retorno; scores con cobertura distinta no son comparables.")


def coberturas_distintas(filas: list[dict]) -> bool:
    """True si las filas del ranking tienen coberturas distintas (>= 1 punto de diferencia): sus scores no se comparan."""
    cobs = [f["cobertura"] for f in filas if f.get("cobertura") is not None]
    return bool(cobs) and max(cobs) - min(cobs) >= 1.0


# --- Grafico de Analisis (TradingView Lightweight Charts): funciones puras que devuelven estructuras JSON ---------
# El dibujo vive en static/charts/grafico_analisis.js; aqui solo se PREPARAN los datos (sin NiceGUI ni red).
ANIOS_VELAS_LOCAL, ANIOS_VELAS_NUBE = 10, 3      # velas enviadas al navegador (nube: menos memoria y ancho de banda)
BINS_PERFIL_LOCAL, BINS_PERFIL_NUBE = 70, 40     # densidad del Volume Profile
HVN_FRACCION = 0.7                               # bin HVN si su volumen >= 70 % del maximo (igual que charts.py)
MAX_ETIQUETA_ZONA = 82
VERSION_LW = "5.3.0"
VERSION_JS = "1"                                 # sube al cambiar grafico_analisis.js (rompe la cache del navegador)
SCRIPTS_GRAFICO = (f"{URL_STATIC}/vendor/lightweight-charts.standalone.production.js?v={VERSION_LW}",
                   f"{URL_STATIC}/charts/grafico_analisis.js?v={VERSION_JS}")
ATRIBUCION_LW = "Gráfico: TradingView Lightweight Charts™ (Apache-2.0)"
URL_TRADINGVIEW = "https://www.tradingview.com/"
MSG_SIN_DATOS = "Sin datos de mercado (calcula un ticker valido o revisa la red)"
COLUMNAS_OHLCV = {"Open", "High", "Low", "Close", "Volume"}


def anios_velas_defecto(nube: bool | None = None) -> int:
    """Anios de velas por defecto: 3 en la nube, 10 en local (``anios_velas`` de ``datos_grafico`` lo sobreescribe)."""
    return ANIOS_VELAS_NUBE if (userdata.en_nube() if nube is None else nube) else ANIOS_VELAS_LOCAL


def tema_grafico() -> dict[str, Any]:
    """Colores del grafico (todos de PALETA) para el JS: el archivo .js no lleva literales de color."""
    p = PALETA
    return {"bg_pagina": p["BG_PAGINA"], "bg_panel": p["BG_PANEL"], "bg_popup": p["BG_POPUP"],
            "bg_etiqueta": p["BG_ETIQUETA"], "borde": p["BORDE"], "grilla": p["GRILLA"], "txt": p["TXT"],
            "muted": p["MUTED"], "blanco": p["BLANCO"], "vela_alza": p["VELA_ALZA"], "vela_baja": p["VELA_BAJA"],
            "color_13f": p["COLOR_13F"], "color_form4": p["COLOR_FORM4"], "color_valoracion": p["COLOR_VALORACION"],
            "color_precio": p["COLOR_PRECIO"], "color_hvn": p["COLOR_HVN"], "color_barra_vp": p["COLOR_BARRA_VP"],
            "color_fair_value": p["COLOR_FAIR_VALUE"], "acento_txt": p["ACENTO_TXT"], "color_superado": p["MUTED"], "color_sma30": p["COLOR_SMA30"], "color_fv_hist": p["COLOR_FV_HIST"],
            "etapas": {str(k): p[f"ETAPA_{k}_BG"] for k in (1, 2, 3, 4)},
            "niveles": {str(k): v for k, v in COLORES_NIVEL.items()}}


def _r(v: Any, dec: int = 4) -> float | None:
    """Float redondeado y finito (None si NaN/inf/no numerico): el JSON no admite NaN."""
    x = _num(v)
    return None if x is None else round(x, dec)


def _naive_idx(idx: Any) -> pd.DatetimeIndex:
    i = pd.DatetimeIndex(idx)
    return i.tz_localize(None) if i.tz is not None else i


def _segundos(idx: Any) -> list[int]:
    """Indice de fechas -> segundos UNIX (UTC, sin zona horaria); el grafico usa tiempo de negocio por barra."""
    i = _naive_idx(idx)
    return [int(x) for x in ((i - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1))]


def df_valido(df: Any) -> bool:
    return isinstance(df, pd.DataFrame) and not df.empty and COLUMNAS_OHLCV.issubset(df.columns)


def limpiar_velas(df: pd.DataFrame) -> pd.DataFrame:
    """OHLCV con indice sin zona horaria, ordenado, sin tiempos duplicados ni filas con OHLC no finito o <= 0."""
    d = df.copy()
    d.index = _naive_idx(d.index)
    d = d[~d.index.duplicated(keep="last")].sort_index()
    ohlc = d[["Open", "High", "Low", "Close"]].apply(pd.to_numeric, errors="coerce")
    ok = ohlc.map(lambda v: math.isfinite(v) and v > 0).all(axis=1)
    return d[ok.values]


def recortar_velas(df: pd.DataFrame, anios: int | None) -> pd.DataFrame:
    """Ultimos ``anios`` anios del historial (None/0 = todo)."""
    if not anios or df.empty:
        return df
    return df[df.index >= df.index[-1] - pd.DateOffset(years=int(anios))]


def velas_json(d: pd.DataFrame) -> dict[str, list]:
    """Velas OHLC en columnas (``t`` en segundos UNIX): JSON compacto y rapido de recorrer (~2500 filas = ~100 kB)."""
    return {"t": _segundos(d.index), **{k: [round(float(x), 4) for x in d[c].values]
                                       for k, c in (("o", "Open"), ("h", "High"), ("l", "Low"), ("c", "Close"))}}


def sma_json(d: pd.DataFrame, n: int = 200) -> list[float | None] | None:
    """SMA(n) alineada con las velas (None en las primeras n-1); None si no hay n velas."""
    if len(d) < n:
        return None
    return [_r(v, 2) for v in d["Close"].rolling(n).mean().values]


def perfil_json(df: pd.DataFrame, n_bins: int = BINS_PERFIL_LOCAL) -> dict | None:
    """Volume Profile: ``p`` = centros de bin (``lo + paso*(i+0.5)``), ``v`` = volumen suavizado, ``paso`` = ancho del bin,
    ``hvn`` = indices de los bins >= 70 % del maximo. None si no hay perfil calculable."""
    centros, vol, paso = perfil_histograma(df, n_bins=n_bins)
    if not len(centros) or not paso:
        return None
    vmax = float(vol.max())
    return {"p": [round(float(c), 4) for c in centros], "v": [int(round(float(v))) for v in vol],
            "paso": round(float(paso), 6),
            "hvn": [i for i, v in enumerate(vol) if vmax > 0 and v >= HVN_FRACCION * vmax]}


def _barra_en_o_antes(barras: list[int], t: int) -> int:
    """Segundos de la ultima barra <= t (la primera si t es anterior a todas)."""
    import bisect
    i = bisect.bisect_right(barras, t) - 1
    return barras[max(i, 0)]


def _t_seg(ts: Any) -> int:
    t = pd.Timestamp(ts)
    t = t.tz_localize(None) if t.tzinfo else t
    return int((t.normalize() - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1))


def marcadores_form4_json(form4: pd.DataFrame | None, d: pd.DataFrame, barras: list[int] | None = None) -> list[dict]:
    """Compras P de insiders: una marca por barra (varias compras el mismo dia se agrupan en ``n``), ordenadas por fecha y
    sin tiempos duplicados. ``t`` = barra de negocio, ``p`` = precio medio, ``f`` = fecha ISO, ``n`` = compras."""
    f4 = marcadores_form4(form4, d)
    if f4.empty:
        return []
    barras = barras or _segundos(d.index)
    grupos: dict[int, list[float]] = {}
    for fecha, precio in zip(f4["fecha"], f4["precio"]):
        p = _num(precio)
        if p is not None and p > 0:
            grupos.setdefault(_barra_en_o_antes(barras, _t_seg(fecha)), []).append(p)
    return [{"t": t, "p": round(sum(ps) / len(ps), 4), "f": pd.Timestamp(t, unit="s").strftime("%Y-%m-%d"), "n": len(ps)}
            for t, ps in sorted(grupos.items())]


def marcadores_13f_json(r13f: pd.DataFrame | None, d: pd.DataFrame, barras: list[int] | None = None) -> list[dict]:
    """Trimestres de acumulacion 13F: ``t`` = ultima barra <= cierre del trimestre, ``t0`` = barra de inicio (banda de 3
    meses), ``p`` = cierre de esa barra, ``f`` = fin de trimestre ISO. Ordenados y sin ``t`` duplicado."""
    qs = trimestres_acumulacion(r13f, d)
    if not qs:
        return []
    barras = barras or _segundos(d.index)
    cierres = dict(zip(barras, (float(x) for x in d["Close"].values)))
    out: dict[int, dict] = {}
    for q in qs:
        t = _barra_en_o_antes(barras, _t_seg(q))
        t0 = _barra_en_o_antes(barras, _t_seg(q - pd.DateOffset(months=3)))
        out.setdefault(t, {"t": t, "t0": t0, "p": round(cierres[t], 4), "f": pd.Timestamp(q).strftime("%Y-%m-%d")})
    return [out[t] for t in sorted(out)]


def datos_grafico(df: pd.DataFrame | None, ticker: str = "-", form4: pd.DataFrame | None = None,
                  r13f: pd.DataFrame | None = None, anios_velas: int | None = None, nube: bool | None = None,
                  regimen_semanal: list[dict] | None = None) -> dict:
    """Parte PESADA del grafico (se reenvia solo al cambiar de ticker/datos): velas, SMA 200, Volume Profile y marcadores.

    ``anios_velas`` es el unico parametro de cuanto historial se dibuja (None = 10 en local, 3 en la nube); el Volume
    Profile se calcula sobre los ultimos 5 anios del historial completo, con menos bins en la nube. Sin datos validos:
    ``{"vacio": mensaje}``.
    """
    if not df_valido(df):
        return {"vacio": MSG_SIN_DATOS}
    completo = limpiar_velas(df)
    if completo.empty:
        return {"vacio": MSG_SIN_DATOS}
    nube = userdata.en_nube() if nube is None else nube
    anios = anios_velas if anios_velas is not None else anios_velas_defecto(nube)
    d = recortar_velas(completo, anios)
    sma = sma_json(d)
    velas = velas_json(d)
    barras = velas["t"]
    return {"ticker": ticker, "anios": anios, **velas, "tiene_sma": sma is not None, "sma": sma,
            "vp": perfil_json(completo, BINS_PERFIL_NUBE if nube else BINS_PERFIL_LOCAL),
            "form4": marcadores_form4_json(form4, d, barras), "q13": marcadores_13f_json(r13f, d, barras),
            "regimen": regimen_json(regimen_semanal, d),
            "rango": [round(float(d["Low"].min()), 4), round(float(d["High"].max()), 4)]}


def etiqueta_zona(z: dict, precio: float) -> str:
    """``N1: $lo-$hi | dist. a r_sup +x.x% | fuente`` (dist. siempre al limite r_sup; maximo 82 caracteres)."""
    lo, hi = float(z["r_inf"]), float(z["r_sup"])
    dist = dist_a_r_sup_pct(hi, precio)
    txt = (f"N{int(z.get('nivel', 1))}: ${lo:.2f}-${hi:.2f} | {ETIQUETA_DIST_RSUP} "
           f"{'n/d' if dist is None else f'{dist:+.1f}%'} | {z.get('fuente', '')}")
    return txt if len(txt) <= MAX_ETIQUETA_ZONA else txt[:MAX_ETIQUETA_ZONA - 3] + "..."


def bandas_zonas(zonas: list[dict] | None, precio: float, nivel_seleccionado: int | None = None) -> list[dict]:
    """Zonas N1-N4 -> bandas ``{nivel, lo, hi, sel, etiqueta}`` (``sel`` = fila seleccionada en la tabla). Descarta las
    zonas con limites no numericos o invertidos."""
    out = []
    for z in zonas or []:
        lo, hi = _num(z.get("r_inf")), _num(z.get("r_sup"))
        if lo is None or hi is None or hi < lo:
            continue
        nivel = int(z.get("nivel", 1))
        out.append({"nivel": nivel, "lo": round(lo, 4), "hi": round(hi, 4), "sel": nivel_seleccionado == nivel,
                    "etiqueta": etiqueta_zona(z, precio), "corta": f"N{nivel}  ${lo:,.2f} – ${hi:,.2f}"})
    return out


ID_FILA_SUPERADA = 100   # filas de la tabla: zonas activas id = nivel (1..4); superadas id = 100 + nivel (101..)
MOSTRAR_SUPERADOS_POR_DEFECTO = True


def zonas_superadas_vista(res: dict | None, resumenes: list[dict] | None = None) -> list[dict]:
    """Niveles superados a mostrar (INFORMATIVOS: nunca entran en ranking, scores, capital ni backtest): los de
    ``res["zonas_superadas"]`` (mismo metodo de anclas, calculado en main.py) mas los de calculos guardados del ticker
    (``resumenes`` = ``historial.Almacen.listar``) que el precio cerro por debajo despues de esa fecha. Numerados S1..Sk
    de la mas cercana al precio hacia arriba."""
    from src.levels import niveles_superados as ns
    res = res or {}
    propios = [dict(z) for z in res.get("zonas_superadas") or [] if _num(z.get("r_inf")) is not None
               and _num(z.get("r_sup")) is not None]
    try:
        hist_z = ns.superadas_desde_historial(resumenes, res.get("df"), res.get("precio_actual"),
                                              excluir=list(res.get("zonas") or []) + propios,
                                              calculo_actual=res.get("calculo_id"))
    except Exception:  # noqa: BLE001  (un resumen raro del historial nunca rompe la vista)
        hist_z = []
    return ns.numerar(propios + hist_z)


def etiqueta_superada(z: dict, precio: float) -> str:
    """``S1 superado 2026-11-19: $lo-$hi | dist. a r_sup +x.x% | fuente`` (maximo 82 caracteres)."""
    lo, hi = float(z["r_inf"]), float(z["r_sup"])
    dist = dist_a_r_sup_pct(hi, precio)
    f = z.get("fecha_cruce")
    txt = (f"S{int(z.get('nivel', 1))} superado{' ' + str(f) if f else ''}: ${lo:.2f}-${hi:.2f} | "
           f"{ETIQUETA_DIST_RSUP} {'n/d' if dist is None else f'{dist:+.1f}%'} | {z.get('fuente', '')}")
    return txt if len(txt) <= MAX_ETIQUETA_ZONA else txt[:MAX_ETIQUETA_ZONA - 3] + "..."


def bandas_superadas(superadas: list[dict] | None, precio: float, id_seleccionado: int | None = None) -> list[dict]:
    """Niveles superados -> bandas ``{nivel, lo, hi, sel, etiqueta, superada}`` (se dibujan discontinuas y en gris)."""
    out = []
    for z in superadas or []:
        lo, hi = _num(z.get("r_inf")), _num(z.get("r_sup"))
        if lo is None or hi is None or hi < lo:
            continue
        nivel = int(z.get("nivel", 1))
        out.append({"nivel": nivel, "lo": round(lo, 4), "hi": round(hi, 4), "superada": True,
                    "sel": id_seleccionado == ID_FILA_SUPERADA + nivel, "etiqueta": etiqueta_superada(z, precio),
                    "corta": f"S{nivel} superado"})
    return out


def filas_superadas(superadas: list[dict] | None, precio_actual: float | None = None) -> list[dict]:
    """Filas informativas de la tabla para los niveles superados: sin metricas de backtest ni capital (n/d)."""
    filas = []
    for z in superadas or []:
        n = int(z.get("nivel", len(filas) + 1))
        origen = "calculo del " + str(z.get("calculado_en")) if z.get("origen") == "historial" else ""
        filas.append({
            "id": ID_FILA_SUPERADA + n, "nivel": f"S{n}", "superado": True, "fecha_cruce": z.get("fecha_cruce") or "",
            "r_inf": float(z["r_inf"]), "r_sup": float(z["r_sup"]),
            "p_centro": float(z.get("p_centro", (z["r_inf"] + z["r_sup"]) / 2)),
            "ancho_pct": ancho_zona_pct(z, precio_actual), "dist_pct": distancia_zona(z, precio_actual),
            "familias": ", ".join(z.get("familias", [])) + (f" ({origen})" if origen else ""),
            "bounce": None, "fill_rate": None, "mae": None, "capital": None, "acciones": None, "entrada": None})
    return filas


def anclas_visibles(anclas_val: list[dict] | None, rango: tuple[float, float] | list[float] | None) -> list[dict]:
    """Anclas de valoracion dentro de [0.95 x minimo, 1.04 x maximo] del historial dibujado (igual criterio que antes)."""
    if not anclas_val or not rango:
        return []
    out = []
    for a in anclas_val:
        p = _num(a.get("precio"))
        if p is not None and rango[0] * 0.95 <= p <= rango[1] * 1.04:
            out.append({"tipo": str(a.get("tipo", "")), "precio": round(p, 4)})
    return out


def valor_justo_medio(vj: dict | None) -> dict | None:
    """UNICO punto de acceso al valor justo que se dibuja en Analisis: el del Escenario MEDIO.

    Hoy el agregado trae ``fair_value`` directo; cuando el motor devuelva escenarios (``{"medio": {...}, "pesimista":
    {...}}``) se toma ``medio`` (heredando ``incertidumbre``/``n_usados`` del padre si faltan). Adaptar aqui y solo aqui.
    """
    if not isinstance(vj, dict):
        return None
    medio = vj.get("medio")
    if isinstance(medio, dict):
        return {**{k: vj.get(k) for k in ("incertidumbre", "n_usados")}, **medio}
    return vj


def linea_valor_justo(vj: dict | None, precio: float) -> dict | None:
    """Linea del valor justo medio: ``{precio, etiqueta, fuera_de_rango}``; None sin valor justo valido.

    Etiqueta ``Fair Value Medio: $XXX (+XX% Upside)`` (+ `` · incert. Alta`` / `` · n=2`` con soporte debil). Fuera de
    [0.3x, 3x] el precio no se dibuja (no deforma la escala): solo el rotulo con la flecha y ``fuera_de_rango``.
    """
    m = valor_justo_medio(vj)
    v = _num((m or {}).get("fair_value"))
    if v is None or v <= 0:
        return None
    etiqueta = etiqueta_fair_value(v, m.get("upside_pct"), nota_soporte(m.get("incertidumbre"), m.get("n_usados")),
                                   nombre="Fair Value Medio")
    fuera = None
    if not (VJ_RANGO_EJE[0] * precio <= v <= VJ_RANGO_EJE[1] * precio):
        fuera = "arriba" if v > precio else "abajo"
        etiqueta += f" {'▲' if fuera == 'arriba' else '▼'} fuera de rango del eje"
    return {"precio": round(v, 4), "etiqueta": etiqueta, "fuera_de_rango": fuera}


def overlays_grafico(datos: dict | None, ticker: str, zonas: list[dict] | None, precio_actual: float | None,
                     anclas_val: list[dict] | None = None, nivel_seleccionado: int | None = None,
                     subtitulo: str | None = None, valor_justo: dict | None = None, regimen: bool = True,
                     vj_hist: dict | None = None, superadas: list[dict] | None = None) -> dict:
    """Parte LIGERA del grafico (cambia con toggles, seleccion de fila, capital y valor justo): bandas, anclas, precio,
    linea de valor justo medio y titulo. ``extras`` = precios que la escala debe poder incluir (zonas, valor justo, precio,
    anclas). ``superadas`` = niveles superados ya filtrados por el toggle (None/[] = no se dibujan). Con ``datos``
    vacio/None devuelve solo el titulo."""
    base = f"{ticker} - Mapa de niveles institucionales" if ticker and ticker != "-" else "Mapa de niveles institucionales"
    titulo = base + (f"  |  {subtitulo}" if subtitulo else "")
    if not datos or datos.get("vacio") or not datos.get("rango"):
        return {"titulo": titulo, "zonas": [], "anclas": [], "precio": None, "vj": None, "extras": [], "regimen": False,
                "vj_hist": None, "superadas": []}
    px = _num(precio_actual)
    if px is None:
        px = float(datos["c"][-1])
    bandas = bandas_zonas(zonas, px, nivel_seleccionado)
    anclas = anclas_visibles(anclas_val, datos["rango"])
    vj = linea_valor_justo(valor_justo, px)
    sup = bandas_superadas(superadas, px, nivel_seleccionado)
    extras = [v for b in bandas + sup for v in (b["lo"], b["hi"])] + [px] + [a["precio"] for a in anclas]
    if vj and not vj["fuera_de_rango"]:
        extras.append(vj["precio"])
    return {"titulo": titulo, "zonas": bandas, "anclas": anclas, "precio": round(px, 4), "vj": vj, "extras": extras,
            "regimen": bool(regimen and datos.get("regimen")), "vj_hist": vj_hist, "superadas": sup}


def regimen_json(serie_semanal: list[dict] | None, d: pd.DataFrame) -> dict | None:
    """Regimen llevado a la escala DIARIA de las velas ``d``, de forma CAUSAL: el valor de cada semana (cerrada el viernes)
    rige desde el lunes siguiente. ``sma`` = SMA de 30 semanas alineada con las velas (None antes de la primera semana con
    media); ``bandas`` = tramos consecutivos de la misma etapa ``{t0, t1, e}`` en segundos UNIX de las velas."""
    filas = [f for f in (serie_semanal or []) if f.get("fecha")]
    if not filas or d is None or not len(d):
        return None
    efectivo = pd.to_datetime([f["fecha"] for f in filas]) + pd.Timedelta(days=3)   # viernes -> lunes siguiente
    orden = np.argsort(efectivo.values, kind="stable")
    efectivo = efectivo[orden]
    filas = [filas[i] for i in orden]
    fechas = _naive_idx(d.index).normalize()
    pos = np.searchsorted(efectivo.values, fechas.values, side="right") - 1       # ultima semana vigente en cada vela
    t = _segundos(d.index)
    sma, etapa = [], []
    for k in pos:
        f = filas[k] if k >= 0 else None
        sma.append(_r(f.get("sma30w"), 2) if f else None)
        etapa.append(f.get("etapa") if f else None)
    bandas: list[dict] = []
    for i, e in enumerate(etapa):
        if e is None:
            continue
        if bandas and bandas[-1]["e"] == e and bandas[-1]["_i"] == i - 1:
            bandas[-1]["t1"], bandas[-1]["_i"] = t[i], i
        else:
            bandas.append({"t0": t[i], "t1": t[i], "e": int(e), "_i": i})
    for b in bandas:
        b.pop("_i")
    if not any(v is not None for v in sma) and not bandas:
        return None
    return {"sma": sma, "bandas": bandas}


NOTA_VJ_HIST = ("Valor justo histórico (reconstrucción ilustrativa con el método actual; pares, consenso y WACC no son "
                "point-in-time)")


def linea_vj_historica(serie: dict | None, datos: dict | None, etiqueta_ultimo: bool = True,
                       metodo: str | None = None) -> dict | None:
    """Linea ESCALONADA del valor justo historico para el grafico de Analisis (parte LIGERA del payload).

    Cada punto de ``serie`` (fechas ISO + ``valor_justo``) se lleva a la primera vela >= su fecha (el valor rige desde
    ahi); se quitan los nulos, se dejan solo los cambios de valor (escalones) y siempre el ultimo punto, que lleva el
    marcador redondo. ``etiqueta_ultimo`` False cuando la linea horizontal «Fair Value Medio» ya rotula el valor de hoy
    (sin etiquetas duplicadas). None sin datos."""
    if not serie or not datos or datos.get("vacio") or not datos.get("t"):
        return None
    fechas, vals = list(serie.get("fechas") or []), list(serie.get("valor_justo") or [])
    if not fechas:
        return None
    t_velas = np.asarray(datos["t"], dtype=np.int64)
    t_pts = np.asarray(_segundos(pd.to_datetime([str(f)[:10] for f in fechas])), dtype=np.int64)
    pos = np.searchsorted(t_velas, t_pts, side="left")
    puntos: dict[int, float] = {}
    for k, v in zip(pos, vals):
        v = _num(v)
        if v is None or v <= 0 or k >= len(t_velas):
            continue
        puntos[int(t_velas[k])] = round(v, 2)                 # varios puntos en la misma vela: gana el ultimo
    if not puntos:
        return None
    ts = sorted(puntos)
    t_out, v_out = [], []
    for i, t in enumerate(ts):
        if i == 0 or puntos[t] != v_out[-1] or i == len(ts) - 1:
            t_out.append(t)
            v_out.append(puntos[t])
    ult = v_out[-1]
    return {"t": t_out, "v": v_out, "ultimo": {"t": t_out[-1], "v": ult,
                                                 "etiqueta": f"Fair Value ${ult:,.2f}" if etiqueta_ultimo else ""},
            "nota": NOTA_VJ_HIST, "metodo": metodo, "clave": f"{metodo}|{len(t_out)}|{t_out[0]}|{t_out[-1]}|{ult}"}


def huella_datos(ticker: str | None, df: Any, form4: Any, r13f: Any, anios: int | None) -> tuple:
    """Clave barata de los datos pesados del grafico: si no cambia, no se reenvian las velas al navegador."""
    if not df_valido(df):
        return (ticker, None)

    def n(x: Any) -> int:
        return len(x) if isinstance(x, pd.DataFrame) else -1
    return (ticker, len(df), str(df.index[0]), str(df.index[-1]), round(float(df["Close"].iloc[-1]), 4),
            round(float(pd.to_numeric(df["Close"], errors="coerce").sum()), 2), n(form4), n(r13f), anios)


def js_actualizar(html_id: str, tema: dict | None = None, datos: dict | None = None, overlays: dict | None = None) -> str:
    """Sentencia JS ``NivelesGrafico.actualizar(id, {...})`` con el payload en JSON compacto (sin NaN)."""
    msg = {k: v for k, v in (("tema", tema), ("datos", datos), ("overlays", overlays)) if v is not None}
    return (f"NivelesGrafico.actualizar({json.dumps(html_id)},"
            f"{json.dumps(msg, separators=(',', ':'), allow_nan=False, ensure_ascii=False)});")


# --- Valor justo: logica pura (sin NiceGUI ni red) ---------------------------------------------------------
VJ_DEBOUNCE_S = 0.25   # espera tras mover un slider antes de recalcular (evita recalcular en cada pixel)
VJ_SLIDERS = {"wacc": (4.0, 16.0, 0.1), "g": (0.0, 5.0, 0.1), "mos": (0.0, 60.0, 1.0)}   # (min, max, paso) en %
ESTADOS_MODELO = ("activo", "outlier", "desactivado", "desactivado_perfil", "no_aplica")
NOMBRES_ESTADO = {"activo": "Activo", "outlier": "Outlier", "desactivado": "Desactivado por usuario",
                  "desactivado_perfil": "Desactivado por perfil", "no_aplica": "No aplica"}
# Diagnostico de valoracion (tarjeta 4). Umbral NOMBRADO y alineado con las bandas del grafico historico: el precio esta a
# +10 % o mas por encima del Valor Justo Medio (banda +10 %) => Sobrevalorada; a -10 % o mas por debajo (banda -10 %) =>
# Infravalorada; entre ambas => En linea. Es una etiqueta de lectura rapida, no una recomendacion.
UMBRAL_DIAGNOSTICO = 0.10
DIAGNOSTICOS = {"infra": "Infravalorada", "linea": "En línea", "sobre": "Sobrevalorada"}
# Nombres de las series del grafico historico (el tooltip JS las busca por nombre)
SERIE_PRECIO, SERIE_VJ = "Precio de mercado", "Valor justo medio"
SERIE_PROY, SERIE_PISO = "Proyección 12M (ilustrativa)", "Piso fundamental (Pesimista)"
BANDAS_ORDEN = ("-30%", "-20%", "-10%", "0%", "+10%", "+20%", "+30%")   # de abajo arriba; "0%" = el propio valor justo
MAX_SERIES_LOCAL, MAX_SERIES_NUBE = 8, 1          # series historicas retenidas por huella (nube: solo la ultima)
MAX_TICKERS_ESCANEO_NUBE = 5                      # tickers por escaneo en la nube (visor ligero; local sin limite)
PERIODO_LOCAL, PERIODO_NUBE = "10y", "3y"         # historial que se pide a yfinance


def periodo_consulta(nube: bool | None = None) -> str:
    """``periodo`` de ``analizar_ticker``: 10y en local (sin restricciones), 3y en la nube (visor ligero)."""
    return PERIODO_NUBE if (userdata.en_nube() if nube is None else nube) else PERIODO_LOCAL


def liberar_memoria() -> None:
    """``gc.collect()`` en la nube tras cada consulta o recalculo (512 MB); en local no hace falta."""
    if userdata.en_nube():
        gc.collect()


def con_alfa(color: str, alfa: float) -> str:
    """``#rrggbb`` + opacidad -> ``rgba(r,g,b,a)`` (las bandas del grafico derivan de PALETA, sin literales aparte)."""
    c = color.lstrip("#")
    r, g, b = (int(c[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alfa:.2f})"


def nota_soporte(incertidumbre: str | None, n_usados: int | None) -> str | None:
    """Nota de soporte debil del consolidado: ``n=2`` con menos de ``MIN_MODELOS_CONFIABLE`` modelos usados, ``incert. Alta``
    si la incertidumbre es Alta; None si el soporte es suficiente (o no se conoce)."""
    if n_usados is not None and n_usados < fv.MIN_MODELOS_CONFIABLE:
        return f"n={n_usados}"
    return "incert. Alta" if incertidumbre == "Alta" else None


def etiqueta_fair_value(valor: float, upside_pct: float | None, nota: str | None = None,
                        nombre: str = "Fair Value") -> str:
    """Etiqueta de la linea: ``Fair Value: $XXX (+XX% Upside)`` (o ``-XX%``) y, con soporte debil, `` · incert. Alta`` (o
    `` · n=2``); sin precio actual no hay porcentaje. ``nombre`` = ``Fair Value Medio`` en el grafico de Analisis."""
    base = (f"{nombre}: ${valor:,.2f}" if _num(upside_pct) is None
            else f"{nombre}: ${valor:,.2f} ({upside_pct:+.0f}% Upside)")
    return base + (f" · {nota}" if nota else "")


def diagnostico_valoracion(precio: float | None, valor_justo: float | None, incertidumbre: str | None = None,
                           n_usados: int | None = None) -> dict:
    """Diagnostico de la tarjeta 4: ``{clave, texto, premium_pct, debil}``.

    ``premium_pct`` = precio / valor justo - 1 (en %): >= ``UMBRAL_DIAGNOSTICO`` => "Sobrevalorada", <= -``UMBRAL_DIAGNOSTICO``
    => "Infravalorada", si no "En línea". ``debil`` = nota de soporte (``n=2`` / ``incert. Alta``) cuando el consolidado
    se apoya en pocos modelos o los modelos divergen: la tarjeta se atenua y la muestra. Sin datos: clave None."""
    px, v = _num(precio), _num(valor_justo)
    if px is None or v is None or v <= 0 or px <= 0:
        return {"clave": None, "texto": "n/d", "premium_pct": None, "debil": None}
    prem = round(px / v - 1.0, 9)      # sin ruido de coma flotante en el borde exacto (+-10 %)
    clave = "sobre" if prem >= UMBRAL_DIAGNOSTICO else "infra" if prem <= -UMBRAL_DIAGNOSTICO else "linea"
    return {"clave": clave, "texto": DIAGNOSTICOS[clave], "premium_pct": prem * 100.0,
            "debil": nota_soporte(incertidumbre, n_usados)}


def estado_modelo(modelo: dict, agregado: dict, activo_usuario: bool = True,
                  motivo_perfil: str | None = None) -> tuple[str, str]:
    """(clave, texto) del estado de un modelo: no_aplica > desactivado (por perfil o por usuario) > outlier > activo.

    ``motivo_perfil`` (no None) indica que el modelo esta apagado PORQUE el perfil sectorial lo desactiva por defecto y el
    usuario no lo ha tocado: "Desactivado por perfil: <motivo>". Si el usuario apaga un modelo que el perfil activa, es
    "Desactivado por usuario".

    Acepta el modelo de ``calcular_escenarios()["modelos"]`` (``aplicable``/``motivo`` + ``aplicable_medio``/``_pesimista``)
    o el de un escenario (``motivo_exclusion``). ``agregado`` = el del Escenario Medio (outliers). Si el modelo solo aplica
    en el Pesimista (p. ej. EPV con ingresos que crecen mas de 20 %), sigue "activo" y el texto lo aclara."""
    if not modelo.get("aplicable"):
        return "no_aplica", f"No aplica: {modelo.get('motivo_exclusion') or modelo.get('motivo') or 'sin datos'}"
    if not activo_usuario:
        if motivo_perfil is not None:
            return "desactivado_perfil", f"{NOMBRES_ESTADO['desactivado_perfil']}: {motivo_perfil or 'no encaja con el sector'}"
        return "desactivado", NOMBRES_ESTADO["desactivado"]
    if modelo["id"] in (agregado or {}).get("modelos_outlier", []):
        return "outlier", "Outlier: excluido del promedio (filtro IQR)"
    if modelo.get("aplicable_medio") is False and modelo.get("aplicable_pesimista"):
        return "activo", f"Activo solo en el Pesimista (Medio: {modelo.get('motivo_medio') or 'no aplica'})"
    return "activo", NOMBRES_ESTADO["activo"]


def ids_por_familia(familia: str) -> list[str]:
    return [i for i, _, f in fv.MODELOS if f == familia]


# --- Modo InvestingPro (Finbox): reproduccion de su metodologia publica (src/levels/fair_value_ip.py) -----------------
VJ_METODOS = {"ip": "InvestingPro (Finbox)", "propio": "Motor propio"}
VJ_METODO_DEFECTO = "ip"          # el usuario compara con InvestingPro: es el metodo por defecto
METODO_IP = "promedio_simple_investingpro"
IP_OUTLIER_ALTO, IP_OUTLIER_BAJO = 2.0, 0.4   # respaldo si el modulo no los expone (metodologia publica de Finbox)
AVISO_IP = ("Reproducción a partir de la metodología PÚBLICA de InvestingPro (Finbox): media simple de los modelos, "
            "excluyendo los que valen más de 2× o menos de 0,4× el precio. Finbox no publica sus pares, su prima de riesgo "
            "ni su g por defecto, así que las cifras no coincidirán exactamente con las de InvestingPro.")
_MODULO_IP: dict[str, Any] = {}


def modulo_ip() -> Any:
    """``src.levels.fair_value_ip`` o None si aun no existe o falla al importar (se reintenta si cambia el archivo)."""
    ruta = userdata.recurso("src", "levels", "fair_value_ip.py")
    try:
        mt = os.path.getmtime(ruta)
    except OSError:
        mt = None
    if _MODULO_IP.get("mtime") == mt and "mod" in _MODULO_IP:
        return _MODULO_IP["mod"]
    mod, err = None, None
    try:
        import importlib
        mod = importlib.import_module("src.levels.fair_value_ip")
        if mt is not None and _MODULO_IP.get("mtime") not in (None, mt):
            mod = importlib.reload(mod)
        if not hasattr(mod, "calcular_escenarios_ip"):
            mod, err = None, "fair_value_ip no define calcular_escenarios_ip"
    except Exception as e:  # noqa: BLE001
        mod, err = None, f"{type(e).__name__}: {e}"
    _MODULO_IP.update(mtime=mt, mod=mod, error=err)
    return mod


def error_modulo_ip() -> str | None:
    return _MODULO_IP.get("error") or (None if _MODULO_IP.get("mod") else "módulo fair_value_ip no disponible")


def umbrales_outlier_ip(mod: Any = None) -> tuple[float, float]:
    """(alto, bajo): excluido si el modelo vale > alto x precio o < bajo x precio (constantes del modulo si existen)."""
    mod = mod if mod is not None else _MODULO_IP.get("mod")
    alto = _num(getattr(mod, "OUTLIER_ALTO", None) or getattr(mod, "OUTLIER_MAX_X", None)) or IP_OUTLIER_ALTO
    bajo = _num(getattr(mod, "OUTLIER_BAJO", None) or getattr(mod, "OUTLIER_MIN_X", None)) or IP_OUTLIER_BAJO
    return alto, bajo


def calcular_ip(entradas: Any, ticker: str | None, params: Any, activos: list[str] | None, margen: float | None,
                precio: float | None, reactivar: list[str] | None = None) -> dict:
    """``fair_value_ip.calcular_escenarios_ip`` (consulta pares y consenso en yfinance con cache: llamar FUERA del hilo de
    eventos). ``reactivar`` = outliers por precio que el usuario vuelve a marcar. Lanza si el modulo no existe o la respuesta
    no tiene el formato de ``calcular_escenarios``."""
    mod = modulo_ip()
    if mod is None:
        raise RuntimeError(error_modulo_ip() or "módulo fair_value_ip no disponible")
    import inspect as _insp
    tk_obj = None
    if ticker:
        try:
            import yfinance as yf
            tk_obj = yf.Ticker(ticker)          # perezoso: la red solo se usa dentro del motor (pares / consenso)
        except Exception:  # noqa: BLE001
            tk_obj = None
    kw = {"ticker": ticker, "tk_obj": tk_obj, "params": params, "modelos_activos": activos, "margen_seguridad": margen,
          "precio_actual": precio, "reactivar_outliers": list(reactivar or [])}
    acepta = _insp.signature(mod.calcular_escenarios_ip).parameters
    if not any(p_.kind == p_.VAR_KEYWORD for p_ in acepta.values()):
        kw = {k: v for k, v in kw.items() if k in acepta}
    esc = mod.calcular_escenarios_ip(entradas, **kw)
    if not isinstance(esc, dict) or "medio" not in esc or "modelos" not in esc:
        raise RuntimeError("respuesta de calcular_escenarios_ip sin 'medio' / 'modelos'")
    return esc


def ip_admite_params() -> bool:
    """True si ``calcular_escenarios_ip`` recibe ``params`` (el motor IP toma el WACC y el margen de los sliders; g no)."""
    mod = _MODULO_IP.get("mod")
    if mod is None:
        return False
    import inspect as _insp
    return "params" in _insp.signature(mod.calcular_escenarios_ip).parameters


def marcados_ip(esc: dict | None) -> dict[str, bool]:
    """Casillas del modo IP = modelos que entran en la media simple (``medio.modelos_usados``); sin esa clave, activo por
    defecto, aplicable y no excluido por precio."""
    usados = ((esc or {}).get("medio") or {}).get("modelos_usados")
    out = {}
    for m in (esc or {}).get("modelos") or []:
        if usados is not None:
            out[m["id"]] = m["id"] in usados
        else:
            out[m["id"]] = (bool(m.get("activo", m.get("activo_por_defecto", True))) and not m.get("outlier_precio")
                            and bool(m.get("aplicable", True)))
    return out


activos_por_defecto_ip = marcados_ip   # con modelos_activos=None, las casillas de InvestingPro


def argumentos_ip(marcados: dict[str, bool] | None, esc: dict | None, precio: float | None,
                  alto: float = IP_OUTLIER_ALTO, bajo: float = IP_OUTLIER_BAJO) -> tuple[list[str] | None, list[str]]:
    """(``modelos_activos``, ``reactivar_outliers``) para el motor IP desde las casillas del usuario: None = las de
    InvestingPro. Los excluidos por precio siguen en ``modelos_activos`` (el motor los aparta) salvo que el usuario los
    marque, en cuyo caso van tambien en ``reactivar``."""
    if marcados is None:
        return None, []
    fuera = {m["id"] for m in (esc or {}).get("modelos") or [] if fuera_de_banda_ip(m, precio, alto, bajo)}
    activos = sorted({i for i, v in marcados.items() if v} | fuera)
    reactivar = sorted(i for i, v in marcados.items() if v and i in fuera)
    return activos, reactivar


def fuera_de_banda_ip(m: dict, precio: float | None, alto: float = IP_OUTLIER_ALTO, bajo: float = IP_OUTLIER_BAJO) -> bool:
    """True si el modelo vale mas de ``alto`` x precio o menos de ``bajo`` x precio (o el motor lo marco como outlier)."""
    v, px = _num(m.get("precio_medio")), _num(precio)
    if m.get("outlier_precio"):
        return True
    return bool(v and px and (v > alto * px or v < bajo * px))


def estado_modelo_ip(m: dict, marcado: bool, precio: float | None, alto: float = IP_OUTLIER_ALTO,
                     bajo: float = IP_OUTLIER_BAJO) -> tuple[str, str]:
    """(clave, texto) del estado de un modelo en modo InvestingPro: no aplica > excluido por precio > desactivado por
    defecto (EPV) > desactivado por usuario; marcado = incluido en la media simple."""
    if not m.get("aplicable", True):
        return "no_aplica", f"No aplica: {m.get('motivo') or 'sin datos'}"
    v, px = _num(m.get("precio_medio")), _num(precio)
    lado = (f">{_es(alto, 0)}×" if v > px else f"<{_es(bajo, 1)}×") if (v and px) else f">{_es(alto, 0)}× / <{_es(bajo, 1)}×"
    fuera = fuera_de_banda_ip(m, precio, alto, bajo)
    if marcado:
        return ("activo", "Incluido en la media" + (f" (reactivado por ti; InvestingPro lo excluye por {lado} el precio)"
                                                    if fuera else ""))
    if m.get("activo_por_defecto") is False:
        return "desactivado_perfil", "Desactivado por defecto" + (f": {m['motivo_perfil']}" if m.get("motivo_perfil") else
                                                                  " (como en InvestingPro)")
    if fuera:
        return "outlier", f"Excluido: {lado} el precio (regla de InvestingPro)"
    return "desactivado", NOMBRES_ESTADO["desactivado"]


def serie_ip_para_ui(serie_ip: dict | None, df: Any) -> dict | None:
    """Serie historica IP (``{fechas, valor_justo, n_modelos, notas}``, escalonada) al formato de la grafica compacta:
    precio de cierre en cada fecha y el ultimo punto como ancla. None si no hay puntos."""
    if not serie_ip or not serie_ip.get("fechas"):
        return None
    fechas = [str(f)[:10] for f in serie_ip["fechas"]]
    vj = [_num(v) for v in serie_ip.get("valor_justo") or []][:len(fechas)]
    precio: list[float | None] = [None] * len(fechas)
    if df_valido(df):
        c = pd.Series(pd.to_numeric(df["Close"], errors="coerce").values, index=_naive_idx(df.index).normalize())
        c = c[~c.index.duplicated(keep="last")].sort_index()
        pos = c.index.searchsorted(pd.to_datetime(fechas), side="right") - 1
        precio = [None if k < 0 else _r(c.iloc[k], 4) for k in pos]
    ult = next(((f, v) for f, v in zip(reversed(fechas), reversed(vj)) if v is not None), None)
    return {"fechas": fechas, "valor_justo": vj, "precio": precio, "puntos_trimestrales": [], "bandas": {},
            "proyeccion": {}, "ancla": {"fecha": ult[0], "valor_justo": ult[1]} if ult else None,
            "notas": list(serie_ip.get("notas") or []), "n_modelos": serie_ip.get("n_modelos"), "escalonada": True}


# --- Perfil sectorial del motor (enrutador): modelos por defecto, motivos y chip de metodologia ------------------------
def perfil_de(esc: dict | None) -> dict | None:
    """``esc["perfil"]`` normalizado (``id``, ``nombre``, ``descripcion``, ``modelos_por_defecto``,
    ``desactivados_por_defecto`` como dict id -> motivo, ``reglas_aplicadas``) o None si el motor no lo expone."""
    pf = (esc or {}).get("perfil")
    if not isinstance(pf, dict) or not (pf.get("nombre") or pf.get("id")):
        return None
    des = pf.get("desactivados_por_defecto") or {}
    if isinstance(des, (list, tuple)):
        tmp = {}
        for x in des:
            if isinstance(x, dict) and x.get("id"):
                tmp[x["id"]] = str(x.get("motivo") or "")
            elif isinstance(x, (list, tuple)) and x:
                tmp[str(x[0])] = str(x[1]) if len(x) > 1 else ""
            elif isinstance(x, str):
                tmp[x] = ""
        des = tmp
    reglas = pf.get("reglas_aplicadas") or []
    if isinstance(reglas, str):
        reglas = [reglas]
    return {"id": pf.get("id"), "nombre": str(pf.get("nombre") or pf.get("id")), "descripcion": str(pf.get("descripcion") or ""),
            "modelos_por_defecto": list(pf.get("modelos_por_defecto") or []),
            "desactivados_por_defecto": {str(k): str(v or "") for k, v in dict(des).items()},
            "reglas_aplicadas": [str(r) for r in reglas]}


def activos_por_defecto(esc: dict | None) -> dict[str, bool]:
    """Casillas iniciales de un ticker segun su perfil: ``modelos[i]["activo_por_defecto"]`` si viene; si no,
    ``perfil["modelos_por_defecto"]``; sin perfil (motor anterior) todos activos. Cubre TODOS los ids de ``fv.MODELOS``."""
    pf = perfil_de(esc)
    por_fila = {m["id"]: bool(m["activo_por_defecto"]) for m in (esc or {}).get("modelos") or []
                if isinstance(m, dict) and "activo_por_defecto" in m}
    defecto = set(pf["modelos_por_defecto"]) if pf and pf["modelos_por_defecto"] else None
    out = {}
    for i in fv.IDS_MODELOS:
        if i in por_fila:
            out[i] = por_fila[i]
        elif defecto is not None:
            out[i] = i in defecto and i not in (pf or {}).get("desactivados_por_defecto", {})
        else:
            out[i] = True
    return out


def motivos_perfil(esc: dict | None) -> dict[str, str]:
    """id -> motivo de los modelos que el perfil desactiva por defecto (``motivo_perfil`` por fila o la lista del perfil)."""
    out = dict((perfil_de(esc) or {}).get("desactivados_por_defecto") or {})
    for m in (esc or {}).get("modelos") or []:
        if isinstance(m, dict) and m.get("activo_por_defecto") is False:
            out[m["id"]] = str(m.get("motivo_perfil") or out.get(m["id"]) or "")
    return out


def texto_chip_metodologia(esc: dict | None) -> tuple[str, str]:
    """(texto del chip, tooltip): "Metodología: Tech / asset-light" y la descripcion + reglas aplicadas del perfil.
    Sin perfil: ("", "")."""
    pf = perfil_de(esc)
    if pf is None:
        return "", ""
    tip = pf["descripcion"]
    if pf["reglas_aplicadas"]:
        tip = (tip + " " if tip else "") + "Reglas aplicadas: " + "; ".join(pf["reglas_aplicadas"]) + "."
    n_off = len(motivos_perfil(esc))
    if n_off:
        tip += f" Modelos desactivados por defecto: {n_off} (puedes activarlos en el detalle de modelos)."
    return f"Metodología: {pf['nombre']}", tip.strip()


def valor_justo_de_entradas(entradas: Any, params: "fv.ParametrosValoracion | None" = None,
                            activos: dict[str, bool] | None = None, precio: float | None = None) -> dict | None:
    """Agregado del Escenario MEDIO (con ``modelos``) desde las entradas livianas; None si no hay entradas. Sin red."""
    if not entradas:
        return None
    e = entradas if isinstance(entradas, fv.EntradasValoracion) else fv.EntradasValoracion.desde_dict(entradas)
    p = params or fv.ParametrosValoracion()
    ids = None if activos is None else [i for i, v in activos.items() if v]
    return fv.valor_justo(e, p, ids, precio if precio is not None else e.precio)


def resumen_valor_justo(res: dict, params: "fv.ParametrosValoracion | None" = None) -> dict | None:
    """Resumen liviano (fair_value Medio, upside, incertidumbre) para el ranking de la Watchlist; None sin entradas."""
    agg = valor_justo_de_entradas(res.get("entradas_valoracion"), params, None, res.get("precio_actual"))
    if agg is None:
        return None
    return {k: agg.get(k) for k in ("fair_value", "upside_pct", "incertidumbre", "n_usados", "cv")}


SERIE_RATIO_MAX = 10.0   # un punto historico con valor justo > 10x (o < 1/10) del precio de ese dia se trata como dato corrupto


def sanear_serie(serie: dict | None) -> tuple[dict | None, int]:
    """(serie sin puntos absurdos, cuantos se descartaron). Un valor justo mas de ``SERIE_RATIO_MAX`` veces mayor (o menor)
    que el precio del mismo dia casi siempre es un dato por accion erroneo en un reporte antiguo (p. ej. KO 2017: ~24 M USD):
    deformaria toda la escala. Esos puntos pasan a None (la curva y sus bandas se interrumpen) y se avisa en las notas; el
    motor (``fair_value``) no se toca. La serie original no se modifica."""
    if not serie or not serie.get("fechas"):
        return serie, 0
    vj, px = serie.get("valor_justo") or [], serie.get("precio") or []
    malos = {i for i, (v, p) in enumerate(zip(vj, px))
             if v is not None and p and (v > SERIE_RATIO_MAX * p or v < p / SERIE_RATIO_MAX)}
    if not malos:
        return serie, 0

    def limpia(lista: list) -> list:
        return [None if i in malos else v for i, v in enumerate(lista)]
    out = {**serie, "valor_justo": limpia(vj), "bandas": {k: limpia(v) for k, v in (serie.get("bandas") or {}).items()},
           "notas": list(serie.get("notas") or []) + [
               f"{len(malos)} punto(s) de la serie se omiten del gráfico: el valor justo difería más de {SERIE_RATIO_MAX:.0f}x "
               "del precio de ese día (probable dato por acción erróneo en un reporte antiguo de SEC EDGAR)."]}
    return out, len(malos)


def calcular_serie_ip(entradas: Any, df: Any, ticker: str | None, activos: list[str] | None, anios: int | None,
                      params: Any = None) -> dict:
    """Serie historica del Fair Value del modo InvestingPro (``fair_value_ip.serie_fair_value_ip_historica``, escalonada)
    adaptada a la grafica (``serie_ip_para_ui``). Nunca lanza; sin la funcion devuelve una serie vacia con nota."""
    vacia = {"fechas": [], "valor_justo": [], "precio": [], "bandas": {}, "proyeccion": {}, "ancla": None}
    mod = modulo_ip()
    fn = getattr(mod, "serie_fair_value_ip_historica", None)
    if fn is None:
        return {**vacia, "notas": ["El motor InvestingPro aún no ofrece serie histórica."], "error": True}
    try:
        import inspect as _insp
        kw = {"ticker": ticker, "modelos_activos": activos, "anios": anios, "params": params}
        acepta = _insp.signature(fn).parameters
        if not any(p_.kind == p_.VAR_KEYWORD for p_ in acepta.values()):
            kw = {k: v for k, v in kw.items() if k in acepta}
        s_ip = fn(entradas, df, **kw)
    except Exception as e:  # noqa: BLE001
        return {**vacia, "notas": [f"No se pudo construir la serie InvestingPro: {type(e).__name__}: {e}"], "error": True}
    out = serie_ip_para_ui(s_ip, df)
    return out or {**vacia, "notas": list((s_ip or {}).get("notas") or ["Sin puntos históricos InvestingPro."])}


def calcular_serie(entradas: Any, df: Any, params: "fv.ParametrosValoracion", activos: list[str], anios: int | None) -> dict:
    """Serie historica del Valor Justo Medio (``fv.serie_valor_justo_historica``) tolerante a fallos: nunca lanza.

    Pensada para ``asyncio.to_thread``: frio ~0.25 s, caliente (cache SQLite local) < 20 ms."""
    try:
        return fv.serie_valor_justo_historica(entradas, df, params, modelos_activos=activos, anios=anios)
    except Exception as e:  # noqa: BLE001
        return {"fechas": [], "valor_justo": [], "precio": [], "bandas": {}, "proyeccion": {}, "ancla": None,
                "notas": [f"No se pudo construir la serie histórica: {type(e).__name__}: {e}"], "error": True}


# --- Opciones ECharts (funciones puras: JSON sin NiceGUI; los colores salen de PALETA) -----------------------------------
def _estilo_base() -> dict:
    return {"backgroundColor": BG_PANEL, "textStyle": {"color": TXT, "fontFamily": "Roboto, 'Segoe UI', sans-serif"},
            "animation": False}


def _js_tooltip_historico() -> str:
    """Formatter JS del tooltip: Fecha, Precio, Valor Justo Medio y % Sobre/Infravalorado (precio vs valor justo EN ESA fecha)."""
    cfg = {"px": SERIE_PRECIO, "vj": SERIE_VJ, "pr": SERIE_PROY, "ok": OK_TXT, "mal": ERROR_TXT, "muted": MUTED}
    return ("""(ps) => {
  const C = __C__;
  const pick = (n) => ps.find((p) => p.seriesName === n);
  const val = (p) => (p && Array.isArray(p.value) && p.value[1] != null) ? Number(p.value[1]) : null;
  const usd = (v) => v == null ? 'n/d' : '$' + v.toFixed(2).replace(/\\B(?=(\\d{3})+(?!\\d))/g, ',');
  const px = val(pick(C.px)), vj = val(pick(C.vj)), pr = val(pick(C.pr));
  const ref = vj != null ? vj : pr;
  const fecha = String(ps[0].value[0]).slice(0, 10);
  let h = '<b>Fecha:</b> ' + fecha + '<br/><b>Precio:</b> ' + usd(px)
        + '<br/><b>Valor Justo Medio' + (vj == null && pr != null ? ' (proyección ilustrativa)' : '') + ':</b> ' + usd(ref);
  if (px != null && ref != null && ref > 0) {
    const d = (px / ref - 1) * 100;
    const t = d > 0 ? 'Sobrevalorado' : (d < 0 ? 'Infravalorado' : 'En línea');
    const c = d > 0 ? C.mal : (d < 0 ? C.ok : C.muted);
    h += '<br/><b>% Sobre/Infravalorado:</b> <span style="color:' + c + ';font-weight:600">' + (d > 0 ? '+' : '')
       + d.toFixed(1) + ' % (' + t + ')</span>';
  }
  return h;
}""").replace("__C__", json.dumps(cfg, ensure_ascii=False))


def _degradado(color: str, a_arriba: float, a_abajo: float) -> dict:
    return {"type": "linear", "x": 0, "y": 0, "x2": 0, "y2": 1,
            "colorStops": [{"offset": 0, "color": con_alfa(color, a_arriba)},
                           {"offset": 1, "color": con_alfa(color, a_abajo)}]}


def opciones_historico(serie: dict | None, esc: dict | None = None, mensaje: str | None = None) -> dict:
    """Opciones ECharts del grafico historico estilo GuruFocus.

    Series (SIEMPRE las mismas 10, para que ``set_option`` fusione sin recrear el grafico): 7 lineas apiladas
    ``-30% .. +30%`` (las diferencias entre bandas forman las areas con degradado: magenta para -10/-20/-30 %, cian para
    +10/+20/+30 %), la curva del valor justo Medio (continua), la proyeccion 12M (punteada, ILUSTRATIVA) y el precio de
    mercado. El Escenario Pesimista actual es una linea horizontal (``markLine``). Con ``serie`` vacia/None solo muestra
    ``mensaje``. Las etiquetas porcentuales van en el borde derecho (``endLabel``)."""
    serie = serie or {}
    fechas = list(serie.get("fechas") or [])
    proy = serie.get("proyeccion") or {}
    pf = list(proy.get("fechas") or [])
    solape = bool(pf and fechas and pf[0] == fechas[-1])
    union = fechas + (pf[1:] if solape else pf)
    n_h, n_u = len(fechas), len(fechas) + (len(pf) - (1 if solape else 0))
    desfase = n_h - 1 if solape else n_h        # indice de la union donde empieza la proyeccion

    def r2(v: Any) -> float | None:
        v = _num(v)
        return None if v is None else round(v, 2)

    def completar(hist: list | None, proj: list | None) -> list[float | None]:
        out: list[float | None] = [r2(v) for v in (hist or [])] + [None] * (n_u - n_h)
        for j, v in enumerate(proj or []):
            k = desfase + j
            if n_h <= k < n_u:
                out[k] = r2(v)
        return out

    def par(vals: list) -> list:
        return [[f, v] for f, v in zip(union, vals)]

    bandas, bandas_p = serie.get("bandas") or {}, proy.get("bandas") or {}
    niveles: dict[str, list[float | None]] = {}
    for k in BANDAS_ORDEN:
        if k == "0%":
            niveles[k] = completar(serie.get("valor_justo"), proy.get("valor_justo"))
        else:
            niveles[k] = completar(bandas.get(k), bandas_p.get(k))
    colores = {"-30%": VJ_MAGENTA, "-20%": VJ_MAGENTA, "-10%": VJ_MAGENTA, "0%": VJ_MAGENTA,
               "+10%": VJ_CIAN, "+20%": VJ_CIAN, "+30%": VJ_CIAN}
    alfas = {"-20%": (0.28, 0.50), "-10%": (0.16, 0.32), "0%": (0.05, 0.16),
             "+10%": (0.16, 0.05), "+20%": (0.32, 0.16), "+30%": (0.50, 0.28)}
    series: list[dict] = []
    previo: list[float | None] | None = None
    for k in BANDAS_ORDEN:
        abs_ = niveles[k]
        if previo is None:
            datos = abs_
        else:
            datos = [None if (a is None or b is None) else round(a - b, 4) for a, b in zip(abs_, previo)]
        previo = abs_
        s: dict[str, Any] = {"name": k, "type": "line", "stack": "bandas", "symbol": "none", "smooth": False, "silent": True,
                             "z": 1, "emphasis": {"disabled": True}, "data": par(datos) if n_u else [],
                             "lineStyle": {"width": 0 if k == "0%" else 1, "color": con_alfa(colores[k], 0.85)}}
        if k != "-30%":
            s["areaStyle"] = {"color": _degradado(colores[k], *alfas[k])}
        if k != "0%":
            s["endLabel"] = {"show": True, "formatter": k, "color": colores[k], "fontSize": 11, "distance": 4}
        series.append(s)
    piso = _num(((esc or {}).get("pesimista") or {}).get("fair_value"))
    marca = {"symbol": "none", "silent": True, "animation": False, "data": []}
    if piso is not None:
        marca["data"] = [{"yAxis": round(piso, 2)}]
        marca["lineStyle"] = {"color": VJ_PESIMISTA, "type": "dashed", "width": 1.5}
        marca["label"] = {"show": True, "formatter": f"{SERIE_PISO} ${piso:,.2f}", "color": VJ_PESIMISTA,
                          "position": "insideStartTop", "fontSize": 11}
    vj_h = completar(serie.get("valor_justo"), None)
    vj_p = [None] * desfase + [r2(v) for v in (proy.get("valor_justo") or [])]
    vj_p = (vj_p + [None] * n_u)[:n_u] if n_u else []
    px_h = completar(serie.get("precio"), None)
    series += [
        {"name": SERIE_VJ, "type": "line", "symbol": "none", "smooth": False, "z": 10, "data": par(vj_h) if n_u else [],
         "lineStyle": {"width": 2.5, "color": COLOR_FAIR_VALUE}, "itemStyle": {"color": COLOR_FAIR_VALUE},
         "markLine": marca},
        {"name": SERIE_PROY, "type": "line", "symbol": "none", "smooth": False, "z": 10, "data": par(vj_p) if n_u else [],
         "lineStyle": {"width": 3, "type": "dotted", "color": COLOR_FAIR_VALUE}, "itemStyle": {"color": COLOR_FAIR_VALUE}},
        {"name": SERIE_PRECIO, "type": "line", "symbol": "none", "smooth": False, "z": 9, "data": par(px_h) if n_u else [],
         "lineStyle": {"width": 1.6, "color": COLOR_PRECIO}, "itemStyle": {"color": COLOR_PRECIO}}]
    eje = {"axisLine": {"lineStyle": {"color": BORDE}}, "axisLabel": {"color": MUTED}}
    opc = {**_estilo_base(),
           "title": {"text": mensaje or "", "left": "center", "top": "middle",
                     "textStyle": {"color": MUTED, "fontSize": 14, "fontWeight": "normal"}},
           "grid": {"left": 64, "right": 78, "top": 44, "bottom": 74},
           "legend": {"data": [SERIE_VJ, SERIE_PROY, SERIE_PRECIO], "top": 6, "textStyle": {"color": TXT, "fontSize": 12},
                      "icon": "roundRect"},
           "tooltip": {"trigger": "axis", "backgroundColor": BG_POPUP, "borderColor": BORDE, "textStyle": {"color": TXT, "fontSize": 12},
                       "axisPointer": {"type": "line", "lineStyle": {"color": MUTED}}, ":formatter": _js_tooltip_historico()},
           "xAxis": {"type": "time", **eje, "splitLine": {"show": False}},
           "yAxis": {"type": "value", "scale": True, **eje, "splitLine": {"lineStyle": {"color": GRILLA}},
                     "axisLabel": {"color": MUTED, ":formatter": "(v) => '$' + Math.round(v).toLocaleString('en-US')"}},
           "dataZoom": [{"type": "inside", "xAxisIndex": 0, "filterMode": "filter"},
                        {"type": "slider", "xAxisIndex": 0, "height": 22, "bottom": 10, "borderColor": BORDE,
                         "backgroundColor": BG_PAGINA, "fillerColor": con_alfa(ACENTO_TXT, 0.18),
                         "textStyle": {"color": MUTED}, "handleStyle": {"color": ACENTO_TXT, "borderColor": ACENTO_TXT},
                         "dataBackground": {"lineStyle": {"color": BORDE}, "areaStyle": {"color": con_alfa(BORDE, 0.35)}}}],
           "series": series}
    return opc


BARRAS_ALTO_FILA_ETIQUETA = 18   # px por fila de etiqueta de las lineas verticales (fuente 11 + padding)
BARRAS_TOP_LEYENDA = 34          # px reservados arriba para la leyenda


def filas_etiquetas_barras(valores: list[float | None]) -> dict[int, int]:
    """Fila (0 = la mas cercana al area de trazado) de la etiqueta de cada linea vertical presente, por indice.

    Cada linea tiene su propia fila (ordenadas de menor a mayor valor): dos lineas con valores casi iguales nunca
    comparten fila, asi que sus etiquetas no se pisan. Las lineas ausentes (None) no ocupan fila."""
    presentes = sorted((v, i) for i, v in enumerate(valores) if v is not None)
    return {i: fila for fila, (_v, i) in enumerate(presentes)}


def opciones_barras(esc: dict | None, precio: float | None = None, activos: dict[str, bool] | None = None,
                    mensaje: str | None = None) -> dict:
    """Opciones ECharts de las barras horizontales por modelo: DOS series (Escenario Medio y Pesimista) por modelo, lineas
    verticales del valor justo Medio, del piso Pesimista y del precio actual. Los desactivados salen atenuados y gris, los
    outliers en amarillo, los que no aplican sin barra (la etiqueta lo dice) y los de tope activo llevan ``· tope``."""
    esc = esc or {}
    modelos = list(esc.get("modelos") or [])
    med, pes = esc.get("medio") or {}, esc.get("pesimista") or {}
    activos = activos or {}
    px = _num(precio)
    fm, fp = _num(med.get("fair_value")), _num(pes.get("fair_value"))
    valores = [v for v in (px, fm, fp) if v]
    for m in modelos:
        for k, agg in (("precio_medio", med), ("precio_pesimista", pes)):
            v = _num(m.get(k))
            if v and m["id"] not in (agg.get("modelos_outlier") or []):
                valores.append(v)
    x_max = max(valores) * 1.25 if valores else 1.0
    nombres: list[str] = []
    datos = {"medio": [], "pesimista": []}
    for m in modelos:
        activo = bool(activos.get(m["id"], m.get("activo", True)))
        nombre = m["nombre"] + ("" if m.get("aplicable") else " · no aplica") + (" · desactivado" if m.get("aplicable") and not activo else "")
        nombres.append(nombre)
        for clave, agg, col in (("medio", med, VJ_ACTIVO), ("pesimista", pes, VJ_PESIMISTA)):
            v = _num(m.get(f"precio_{clave}"))
            if v is None or not m.get(f"aplicable_{clave}", m.get("aplicable")):
                datos[clave].append({"value": None})
                continue
            outlier = m["id"] in (agg.get("modelos_outlier") or [])
            color = VJ_INACTIVO if not activo else (AVISO_TXT if outlier else col)
            topes = m.get(f"topes_{clave}") or []
            txt = f"${v:,.2f}" + (" ▶" if v > x_max else "") + (" · outlier" if outlier and activo else "") \
                + (" · tope" if topes and activo and not outlier else "")
            datos[clave].append({"value": round(min(v, x_max), 2), "itemStyle": {"color": color, "opacity": 1.0 if activo else 0.45},
                                 "label": {"formatter": txt}})

    filas = filas_etiquetas_barras([fm, fp, px])

    def linea(valor: float | None, nombre: str, color: str, tipo: str, i: int) -> list[dict]:
        if valor is None:
            return []
        # Etiquetas escalonadas en una franja SOBRE el area de trazado (una fila por linea: nunca se pisan aunque los
        # valores sean casi iguales, ni tocan el eje inferior). Texto anclado a la linea: a su derecha, o a su izquierda
        # si la linea esta en el ultimo 40 % del eje (no se sale por el margen derecho).
        return [{"xAxis": round(valor, 2), "lineStyle": {"color": color, "type": tipo, "width": 2},
                 "label": {"show": True, "formatter": f"{nombre} ${valor:,.2f}", "position": "start", "color": color,
                           "fontSize": 11, "backgroundColor": BG_ETIQUETA, "padding": [1, 4],
                           "align": "right" if valor > 0.6 * x_max else "left", "verticalAlign": "bottom",
                           "distance": 4, "offset": [0, -BARRAS_ALTO_FILA_ETIQUETA * filas[i]]}}]
    marca_data = (linea(fm, "Valor justo Medio", COLOR_FAIR_VALUE, "dashed", 0) + linea(fp, "Piso Pesimista", VJ_PESIMISTA, "dashed", 1)
                  + linea(px, "Precio", COLOR_PRECIO, "solid", 2))
    n_filas = max(filas.values(), default=-1) + 1
    marca = {"symbol": "none", "silent": True, "animation": False, "data": marca_data}
    rotulo = {"show": True, "position": "right", "color": TXT, "fontSize": 11}
    series = [
        {"name": "Escenario Medio", "type": "bar", "barMaxWidth": 14, "itemStyle": {"color": VJ_ACTIVO}, "label": rotulo,
         "data": datos["medio"], "markLine": marca},
        {"name": "Escenario Pesimista", "type": "bar", "barMaxWidth": 14, "itemStyle": {"color": VJ_PESIMISTA}, "label": rotulo,
         "data": datos["pesimista"]}]
    return {**_estilo_base(),
            "title": {"text": mensaje or "", "left": "center", "top": "middle",
                      "textStyle": {"color": MUTED, "fontSize": 14, "fontWeight": "normal"}},
            "grid": {"left": 190, "right": 90, "top": BARRAS_TOP_LEYENDA + BARRAS_ALTO_FILA_ETIQUETA * n_filas + 8,
                     "bottom": 28},
            "legend": {"data": ["Escenario Medio", "Escenario Pesimista"], "top": 4, "textStyle": {"color": TXT, "fontSize": 12}},
            "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}, "backgroundColor": BG_POPUP, "borderColor": BORDE,
                        "textStyle": {"color": TXT, "fontSize": 12},
                        ":valueFormatter": "(v) => v == null ? 'No aplica' : '$' + Number(v).toFixed(2)"},
            "xAxis": {"type": "value", "min": 0, "max": round(x_max, 2), "axisLine": {"lineStyle": {"color": BORDE}},
                      "axisLabel": {"color": MUTED, ":formatter": "(v) => '$' + Math.round(v).toLocaleString('en-US')"},
                      "splitLine": {"lineStyle": {"color": GRILLA}}},
            "yAxis": {"type": "category", "inverse": True, "data": nombres, "axisLine": {"lineStyle": {"color": BORDE}},
                      "axisLabel": {"color": TXT, "fontSize": 11, "width": 180, "overflow": "truncate"}},
            "series": series}


def alto_barras(n_modelos: int) -> int:
    """Alto en px del grafico de barras segun el numero de modelos (2 barras por modelo)."""
    return max(420, 40 * n_modelos + 110 + BARRAS_ALTO_FILA_ETIQUETA * 2)   # + franja de etiquetas escalonadas


# --- Tarjeta "Fair Value" (estilo InvestingPro): KPIs y pistas de rango (logica pura, sin NiceGUI ni red) ---------------
SESIONES_52S = 252              # ultimas sesiones del df en CACHE para el rango de 52 semanas (si el motor no lo trae)
PISTA_PAD = 0.04                # margen de la escala comun de las pistas a cada lado (fraccion del rango)
PISTA_ANCHO_CIFRA_PCT = 15.0    # ancho estimado de una cifra "$1,234.56" en % de la pista (conservador: ~500 px de pista)
PISTA_FILA_PX = 16              # alto de cada fila de cifras bajo la barra
PISTA_ALTO_BASE_PX = 40         # cifra del marcador (18 px) + barra + aire


def _f_pos(v: Any) -> float | None:
    """float finito y > 0 (precios) o None."""
    f = _num(v)
    return f if f is not None and f > 0 else None


def rango_52_semanas(entradas: dict | None, df: Any = None) -> dict:
    """``{"min", "max", "origen"}`` del rango de 52 semanas: ``entradas_valoracion["min_52s"/"max_52s"]`` (contrato del
    motor) o, si no existen, las ultimas ``SESIONES_52S`` sesiones del df de precios en memoria (Low/High; Close si
    faltan). Sin datos: min y max None."""
    e = entradas or {}
    lo, hi = _f_pos(e.get("min_52s")), _f_pos(e.get("max_52s"))
    if lo is not None and hi is not None and lo <= hi:
        return {"min": lo, "max": hi, "origen": "motor"}
    if df_valido(df):
        cola = df.tail(SESIONES_52S)
        bajo = pd.to_numeric(cola["Low"] if "Low" in cola else cola["Close"], errors="coerce").dropna()
        alto = pd.to_numeric(cola["High"] if "High" in cola else cola["Close"], errors="coerce").dropna()
        if len(bajo) and len(alto):
            lo, hi = _f_pos(bajo.min()), _f_pos(alto.max())
            if lo is not None and hi is not None:
                return {"min": lo, "max": hi, "origen": "precios"}
    return {"min": None, "max": None, "origen": None}


def objetivos_analistas(entradas: dict | None, res: dict | None = None) -> dict | None:
    """``{"bajo", "alto", "medio", "mediana", "n"}`` de los precios objetivo de analistas o None sin cobertura.

    Fuentes, en orden: ``entradas_valoracion["analistas_*"]`` (contrato del motor), ``res["analistas"]`` y
    ``res["info"]`` (``targetLowPrice`` / ``targetHighPrice`` / ``targetMeanPrice`` / ``numberOfAnalystOpinions``)."""
    e, r = entradas or {}, res or {}
    cand = [(e.get("analistas_bajo"), e.get("analistas_alto"), e.get("analistas_medio"), e.get("analistas_mediana"),
             e.get("analistas_n"))]
    a = r.get("analistas") or {}
    cand.append((a.get("bajo"), a.get("alto"), a.get("medio"), a.get("mediana"), a.get("n")))
    i = r.get("info") or {}
    cand.append((i.get("targetLowPrice"), i.get("targetHighPrice"), i.get("targetMeanPrice"), i.get("targetMedianPrice"),
                 i.get("numberOfAnalystOpinions")))
    for bajo, alto, medio, mediana, n in cand:
        bajo, alto, medio, mediana = _f_pos(bajo), _f_pos(alto), _f_pos(medio), _f_pos(mediana)
        n = _num(n)
        if bajo is None or alto is None or bajo > alto or (n is not None and n <= 0):
            continue
        centro = medio if medio is not None else mediana
        if centro is None:
            continue
        return {"bajo": bajo, "alto": alto, "medio": centro, "mediana": mediana, "n": None if n is None else int(n)}
    return None


def rango_modelos(esc: dict | None) -> dict:
    """``{"min", "max", "n"}`` de los modelos VALIDOS USADOS del Escenario Medio (tras desactivar y filtrar outliers):
    ``esc["rango_modelos"]`` si el motor lo expone; si no, desde ``esc["modelos"]`` (``precio_medio``) y
    ``esc["medio"]["modelos_usados"]``."""
    esc = esc or {}
    rm = esc.get("rango_modelos") or (esc.get("medio") or {}).get("rango_modelos")
    if isinstance(rm, dict) and _f_pos(rm.get("min")) is not None and _f_pos(rm.get("max")) is not None:
        return {"min": _f_pos(rm["min"]), "max": _f_pos(rm["max"]), "n": int(rm.get("n") or 0)}
    usados = set((esc.get("medio") or {}).get("modelos_usados") or [])
    vals = [v for m in esc.get("modelos") or [] if m.get("id") in usados and m.get("aplicable_medio", m.get("aplicable"))
            for v in [_f_pos(m.get("precio_medio"))] if v is not None]
    if not vals:
        return {"min": None, "max": None, "n": 0}
    return {"min": min(vals), "max": max(vals), "n": len(vals)}


def resumen_tarjeta(esc: dict | None, precio: float | None, margen: float | None = None, ip: bool = False) -> dict:
    """Los 4 KPIs de la tarjeta (todo del Escenario Medio y del motor; nada inventado):

    - ``fair`` y ``mos`` (precio con el margen de seguridad vigente del slider);
    - ``upside_pct`` = (valor justo Medio - precio) / precio * 100, ``clase_up`` (vj-up-pos / vj-up-neg / vj-up-nd) y
      ``diag`` (``diagnostico_valoracion``: Infravalorada / En linea / Sobrevalorada, con ``debil`` si n<3 o incert. Alta);
    - ``incertidumbre``, ``cv`` y ``n_usados`` (la dispersion que ya calcula el motor);
    - ``piso`` (Escenario Pesimista) y ``techo`` (maximo de los modelos validos usados) para el Rango (Spread)."""
    esc = esc or {}
    med, pes = esc.get("medio") or {}, esc.get("pesimista") or {}
    px, fair = _f_pos(precio), _f_pos(med.get("fair_value"))
    up = None if px is None or fair is None else (fair - px) / px * 100.0
    mos = _num(margen)
    rm = rango_modelos(esc)
    dx = diagnostico_valoracion(px, fair, med.get("incertidumbre") if fair is not None else None, med.get("n_usados"))
    return {"fair": fair, "mos_pct": None if mos is None else mos * 100.0,
            "mos_precio": _num(med.get("margin_of_safety_price")) if fair is not None else None,
            "upside_pct": up, "clase_up": "vj-up-nd" if up is None else ("vj-up-pos" if up >= 0 else "vj-up-neg"),
            "diag": dx, "debil": bool(dx["debil"]),
            "incertidumbre": med.get("incertidumbre") if fair is not None else None, "cv": _num(med.get("cv")),
            "n_usados": med.get("n_usados"), "piso": rm["min"] if ip else _f_pos(pes.get("fair_value")), "techo": rm["max"],
            "n_rango": rm["n"],
            "upside_piso_pct": _num(pes.get("upside_pct"))}


def frase_diagnostico(dx: dict) -> str:
    """Texto del badge: "Sobrevalorada · precio +87 % sobre el valor justo" (y " · n=2" / " · incert. Alta" si el
    soporte es debil). El porcentaje es el del diagnostico (precio / valor justo - 1), distinto del Upside."""
    if not dx.get("clave"):
        return "n/d"
    p = dx["premium_pct"]
    if dx["clave"] == "linea":
        txt = f"{dx['texto']} · precio {p:+.0f} % vs valor justo (±{UMBRAL_DIAGNOSTICO * 100:.0f} %)"
    else:
        txt = f"{dx['texto']} · precio {abs(p):.0f} % {'sobre' if p > 0 else 'bajo'} el valor justo"
    return txt + (f" · {dx['debil']}" if dx.get("debil") else "")


def _filas_cifras(intervalos: list[tuple[float, float]]) -> list[int]:
    """Fila (0, 1, ...) de cada cifra: la primera fila donde su intervalo [ini, fin] (en % de la pista) no se cruza con
    otro ya colocado. Asi dos cifras cercanas nunca se pisan: la segunda baja una fila."""
    filas: list[list[tuple[float, float]]] = []
    out: list[int] = []
    for ini, fin in intervalos:
        for k, ocupados in enumerate(filas):
            if all(fin <= a or ini >= b for a, b in ocupados):
                ocupados.append((ini, fin))
                out.append(k)
                break
        else:
            filas.append([(ini, fin)])
            out.append(len(filas) - 1)
    return out


def _intervalo(pos: float, ancla: str, w: float = PISTA_ANCHO_CIFRA_PCT) -> tuple[float, float]:
    return {"start": (pos, pos + w), "end": (pos - w, pos), "center": (pos - w / 2, pos + w / 2)}[ancla]


def datos_pistas(esc: dict | None, precio: float | None, entradas: dict | None = None, df: Any = None,
                 res: dict | None = None, n_activos: int | None = None, ip: bool = False) -> dict:
    """Las 3 pistas de rango (Mercado 52 semanas, Objetivos de analistas, Modelos de valoracion) en una ESCALA COMUN.

    Devuelve ``{"escala": (lo, hi) | None, "precio": px, "precio_pct": %, "pistas": [...]}``; cada pista trae ``id``,
    ``titulo``, ``subtitulo``, ``min``/``max``/``marca`` (USD), sus posiciones en % (``pct_min``, ``pct_max``,
    ``pct_marca``), la ``ancla`` y la ``fila`` de cada cifra (escalonadas: nunca se pisan) y ``vacio`` (mensaje neutro si
    no hay datos; la pista conserva su alto y su alineacion)."""
    px = _f_pos(precio)
    r52 = rango_52_semanas(entradas, df)
    an = objetivos_analistas(entradas, res)
    med = (esc or {}).get("medio") or {}
    rm = rango_modelos(esc)
    piso = _f_pos(((esc or {}).get("pesimista") or {}).get("fair_value"))
    fair = _f_pos(med.get("fair_value"))
    if ip:                       # InvestingPro: el rango de los modelos es min-max de los usados (sin piso Pesimista)
        piso = None
    lo_mod = min(v for v in (piso, rm["min"]) if v is not None) if (piso or rm["min"]) else None
    n_act = rm["n"] if n_activos is None else n_activos
    pistas = [
        {"id": "mercado", "titulo": "Rango de Mercado", "subtitulo": "52 semanas", "min": r52["min"], "max": r52["max"],
         "marca": px, "nombre_marca": "Precio actual", "color": "mercado",
         "vacio": None if r52["min"] is not None and px is not None else "Sin datos de 52 semanas"},
        {"id": "analistas", "titulo": "Objetivos de Analistas",
         "subtitulo": (f"{an['n']} analista{'s' if an['n'] != 1 else ''}" if an and an.get("n") else
                       "analistas" if an else "sin cobertura"),
         "min": an["bajo"] if an else None, "max": an["alto"] if an else None, "marca": an["medio"] if an else None,
         "nombre_marca": "Objetivo medio", "color": "analistas", "vacio": None if an else "Sin cobertura de analistas"},
        {"id": "modelos", "titulo": "Modelos de Valoración",
         "subtitulo": (f"{rm['n']} modelo{'s' if rm['n'] != 1 else ''} usado{'s' if rm['n'] != 1 else ''} (media simple)"
                       if ip else
                       f"{n_act} modelo{'s' if n_act != 1 else ''} activo{'s' if n_act != 1 else ''}"
                       + (f" · {rm['n']} usados" if rm["n"] != n_act else "")),
         "min": lo_mod, "max": rm["max"] if rm["max"] is not None else fair, "marca": fair,
         "nombre_marca": "Valor justo Medio", "color": "modelos",
         "vacio": None if fair is not None and lo_mod is not None else "Sin modelos válidos para este ticker"}]
    vals = [v for p in pistas if not p["vacio"] for v in (p["min"], p["max"], p["marca"]) if v is not None]
    if px is not None:
        vals.append(px)
    escala = None
    if vals:
        lo, hi = min(vals), max(vals)
        if hi - lo < 1e-9 * max(1.0, hi):
            lo, hi = lo * 0.95, hi * 1.05
        pad = (hi - lo) * PISTA_PAD
        escala = (lo - pad, hi + pad)

    def pct(v: float | None) -> float | None:
        if v is None or escala is None:
            return None
        return round(min(100.0, max(0.0, (v - escala[0]) / (escala[1] - escala[0]) * 100.0)), 3)

    w = PISTA_ANCHO_CIFRA_PCT
    for p in pistas:
        p["pct_min"], p["pct_max"], p["pct_marca"] = pct(p["min"]), pct(p["max"]), pct(p["marca"])
        p["cifras"] = []
        if p["vacio"] or p["pct_marca"] is None:
            continue
        m = p["pct_marca"]
        p["ancla_marca"] = "start" if m < w / 2 else "end" if m > 100 - w / 2 else "center"
        ext = []   # cifras de los extremos bajo la barra: min a la izquierda de su punto, max a la derecha
        if p["pct_min"] is not None:
            ext.append(("min", p["min"], p["pct_min"], "end" if p["pct_min"] >= w else "start"))
        if p["pct_max"] is not None and (p["max"] != p["min"]):
            ext.append(("max", p["max"], p["pct_max"], "start" if p["pct_max"] <= 100 - w else "end"))
        filas = _filas_cifras([_intervalo(pos, anc) for _k, _v, pos, anc in ext])
        p["cifras"] = [{"clave": k, "valor": v, "pct": pos, "ancla": anc, "fila": f}
                       for (k, v, pos, anc), f in zip(ext, filas)]
    return {"escala": escala, "precio": px, "precio_pct": pct(px), "pistas": pistas}


COLORES_PISTA = {"mercado": (COLOR_PRECIO, MUTED), "analistas": (ACENTO_TXT, ACENTO_TXT),
                 "modelos": (COLOR_FAIR_VALUE, COLOR_FAIR_VALUE)}   # (marcador y cifra, tramo min-max con alfa)


def alto_pista(pista: dict) -> int:
    """Alto en px de una pista: base + una fila por cada fila de cifras bajo la barra."""
    filas = 1 + max((c["fila"] for c in pista.get("cifras") or []), default=0)
    return PISTA_ALTO_BASE_PX + PISTA_FILA_PX * filas


def html_pista(pista: dict, precio_pct: float | None) -> str:
    """HTML de una pista (divs con posiciones en %; colores de PALETA): barra base oscura, tramo min-max, linea tenue del
    precio (misma % en las 3 pistas = alineada), marcador con su cifra exacta encima y extremos debajo (escalonados)."""
    from html import escape
    col, col_tramo = COLORES_PISTA.get(pista.get("color"), (TXT, MUTED))
    alto = alto_pista(pista)
    partes = [f'<div class="vj-pista" data-pista="{escape(pista["id"])}" style="height:{alto}px">',
              '<div class="vj-pista-base"></div>']
    if precio_pct is not None:
        partes.append(f'<div class="vj-pista-precio" data-precio-pct="{precio_pct}" style="left:{precio_pct}%"></div>')
    if pista.get("vacio") or pista.get("pct_marca") is None:
        partes.append(f'<div class="vj-pista-vacia" data-vacio="1">{escape(pista.get("vacio") or "Sin datos")}</div></div>')
        return "".join(partes)
    a, b = pista.get("pct_min"), pista.get("pct_max")
    if a is not None and b is not None:
        partes.append(f'<div class="vj-pista-rango" style="left:{a}%;width:{max(b - a, 0.6):.3f}%;'
                      f'background:{con_alfa(col_tramo, 0.45)}"></div>')
    m = pista["pct_marca"]
    tr = {"start": "translateX(-7px)", "end": "translateX(calc(-100% + 7px))", "center": "translateX(-50%)"}
    partes.append(f'<div class="vj-pista-marca" data-marca-pct="{m}" style="left:{m}%;background:{col}" '
                  f'title="{escape(pista["nombre_marca"])}: ${pista["marca"]:,.2f}"></div>')
    partes.append(f'<div class="vj-pista-cifra" data-cifra="marca" style="left:{m}%;transform:{tr[pista["ancla_marca"]]};'
                  f'color:{col}">${pista["marca"]:,.2f}</div>')
    tx = {"start": "translateX(0)", "end": "translateX(-100%)"}
    for c in pista.get("cifras") or []:
        top = 36 + PISTA_FILA_PX * c["fila"]
        sep = "padding-left:4px" if c["ancla"] == "start" else "padding-right:4px"
        partes.append(f'<div class="vj-pista-ext" data-cifra="{c["clave"]}" data-fila="{c["fila"]}" '
                      f'style="left:{c["pct"]}%;top:{top}px;transform:{tx[c["ancla"]]};{sep}">'
                      f'{"mín" if c["clave"] == "min" else "máx"} ${c["valor"]:,.2f}</div>')
    partes.append("</div>")
    return "".join(partes)


def texto_metodo_ip() -> list[str]:
    """La metodologia de InvestingPro (Finbox) y su diferencia con el motor propio, en lenguaje simple (constantes del modulo
    IP si existe; si no, las de su metodologia publica)."""
    mod = modulo_ip()
    alto, bajo = umbrales_outlier_ip(mod)
    nombres = [n for _i, n, _f in getattr(mod, "MODELOS_IP", ())]
    n_pares = getattr(mod, "N_PARES", None)
    return [
        "Método InvestingPro (por defecto): reproduce el Fair Value de InvestingPro a partir de la metodología PÚBLICA de "
        "Finbox, su proveedor. El valor justo es la MEDIA SIMPLE de los modelos marcados: sin pesos por familia, sin filtro "
        f"IQR. Un modelo queda fuera si vale más de {_es(alto, 0)}× o menos de {_es(bajo, 1)}× el precio (puedes volver a "
        "marcarlo); Earnings Power Value arranca desmarcado, como en InvestingPro."
        + (f" Modelos: {', '.join(nombres)}." if nombres else ""),
        "Múltiplos: cada múltiplo objetivo es la media de tres referencias, el propio de la empresa, el de sus pares"
        + (f" (hasta {n_pares})" if n_pares else "") + " y el del sector. DCF a 5 y 10 años con valor terminal por "
        "múltiplo de salida (EBITDA o ingresos) o por crecimiento perpetuo; DDM estable y de varias etapas; P/FFO en REITs. "
        "El Rango (Spread) es el mínimo y el máximo de los modelos usados.",
        "En qué difiere del motor propio: el propio pondera las familias según cuántos modelos aportan, filtra outliers con "
        "IQR y con ±80 % de la mediana, aplica perfiles por sector y calcula un Escenario Pesimista de estrés duro. Por eso "
        "los dos métodos pueden dar cifras distintas para la misma empresa.",
        "Por qué no coincidirá exactamente con InvestingPro: Finbox no publica qué pares usa, su prima de riesgo de mercado ni "
        "su crecimiento terminal por defecto; aquí se usan pares de la misma industria según yfinance, la prima y la g del "
        "módulo y los datos de SEC EDGAR. Es una reproducción de su método, no sus cifras."]


def texto_guia_tarjeta() -> list[str]:
    """Guia breve «Cómo leer esta tarjeta» (umbrales leidos del codigo)."""
    return [*texto_metodo_ip(),
        "Valor justo promedio: el Escenario Medio de los modelos activos, ponderando cada familia según cuántos modelos "
        "aporta (con rendimientos decrecientes; los pesos del ticker se ven bajo las cifras); debajo, el precio con tu "
        "margen de seguridad (slider).",
        "Potencial (Upside): (valor justo − precio) / precio. Verde si el precio está por debajo del valor justo, rojo si "
        f"está por encima. Infravalorada / Sobrevalorada a partir de ±{UMBRAL_DIAGNOSTICO * 100:.0f} % del precio frente al "
        "valor justo; con menos de 3 modelos o incertidumbre Alta la lectura sale atenuada (soporte débil).",
        f"Incertidumbre: cuánto discrepan los modelos (coeficiente de variación, CV). Baja si CV < {_es(fv.CV_BAJO, 2)}, "
        f"Alta si CV > {_es(fv.CV_ALTO, 2)} o hay menos de {fv.MIN_MODELOS_CONFIABLE} modelos.",
        "Rango (Spread): del Piso fundamental (Escenario Pesimista, un estrés duro) al máximo de los modelos válidos usados.",
        "Las tres pistas comparten la misma escala horizontal: se comparan a simple vista. La línea vertical tenue es el "
        "precio actual. Mercado = mínimo y máximo de 52 semanas; Analistas = objetivos bajo, alto y medio (si hay "
        "cobertura); Modelos = del piso Pesimista o el mínimo de los modelos al máximo, con el valor justo Medio marcado.",
        "Metodología (chip junto a los pesos): el perfil sectorial que eligió el motor (p. ej. bancos, REITs o tecnología "
        "asset-light) y que decide qué modelos arrancan activos; pasa el ratón para ver sus reglas. Tus cambios en las "
        "casillas valen en este ticker; «Restaurar perfil» vuelve a los del perfil.",
        "ADRs y emisores extranjeros (p. ej. ASML, TSM): las cifras de los estados se convierten a la moneda de cotización "
        "con el tipo de cambio VIGENTE y por el ratio ADR (acciones ordinarias por título cotizado); no se aplica el tipo "
        "de cambio histórico de cada reporte. Los avisos bajo las cifras lo indican.",
        "Todo es una estimación con supuestos explícitos, no un precio objetivo ni una recomendación."]


def interpolar_valor_justo(serie: dict | None) -> list[float | None]:
    """Valor justo Medio por fecha de ``serie["fechas"]`` interpolado LINEALMENTE entre las fechas de publicacion de los
    ``puntos_trimestrales`` y el ancla (hoy). Solo para la grafica ILUSTRATIVA: entre dos reportes usa el siguiente (no es
    point-in-time entre reportes). Fuera del primer/ultimo nodo, None. Con menos de 2 nodos devuelve la curva del motor."""
    serie = serie or {}
    fechas = list(serie.get("fechas") or [])
    nodos: dict[str, float] = {}
    for p in serie.get("puntos_trimestrales") or []:
        v, f = _f_pos(p.get("valor_justo")), p.get("fecha_publicacion")
        if v is not None and f:
            nodos[str(f)[:10]] = v
    ancla = serie.get("ancla") or {}
    if _f_pos(ancla.get("valor_justo")) is not None and ancla.get("fecha"):
        nodos[str(ancla["fecha"])[:10]] = float(ancla["valor_justo"])
    if len(nodos) < 2 or not fechas:
        return [_num(v) for v in (serie.get("valor_justo") or [])] + [None] * max(0, len(fechas) - len(serie.get("valor_justo") or []))
    xs = sorted(nodos)
    x = pd.to_datetime(pd.Series(xs)).map(pd.Timestamp.toordinal).to_numpy(dtype=float)
    y = [nodos[k] for k in xs]
    t = pd.to_datetime(pd.Series(fechas)).map(pd.Timestamp.toordinal).to_numpy(dtype=float)
    vals = np.interp(t, x, y)
    return [None if (ti < x[0] or ti > x[-1]) else round(float(v), 4) for ti, v in zip(t, vals)]


SERIE_INFRA, SERIE_SOBRE = "Precio bajo el valor justo", "Precio sobre el valor justo"
TEXTO_ILUSTRATIVA = ("Ilustrativa: reconstrucción con el modelo actual, interpolada entre reportes; no point-in-time entre "
                     "reportes. El último punto (hoy) es el valor justo Medio vigente.")


def opciones_historico_compacto(serie: dict | None, esc: dict | None = None, mensaje: str | None = None) -> dict:
    """Grafica compacta (estilo fiscal.ai / GuruFocus): precio de mercado vs Valor Justo Medio interpolado entre reportes
    (sin escalones) y sombreado entre ambas lineas: verde donde el precio < valor justo, rojo donde precio > valor justo.

    Series fijas (``set_option`` fusiona sin recrear): base invisible del apilado, ``SERIE_INFRA`` (verde), ``SERIE_SOBRE``
    (rojo), ``SERIE_VJ`` (con el ancla de hoy marcada) y ``SERIE_PRECIO``. Sin bandas ni proyeccion."""
    serie = serie or {}
    fechas = list(serie.get("fechas") or [])
    vj = interpolar_valor_justo(serie) if fechas else []
    px = [_num(v) for v in (serie.get("precio") or [])][:len(fechas)]
    px += [None] * (len(fechas) - len(px))
    r2 = lambda v: None if v is None else round(v, 2)  # noqa: E731
    base, verde, rojo = [], [], []
    for p, v in zip(px, vj):
        if p is None or v is None:
            base.append(None), verde.append(None), rojo.append(None)
            continue
        base.append(r2(min(p, v)))
        verde.append(r2(max(v - p, 0.0)))
        rojo.append(r2(max(p - v, 0.0)))

    def par(vals: list) -> list:
        return [[f, val] for f, val in zip(fechas, vals)]
    sombra = {"type": "line", "stack": "sombra", "symbol": "none", "silent": True, "z": 1, "emphasis": {"disabled": True},
              "lineStyle": {"width": 0}, "tooltip": {"show": False}}
    ancla = serie.get("ancla") or {}
    marca: dict[str, Any] = {"data": [], "silent": True, "animation": False, "z": 30}
    if fechas and _f_pos(ancla.get("valor_justo")) is not None and vj and vj[-1] is not None:
        marca["data"] = [{"coord": [fechas[-1], r2(vj[-1])], "symbol": "circle", "symbolSize": 9,
                          "itemStyle": {"color": COLOR_FAIR_VALUE, "borderColor": BG_PANEL, "borderWidth": 2},
                          "label": {"show": True, "formatter": f"Hoy ${vj[-1]:,.2f}", "position": "top", "align": "right",
                                    "offset": [6, -2],
                                    "color": COLOR_FAIR_VALUE, "fontSize": 11, "fontWeight": "bold",
                                    "backgroundColor": BG_ETIQUETA, "padding": [1, 4]}}]
    series = [
        {**sombra, "name": "_base", "data": par(base)},
        {**sombra, "name": SERIE_INFRA, "data": par(verde), "areaStyle": {"color": con_alfa(OK_TXT, 0.28)},
         "itemStyle": {"color": con_alfa(OK_TXT, 0.7)}},
        {**sombra, "name": SERIE_SOBRE, "data": par(rojo), "areaStyle": {"color": con_alfa(ERROR_TXT, 0.30)},
         "itemStyle": {"color": con_alfa(ERROR_TXT, 0.7)}},
        {"name": SERIE_VJ, "type": "line", "symbol": "none", "smooth": 0.25, "z": 10, "data": par([r2(v) for v in vj]),
         "lineStyle": {"width": 2.2, "color": COLOR_FAIR_VALUE}, "itemStyle": {"color": COLOR_FAIR_VALUE},
         "markPoint": marca},
        {"name": SERIE_PRECIO, "type": "line", "symbol": "none", "smooth": False, "z": 9, "data": par([r2(v) for v in px]),
         "lineStyle": {"width": 1.4, "color": COLOR_PRECIO}, "itemStyle": {"color": COLOR_PRECIO}}]
    eje = {"axisLine": {"lineStyle": {"color": BORDE}}, "axisLabel": {"color": MUTED, "fontSize": 11}}
    return {**_estilo_base(),
            "title": {"text": mensaje or "", "left": "center", "top": "middle",
                      "textStyle": {"color": MUTED, "fontSize": 13, "fontWeight": "normal"}},
            "grid": {"left": 58, "right": 18, "top": 30, "bottom": 26},
            "legend": {"data": [SERIE_PRECIO, SERIE_VJ, SERIE_INFRA, SERIE_SOBRE], "top": 2, "itemWidth": 14,
                       "itemHeight": 8, "textStyle": {"color": TXT, "fontSize": 11}, "icon": "roundRect"},
            "tooltip": {"trigger": "axis", "backgroundColor": BG_POPUP, "borderColor": BORDE,
                        "textStyle": {"color": TXT, "fontSize": 12}, "axisPointer": {"type": "line", "lineStyle": {"color": MUTED}},
                        ":formatter": _js_tooltip_historico()},
            "xAxis": {"type": "time", **eje, "splitLine": {"show": False}},
            "yAxis": {"type": "value", "scale": True, **eje, "splitLine": {"lineStyle": {"color": GRILLA}},
                      "axisLabel": {"color": MUTED, "fontSize": 11, ":formatter": "(v) => '$' + Math.round(v).toLocaleString('en-US')"}},
            "dataZoom": [{"type": "inside", "xAxisIndex": 0, "filterMode": "filter"}],
            "series": series}


# --- Texto explicativo de los modelos (pestana Valor Justo, acordeon colapsable) ---------------------------------------
def _expl_modelos() -> dict[str, str]:
    t = fv.TOPE_MARGEN
    return {
        "dcf_5y_fcf": "Flujo de caja libre (FCF) proyectado 5 años + valor terminal en el año 5.",
        "dcf_10y_fcf": f"FCF proyectado {fv.N_ANIOS_DCF} años en 2 etapas (crece a {_pct(fv.FRACCION_CRECIMIENTO, 0)} del "
                       f"crecimiento fundamental los primeros {fv.ANIOS_ETAPA1} años y decae hasta g) + valor terminal.",
        "dcf_5y_ebitda": "Igual que el DCF 5 años pero parte del EBITDA convertido a flujo con su conversión histórica.",
        "dcf_10y_ebitda": f"DCF de {fv.N_ANIOS_DCF} años desde el EBITDA; el margen converge a la mediana histórica, con tope "
                          f"de {_pct(t['medio'], 0)} (Medio) / {_pct(t['pesimista'], 0)} (Pesimista) de los ingresos.",
        "dcf_5y_revenue": "Proyecta ingresos 5 años y los convierte en FCF con el margen histórico (con tope).",
        "dcf_10y_revenue": f"Proyecta ingresos {fv.N_ANIOS_DCF} años; el margen FCF converge a la mediana histórica "
                           f"(tope {_pct(t['medio'], 0)} / {_pct(t['pesimista'], 0)}).",
        "pe": "Ganancia por acción (EPS) x P/E objetivo (mediana histórica propia recortada, mezclada con el sector). Si el "
              "EPS contable (GAAP) está muy por debajo del esperado (p. ej. por la amortización de intangibles de una "
              "adquisición, como AVGO con VMware), mezcla el EPS forward de los analistas, descontado un año y con el "
              "múltiplo acotado por el sector.",
        "ev_ebitda": "EBITDA x EV/EBITDA objetivo, menos la deuda neta, por acción.",
        "ev_revenue": "Ingresos x EV/Ingresos objetivo, menos la deuda neta, por acción.",
        "ev_ocf": "Flujo de caja operativo (OCF) x EV/OCF objetivo, menos la deuda neta, por acción. El OCF no resta la "
                  "amortización de adquisiciones ni las inversiones del año: complementa al P/E y al P/FCF cuando el beneficio "
                  "contable o el capex lo distorsionan.",
        "pb": "Valor contable por acción x P/B objetivo.",
        "p_fcf": "FCF por acción x P/FCF objetivo.",
        "ddm": "Modelo de dividendos de Gordon: dividendo siguiente / (ke - g).",
        "epv": "Valor actual de las ganancias normalizadas SIN crecimiento (Greenwald); es un piso de crecimiento cero.",
        "graham": f"Raíz de {_es(fv.GRAHAM_FACTOR, 1)} x EPS x valor contable por acción.",
        "lynch": "PEG = 1: EPS x crecimiento del EPS (%), con tope de crecimiento (25 % Medio / 15 % Pesimista).",
        "dcf_5y_ebitda_exit": "DCF de 5 años desde el EBITDA, pero el valor terminal es un múltiplo de salida EV/EBITDA "
                              "(lo que pagaría el mercado al final) en vez del crecimiento perpetuo g.",
        "dcf_10y_ebitda_exit": "Como el anterior, a 10 años: valor terminal = EBITDA del último año x múltiplo de salida.",
        "dcf_10y_revenue_exit": "DCF de 10 años desde los ingresos con valor terminal por múltiplo de salida sobre ingresos "
                                "(útil cuando el margen aún no es estable).",
        "ev_fcf": "FCF x EV/FCF objetivo, menos la deuda neta, por acción (como P/FCF pero a nivel de empresa: neutral a "
                  "la deuda).",
        "exceso_retorno": "Bancos y aseguradoras: valor contable + valor actual del retorno en exceso (ROE − costo del "
                          "capital ke) x patrimonio. Si el ROE no supera a ke, vale como su valor contable.",
        "p_ffo": "REITs: FFO por acción (beneficio + amortización inmobiliaria, sin ventas de inmuebles) x P/FFO objetivo; el "
                 "beneficio contable de un REIT está deprimido por la amortización de sus edificios.",
        "p_s": "Ventas por acción x P/S objetivo: para empresas sin beneficios estables, donde P/E y FCF no informan."}


def regla_pesos_familias() -> str:
    """La regla de ponderacion dinamica de familias en lenguaje simple (constantes leidas del motor)."""
    exp = fv.PESO_FAMILIA_EXPONENTE
    potencia = "la raíz cuadrada" if abs(exp - 0.5) < 1e-9 else f"la potencia {_es(exp, 2)}"
    ej = fv.pesos_familias_dinamicos({"DCF": 6, "Múltiplos": 5, "Valor / Dividendos": 1})
    return (f"Cada familia pesa según cuántos modelos aporta, pero con rendimientos decrecientes: su peso es proporcional a "
            f"{potencia} del número de modelos usados (contando como máximo {fv.N_CAP_FAMILIA}) y ninguna familia presente "
            f"baja del {_pct(fv.PESO_FAMILIA_MIN, 0)}. Ejemplo: 6 DCF, 5 Múltiplos y 1 de Valor pesan: "
            + " · ".join(f"{g} {_pct(w, 0)}" for g, w in ej.items())
            + ". Así 6 DCF parecidos (comparten WACC, g y crecimiento) no valen 6 veces más que un solo modelo de Valor, y una "
              "familia con 1 modelo tampoco pesa lo mismo que una con 6.")


def texto_pesos_familias(agg: dict | None) -> str:
    """Linea compacta con los pesos REALES del ticker: "Peso de cada familia: DCF 43 % (n=6) · Múltiplos 39 % (n=5) ·
    Valor / Dividendos 18 % (n=1)". Vacia sin consolidado; con ``metodo`` = promedio simple lo dice."""
    agg = agg or {}
    if agg.get("fair_value") is None:
        return ""
    if agg.get("metodo") == METODO_IP:
        n = agg.get("n_usados") or len(agg.get("modelos_usados") or [])
        k = len(agg.get("modelos_outlier") or [])
        return (f"Media simple de {n} modelo{'s' if n != 1 else ''} (como InvestingPro: sin pesos por familia ni filtro "
                f"IQR" + (f"; {k} excluido{'s' if k != 1 else ''} por precio" if k else "") + ").")
    if agg.get("metodo") == "promedio_simple":
        return "Consolidado: promedio simple de los modelos (no traen familia para ponderar)."
    pesos, n = agg.get("pesos_familias") or {}, agg.get("n_por_familia") or {}
    if not pesos:
        return ""
    orden = [g for g in fv.GRUPOS if g in pesos] + [g for g in pesos if g not in fv.GRUPOS]
    return "Peso de cada familia en el valor justo: " + " · ".join(
        f"{g} {_es(pesos[g] * 100, 0)} %" + (f" (n={n[g]})" if g in n else "") for g in orden)


def _const(*nombres: str) -> Any:
    """Primera constante del motor que exista (los nombres pueden variar entre versiones); None si ninguna."""
    for n in nombres:
        if hasattr(fv, n):
            return getattr(fv, n)
    return None


def texto_filtro_mediana() -> str | None:
    """Filtro de outliers alrededor de la mediana (±X %), si el motor lo define; None si no."""
    x = _const("DESVIO_MEDIANA_MAX", "OUTLIER_MEDIANA_PCT", "FILTRO_MEDIANA_PCT", "MAX_DESVIO_MEDIANA")
    x = _num(x)
    if x is None or x <= 0:
        return None
    x = x / 100.0 if x > 1.5 else x
    return (f"Además del IQR, se descarta cualquier modelo que se aleje más de ±{_es(x * 100, 0)} % de la mediana de "
            f"los modelos válidos (un valor así casi siempre es un dato roto o un supuesto que no encaja con el negocio).")


def texto_wacc() -> str:
    """WACC del Escenario Medio en una frase, con las constantes vigentes del motor."""
    bmin, bmax = _const("BETA_MIN"), _const("BETA_MAX")
    beta = f", beta acotada a {_es(bmin, 2)}-{_es(bmax, 2)}" if bmin is not None and bmax is not None else ""
    return (f"WACC del Escenario Medio por CAPM: tasa libre de riesgo (^TNX) + beta x prima de riesgo de "
            f"{_pct(fv.ERP_DEFECTO, 2)}{beta}; el resultado se acota a {_pct(fv.WACC_MIN, 1)}-{_pct(fv.WACC_MAX, 1)}.")


def texto_perfiles() -> list[str]:
    """El enrutador por sector en lenguaje simple: cada perfil y su descripcion, leidos del motor si los expone."""
    perfiles = _const("PERFILES", "PERFILES_SECTOR", "PERFILES_VALORACION")
    lineas = ["Cuando el motor asigna un **perfil sectorial** (la «Metodología» que aparece en la tarjeta), cada empresa "
              "arranca solo con los modelos que encajan con su negocio: los que no informan en ese sector (p. ej. DCF de "
              "flujo libre en un banco) salen desactivados por defecto, con su motivo. Todos siguen visibles y puedes "
              "activarlos a mano; al cambiar de ticker se aplica el perfil del nuevo y «Restaurar perfil» vuelve a él. Si "
              "el ticker no trae perfil, todos los modelos arrancan activos."]
    pb = _const("PB_ASSET_LIGHT")
    cx = _const("CAPEX_REV_PESADA")
    dy = _const("DDM_YIELD_MIN_PERFIL")
    reglas = {   # reglas del enrutador en lenguaje simple; las cifras salen de las constantes del motor
        "pre_rentable": "sin ganancias ni flujo de caja libre (EPS y FCF ≤ 0): solo múltiplos de ingresos (EV/Ingresos y P/S).",
        "financiero": "bancos y aseguradoras: retorno en exceso (ROE − ke), P/B, P/E y dividendos; EBITDA y FCF no "
                      "significan lo mismo en un balance bancario.",
        "reit": "REITs: P/FFO, dividendos y EV/EBITDA; sin P/E contable ni Graham (la amortización de los inmuebles "
                "deprime el beneficio y el valor contable histórico no refleja su valor).",
        "intensivo_capital": "intensivo en capital o cíclico: todos los modelos, con el capex inicial del DCF normalizado si "
                             "está muy por encima de su promedio reciente.",
        "tech_asset_light": "tecnología, software y medios (o P/B muy alto con FCF positivo"
                            + (f", P/B > {_es(pb, 0)}x" if pb else "") + ", sin manufactura pesada"
                            + (f": capex < {_pct(cx, 0)} de los ingresos" if cx else "")
                            + "): DCF, P/E forward, EV/FCF y EV/EBITDA; sin Graham ni P/B, porque el valor contable no "
                              "captura intangibles ni recompras.",
        "general": "el resto: todos los modelos aplicables."}
    nombres = perfiles if isinstance(perfiles, dict) else {}
    for k, v in nombres.items():
        nombre = v.get("nombre", k) if isinstance(v, dict) else str(v)
        desc = (v.get("descripcion") if isinstance(v, dict) else None) or reglas.get(k, "")
        lineas.append(f"**{nombre}**" + (f": {desc}" if desc else ""))
    if nombres:
        extra = "P/FFO solo se activa en REITs, el retorno en exceso solo en financieras y P/S solo en pre-rentables"
        if dy:
            extra += f"; el DDM se desactiva si el rendimiento por dividendo es menor que {_pct(dy, 1)}"
        lineas.append("Reglas para todos los perfiles: " + extra + ".")
    return lineas


def explicacion_modelos(modelos: list[dict] | None = None) -> dict:
    """Contenido del acordeon «Explicación de los modelos y familias» como datos: ``familias`` (que mide cada una),
    ``modelos`` (una linea por modelo) y ``no_aplican`` (modelo + motivo REAL del motor para el ticker actual)."""
    rg = fv.RANGOS_MULTIPLOS
    familias = [
        ("DCF (flujos descontados)", f"Valora el negocio por los flujos de caja que generará, descontados al WACC. "
                                     f"Depende de tus supuestos de futuro (crecimiento, márgenes, WACC, g)."),
        ("Múltiplos", f"Compara con lo que el mercado pagó antes por la misma empresa (mediana histórica propia, "
                      f"{_pct(fv.PESO_MULTIPLO_PROPIO, 0)}) y por su sector ({_pct(1 - fv.PESO_MULTIPLO_PROPIO, 0)}), dentro de "
                      f"rangos fijos (P/E {_es(rg['pe'][0], 0)}-{_es(rg['pe'][1], 0)}). Incluye "
                      f"{', '.join(n for _i, n, f in fv.MODELOS if f == 'Múltiplos')}."),
        ("Valor / Dividendos", "Reglas clásicas (EPV, Graham, Lynch) y el modelo de dividendos: valoran por lo que gana "
                               "hoy o paga, con sesgos propios; en empresas de alto crecimiento suelen dar por debajo del precio.")]
    expl = _expl_modelos()
    por_id = {m["id"]: m for m in (modelos or [])}
    lista = [{"id": i, "nombre": n, "familia": fam, "linea": expl.get(i) or f"Modelo «{n}» del motor (familia {fam})."}
             for i, n, fam in fv.MODELOS]
    no = [{"id": m["id"], "nombre": m["nombre"], "motivo": m.get("motivo") or m.get("motivo_exclusion") or "sin datos"}
          for m in por_id.values() if not m.get("aplicable")]
    return {"familias": familias, "modelos": lista, "no_aplican": no}

def texto_ayuda_historico() -> list[str]:
    """Texto del acordeon «? Cómo interpretar esta gráfica» de la grafica COMPACTA (cifras leidas del motor)."""
    return [
        "Qué muestra: el precio de mercado (línea blanca) y el Valor Justo del Escenario Medio (línea rosa) a lo largo del "
        "tiempo. Sombreado verde: el precio estaba por debajo del valor justo; rojo: por encima.",
        "Es ILUSTRATIVA: una reconstrucción con el modelo ACTUAL, no un dato histórico publicado. Cada reporte trimestral se "
        f"valora con lo ya público en su fecha de publicación (cierre + {fv.REZAGO_PUBLICACION_DIAS} días) y la curva une esos "
        "puntos con rectas (interpolada entre reportes, sin escalones). Por eso entre dos reportes NO es point-in-time: usa "
        "el reporte siguiente.",
        "Ancla final: el último punto («Hoy») es el valor justo Medio vigente (último balance y crecimiento forward de "
        "yfinance); coincide con la tarjeta y con la línea de Análisis.",
        "Los parámetros de mercado (Rf ^TNX, ERP, beta, sector) y los sliders son los vigentes en todas las fechas: no son "
        "point-in-time.",
        "Rueda del ratón: zoom; el cursor muestra fecha, precio, valor justo medio y % sobre/infravalorado en esa fecha."]


def texto_slider(clave: str) -> str:
    """Descripcion breve del impacto de cada slider (rangos y reglas leidos de las constantes del motor)."""
    if clave == "wacc":
        return (f"Tasa de descuento del Escenario Medio (automática: ^TNX + beta de Blume x ERP, acotada a "
                f"{_pct(fv.WACC_MIN, 1)}-{_pct(fv.WACC_MAX, 1)}). Más alta: los DCF y el EPV valen menos. Sustituye al WACC "
                f"Medio; el Pesimista se deriva (Medio + {fv.WACC_PESIMISTA_SPREAD * 1e4:.0f} pb, mínimo {_pct(fv.WACC_PESIMISTA_MIN, 1)}).")
    if clave == "g":
        return (f"Crecimiento perpetuo tras el año {fv.N_ANIOS_DCF}. Más alto: mayor valor terminal (domina el DCF). Máximo = "
                f"WACC - {_es(fv.DIF_MIN_WACC_G * 100, 1)} pp. Fuera de {_pct(fv.G_RANGO_AVISO[0], 1)}-{_pct(fv.G_RANGO_AVISO[1], 1)} "
                f"se avisa. El Pesimista usa el menor entre {_pct(fv.G_TERMINAL['pesimista'], 1)} y este valor.")
    return ("Descuento voluntario sobre el valor justo Medio: solo cambia el precio con margen de seguridad de la tarjeta; "
            "no mueve el valor justo.")




# --- Ejecucion en segundo plano ----------------------------------------------------------------------------
def validar_ticker(texto: str | None) -> str | None:
    """Ticker normalizado (mayusculas) o None si no cumple el formato bursatil basico."""
    t = (texto or "").strip().upper()
    return t if TICKER_RE.match(t) else None


def validar_capital(v: Any) -> bool:
    """Capital valido: numero finito > 0."""
    f = _num(v)
    return f is not None and f > 0


@app.get("/health")
def health() -> dict:
    """Health check (Render/UptimeRobot): no construye interfaz ni carga modulos pesados."""
    return {"status": "ok"}


def limitar_tickers_escaneo(tickers: list[str], nube: bool | None = None) -> tuple[list[str], int]:
    """(tickers a escanear, cuantos se omiten): local sin limite; nube = los primeros ``MAX_TICKERS_ESCANEO_NUBE``."""
    nube = userdata.en_nube() if nube is None else nube
    if not nube or len(tickers) <= MAX_TICKERS_ESCANEO_NUBE:
        return list(tickers), 0
    return list(tickers[:MAX_TICKERS_ESCANEO_NUBE]), len(tickers) - MAX_TICKERS_ESCANEO_NUBE


INACTIVIDAD_CALCULO_S = 180.0   # sin analisis durante este tiempo, se cierra el proceso de calculo (~300-400 MB)


class ProcesoCalculo:
    """``run.cpu_bound`` que devuelve la memoria: el proceso hijo se cierra tras un rato sin uso y se crea otro al hacer
    falta (~2-3 s de importaciones). Nunca se cierra con un calculo en curso."""

    def __init__(self, espera_s: float = INACTIVIDAD_CALCULO_S) -> None:
        self.espera_s = espera_s
        self.en_uso = 0
        self._turno = 0

    async def ejecutar(self, fn, *args, **kw):
        from nicegui import run
        self.en_uso += 1
        self._turno += 1
        try:
            return await run.cpu_bound(fn, *args, **kw)
        finally:
            self.en_uso -= 1
            asyncio.get_running_loop().call_later(self.espera_s, self.cerrar_si_inactivo, self._turno)

    def cerrar_si_inactivo(self, turno: int | None = None) -> bool:
        """Cierra el pool si nadie lo usa (y, con ``turno``, si no hubo otro calculo desde entonces). True si lo cerro."""
        from nicegui import run
        viejo = run.process_pool
        if self.en_uso or (turno is not None and turno != self._turno) or not getattr(viejo, "_processes", None):
            return False
        run.process_pool = run._create_process_pool()   # vacio: no arranca procesos hasta el proximo calculo
        viejo.shutdown(wait=False)
        return True


CALCULO = ProcesoCalculo()


async def calcular_ticker(ticker: str, capital: float, backtest: bool = True, sec: bool = True,
                          valor_justo: bool = True) -> dict:
    """Corre ``main.analizar_ticker`` fuera del hilo de eventos (proceso aparte; hilo si el pool no existe).

    El backtest es Python puro con GIL, por eso en local se prefiere ``run.cpu_bound``. En la nube (512 MB) un pool de
    procesos duplicaria la memoria: se usa un solo hilo (``asyncio.to_thread``). ``periodo`` = ``periodo_consulta()``: 10y en
    local, 3y en la nube (visor ligero).
    """
    kw = dict(periodo=periodo_consulta(), backtest=backtest, sec=sec, verbose=False)
    if not valor_justo:  # solo se pasa si se desactiva (por defecto analizar_ticker ya extrae las entradas)
        kw["valor_justo"] = False
    if userdata.en_nube():
        return await asyncio.to_thread(nucleo.analizar_ticker, ticker, capital, **kw)
    try:
        return await CALCULO.ejecutar(nucleo.analizar_ticker, ticker, capital, **kw)
    except (RuntimeError, BrokenProcessPool, PicklingError, OSError):
        return await asyncio.to_thread(nucleo.analizar_ticker, ticker, capital, **kw)


VISTA_PREVIA = True           # ticker nuevo en local: primero los niveles y despues valor justo, SEC y backtest
async def calcular_niveles(ticker: str, capital: float) -> dict:
    """Vista previa de un ticker nuevo: precios, niveles y regimen en ~2 s (``main.analizar_ticker(solo_niveles=True)``)."""
    return await CALCULO.ejecutar(nucleo.analizar_ticker, ticker, capital, periodo=periodo_consulta(), verbose=False,
                                  solo_niveles=True)


VJ_LINEA_POR_DEFECTO = True   # "Mostrar Valor Justo" arranca ACTIVADO (local y nube)
AVISO_CALCULO_RAPIDO = ("Cálculo rápido de valor justo: NO se ejecutó el backtest ni se consultó SEC (Form 4 / 13F / "
                        "STOCK Act); Bounce, Fill rate, MAE, marcadores de insiders/13F y parte de la Confiabilidad no "
                        "están disponibles. Pulsa «Analizar» para el análisis completo.")


async def calcular_valor_justo_rapido(ticker: str, capital: float) -> dict:
    """Camino rapido de la pestana Valor Justo: ``main.analizar_ticker`` con ``backtest=False`` y ``sec=False``.

    Las entradas del valor justo salen de XBRL (``fair_value.extraer_entradas``) y de yfinance; Form 4 / 13F / STOCK Act
    (``sec``) no intervienen y el backtest walk-forward (~80 s) tampoco, asi que se omiten. Fuera del hilo de eventos."""
    return await calcular_ticker(ticker, capital, backtest=False, sec=False)


def fusionar_valor_justo_rapido(previo: dict | None, rapido: dict) -> dict:
    """Resultado a guardar en CACHE tras el calculo rapido, SIN pisar un analisis mas completo.

    - Si ya hay un resultado con precio para el ticker (Analizar con o sin backtest, o un escaneo): se conserva entero
      (zonas, backtest, SEC, avisos) y solo se le anaden las ``entradas_valoracion`` nuevas (dict nuevo: la Vista detecta
      el cambio por identidad).
    - Si no hay: se guarda el rapido con ``AVISO_CALCULO_RAPIDO`` en sus avisos (visible en Analisis) y
      ``calculo_rapido=True``."""
    if previo and previo.get("precio_actual") is not None:
        if not rapido.get("entradas_valoracion"):
            return previo
        return {**previo, "entradas_valoracion": rapido["entradas_valoracion"]}
    avisos = [str(a) for a in (rapido.get("avisos") or [])]
    if AVISO_CALCULO_RAPIDO not in avisos:
        avisos.append(AVISO_CALCULO_RAPIDO)
    return {**rapido, "avisos": avisos, "calculo_rapido": True}


def cargar_watchlist(ruta: str = RUTA_WATCHLIST) -> list[str]:
    """Tickers de la lista de EJEMPLO watchlist.csv ([] si falta o esta vacio)."""
    try:
        return nucleo.leer_watchlist(ruta)
    except (OSError, UnicodeDecodeError):
        return []


def cargar_watchlist_usuario(directorio: str | None = None) -> list[str]:
    """Tickers de la watchlist personalizada del usuario ([] si aun no existe)."""
    return userdata.tickers(userdata.leer(directorio))


def resumen_liviano(r: dict) -> dict:
    """Resultado sin los objetos pesados (df, form4, r13f): lo unico que necesita el ranking."""
    return {k: v for k, v in r.items() if k not in ("df", "form4", "r13f", "regimen_semanal")}


class CacheLRU(OrderedDict):
    """dict con tope opcional (LRU): ``maximo=None`` = sin limite (local)."""

    def __init__(self, maximo: int | None = None) -> None:
        super().__init__()
        self.maximo = maximo

    def __setitem__(self, k, v) -> None:
        super().__setitem__(k, v)
        self.move_to_end(k)
        while self.maximo is not None and len(self) > self.maximo:
            self.popitem(last=False)


# --- Resultados persistidos e historial por ticker (src/reporting/historial.py; sin red ni NiceGUI) --------------------
ANIOS_BACKTEST_UI = nucleo.ANIOS_BACKTEST   # el valor por defecto de main.analizar_ticker: parte de los parametros guardados


def parametros_ui(backtest: bool = True, sec: bool = True, valor_justo: bool = True) -> dict:
    """Parametros con los que ``calcular_ticker`` llama a ``main.analizar_ticker`` (se guardan con el resultado)."""
    return cres.parametros_analisis(periodo_consulta(), ANIOS_BACKTEST_UI, backtest, sec, valor_justo)


def escenarios_para_historial(res: dict, esc_ip: dict | None = None) -> tuple[dict | None, dict | None]:
    """(escenarios del motor propio, escenarios InvestingPro) con los supuestos POR DEFECTO, para la ficha del historial.

    El propio es puro y en memoria; el IP consulta pares (cache de 24 h) y solo se calcula si el modo por defecto es
    InvestingPro y ``esc_ip`` no viene ya calculado. Nunca lanza: lo que falle queda en None. Llamar fuera del hilo de
    eventos."""
    d = (res or {}).get("entradas_valoracion")
    if not d:
        return None, esc_ip
    px = _num(res.get("precio_actual"))
    esc_p = None
    try:
        ent = fv.EntradasValoracion.desde_dict(d)
        p = fv.ParametrosValoracion()
        esc_p = fv.calcular_escenarios(ent, p, None, p.margen_seguridad, px)
        if esc_ip is None and VJ_METODO_DEFECTO == "ip" and modulo_ip() is not None:
            esc_ip = calcular_ip(ent, res.get("ticker"), p if ip_admite_params() else None, None, p.margen_seguridad, px)
    except Exception:  # noqa: BLE001  (la ficha se guarda igual, con n/d)
        pass
    return esc_p, esc_ip


def guardar_en_historial(res: dict, parametros: dict, esc_ip: dict | None = None, almacen: Any = None) -> dict | None:
    """Persiste el resultado (pesado + ficha PNG + resumen JSON) y aplica la purga. Fuera del hilo de eventos. None si
    no se guardo (sin precio, historial desactivado o error de disco: nunca lanza)."""
    try:
        alm = almacen or hist.almacen_por_defecto()
        pol = cres.cargar_politica() if alm.en_disco else None
        if pol is not None and not pol.historial:
            return None
        esc_p, esc_ip = escenarios_para_historial(res, esc_ip)
        return alm.guardar(res, parametros, esc_p, esc_ip, ficha=alm.en_disco, politica=pol)
    except Exception:  # noqa: BLE001  (un fallo de disco no rompe el analisis)
        return None


def cargar_resultado_guardado(ticker: str | None, almacen: Any = None) -> tuple[dict | None, dict | None]:
    """(res con df, resumen) de la entrada mas reciente con archivos pesados; (None, None) si no hay o esta corrupta."""
    t = validar_ticker(ticker)
    if t is None:
        return None, None
    try:
        c = (almacen or hist.almacen_por_defecto()).cargar_ultimo(t)
    except Exception:  # noqa: BLE001
        return None, None
    if not c:
        return None, None
    res = c["res"]
    res.setdefault("parametros_calculo", c["resumen"].get("parametros"))
    return res, c["resumen"]


def frescura_resultado(res: dict | None, requeridos: dict | None = None, politica: Any = None,
                       ahora: Any = None) -> tuple[bool, str]:
    """(fresco, motivo) de un ``res`` en memoria o cargado (usa ``calculado_en`` y ``parametros_calculo``)."""
    if not res or not res.get("calculado_en"):
        return False, "sin fecha de cálculo"
    meta = {"esquema": cres.ESQUEMA_RESULTADOS, "calculado_en": res["calculado_en"],
            "version": res.get("version_calculo") or cres.version_codigo(), "parametros": res.get("parametros_calculo")}
    return cres.evaluar_frescura(meta, requeridos, politica or cres.cargar_politica(), ahora)


def texto_calculado(res: dict | None, fresco: bool | None = None, motivo: str | None = None) -> str:
    """"Calculado el 05/12/2026 14:30 · análisis completo" (+ " · desactualizado: <motivo>")."""
    if not res or not res.get("calculado_en"):
        return ""
    p = res.get("parametros_calculo") or {}
    tipo = "análisis completo" if cres.tipo_de(p) == "completo" else "cálculo rápido"
    txt = f"Calculado el {hist.fecha_legible(res['calculado_en'])} · {tipo}"
    if fresco is False:
        txt += f" · desactualizado ({motivo})" if motivo else " · desactualizado"
    return txt


def sellar_resultado(res: dict, parametros: dict, ahora: Any = None) -> dict:
    """Anade a ``res`` la fecha/hora, la version del codigo y los parametros del calculo (en el sitio)."""
    import datetime as _dtm
    t = ahora or _dtm.datetime.now().astimezone()
    res["calculado_en"] = t.isoformat(timespec="seconds")
    res["version_calculo"] = cres.version_codigo()
    res["parametros_calculo"] = dict(parametros)
    return res


def _fmt_pct(v: Any) -> str:
    x = _num(v)
    return "n/d" if x is None else f"{x:+.1f} %"


def tarjeta_historial(r: dict) -> dict:
    """Datos de una entrada del historial para la lista (sin NiceGUI)."""
    reg = r.get("regimen") or {}
    e = reg.get("etapa")
    zonas = " · ".join(f"N{z['nivel']} ${z['r_inf']:,.2f}-${z['r_sup']:,.2f}" for z in r.get("zonas") or []
                       if z.get("r_inf") is not None and z.get("r_sup") is not None)
    return {"id": r["id"], "fecha": hist.fecha_legible(r.get("calculado_en")),
            "tipo": "completo" if r.get("tipo") == "completo" else "rápido",
            "precio": _fmt(_num(r.get("precio")), "${:,.2f}"),
            "vj_ip": _fmt(_num(r.get("vj_ip")), "${:,.2f}"), "up_ip": _fmt_pct(r.get("upside_ip_pct")),
            "vj_propio": _fmt(_num(r.get("vj_propio")), "${:,.2f}"), "up_propio": _fmt_pct(r.get("upside_propio_pct")),
            "etapa": "n/d" if e is None else f"Etapa {e} · {ETAPA_CORTA.get(e, '')}", "zonas": zonas or "sin zonas",
            "tiene_png": bool(r.get("tiene_png")), "tiene_pesado": bool(r.get("tiene_pesado"))}


def lineas_comparacion(anterior: dict | None, actual: dict | None) -> list[str]:
    """Cambio del valor justo y de las zonas entre una entrada del historial y el calculo actual."""
    c = hist.comparar(anterior, actual)
    out = []
    for k, nombre in (("precio", "Precio"), ("vj_ip", "Valor justo IP"), ("vj_propio", "Valor justo propio")):
        d = c.get(k)
        if d:
            out.append(f"{nombre}: ${d['antes']:,.2f} → ${d['ahora']:,.2f} ({_fmt_pct(d['pct'])})")
    if c["etapa"]["cambio"]:
        out.append(f"Régimen: etapa {c['etapa']['antes'] or 'n/d'} → {c['etapa']['ahora'] or 'n/d'}")
    for z in c["zonas"]:
        if z["antes"] and z["ahora"]:
            out.append(f"N{z['nivel']}: ${z['antes'][0]:,.2f}-${z['antes'][1]:,.2f} → ${z['ahora'][0]:,.2f}-"
                       f"${z['ahora'][1]:,.2f} (r_sup {_fmt_pct(z['cambio_r_sup_pct'])})")
        elif z["ahora"] or z["antes"]:
            out.append(f"N{z['nivel']}: {'nueva' if z['ahora'] else 'desaparece'}")
    return out


def filas_uso_disco(uso: dict, externas: dict | None = None) -> list[tuple[str, str]]:
    """(concepto, tamano) para el dialogo «Liberar espacio»."""
    filas = [("Cálculos guardados (precios + resultados detallados)", hist.mb(uso.get("pesados", 0))),
             ("Historial: fichas PNG + resúmenes (se conservan siempre)", hist.mb(uso.get("fichas", 0))),
             ("Caché de datos (SQLite: XBRL, pares, consenso, backtest)", hist.mb(uso.get("cache_sqlite", 0))),
             ("Benchmark del régimen (CSV)", hist.mb(uso.get("benchmark", 0))),
             ("Total gestionado por la app", hist.mb(uso.get("total", 0)))]
    for clave, nombre in (("stock_act", "STOCK Act (índice por ticker del Congreso)"),
                          ("edgartools", "Caché HTTP de edgartools (SEC)")):
        if externas and clave in externas:
            filas.append((nombre, hist.mb(externas[clave]["bytes"])))
    return filas


# --- Pestana "Modelo": contenido explicativo como DATOS (testeable sin red ni NiceGUI) ---------------------------
FECHA_AUDITORIA = "2026-11-26"  # fecha de los datos de docs/METODOLOGIA.md
# Cifras de la auditoria (docs/METODOLOGIA.md, formato del documento). Un test comprueba que cada una siga en el .md.
CIFRAS_AUDITORIA: dict[str, str] = {
    "n_calibracion": "236", "spearman_bounce": "-0.084", "spearman_ret60": "+0.154",
    "tercil_bajo_bounce": "65.0 %", "tercil_medio_bounce": "61.0 %", "tercil_alto_bounce": "57.0 %",
    "tercil_bajo_ret60": "4.5 %", "tercil_medio_ret60": "5.4 %", "tercil_alto_ret60": "10.6 %",
    "mae60_tercil_bajo": "-9.1 %", "mae60_tercil_alto": "-10.0 %",
    "n_ordenes": "682", "n_fills": "237", "fill_pool": "34.8 %", "bounce_pool": "61.2 %", "absorcion_pool": "28.7 %",
    "mediana252_fill": "23.3 %", "mediana252_base": "22.5 %", "media_pp60": "+1.1", "media_pp252": "+3.6",
    "mae60_mediana": "-9.1 %", "mae60_base": "-6.6 %", "mae252_mediana": "-15.9 %", "mae252_base": "-11.9 %",
    "solape_rodante": "25.0 %", "solape_control": "29.8 %", "solape_estricto": "6.2 %", "n_trimestres_13f": "16",
    "fill_32_pp": "-3.7 pp", "fam3_antes": "40.3 %", "fam3_ahora": "9.4 %",
    "abs_ret_con": "+9.5 %", "abs_ret_sin": "+4.5 %", "abs_p": "0.06",
}
ETIQUETAS_COMPONENTES = {"respaldo_13f_form4": "Respaldo 13F / Form 4", "stock_act": "STOCK Act (Congreso)",
                         "absorcion": "Absorción", "backtest": "Backtest", "confluencia": "Confluencia"}
def normalizacion_componentes(p: dict[str, Any]) -> dict[str, str]:
    """Como se pasa cada componente a 0-100, en palabras simples. Los numeros de la formula (50/30/20, 60/40, 15 pts,
    1 M USD, +15 %, -25 %) estan en scoring.py y los fija test_modelo_normalizacion_consistente_con_scoring."""
    return {
        "respaldo_13f_form4": "La mitad mide qué fracción de los gestores 13F ACTIVOS con posición en la acción la "
                              "aumentó (los pasivos de índice no cuentan); la otra mitad mide las compras de insiders "
                              "(Form 4, código P) en USD, y llega al máximo con 1 millón de USD comprados. Una mitad sin "
                              "dato se excluye y el componente usa solo la otra; si faltan ambas, el componente se excluye.",
        "stock_act": "Toma los puntos (0 a 15) del flujo de compras de miembros del Congreso de EE. UU. (ley STOCK Act) "
                     "y los pasa a escala 0-100: 15 puntos equivalen a 100. Si la fuente no responde, el componente se "
                     "excluye (no vale 0 ni un valor neutro).",
        "absorcion": f"Es el porcentaje de órdenes ejecutadas en las que, en las {p['velas_abs']} velas desde el toque "
                     f"(la del toque y las {p['ventana_abs']} siguientes), apareció una vela de rechazo dentro de la zona (cierre en el tercio superior y volumen mayor a "
                     f"{_es(p['vol_mult'], 2)} veces su media de 20 días). Una tasa de 26 % equivale a 26 puntos.",
        "backtest": "Mezcla tres cosas: 50 % el bounce rate, 30 % el retorno mediano a 60 ruedas (llega al máximo con "
                    "+15 %) y 20 % el control de la MAE (0 % de caída da el máximo; -25 % o peor da cero).",
        "confluencia": "60 % por el número de familias que coinciden en la zona (1 familia da 0 y 4 familias dan el "
                       "máximo de esa parte) y 40 % por las anclas de valoración dentro de la zona (2 o más dan el "
                       "máximo). Si la valoración no se pudo consultar, esa parte se excluye y el score usa solo las "
                       "familias, reescalado a 0-100; si se consultó y ninguna ancla cae en la zona, la parte vale 0."}


AVISO_LEGAL = ("**No es asesoría financiera.** Esta herramienta es de investigación y educación: no recomienda "
               "comprar ni vender nada. Invertir implica riesgo de pérdida, y los resultados pasados no garantizan "
               "resultados futuros.")


def _es(x: float | str, dec: int = 1) -> str:
    """Numero con coma decimal (12.5 -> '12,5'); acepta texto con formato del documento ('22.6 %')."""
    if isinstance(x, str):
        return re.sub(r"(\d)\.(\d)", r"\1,\2", x)
    return f"{x:.{dec}f}".replace(".", ",")


def _pct(frac: float, dec: int = 1) -> str:
    return f"{_es(frac * 100, dec)} %"


def _c(clave: str) -> str:
    """Cifra de auditoria con coma decimal."""
    return _es(CIFRAS_AUDITORIA[clave])


def gestores_13f() -> dict[str, list[str]]:
    """Gestores 13F que consulta el screener, leidos de ``src/data/sec_edgar.py`` (no se copian a mano).

    ``activos`` cuentan para la acumulacion; ``pasivos`` (Vanguard / State Street, flujos de indice) se consultan y
    se muestran pero no cuentan. Listas vacias si el modulo no se puede importar.
    """
    try:
        from src.data import sec_edgar
        pasivos = set(getattr(sec_edgar, "GESTORES_PASIVOS", ()))
        nombres = list(sec_edgar.GESTORES_13F)
    except Exception:  # noqa: BLE001
        return {"activos": [], "pasivos": []}
    return {"activos": [g for g in nombres if g not in pasivos], "pasivos": [g for g in nombres if g in pasivos]}


def _lista_nombres(nombres: list[str]) -> str:
    return ", ".join(nombres) if nombres else "(lista no disponible)"


def _parametros() -> dict[str, Any]:
    """Parametros reales del modelo leidos del codigo (el texto de la pestana no los copia a mano)."""
    from src.levels import valuation_floors as vf
    from src.levels import volume_liquidity as vl
    from src.validation import backtest_ranges as br
    return {
        "dist_min": br.DIST_MIN, "dist_max": br.DIST_MAX, "vida_orden": br.VIDA_ORDEN,
        "bounce_pct": br.BOUNCE_PCT, "bounce_ventana": br.BOUNCE_VENTANA, "bounce_inval": br.BOUNCE_INVALIDA,
        "vol_mult": br.VOL_MULT_ABS, "ventana_abs": br.VENTANA_ABS,
        "velas_abs": br.VENTANA_ABS + 1,  # range(k, k + VENTANA_ABS + 1): la vela del toque cuenta
        "ancho_cluster_atr": br.ANCHO_MAX_CLUSTER_ATR, "ancho_cluster_pct": br.ANCHO_MAX_CLUSTER_PCT,
        "nucleo_operativo": br.NUCLEO_OPERATIVO,
        "tickers_bt": list(br.TICKERS_DEFECTO), "anios_bt_ref": br.ANIOS_BACKTEST,
        "vp_anios": vl.VP_ANIOS, "value_area": vl.VALUE_AREA_PCT, "swing_semanas": vl.OB_SWING_SEMANAL,
        "correccion": vl.CORRECCION_MAYOR_PCT, "avwap_dias": vl.AVWAP_MIN_ESTRUCTURAL_DIAS,
        "percentiles": tuple(vf.PERCENTILES), "tasa_dcf": vf.TASA_DESCUENTO, "horizonte_dcf": vf.HORIZONTE_DCF,
        "margenes": tuple(vf.MARGENES_SEGURIDAD), "bandas_sd": tuple(vf.BANDAS_SD),
        "max_zonas": nucleo.MAX_ZONAS, "max_tramos": nucleo.MAX_TRAMOS_CAPITAL, "min_fills": nucleo.MIN_FILLS_AVISO,
        "gestores": gestores_13f(),
        "anios_bt_app": inspect.signature(nucleo.analizar_ticker).parameters["anios_backtest"].default}


def _ejemplo_capital(capital: float = 1000.0) -> dict[str, Any]:
    """Reparto de ejemplo calculado con las MISMAS funciones de la app (asignar_capital, precio promedio)."""
    zonas = [{"nivel": 1, "r_inf": 94.0, "r_sup": 96.0, "n_familias": 3},
             {"nivel": 2, "r_inf": 85.0, "r_sup": 88.0, "n_familias": 2},
             {"nivel": 3, "r_inf": 78.0, "r_sup": 80.0, "n_familias": 1}]
    nucleo.asignar_capital(zonas, capital)
    return {"capital": capital, "zonas": zonas, "promedio": precio_promedio_ponderado(zonas)}


def _tabla_evidencia() -> dict | None:
    """Evidencia empirica por componente, leida de pesos_calibrados.json (None si no existe)."""
    from src.validation import scoring
    try:
        with open(scoring.RUTA_PESOS, encoding="utf-8") as f:
            ev = json.load(f).get("evidencia") or {}
    except (OSError, ValueError):
        return None
    filas = []
    for k in scoring.COMPONENTES:
        e = ev.get(k)
        if e:
            z = e.get("z")
            filas.append([ETIQUETAS_COMPONENTES.get(k, k), e.get("detalle", ""), "n/d" if z is None else f"{z:+.2f}"])
    return {"columnas": ["Componente", "Qué se midió (texto original de la calibración)", "z / t"], "filas": filas} \
        if filas else None


# Funciones reales citadas por nombre en la seccion "La logica detras" (modulo, funcion). Un test comprueba que cada
# una exista y que el texto la mencione; si se renombra una en src/, el test avisa.
FUNCIONES_CITADAS: tuple[tuple[str, str], ...] = (
    ("src.data.market_data", "descargar_historial"),
    ("src.data.market_data", "verificar_proximidad_earnings"),
    ("src.data.sec_edgar", "obtener_13f_ticker"),
    ("src.data.sec_edgar", "compras_insiders"),
    ("src.data.stock_act", "consultar_flujo_congreso_stock_act"),
    ("src.data.stock_act", "sincronizar_repo"),
    ("src.levels.volume_liquidity", "order_blocks_semanales"),
    ("src.levels.valuation_floors", "calcular_pisos_valoracion"),
    ("src.validation.backtest_ranges", "calcular_zonas_pit"),
    ("src.validation.backtest_ranges", "backtest_ticker"),
    ("src.validation.scoring", "indice_desde_modulos"),
    ("main", "asignar_capital"),
)
# Ejemplo de semiconductores: TODAS estas cifras son inventadas y el texto las rotula como ILUSTRATIVAS.
EJ_SEMI = {"precio": 100.0, "tramos": ((90.0, 0.50), (84.0, 0.30), (78.0, 0.20)), "minimo": 76.0}


def _seccion_logica(p: dict[str, Any]) -> dict:
    """Seccion "La logica detras: como y por que (en simple)". Texto para no expertos; parametros y gestores se
    leen del codigo, las cifras de evidencia de ``CIFRAS_AUDITORIA`` (verificadas contra docs/METODOLOGIA.md)."""
    ges = p["gestores"]
    n_ges = len(ges["activos"]) + len(ges["pasivos"])
    pct0 = lambda f: _es(f * 100, 0)  # noqa: E731
    ej = EJ_SEMI
    t1, t2, t3 = ej["tramos"]
    prom = 1.0 / sum(w / pr for pr, w in ej["tramos"])  # precio promedio si se ejecutan los tres tramos
    mae_1 = (ej["minimo"] / t1[0] - 1) * 100
    mae_prom = (ej["minimo"] / prom - 1) * 100
    f = lambda k: _c(k)  # noqa: E731
    par: list[Any] = [
        "Esta sección explica el *por qué* del modelo con palabras simples. Separa tres cosas: **la idea** (la "
        "hipótesis), **cómo se calcula** (lo que hace el código) y **lo que está demostrado** (la evidencia propia, que "
        "es modesta). Mezclarlas es el error más común al leer herramientas como esta.",

        "### 1. La idea central",
        "Un fondo grande no puede comprar todo lo que quiere de golpe: si lo intentara, su propia compra empujaría el "
        "precio hacia arriba y pagaría más caro. Por eso suele acumular poco a poco, en zonas donde hay vendedores "
        "dispuestos (liquidez). Esas compras dejan **huellas**: mucho volumen en un rango de precios, rechazos "
        "repetidos del mismo piso, estructuras que el precio respeta.",
        {"ejemplo": "**Analogía:** imagina a alguien que necesita comprar 10 000 kilos de fruta en un mercado pequeño. Si "
                    "pide todo al primer puesto, el precio sube. Va pasando por varios puestos y deja marcas: puestos "
                    "donde se vendió mucho, precios que se repiten. El modelo no ve al comprador; busca esas marcas y "
                    "señala los lugares donde **varias marcas distintas coinciden**."},
        "Esa coincidencia es la *confluencia* (sección 3). La hipótesis es que una zona con varias huellas "
        "independientes es un lugar más razonable para dejar una orden que un precio cualquiera. Es una hipótesis, "
        "no una ley: más adelante verás qué dice la evidencia.",

        "### 2. Cómo lo logra, paso a paso",
        "Es el flujo real de `main.analizar_ticker`:",
        {"lista": [
            "**1. Datos.** Baja el historial de precios y volumen ajustado (`descargar_historial`, yfinance) y mira si "
            "hay resultados trimestrales (earnings) cerca (`verificar_proximidad_earnings`), porque una orden "
            "abierta durante un reporte puede saltarse el precio con un gap.",
            f"**2. Niveles por familia.** Calcula las anclas de cada familia: perfil de volumen de {p['vp_anios']} años, "
            f"Order Blocks semanales (`order_blocks_semanales`), AVWAP, mínimos semanales y regresión logarítmica. "
            f"Solo usan datos hasta hoy.",
            f"**3. Confluencia y clusters.** Agrupa las anclas cercanas en zonas (`calcular_zonas_pit`; ancho máximo "
            f"{_es(p['ancho_cluster_atr'], 0)} ATR semanales y {pct0(p['ancho_cluster_pct'])} % del precio) y las numera N1 a N{p['max_zonas']} por cuántas familias "
            f"distintas coinciden.",
            "**4. Valoración.** Compara el precio con los múltiplos históricos de la propia empresa (P/E, EV/FCF), un "
            "DCF conservador y la banda de regresión (`calcular_pisos_valoracion`). Cuenta cuántas de esas líneas "
            "caen dentro de la zona principal.",
            "**5. Respaldo de compras reales.** Revisa si insiders compraron con su dinero (Form 4, código P: "
            "`compras_insiders`), si fondos grandes aumentaron posición (13F: `obtener_13f_ticker`) y qué hizo el "
            "Congreso de EE. UU. (STOCK Act: `consultar_flujo_congreso_stock_act`).",
            f"**6. Backtest walk-forward.** Reconstruye, mes a mes y usando solo lo que se sabía en cada fecha, las "
            f"zonas del pasado y simula órdenes límite con vida de {p['vida_orden']} ruedas (`backtest_ticker`). Mide "
            f"cuántas se ejecutan, cuántas rebotan y cuánto cae el precio después de comprar.",
            "**7. Índice de confiabilidad.** Resume cinco componentes en un número de 0 a 100 "
            "(`indice_desde_modulos`). Un dato que no se pudo obtener se excluye, no cuenta como cero.",
            f"**8. Reparto de capital.** Reparte tu capital entre las {p['max_tramos']} mejores zonas, en proporción a "
            f"su número de familias (`asignar_capital`), con una orden límite en el techo de cada zona."]},

        "### 3. De dónde salen los datos",
        {"lista": [
            "**Precios, volumen y calendario de earnings: yfinance** (librería no oficial que consulta Yahoo Finance). "
            "Aporta el historial ajustado por dividendos y splits y el calendario de resultados. Se descarga cada vez que "
            "pulsas Analizar; esta app guarda en memoria el último resultado de cada ticker hasta que la cierras. "
            "Si falla (sin red o ticker inexistente), no hay análisis de ese ticker y se muestra el error. Los "
            "ajustes por dividendo usan información posterior: una distorsión pequeña.",
            "**SEC EDGAR, vía la librería `edgartools`:** es la fuente primaria. Se usa para tres cosas (siguientes puntos), y su manejo de fallos es común:",
            f"**13F-HR** (`obtener_13f_ticker`): la tenencia trimestral de {n_ges} gestores concretos "
            f"({_lista_nombres(ges['activos'] + ges['pasivos'])}); cuentan solo los activos "
            f"({_lista_nombres(ges['activos'])}). El 13F se presenta hasta unos 45 días después del cierre del "
            "trimestre: es información vieja, y no trae el día ni el precio de la compra.",
            "**Form 4** (`compras_insiders`): operaciones de directivos y grandes accionistas; se filtran solo las "
            "de código P (compra en mercado abierto). La regla de la SEC es presentarlo en 2 días hábiles tras la "
            "operación (es la norma de la SEC; el código no lo verifica). Revisa como máximo los 60 filings más "
            "recientes del último año.",
            "**Estados financieros 10-K / 10-Q** (datos XBRL, `get_facts`): ingresos, EPS, flujo de caja, deuda, "
            "acciones; alimentan la valoración. Salen con un rezago de unos 40 a 60 días tras cada cierre (el código supone 45 para evitar mirar "
            "el futuro) y la fecha del último 10-K ancla un AVWAP. Si EDGAR falla, el EPS cae a yfinance (solo unos 5 trimestres: menos "
            "historia) y, para la fecha del 10-K, a una estimación.",
            "**Si EDGAR no responde:** un Form 4 fallido, un 13F sin respuesta de ningún gestor activo o una valoración "
            "sin consultar se tratan como **dato no disponible** (se excluyen y baja la cobertura), nunca como cero. "
            "EDGAR exige identificarse (variable `SEC_EDGAR_IDENTITY`).",
            "**STOCK Act (Congreso de EE. UU.):** se lee el repositorio público de GitHub "
            "`kadoa-org/congress-trading-monitor` (carpeta `public/data`, `sincronizar_repo`). Las operaciones de "
            "legisladores se reportan con retraso (la norma legal da hasta unos 45 días; el código no lo verifica) y "
            "con rangos de monto, no cifras exactas. Se guarda una copia local que se renueva si tiene más de 24 horas. Si no se puede descargar o "
            "leer, el componente se marca no disponible.",
            "**`smartmoneyconcepts`** (librería de terceros, sin conexión a internet): detecta los Order Blocks "
            "semanales no mitigados. Es un concepto popular sin respaldo académico formal.",
            "**Caché local:** el backtest de validación guarda precios y órdenes en `src/validation/_cache`, y STOCK Act "
            "guarda su repositorio en `src/data/_cache`. Las consultas a EDGAR de esta app no se guardan en disco."]},

        "### 4. Por qué debería funcionar (hipótesis) y qué muestra la evidencia propia",
        "**La lógica (hipótesis):** los grandes jugadores acumulan donde hay liquidez; esas zonas dejan huellas; "
        "cuando varias coinciden, son lugares donde el precio ya fue aceptado antes y donde hay compradores con "
        "historial. Además, anclar las zonas a estructuras de varios años (y no al cierre de ayer) evita que se muevan "
        "con el ruido diario.",
        "**Lo demostrado (auditoría propia, `docs/METODOLOGIA.md`):**",
        {"lista": [
            f"El índice de confiabilidad **no discrimina resultados en conjunto** (con las zonas estrechas el "
            f"panorama es matizado): correlación con el retorno a 60 ruedas {f('spearman_ret60')}, pero con el rebote "
            f"{f('spearman_bounce')} ({f('n_calibracion')} órdenes). Por terciles de score, el rebote baja "
            f"({f('tercil_bajo_bounce')}, {f('tercil_medio_bounce')}, {f('tercil_alto_bounce')}), la MAE a 60 ruedas "
            f"empeora ({f('mae60_tercil_bajo')} a {f('mae60_tercil_alto')}) y el retorno medio a 60 ruedas sube "
            f"({f('tercil_bajo_ret60')}, {f('tercil_medio_ret60')}, {f('tercil_alto_ret60')}). Esa subida es débil y "
            f"no ex-ante (ver el aviso sobre la absorción en Limitaciones). No es una probabilidad.",
            f"La **mediana a 252 ruedas** de comprar en el rango ({f('mediana252_fill')}) es casi idéntica a la línea base "
            f"({f('mediana252_base')}). Solo la media mejora (+{f('media_pp60')[1:]} puntos a 60 ruedas), y se concentra en "
            f"acciones que subieron en el período.",
            f"La **MAE es peor**: mediana a 60 ruedas {f('mae60_mediana')} contra {f('mae60_base')} de la base. Se compra "
            f"después de una caída y el precio sigue cediendo antes de rebotar.",
            f"Con los 13F: los rangos calculados solo con datos previos **no coinciden mejor que el azar** con las zonas "
            f"donde compraron los fondos ({f('solape_rodante')} contra {f('solape_control')} de un rango aleatorio) y la "
            f"muestra es muy pequeña ({f('n_trimestres_13f')} trimestres).",
            "Los pisos de valoración, Form 4 y STOCK Act **no se probaron** empíricamente (faltan series históricas "
            "*point-in-time*). Hay sesgo de supervivencia: la muestra eran acciones grandes que ganaron."]},
        {"aviso": "**Conclusión honesta.** *Lo que aporta:* disciplina, un plan de entradas escalonadas, riesgo definido "
                  "antes de comprar, trazabilidad con fuentes primarias (SEC) y niveles que no dependen del cierre "
                  "intradía. *Lo que NO se puede afirmar:* que las zonas predigan rebotes, que el índice anticipe "
                  "resultados ni que esto supere a comprar sin más. Es una herramienta para ordenar y planificar, no una "
                  "señal."},

        "### 5. Un ejemplo sencillo: semiconductores",
        {"ejemplo": f"**ILUSTRATIVO, NO REAL.** Todas las cifras de este ejemplo son inventadas para explicar; no son "
                    f"precios, datos ni zonas reales de NVDA ni de ningún otro ticker."},
        "Los semiconductores son un sector **cíclico y muy volátil**: pasan de épocas de demanda enorme a épocas de "
        "exceso de inventario, y las acciones se mueven mucho más que el mercado. Para una empresa como NVDA, "
        "*imagina* estos números:",
        {"lista": [
            f"Precio actual (inventado): **{_es(ej['precio'], 0)} USD**. El modelo marca tres zonas por debajo, con "
            f"techos en {_es(t1[0], 0)}, {_es(t2[0], 0)} y {_es(t3[0], 0)} USD (ejemplo inventado).",
            f"Con 1000 USD (inventados) en tramos de {pct0(t1[1])} %, {pct0(t2[1])} % y {pct0(t3[1])} %, tu precio "
            f"promedio si se ejecutan los tres sería de **{_es(prom, 1)} USD**.",
            f"Supón que el precio cae hasta {_es(ej['minimo'], 0)} USD antes de rebotar. Quien compró todo en el primer "
            f"techo ({_es(t1[0], 0)}) sufrió una MAE de **{_es(mae_1, 1)} %**; con el escalonamiento, medida contra el "
            f"precio promedio, fue de {_es(mae_prom, 1)} %."]},
        "**Por qué importan aquí la MAE y el escalonamiento.** En un sector volátil el precio suele pasar de largo "
        "por el primer nivel y seguir cayendo antes de rebotar (justo lo que mostró la auditoría: MAE peor que la "
        "base). Por eso el modelo no manda todo a un solo precio: reparte en varios tramos y te muestra la MAE de "
        "antemano, para que decidas cuánto caída puedes aguantar *antes* de comprar y no después.",
        "**¿Y si cambia el ciclo del sector?** Las zonas se calculan con la historia (por ejemplo, "
        f"{p['vp_anios']} años de volumen). Si el sector pasa de un ciclo a otro (de auge a recesión, o por un cambio "
        "tecnológico), esas zonas pueden dejar de ser relevantes: el precio las perfora y no rebota. El modelo "
        "no tiene ninguna lógica específica de sector ni de ciclo; no sabe en qué fase está la industria. Las zonas se "
        "recalculan al pulsar Analizar y el backtest mide solo el pasado, que puede no repetirse.",

        "### 6. Limitaciones, en corto",
        {"lista": [
            "Los 13F llegan con hasta 45 días de retraso y sin día ni precio de compra; solo se consultan "
            f"{n_ges} gestores ({len(ges['activos'])} activos): es una muestra mínima de fondos, no el universo.",
            f"Sesgo de supervivencia: la auditoría usó {len(p['tickers_bt'])} acciones de gran capitalización de "
            f"{p['anios_bt_ref']} años mayormente alcistas. Las órdenes se solapan y las pruebas estadísticas salen "
            f"infladas.",
            "Los pisos de valoración (P/E, EV/FCF, DCF) no están auditados.",
            "No se modelan costos de transacción, impuestos ni liquidez.",
            "Sector cíclico o cambio de régimen: lo que funcionó (o no) en el pasado puede no repetirse.",
            "Los datos que faltan se excluyen del índice (baja la cobertura) y no se rellenan con valores neutros.",
            f"Con menos de {p['min_fills']} ejecuciones simuladas, las métricas del backtest de un ticker son ruido."]},
        {"aviso": "Material educativo; no es asesoría financiera."}]
    return {"id": "logica", "titulo": "2. La lógica detrás: cómo y por qué (en simple)", "icono": "psychology",
            "abierta": True, "parrafos": par}


def _ejemplo_valor_justo() -> dict[str, Any]:
    """Ejemplo ILUSTRATIVO calculado con el codigo real de ``fair_value`` (todas las cifras de entrada son inventadas)."""
    e = fv.EntradasValoracion(ticker="EJEMPLO", precio=100.0, acciones_diluidas=10.0, fcf_ltm=100.0, eps_ltm=8.0, bvps=60.0,
                              caja=0.0, deuda_total=0.0, tasa_impositiva=0.21, rf=fv.RF_DEFECTO, beta=1.0,
                              hist_fcf=[60.0, 70.0, 80.0, 90.0, 100.0], hist_ingresos=[500.0, 560.0, 620.0, 690.0, 760.0],
                              hist_eps=[5.0, 5.8, 6.6, 7.3, 8.0], multiplos_hist={"pe": [14.0, 15.0, 16.0, 15.0, 15.0]})
    p = fv.ParametrosValoracion(wacc=0.10)
    ids = ["dcf_10y_fcf", "pe", "graham"]
    esc = fv.calcular_escenarios(e, p, ids)
    ms = {m["id"]: m for m in esc["modelos"]}
    return {"entradas": e, "params": p, "esc": esc, "agg": esc["medio"], "agg_pes": esc["pesimista"],
            "dcf": ms["dcf_10y_fcf"]["precio_medio"], "dcf_pes": ms["dcf_10y_fcf"]["precio_pesimista"],
            "pe": ms["pe"]["precio_medio"], "pe_pes": ms["pe"]["precio_pesimista"], "graham": ms["graham"]["precio_medio"],
            "g1": esc["supuestos"]["medio"]["crecimiento_inicial_fcf"]}


def _seccion_valor_justo() -> dict:
    """Seccion "Valor justo" de la pestana Modelo: lenguaje simple; TODAS las constantes se leen de ``fair_value``."""
    ej = _ejemplo_valor_justo()
    e, p, agg, pes = ej["entradas"], ej["params"], ej["agg"], ej["agg_pes"]
    mos = fv.MARGEN_SEGURIDAD_DEFECTO
    n_fam = {f: sum(1 for m in fv.MODELOS if m[2] == f) for f in fv.FAMILIAS}
    rg = fv.RANGOS_MULTIPLOS
    tc, tm, gt, cm = fv.TOPE_CRECIMIENTO_ETAPA1, fv.TOPE_MARGEN, fv.G_TERMINAL, fv.COMPRESION_MULTIPLOS
    par: list[Any] = [
        {"aviso": fv.AVISO},
        "**Qué es.** Una estimación del precio «razonable» de una acción según lo que gana, lo que debe y lo que tiene en "
        "caja. No usa el gráfico de precios: usa los estados financieros (SEC EDGAR, 10-K y 10-Q). La app calcula "
        f"{len(fv.MODELOS)} modelos y los consolida en **un número por escenario**.",
        "### Dos escenarios: Medio y Pesimista (no hay optimista)",
        "Ambos son **supuestos de escenario** fijados de antemano, **no predicciones**: cambian la tasa de descuento, el "
        "crecimiento y los topes, pero no «adivinan» el futuro.",
        {"tabla": {"columnas": ["Supuesto", "Medio", "Pesimista"],
                   "filas": [
                       ["WACC (tasa de descuento)", f"automático, acotado a {_pct(fv.WACC_MIN)}-{_pct(fv.WACC_MAX)}",
                        f"Medio + {fv.WACC_PESIMISTA_SPREAD * 1e4:.0f} pb, mínimo {_pct(fv.WACC_PESIMISTA_MIN)}"],
                       ["Crecimiento perpetuo g∞", _pct(gt["medio"]), f"{_pct(gt['pesimista'])} (nunca mayor que el Medio)"],
                       [f"Tope de crecimiento (años 1-{fv.ANIOS_ETAPA1})", _pct(tc["medio"], 0), _pct(tc["pesimista"], 0)],
                       ["Tope del margen objetivo (sobre ingresos)", _pct(tm["medio"], 0), _pct(tm["pesimista"], 0)],
                       ["Múltiplos objetivo", "sin castigo", f"{_pct(cm['pesimista'], 0)} (compresión)"],
                       ["EPV (crecimiento cero)", f"se excluye si los ingresos crecen más de {_pct(fv.EPV_CRECIMIENTO_MAX, 0)} al año",
                        "se incluye como piso"],
                       ["Tope de crecimiento de Lynch", f"{_es(fv.LYNCH_TOPE_PCT_ESC['medio'], 0)} %",
                        f"{_es(fv.LYNCH_TOPE_PCT_ESC['pesimista'], 0)} %"]]}},
        "### El WACC: de dónde sale",
        f"**Tasa libre de riesgo (Rf):** el rendimiento del bono a 10 años de EE. UU. (^TNX de yfinance, válido entre "
        f"{_es(fv.RF_RANGO_PCT[0], 1)} % y {_es(fv.RF_RANGO_PCT[1], 0)} %; si falla se usa {_pct(fv.RF_DEFECTO, 2)}). **Prima de riesgo "
        f"(ERP):** {_pct(fv.ERP_DEFECTO, 1)} fija. **Beta de Blume:** {_es(fv.BLUME_PESO_RAW, 2)} x beta de yfinance + "
        f"{_es(1 - fv.BLUME_PESO_RAW, 2)} (la beta tiende a 1; se acota a {_es(fv.BETA_RAW_MIN, 0)}-{_es(fv.BETA_RAW_MAX, 0)} para "
        f"descartar datos basura). **Costo del patrimonio** ke = Rf + beta x ERP; **costo de la deuda** kd después de impuestos; "
        f"el WACC pondera ambos con los pesos reales de patrimonio y deuda. El Medio se acota a {_pct(fv.WACC_MIN)}-"
        f"{_pct(fv.WACC_MAX)}; el Pesimista es el Medio vigente + {fv.WACC_PESIMISTA_SPREAD * 1e4:.0f} pb con mínimo "
        f"{_pct(fv.WACC_PESIMISTA_MIN)}. Si mueves el slider de WACC, sustituye al Medio y el Pesimista se deriva de él.",
        "### Las familias de modelos, con un ejemplo corto",
        f"Empresa **inventada** con precio {_es(e.precio, 0)} USD, {_es(e.acciones_diluidas, 0)} acciones, flujo de caja "
        f"libre (FCF) de {_es(e.fcf_ltm, 0)} (creció de 60 a 100 en 5 años), ganancia por acción (EPS) de {_es(e.eps_ltm, 0)}, "
        f"valor contable por acción de {_es(e.bvps, 0)} y WACC de {_pct(p.wacc, 0)}:",
        {"lista": [
            f"**DCF** ({n_fam['DCF']} modelos: 5 y 10 años sobre FCF, EBITDA e ingresos). *Analogía:* cuánto pagarías hoy por "
            f"un negocio que te va a dar flujos de caja durante años, descontados porque un dólar de mañana vale menos que "
            f"uno de hoy. El DCF principal es de **{fv.N_ANIOS_DCF} años en 2 etapas** con convención de **mitad de año** (los "
            f"flujos llegan repartidos durante el año, no el 31 de diciembre): en los años 1 a {fv.ANIOS_ETAPA1} crece "
            f"{_pct(fv.FRACCION_CRECIMIENTO, 0)} del crecimiento fundamental (tope {_pct(tc['medio'], 0)} Medio / "
            f"{_pct(tc['pesimista'], 0)} Pesimista) y desde el año {fv.ANIOS_ETAPA1 + 1} decae linealmente hasta g∞ mientras los "
            f"márgenes convergen a su mediana histórica (tope {_pct(tm['medio'], 0)} / {_pct(tm['pesimista'], 0)}). Los ids "
            f"«5 años» son el mismo motor con el valor terminal en el año {fv.N_ANIOS_DCF_CORTO}. En el ejemplo "
            f"(crecimiento de etapa 1 de {_pct(ej['g1'])}): **{_es(ej['dcf'], 1)} USD** (Medio) y **{_es(ej['dcf_pes'], 1)} USD** "
            f"(Pesimista).",
            f"**Múltiplos** ({n_fam['Múltiplos']} modelos: {', '.join(n for _i, n, f in fv.MODELOS if f == 'Múltiplos')}). "
            f"*Analogía:* tasar una "
            f"casa por lo que se paga por casas parecidas. El múltiplo objetivo es la **mediana recortada** de los múltiplos "
            f"históricos propios, acotada a rangos fijos (P/E {_es(rg['pe'][0], 0)}-{_es(rg['pe'][1], 0)}, EV/EBITDA "
            f"{_es(rg['ev_ebitda'][0], 0)}-{_es(rg['ev_ebitda'][1], 0)}, EV/Ingresos {_es(rg['ev_revenue'][0], 1)}-"
            f"{_es(rg['ev_revenue'][1], 0)}, P/B {_es(rg['pb'][0], 1)}-{_es(rg['pb'][1], 0)}, P/FCF {_es(rg['p_fcf'][0], 0)}-"
            f"{_es(rg['p_fcf'][1], 0)}) y **mezclada** {_pct(fv.PESO_MULTIPLO_PROPIO, 0)} propio + "
            f"{_pct(1 - fv.PESO_MULTIPLO_PROPIO, 0)} con un benchmark sectorial. Ese benchmark es una **aproximación fijada a "
            f"mano** (no un dato de mercado en vivo), con fecha {fv.BENCHMARK_FECHA}. En el ejemplo, con P/E histórico "
            f"mediano de 15, el P/E da **{_es(ej['pe'], 1)} USD** (Medio) y **{_es(ej['pe_pes'], 1)} USD** (Pesimista, con "
            f"{_pct(cm['pesimista'], 0)} de compresión). **P/E con EPS forward:** si el EPS contable (GAAP) de los últimos "
            f"12 meses es claramente menor que el esperado por los analistas (cociente por debajo de "
            f"{_es(fv.PE_FWD_R_INICIO, 2)}; mezcla completa por debajo de {_es(fv.PE_FWD_R_TOTAL, 2)}), el P/E mezcla el EPS "
            f"forward descontado un año: la amortización de intangibles de una gran adquisición (AVGO con VMware) castiga el "
            f"EPS GAAP sin reducir la caja que genera el negocio. Un crecimiento normal no activa la mezcla (pagaría el "
            f"crecimiento dos veces). **EV/OCF** (rango {_es(rg['ev_ocf'][0], 0)}-{_es(rg['ev_ocf'][1], 0)}x, si el motor lo "
            f"define) valora el flujo de caja operativo, que tampoco resta esa amortización.",
            f"**Dividendos** ({n_fam['Dividendos']} modelo: DDM de Gordon). Valora la acción por los dividendos que paga. Solo "
            f"aplica a empresas que pagan un dividendo relevante (al menos {_pct(fv.DDM_RENDIMIENTO_MIN, 0)} de rendimiento).",
            f"**Valor** ({n_fam['Valor']} modelos: EPV de Greenwald, Graham y Lynch). Son reglas clásicas, pero NO son "
            f"«conservadoras» en general: tienen sesgos estructurales. En empresas con ROE alto y muchas recompras suelen dar "
            f"muy por debajo del precio (Graham y EPV subestiman negocios con poco capital contable; Lynch usa el crecimiento "
            f"histórico y ignora los dividendos); Graham no aplica con P/B mayor que {_es(fv.GRAHAM_PB_MAX, 0)}. Ejemplo de "
            f"Graham: raíz de {_es(fv.GRAHAM_FACTOR, 1)} x EPS x valor contable = **{_es(ej['graham'], 1)} USD**."]},
        "### Modelos por sector (perfil) y modelos adicionales",
        *texto_perfiles(),
        *([("Modelos adicionales del motor: " + "; ".join(
            f"**{n}**: {_expl_modelos()[i]}" for i, n, _f in fv.MODELOS
            if i in ("dcf_5y_ebitda_exit", "dcf_10y_ebitda_exit", "dcf_10y_revenue_exit", "ev_fcf", "exceso_retorno", "p_ffo",
                     "p_s")))] if any(i in fv.IDS_MODELOS for i in ("dcf_5y_ebitda_exit", "dcf_10y_ebitda_exit",
                                                                     "dcf_10y_revenue_exit", "ev_fcf", "exceso_retorno",
                                                                     "p_ffo", "p_s")) else []),
        texto_wacc(),
        *([texto_filtro_mediana()] if texto_filtro_mediana() else []),
        "### El valor justo consolidado y el margen de seguridad",
        f"Se filtran los modelos activos y válidos, con {fv.MIN_MODELOS_IQR} o más se descartan los outliers (IQR) y el "
        f"valor justo es un **promedio ponderado por familias** (DCF, Múltiplos y Valor / Dividendos). "
        + regla_pesos_familias()
        + " No es el promedio simple de los modelos (ahí los DCF dominarían) ni el promedio que iguala el peso de cada "
          "familia (1/3 fijo, donde un único modelo pesaría como seis); ese promedio igualado, la mediana y el promedio "
          "simple se muestran solo como información complementaria. La tarjeta muestra los pesos reales del ticker. Los "
          "botones «Solo DCF» y «Solo Múltiplos» muestran visiones distintas del mismo negocio y pueden diferir mucho.",
        {"ejemplo": f"Con esos tres números (DCF, P/E y Graham: un modelo por familia, así que las tres pesan lo mismo) el "
                    f"Escenario Medio es "
                    f"**{_es(agg['fair_value'], 1)} USD** y el Pesimista **{_es(pes['fair_value'], 1)} USD**. El **margen de "
                    f"seguridad** es un descuento voluntario por prudencia (por defecto {_pct(mos, 0)}) sobre el Medio: "
                    f"{_es(agg['fair_value'], 1)} x (1 - {_es(mos, 2)}) = **{_es(agg['margin_of_safety_price'], 1)} USD**. "
                    f"Es el precio al que el modelo todavía deja ese colchón por si los supuestos fallan."},
        f"**Potencial (Upside):** (valor justo - precio) / precio. Positivo = el precio está por debajo del valor "
        f"estimado; negativo = por encima. No es una predicción de que el precio converja. La etiqueta de diagnóstico dice "
        f"«Sobrevalorada» si el precio está {_pct(UMBRAL_DIAGNOSTICO, 0)} o más por encima del valor justo Medio, "
        f"«Infravalorada» si está {_pct(UMBRAL_DIAGNOSTICO, 0)} o más por debajo y «En línea» entre ambos.",
        "### Incertidumbre (CV) y outliers",
        f"La **incertidumbre** mide cuánto discrepan los modelos entre sí: es el coeficiente de variación (CV = desviación "
        f"estándar / promedio de los modelos usados). **Baja** si el CV es menor que {_es(fv.CV_BAJO, 2)}, **Media** entre "
        f"{_es(fv.CV_BAJO, 2)} y {_es(fv.CV_ALTO, 2)} y **Alta** si supera {_es(fv.CV_ALTO, 2)} o si quedan menos de "
        f"{fv.MIN_MODELOS_CONFIABLE} modelos. Una incertidumbre alta no es un fallo: indica que los modelos no se ponen de "
        f"acuerdo y que el consolidado vale poco.",
        f"**Outliers:** con {fv.MIN_MODELOS_IQR} o más modelos válidos se descartan los que quedan fuera de "
        f"[Q1 - {_es(fv.IQR_K, 1)} x IQR, Q3 + {_es(fv.IQR_K, 1)} x IQR] (rango intercuartílico). Se marcan «Outlier». "
        f"Un outlier queda excluido mientras haya {fv.MIN_MODELOS_IQR} o más modelos válidos; con menos ya no se filtra. "
        f"Puedes desactivar cualquier modelo con su casilla (si desactivas otros hasta quedar con menos de "
        f"{fv.MIN_MODELOS_IQR}, el filtro deja de aplicarse y el outlier vuelve a contar).",
        "### La tarjeta de la pestaña Valor Justo",
        f"Cuatro cifras: **valor justo promedio** (Escenario Medio, con el precio de margen de seguridad debajo), "
        f"**Upside** (verde si el precio está por debajo del valor justo, rojo si está por encima; «Infravalorada» o "
        f"«Sobrevalorada» a partir de ±{_pct(UMBRAL_DIAGNOSTICO, 0)}), **incertidumbre** (Baja / Media / Alta según el CV) y "
        f"**rango** (del piso Pesimista al máximo de los modelos válidos). Debajo, tres pistas con la **misma escala**: el "
        f"rango de 52 semanas con el precio, los objetivos de analistas (si hay cobertura) y el rango de los modelos con el "
        f"valor justo Medio; la línea vertical tenue es el precio actual.",
        "### La gráfica histórica (compacta)",
        f"Precio frente a valor justo Medio, con sombreado verde (precio por debajo) o rojo (por encima). Es una "
        f"**reconstrucción ilustrativa con el modelo actual**, no un dato publicado: cada reporte se valora de forma "
        f"**causal** con lo ya público en su fecha ({fv.REZAGO_PUBLICACION_DIAS} días de rezago) y entre reportes la curva se "
        f"interpola en línea recta, así que entre dos reportes no es point-in-time. El último punto es el **ancla**: el valor "
        f"justo de hoy, que usa el último balance y el crecimiento forward de yfinance. La tasa libre de riesgo, la prima de "
        f"riesgo, la beta, el sector y los sliders son los vigentes en todas las fechas (**no son point-in-time**). El motor "
        f"sigue calculando las bandas de ±10/20/30 % y la proyección a 12 meses, que es **ilustrativa**, no una predicción; "
        f"la gráfica compacta no las dibuja.",
        "### Método InvestingPro (Finbox) frente al motor propio",
        *texto_metodo_ip(),
        {"tabla": {"columnas": ["", "InvestingPro (Finbox)", "Motor propio"],
                   "filas": [["Consolidado", "media simple de los modelos", "pesos por familia (raíz del n.º de modelos)"],
                             ["Outliers", f"fuera si > {_es(umbrales_outlier_ip()[0], 0)}× o < "
                                          f"{_es(umbrales_outlier_ip()[1], 1)}× el precio", "IQR y ±80 % de la mediana"],
                             ["Múltiplo objetivo", "media de propio, pares y sector", "mediana propia recortada + sector"],
                             ["Modelos por defecto", "todos menos EPV (y los que no aplican)", "según el perfil sectorial"],
                             ["Rango (Spread)", "mín–máx de los modelos usados", "piso Pesimista – máximo de los modelos"]]}},
        "El selector «Método» de la pestaña Valor Justo elige uno u otro (InvestingPro por defecto) y se recuerda por ticker; "
        "la línea de Análisis y la línea azul de valor justo histórico siguen al método elegido.",
        "### ADRs y empresas que reportan en otra moneda",
        "Si la empresa reporta en una moneda distinta de la de cotización (ASML en euros, TSM en dólares taiwaneses), todos "
        "los importes de los estados se convierten con el **tipo de cambio vigente** (par de yfinance, p. ej. EURUSD=X) y "
        "se ajustan por el **ratio ADR** (cuántas acciones ordinarias representa cada título cotizado). El tipo de cambio "
        "**histórico** de cada reporte no se aplica: la serie histórica y los múltiplos pasados usan el mismo cambio de "
        "hoy, y los avisos de la pestaña lo indican. Un emisor extranjero sin 10-Q trimestrales tiene menos puntos en la "
        "gráfica histórica.",
        "### No es lo mismo que los niveles de compra técnicos (y cómo se complementan)",
        "Los **niveles técnicos** (zonas N1-N4) responden *dónde* dejar órdenes límite según estructuras de precio y "
        "volumen. El **valor justo** responde *cuánto parece valer* el negocio según sus cifras. Son preguntas "
        "distintas y no se mezclan en ningún cálculo: el valor justo es aditivo y no mueve las zonas.",
        {"tabla": {"columnas": ["Si ocurre...", "Lectura posible"],
                   "filas": [["Una zona N1 cae por debajo del valor justo con margen",
                              "Coinciden la estructura de precio y la valoración: más respaldo para dejar la orden ahí."],
                             ["Una zona N1 cae por encima del valor justo",
                              "La estructura de precio y la valoración discrepan: conviene revisar los supuestos."],
                             ["El precio está muy por encima del valor justo",
                              "Las zonas técnicas pueden quedar lejos; no implica que el precio vaya a bajar."]]}},
        "### Limitaciones, en corto",
        {"lista": [
            f"**El Escenario Medio puede dar valores muy por encima del precio en negocios de hipercrecimiento.** Con un "
            f"tope de crecimiento de {_pct(tc['medio'], 0)} durante {fv.ANIOS_ETAPA1} años, márgenes de hasta {_pct(tm['medio'], 0)} y "
            f"g∞ de {_pct(gt['medio'])}, el modelo lo permite: en una medición con datos reales de NVDA (precio de unos 149 USD) "
            f"el Medio dio unos 220 USD y los DCF de 10 años entre 397 y 475 USD. Eso es lo que dicen los supuestos, no una "
            f"predicción.",
            f"**El Pesimista es un estrés duro, no un «peor caso realista»** (WACC mínimo {_pct(fv.WACC_PESIMISTA_MIN)}, "
            f"crecimiento topado a {_pct(tc['pesimista'], 0)}, múltiplos {_pct(cm['pesimista'], 0)}): en una empresa defensiva "
            f"como KO dio cerca de un 61 % por debajo del precio. Ambos escenarios son supuestos, no predicciones.",
            f"**Sensibilidad:** el DCF cambia mucho con pequeños cambios del WACC ({_pct(fv.WACC_MIN, 1)} a "
            f"{_pct(fv.WACC_MAX, 1)} en el cálculo automático) y de g∞ ({_pct(fv.CRECIMIENTO_TERMINAL_DEFECTO)} por defecto). "
            f"Por eso la pestaña tiene sliders para probarlo; g no puede superar WACC - {_es(fv.DIF_MIN_WACC_G * 100, 1)} pp.",
            "**El valor terminal domina el DCF:** la mayor parte del valor sale de los flujos después del último año "
            "proyectado, que es lo más incierto.",
            f"**Datos LTM (últimos 12 meses) con rezago:** vienen de 10-K/10-Q, que se publican semanas después del cierre. "
            f"El crecimiento fundamental mezcla {_pct(fv.PESO_CAGR, 0)} del CAGR histórico winsorizado (3 y 5 años), "
            f"{_pct(fv.PESO_MOMENTUM, 0)} de la variación del último año y {_pct(fv.PESO_FORWARD, 0)} del crecimiento esperado de "
            f"yfinance (este último no es point-in-time).",
            "**Sectores donde no aplica:** bancos y aseguradoras (EBITDA y FCF no significan lo mismo; solo se usan P/E, "
            "P/B, DDM, Graham y Lynch), empresas con pérdidas (varios modelos se marcan «No aplica» con su motivo) y "
            f"dividendos simbólicos (menos de {_pct(fv.DDM_RENDIMIENTO_MIN, 0)} de rendimiento).",
            f"**Los modelos no son independientes:** los 6 DCF comparten WACC, g y crecimiento, y Graham, Lynch, P/E y P/B "
            f"salen de EPS y valor contable. N modelos no equivalen a N confirmaciones; por eso la incertidumbre «Baja» "
            f"exige modelos de al menos {fv.MIN_FAMILIAS_BAJA} grupos de familias.",
            f"**Ciclos y commodities:** un flujo muy variable con subidas y bajadas se normaliza (media de los últimos "
            f"{fv.N_NORMALIZACION} años, crecimiento inicial = g) en vez de extrapolar un valle o un pico; también puede "
            f"confundir un hecho puntual (un pago de impuestos extraordinario) con un ciclo. Y con menos de "
            f"{fv.MIN_ANIOS_FCF} años de flujo positivo el DCF de FCF no aplica.",
            "**Sectores no cubiertos:** REITs y utilities no se tratan con FFO ni con su estructura regulada; bancos y "
            "aseguradoras usan solo los modelos de resultados.",
            "**Qué cuenta como flujo, caja y deuda:** el FCF suma la remuneración en acciones (SBC) como si fuera efectivo "
            "(del orden del 6 al 10 % del FCF en las grandes tecnológicas); la deuda excluye arrendamientos y la caja solo "
            "incluye inversiones corrientes (las no corrientes no cuentan); en el DCF de FCF se suman los intereses "
            "después de impuestos al FCF y se resta la deuda aparte.",
            "**Topes por construcción:** cuando un tope está activo (múltiplo, crecimiento, margen, beta o WACC acotados) el "
            "resultado de ese modelo depende del tope y no solo de los datos: la pestaña lo marca como «tope activo».",
            f"**Poco soporte:** con menos de {fv.MIN_MODELOS_CONFIABLE} modelos, o sin DCF, el consolidado tiene soporte "
            f"mínimo; la línea del gráfico y el diagnóstico lo indican («incert. Alta» o «n=2»).",
            f"**Local vs nube:** en tu equipo se usan hasta {fv.ANIOS_LOCAL} años de historia y un caché en disco; en la versión "
            f"web de presentación solo {fv.ANIOS_NUBE} años (visor ligero), con menos reportes para los múltiplos históricos.",
            "**Otros DCF del proyecto:** los pisos de valoración de los niveles técnicos usan un DCF más conservador (tope "
            "de crecimiento inicial y tasa fijos, ver la sección 3) que el de esta pestaña: conviven con supuestos "
            "distintos y no deben compararse como si fueran el mismo.",
            "**No es una predicción ni un precio objetivo**, y no se auditó con backtesting como los niveles técnicos."]}]
    return {"id": "valor_justo", "titulo": "11. Valor justo: qué es, cómo se calcula y cómo se complementa",
            "icono": "balance", "abierta": False, "parrafos": par}


def _pct_o_nd(v: Any, dec: int = 1) -> str:
    x = _num(v)
    return "n/d" if x is None else _es(x * 100, dec) + " %"


def seccion_regimen(v: dict | None = None) -> dict:
    """Seccion «Modelo confluente filtrado por régimen» de la pestaña Modelo: lenguaje sencillo, constantes leidas de
    ``regimen.py`` / ``volume_liquidity.py`` y validacion leida TAL CUAL de ``resultados_regimen.json``."""
    from src.levels import regimen as rg
    from src.levels import volume_liquidity as vl
    v = cargar_validacion_regimen() if v is None else v
    nota = nota_validacion_regimen(v)
    par: list[Any] = [
        {"aviso": "Contexto descriptivo, no una señal. " + nota["texto"].replace("; ver Modelo › Régimen", "")},
        "**Qué es.** Un modelo «confluente» mira tres cosas a la vez: el **régimen** de la acción (en qué fase de su "
        "tendencia está), el **nivel** (las zonas de compra de las secciones anteriores) y la **valoración** (el valor "
        "justo Medio). La pestaña Análisis muestra los tres pilares juntos para que los leas de un vistazo; **no los "
        "combina en ninguna orden ni recomendación**.",
        "### Las 4 etapas de Weinstein",
        f"Stan Weinstein (1988) describe el ciclo de una acción con su **media móvil de {rg.N_SMA_SEMANAS} semanas** "
        f"(SMA30, gráfico semanal). *Analogía:* las estaciones de un cultivo. **Etapa 1, base** (invierno que termina): "
        f"tras una caída, el precio lateraliza alrededor de una media plana. **Etapa 2, avance** (primavera-verano): la "
        f"media sube y el precio va por encima. **Etapa 3, techo** (otoño): la subida pierde fuerza y la media se aplana. "
        f"**Etapa 4, declive** (invierno): la media baja y el precio va por debajo.",
        {"lista": [
            f"La pendiente es el cambio % de la SMA30 en {rg.K_PENDIENTE} semanas: «sube» o «baja» desde "
            f"±{_es(rg.UMBRAL_TENDENCIA_PCT, 2)} % y vuelve a «plana» por debajo de ±{_es(rg.UMBRAL_PLANA_PCT, 2)} % "
            f"(histéresis, para no saltar de etapa con cada semana).",
            f"Un retroceso de hasta {_es(rg.TOLERANCIA_RETROCESO_PCT, 1)} % a través de la media no cambia una etapa 2 o 4 "
            f"si la pendiente sigue; un cambio de etapa necesita {rg.SEMANAS_CONFIRMACION} semanas seguidas de la misma "
            f"lectura y se fecha en la semana que se confirma (nunca se reescribe el pasado).",
            "Solo se usan semanas CERRADAS (viernes); en el gráfico diario cada valor semanal rige desde el lunes siguiente.",
            "La «confianza» del chip es una puntuación heurística de 0 a 1 (holgura de las condiciones y persistencia), "
            "no una probabilidad."]},
        "### La fuerza relativa de Mansfield",
        f"Compara la acción con el S&P 500: RS = precio / índice; Mansfield = (RS / su media de {rg.N_RS_SEMANAS} semanas "
        f"- 1) x 100. **Positivo** = en el último año la acción lo hace mejor que el mercado; **negativo** = peor. Con "
        f"menos de {rg.N_SMA_SEMANAS + rg.K_PENDIENTE} semanas (SMA30 y su pendiente) o de {rg.N_RS_SEMANAS} semanas de RS la "
        f"etapa queda «sin datos» y se explica el motivo (le pasa a acciones recién listadas y puede pasar en la nube, que "
        f"descarga 3 años).",
        "### El perfil de volumen (POC, VAH, VAL)",
        f"Reparte el volumen negociado de los últimos {vl.VP_ANIOS} años por niveles de precio. **POC** (Point of Control) "
        f"es el precio con más volumen; la **Value Area** es la franja que concentra el {_pct(vl.VALUE_AREA_PCT, 0)} del "
        f"volumen, entre **VAL** (borde inferior) y **VAH** (borde superior). Son precios donde mucha gente compró o "
        f"vendió y por eso alimentan las zonas de nivel.",
        "### Indicadores verificados",
        "Las medias, el ATR, las bandas de Keltner y Bollinger y el VWAP están escritos en pandas/numpy puro "
        "(src/levels/indicadores.py) y se comprobaron numéricamente contra **pandas-ta** (fixtures guardadas en "
        "tests/fixtures). pandas-ta se usa como **referencia** en un entorno aislado, **no como dependencia** de la "
        "aplicación; las diferencias de convención (semilla de Wilder, desviación muestral) están documentadas en el código."]
    if v:
        pr = v.get("parametros") or {}
        cc = v.get("cross_check_vectorbt") or {}
        wf = v.get("walk_forward") or []
        anios_wf = [w.get("anio") for w in wf if w.get("anio") is not None]
        ll = cc.get("llenados") or {}
        par += [
            "### Cómo se validó (pre-registro, IS/OOS, walk-forward y vectorbt)",
            {"lista": [
                f"**Pre-registro** ({v.get('version_params', 'n/d')}): hipótesis, métricas y criterio de éxito se fijaron "
                f"ANTES de calcular nada fuera de muestra (docs/METODOLOGIA.md §9.1). No se optimizó ningún parámetro del "
                f"régimen.",
                f"**Muestra:** {len(pr.get('universo') or [])} acciones grandes, una orden cada {pr.get('paso', 'n/d')} "
                f"ruedas durante {pr.get('anios', 'n/d')} años, con vida de {pr.get('vida_orden', 'n/d')} ruedas; benchmark "
                f"{(v.get('meta') or {}).get('benchmark', 'n/d')}.",
                f"**Partición:** dentro de muestra (IS) hasta {pr.get('corte_is', 'n/d')}; fuera de muestra (OOS) "
                f"{_periodo_oos(v)}. Un efecto que solo aparece en IS no cuenta como logro.",
                f"**Walk-forward** anual con reglas fijas: {len(anios_wf)} años"
                + (f" ({min(anios_wf)}-{max(anios_wf)})" if anios_wf else "") + ".",
                f"**Inferencia:** bootstrap por bloques ticker-año ({pr.get('n_boot', 'n/d')} remuestreos), permutaciones "
                f"({pr.get('n_perm', 'n/d')}) y corrección de Holm al {_es((pr.get('alfa') or 0) * 100, 0)} %.",
                f"**Cross-check con vectorbt** ({cc.get('herramienta', 'n/d')}) en {', '.join(cc.get('tickers') or [])}: "
                f"de {ll.get('n_ordenes', 'n/d')} órdenes, la reimplementación independiente llenó "
                f"{ll.get('n_llenadas_indep', 'n/d')} y el motor {ll.get('n_llenadas_br', 'n/d')}; "
                f"{len(cc.get('discrepancias') or [])} discrepancias en los retornos."]},
            {"tabla": {"columnas": ["Hipótesis", "Qué afirma", "IS cumple", "OOS cumple", "Veredicto"],
                       "filas": [[h, HIPOTESIS_REGIMEN.get(h, ""),
                                  "sí" if ((v["veredictos"][h].get("IS") or {}).get("cumple")) else "no",
                                  "sí" if ((v["veredictos"][h].get("OOS") or {}).get("cumple")) else "no", x]
                                 for h, x in veredictos_regimen(v).items()]}},
            "**Métricas fuera de muestra por política** (desde el llenado; «ITT − cierre» = orden límite por intención de "
            "operar menos comprar al cierre el mismo día, a 60 ruedas):",
            {"tabla": {"columnas": ["Política", "Órdenes", "Fills", "Fill rate", "Ret. 60 media", "Ret. 252 media",
                                    "MAE60 media", "ITT − cierre 60"],
                       "filas": [[nombre, str(m.get("n_ordenes", "n/d")), str(m.get("n_fills", "n/d")),
                                  _pct_o_nd(m.get("fill_rate")), _pct_o_nd(m.get("ret60_media")),
                                  _pct_o_nd(m.get("ret252_media")), _pct_o_nd(m.get("mae60_media")),
                                  _pct_o_nd(m.get("itt_exc60_media"))]
                                 for nombre, clave in (("Sin filtro", "pol:sin_filtro"),
                                                       ("Evitar declive (todo salvo etapa 4)", "pol:evitar_declive"),
                                                       ("Weinstein (etapa 2 o 1 con RS > 0)", "pol:weinstein"),
                                                       ("Solo etapa 4", "etapa:4"))
                                 for m in [((v.get("metricas") or {}).get("OOS") or {}).get(clave) or {}]]}},
        ]
        if nota["h4b"]:
            par.append("**El dato que más importa:** " + nota["h4b"])
        par.append("### Limitaciones (del propio estudio)")
        par.append({"lista": [str(a) for a in v.get("advertencias") or []]})
    else:
        par.append({"aviso": "No se encontró resultados_regimen.json: la validación no se puede mostrar."})
    par += [
        "### Cómo usarlo (conclusión honesta)",
        "El régimen sirve para **describir y gestionar el riesgo**: saber si estás comprando en una caída (etapa 4), en un "
        "techo o en una tendencia alcista, dimensionar la posición o esperar a tener más información. **No es un filtro de "
        "rentabilidad demostrado**: en la validación fuera de muestra filtrar por etapa no mejoró los resultados de forma "
        "significativa, y la orden límite en la zona no superó a comprar al cierre. El campo «entrada_permitida» de cada "
        "zona en la exportación (Weinstein / evitar declive / sin filtro) solo dice qué haría cada política del estudio, "
        "no qué debes hacer tú."]
    return {"id": "regimen", "titulo": "10. Modelo confluente filtrado por régimen (Weinstein + Mansfield)",
            "icono": "insights", "abierta": False, "parrafos": par}


def contenido_modelo() -> list[dict]:
    """Explicacion del modelo para no expertos, como lista de secciones.

    Cada seccion: ``{"id", "titulo", "icono", "abierta", "parrafos"}``; ``parrafos`` mezcla texto (markdown corto) con
    bloques ``{"lista": [...]}``, ``{"tabla": {"columnas", "filas"}}``, ``{"ejemplo": "..."}`` y ``{"aviso": "..."}``.
    Pesos y parametros se leen de ``scoring.cargar_pesos()`` y de las constantes de src/ al llamar (no se hardcodean).
    """
    from src.validation import scoring
    p = _parametros()
    pesos = scoring.cargar_pesos()
    prior = scoring.PESOS_PRIOR
    comps = list(scoring.COMPONENTES)
    norm = normalizacion_componentes(p)
    nombre =lambda k: ETIQUETAS_COMPONENTES.get(k, k)  # noqa: E731
    pct0 = lambda f: _es(f * 100, 0)  # noqa: E731

    # ---- ejemplos numericos calculados con el codigo real
    ej = _ejemplo_capital()
    z1, z2, z3 = ej["zonas"]
    tot_acc = sum(z["acciones"] for z in ej["zonas"])
    comp_ej = {"respaldo_13f_form4": 50.0, "stock_act": None, "absorcion": 26.0, "backtest": 60.0, "confluencia": 40.0}
    ind = scoring.calcular_indice_confiabilidad(comp_ej, pesos)
    filas_ej = []
    for k in comps:
        v = comp_ej.get(k)
        if v is None or k not in ind["detalle"]:
            filas_ej.append([nombre(k), "sin dato", "excluido", "-"])
            continue
        w = ind["detalle"][k]["peso_efectivo"]
        filas_ej.append([nombre(k), _es(v, 0), _pct(w), _es(v * w, 1)])
    falta = [k for k in comps if comp_ej.get(k) is None]
    peso_falta = sum(pesos.get(k, 0.0) for k in falta)
    nombres_falta = " y ".join(nombre(k) for k in falta)
    c_3_0, c_4_2, c_1_0 = scoring.s_confluencia(3, 0), scoring.s_confluencia(4, 2), scoring.s_confluencia(1, 0)
    rank_ej = nucleo.puntaje_ranking(80.0, 40.0)

    secciones: list[dict] = []

    # 1 ---------------------------------------------------------------------------------------------------
    secciones.append({"id": "que_es", "titulo": "1. Qué hace el modelo y qué es un nivel de compra", "icono": "lightbulb",
                      "abierta": True, "parrafos": [
        "**En una frase:** el modelo busca, por debajo del precio actual de una acción, las zonas donde en el pasado se "
        "acumuló mucho volumen y se concentraron compras grandes, y te propone dejar ahí órdenes límite de compra "
        "(órdenes que solo se ejecutan si el precio baja hasta el precio que tú fijaste).",
        "**¿Qué es un nivel de compra?** No es un precio mágico: es una *zona*, un rango de precios (por ejemplo, de 95 a "
        "98 USD) donde históricamente el precio fue aceptado y se negoció mucho. Que una zona exista no garantiza que "
        "el precio llegue hasta ella ni que rebote si llega.",
        "**Regla de invarianza:** ningún nivel depende del cierre de un día cualquiera. Cada zona se apoya en "
        "estructuras acumuladas (volumen de varios años, mínimos semanales importantes, costos medios ponderados por "
        "volumen, bloques de órdenes no perforados y valoraciones de la empresa). Por eso un día de subida o de "
        "bajada de 1 % no mueve las zonas de lugar.",
        f"El precio actual solo decide cuáles zonas quedan «por debajo»: se consideran las que están entre "
        f"{_es(p['dist_min'] * 100)} % y {pct0(p['dist_max'])} % por debajo del precio.",
        {"ejemplo": f"Ejemplo: con la acción a 100 USD, solo se consideran zonas ubicadas entre unos "
                    f"{_es(100 * (1 - p['dist_max']), 0)} y {_es(100 * (1 - p['dist_min']))} USD."}]})

    # 2 (La logica detras, en simple) ---------------------------------------------------------------------
    secciones.append(_seccion_logica(p))

    # 3 ---------------------------------------------------------------------------------------------------
    secciones.append({"id": "familias", "titulo": "3. Las familias de niveles y la confluencia", "icono": "layers",
                      "abierta": False, "parrafos": [
        f"El modelo usa {len(TOGGLES)} «familias» de señales. Cada una mira el mismo precio desde un ángulo distinto:",
        {"lista": [
            f"**HVN / Volume Profile** (familia «volumen»): mira en qué precios se negociaron más acciones durante "
            f"los últimos {p['vp_anios']} años. *Analogía:* el pasillo más transitado de un centro comercial; donde hubo "
            f"más gente hubo más acuerdo entre compradores y vendedores. Incluye el POC (el precio con más volumen), "
            f"el VAL y el VAH (los bordes de la zona que concentra el {pct0(p['value_area'])} % del volumen) y los HVN "
            f"(otros picos de volumen).",
            "**Order Blocks (OB):** velas semanales alcistas que dieron origen a un movimiento fuerte y que el precio "
            "todavía no ha perforado hacia abajo («no mitigadas»), por debajo del precio actual. *Analogía:* el "
            "escalón desde el que arrancó una subida; mientras nadie lo rompa, sigue «vigente». Es un concepto de "
            "*Smart Money* (librería de terceros) sin respaldo académico formal.",
            f"**AVWAP** (precio medio anclado): el precio medio ponderado por volumen desde una fecha clave: el mínimo "
            f"de los últimos 2 años y el mínimo de la última corrección de {pct0(p['correccion'])} % o más. "
            f"*Analogía:* el costo promedio de todos los que compraron desde esa fecha; si el precio vuelve a ese "
            f"costo, esos compradores quedan «en tablas».",
            f"**Swing Lows macro:** mínimos semanales que fueron los más bajos de ±{p['swing_semanas']} semanas "
            f"(unos 2,5 meses). *Analogía:* el fondo de una piscina: un punto donde el precio ya rebotó antes.",
            f"**LogReg** (regresión logarítmica): una línea de tendencia de largo plazo calculada sobre el logaritmo del "
            f"precio (así, subir 10 % pesa igual a 100 USD que a 1000 USD) y bandas a "
            f"-{_es(p['bandas_sd'][0])} y -{_es(p['bandas_sd'][1])} desviaciones estándar. *Analogía:* el carril de "
            f"una carretera; el precio suele ir cerca del centro y la banda baja marca cuándo se alejó mucho hacia abajo.",
            f"**DCF / P/E** (valoración): precios por debajo de los cuales la empresa luce barata respecto a sí misma: "
            f"su P/E y su EV/FCF históricos en los percentiles " + ", ".join(f"P{q}" for q in p["percentiles"]) +
            f", y un DCF conservador a {p['horizonte_dcf']} años con descuento de {pct0(p['tasa_dcf'])} % y margen de "
            f"seguridad de " + " y ".join(f"{pct0(m)} %" for m in p["margenes"]) + ". *Analogía:* el precio de "
            f"«oferta» de un negocio según lo que gana, con descuento extra por prudencia. Estas anclas no entran en el "
            f"cálculo de las zonas (no se pueden auditar sin «mirar el futuro»): se dibujan como líneas doradas y "
            f"cuentan como una familia extra donde caen dentro de una zona (±2 %)."]},
        {"ejemplo": f"**N1 a N{p['max_zonas']}:** las anclas cercanas se agrupan en una zona mientras su ancho no pase de "
                    f"{_es(p['ancho_cluster_atr'], 0)} veces el rango semanal típico de la acción (ATR) ni del "
                    f"{pct0(p['ancho_cluster_pct'])} % del precio. Se guardan como "
                    f"máximo {p['max_zonas']} zonas, numeradas por fuerza: N1 es la que tiene más familias coincidentes; "
                    "si empatan, la que tiene más anclas; si vuelven a empatar, la más cercana al precio. N1 es la más "
                    "respaldada, no necesariamente la más cercana."},
        f"**Por qué las zonas son ahora más estrechas.** Antes un nodo de volumen (HVN) o un Order Block entraba en la "
        f"zona con todo su ancho y a veces una sola ancla ocupaba más del 6 % del precio. Ahora cada ancla se acota a su "
        f"parte más relevante (un HVN, a su pico más o menos 0,5 ATR; un Order Block, a 1 ATR desde su techo), el ancho "
        f"máximo de una zona es {_es(p['ancho_cluster_atr'], 0)} ATR y {pct0(p['ancho_cluster_pct'])} % del precio, y "
        f"las anclas que quedan sobre el precio o que tienen menos de la mitad de su rango dentro de la banda de "
        f"búsqueda se descartan. También se calcula un «núcleo» aún más estrecho de cada zona, pero "
        + ("**está activo como rango operativo**: es el tramo más corto de la zona que reúne la mayoría (60 %) del "
           "peso de sus anclas, y cada ancla pesa según el volumen negociado a su precio en los últimos 5 años (Volume "
           "Profile). En una validación con 32 acciones y un periodo fuera de muestra (2022 en adelante) el ancho "
           "mediano bajó de 4,1 % a 1,9 % del precio, a cambio de unos 3 puntos menos de órdenes ejecutadas; los "
           "retornos y la caída máxima no empeoraron." if p["nucleo_operativo"] else
           "**no se usa como rango operativo** (solo queda disponible en los datos)."),
        {"ejemplo": "**Ejemplo REAL con fecha 2026-11-25 (NVDA, solo ilustra el efecto; no es una recomendación):** "
                    "antes, N1 era 104,51 a 114,81 USD y aparecía además una AVWAP por encima del precio; ahora hay un "
                    "único N1 de 107,35 a 114,81 USD. La zona es más corta y no incluye anclas que el precio ya dejó "
                    "atrás."},
        {"aviso": f"**El costo, honestamente:** una zona más estrecha se toca menos. En la auditoría con 32 tickers el "
                  f"fill rate bajó {_c('fill_32_pp')}; en el pool de 6 no cambió ({_c('fill_pool')}). La calidad medida (retornos "
                  f"y MAE) no empeoró de forma distinguible del ruido, pero tampoco hay una mejora demostrada: la "
                  f"ventaja es precisión del rango, no mejor rendimiento."},
        f"**Menos familias coincidiendo.** Como las anclas son más angostas se solapan menos: las órdenes con 3 o más "
        f"familias pasaron de {_c('fam3_antes')} a {_c('fam3_ahora')}. Los valores altos de confluencia son ahora "
        f"**raros**; lo normal es una zona de 1 o 2 familias y a veces solo hay 1 o 2 zonas por activo. Eso cambia la "
        f"escala del score de confluencia, del reparto de capital por familias y del ranking de la Watchlist.",
        "**Confluencia** es cuántas familias *distintas* coinciden en la misma zona. Ejemplo: una zona de 95 a 98 USD "
        "donde coinciden Volume Profile, AVWAP y un Order Block (3 familias) tiene más respaldo estructural que una "
        "zona de 80 a 82 USD donde solo hay un mínimo semanal (1 familia). Ojo: más coincidencias significan más "
        "respaldo estructural, **no** más probabilidad de rebote (ver Limitaciones).",
        f"**Score de confluencia (0 a 100):** 60 % sale del número de familias (1 familia da 0 puntos y 4 familias dan "
        f"los 60) y 40 % de las anclas de valoración dentro de la zona (2 o más dan los 40). Ejemplos: 1 familia sin "
        f"valoración = {_es(c_1_0, 0)}; 3 familias sin valoración = {_es(c_3_0, 0)}; 4 familias con 2 anclas de "
        f"valoración = {_es(c_4_2, 0)}. «Sin valoración» significa que se consultó y ninguna ancla cae en la zona "
        f"(vale 0). Si la valoración no se pudo consultar (por ejemplo, sin red hacia la fuente de datos), esa parte "
        f"se excluye y el score se reescala con las familias; la app lo avisa («valoracion ... no disponible»)."]})

    # 3 ---------------------------------------------------------------------------------------------------
    secciones.append({"id": "grafico", "titulo": "4. Cómo leer el gráfico", "icono": "candlestick_chart",
                      "abierta": False, "parrafos": [
        {"lista": [
            "**Velas:** cada vela es un día. Verde = cerró más arriba de lo que abrió; roja = cerró más abajo. La línea "
            "punteada gris es la media móvil de 200 días (SMA 200D).",
            "**Bandas de colores horizontales:** son las zonas N1 (verde), N2 (celeste), N3 (naranja) y N4 (violeta). "
            "La etiqueta indica el rango en USD, la «dist. a r_sup» (distancia del techo de la zona, r_sup, que es el "
            "precio de tu orden límite, al precio actual) y las familias que coinciden. Si seleccionas una fila de la "
            "tabla, su banda se resalta.",
            "**Triángulos verdes ▲ (Form 4):** compras de directivos o insiders en mercado abierto (código P), en la "
            "fecha de la operación. Es dinero propio que ellos pusieron.",
            "**Rombos violeta ◆ (13F) y bandas verticales tenues:** trimestres en que al menos un gran fondo ACTIVO "
            "aumentó o abrió posición según su 13F (Vanguard y State Street, pasivos de índice, no cuentan). El 13F "
            "solo informa por trimestre: no dice el día ni el precio de la compra, así que "
            "el rombo se coloca sobre el cierre del trimestre. Sirven para comprobar a ojo si los grandes jugadores "
            "compraron cerca de tus zonas.",
            f"**Panel derecho (Volume Profile):** barras horizontales con el volumen negociado en cada precio durante "
            f"{p['vp_anios']} años, sobre el mismo eje de precios. Las barras naranjas son los HVN (70 % o más del "
            f"máximo); las grises, el resto.",
            "**Líneas doradas punteadas:** precios de valoración (P/E, EV/FCF y DCF; etiquetas como PE_P25 o DCF_MoS30). "
            "La línea blanca es el precio actual.",
            "**Al pasar el ratón** sobre el gráfico aparece un cuadro con la fecha, apertura, máximo, mínimo y cierre, y "
            "el valor de la SMA de ese día."]}]})

    # 4 ---------------------------------------------------------------------------------------------------
    secciones.append({"id": "panel", "titulo": "5. Los controles explicados", "icono": "tune",
                      "abierta": False, "parrafos": [
        "**Dónde está cada cosa:** arriba, el buscador y el botón Analizar; a la izquierda, tu lista con la distancia de cada "
        "acción a su próximo nivel; sobre el gráfico, el periodo y el botón **Capas** (familias de niveles, valor justo, "
        "régimen y niveles superados); a la derecha del gráfico, el plan de compra; y en el **engranaje**, el capital, el "
        "backtest, la SEC y el espacio en disco. Atajos: **/** busca, **A** analiza y **1 a 5** cambian de pestaña.",
        f"**Ticker:** el símbolo de la acción (por ejemplo NVDA o BRK-B). El buscador sugiere los de tu watchlist personalizada "
        f"y también puedes escribir otro.",
        f"**Capital USD:** el dinero que quieres repartir **por ticker**. Solo reciben capital las {p['max_tramos']} "
        f"mejores zonas, repartido en proporción a su número de familias, y cada tramo se compra con una orden límite "
        f"en el techo de la zona (r_sup). **En la pestaña Watchlist (y en `--watchlist`) cada ticker recibe el capital "
        f"completo; no se reparte entre tickers:** si se ejecutaran las órdenes de 10 activos harían falta 10 veces ese "
        f"capital. El presupuesto total lo decides tú.",
        {"ejemplo": f"Ejemplo con {_es(ej['capital'], 0)} USD y 3 zonas de 3, 2 y 1 familias (6 en total): la primera "
                    f"recibe 3/6 = {_es(z1['capital_asignado'], 2)} USD, la segunda 2/6 = "
                    f"{_es(z2['capital_asignado'], 2)} USD y la tercera 1/6 = {_es(z3['capital_asignado'], 2)} USD. "
                    "Las acciones salen de dividir cada monto por el techo de su zona:"},
        {"tabla": {"columnas": ["Zona", "Familias", "Capital (USD)", "Techo r_sup (USD)", "Acciones"],
                   "filas": [[f"N{z['nivel']}", str(z["n_familias"]), _es(z["capital_asignado"], 2), _es(z["r_sup"], 2),
                              _es(z["acciones"], 4)] for z in ej["zonas"]] +
                            [["Total", "6", _es(ej["capital"], 2), "-", _es(tot_acc, 4)]]}},
        f"El **precio promedio ponderado** es el capital total dividido entre las acciones totales: "
        f"{_es(ej['capital'], 0)} / {_es(tot_acc, 4)} = {_es(ej['promedio'], 2)} USD. Solo sería el precio real de "
        f"compra si se ejecutaran las tres órdenes; en la práctica a veces se ejecutan solo algunas. Cambiar el "
        f"capital reparte de nuevo al instante, sin recalcular.",
        "**Interruptores de familias:** cada uno enciende o apaga una familia en el gráfico y en la tabla.",
        {"lista": [f"**{t['label']}:** {t['ayuda']}" for t in TOGGLES.values()]},
        "**¿Qué pasa al apagar una familia?** Deja de contarse y de dibujarse. Una zona que solo tenía esa familia "
        "desaparece; una zona con varias pierde una (por ejemplo pasa de 3 a 2), las zonas se reordenan y renumeran "
        "(N1, N2...) y el capital se reparte otra vez. **Los límites de la zona no se recalculan:** siguen siendo los del "
        "grupo completo de anclas. Por eso no hace falta pulsar Analizar.",
        "**Backtest (lento)** y **SEC: Form 4 / 13F:** deciden qué datos se piden al calcular. Sin backtest, Bounce, Fill "
        "y MAE salen n/d y la confiabilidad pierde los componentes Backtest y Absorción (ambos salen del backtest). "
        "Sin SEC no hay marcadores de insiders ni 13F, y la confiabilidad pierde los componentes de respaldo y STOCK "
        "Act. Los componentes que faltan se excluyen y el resto se reescala (ver «cobertura»). Sus cambios solo se "
        "aplican al pulsar Analizar.",
        {"tabla": {"columnas": ["Botón Analizar", "¿Cuándo?"],
                   "filas": [["Necesario", "La primera vez que analizas un ticker; al cambiar los interruptores "
                                           "Backtest o SEC; o para traer datos más recientes."],
                             ["No necesario", "Al cambiar el capital, al encender o apagar familias (DCF / P/E "
                                              "incluido), al seleccionar una fila o al volver a un ticker ya calculado "
                                              "en esta sesión (queda en memoria hasta cerrar la app)."]]}}]})

    # 5 ---------------------------------------------------------------------------------------------------
    secciones.append({"id": "metricas", "titulo": "6. Las métricas de la tabla", "icono": "table_chart",
                      "abierta": False, "parrafos": [
        {"lista": [
            f"**Fill Rate (tasa de ejecución):** de las órdenes límite colocadas, cuántas llegaron a ejecutarse. "
            f"Ejemplo: de 10 órdenes colocadas, 3 se ejecutaron = 30 %. Cada orden vive {p['vida_orden']} ruedas "
            f"(unos 3 meses) y se ejecuta si el mínimo del día toca el techo de la zona.",
            f"**Bounce Rate (tasa de rebote):** de las órdenes *ejecutadas*, cuántas subieron +{pct0(p['bounce_pct'])} % "
            f"sobre tu precio de entrada, dentro de {p['bounce_ventana']} ruedas desde la ejecución, *antes* de caer "
            f"{pct0(p['bounce_inval'])} % por debajo del piso de la zona (r_inf). Ejemplo: entras a 100 con piso de la "
            f"zona en 96; la meta es 105 y la invalidación es {_es(96 * (1 - p['bounce_inval']), 2)} "
            f"(96 menos {pct0(p['bounce_inval'])} %). Si en {p['bounce_ventana']} ruedas toca 105 antes que "
            f"{_es(96 * (1 - p['bounce_inval']), 2)}, cuenta como rebote. Si el mismo día toca ambos niveles, cuenta "
            f"como fallo.",
            "**MAE (máxima excursión adversa):** cuánto cayó el precio en tu contra después de comprar. Ejemplo: compré a "
            "100 y el mínimo posterior fue 90 = MAE de -10 %. La tabla muestra la *mediana* a 60 ruedas: la mitad de "
            "las compras simuladas cayó más que esa cifra.",
            "**Retornos a 60 / 120 / 252 ruedas:** cuánto ganó o perdió la compra pasado ese tiempo (60 ruedas = unos 3 "
            "meses; 252 = 1 año bursátil). Ejemplo: compro a 100 y 60 ruedas después el cierre es 106 = +6 %. Esta "
            "tabla no tiene columnas de retorno: el retorno mediano a 60 ruedas pesa dentro de la Confiabilidad y "
            "los tres horizontes se comentan en la auditoría (docs/METODOLOGIA.md).",
            "**Dist. a r_sup (%):** distancia del techo de la zona (r_sup, el precio de tu orden límite GTC) al precio "
            "actual. Ejemplo: precio 100 y techo 95 = -5 % (la zona está 5 % por debajo). Es la misma referencia en la "
            "tabla, el gráfico, la consola y el export.",
            "**Capital, Acciones y Precio entrada:** el capital asignado a la zona, cuántas acciones compra (capital / "
            "techo) y el precio de la orden límite (el techo de la zona).",
            "**Precio prom. pond.** (tarjeta superior): capital total / acciones totales, como en el ejemplo de la "
            "sección 5."]},
        {"aviso": f"Bounce, Fill rate y MAE 60d son del *rango primario* (N1) del ticker, no de cada fila, y salen de un "
                  f"backtest de {p['anios_bt_app']} años: se repiten igual en todas las filas y **no son comparables con "
                  f"el pool de la auditoría** (docs/METODOLOGIA.md: {len(p['tickers_bt'])} acciones, {p['anios_bt_ref']} años). Si el "
                  f"backtest tiene menos de {p['min_fills']} ejecuciones simuladas, la app avisa «muestra pequeña: N "
                  f"fills» y esas cifras son ruido."}]})

    # 6 ---------------------------------------------------------------------------------------------------
    tabla_pesos = {"columnas": ["Componente", "Peso a priori", "Peso calibrado (el que se usa)", "Cómo se normaliza a 0-100"],
                   "filas": [[nombre(k), _pct(prior[k]) if k in prior else "n/d",
                              _pct(pesos[k]) if k in pesos else "n/d", norm.get(k, "")]
                             for k in comps]}
    par_conf: list[Any] = [
        "**¿Qué es?** Un número de 0 a 100 que resume cuánto respaldo tiene la zona principal (flujos institucionales, "
        "comportamiento histórico y coincidencias). Es un *resumen estandarizado*, **no** una probabilidad de ganar.",
        "Es un promedio ponderado de cinco componentes. Estos son sus pesos reales (leídos ahora de "
        "`src/validation/pesos_calibrados.json`):",
        {"tabla": tabla_pesos},
        f"Los pesos parten de valores a priori y se mezclan {pct0(1 - scoring.MEZCLA_EMPIRICA)}/{pct0(scoring.MEZCLA_EMPIRICA)} "
        f"con una versión ajustada según la evidencia del backtest. Como esa evidencia no resultó favorable (ver "
        f"Limitaciones), los calibrados quedan cerca de los a priori.",
        f"**Cobertura:** es la parte del peso total que tiene datos. Si un componente no tiene dato (por ejemplo, sin "
        f"red hacia SEC o sin backtest) se **excluye** y los pesos de los demás se reescalan para volver a sumar "
        f"100 %. Cobertura = suma de pesos disponibles / suma de todos los pesos. Se muestra debajo de la tarjeta "
        f"«Confiabilidad inst.», junto con los componentes que quedaron excluidos («sin dato: ...»).",
        "**Un dato no disponible no es un cero ni un valor neutro.** Si una consulta falla (Form 4 sin respuesta, "
        "gestores 13F que no contestaron, STOCK Act sin conexión, valoración sin consultar), ese dato se excluye (el "
        "resto se reescala) y la cobertura baja; en cambio un dato obtenido que vale cero (0 USD de compras de "
        "insiders, 0 gestores activos con posición, ninguna ancla de valoración en la zona) sí es dato y puntúa cero. "
        "Si no respondió ningún gestor activo (aunque sí respondan los pasivos), el 13F cuenta como no disponible. "
        "Los gestores que no respondieron se listan en Avisos («13f: no respondieron: ...»).",
        f"**13F: solo cuentan los gestores activos.** El screener consulta {len(p['gestores']['activos']) + len(p['gestores']['pasivos'])} "
        f"gestores (leídos de `src/data/sec_edgar.py`). Activos, que cuentan para la acumulación: "
        f"{_lista_nombres(p['gestores']['activos'])}. Pasivos de índice, que se consultan y se muestran pero no cuentan: "
        f"{_lista_nombres(p['gestores']['pasivos'])}. Es una muestra muy pequeña de fondos, no el universo 13F.",
        {"ejemplo": f"Ejemplo con valores inventados: sin datos de {nombres_falta} (peso {_pct(peso_falta)}), la "
                    f"cobertura es {_pct(ind['cobertura'])}. Cada componente con dato entra con su peso efectivo "
                    f"(su peso dividido entre la suma de los pesos disponibles) y el índice es la suma de los "
                    f"aportes: **{_es(ind['indice'], 1)}**."},
        {"tabla": {"columnas": ["Componente", "Valor (0-100)", "Peso efectivo", "Aporte"], "filas": filas_ej}},
        f"**Score de ranking (pestaña Watchlist):** es el promedio simple de la confluencia (0-100) y la confiabilidad "
        f"(0-100); si falta una de las dos, se usa la que haya. Ejemplo: confluencia 80 y confiabilidad 40 dan un "
        f"score de {_es(rank_ej, 0)}. Sirve para ordenar la lista, no para predecir. Dos scores con cobertura distinta "
        f"(por ejemplo, uno con backtest y otro sin él) no son comparables.",
        "**Score de confluencia:** se explica en la sección 3 y es una de las dos mitades del score de ranking."]
    secciones.append({"id": "confiabilidad", "titulo": "7. La Confiabilidad (índice de 0 a 100)", "icono": "verified",
                      "abierta": False, "parrafos": par_conf})

    # 7 ---------------------------------------------------------------------------------------------------
    evid = _tabla_evidencia()
    w_rank = nucleo.peso_confluencia_ranking(pesos)
    ev_confl = next((f[1] for f in (evid or {}).get("filas", []) if f[0] == nombre("confluencia")), "")
    lim: list[Any] = [
        {"aviso": AVISO_LEGAL},
        {"lista": [
            f"**La Confiabilidad NO es una probabilidad ni ha mostrado poder predictivo sólido.** En la calibración "
            f"propia ({_c('n_calibracion')} órdenes ejecutadas) la correlación de Spearman entre el score y el retorno "
            f"a 60 ruedas fue {_c('spearman_ret60')} (débil y con t inflado por el solapamiento de órdenes), pero "
            f"con el bounce fue {_c('spearman_bounce')}: el bounce y la MAE a 60 ruedas empeoran al subir el score. "
            f"El tercio de score más alto tuvo un bounce de {_c('tercil_alto_bounce')} y el más bajo de "
            f"{_c('tercil_bajo_bounce')}; el retorno medio a 60 ruedas fue {_c('tercil_alto_ret60')} contra "
            f"{_c('tercil_bajo_ret60')}. El score no discrimina resultados en conjunto y su relación con el retorno "
            f"es débil y no robusta; los pesos calibrados no deben leerse como evidencia de poder predictivo.",
            f"**Límite abierto de la absorción (posible look-ahead):** el peso de la absorción "
            f"({_pct(pesos.get('absorcion', 0.0))}) sale de una calibración en la que la señal se mide en las 5 velas "
            f"posteriores al llenado, es decir *después* de entrar; no es una señal disponible al colocar la orden y "
            f"podría contener look-ahead. Comprobación del auditor midiendo desde el cierre de la 6.ª rueda: retorno "
            f"medio con absorción {_c('abs_ret_con')} contra {_c('abs_ret_sin')} sin ella (t≈1,9, p≈{_c('abs_p')}): "
            f"sugerente, no concluyente. La fórmula no se cambió.",
            f"**Confluencia rara:** solo {_c('fam3_ahora')} de las órdenes tienen 3 o más familias (antes "
            f"{_c('fam3_antes')}), así que el score de confluencia rara vez es alto y el reparto por familias y el "
            f"ranking cambiaron de escala.",
            f"**Retornos:** comprar en el rango mejora la *media* frente a comprar sin criterio (+{_c('media_pp60')[1:]} "
            f"puntos a 60 ruedas y +{_c('media_pp252')[1:]} a 252), pero la **mediana a 252 ruedas es casi idéntica a la "
            f"línea base** ({_c('mediana252_fill')} contra {_c('mediana252_base')}) y la **MAE es sistemáticamente "
            f"peor**: mediana a 60 ruedas {_c('mae60_mediana')} contra {_c('mae60_base')} de la base, y a 252 ruedas "
            f"{_c('mae252_mediana')} contra {_c('mae252_base')}. Es decir, se compra tras una caída y el precio sigue "
            f"cediendo antes de rebotar. OXY mostró mediana negativa a 60, 120 y 252 ruedas. La ventaja se concentra en "
            f"las medias y en META, GOOGL, AAPL y MSFT (tendencia alcista del período); no hay evidencia estadística "
            f"independiente de alfa por sí sola.",
            f"**Grandes fondos (13F):** los rangos calculados solo con datos previos **no coinciden mejor que el azar** "
            f"con las zonas donde compraron los fondos: solape rodante {_c('solape_rodante')} contra "
            f"{_c('solape_control')} de un rango aleatorio ({_c('n_trimestres_13f')} trimestres con compra neta) y "
            f"solape estricto {_c('solape_estricto')}. Los fondos compraron cerca del mercado y en tendencia; el "
            f"algoritmo propone zonas estructurales profundas. Además, el 13F no trae fecha de ejecución, llega con "
            f"hasta 45 días de retraso y no incluye posiciones cortas ni fuera de EE. UU.",
            f"**Las métricas de auditoría de esta app son del rango primario (N1) del ticker y se repiten en todas las "
            f"filas** (no son por zona). Además salen de un backtest de {p['anios_bt_app']} años de un solo ticker: "
            f"como máximo unas 60 órdenes mensuales que se solapan entre sí, una muestra pequeña y ruidosa, **no "
            f"comparable con el pool de la auditoría**. Con menos de {p['min_fills']} ejecuciones simuladas la app "
            f"avisa «muestra pequeña: N fills».",
            f"**El ranking de la Watchlist es una ayuda de organización, no una señal.** Su score está dominado por la "
            f"confluencia: pesa ≈{_es(w_rank * 100, 1)} % del score con cobertura completa (50 % directo más la parte que la "
            f"confluencia tiene dentro de la confiabilidad, {_pct(pesos.get('confluencia', 0.0))}; más si faltan otros "
            f"componentes). Y la evidencia propia no respalda que más familias coincidiendo mejoren el retorno"
            + (f" ({ev_confl})" if ev_confl else "") + ". Úsalo solo para decidir qué ticker revisar primero.",
            f"**Sesgo de la muestra:** la auditoría de referencia usó {len(p['tickers_bt'])} acciones de gran "
            f"capitalización ({', '.join(p['tickers_bt'])}) durante {p['anios_bt_ref']} años mayormente alcistas "
            f"({_c('n_ordenes')} órdenes válidas, {_c('n_fills')} ejecutadas): hay sesgo de supervivencia (se eligieron "
            f"ganadoras). Las órdenes mensuales de {p['vida_orden']} ruedas se solapan, así que no son observaciones "
            f"independientes y los estadísticos t están inflados.",
            "**Lo que no se midió:** los pisos de valoración (P/E, EV/FCF, DCF) y el AVWAP anclado al 10-K no se "
            "auditaron porque no son *point-in-time* (usan datos que no existían en cada fecha): su aporte empírico "
            "es desconocido. Form 4 y STOCK Act tampoco se probaron empíricamente por falta de series históricas.",
            f"**Parámetros fijados a priori:** el umbral de bounce (+{pct0(p['bounce_pct'])} % en {p['bounce_ventana']} "
            f"ruedas, invalidación en -{pct0(p['bounce_inval'])} %), la ventana de absorción ({p['velas_abs']} velas: la del toque y las {p['ventana_abs']} siguientes) y "
            f"las ponderaciones de normalización no fueron optimizados.",
            "**No modelado:** costos de transacción, impuestos y liquidez. Los precios están ajustados por dividendos y "
            "splits, y el ajuste por dividendos usa información posterior (distorsión pequeña). Sin red, SEC EDGAR y "
            "STOCK Act no están disponibles.",
            f"**Cifras de referencia** (pool de la auditoría): fill rate {_c('fill_pool')}, absorción "
            f"{_c('absorcion_pool')} y bounce {_c('bounce_pool')}; son promedios de seis acciones y no se pueden "
            f"extrapolar a un ticker concreto."]}]
    if evid:
        lim.append("**Lo que midió cada componente en la calibración** (es la evidencia detrás de los pesos de la "
                   "sección 7):")
        lim.append({"tabla": evid})
    lim.append(f"Fuente: `docs/METODOLOGIA.md` (cifras con datos al {FECHA_AUDITORIA}). Para reproducirlas: "
               f"`python -m src.validation.backtest_ranges`, `python -m src.validation.case_studies` y "
               f"`python -m src.validation.scoring`.")
    secciones.append({"id": "limitaciones", "titulo": "8. Limitaciones honestas", "icono": "report_problem",
                      "abierta": True, "parrafos": lim})
    secciones.append({"id": "watchlist", "titulo": "9. Tu watchlist: qué es y qué calcula el escaneo", "icono": "star",
                      "abierta": False, "parrafos": [
        "**Qué es:** la lista de acciones que sigues. Se arma con el botón de estrella de la pestaña Análisis o "
        "escribiendo tickers en la pestaña Watchlist (también puedes cargar la lista de ejemplo y quitar lo que no te "
        "interese).",
        "**Qué calcula el escaneo:** el botón Escanear corre el análisis completo SOLO de los tickers de tu lista "
        "(los marcados) y los ordena por Score de ranking. No calcula ningún otro activo. El backtest es opcional "
        "porque lo hace mucho más lento (y en la nube viene desactivado).",
        "**Capital:** el capital de los ajustes (engranaje) es POR TICKER; no se reparte entre los activos de la lista.",
        "**Dónde se guarda:** en un archivo de tu equipo (carpeta de datos de la aplicación), no en el repositorio. En "
        "un servidor en la nube (por ejemplo Render, plan gratuito) el disco es efímero: la lista personalizada no "
        "persiste entre reinicios."]})
    secciones.append(seccion_regimen())
    secciones.append(_seccion_valor_justo())
    return secciones


def _quitar_md(texto: str) -> str:
    return re.sub(r"[*`]", "", texto)


def texto_seccion(seccion: dict) -> str:
    """Texto plano de una seccion (titulo + todos los bloques), sin marcas markdown; util para tests y busquedas."""
    partes = [seccion["titulo"]]
    for b in seccion["parrafos"]:
        if isinstance(b, str):
            partes.append(b)
        elif "lista" in b:
            partes.extend(b["lista"])
        elif "tabla" in b:
            partes.append(" | ".join(b["tabla"]["columnas"]))
            partes.extend(" | ".join(f) for f in b["tabla"]["filas"])
        else:
            partes.append(next(iter(b.values())))
    return _quitar_md("\n".join(partes))


def texto_modelo(secciones: list[dict] | None = None) -> str:
    return "\n".join(texto_seccion(s) for s in (secciones if secciones is not None else contenido_modelo()))


def _esc_md(texto: str) -> str:
    """Escapa '_' entre letras/digitos (markdown2 lo toma por enfasis: r_sup -> r<em>sup) salvo dentro de `codigo`."""
    partes = texto.split("`")
    return "`".join(p if i % 2 else re.sub(r"(?<=\w)_(?=\w)", r"\\_", p) for i, p in enumerate(partes))


def _md_tabla(tabla: dict) -> str:
    esc = lambda s: _esc_md(str(s).replace("|", "\\|").replace("\n", " "))  # noqa: E731
    cab = "| " + " | ".join(esc(c) for c in tabla["columnas"]) + " |"
    sep = "|" + "|".join(" --- " for _ in tabla["columnas"]) + "|"
    return "\n".join([cab, sep, *("| " + " | ".join(esc(c) for c in f) + " |" for f in tabla["filas"])])


def renderizar_modelo(secciones: list[dict]) -> None:
    """Capa minima de dibujo de ``contenido_modelo()``: aviso fijo arriba y una expansion por seccion."""
    from nicegui import ui
    with ui.column().classes("w-full gap-3").style("max-width: 1000px"):
        with ui.card().classes("aviso-card w-full"):
            with ui.row().classes("items-center no-wrap gap-3"):
                ui.icon("warning_amber", size="md").classes("txt-aviso")
                ui.markdown(AVISO_LEGAL + " Esta pestaña solo explica el modelo; no calcula nada.")
        for sec in secciones:
            with ui.expansion(sec["titulo"], icon=sec.get("icono"), value=bool(sec.get("abierta"))) \
                    .classes("modelo-sec w-full").props(f"data-seccion={sec['id']}"):
                with ui.column().classes("w-full gap-2 q-pa-sm"):
                    for b in sec["parrafos"]:
                        if isinstance(b, str):
                            ui.markdown(_esc_md(b))
                        elif "lista" in b:
                            ui.markdown("\n".join(f"- {_esc_md(i)}" for i in b["lista"]))
                        elif "tabla" in b:
                            ui.markdown(_md_tabla(b["tabla"]))
                        elif "ejemplo" in b:
                            with ui.element("div").classes("ejemplo-box w-full"):
                                ui.markdown(_esc_md(b["ejemplo"]))
                        elif "aviso" in b:
                            with ui.element("div").classes("aviso-box w-full"):
                                ui.markdown(_esc_md(b["aviso"]))


# --- Capa de widgets (NiceGUI) -----------------------------------------------------------------------------
# ticker -> ultimo resultado de analizar_ticker (compartido entre pestanas); LRU de 3 en la nube (memoria)
CACHE: CacheLRU = CacheLRU(MAX_CACHE_NUBE if userdata.en_nube() else None)
CACHE_SERIES: CacheLRU = CacheLRU(MAX_SERIES_NUBE if userdata.en_nube() else MAX_SERIES_LOCAL)  # serie historica por huella
ESCANEO_NUBE = {"activo": False}  # un solo escaneo a la vez en la nube (compartido entre clientes)

_PLANTILLA_NUM = ("<q-td :props=\"props\">{{ props.value == null ? 'n/d' : %s }}</q-td>")


def _slot(expr: str) -> str:
    return _PLANTILLA_NUM % expr


TEXTO_WATCHLIST_INTRO = (
    "Tu watchlist es la lista de acciones que sigues. Añade las que te interesan (aquí o con la estrella en Análisis).",
    "El botón Escanear calcula SOLO las de tu lista (las marcadas) y las ordena por puntaje; no toca ninguna otra.",
    "Cada ticker recibe el capital completo de los ajustes. La lista se guarda en tu equipo (en la nube no persiste).",
)


def _cabecera_con_ayuda(texto: str) -> str:
    """Plantilla de cabecera de columna con tooltip (mantiene el orden por clic de Quasar)."""
    return f"<q-th :props=\"props\">{{{{ props.col.label }}}}<q-tooltip>{texto}</q-tooltip></q-th>"


# Celda de cobertura del ranking: porcentaje y, si hay componentes excluidos, un tooltip "Sin dato: ...".
_PLANTILLA_COBERTURA = ("<q-td :props=\"props\">{{ props.value == null ? 'n/d' : props.value.toFixed(0) + '%' }}"
                        "<q-tooltip v-if=\"props.row.sin_dato\">Sin dato: {{ props.row.sin_dato }}</q-tooltip></q-td>")


COLUMNAS_AVANZADAS_WL = ("confluencia", "confiabilidad", "cobertura", "rs")
COBERTURA_PROVISIONAL = 0.5     # con menos peso con dato que esto, la solidez se marca como provisional
PESTANAS = ("analisis", "valor_justo", "watchlist", "historial", "modelo")   # mismo orden que las teclas 1 a 5
RANGOS_GRAFICO = {126: "6 m", 252: "1 a", 756: "3 a", 1260: "5 a", 0: "Todo"}   # barras diarias visibles
RANGO_DEFECTO = 756      # 3 anios: los niveles se leen sin zoom (el JS usa el mismo valor inicial)


def _pct_corto(v: float | None) -> str:
    return "n/d" if v is None else f"{v:+.1f} %".replace(".", ",").replace("-", "−")


class Vista:
    """Estado y widgets de una pagina; los calculos pesados no bloquean el bucle de eventos."""

    def __init__(self) -> None:
        from nicegui import ui
        self.ui = ui
        self.items = userdata.leer()  # watchlist personalizada [{ticker, nota}]; el CSV del repo es solo un ejemplo
        self.watchlist = userdata.tickers(self.items)
        self.sel_wl: dict[str, bool] = {}  # casillas de la pestana Watchlist (solo se escanean las marcadas)
        # El select arranca mostrando el primer ticker de la watchlist: el estado interno debe coincidir con lo que
        # se ve (si no, la pagina muestra "NVDA" pero analiza/refresca "nada" hasta el primer cambio manual).
        self.ticker: str | None = validar_ticker(self.watchlist[0]) if self.watchlist else None
        self.nivel_sel: int | None = None
        self.activos: dict[str, bool] = {k: True for k in TOGGLES}
        self.ocupado = False
        self.detener = False
        # Valor justo: TODO el estado vive aqui (la entrada liviana res["entradas_valoracion"] se cachea; sin red)
        self.vj_params = fv.ParametrosValoracion()
        self.vj_activos: dict[str, bool] = {i: True for i in fv.IDS_MODELOS}
        # Casillas por defecto del perfil sectorial del ticker actual (las que puso el motor). Si ``vj_activos`` coincide
        # con ellas se sigue el perfil (``modelos_activos=None``); si el usuario cambia algo, prevalece su eleccion
        # mientras siga en ese ticker. Al cambiar de ticker (o «Restaurar perfil») se reaplican los del nuevo perfil.
        self._vj_activos_perfil: dict[str, bool] | None = None
        self._vj_reaplicar_perfil = True
        # Modo InvestingPro (por ticker; por defecto VJ_METODO_DEFECTO). Casillas IP: None = las de InvestingPro.
        self.vj_metodo_por_ticker: dict[str, str] = {}
        self.vj_metodo_efectivo = "propio"          # el que se pinta (IP cae al propio si falla o mientras calcula)
        self.vj_ip_activos: dict[str, bool] | None = None
        self.vj_ip_defecto: dict[str, bool] | None = None
        self.vj_ip_error: str | None = None
        self._vj_ip_cache: CacheLRU = CacheLRU(24)
        self._vj_ip_pend: tuple | None = None
        self._vj_ip_ultimo: tuple[tuple, dict] | None = None   # ((ticker, gen), esc) ultimo IP valido del ticker
        self._vj_ip_ids: tuple = ()
        self.vj_ip_rows: dict[str, dict] = {}
        self._vj_serie_ticker: tuple | None = None   # (ticker, metodo) de la serie pintada
        self.vj_ticker: str | None = None           # ticker y dict de entradas (por identidad) ya cargados
        self.vj_dict: dict | None = None
        self.vj_gen = 0                             # sube cada vez que cambian las entradas (parte de la huella de la serie)
        self.vj_entradas: fv.EntradasValoracion | None = None
        self.vj_esc: dict | None = None             # ultimo ``fv.calcular_escenarios`` (Medio, Pesimista, modelos, supuestos)
        self.vj_agg: dict | None = None             # = vj_esc["medio"]: unica fuente de KPIs, casillas, barras y linea de Analisis
        self.vj_serie: dict | None = None           # ultima serie historica pintada (``fv.serie_valor_justo_historica``)
        self._vj_seq_serie = 0                      # version de la peticion de la serie (descarta respuestas atrasadas)
        self._vj_expl_firma: tuple | None = None    # firma de lo que muestra el acordeon de explicacion de modelos
        self.n_resize_vj = 0                        # cuantas veces se pidio ``resize()`` a los graficos ECharts (pruebas)
        self.vj_wacc_tocado = False
        self._vj_silencio = False                   # True mientras el codigo (no el usuario) mueve controles
        self._vj_seq = 0                            # numero de version del debounce de los sliders
        self.vj_rows: dict[str, dict] = {}
        # Grafico de Analisis (Lightweight Charts): ultimo payload preparado (testeable sin navegador)
        self.anios_velas: int | None = None         # None = 10 anios en local, 3 en la nube (unico parametro de historial)
        self.grafico_datos: dict | None = None      # velas, SMA, Volume Profile y marcadores (pesado; solo si cambian)
        self.grafico_overlays: dict | None = None   # zonas, anclas, precio, valor justo medio y titulo (ligero)
        self._grafico_huella: tuple | None = None   # clave de grafico_datos ya enviada al navegador
        self._grafico_pendiente = False             # cambio hecho con Analisis oculta: se envia al volver a la pestana
        self.ultimo_js_grafico: str = ""            # ultima sentencia JS enviada (diagnostico y pruebas)
        # Resultados persistidos / historial (src/reporting/historial.py)
        self._hist_intentado: set[str] = set()      # tickers ya buscados en disco en esta pagina
        self._hist_auto: set[tuple] = set()         # (ticker, calculado_en) ya recalculados automaticamente
        self._hist_firma: tuple | None = None       # lista de historial pintada (evita repintar si no cambia)
        self.hist_lista: list[dict] = []
        self._hist_pintado: tuple | None = None     # fichas ya pintadas en la pestana Historial (se pinta al abrirla)
        self._lat_firma: tuple | None = None        # lista lateral ya pintada
        self.orden_cercania = False                 # lista lateral: orden propio o por cercania al nivel
        self.calculando: str | None = None          # ticker del analisis en curso
        self.intento_auto: set[str] = set()         # tickers sin calculo ya analizados al elegirlos (una vez por pagina)

    # ---- construccion
    def _ayuda(self, clave: str) -> None:
        """Icono de ayuda (info) con tooltip corto legible en oscuro."""
        ic = self.ui.icon("info", size="xs").classes("ayuda-icono").props(f"data-ayuda={clave} tabindex=0")
        ic.tooltip(AYUDAS[clave])

    def _interruptor(self, texto: str, clave: str, valor: bool, on_change=None, props: str = "", sangria: bool = False):
        """Interruptor con su ayuda al lado (menus Capas y Ajustes)."""
        with self.ui.row().classes("w-full items-center no-wrap justify-between gap-3") \
                .style("padding-left: 16px" if sangria else ""):
            sw = self.ui.switch(texto, value=valor, on_change=on_change).props("dense " + props)
            self._ayuda(clave)
        return sw

    def construir(self) -> None:
        ui = self.ui
        ui.dark_mode(True)
        ui.colors(**COLORES_QUASAR)
        ui.add_head_html(HEAD_TEMA)
        ui.add_head_html("".join(f'<script src="{u}"></script>' for u in SCRIPTS_GRAFICO))  # LW local: sin CDN
        ui.add_css(css_tema())
        # ---- Cabecera fija: buscar -> analizar -> moverse. Lo que se ajusta de vez en cuando vive en el engranaje.
        with ui.header().classes("cabecera items-center"):
            ui.button(icon="menu", color=None, on_click=lambda: self.cajon.toggle()) \
                .classes("btn-claro").props("flat dense round aria-label=\"Mostrar u ocultar tu lista\"")
            ui.label("Niveles").classes("marca")
            self.sel_ticker = ui.select(      # copia: "add-unique" anade a la lista de opciones, no a la del usuario
                list(self.watchlist), value=self.ticker, with_input=True, new_value_mode="add-unique",
                on_change=lambda e: self._ticker_cambiado(e.value)) \
                .props("dense outlined options-dense data-ayuda=ticker aria-label=\"Buscar ticker\"").style("width: 150px")
            with self.sel_ticker:
                ui.tooltip(AYUDAS["ticker"]).props("delay=1500")
            self.sel_ticker.on("focus", self._precalentar)
            self.btn = ui.button("Analizar", icon="bolt", on_click=self.recalcular) \
                .props("unelevated color=primary data-ayuda=recalcular")
            self.btn.tooltip(AYUDAS["recalcular"])
            with ui.tabs().props("dense inline-label no-caps").classes("q-mx-auto") as self.tabs:
                t_an = ui.tab("analisis", label="Análisis")
                t_vj = ui.tab("valor_justo", label="Valor Justo")
                t_wl = ui.tab("watchlist", label="Watchlist")
                t_hi = ui.tab("historial", label="Historial")
                t_md = ui.tab("modelo", label="Modelo")
            with ui.button(icon="settings", color=None).classes("btn-claro").props("flat dense round aria-label=Ajustes data-accion=ajustes"):
                with ui.menu().props("no-parent-event=false"), ui.element("div").classes("menu-panel"):
                    ui.label("Ajustes").classes("text-subtitle2")
                    with ui.row().classes("w-full items-center no-wrap gap-2"):
                        self.capital = ui.number("Capital por acción (USD)", value=1000, min=0, format="%.2f", prefix="$",
                                                 validation={"Debe ser > 0": validar_capital},
                                                 on_change=lambda e: self.refrescar()).props("dense outlined").classes("grow")
                        self._ayuda("capital")
                    ui.label("Qué incluye «Analizar»").classes("lat-titulo q-mt-sm")
                    self.sw_bt = self._interruptor("Backtest", "backtest", True)
                    self.sw_sec = self._interruptor("SEC: Form 4 / 13F", "sec", True)
                    ui.separator()
                    self.btn_espacio = ui.button("Liberar espacio", icon="cleaning_services", on_click=self.abrir_espacio) \
                        .props("flat dense align=left data-accion=liberar-espacio").classes("w-full")
                    self.btn_espacio.tooltip("Cuánto ocupan los cálculos guardados, el historial y las cachés; permite purgar.")
            self.barra = ui.linear_progress(show_value=False, size="3px").props("indeterminate color=amber") \
                .classes("barra-carga")
            self.barra.visible = False
        # ---- Lista lateral: tus acciones, con la distancia de cada una a su proximo nivel (ultimo calculo guardado)
        with ui.left_drawer(fixed=True, bordered=True).props("width=232").classes("gap-1 q-pa-sm") as self.cajon:
            with ui.row().classes("w-full items-center no-wrap justify-between q-px-xs"):
                ui.label("Tu lista").classes("lat-titulo")
                self.btn_orden = ui.button(icon="sort", color=None, on_click=self._alternar_orden) \
                    .classes("btn-claro").props("flat dense round size=sm aria-label=\"Ordenar por cercanía al nivel\"")
                self.btn_orden.tooltip("Ordenar por cercanía al próximo nivel de compra")
            self.lat = ui.column().classes("w-full gap-0").props("data-lista=lateral")
        with ui.dialog() as self.dlg_espacio, ui.card().classes("p-3 gap-2").style("min-width: 420px") \
                .props("data-dialogo=espacio"):
            ui.label("Espacio en disco").classes("text-subtitle1")
            self.esp_tabla = ui.column().classes("w-full gap-0").props("data-espacio=tabla")
            self.esp_nota = ui.label("").classes("text-caption txt-muted").style("white-space: normal")
            with ui.row().classes("gap-2"):
                ui.button("Borrar cálculos guardados", icon="delete", on_click=lambda: self.liberar_espacio("pesados")) \
                    .props("outline data-espacio=pesados").tooltip("Borra precios y resultados detallados; conserva las "
                                                                    "fichas PNG y los resúmenes del historial.")
                ui.button("Vaciar caché de datos", icon="delete_sweep", on_click=lambda: self.liberar_espacio("cache")) \
                    .props("outline data-espacio=cache").tooltip("SQLite de XBRL, pares, consenso y backtest; se "
                                                                  "regenera en el próximo cálculo.")
                ui.button("Borrar historial completo", icon="delete_forever",
                          on_click=lambda: self.liberar_espacio("todo")) \
                    .props("outline color=negative data-espacio=todo").tooltip("Incluye fichas PNG y resúmenes.")
            ui.button("Cerrar", on_click=self.dlg_espacio.close).props("flat")
        self.tabs.on_value_change(lambda e: self._tab_cambiada(e.value))   # ECharts oculto mide 0 px: resize al mostrarlo
        with ui.tab_panels(self.tabs, value=t_an, animated=False).classes("w-full bg-transparent"):
            with ui.tab_panel(t_an):
                self._panel_analisis()
            with ui.tab_panel(t_vj).classes("vj-tarjeta"):   # contenedor de las container queries (responsivo)
                self._panel_valor_justo()
            with ui.tab_panel(t_wl):
                self._panel_watchlist()
            with ui.tab_panel(t_hi):
                self._panel_historial()
            with ui.tab_panel(t_md):
                self.cont_modelo = ui.column().classes("w-full gap-2").props("data-seccion=modelo")   # se llena al abrirla
        ui.keyboard(on_key=self._tecla)     # no actua mientras se escribe en un campo
        self.refrescar()

    async def _precalentar(self) -> None:
        """El usuario va a escribir una accion: arranca ya el proceso de calculo (importaciones, ~2-3 s)."""
        if not self.ocupado and not userdata.en_nube() and CALCULO.en_uso == 0:
            try:
                await CALCULO.ejecutar(nucleo.precalentar)
            except (RuntimeError, BrokenProcessPool, PicklingError, OSError, asyncio.CancelledError):
                pass     # es solo un adelanto: el analisis lo arrancara si hace falta

    def _tecla(self, e) -> None:
        """Atajos: / busca, A analiza y 1 a 5 cambian de pestana."""
        if not e.action.keydown or e.action.repeat or e.modifiers.ctrl or e.modifiers.alt or e.modifiers.meta:
            return
        k = str(e.key.name if hasattr(e.key, "name") else e.key)
        if k == "/":
            self.sel_ticker.run_method("focus")
        elif k in "12345" and len(k) == 1:
            self.tabs.set_value(PESTANAS[int(k) - 1])
        elif k.lower() == "a":
            return self.recalcular()

    def _panel_analisis(self) -> None:
        ui = self.ui
        self._ctx_tareas = ui.element("div").style("display: none")   # contexto de UI de tareas en segundo plano
        # Sin calculo del ticker: una sola accion posible, bien visible
        with ui.element("div").classes("vacio").props("data-estado=vacio") as self.caja_vacia:
            self.vacio_carga = ui.spinner(size="lg")
            self.vacio_titulo = ui.label("").classes("text-h6")
            self.vacio_txt = ui.label("").classes("txt-muted").style("max-width: 460px")
            self.btn_vacio = ui.button("Analizar", icon="bolt", on_click=self.recalcular).props("unelevated color=primary")
        with ui.element("div").classes("an-caja column gap-2").props("data-estado=resultado") as self.caja_res:
            with ui.row().classes("w-full items-center gap-3 no-wrap"):
                self.lbl_ticker = ui.label("").classes("titulo-tk")
                self.tarj = {"precio": ui.label("n/d").classes("titulo-px num")}
                self.btn_wl = ui.button("Guardar en tu lista", icon="star_border", on_click=self.alternar_watchlist) \
                    .props("flat dense size=sm color=amber data-accion=watchlist-toggle")
                self.btn_wl.tooltip("Guarda o quita esta acción de tu lista (a la izquierda y en Watchlist); en la nube no persiste.")
                ui.space()
                self.lbl_estado = ui.label("").classes("text-caption txt-aviso").props("data-estado=progreso")
                # Resultado guardado: fecha y hora del calculo mostrado y boton para rehacerlo (historial.py)
                self.lbl_calculado = ui.label("").classes("text-caption txt-muted ellipsis").style("min-width: 0") \
                    .props("data-hist=calculado")
                self.btn_actualizar = ui.button("Actualizar", icon="update", on_click=self.actualizar) \
                    .props("flat dense size=sm data-accion=actualizar")
                self.btn_actualizar.tooltip("Rehace el cálculo mostrado con datos nuevos. El anterior queda en Historial.")
                self.btn_actualizar.visible = False
                self.btn_avisos = ui.button("Avisos", icon="notifications", color=None).props("flat dense size=sm data-accion=avisos")
                with self.btn_avisos, ui.menu(), ui.element("div").classes("menu-panel").style("max-width: 440px"):
                    self.avisos = ui.column().classes("gap-1")
            # ---- De un vistazo: donde comprar, cuanto vale, hacia donde va, cuanto fiarse
            with ui.element("div").classes("heroe"):
                self.heroe, self.heroe_sub = {}, {}
                with ui.card().props("data-tarjeta=compra"):
                    ui.label("Próximo nivel de compra").classes("heroe-et")
                    self.heroe["compra"] = ui.label("n/d").classes("heroe-val num")
                    self.heroe_sub["compra"] = ui.label("").classes("heroe-sub")
                with ui.card().props("data-tarjeta=valor"):
                    ui.label("Valor justo").classes("heroe-et")
                    self.heroe["valor"] = ui.label("n/d").classes("heroe-val num")
                    self.heroe_sub["valor"] = ui.label("").classes("heroe-sub")
                    self.btn_conf_vj = ui.button("Calcular valor justo", icon="calculate", on_click=self.calcular_valor_justo) \
                        .props("dense outline size=sm data-accion=conf-calcular-vj")
                    self.btn_conf_vj.visible = False
                with ui.card().props("data-tarjeta=regimen"):
                    ui.label("Tendencia").classes("heroe-et")
                    self.reg_chip = ui.label("n/d").classes("etapa-chip etapa-nd").props("data-reg=chip tabindex=0")
                    with self.reg_chip:
                        self.reg_tip = ui.tooltip("")
                    self.heroe_sub["regimen"] = ui.label("").classes("heroe-sub")
                with ui.card().props("data-tarjeta=senal"):
                    ui.label("Solidez de la señal").classes("heroe-et")
                    self.tarj["confiabilidad"] = ui.label("n/d").classes("heroe-val num")
                    self.barra_conf = ui.linear_progress(value=0, show_value=False, size="4px").props("rounded")
                    self.tarj_cob = ui.label("").classes("heroe-sub")
                    self.senal_nota = ui.label("").classes("heroe-sub")
                    self.tarj_cob.tooltip("Confiabilidad de 0 a 100. Cobertura: parte del peso que tenía dato; los componentes "
                                          "sin dato se excluyen, no cuentan como 0. El detalle está más abajo.")
            # ---- Grafico + plan de compra
            with ui.element("div").classes("graf-plan"):
                with ui.column().classes("gap-1 w-full").style("min-width: 0"):
                    with ui.row().classes("w-full items-center no-wrap gap-2"):
                        self.tg_rango = ui.toggle(RANGOS_GRAFICO, value=RANGO_DEFECTO,
                                                  on_change=lambda e: self._grafico_rango(e.value)) \
                            .props("dense unelevated no-caps size=sm toggle-color=primary data-grafico=rango").classes("rango-graf")
                        ui.space()
                        with ui.button("Capas", icon="layers").props("flat dense size=sm data-accion=capas"):
                            with ui.menu(), ui.element("div").classes("menu-panel").props("data-menu=capas"):
                                ui.label("Familias de niveles").classes("lat-titulo")
                                for clave, t in TOGGLES.items():
                                    self._interruptor(t["label"], clave, True, lambda e, k=clave: self._toggle(k, e.value))
                                ui.separator()
                                ui.label("En el gráfico").classes("lat-titulo")
                                # Activado por defecto (local y nube): la linea del Escenario Medio se ve en cuanto hay entradas
                                self.sw_vj = self._interruptor("Mostrar Valor Justo", "valor_justo", VJ_LINEA_POR_DEFECTO,
                                                               lambda e: self._toggle_vj(e.value))
                                self.sw_vj_hist = self._interruptor("Valor justo histórico", "valor_justo_hist", True,
                                                                    lambda e: self.refrescar(solo_figura=True), sangria=True)
                                self.sw_reg = self._interruptor("Mostrar régimen", "regimen", True,
                                                                lambda e: self.refrescar(solo_figura=True))
                                self.sw_sup = self._interruptor("Mostrar niveles superados", "superados",
                                                                MOSTRAR_SUPERADOS_POR_DEFECTO,
                                                                lambda e: self.refrescar(), "data-sw=superados")
                    # Contenedor vacio; static/charts/grafico_analisis.js crea ahi el grafico Lightweight Charts
                    self.grafico = ui.element("div").classes("w-full graf-alto").props("data-grafico=analisis")
                    self.grafico_id = self.grafico.html_id
                with ui.element("div").classes("plan").props("data-bloque-plan=niveles"):
                    with ui.row().classes("w-full items-baseline no-wrap justify-between"):
                        ui.label("Plan de compra").classes("text-subtitle2")
                        self.lbl_capital = ui.label("").classes("plan-sub num")
                    self.plan = ui.column().classes("w-full gap-2").props("data-plan=lista")
                    with ui.row().classes("w-full items-baseline no-wrap justify-between"):
                        ui.label("Precio promedio si se llenan").classes("plan-sub")
                        self.tarj["promedio"] = ui.label("n/d").classes("plan-dist num")
                    self.plan_bt = ui.label("").classes("plan-sub").props("data-plan=backtest")
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                self.nota_breve = ui.label("").classes("nota-breve").props("role=button tabindex=0 data-conf=breve") \
                    .on("click", lambda _e: self.exp_detalle.open()).on("keydown.enter", lambda _e: self.exp_detalle.open())
                ui.link(ATRIBUCION_LW, URL_TRADINGVIEW, new_tab=True).classes("text-caption").style("margin-left:auto") \
                    .props("data-ng-atribucion=tradingview")
            # ---- Detalle, plegado
            with ui.expansion("Todos los niveles y métricas", icon="table_rows").props("dense data-det=niveles") \
                    .classes("w-full modelo-sec"):
                self._tabla_niveles()
            self.exp_detalle = ui.expansion("Por qué: régimen, nivel, valoración y validación", icon="insights") \
                .props("dense data-det=porque").classes("w-full modelo-sec")
            with self.exp_detalle:
                self._detalle_confluente()

    def _tabla_niveles(self) -> None:
        ui = self.ui
        self.lbl_bt = ui.label(texto_alcance_backtest({})).classes("text-caption txt-muted")
        self.tabla = ui.table(columns=[
            dict(name="nivel", label="Nivel", field="nivel", sortable=True, align="left"),
            dict(name="rango", label="Rango inf - sup", field="r_inf", sortable=True, align="left"),
            dict(name="ancho_pct", label="Ancho %", field="ancho_pct", sortable=True),
            dict(name="dist_pct", label=f"{ETIQUETA_DIST_RSUP} %".capitalize(), field="dist_pct", sortable=True),
            dict(name="familias", label="Familias", field="familias", sortable=True, align="left"),
            dict(name="bounce", label="Bounce", field="bounce", sortable=True),
            dict(name="fill_rate", label="Fill rate", field="fill_rate", sortable=True),
            dict(name="mae", label="MAE 60d", field="mae", sortable=True),
            dict(name="capital", label="Capital", field="capital", sortable=True),
            dict(name="acciones", label="Acciones", field="acciones", sortable=True),
            dict(name="entrada", label="Precio entrada", field="entrada", sortable=True)],
            rows=[], row_key="id", selection="single",
            on_select=self._fila_seleccionada).props("dense flat bordered dark hide-selected-banner no-data-label=\"Sin zonas: elige un "
                                                     "ticker y pulsa Analizar\"").classes("w-full")
        # niveles superados: fila en gris/cursiva y chip con la fecha del cruce (informativos, sin capital ni metricas)
        self.tabla.props(":table-row-class-fn=\"r => (r.superado ? 'fila-superada' : '')\"")
        self.tabla.add_slot("body-cell-nivel", "<q-td :props=\"props\">{{ props.value }}<span v-if=\"props.row.superado\" "
                                               "class=\"chip-superado\" data-fila=\"superada\">superado"
                                               "{{ props.row.fecha_cruce ? ' ' + props.row.fecha_cruce : '' }}</span></q-td>")
        self.tabla.add_slot("header-cell-dist_pct", _cabecera_con_ayuda(
            "Distancia % de r_sup (precio del límite GTC) al precio actual; negativo = por debajo."))
        self.tabla.add_slot("body-cell-rango", "<q-td :props=\"props\">${{ props.row.r_inf.toFixed(2) }} - "
                                               "${{ props.row.r_sup.toFixed(2) }}</q-td>")
        self.tabla.add_slot("header-cell-ancho_pct", _cabecera_con_ayuda(
            "Ancho de la zona (r_sup - r_inf) en % del precio actual. Tope del modelo: 5 % del precio."))
        self.tabla.add_slot("body-cell-ancho_pct", _slot("props.value.toFixed(1) + '%'"))
        self.tabla.add_slot("body-cell-dist_pct", _slot("((props.value > 0 ? '+' : '') + props.value.toFixed(1) + '%')"))
        for col in ("bounce", "fill_rate", "mae"):
            self.tabla.add_slot(f"body-cell-{col}", _slot("props.value.toFixed(1) + '%'"))
        self.tabla.add_slot("body-cell-capital", _slot("'$' + props.value.toFixed(2)"))
        self.tabla.add_slot("body-cell-acciones", _slot("props.value.toFixed(4)"))
        self.tabla.add_slot("body-cell-entrada", _slot("'$' + props.value.toFixed(2)"))

    def _detalle_confluente(self) -> None:
        """Modelo confluente: 3 pilares DESCRIPTIVOS, regimen y confiabilidad en detalle y la validacion leida del JSON."""
        ui = self.ui
        with ui.column().classes("w-full gap-2").props("data-bloque=confluente"):
            with ui.row().classes("w-full gap-2 items-stretch"):
                self.conf_val = {}
                for clave, titulo in (("regimen", "Régimen (Weinstein · contexto)"),
                                      ("nivel", "Nivel (zona más cercana bajo el precio)"),
                                      ("valoracion", "Valoración (valor justo Medio)")):
                    with ui.element("div").classes("pilar grow").style("flex: 1 1 220px").props(f"data-pilar={clave}"):
                        ui.label(titulo).classes("text-caption txt-muted")
                        self.conf_val[clave] = ui.label("n/d").classes("text-body2").style("font-weight:600")
                        if clave == "regimen":
                            self.reg_lineas = ui.column().classes("gap-0").props("data-reg=lineas")
                            self.reg_trans = ui.label("").classes("text-caption txt-aviso").style("white-space: normal") \
                                .props("data-reg=transicion")
                with ui.element("div").classes("pilar grow").style("flex: 1 1 220px").props("data-pilar=confluencia"):
                    ui.label("Confluencia").classes("text-caption txt-muted")
                    self.tarj["confluencia"] = ui.label("n/d").classes("text-body2").style("font-weight:600")
                    self.tarj_excl = ui.label("").classes("text-caption txt-aviso").style("white-space: normal")
            self.conf_lectura = ui.label("").classes("text-body2").props("data-conf=lectura")
            with ui.element("div").classes("nota-validacion w-full").props("data-conf=nota"):
                self.conf_nota = ui.label("").classes("text-caption").props("data-conf=validacion")
                self.conf_h4b = ui.label("").classes("text-caption").style("font-weight:600").props("data-conf=h4b")

    def _panel_historial(self) -> None:
        """Calculos guardados del ticker (fichas PNG generadas en el servidor + resumen JSON); se pinta al abrir la pestana."""
        ui = self.ui
        with ui.column().classes("w-full gap-2").props("data-seccion=historial"):
            with ui.row().classes("w-full items-baseline gap-2"):
                ui.label("Historial de análisis").classes("text-subtitle1")
                self.lbl_hist = ui.label("").classes("text-caption txt-muted").props("data-hist=resumen")
            self.hist_cont = ui.row().classes("w-full gap-3 items-stretch").props("data-hist=lista")
        with ui.dialog() as self.dlg_hist, ui.card().classes("p-3 gap-2").style("max-width: 960px; width: 96vw") \
                .props("data-hist=dialogo"):
            self.dlg_hist_titulo = ui.label("").classes("text-subtitle1")
            self.dlg_hist_img = ui.image("").style("width: 100%; max-width: 900px").props("data-hist=imagen")
            self.dlg_hist_cifras = ui.column().classes("gap-0").props("data-hist=cifras")
            self.dlg_hist_comp = ui.column().classes("gap-0").props("data-hist=comparacion")
            ui.button("Cerrar", on_click=self.dlg_hist.close).props("flat")

    # ---- lista lateral y plan de compra
    def _alternar_orden(self) -> None:
        self.orden_cercania = not self.orden_cercania
        self.btn_orden.classes(remove="btn-claro txt-aviso", add="txt-aviso" if self.orden_cercania else "btn-claro")
        self._pintar_lateral(forzar=True)

    def _pintar_lateral(self, forzar: bool = False) -> None:
        """Lista lateral desde los resumenes guardados: sin red, sin cargar resultados completos."""
        if not hasattr(self, "lat"):
            return
        alm = hist.almacen_por_defecto()
        filas = []
        for t in self.watchlist:
            lista = self.hist_lista if (self._hist_firma or (None,))[0] == t else alm.listar(t)
            filas.append(fila_lateral(t, lista[0] if lista else None))
        if self.orden_cercania:
            filas = ordenar_por_cercania(filas)
        firma = (self.ticker, tuple(tuple(f.items()) for f in filas))
        if firma == self._lat_firma and not forzar:
            return
        self._lat_firma = firma
        ui = self.ui
        self.lat.clear()
        with self.lat:
            if not filas:
                ui.label("Busca una acción arriba y guárdala con la estrella: aparecerá aquí con la distancia a su próximo "
                         "nivel de compra.").classes("lat-sub q-pa-sm").style("white-space: normal")
            for f in filas:
                e = ui.element("div").classes("lat-fila" + (" activa" if f["ticker"] == self.ticker else "")) \
                    .props(f"data-lat={f['ticker']} role=button tabindex=0") \
                    .on("click", lambda _e, t=f["ticker"]: self.abrir_ticker(t)) \
                    .on("keydown.enter", lambda _e, t=f["ticker"]: self.abrir_ticker(t))
                with e:
                    ui.element("div").classes(f"lat-etapa etapa-{f['etapa'] if f['etapa'] is not None else 'nd'}")
                    ui.label(f["ticker"]).classes("lat-tk")
                    ui.label(_fmt(f["precio"], "${:,.2f}") if f["calculado"] else "").classes("lat-px num")
                    if not f["calculado"]:
                        ui.label("Sin analizar").classes("lat-sub")
                        ui.label("")
                    else:
                        ui.label("Sin nivel debajo" if f["dist"] is None else f"Nivel a {_pct_corto(f['dist'])}") \
                            .classes("lat-sub num" + (" cerca" if f["cerca"] else ""))
                        ui.label("" if f["upside"] is None else f"VJ {_pct_corto(f['upside'])}").classes("lat-sub num")
                        with e, ui.tooltip(f"Cálculo del {f['fecha']}. Nivel = distancia al próximo nivel de compra; VJ = potencial "
                                           "hasta el valor justo.").props("anchor=\"center right\" self=\"center left\" delay=600"):
                            pass

    def abrir_ticker(self, t: str) -> None:
        """Muestra un ticker (lista lateral, ranking): resultado guardado al instante o analisis si no hay."""
        if t not in self.sel_ticker.options:
            self.sel_ticker.set_options([*self.sel_ticker.options, t])
        self.sel_ticker.value = t  # dispara _ticker_cambiado y muestra el resultado cacheado
        if self._pestana() not in ("analisis", "valor_justo", "historial"):
            self.tabs.set_value("analisis")

    def _pintar_plan(self, res: dict | None, zonas: list[dict]) -> None:
        ui = self.ui
        self.plan.clear()
        self.plan_bt.text = frase_backtest(res)
        cap = self._capital()
        self.lbl_capital.text = f"${cap:,.0f} por acción" if cap else ""
        with self.plan:
            if res is not None and not zonas:
                ui.label("No hay niveles con las capas activas entre el precio y un 30 % por debajo.").classes("plan-sub")
            for t in tarjetas_plan(zonas, (res or {}).get("precio_actual")):
                sel = t["id"] == self.nivel_sel
                with ui.element("div").classes(f"plan-nivel n{t['id']}" + (" sel" if sel else "")) \
                        .props(f"data-plan-nivel={t['id']} role=button tabindex=0 aria-pressed={'true' if sel else 'false'}") \
                        .on("click", lambda _e, i=t["id"]: self.elegir_nivel(i)) \
                        .on("keydown.enter", lambda _e, i=t["id"]: self.elegir_nivel(i)):
                    with ui.row().classes("w-full items-baseline no-wrap justify-between gap-2"):
                        ui.label(f"N{t['id']}  ${t['r_inf']:,.2f} – ${t['r_sup']:,.2f}").classes("plan-rango num")
                        ui.label(_pct_corto(t["dist"])).classes("plan-dist num")
                    if t["acciones"] > 0:
                        ui.label(f"Límite ${t['r_sup']:,.2f} · {t['acciones']:.2f} acc. · ${t['capital']:,.0f}") \
                            .classes("plan-sub num")
                    ui.label(" + ".join(t["familias"])).classes("plan-sub")

    def elegir_nivel(self, id_: int) -> None:
        """Resalta un nivel en el grafico, el plan y la tabla; un segundo clic lo quita."""
        self.nivel_sel = None if self.nivel_sel == id_ else id_
        self.tabla.selected = [f for f in self.tabla.rows if f["id"] == self.nivel_sel]
        self.tabla.update()
        self.refrescar(solo_figura=True)

    def _grafico_rango(self, barras: Any) -> None:
        """Periodo visible del grafico (barras diarias; 0 = todo)."""
        self._grafico_js(f"window.NivelesGrafico && window.NivelesGrafico.rango({json.dumps(self.grafico_id)}, {int(barras)})")

    def _pestana(self) -> str:
        """Nombre de la pestana activa (``tabs.value`` es el objeto Tab al inicio y luego su nombre)."""
        v = self.tabs.value
        return (v if isinstance(v, str) else getattr(v, "props", {}).get("name")) or "analisis"

    def _panel_valor_justo(self) -> None:
        ui = self.ui
        with ui.row().classes("w-full items-center gap-2").props("data-vj=metodo-fila"):
            ui.label("Método:").classes("text-body2").style("font-weight:600")
            self.vj_sel_metodo = ui.toggle(VJ_METODOS, value=VJ_METODO_DEFECTO,
                                           on_change=lambda e: self._vj_cambiar_metodo(e.value)) \
                .props("dense no-caps toggle-color=primary data-vj=metodo")
            self.vj_sel_metodo.tooltip("InvestingPro (Finbox): media simple de sus modelos publicados. Motor propio: "
                                       "pesos por familia, perfiles sectoriales y escenarios. Se recuerda por ticker.")
            ui.label("Estimación con supuestos: no es un precio objetivo.").classes("text-caption txt-muted")
        self.vj_aviso_metodo = ui.label("").classes("text-caption txt-aviso").props("data-vj=aviso-metodo")
        self.vj_aviso_metodo.visible = False
        self.vj_msg = ui.label("").classes("txt-muted").props("data-vj=mensaje")
        # Estado vacio (sin entradas para el ticker actual): calculo rapido SOLO del valor justo (sin backtest ni SEC)
        with ui.row().classes("w-full items-center gap-3").props("data-vj=calcular") as fila_calc:
            self.btn_vj_calc = ui.button("Calcular valor justo", icon="calculate", on_click=self.calcular_valor_justo) \
                .props("unelevated color=primary data-accion=vj-calcular")
            ui.label("Rápido: sin backtest ni consultas SEC Form 4 / 13F (segundos, no minutos). «Analizar», arriba, "
                     "hace el análisis completo.").classes("text-caption txt-muted")
        self.vj_fila_calc = fila_calc
        self.vj_fila_calc.visible = False
        # ---- Bloque 1: tarjeta "Fair Value" (4 KPIs en grid: 4 columnas, 2x2 en anchos medianos, 1 en estrechos)
        self.vj_kpi, self.vj_kpi_sub = {}, {}
        with ui.element("div").classes("vj-kpis").props("data-bloque=kpis"):
            with ui.card().classes("p-3 gap-1").props("data-kpi=fair"):
                ui.label("Valor justo promedio (Escenario Medio)").classes("text-caption txt-muted")
                self.vj_kpi["fair"] = ui.label("n/d").classes("vj-kpi-grande vj-fair")
                self.vj_kpi_sub["fair"] = ui.label("").classes("text-caption txt-muted").style("white-space: normal")
            with ui.card().classes("p-3 gap-1").props("data-kpi=upside"):
                ui.label("Potencial (Upside)").classes("text-caption txt-muted")
                self.vj_up = ui.label("n/d").classes("vj-kpi-grande vj-up-nd").props("data-vj=upside")
                self.vj_kpi["diag"] = ui.label("n/d").classes("text-caption")
                with ui.row().classes("items-baseline gap-1 no-wrap"):
                    ui.label("Precio actual").classes("text-caption txt-muted")
                    self.vj_kpi["precio"] = ui.label("n/d").classes("text-body2").style("font-weight:600")
                    self.vj_kpi_sub["precio"] = ui.label("").classes("text-caption txt-muted")
            with ui.card().classes("p-3 gap-1").props("data-kpi=incert"):
                ui.label("Incertidumbre (dispersión de los modelos)").classes("text-caption txt-muted")
                with ui.row().classes("items-center"):
                    self.vj_kpi["incert"] = ui.label("").classes("vj-mayus").props("data-vj=incert")
                self.vj_kpi_sub["incert"] = ui.label("").classes("text-caption txt-muted").style("white-space: normal")
            with ui.card().classes("p-3 gap-1").props("data-kpi=rango"):
                ui.label("Rango (Spread)").classes("text-caption txt-muted")
                with ui.row().classes("items-baseline gap-2 no-wrap"):
                    self.vj_kpi["piso"] = ui.label("n/d").classes("vj-kpi-valor")
                    ui.label("→").classes("txt-muted")
                    self.vj_techo = ui.label("n/d").classes("vj-kpi-valor").props("data-vj=techo")
                self.vj_kpi_sub["piso"] = ui.label("").classes("text-caption txt-muted").style("white-space: normal")
        self.vj_kpi["fair"].tooltip("Escenario Medio: supuestos de escenario fijados de antemano (WACC con ^TNX/Blume/ERP, "
                                    "DCF de 10 años en 2 etapas). No es un precio objetivo ni una predicción.")
        self.vj_kpi["piso"].tooltip("Piso fundamental = Escenario Pesimista: estrés duro (WACC mínimo "
                                    f"{_pct(fv.WACC_PESIMISTA_MIN, 1)}, crecimiento topado a "
                                    f"{_pct(fv.TOPE_CRECIMIENTO_ETAPA1['pesimista'], 0)}, múltiplos "
                                    f"{_pct(fv.COMPRESION_MULTIPLOS['pesimista'], 0)}). No es un «peor caso realista».")
        self.vj_techo.tooltip("Techo = el máximo de los modelos válidos usados en el Escenario Medio (sin outliers ni "
                              "desactivados).")
        self.vj_kpi["diag"].tooltip(f"Sobrevalorada: el precio está {_pct(UMBRAL_DIAGNOSTICO, 0)} o más por encima del valor "
                                    f"justo Medio. Infravalorada: {_pct(UMBRAL_DIAGNOSTICO, 0)} o más por debajo. Entre ambos: "
                                    "En línea. Es una etiqueta de lectura rápida, no una recomendación.")
        self.vj_kpi["incert"].tooltip(f"Coeficiente de variación (CV) de los modelos usados: Baja < {_es(fv.CV_BAJO, 2)}, "
                                      f"Alta > {_es(fv.CV_ALTO, 2)} o menos de {fv.MIN_MODELOS_CONFIABLE} modelos.")
        # Pesos reales de cada familia en el consolidado (ponderacion dinamica del motor)
        with ui.row().classes("w-full items-center gap-2"):
            self.vj_chip = ui.label("").classes("vj-chip").props("data-vj=metodologia tabindex=0")
            with self.vj_chip:
                self.vj_chip_tip = ui.tooltip("")
            self.vj_chip.visible = False
            self.vj_pesos = ui.label("").classes("text-caption txt-muted").props("data-vj=pesos-familias")
            self.vj_pesos.tooltip(regla_pesos_familias())
        # Avisos de datos del motor (moneda/FX de ADRs, datos descartados...): compactos, bajo los KPIs
        self.vj_avisos_datos = ui.column().classes("gap-0 w-full").props("data-vj=avisos-datos")
        # ---- Bloque 2: 3 pistas de rango con escala comun (Mercado, Analistas, Modelos)
        self.vj_pista_html, self.vj_pista_sub = {}, {}
        with ui.card().classes("w-full p-3 gap-2").props("data-bloque=pistas"):
            with ui.row().classes("w-full items-baseline justify-between"):
                ui.label("Rangos comparados (misma escala)").classes("text-subtitle2")
                self.vj_escala = ui.label("").classes("text-caption txt-muted").props("data-vj=escala")
            for id_, titulo in (("mercado", "Rango de Mercado"), ("analistas", "Objetivos de Analistas"),
                                ("modelos", "Modelos de Valoración")):
                with ui.element("div").classes("vj-pistas-fila").props(f"data-fila-pista={id_}"):
                    with ui.column().classes("gap-0"):
                        ui.label(titulo).classes("text-body2").style("font-weight:600")
                        if id_ == "modelos":
                            self.vj_pista_sub[id_] = ui.label("").classes("vj-pista-link") \
                                .props("data-accion=vj-ver-modelos tabindex=0 role=button") \
                                .on("click", lambda _e: self._vj_ver_modelos()) \
                                .on("keydown.enter", lambda _e: self._vj_ver_modelos())
                            self.vj_pista_sub[id_].tooltip("Ver y activar/desactivar los modelos (detalle debajo)")
                        else:
                            self.vj_pista_sub[id_] = ui.label("").classes("vj-pista-sub")
                    self.vj_pista_html[id_] = ui.html("", sanitize=False).classes("w-full")
            ui.label("La línea vertical tenue es el precio actual. Cifra grande = marcador (precio, objetivo medio, valor "
                     "justo Medio); debajo, mínimo y máximo de cada rango.").classes("text-caption txt-muted")
            self.vj_comp = ui.column().classes("gap-0 w-full").props("data-vj=complementarias")
            with ui.expansion("Cómo leer esta tarjeta", icon="help_outline").props("dense data-exp=vj-guia") \
                    .classes("w-full modelo-sec"):
                for linea in texto_guia_tarjeta():
                    ui.label(linea).classes("text-caption")
        # ---- Bloque 3: grafica historica COMPACTA (precio vs valor justo Medio, sombreado verde/rojo)
        with ui.card().classes("w-full p-3 gap-1").props("data-bloque=historico"):
            with ui.row().classes("w-full items-center justify-between no-wrap"):
                ui.label("Precio vs valor justo Medio (ilustrativa)").classes("text-subtitle2")
                self.vj_cargando = ui.row().classes("items-center gap-1 no-wrap").props("data-vj=cargando")
                with self.vj_cargando:
                    ui.spinner(size="sm")
                    ui.label("Reconstruyendo la serie histórica…").classes("text-caption txt-muted")
                self.vj_cargando.visible = False
            self.vj_hist = ui.echart(opciones_historico_compacto(None, None, "Pulsa Analizar para analizar un ticker")) \
                .classes("w-full vj-hist").style("height: 250px").props("data-grafico=vj-historico")
            ui.label(TEXTO_ILUSTRATIVA).classes("text-caption txt-muted").props("data-vj=ilustrativa")
            self.vj_hist_nota = ui.label("").classes("text-caption txt-aviso").props("data-vj=hist-nota")
            with ui.expansion("? Cómo interpretar esta gráfica").props("dense data-exp=vj-ayuda").classes("w-full modelo-sec"):
                for linea in texto_ayuda_historico():
                    ui.label(linea).classes("text-caption")
                self.vj_hist_notas = ui.column().classes("gap-0 w-full").props("data-vj=hist-notas")
        # ---- Bloque 3: desglose y controles (acordeones colapsados por defecto)
        with ui.element("div").classes("vj-desglose").props("data-bloque=desglose"):
            with ui.column().classes("gap-2").style("flex: 7 1 0; min-width: 0"):
                with ui.expansion("Valor por modelo: Escenario Medio vs Pesimista", icon="bar_chart") \
                        .props("dense data-exp=vj-barras").classes("w-full modelo-sec") as exp_b:
                    self.vj_barras = ui.echart(opciones_barras(None, None, None, "Sin análisis")) \
                        .classes("w-full").style("height: 420px").props("data-grafico=vj-barras")
                with ui.expansion("Explicación de los modelos y familias", icon="menu_book") \
                        .props("dense data-exp=vj-explicacion").classes("w-full modelo-sec") as exp_e:
                    self.vj_expl = ui.column().classes("gap-1 w-full").props("data-vj=explicacion")
                with ui.expansion("Supuestos y topes del cálculo", icon="tune") \
                        .props("dense data-exp=vj-supuestos").classes("w-full modelo-sec") as exp_s:
                    self.vj_supuestos = ui.column().classes("gap-0 w-full").props("data-vj=supuestos")
            with ui.column().classes("gap-2").style("flex: 5 1 0; min-width: 0"):
                with ui.expansion("Activar / Desactivar modelos", icon="checklist") \
                        .props("dense data-exp=vj-modelos").classes("w-full modelo-sec") as exp_m:
                    self.vj_exp_modelos = exp_m
                    with ui.column().classes("w-full gap-1").props("data-vj=modelos-ip") as caja_ip:
                        with ui.row().classes("gap-1"):
                            ui.button("Todos", on_click=self._vj_ip_todos).props("dense outline size=sm data-accion=vj-ip-todos")
                            ui.button("Restaurar InvestingPro", on_click=self._vj_ip_restaurar) \
                                .props("dense outline size=sm data-accion=vj-ip-restaurar")
                        ui.label("Como en InvestingPro: el valor justo es la MEDIA SIMPLE de los modelos marcados. Los que "
                                 "valen más de 2× o menos de 0,4× el precio salen desmarcados (puedes volver a marcarlos); "
                                 "EPV arranca desmarcado. Tus cambios valen para este ticker.") \
                            .classes("text-caption txt-muted").props("data-vj=nota-ip")
                        self.vj_ip_lista = ui.column().classes("w-full gap-0").props("data-vj=lista-ip")
                    self.vj_ip_box = caja_ip
                    self.vj_ip_box.visible = False
                    self.vj_propio_box = ui.column().classes("w-full gap-1").props("data-vj=modelos-propio")
                    with self.vj_propio_box, ui.row().classes("gap-1"):
                        ui.button("Todos", on_click=lambda: self._vj_seleccionar(list(fv.IDS_MODELOS))) \
                            .props("dense outline size=sm data-accion=vj-todos")
                        ui.button("Solo DCF", on_click=lambda: self._vj_seleccionar(ids_por_familia("DCF"))) \
                            .props("dense outline size=sm data-accion=vj-dcf")
                        ui.button("Solo Múltiplos", on_click=lambda: self._vj_seleccionar(ids_por_familia("Múltiplos"))) \
                            .props("dense outline size=sm data-accion=vj-multiplos")
                        ui.button("Restaurar perfil", on_click=self._vj_restaurar_perfil) \
                            .props("dense outline size=sm data-accion=vj-perfil") \
                            .tooltip("Vuelve a los modelos por defecto del perfil sectorial de este ticker")
                    with self.vj_propio_box:
                        ui.label("Cada ticker arranca con los modelos por defecto de su perfil sectorial (Metodología). Tus "
                                 "cambios valen mientras sigas en ese ticker: ya no se mantienen al cambiar de ticker, donde se "
                                 "reaplica el perfil del nuevo; «Restaurar perfil» vuelve a ellos. «Solo DCF» y «Solo Múltiplos» "
                                 "muestran visiones distintas del mismo negocio y pueden diferir mucho; «Todos» los reactiva. "
                                 "Los modelos no son independientes: N modelos no equivalen a N confirmaciones.") \
                            .classes("text-caption txt-muted").props("data-vj=nota-seleccion")
                        for id_, nombre, familia in fv.MODELOS:
                            with ui.column().classes("vj-fila w-full gap-0").props(f"data-modelo={id_}"):
                                with ui.row().classes("w-full items-center no-wrap justify-between"):
                                    chk = ui.checkbox(f"{nombre}", value=True,
                                                      on_change=lambda e, k=id_: self._vj_toggle_modelo(k, e.value)).props("dense")
                                    px = ui.label("n/d").classes("text-caption")
                                est = ui.label("").classes("text-caption txt-muted").style("white-space: normal")
                                tope = ui.label("").classes("text-caption txt-aviso").style("white-space: normal")
                            self.vj_rows[id_] = {"chk": chk, "precio": px, "estado": est, "tope": tope}
                with ui.expansion("Parámetros de sensibilidad", icon="tune") \
                        .props("dense data-exp=vj-parametros").classes("w-full modelo-sec") as exp_p:
                    ui.label("Mueve los sliders para recalcular en vivo; no consultan SEC ni yfinance.") \
                        .classes("text-caption txt-muted")
                    self.vj_sl_nota = ui.label("").classes("text-caption txt-aviso").props("data-vj=nota-sliders")
                    self.vj_sl, self.vj_sl_lbl = {}, {}
                    for clave, titulo in (("wacc", "WACC"), ("g", "Crecimiento terminal g"), ("mos", "Margen de seguridad")):
                        lo, hi, paso = VJ_SLIDERS[clave]
                        with ui.column().classes("w-full gap-0"):
                            self.vj_sl_lbl[clave] = ui.label(titulo).classes("text-caption")
                            self.vj_sl[clave] = ui.slider(min=lo, max=hi, step=paso, value=lo,
                                                          on_change=lambda e, k=clave: self._vj_slider_cambiado(k)) \
                                .props(f"label data-slider={clave}")
                            ui.label(texto_slider(clave)).classes("text-caption txt-muted").props(f"data-ayuda-slider={clave}")
                    self.vj_avisos = ui.column().classes("gap-0 w-full").props("data-vj=avisos")
                    ui.button("Restablecer supuestos", icon="restart_alt", on_click=self._vj_restablecer) \
                        .props("dense outline size=sm data-accion=vj-reset")
        with ui.element("div").classes("aviso-box w-full").props("data-nota=valor-justo"):
            ui.label(fv.AVISO).classes("text-caption")
            ui.label(fv.AVISO_ESCENARIOS).classes("text-caption")
        for exp in (exp_b, exp_e, exp_s, exp_m, exp_p):   # el grafico de un acordeon cerrado mide 0: se redimensiona al abrir
            exp.on_value_change(lambda _e: self._vj_resize())
        self._vj_poner_sliders(automatico=True)   # sliders = parametros reales (sin ticker no hay entradas que lo hagan)
        self._vj_actualizar()

    # ---- valor justo: estado, calculo en memoria y repintado
    def _vj_dict_actual(self) -> dict | None:
        """Entradas del ticker actual: las de CACHE o, si el LRU de la nube lo expulso, las ya cargadas en la Vista."""
        d = (CACHE.get(self.ticker or "") or {}).get("entradas_valoracion")
        if d:
            return d
        return self.vj_dict if self.ticker is not None and self.ticker == self.vj_ticker else None

    def _vj_cambio_entradas(self) -> bool:
        """True si las entradas de valoracion del ticker actual no son las ya cargadas (otro ticker o nuevo Analizar)."""
        return self._vj_dict_actual() is not self.vj_dict or self.ticker != self.vj_ticker

    def _vj_sincronizar(self) -> None:
        """Toma de CACHE las entradas del ticker actual; si cambiaron, reinicia el WACC a su valor automatico."""
        if not self._vj_cambio_entradas():
            return
        d = self._vj_dict_actual()
        self.vj_ticker, self.vj_dict, self.vj_gen = self.ticker, d, self.vj_gen + 1
        self.vj_entradas = fv.EntradasValoracion.desde_dict(d) if d else None
        self.vj_params = fv.ParametrosValoracion(margen_seguridad=self.vj_params.margen_seguridad,
                                                 g=self.vj_params.g)
        self.vj_wacc_tocado = False
        self._vj_reaplicar_perfil = True          # ticker o entradas nuevas: casillas por defecto del perfil
        self.vj_ip_activos = self.vj_ip_defecto = self.vj_ip_error = None
        self._vj_poner_sliders(automatico=True)

    def _vj_sigue_perfil(self) -> bool:
        """True si las casillas son las del perfil (el usuario no las ha cambiado en este ticker)."""
        return self._vj_activos_perfil is not None and self.vj_activos == self._vj_activos_perfil

    def _vj_calcular(self) -> dict | None:
        """Escenarios Medio y Pesimista (``fv.calcular_escenarios``: ~2-13 ms, en memoria y sin red); None sin entradas.

        ``vj_agg`` = el agregado del Escenario Medio (``fair_value``, ``modelos``...): UNICA fuente de los KPI, las casillas,
        las barras y la linea de Analisis, para que nunca se desincronicen."""
        self._vj_sincronizar()
        if self.vj_entradas is None:
            self.vj_esc = self.vj_agg = None
            return None
        res = CACHE.get(self.ticker or "") or {}
        px = _num(res.get("precio_actual")) or self.vj_entradas.precio
        self.vj_metodo_efectivo = "propio"
        if self._vj_metodo() == "ip":
            esc_ip = self._vj_calcular_ip(px)
            if esc_ip is not None:
                self.vj_esc, self.vj_agg, self.vj_metodo_efectivo = esc_ip, esc_ip["medio"], "ip"
                return esc_ip
        if self._vj_reaplicar_perfil or self._vj_sigue_perfil():
            # Primera vez en el ticker (o siguiendo el perfil): modelos_activos=None -> el motor usa los del perfil
            esc = fv.calcular_escenarios(self.vj_entradas, self.vj_params, None, self.vj_params.margen_seguridad, px)
            defecto = activos_por_defecto(esc)
            if self._vj_reaplicar_perfil or defecto != self._vj_activos_perfil:
                self.vj_activos, self._vj_activos_perfil = dict(defecto), dict(defecto)
            self._vj_reaplicar_perfil = False
            self.vj_esc = esc
        else:
            ids = [i for i, v in self.vj_activos.items() if v]
            self.vj_esc = fv.calcular_escenarios(self.vj_entradas, self.vj_params, ids, self.vj_params.margen_seguridad, px)
        self.vj_agg = self.vj_esc["medio"]
        return self.vj_esc

    # ---- modo InvestingPro
    def _vj_metodo(self) -> str:
        return self.vj_metodo_por_ticker.get(self.ticker or "", VJ_METODO_DEFECTO)

    def _vj_ip_params(self) -> Any:
        """Parametros para el motor IP si los admite (toma WACC, Rf y margen de seguridad; g no): los de los sliders."""
        return self.vj_params if ip_admite_params() else None

    def _vj_ip_argumentos(self, px: float | None) -> tuple[list[str] | None, list[str]]:
        alto, bajo = umbrales_outlier_ip()
        previo = self._vj_ip_ultimo[1] if self._vj_ip_ultimo and self._vj_ip_ultimo[0] == (self.ticker, self.vj_gen) else None
        return argumentos_ip(self.vj_ip_activos, previo, px, alto, bajo)

    def _vj_huella_ip(self, px: float | None) -> tuple:
        p = self.vj_params
        act, reac = self._vj_ip_argumentos(px)
        sl = (p.wacc, p.margen_seguridad) if ip_admite_params() else (p.margen_seguridad,)
        return (self.ticker, self.vj_gen, None if act is None else tuple(act), tuple(reac), sl,
                None if px is None else round(float(px), 4))

    def _vj_calcular_ip(self, px: float | None) -> dict | None:
        """Escenarios IP de cache por huella; si faltan se piden en un hilo (pares de yfinance) y, mientras tanto, se
        devuelve el ultimo IP del mismo ticker (o None: la pestana muestra el motor propio con un aviso)."""
        if modulo_ip() is None:
            self.vj_ip_error = error_modulo_ip()
            return None
        h = self._vj_huella_ip(px)
        previo = self._vj_ip_cache.get(h)
        if previo is not None:
            if "__error__" in previo:
                self.vj_ip_error = previo["__error__"]
                return None
            self.vj_ip_error = None
            return previo
        act, reac = self._vj_ip_argumentos(px)
        args = (self.vj_entradas, self.ticker, self._vj_ip_params(), act, self.vj_params.margen_seguridad, px, reac)
        try:
            asyncio.get_running_loop()
        except RuntimeError:                       # sin bucle (pruebas): en linea
            self._vj_ip_guardar(h, *self._vj_ip_ejecutar(args))
            return self._vj_calcular_ip(px)
        if self._vj_ip_pend != h:
            self._vj_ip_pend = h
            from nicegui import background_tasks
            background_tasks.create(self._vj_ip_async(h, args), name="vj-ip")
        clave = (self.ticker, self.vj_gen)
        if self._vj_ip_ultimo and self._vj_ip_ultimo[0] == clave:
            return self._vj_ip_ultimo[1]           # mientras recalcula (casillas/sliders): el ultimo IP del ticker
        return None

    @staticmethod
    def _vj_ip_ejecutar(args: tuple) -> tuple[dict | None, str | None]:
        try:
            return calcular_ip(*args), None
        except Exception as e:  # noqa: BLE001  (fallback: motor propio con aviso)
            return None, f"{type(e).__name__}: {e}"

    def _vj_ip_guardar(self, h: tuple, esc: dict | None, error: str | None) -> None:
        if esc is None:
            self._vj_ip_cache[h] = {"__error__": error or "sin resultado"}
            return
        self._vj_ip_cache[h] = esc
        if h[0] == self.ticker and h[1] == self.vj_gen:
            self._vj_ip_ultimo = ((h[0], h[1]), esc)
            if h[2] is None:
                self.vj_ip_defecto = marcados_ip(esc)

    async def _vj_ip_async(self, h: tuple, args: tuple) -> None:
        esc, error = await asyncio.to_thread(self._vj_ip_ejecutar, args)
        if self._vj_ip_pend == h:
            self._vj_ip_pend = None
        self._vj_ip_guardar(h, esc, error)
        if h[0] != self.ticker or h[1] != self.vj_gen:
            return
        try:
            self._vj_aplicar()
            if error:
                self.ui.notify(f"Modo InvestingPro no disponible para {h[0]}: {error}. Se muestra el motor propio.",
                               type="warning", multi_line=True)
        except (RuntimeError, KeyError):   # cliente cerrado
            pass

    def _vj_cambiar_metodo(self, valor: Any) -> None:
        if self._vj_silencio or valor not in VJ_METODOS or not self.ticker:
            return
        self.vj_metodo_por_ticker[self.ticker] = valor
        self._vj_aplicar()

    def _vj_ip_toggle(self, id_: str, valor: bool) -> None:
        if self._vj_silencio:
            return
        base = dict(self.vj_ip_activos or self.vj_ip_defecto or marcados_ip(self.vj_esc))
        base[id_] = bool(valor)
        self.vj_ip_activos = None if base == self.vj_ip_defecto else base
        self._vj_aplicar()

    def _vj_ip_todos(self) -> None:
        self.vj_ip_activos = {m["id"]: bool(m.get("aplicable", True)) for m in (self.vj_esc or {}).get("modelos") or []}
        self._vj_aplicar()

    def _vj_ip_restaurar(self) -> None:
        self.vj_ip_activos = None
        self._vj_aplicar()

    def _vj_pintar_ip_filas(self, esc: dict, px: float | None) -> None:
        """Desplegable estilo InvestingPro: una casilla por modelo (nombre exacto, valor y estado) en el orden del motor."""
        ids = tuple(m["id"] for m in esc.get("modelos") or [])
        if ids != self._vj_ip_ids:
            self._vj_ip_ids = ids
            self.vj_ip_rows = {}
            self.vj_ip_lista.clear()
            with self.vj_ip_lista:
                for m in esc["modelos"]:
                    with self.ui.column().classes("vj-fila w-full gap-0").props(f"data-modelo-ip={m['id']}"):
                        with self.ui.row().classes("w-full items-center no-wrap justify-between"):
                            chk = self.ui.checkbox(m.get("nombre") or m["id"], value=False,
                                                   on_change=lambda e, k=m["id"]: self._vj_ip_toggle(k, e.value)).props("dense")
                            val = self.ui.label("n/d").classes("text-caption")
                        est = self.ui.label("").classes("text-caption txt-muted").style("white-space: normal")
                    self.vj_ip_rows[m["id"]] = {"chk": chk, "precio": val, "estado": est}
        alto, bajo = umbrales_outlier_ip()
        marc = marcados_ip(esc)
        for m in esc["modelos"]:
            fila = self.vj_ip_rows[m["id"]]
            marcado = marc.get(m["id"], False)
            clave, texto = estado_modelo_ip(m, marcado, px, alto, bajo)
            fila["chk"].set_enabled(bool(m.get("aplicable", True)))
            fila["chk"].value = marcado
            v = _num(m.get("precio_medio"))
            fila["precio"].text = "n/d" if v is None or not m.get("aplicable", True) else f"${v:,.2f}"
            fila["estado"].text = texto
            fila["estado"].classes(remove="txt-muted txt-aviso txt-ok txt-error")
            fila["estado"].classes({"activo": "txt-ok", "outlier": "txt-aviso"}.get(clave, "txt-muted"))
            fila["estado"].props(f"data-estado={clave}")

    def _vj_pintar_modo(self) -> None:
        """Selector, aviso de fallback, cajas de casillas (propio / IP) y sliders segun el metodo efectivo."""
        ip = self.vj_metodo_efectivo == "ip"
        self._vj_silencio, previo = True, self._vj_silencio
        try:
            self.vj_sel_metodo.value = self._vj_metodo()
        finally:
            self._vj_silencio = previo
        aviso = ""
        if self._vj_metodo() == "ip" and not ip and self.vj_entradas is not None:
            aviso = (f"No se pudo calcular el modo InvestingPro ({self.vj_ip_error}): se muestra el motor propio."
                     if self.vj_ip_error else
                     "Calculando el modo InvestingPro (consulta los pares del sector)… mientras tanto se muestra el motor propio.")
        self.vj_aviso_metodo.text = aviso
        self.vj_aviso_metodo.visible = bool(aviso)
        self.vj_propio_box.visible = not ip
        self.vj_ip_box.visible = ip
        admite = ip_admite_params()
        self.vj_sl["wacc"].set_enabled(not ip or admite)
        self.vj_sl["g"].set_enabled(not ip)
        self.vj_sl_nota.text = ("" if not ip else
                                "En modo InvestingPro el WACC y el margen de seguridad de los sliders se aplican; g no (el "
                                "motor usa su crecimiento terminal, como Finbox)." if admite else
                                "En modo InvestingPro los sliders de WACC y g no se aplican: el motor usa sus propios supuestos "
                                "(como Finbox). El margen de seguridad sí.")

    def _vj_poner_sliders(self, automatico: bool = False) -> None:
        """Mueve los sliders a los parametros actuales (sin disparar recalculos); ``automatico`` usa el WACC automatico."""
        if not hasattr(self, "vj_sl"):
            return
        self._vj_silencio = True
        try:
            if automatico or self.vj_params.wacc is None:
                auto = fv.calcular_tasas(self.vj_entradas, self.vj_params)["wacc_auto"] if self.vj_entradas else 0.09
                self.vj_sl["wacc"].value = round(auto * 100, 1)
            else:
                self.vj_sl["wacc"].value = round(self.vj_params.wacc * 100, 1)
            self.vj_sl["g"].value = round(self.vj_params.g * 100, 1)
            self.vj_sl["mos"].value = round(self.vj_params.margen_seguridad * 100)
            self._vj_limitar_g()
        finally:
            self._vj_silencio = False
        self._vj_etiquetas_sliders()

    def _vj_limitar_g(self) -> None:
        """El slider de g no pasa de (WACC - DIF_MIN_WACC_G): por encima los DCF/EPV/DDM dejan de aplicar."""
        w = float(self.vj_sl["wacc"].value)
        tope = round(min(VJ_SLIDERS["g"][1], max(VJ_SLIDERS["g"][0], w - fv.DIF_MIN_WACC_G * 100)), 1)
        self.vj_sl["g"].props(f"max={tope}")
        if float(self.vj_sl["g"].value) > tope:
            silencio, self._vj_silencio = self._vj_silencio, True
            try:
                self.vj_sl["g"].value = tope
            finally:
                self._vj_silencio = silencio

    def _vj_etiquetas_sliders(self) -> None:
        w, g, m = (self.vj_sl[k].value for k in ("wacc", "g", "mos"))
        self.vj_sl_lbl["wacc"].text = f"WACC (Escenario Medio): {_es(w, 1)} %" + ("" if self.vj_wacc_tocado else " (automático)")
        self.vj_sl_lbl["g"].text = f"Crecimiento terminal g: {_es(g, 1)} %"
        self.vj_sl_lbl["mos"].text = f"Margen de seguridad: {_es(m, 0)} %"

    def _vj_leer_sliders(self) -> None:
        self._vj_limitar_g()
        w, g, m = (float(self.vj_sl[k].value) for k in ("wacc", "g", "mos"))
        self.vj_params = self.vj_params.con(wacc=w / 100.0 if self.vj_wacc_tocado else None, g=g / 100.0,
                                            margen_seguridad=m / 100.0)
        self._vj_etiquetas_sliders()

    def _vj_slider_cambiado(self, clave: str) -> None:
        """Slider movido por el usuario: actualiza parametros y etiquetas ya; el recalculo espera ``VJ_DEBOUNCE_S``."""
        if self._vj_silencio:  # el cambio lo hizo el codigo (reset / cambio de ticker), no el usuario
            return
        if clave == "wacc":
            self.vj_wacc_tocado = True
        self._vj_leer_sliders()
        self._vj_seq += 1
        seq = self._vj_seq
        try:
            bucle = asyncio.get_running_loop()
        except RuntimeError:  # sin bucle de eventos (llamada sincrona, p. ej. tests): aplicar de inmediato
            self._vj_aplicar()
            return
        bucle.call_later(VJ_DEBOUNCE_S, self._vj_fin_debounce, seq)

    def _vj_fin_debounce(self, seq: int) -> None:
        if seq == self._vj_seq:  # solo el ultimo cambio de la rafaga recalcula
            self._vj_aplicar()

    def _vj_aplicar(self) -> None:
        """Recalcula escenarios y repinta la pestana (KPIs, barras, serie) y la linea de Analisis, todo coherente."""
        previo, self._en_linea_hist = getattr(self, "_en_linea_hist", False), True   # la linea viaja en el refresco de abajo
        try:
            self._vj_actualizar()
        finally:
            self._en_linea_hist = previo
        self._vj_refrescar_linea()
        self._pintar_confluente()      # pilar de valoracion: sigue a los sliders y casillas
        liberar_memoria()

    def _vj_refrescar_linea(self) -> None:
        """Redibuja la linea del Escenario Medio en Analisis solo si el interruptor esta encendido."""
        if self.sw_vj.value:
            self.refrescar(solo_figura=True)

    def _vj_restablecer(self) -> None:
        self.vj_params = fv.ParametrosValoracion()
        self.vj_wacc_tocado = False
        self._vj_poner_sliders(automatico=True)
        self._vj_aplicar()

    def _vj_toggle_modelo(self, id_: str, valor: bool) -> None:
        if self._vj_silencio:
            return
        self.vj_activos[id_] = bool(valor)
        self._vj_aplicar()

    def _vj_seleccionar(self, ids: list[str]) -> None:
        """Botones Todos / Solo DCF / Solo Multiplos: deja activos exactamente ``ids``."""
        self.vj_activos = {i: i in ids for i in fv.IDS_MODELOS}
        self._vj_aplicar()

    def _vj_restaurar_perfil(self) -> None:
        """Boton «Restaurar perfil»: vuelve a las casillas por defecto del perfil sectorial del ticker."""
        self._vj_reaplicar_perfil = True
        self._vj_aplicar()

    def _toggle_vj(self, valor: bool) -> None:
        self.refrescar(solo_figura=True)

    # ---- calculo rapido del valor justo (estado vacio de la pestana)
    def _vj_boton_calcular(self, vacio: bool) -> None:
        """Muestra «Calcular valor justo de <TICKER>» solo en el estado vacio con un ticker valido (no calcula nada)."""
        if not hasattr(self, "btn_vj_calc"):
            return
        t = self.ticker
        self.vj_fila_calc.visible = bool(vacio and t)
        self.btn_vj_calc.text = f"Calcular valor justo de {t}" if t else "Calcular valor justo"
        self.btn_vj_calc.set_enabled(not self.ocupado)

    async def calcular_valor_justo(self) -> None:
        """Boton del estado vacio: obtiene SOLO lo necesario para el valor justo (``backtest=False``, ``sec=False``) fuera
        del hilo de eventos, con indicador de carga; guarda en CACHE sin pisar un analisis mas completo
        (``fusionar_valor_justo_rapido``) y repinta la pestana y la linea de Analisis."""
        ui = self.ui
        if self.ocupado:
            return
        t = validar_ticker(self.ticker)
        if t is None:
            ui.notify("Elige un ticker válido primero (p. ej. NVDA o BRK-B)", type="warning")
            return
        cap = self._capital() or 1000.0
        self._ocupar(True)
        self.btn_vj_calc.props(add="loading")
        self.vj_msg.text = f"Calculando el valor justo de {t} (sin backtest ni SEC)…"
        try:
            res = await calcular_valor_justo_rapido(t, cap)
        except Exception as e:  # noqa: BLE001
            ui.notify(f"Fallo inesperado al calcular el valor justo de {t}: {type(e).__name__}: {e}", type="negative",
                      multi_line=True)
            self._vj_actualizar()
            return
        finally:
            self.btn_vj_calc.props(remove="loading")
            self._ocupar(False)
        if res.get("precio_actual") is None:
            msg = "; ".join(res.get("errores") or ["sin datos"])
            ui.notify(f"{t}: sin datos de mercado (ticker invalido o sin red). {msg}", type="negative",
                      multi_line=True, timeout=8000)
            self._vj_actualizar()
            return
        previo = CACHE.get(t)
        nuevo = fusionar_valor_justo_rapido(previo, res)
        es_nuevo = not previo or previo.get("precio_actual") is None   # resultado rapido entero (no fusionado)
        if es_nuevo:
            sellar_resultado(nuevo, parametros_ui(False, False))
        CACHE[t] = nuevo
        if es_nuevo:
            self._programar_guardado(t, nuevo["parametros_calculo"])
        ok = bool(nuevo.get("entradas_valoracion"))
        del res, nuevo
        if not ok:
            ui.notify(f"{t}: no se pudieron obtener las entradas de valoración (ver Avisos en Análisis).", type="warning",
                      multi_line=True)
        else:
            ui.notify(f"{t}: valor justo calculado (sin backtest; «Analizar» hace el análisis completo).", type="positive")
        if t == self.ticker:
            self.refrescar()       # KPIs, barras, serie y linea del Escenario Medio en Analisis
        if t != self.ticker or not ok:
            self._vj_actualizar()  # otro ticker elegido mientras tanto, o sin entradas: repinta el estado vacio
        liberar_memoria()

    def _vj_para_grafico(self) -> dict | None:
        """Escenarios para la linea del grafico de Analisis (``valor_justo_medio`` toma SOLO el Medio); None si el
        interruptor esta apagado o no hay entradas."""
        if not getattr(self, "sw_vj", None) or not self.sw_vj.value:
            return None
        return self._vj_calcular()

    # ---- redimensionado de los graficos ECharts
    def _vj_js_resize(self) -> None:
        self.n_resize_vj += 1
        for ch in (getattr(self, "vj_hist", None), getattr(self, "vj_barras", None)):
            if ch is None:
                continue
            try:
                ch.run_chart_method("resize")
            except Exception:  # noqa: BLE001  (sin cliente conectado, p. ej. pruebas unitarias)
                pass

    def _vj_resize(self, demora: float = 0.45) -> None:
        """Un grafico dentro de una pestana o acordeon oculto mide 0 px: se le pide ``resize()`` al mostrarlo (ya, y de nuevo
        al terminar la animacion). El redimensionado de la ventana lo atiende el ResizeObserver del propio componente."""
        self._vj_js_resize()
        try:
            self.ui.timer(demora, self._vj_js_resize, once=True)
        except Exception:  # noqa: BLE001  (sin bucle de eventos / contexto)
            pass

    def _tab_cambiada(self, valor: Any) -> None:
        valor = self._pestana()
        if valor == "valor_justo":
            self._vj_resize()
        elif valor == "historial":
            self._pintar_fichas()
        elif valor == "modelo" and not self.cont_modelo.default_slot.children:
            with self.cont_modelo:
                renderizar_modelo(contenido_modelo())
        elif valor == "analisis":
            self._grafico_reaplicar()

    def _analisis_visible(self) -> bool:
        """True si la pestana Analisis es la activa (``tabs.value`` es el objeto Tab al inicio y luego su nombre)."""
        return getattr(self, "tabs", None) is None or self._pestana() == "analisis"

    def _grafico_reaplicar(self) -> None:
        """Al volver a Analisis envia el ultimo estado completo del grafico si algo cambio mientras estaba oculto.

        Con otra pestana activa el contenedor del grafico esta fuera del DOM: un calculo hecho desde Valor Justo (boton
        rapido o Analizar) o desde el ranking no se envia (el JS agotaria sus reintentos de montaje y el grafico
        quedaria en «Sin datos»); se marca pendiente y aqui se manda una vez con velas + overlays vigentes."""
        if not self._grafico_pendiente or not getattr(self, "grafico_id", None):
            return
        self._grafico_pendiente = False
        self._grafico_js(js_actualizar(self.grafico_id, tema_grafico(), self.grafico_datos, self.grafico_overlays))

    @staticmethod
    def _echart_set(chart: Any, opciones: dict) -> None:
        """Sustituye las opciones y las envia (``setOption`` fusiona: el grafico no se recrea)."""
        chart.options.clear()
        chart.options.update(opciones)
        chart.update()

    # ---- serie historica (fuera del hilo de eventos, cacheada por huella)
    def _vj_anios(self) -> int:
        return self.anios_velas if self.anios_velas else fv.anios_para_modo(fv.modo_por_defecto())

    def _vj_huella(self) -> tuple:
        p = self.vj_params
        if self.vj_metodo_efectivo == "ip":
            act = tuple(sorted(i for i, v in marcados_ip(self.vj_esc).items() if v))
            return ("ip", self.ticker, self.vj_gen, act, self.vj_params.wacc, self._vj_anios())
        return (self.ticker, self.vj_gen, p.wacc, p.g, p.rf, p.erp, p.pe_objetivo, p.ev_ebitda_objetivo, p.ev_revenue_objetivo,
                p.pb_objetivo, p.p_fcf_objetivo, tuple(i for i, v in self.vj_activos.items() if v), self._vj_anios())

    def _vj_cargando(self, activo: bool) -> None:
        self.vj_cargando.visible = activo

    def _vj_pedir_serie(self) -> None:
        """Pide la serie historica del Valor Justo Medio: cache por huella (ticker + parametros + modelos + anios) o calculo
        en un hilo (``asyncio.to_thread``) con indicador de carga; sin bucle de eventos (pruebas) se calcula en linea."""
        res = CACHE.get(self.ticker or "") or {}
        df = res.get("df")
        if self.vj_entradas is None or not df_valido(df):
            self._vj_seq_serie += 1
            self._vj_cargando(False)
            self._vj_pintar_serie(None, "Sin precios en memoria para la serie histórica: pulsa Analizar")
            return
        h = self._vj_huella()
        CACHE_SERIES.maximo = MAX_SERIES_NUBE if userdata.en_nube() else MAX_SERIES_LOCAL
        previa = CACHE_SERIES.get(h)
        self._vj_seq_serie += 1
        seq = self._vj_seq_serie
        if previa is not None:
            CACHE_SERIES.move_to_end(h)
            self._vj_cargando(False)
            self._vj_pintar_serie(previa)
            return
        if self.vj_metodo_efectivo == "ip":
            fn = calcular_serie_ip
            args = (self.vj_entradas, df, self.ticker,
                    None if self.vj_ip_activos is None else [i for i, v in marcados_ip(self.vj_esc).items() if v],
                    self._vj_anios(), self._vj_ip_params())
        else:
            fn = calcular_serie
            args = (self.vj_entradas, df, self.vj_params, [i for i, v in self.vj_activos.items() if v], self._vj_anios())
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self._vj_guardar_serie(h, fn(*args), seq)
            return
        self._vj_cargando(True)
        from nicegui import background_tasks
        background_tasks.create(self._vj_serie_async(h, args, seq, fn), name="vj-serie")

    async def _vj_serie_async(self, h: tuple, args: tuple, seq: int, fn: Any = None) -> None:
        serie = await asyncio.to_thread(fn or calcular_serie, *args)
        del args
        self._vj_guardar_serie(h, serie, seq)

    def _vj_guardar_serie(self, h: tuple, serie: dict, seq: int) -> None:
        if not serie.get("error"):
            CACHE_SERIES[h] = serie
        if seq != self._vj_seq_serie:     # llego tarde: ya se pidio otra (otros parametros/ticker)
            return
        self._vj_cargando(False)
        try:
            self._vj_pintar_serie(serie)
        except (RuntimeError, KeyError):  # cliente ya cerrado
            pass
        liberar_memoria()

    def _refrescar_linea_hist(self) -> None:
        """Reenvia solo la parte ligera del grafico de Analisis cuando la linea historica cambia (serie nueva)."""
        if getattr(self, "_en_linea_hist", False) or not hasattr(self, "grafico_id") or CACHE.get(self.ticker or "") is None:
            return
        actual = (self.grafico_overlays or {}).get("vj_hist")
        nueva = self._linea_hist((self.grafico_overlays or {}).get("vj"))
        if (actual or {}).get("clave") == (nueva or {}).get("clave"):
            return
        self._en_linea_hist = True
        try:
            self.refrescar(solo_figura=True)
        finally:
            self._en_linea_hist = False

    def _vj_pintar_serie(self, serie: dict | None, mensaje: str | None = None) -> None:
        serie, _omitidos = sanear_serie(serie)
        self.vj_serie = serie
        self._vj_serie_ticker = (self.ticker, self.vj_metodo_efectivo) if serie and serie.get("fechas") else None
        self._refrescar_linea_hist()            # linea de valor justo historico en Analisis (parte ligera)
        ok = bool(serie and serie.get("fechas"))
        msg = mensaje or (None if ok else "Sin datos suficientes para reconstruir la serie histórica")
        self._echart_set(self.vj_hist, opciones_historico_compacto(serie if ok else None, self.vj_esc, msg))
        n_rep = len((serie or {}).get("puntos_trimestrales") or [])
        self.vj_hist_nota.text = ("Con menos de 2 reportes trimestrales utilizables la curva es la del motor (sin "
                                  "interpolar)." if ok and n_rep < 1 else "")
        self.vj_hist_notas.clear()
        with self.vj_hist_notas:
            for n in (serie or {}).get("notas") or []:
                self.ui.label(n).classes("text-caption txt-muted")

    # ---- repintado de la pestana
    def _vj_actualizar(self) -> None:
        """Repinta toda la pestana Valor Justo (KPIs, casillas, barras, supuestos) desde la memoria y pide la serie."""
        if not hasattr(self, "vj_kpi"):
            return
        esc = self._vj_calcular()
        self._vj_pintar_modo()
        res = CACHE.get(self.ticker or "") or {}
        px = _num(res.get("precio_actual"))
        self._vj_silencio = True
        try:
            self._vj_boton_calcular(esc is None)
            if esc is None:
                t = self.ticker
                self.vj_msg.text = ("Pulsa Analizar para analizar el ticker y obtener las entradas de valoración."
                                    if not t else
                                    f"Sin entradas de valoración para {t}: pulsa «Calcular valor justo de {t}» (rápido) "
                                    "o Analizar para el análisis completo." if not res else
                                    "Este análisis no trae entradas de valoración (ver Avisos en Análisis); pulsa "
                                    f"«Calcular valor justo de {t}» o Analizar.")
                for k in self.vj_kpi:
                    self.vj_kpi[k].text = "n/d" if k != "incert" else ""
                for k in self.vj_kpi_sub:
                    self.vj_kpi_sub[k].text = ""
                self.vj_kpi["diag"].classes(remove="vj-badge vj-mini vj-dx-infra vj-dx-linea vj-dx-sobre vj-dx-debil")
                self.vj_kpi["incert"].classes(remove="vj-badge vj-baja vj-media vj-alta")
                self.vj_up.text, self.vj_techo.text, self.vj_pesos.text = "n/d", "n/d", ""
                self.vj_chip.text, self.vj_chip.visible = "", False
                self.vj_up.classes(remove="vj-up-pos vj-up-neg vj-tenue", add="vj-up-nd")
                self._vj_pintar_pistas(None, None)
                self._vj_pintar_avisos_datos()
                for fila in self.vj_rows.values():
                    fila["chk"].set_enabled(False)
                    fila["precio"].text = "n/d"
                    fila["estado"].text = ""
                    fila["tope"].text = ""
                self._echart_set(self.vj_barras, opciones_barras(None, None, None, "Sin análisis"))
                self.vj_supuestos.clear()
                self.vj_comp.clear()
                self.vj_avisos.clear()
                self.vj_expl.clear()
                self._vj_expl_firma = None
                self._vj_seq_serie += 1
                self._vj_cargando(False)
                self._vj_pintar_serie(None, f"Pulsa «Calcular valor justo de {t}» (arriba)" if t else
                                      "Pulsa Analizar para analizar un ticker")
                return
            self.vj_msg.text = ""
            med = esc["medio"]
            px = px if px is not None else _f_pos(self.vj_entradas.precio if self.vj_entradas else None)
            ip = self.vj_metodo_efectivo == "ip"
            k = resumen_tarjeta(esc, px, self.vj_params.margen_seguridad, ip=ip)
            fair = k["fair"]
            # KPI 1: valor justo promedio (Medio) + precio con el margen de seguridad vigente
            self.vj_kpi["fair"].text = _fmt(fair, "${:,.2f}")
            self.vj_kpi_sub["fair"].text = ("" if fair is None else
                                            f"Con margen de seguridad {_es(self.vj_params.margen_seguridad * 100, 0)} %: "
                                            f"{_fmt(k['mos_precio'], '${:,.2f}')}")
            # KPI 2: Upside verde/rojo + frase de diagnostico (atenuada con soporte debil) + precio actual
            self.vj_up.text = "n/d" if k["upside_pct"] is None else f"{k['upside_pct']:+.1f} %"
            self.vj_up.classes(remove="vj-up-pos vj-up-neg vj-up-nd vj-tenue", add=k["clase_up"] + (" vj-tenue" if k["debil"] else ""))
            self.vj_up.props(f"data-signo={k['clase_up'][6:]}")
            self.vj_kpi["precio"].text = _fmt(px, "${:,.2f}")
            self.vj_kpi_sub["precio"].text = "último cierre"
            dx = k["diag"]
            d = self.vj_kpi["diag"]
            d.classes(remove="vj-badge vj-mini vj-dx-infra vj-dx-linea vj-dx-sobre vj-dx-debil")
            d.text = frase_diagnostico(dx)
            if dx["clave"]:   # soporte debil: badge atenuado (borde punteado), el diagnostico se lee igual en el texto
                d.classes("vj-badge vj-mini " + ("vj-dx-debil" if dx["debil"] else f"vj-dx-{dx['clave']}"))
            d.props(f"data-diag={dx['clave'] or 'nd'}")
            # KPI 3: incertidumbre (badge de color) + CV y numero de modelos
            niv = k["incertidumbre"]
            self.vj_kpi["incert"].classes(remove="vj-badge vj-baja vj-media vj-alta")
            self.vj_kpi["incert"].text = f"Incertidumbre {niv}" if niv else "n/d"
            if niv:
                self.vj_kpi["incert"].classes("vj-badge " + {"Baja": "vj-baja", "Media": "vj-media", "Alta": "vj-alta"}[niv])
            cv = k["cv"]
            self.vj_kpi_sub["incert"].text = (
                ("CV n/d" if cv is None else f"CV {_es(cv, 2)}") + f" · {med['n_usados']} modelos usados de {med['n_validos']} válidos"
                + (f" · outliers: {len(med['modelos_outlier'])}" if med["modelos_outlier"] else "")
                + (f" · {med['motivo']}" if med.get("motivo") else ""))
            # KPI 4: rango (spread) del piso Pesimista al techo de los modelos validos
            self.vj_kpi["piso"].text = _fmt(k["piso"], "${:,.2f}")
            self.vj_techo.text = _fmt(k["techo"], "${:,.2f}")
            up_p = k["upside_piso_pct"]
            self.vj_kpi_sub["piso"].text = ("" if k["piso"] is None else
                                            f"Mínimo – máximo de los {k['n_rango']} modelos usados (media simple, como "
                                            "InvestingPro)" if ip else
                                            "Piso fundamental (Pesimista" + (f", {up_p:+.0f} % vs precio" if up_p is not None else "")
                                            + "; estrés duro) → techo: máximo de "
                                            + f"{k['n_rango']} modelo{'s' if k['n_rango'] != 1 else ''} válido{'s' if k['n_rango'] != 1 else ''}")
            self.vj_pesos.text = texto_pesos_familias(med)
            chip, tip = texto_chip_metodologia(esc)
            if ip:
                pf_n = (perfil_de(esc) or {}).get("id")
                chip = "Metodología: " + VJ_METODOS["ip"] + (f" · {chip.split(': ', 1)[1]}" if chip and pf_n != "investingpro"
                                                             else "")
                tip = AVISO_IP + (" " + tip if tip else "")
            self.vj_chip.text, self.vj_chip.visible = chip, bool(chip)
            self.vj_chip_tip.text = tip
            self._vj_pintar_pistas(esc, px)
            self._vj_pintar_avisos_datos()
            mot_pf = motivos_perfil(esc)
            pf_def = self._vj_activos_perfil or {}
            if self.vj_metodo_efectivo == "ip":
                self._vj_pintar_ip_filas(esc, px)
            for m in ([] if self.vj_metodo_efectivo == "ip" else esc["modelos"]):
                if m["id"] not in self.vj_rows:     # id nuevo del motor sin fila (no deberia: las filas salen de fv.MODELOS)
                    continue
                fila = self.vj_rows[m["id"]]
                activo = bool(self.vj_activos.get(m["id"], True))
                por_perfil = m["id"] in mot_pf and not activo and pf_def.get(m["id"]) is False
                clave, texto = estado_modelo(m, med, activo, mot_pf[m["id"]] if por_perfil else None)
                fila["chk"].set_enabled(bool(m["aplicable"]))
                fila["chk"].value = activo and bool(m["aplicable"])
                fila["precio"].text = ("n/d" if not m["aplicable"] else
                                       f"Medio {_fmt(m.get('precio_medio'), '${:,.2f}')} · Pesimista {_fmt(m.get('precio_pesimista'), '${:,.2f}')}")
                fila["estado"].text = texto
                fila["estado"].classes(remove="txt-muted txt-aviso txt-ok txt-error")
                fila["estado"].classes({"activo": "txt-ok", "outlier": "txt-aviso"}.get(clave, "txt-muted"))
                if clave == "activo" and m["id"] in mot_pf:   # el perfil lo apaga, pero el usuario lo activo
                    fila["estado"].text = texto + f" (activado por ti; el perfil lo desactiva: {mot_pf[m['id']] or 'sector'})"
                fila["estado"].props(f"data-estado={clave}")
                topes = m.get("topes_medio") or m.get("topes_pesimista") or []
                fila["tope"].text = ("tope activo: " + "; ".join(topes)) if topes and clave in ("activo", "outlier") else ""
            self._echart_set(self.vj_barras, opciones_barras(esc, px, self.vj_activos))
            self.vj_barras.style(f"height: {alto_barras(len(esc['modelos']))}px")
            self._vj_pintar_complementarias(med, px)
            self._vj_pintar_supuestos(esc)
            self._vj_pintar_explicacion(esc)
        finally:
            self._vj_silencio = False
        self._vj_pedir_serie()

    def _vj_n_activos(self, esc: dict | None) -> int:
        """Modelos aplicables que el usuario tiene activados (lo que dice «N modelos activos»)."""
        return sum(1 for m in (esc or {}).get("modelos") or [] if m.get("aplicable") and self.vj_activos.get(m["id"], True))

    def _vj_pintar_pistas(self, esc: dict | None, px: float | None) -> None:
        """Las 3 pistas de rango (``datos_pistas`` + ``html_pista``): misma escala, cifras escalonadas, estado neutro."""
        res = CACHE.get(self.ticker or "") or {}
        datos = datos_pistas(esc, px, self.vj_dict if esc else None, res.get("df") if esc else None, res,
                             self._vj_n_activos(esc) if esc else None, ip=self.vj_metodo_efectivo == "ip")
        self.vj_pistas = datos
        for p in datos["pistas"]:
            self.vj_pista_html[p["id"]].content = html_pista(p, datos["precio_pct"])
            self.vj_pista_sub[p["id"]].text = p["subtitulo"] if esc else "—"
        lo_hi = datos["escala"]
        self.vj_escala.text = "" if not esc or lo_hi is None else f"escala común ${lo_hi[0]:,.2f} – ${lo_hi[1]:,.2f}"

    def _vj_pintar_avisos_datos(self) -> None:
        """Avisos compactos del motor sobre los DATOS (moneda/FX y ratio de ADRs, datos descartados...): 2 visibles y el
        resto en un desplegable. Los avisos de supuestos siguen en «Parámetros de sensibilidad» y «Supuestos»."""
        self.vj_avisos_datos.clear()
        d = (self.vj_dict or {}) if self.vj_entradas is not None else {}
        avisos = [str(a) for a in (d.get("avisos") or []) if a]
        if d.get("moneda_conflicto") and str(d["moneda_conflicto"]) not in avisos:
            avisos.insert(0, str(d["moneda_conflicto"]))
        if d.get("datos_inconsistentes"):
            avisos.append("Datos descartados por inconsistentes: " + ", ".join(map(str, d["datos_inconsistentes"])))
        if not avisos:
            return
        with self.vj_avisos_datos:
            for a in avisos[:2]:
                self.ui.label("Aviso: " + a).classes("text-caption txt-aviso").props("data-vj=aviso-dato")
            if len(avisos) > 2:
                with self.ui.expansion(f"{len(avisos) - 2} aviso(s) más").props("dense dense-toggle header-class='text-caption txt-aviso' data-exp=vj-avisos-mas") \
                        .classes("w-full"):
                    for a in avisos[2:]:
                        self.ui.label("Aviso: " + a).classes("text-caption txt-aviso").props("data-vj=aviso-dato")

    def _vj_ver_modelos(self) -> None:
        """Clic en «N modelos activos»: despliega el detalle de modelos (casillas, estado, topes) y lo lleva a la vista."""
        self.vj_exp_modelos.set_value(True)
        try:
            self.ui.run_javascript(f"document.getElementById('{self.vj_exp_modelos.html_id}')"
                                   "?.scrollIntoView({behavior: 'smooth', block: 'start'})")
        except Exception:  # noqa: BLE001  (sin cliente conectado, p. ej. pruebas unitarias)
            pass

    def _vj_pintar_explicacion(self, esc: dict) -> None:
        """Acordeon «Explicación de los modelos y familias»: se redibuja solo si cambia el conjunto de modelos que no aplican."""
        ex = explicacion_modelos(esc["modelos"])
        firma = tuple((n["id"], n["motivo"]) for n in ex["no_aplican"])
        if firma == self._vj_expl_firma:
            return
        self._vj_expl_firma = firma
        self.vj_expl.clear()
        with self.vj_expl:
            for titulo, texto in ex["familias"]:
                self.ui.label(f"{titulo}: {texto}").classes("text-caption")
            self.ui.label("Un modelo por línea:").classes("text-caption txt-muted")
            for m in ex["modelos"]:
                self.ui.label(f"• {m['nombre']}: {m['linea']}").classes("text-caption txt-muted")
            if ex["no_aplican"]:
                self.ui.label("Por qué algunos aparecen como «No aplica» en este ticker (motivo del motor):") \
                    .classes("text-caption").props("data-vj=no-aplica")
                for n in ex["no_aplican"]:
                    self.ui.label(f"• {n['nombre']}: {n['motivo']}").classes("text-caption txt-aviso")

    def _vj_pintar_complementarias(self, agg: dict, px: float | None) -> None:
        """Lineas compactas bajo las pistas: cifras INFORMATIVAS del Escenario Medio (mediana, submedias por familia, promedio
        igualado 1/3 por familia y promedio simple). El consolidado es el ponderado por familias (pesos bajo los KPIs)."""
        self.vj_comp.clear()
        c = agg.get("complementarias")
        if c is None:
            return
        pct = lambda v: "" if v is None else f" ({v:+.0f} %)"  # noqa: E731
        partes = [f"Mediana ${c['mediana']:,.2f}{pct(c['upside_mediana'])}"]
        partes += [f"{g} ${v:,.2f} (n={c['n_por_grupo'][g]})" for g, v in c["submedias"].items()]
        if c.get("promedio_familias") is not None and agg.get("metodo") != METODO_IP:
            partes.append(f"Promedio igualado (1/3 por familia, informativo) ${c['promedio_familias']:,.2f}"
                          f"{pct(c.get('upside_promedio_familias'))}")
        partes.append(f"Promedio simple ${c['promedio_simple']:,.2f}{pct(c['upside_promedio_simple'])}")
        fam = ", ".join(agg.get("familias_usadas") or []) or "n/d"
        cab = ("Complementarias (informativas; el valor justo InvestingPro es la media simple de los modelos usados): "
               if agg.get("metodo") == METODO_IP else
               "Complementarias del Escenario Medio (informativas: el valor justo pondera cada familia según sus "
               "modelos y ya no iguala el peso de las familias): ")
        with self.vj_comp:
            self.ui.label(cab + " | ".join(partes)).classes("text-caption") \
                .props("data-vj=comp-cifras")
            self.ui.label(f"Los modelos no son independientes: los DCF comparten WACC, g y crecimiento, y los de Valor "
                          f"comparten EPS y valor contable. Familias usadas: {fam}.").classes("text-caption txt-muted")

    def _vj_lineas_dcf_inverso(self) -> list[str]:
        """DCF inverso: WACC y crecimiento que iguala el DCF a 10 anios (FCF) con el precio."""
        res = CACHE.get(self.ticker or "") or {}
        di = fv.dcf_inverso(self.vj_entradas, self.vj_params, _num(res.get("precio_actual")) or self.vj_entradas.precio)
        if di["wacc_implicito"] is None and di["g0_implicito"] is None:
            return ["DCF inverso (DCF 10 años, FCF): sin solución en el rango razonable o el modelo no aplica."]
        partes = []
        if di["wacc_implicito"] is not None:
            partes.append(f"WACC implícito {_es(di['wacc_implicito'] * 100, 2)} % (usado {_es(di['wacc_usado'] * 100, 2)} %)")
        if di["g0_implicito"] is not None:
            partes.append(f"crecimiento inicial implícito {_es(di['g0_implicito'] * 100, 1)} % (usado "
                          f"{_es(di['g0_usado'] * 100, 1)} %)")
        menos_riesgo = (di["wacc_implicito"] is not None and di["wacc_implicito"] < di["wacc_usado"]) or (
            di["g0_implicito"] is not None and di["g0_implicito"] > di["g0_usado"])
        cierre = ("el mercado descuenta menos riesgo o más crecimiento que estos supuestos" if menos_riesgo else
                  "el mercado descuenta más riesgo o menos crecimiento que estos supuestos")
        return ["DCF inverso (el que iguala el DCF a 10 años de FCF con el precio actual): " + "; ".join(partes)
                + f". Lectura: {cierre}."]

    def _vj_pintar_supuestos(self, esc: dict) -> None:
        try:
            self._vj_pintar_supuestos_propio(esc)
        except (KeyError, TypeError, AttributeError):   # formato distinto (modo InvestingPro): lista generica
            self.vj_supuestos.clear()
            self.vj_avisos.clear()
            sup = (esc.get("supuestos") or {})
            with self.vj_supuestos:
                for esc_n in ("medio", "pesimista"):
                    d = sup.get(esc_n) or {}
                    if isinstance(d, dict) and d:
                        partes = [f"{k} {(_es(v * 100, 2) + ' %') if isinstance(v, float) and abs(v) < 1 else v}"
                                  for k, v in d.items() if isinstance(v, (int, float, str)) and not isinstance(v, bool)]
                        self.ui.label(f"Escenario {esc_n}: " + "; ".join(partes[:14])).classes("txt-muted text-caption")
                for a in sup.get("avisos") or []:
                    self.ui.label("Aviso: " + str(a)).classes("txt-aviso text-caption")
                self.ui.label(AVISO_IP).classes("text-caption")

    def _vj_pintar_supuestos_propio(self, esc: dict) -> None:
        sm, sp = esc["supuestos"]["medio"], esc["supuestos"]["pesimista"]
        self.vj_supuestos.clear()
        self.vj_avisos.clear()
        mult = sm["multiplos"]
        pct1 = lambda v: "n/d" if v is None else _es(v * 100, 1) + " %"  # noqa: E731
        lineas = [
            f"WACC Medio {_es(sm['wacc'] * 100, 2)} % ({sm['wacc_origen']}; ke {_es(sm['ke'] * 100, 2)} %, kd "
            f"{_es(sm['kd'] * 100, 2)} %, beta {_es(sm['beta'], 2)} {sm['beta_origen']}, tasa libre de riesgo "
            f"{_es(sm['rf'] * 100, 2)} % [{sm['rf_origen']}], prima de riesgo {_es(sm['erp'] * 100, 1)} %)",
            f"WACC Pesimista {_es(sp['wacc'] * 100, 2)} % ({sp['wacc_origen']})",
            f"g∞ Medio {_es(sm['g'] * 100, 1)} % | g∞ Pesimista {_es(sp['g'] * 100, 1)} % | margen de seguridad "
            f"{_es(self.vj_params.margen_seguridad * 100, 0)} % | tasa impositiva {_es(sm['tasa_impositiva'] * 100, 1)} % "
            f"({sm['tasa_origen']})",
            f"Crecimiento de la etapa 1 (años 1-{fv.ANIOS_ETAPA1}, Medio / Pesimista): FCF {pct1(sm['crecimiento_inicial_fcf'])} / "
            f"{pct1(sp['crecimiento_inicial_fcf'])}, EBITDA {pct1(sm['crecimiento_inicial_ebitda'])} / "
            f"{pct1(sp['crecimiento_inicial_ebitda'])}, ingresos {pct1(sm['crecimiento_inicial_revenue'])} / "
            f"{pct1(sp['crecimiento_inicial_revenue'])} (topes {_pct(sm['tope_crecimiento'], 0)} / {_pct(sp['tope_crecimiento'], 0)}; "
            "luego decae hasta g∞)",
            "Múltiplos objetivo (Medio): " + ", ".join(
                f"{nombre} {'n/d' if mult[k]['valor'] is None else _es(mult[k]['valor'], 1) + 'x'}"
                for k, nombre in (("pe", "P/E"), ("ev_ebitda", "EV/EBITDA"), ("ev_revenue", "EV/Ingresos"),
                                  ("pb", "P/B"), ("p_fcf", "P/FCF")))
            + f"; el Pesimista los castiga {_pct(-fv.COMPRESION_MULTIPLOS['pesimista'], 0)}",
            f"Margen FCF objetivo (DCF por ingresos): Medio {pct1(sm['margen_fcf_objetivo'])} (tope {_pct(sm['tope_margen'], 0)}) "
            f"/ Pesimista {pct1(sp['margen_fcf_objetivo'])} (tope {_pct(sp['tope_margen'], 0)})"]
        if sm["topes_activos"]:
            lineas.append("Topes activos (el resultado depende de ellos por construcción): " + "; ".join(sm["topes_activos"]))
        if sm["flujos_ciclicos_normalizados"]:
            lineas.append("Flujo cíclico normalizado (base = media de los últimos "
                          f"{fv.N_NORMALIZACION} años, crecimiento inicial = g): " + ", ".join(sm["flujos_ciclicos_normalizados"]))
        if sm["ajuste_fcff"]:
            lineas.append(f"DCF de FCF: se suman los intereses después de impuestos ({_es(sm['ajuste_fcff'] / 1e6, 0)} M USD) "
                          "para pasar de FCF apalancado a FCFF (la deuda se resta aparte).")
        lineas.extend(self._vj_lineas_dcf_inverso())
        avisos = list(esc["supuestos"].get("avisos") or [])
        if not sm["g_valido"]:
            avisos.append(f"La diferencia WACC - g es menor que {_es(fv.DIF_MIN_WACC_G * 100, 1)} pp (g "
                          f"{_es(sm['g'] * 100, 1)} %, WACC {_es(sm['wacc'] * 100, 2)} %): los DCF, el EPV y el DDM no "
                          f"aplican con estos supuestos.")
        with self.vj_supuestos:
            for linea in lineas:
                self.ui.label(linea).classes("txt-muted text-caption")
            for a in avisos:
                self.ui.label("Aviso: " + a).classes("txt-aviso text-caption")
            self.ui.label("Los parámetros de mercado (Rf, ERP, beta, sector) y los sliders son los vigentes, no point-in-time. "
                          "Valor estimado por modelos con supuestos; no es un precio objetivo ni asesoría.") \
                .classes("text-caption")
        with self.vj_avisos:
            for a in avisos:
                self.ui.label("Aviso: " + a).classes("txt-aviso text-caption").props("data-vj=aviso-supuesto")

    def _panel_watchlist(self) -> None:
        ui = self.ui
        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            self.in_wl_ticker = ui.input("Añadir ticker", placeholder="NVDA").props("dense outlined dark") \
                .classes("w-40").on("keydown.enter", lambda _e: self.anadir_manual())
            self.in_wl_nota = ui.input("Nota (opcional)").props("dense outlined dark").classes("grow") \
                .on("keydown.enter", lambda _e: self.anadir_manual())
            self.btn_wl_add = ui.button("Añadir", icon="add", on_click=self.anadir_manual)
        with ui.row().classes("w-full items-center gap-2"):
            self.btn_wl_ejemplo = ui.button("Cargar lista de ejemplo", icon="playlist_add",
                                            on_click=self.cargar_ejemplo).props("flat")
            self.btn_wl_vaciar = ui.button("Vaciar", icon="delete_sweep", on_click=self.vaciar_lista) \
                .props("flat color=negative")
        self.cont_wl = ui.element("div").classes("lista-wl").props("data-lista=watchlist")
        self._pintar_lista()
        with ui.row().classes("items-center gap-4"):
            self.btn_scan = ui.button("Escanear mi watchlist", icon="radar", on_click=self.escanear)
            self.btn_stop = ui.button("Detener", icon="stop", on_click=self._detener_scan).props("flat")
            self.btn_stop.visible = False
            self.sw_bt_wl = ui.switch("Incluir backtest (lento)", value=not userdata.en_nube())
            self.sw_vj_wl = ui.switch("Incluir valor justo (Upside)", value=not userdata.en_nube())
            self.sw_cols_wl = ui.switch("Todas las columnas", value=False, on_change=lambda e: self._columnas_wl(e.value))
        self._actualizar_btn_scan()
        self.prog = ui.linear_progress(value=0, show_value=False).props("color=amber").classes("w-full")
        self.prog.visible = False
        self.lbl_scan = ui.label("").classes("text-caption txt-muted")
        self.tabla_wl = ui.table(columns=[
            dict(name="pos", label="#", field="pos", sortable=True, align="left"),
            dict(name="ticker", label="Ticker", field="ticker", sortable=True, align="left"),
            dict(name="precio", label="Precio", field="precio", sortable=True),
            dict(name="score", label="Score ranking", field="score", sortable=True),
            dict(name="confluencia", label="Confluencia", field="confluencia", sortable=True),
            dict(name="confiabilidad", label="Confiabilidad", field="confiabilidad", sortable=True),
            dict(name="cobertura", label="Cobertura", field="cobertura", sortable=True),
            dict(name="mejor_zona", label="Mejor zona", field="mejor_zona", align="left"),
            dict(name="dist_pct", label="Distancia al nivel %", field="dist_pct", sortable=True),
            dict(name="upside", label="Upside %", field="upside", sortable=True),
            dict(name="etapa", label="Etapa", field="etapa", sortable=True, align="left"),
            dict(name="rs", label="RS Mansfield", field="rs", sortable=True)],
            rows=[], row_key="id", pagination=0).props("dense flat bordered dark no-data-label=\"Pulsa Escanear "
                                                       "tu watchlist\"").classes("w-full cursor-pointer")
        self.tabla_wl.add_slot("body-cell-precio", _slot("'$' + props.value.toFixed(2)"))
        for col in ("score", "confluencia", "confiabilidad"):
            self.tabla_wl.add_slot(f"body-cell-{col}", _slot("props.value.toFixed(1)"))
        self.tabla_wl.add_slot("body-cell-dist_pct", _slot("((props.value > 0 ? '+' : '') + props.value.toFixed(1) + '%')"))
        self.tabla_wl.add_slot("body-cell-upside", (
            "<q-td :props=\"props\" :class=\"props.row.upside_nota ? 'txt-muted' : ''\">"
            "{{ props.value == null ? 'n/d' : ((props.value > 0 ? '+' : '') + props.value.toFixed(1) + '%') }}"
            "<span v-if=\"props.row.upside_nota\"> · {{ props.row.upside_nota }}</span></q-td>"))
        self.tabla_wl.add_slot("header-cell-upside", _cabecera_con_ayuda(
            "Potencial del valor justo consolidado (todos los modelos, supuestos por defecto) frente al precio. Es una "
            "estimación, no un precio objetivo; n/d si no se calculó (opcional, apagado en la nube)."))
        self.tabla_wl.add_slot("body-cell-cobertura", _PLANTILLA_COBERTURA)
        self.tabla_wl.add_slot("body-cell-etapa", (
            "<q-td :props=\"props\"><span :class=\"'etapa-chip etapa-mini etapa-' + (props.value == null ? 'nd' : "
            "props.value)\">{{ props.row.etapa_txt }}</span></q-td>"))
        self.tabla_wl.add_slot("body-cell-rs", _slot("((props.value > 0 ? '+' : '') + props.value.toFixed(1))"))
        self.tabla_wl.add_slot("header-cell-etapa", _cabecera_con_ayuda(
            "Etapa de Weinstein actual (contexto descriptivo; no cambia el orden del ranking ni es una señal)."))
        self.tabla_wl.add_slot("header-cell-rs", _cabecera_con_ayuda(
            "Fuerza relativa de Mansfield frente al S&P 500: positivo = mejor que el mercado en el último año."))
        self.tabla_wl.add_slot("header-cell-cobertura", _cabecera_con_ayuda(
            "Parte del peso de la Confiabilidad que tenía dato (pasa el ratón por una celda para ver qué quedó sin "
            "dato). Scores con cobertura distinta no son comparables."))
        self.tabla_wl.add_slot("header-cell-dist_pct", _cabecera_con_ayuda(
            "Distancia % de r_sup (precio del límite GTC) de la mejor zona al precio actual."))
        self.tabla_wl.on("rowClick", self._click_ranking)
        ui.label("Clic en una fila para abrir la acción en Análisis.").classes("text-caption txt-muted")
        with ui.expansion("Cómo funcionan la lista, el capital y el score", icon="help_outline") \
                .props("dense data-nota=watchlist-intro").classes("w-full modelo-sec"):
            for linea in TEXTO_WATCHLIST_INTRO:
                ui.label(linea).classes("text-caption")
            self.nota_capital = ui.label(nucleo.NOTA_CAPITAL_BATCH).classes("text-caption")
            self.nota_ranking = ui.label(nota_ranking()).classes("text-caption")
        self._columnas_wl(False)

    def _columnas_wl(self, todas: bool) -> None:
        """Ranking: columnas esenciales o todas (confluencia, confiabilidad, cobertura y RS)."""
        self.tabla_wl.props["visible-columns"] = [c["name"] for c in self.tabla_wl.columns
                                                  if todas or c["name"] not in COLUMNAS_AVANZADAS_WL]
        self.tabla_wl.update()

    # ---- watchlist personalizada
    def _guardar_lista(self, items: list[dict]) -> bool:
        """Persiste (atomico) y repinta todo lo que depende de la lista. False si no se pudo escribir."""
        items = userdata.normalizar(items)
        try:
            userdata.guardar(items)
        except OSError as e:
            self.ui.notify(f"No se pudo guardar tu watchlist: {e}", type="negative", multi_line=True)
            return False
        self.items = items
        self.watchlist = userdata.tickers(items)
        self.sel_wl = {t: self.sel_wl.get(t, True) for t in self.watchlist}
        if hasattr(self, "sel_ticker"):
            opciones = list(self.watchlist) + ([self.ticker] if self.ticker and self.ticker not in self.watchlist else [])
            self.sel_ticker.set_options(opciones)
        if hasattr(self, "cont_wl"):
            self._pintar_lista()
            self._actualizar_btn_scan()
        self._pintar_lateral()
        if hasattr(self, "btn_wl"):
            self._actualizar_btn_wl()
        return True

    def _pintar_lista(self) -> None:
        ui = self.ui
        self.sel_wl = {t: self.sel_wl.get(t, True) for t in self.watchlist}
        self.cont_wl.clear()
        with self.cont_wl:
            if not self.items:
                ui.label("Tu watchlist está vacía. Añade un ticker, usa el botón de estrella en Análisis o carga la "
                         "lista de ejemplo.").classes("txt-muted text-caption")
            for it in self.items:
                t = it["ticker"]
                with ui.row().classes("w-full items-center no-wrap gap-1").props(f"data-ticker={t}"):
                    ui.checkbox(t, value=self.sel_wl.get(t, True),
                                on_change=lambda e, k=t: self._marcar(k, e.value)).props("dense")
                    ui.label(it["nota"]).classes("grow txt-muted text-caption")
                    ui.button(icon="close", on_click=lambda _e, k=t: self.quitar_ticker(k)).props(
                        f"flat dense round size=sm aria-label=Quitar-{t}")

    def _marcar(self, t: str, valor: bool) -> None:
        self.sel_wl[t] = bool(valor)
        self._actualizar_btn_scan()

    def _seleccionados(self) -> list[str]:
        return [t for t in self.watchlist if self.sel_wl.get(t, True)]

    def _actualizar_btn_scan(self) -> None:
        if not hasattr(self, "btn_scan"):
            return
        n, total = len(self._seleccionados()), len(self.watchlist)
        self.btn_scan.text = ("Escanear mi watchlist" if n == total else "Escanear seleccionados") + f" ({n})"

    def _actualizar_btn_wl(self) -> None:
        t = self.ticker
        esta = bool(t) and t in self.watchlist
        self.btn_wl.text = "En tu lista" if esta else "Guardar en tu lista"
        self.btn_wl.props(f"icon={'star' if esta else 'star_border'}")
        self.btn_wl.set_enabled(bool(t))

    def alternar_watchlist(self) -> None:
        t = validar_ticker(self.ticker)
        if t is None:
            self.ui.notify("Elige un ticker válido primero (p. ej. NVDA o BRK-B)", type="warning")
            return
        if t in self.watchlist:
            nueva, _ = userdata.quitar(self.items, t)
            if self._guardar_lista(nueva):
                self.ui.notify(f"{t} quitado de tu watchlist", type="info")
        else:
            nueva, ok = userdata.anadir(self.items, t)
            if ok and self._guardar_lista(nueva):
                self.ui.notify(f"{t} agregado a tu watchlist", type="positive")

    def anadir_manual(self) -> None:
        t = validar_ticker(self.in_wl_ticker.value)
        if t is None:
            self.ui.notify("Ticker inválido (letras/números, p. ej. NVDA o BRK-B)", type="warning")
            return
        nueva, ok = userdata.anadir(self.items, t, self.in_wl_nota.value)
        if not ok:
            self.ui.notify(f"{t} ya está en tu watchlist", type="info")
        elif self._guardar_lista(nueva):
            self.in_wl_ticker.value = ""
            self.in_wl_nota.value = ""
            self.ui.notify(f"{t} agregado a tu watchlist", type="positive")

    def quitar_ticker(self, t: str) -> None:
        nueva, ok = userdata.quitar(self.items, t)
        if ok and self._guardar_lista(nueva):
            self.ui.notify(f"{t} quitado de tu watchlist", type="info")

    def cargar_ejemplo(self) -> None:
        ejemplo = userdata.leer_csv(RUTA_WATCHLIST)
        if not ejemplo:
            self.ui.notify("No se encontró la lista de ejemplo (watchlist.csv)", type="warning")
            return
        nueva, n = userdata.fusionar(self.items, ejemplo)
        if self._guardar_lista(nueva):
            self.ui.notify(f"Lista de ejemplo cargada: {n} ticker(s) nuevo(s)", type="positive" if n else "info")

    def vaciar_lista(self) -> None:
        if self._guardar_lista([]):
            self.ui.notify("Watchlist vaciada", type="info")

    # ---- eventos
    def _ticker_cambiado(self, valor: str | None) -> None:
        self.ticker = validar_ticker(valor)
        self.nivel_sel = None
        self.sel_ticker.run_method("hidePopup")   # al escribir y pulsar Enter, Quasar deja la lista abierta sobre los datos
        self.sel_ticker.run_method("blur")
        self.refrescar()
        self._quizas_analizar()

    def _quizas_analizar(self) -> None:
        """Elegir una accion sin calculo guardado la analiza sin otro clic (local; una vez por ticker y pagina)."""
        t = self.ticker
        if t is None or t in CACHE or t in self.intento_auto or self.ocupado or userdata.en_nube():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:                       # sin bucle de eventos (pruebas)
            return
        from nicegui import background_tasks

        async def _analizar() -> None:
            if self.ticker != t or self.ocupado:   # ya eligio otra
                return
            try:
                with self._ctx_tareas:
                    await self.recalcular()
            except (RuntimeError, KeyError):       # cliente cerrado
                pass
        background_tasks.create(_analizar(), name="analizar-al-elegir")

    def _toggle(self, clave: str, valor: bool) -> None:
        self.activos[clave] = bool(valor)
        self.refrescar()

    def _fila_seleccionada(self, e) -> None:
        self.nivel_sel = int(e.selection[0]["id"]) if e.selection else None
        self.refrescar(solo_figura=True)

    def _click_ranking(self, e) -> None:
        fila = e.args[1] if isinstance(e.args, (list, tuple)) and len(e.args) > 1 else None
        t = (fila or {}).get("ticker")
        if not t:
            return
        self.abrir_ticker(t)
        self.tabs.set_value("analisis")

    def _detener_scan(self) -> None:
        self.detener = True

    def _capital(self) -> float | None:
        v = _num(self.capital.value)
        return v if validar_capital(v) else None

    # ---- acciones pesadas
    def _ocupar(self, activo: bool) -> None:
        self.ocupado = activo
        self.barra.visible = activo
        if activo:
            self.btn.props(add="loading")
        else:
            self.btn.props(remove="loading")
        self.btn.set_enabled(not activo)
        self._pintar_vacio(CACHE.get(self.ticker or ""))
        if not activo:
            self.lbl_estado.text = ""
        self.btn_scan.set_enabled(not activo)
        if hasattr(self, "btn_vj_calc"):
            self.btn_vj_calc.set_enabled(not activo)

    async def recalcular(self) -> None:
        ui = self.ui
        if self.ocupado:
            return
        t, cap = validar_ticker(self.sel_ticker.value), self._capital()
        if t is None:
            ui.notify("Ticker invalido (use letras/numeros, p. ej. NVDA o BRK-B)", type="warning")
            return
        if cap is None:
            ui.notify("El capital debe ser un numero mayor que 0", type="warning")
            return
        self.ticker, self.nivel_sel, self.calculando, res = t, None, t, None
        self.intento_auto.add(t)
        self._ocupar(True)
        params = parametros_ui(bool(self.sw_bt.value), bool(self.sw_sec.value))
        try:
            if VISTA_PREVIA and t not in CACHE and (self.sw_bt.value or self.sw_sec.value) and not userdata.en_nube():
                res = await self._vista_previa(t, cap)
            if res is None or res.get("precio_actual") is not None:     # sin precios en la previa: no insistir
                res = await calcular_ticker(t, cap, self.sw_bt.value, self.sw_sec.value)
        except Exception as e:  # noqa: BLE001
            ui.notify(f"Fallo inesperado al calcular {t}: {type(e).__name__}: {e}", type="negative", multi_line=True)
            return
        finally:
            self._ocupar(False)
        if res.get("precio_actual") is None:
            msg = "; ".join(res.get("errores") or ["sin datos"])
            ui.notify(f"{t}: sin datos de mercado (ticker invalido o sin red). {msg}", type="negative",
                      multi_line=True, timeout=8000)
            return
        CACHE[t] = sellar_resultado(res, params)
        n_err, n_av = len(res.get("errores") or []), len(res.get("avisos") or [])
        del res  # la cache ya guarda el resultado; no retener una referencia mas (memoria en la nube)
        self._programar_guardado(t, params)   # disco (local) o memoria (nube), en un hilo: no bloquea
        if n_err:
            ui.notify(f"{t}: {n_err} etapa(s) con fallo (ver Avisos).", type="warning")
        elif n_av:
            ui.notify(f"{t}: analisis completo con {n_av} aviso(s) de datos (ver Avisos).", type="warning")
        else:
            ui.notify(f"{t}: analisis completo.", type="positive")
        self.refrescar()
        self._quizas_analizar()     # la accion elegida mientras se calculaba esta
        liberar_memoria()  # nube (512 MB): liberar los DataFrames temporales del calculo

    async def _vista_previa(self, t: str, cap: float) -> dict | None:
        """Ticker sin calculo: primero precios, niveles y tendencia (~2 s); valor justo, SEC y backtest llegan con el analisis
        completo, que lo sustituye. Los limites de los niveles son los mismos en los dos."""
        try:
            previa = await calcular_niveles(t, cap)
        except (RuntimeError, BrokenProcessPool, PicklingError, OSError):   # sin proceso de calculo: directo al completo
            return None
        if previa.get("precio_actual") is not None:
            CACHE[t] = sellar_resultado({**previa, "calculo_rapido": True}, parametros_ui(False, False, False))
            if t == self.ticker:
                self.refrescar()
                self.lbl_estado.text = "Completando: valor justo, SEC y backtest…"
        return previa

    async def escanear(self) -> None:
        ui = self.ui
        if self.ocupado:
            return
        tickers = self._seleccionados()
        if not tickers:
            ui.notify("Tu watchlist está vacía o sin tickers marcados: añade alguno o carga la lista de ejemplo.",
                      type="warning")
            return
        cap = self._capital() or 1000.0
        nube = userdata.en_nube()
        if nube and ESCANEO_NUBE["activo"]:   # visor ligero: un solo escaneo a la vez (memoria de 512 MB compartida)
            ui.notify("Ya hay un escaneo en curso en este servidor: espera a que termine.", type="warning")
            return
        tickers, omitidos = limitar_tickers_escaneo(tickers, nube)
        if omitidos:
            ui.notify(f"En la nube solo se escanean {MAX_TICKERS_ESCANEO_NUBE} tickers por vez: se omiten {omitidos}. "
                      "Para listas grandes usa la versión local.", type="warning", multi_line=True)
        if nube:
            ESCANEO_NUBE["activo"] = True
        self.detener = False
        self.calculando = None
        self._ocupar(True)
        self.btn_stop.visible = True
        self.prog.visible = True
        self.prog.value = 0
        resultados: list[dict] = []
        n_reutilizados = 0
        try:
            for i, t in enumerate(tickers, 1):
                if self.detener:
                    break
                self.lbl_scan.text = f"Analizando {t} ({i}/{len(tickers)})..."
                params_scan = parametros_ui(bool(self.sw_bt_wl.value), True, bool(self.sw_vj_wl.value))
                r = self._resultado_reutilizable(t, params_scan)   # no calcular dos veces: guardado y vigente
                reutilizado = r is not None
                if reutilizado:
                    n_reutilizados += 1
                else:
                    try:
                        r = await calcular_ticker(t, cap, self.sw_bt_wl.value, True, self.sw_vj_wl.value)
                    except Exception as e:  # noqa: BLE001  (un fallo individual no aborta el escaneo)
                        r = {"ticker": t, "precio_actual": None, "zonas": [], "errores": [f"{type(e).__name__}: {e}"]}
                if r.get("precio_actual") is not None and not reutilizado:
                    previo = CACHE.get(t) or {}
                    if previo.get("entradas_valoracion") and not r.get("entradas_valoracion"):
                        r["entradas_valoracion"] = previo["entradas_valoracion"]  # el escaneo (sin valor justo) no las borra
                    CACHE[t] = sellar_resultado(r, params_scan)  # LRU en la nube: solo los ultimos 3 conservan el df
                    self._programar_guardado(t, params_scan)
                liviano = resumen_liviano(r)  # el ranking solo necesita el resumen, no df/form4/r13f
                if self.sw_vj_wl.value:
                    liviano["valor_justo"] = resumen_valor_justo(r)  # mismas entradas que la pestana Valor Justo
                liviano.pop("entradas_valoracion", None)  # ya resumidas: no retenerlas en la lista del ranking
                resultados.append(liviano)
                del r, liviano
                gc.collect()  # secuencial + liberar memoria tras cada ticker (512 MB en la nube)
                self.prog.value = i / len(tickers)
        finally:
            ESCANEO_NUBE["activo"] = False
            self._ocupar(False)
            self.btn_stop.visible = False
            self.prog.visible = False
        filas, fallidos = filas_ranking(resultados)
        self.tabla_wl.rows = filas
        self.tabla_wl.update()
        self.lbl_scan.text = (f"{len(filas)} activos ranqueados" + (f" | sin datos: {', '.join(fallidos)}" if fallidos else "")
                              + (f" | nube: máximo {MAX_TICKERS_ESCANEO_NUBE} por escaneo, {omitidos} omitido(s)" if omitidos else "")
                              + (f" | {n_reutilizados} reutilizado(s) sin recalcular (cálculo guardado vigente)"
                                 if n_reutilizados else "")
                              + (" | cobertura distinta entre activos: sus scores no son comparables"
                                 if coberturas_distintas(filas) else ""))
        if fallidos:
            ui.notify(f"Sin datos: {', '.join(fallidos)}", type="warning")

    # ---- render (sin recomputar)
    def refrescar(self, solo_figura: bool = False) -> None:
        if not hasattr(self, "tabla"):
            return
        self._actualizar_btn_wl()
        self.lbl_ticker.text = self.ticker or ""
        res = CACHE.get(self.ticker or "")
        if res is None and not solo_figura:
            res = self._cargar_guardado(self.ticker)   # abrir un ticker ya calculado: desde disco, al instante
        capital = self._capital() or 1000.0
        if not solo_figura:
            estado = self._pintar_calculado(res)
            self._pintar_historial()
            self._quizas_auto_recalcular(res, estado)
            self._pintar_lateral()
        self._pintar_vacio(res)
        if res is None:
            self._zonas_vista = []
            self._pintar_grafico(None, [], None, None)
            self.tabla.rows = []
            self.tabla.update()
            self._tarjetas(None, [])
            self._pintar_plan(None, [])
            self._vj_actualizar()
            self._pintar_confluente()
            return
        act = familias_activas(k for k, v in self.activos.items() if v)
        av = anclas_valoracion(res)
        zonas = filtrar_zonas(res.get("zonas") or [], act, av, capital)
        self._zonas_vista = zonas
        sup = self._superadas_vista(res)
        c = res.get("confiabilidad") or {}
        cob = _num(c.get("cobertura"))
        sub = (f"Confluencia {_fmt(res.get('confluencia_score'))}/100 | Confiabilidad {_fmt(c.get('indice'))}/100"
               + ("" if cob is None else f" (cobertura {cob * 100:.0f} %)"))
        cambio = self._vj_cambio_entradas()  # ANTES de _vj_para_grafico, que sincroniza y lo dejaria en False
        vj = self._vj_para_grafico()
        self._pintar_grafico(res, zonas, av if "valoracion" in act else None, sub, vj, sup)
        self._pintar_plan(res, zonas)
        if solo_figura:
            return
        if cambio:
            self._vj_actualizar()  # entradas nuevas (otro ticker o nuevo Analizar)
        filas = filas_tabla(zonas, res.get("backtest_resumen"), res.get("precio_actual")) +             filas_superadas(sup, res.get("precio_actual"))
        self.tabla.rows = filas
        self.tabla.selected = [f for f in filas if f["id"] == self.nivel_sel]
        self.tabla.update()
        self._tarjetas(res, zonas)
        self._pintar_confluente()

    def _pintar_vacio(self, res: dict | None) -> None:
        """Sin calculo: mensaje y boton en lugar de tarjetas llenas de «n/d»."""
        self.caja_res.visible = res is not None
        self.caja_vacia.visible = res is None
        if res is not None:
            return
        self.vacio_carga.visible = self.ocupado
        self.btn_vacio.visible = not self.ocupado and self.ticker is not None
        if self.ticker is None:
            self.vacio_titulo.text = "Busca una acción para empezar"
            self.vacio_txt.text = "Escribe un símbolo arriba (por ejemplo NVDA) y pulsa Enter, o elige una de tu lista."
        elif self.ocupado and self.calculando != self.ticker:
            self.vacio_titulo.text = f"{self.ticker} espera su turno"
            self.vacio_txt.text = f"Ahora se calcula {self.calculando or 'tu lista'}. Al terminar, pulsa Analizar si no arranca sola."
        elif self.ocupado:
            self.vacio_titulo.text = f"Analizando {self.ticker}"
            self.vacio_txt.text = "Los niveles aparecen en unos segundos; después se completan el valor justo, la SEC y el backtest."
        else:
            self.vacio_titulo.text = f"{self.ticker} aún no está analizada"
            self.vacio_txt.text = "Se descargan precios y reportes, y se calculan niveles, valor justo y tendencia."
        self.btn_vacio.text = f"Analizar {self.ticker or ''}".strip()

    def _superadas_vista(self, res: dict | None) -> list[dict]:
        """Niveles superados visibles: [] con el toggle apagado; si no, los del calculo y los del historial del ticker
        (la lista del historial ya leida por ``_pintar_historial`` si es del mismo ticker)."""
        sw = getattr(self, "sw_sup", None)
        if res is None or (sw is not None and not sw.value):
            return []
        lista = self.hist_lista if (getattr(self, "_hist_firma", None) or (None,))[0] == res.get("ticker") else None
        if lista is None:
            try:
                lista = hist.almacen_por_defecto().listar(res.get("ticker") or "")
            except Exception:  # noqa: BLE001
                lista = []
        return zonas_superadas_vista(res, lista)

    def _pintar_grafico(self, res: dict | None, zonas: list[dict], anclas: list[dict] | None, sub: str | None,
                        vj: dict | None = None, superadas: list[dict] | None = None) -> None:
        """Actualiza el grafico Lightweight Charts sin recrearlo: las velas/perfil/marcadores solo se reenvian si cambia el
        ticker o los datos; zonas, anclas, seleccion, precio y valor justo viajan siempre (payload pequeno)."""
        res = res or {}
        ticker = res.get("ticker") or self.ticker or "-"
        anios = self.anios_velas if self.anios_velas is not None else anios_velas_defecto()
        reg_sem = res.get("regimen_semanal") or []
        huella = huella_datos(ticker, res.get("df"), res.get("form4"), res.get("r13f"), anios) + (
            len(reg_sem), reg_sem[-1].get("fecha") if reg_sem else None)
        enviar = huella != self._grafico_huella or self.grafico_datos is None
        if enviar:
            self.grafico_datos = datos_grafico(res.get("df"), ticker, res.get("form4"), res.get("r13f"), anios,
                                               regimen_semanal=reg_sem)
            self._grafico_huella = huella
        self.grafico_overlays = overlays_grafico(self.grafico_datos, ticker, zonas, res.get("precio_actual"), anclas,
                                                 self.nivel_sel, sub, vj,
                                                 regimen=bool(getattr(self, "sw_reg", None) is None or self.sw_reg.value),
                                                 vj_hist=self._linea_hist(vj), superadas=superadas)
        if not self._analisis_visible():   # contenedor fuera del DOM: se envia al volver a Analisis (_grafico_reaplicar)
            self._grafico_pendiente = True
            return
        self._grafico_pendiente = False
        self._grafico_js(js_actualizar(self.grafico_id, tema_grafico(), self.grafico_datos if enviar else None,
                                       self.grafico_overlays))

    def _linea_hist(self, vj: dict | None) -> dict | None:
        """Payload de la linea historica si «Mostrar Valor Justo» y «Valor justo historico» estan activos y la serie
        pintada es del ticker y metodo vigentes; el punto final no repite etiqueta si ya esta la linea horizontal."""
        if not (getattr(self, "sw_vj", None) and self.sw_vj.value and getattr(self, "sw_vj_hist", None)
                and self.sw_vj_hist.value):
            return None
        if not self.vj_serie or self._vj_serie_ticker != (self.ticker, self.vj_metodo_efectivo):
            return None
        return linea_vj_historica(self.vj_serie, self.grafico_datos, etiqueta_ultimo=vj is None,
                                  metodo=self.vj_metodo_efectivo)

    def _grafico_js(self, codigo: str) -> None:
        """Unico punto que habla con el navegador (los tests lo sustituyen); se encola hasta que el cliente conecte."""
        self.ultimo_js_grafico = codigo
        try:
            self.grafico.client.run_javascript(codigo)
        except RuntimeError:   # sin bucle de eventos (pruebas unitarias sin servidor) o cliente ya eliminado: nada que pintar
            pass

    def _pintar_regimen(self, res: dict | None) -> None:
        """Chip de regimen (color por etapa) con RS, pendiente y distancia a la SMA30, semanas y confianza heuristica."""
        rr = resumen_regimen((res or {}).get("regimen")) if res else resumen_regimen(None)
        if res is None:
            rr = {**rr, "texto": "n/d", "tooltip": "Pulsa Analizar o «Calcular valor justo» para obtener el régimen."}
        self.reg_chip.classes(remove="etapa-1 etapa-2 etapa-3 etapa-4 etapa-nd", add=rr["clase"])
        self.reg_chip.text = rr["texto"]
        self.reg_chip.props(f"data-etapa={rr['etapa'] if rr['etapa'] is not None else 'nd'}")
        self.reg_tip.text = rr["tooltip"] or ""
        self.reg_lineas.clear()
        with self.reg_lineas:
            for linea in rr["lineas"]:
                self.ui.label(linea).classes("text-caption txt-muted").style("white-space: normal")
        self.reg_trans.text = rr["transicion"] or ""
        sem = ((res or {}).get("regimen") or {}).get("semanas_en_etapa")
        self.heroe_sub["regimen"].text = " · ".join(
            ([] if rr["rs"] is None else [f"{'mejor' if rr['rs'] >= 0 else 'peor'} que el mercado (RS {_es(rr['rs'], 1)})"])
            + ([] if sem is None else [f"{sem} semana{'s' if sem != 1 else ''}"]))

    def _pintar_confluente(self) -> None:
        """Bloque «Modelo confluente»: pilares, lectura en una linea y nota de validacion (siempre visible)."""
        if not hasattr(self, "conf_val"):
            return
        res = CACHE.get(self.ticker or "")
        nota = nota_validacion_regimen()
        self.conf_nota.text, self.conf_h4b.text = nota["texto"], nota["h4b"]
        self.nota_breve.text = nota["breve"] + " Ver detalle"
        if res is None:
            for k in self.conf_val:
                self.conf_val[k].text = "n/d"
            self.btn_conf_vj.visible = False
            self.conf_lectura.text = ""
            return
        vj = self.vj_agg if (self.vj_ticker == self.ticker and self.vj_agg) else None
        pil = pilares_confluentes(res, getattr(self, "_zonas_vista", None) or [], vj)
        rr = pil["regimen"]
        self.conf_val["regimen"].text = (rr["texto"] + ("" if rr["rs"] is None else
                                                        f" · RS {rr['rs']:+.1f}".replace(".", ",")))
        self.conf_val["nivel"].text = pil["nivel"]["texto"] if pil["nivel"] else "Sin zonas bajo el precio"
        if pil["valoracion"]:
            self.conf_val["valoracion"].text = pil["valoracion"]["texto"]
            self.btn_conf_vj.visible = False
        else:
            en_curso = self.ocupado and self.calculando == self.ticker
            self.conf_val["valoracion"].text = "Calculando…" if en_curso else "Sin calcular"
            self.btn_conf_vj.visible = not en_curso
            self.btn_conf_vj.text = f"Calcular valor justo de {self.ticker}" if self.ticker else "Calcular valor justo"
        self.conf_lectura.text = "Lectura: " + pil["lectura"]
        n, v = pil["nivel"], pil["valoracion"]
        self.heroe["compra"].text = f"${n['r_inf']:,.2f} – ${n['r_sup']:,.2f}" if n else "Sin nivel cercano"
        self.heroe_sub["compra"].text = (f"N{n['nivel']} · {_pct_corto(n['dist_pct'])} desde el precio" if n else
                                         "Nada entre el precio y un 30 % por debajo")
        self.heroe["valor"].text = f"${v['fair']:,.2f}" if v else self.conf_val["valoracion"].text
        self.heroe_sub["valor"].text = f"{_pct_corto(v['upside_pct'])} de potencial" if v else ""
        self.heroe["valor"].classes(remove="txt-ok txt-error", add="" if not v else "txt-ok" if v["upside_pct"] >= 0 else "txt-error")
        self.pilares = pil

    # ---- resultados persistidos e historial (src/reporting/historial.py)
    def _resultado_reutilizable(self, t: str, params: dict) -> dict | None:
        """Resultado en memoria o en disco del ticker si sigue vigente para ``params`` (regla de ``Politica``); si no, None."""
        res = CACHE.get(t) or self._cargar_guardado(t)
        if res is None or res.get("precio_actual") is None:
            return None
        return res if frescura_resultado(res, params)[0] else None

    def _cargar_guardado(self, t: str | None) -> dict | None:
        """Si el ticker no esta en memoria, carga al instante su ultimo resultado guardado en disco (local/instalada)."""
        t = validar_ticker(t)
        if t is None or t in CACHE or t in self._hist_intentado:
            return CACHE.get(t or "")
        self._hist_intentado.add(t)
        res, _resumen = cargar_resultado_guardado(t)
        if res is not None:
            CACHE[t] = res
        return res

    def _pintar_calculado(self, res: dict | None) -> tuple[bool, str] | None:
        """Rotulo "Calculado el ..." + boton Actualizar; devuelve (fresco, motivo) o None si no hay calculo fechado."""
        if not hasattr(self, "lbl_calculado"):
            return None
        if not res or not res.get("calculado_en"):
            self.lbl_calculado.text = ""
            self.btn_actualizar.visible = bool(res)
            return None
        fresco, motivo = frescura_resultado(res)
        self.lbl_calculado.text = texto_calculado(res, fresco, motivo)
        self.lbl_calculado.classes(replace="text-caption ellipsis " + ("txt-muted" if fresco else "txt-aviso"))
        self.btn_actualizar.visible = True
        self.btn_actualizar.set_enabled(not self.ocupado)
        return fresco, motivo

    def _quizas_auto_recalcular(self, res: dict | None, estado: tuple[bool, str] | None) -> None:
        """Recalcula solo si el resultado mostrado esta desactualizado (regla configurable en ``Politica``), una vez por
        calculo y ticker en esta pagina; nunca mientras otro calculo esta en curso ni sin bucle de eventos."""
        if not res or estado is None or estado[0] or self.ocupado:
            return
        clave = (self.ticker, res.get("calculado_en"))
        if clave in self._hist_auto or not cres.cargar_politica().auto_recalcular:
            return
        self._hist_auto.add(clave)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        from nicegui import background_tasks
        background_tasks.create(self._auto_recalcular(), name="auto-recalcular")

    async def _auto_recalcular(self) -> None:
        try:
            with self._ctx_tareas:            # una tarea en segundo plano no hereda el contexto de UI del cliente
                await self.actualizar(automatico=True)
        except (RuntimeError, KeyError):      # cliente cerrado
            pass

    async def actualizar(self, automatico: bool = False) -> None:
        """Boton «Actualizar»: rehace el calculo del tipo mostrado (completo -> Analizar; rapido -> valor justo)."""
        res = CACHE.get(self.ticker or "") or {}
        p = res.get("parametros_calculo") or {}
        if automatico:
            self.ui.notify(f"{self.ticker}: el cálculo guardado está desactualizado; recalculando…", type="info")
        t = self.ticker
        if res and p and cres.tipo_de(p) == "rapido" and not p.get("backtest") and not p.get("sec"):
            CACHE.pop(t, None)        # el rapido nuevo no debe fusionarse con el guardado (precios nuevos)
            try:
                await self.calcular_valor_justo()
            finally:
                if t and CACHE.get(t) is None:
                    CACHE[t] = res    # fallo: se conserva el anterior
        else:
            await self.recalcular()

    async def _guardar_historial(self, t: str, res: dict, parametros: dict) -> None:
        """Guarda en un hilo (ficha PNG + JSON + pesados) y repinta el historial si el ticker sigue a la vista."""
        esc_ip = None
        if self._vj_ip_ultimo and self._vj_ip_ultimo[0][0] == t and self.vj_metodo_efectivo == "ip" \
                and self.vj_ip_activos is None:
            esc_ip = self._vj_ip_ultimo[1]        # el IP ya calculado en la pestana (supuestos por defecto)
        r = await asyncio.to_thread(guardar_en_historial, res, parametros, esc_ip)
        if r is not None and t == self.ticker:
            try:
                self._pintar_historial(forzar=True)
            except (RuntimeError, KeyError):   # cliente cerrado
                pass

    def _programar_guardado(self, t: str, parametros: dict) -> None:
        res = CACHE.get(t)
        if res is None:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:                   # sin bucle (pruebas): en linea
            guardar_en_historial(res, parametros)
            self._pintar_historial(forzar=True)
            return
        from nicegui import background_tasks
        background_tasks.create(self._guardar_historial(t, res, parametros), name="guardar-historial")

    def _pintar_historial(self, forzar: bool = False) -> None:
        if not hasattr(self, "hist_cont"):
            return
        alm = hist.almacen_por_defecto()
        lista = alm.listar(self.ticker) if self.ticker else []
        firma = (self.ticker, tuple((r["id"], r.get("tiene_pesado")) for r in lista))
        if firma == self._hist_firma and not forzar:
            return
        self._hist_firma = firma
        self.hist_lista = lista
        self._hist_pintado = None
        self._pintar_lateral()
        if not lista:
            self.lbl_hist.text = ("Aún no hay cálculos guardados de este ticker." if self.ticker else "")
            if not alm.en_disco:
                self.lbl_hist.text += " En la nube el historial es mínimo y solo en memoria."
        else:
            self.lbl_hist.text = (f"{len(lista)} cálculo{'s' if len(lista) != 1 else ''} guardado"
                                  f"{'s' if len(lista) != 1 else ''} · clic en una ficha para verla en grande")
        if self._pestana() == "historial":     # las miniaturas (PNG en base64) solo se envian si se van a ver
            self._pintar_fichas()

    def _pintar_fichas(self) -> None:
        """Fichas de la pestana Historial para ``self.hist_lista`` (una vez por lista)."""
        if self._hist_pintado == self._hist_firma:
            return
        self._hist_pintado = self._hist_firma
        alm, lista = hist.almacen_por_defecto(), self.hist_lista
        self.hist_cont.clear()
        with self.hist_cont:
            for r in lista:
                d = tarjeta_historial(r)
                with self.ui.card().classes("p-2 gap-1 cursor-pointer").style("width: 250px") \
                        .props(f"data-hist-id={d['id']}").on("click", lambda _e, i=d["id"]: self.abrir_historial(i)):
                    mini = alm.leer_png(self.ticker, d["id"], mini=True) if d["tiene_png"] else None
                    if mini:
                        self.ui.image(cres.png_data_url(mini)).style("width: 100%; border-radius: 4px") \
                            .props("data-hist=miniatura")
                    self.ui.label(f"{d['fecha']} · {d['tipo']}").classes("text-body2").style("font-weight:600")
                    self.ui.label(f"Precio {d['precio']} · {d['etapa']}").classes("text-caption")
                    self.ui.label(f"VJ IP {d['vj_ip']} ({d['up_ip']}) · propio {d['vj_propio']} ({d['up_propio']})") \
                        .classes("text-caption")
                    self.ui.label(d["zonas"]).classes("text-caption txt-muted").style("white-space: normal")

    def abrir_historial(self, id_: str) -> None:
        """Ficha grande + cifras clave + comparacion con el calculo mas reciente del ticker."""
        alm = hist.almacen_por_defecto()
        lista = getattr(self, "hist_lista", None) or alm.listar(self.ticker or "")
        r = next((x for x in lista if x["id"] == id_), None)
        if r is None:
            return
        d = tarjeta_historial(r)
        self.dlg_hist_titulo.text = f"{self.ticker} · {d['fecha']} · {d['tipo']}"
        png = alm.leer_png(self.ticker, id_)
        self.dlg_hist_img.set_source(cres.png_data_url(png) or "")
        self.dlg_hist_img.visible = bool(png)
        self.dlg_hist_cifras.clear()
        with self.dlg_hist_cifras:
            for txt in (f"Precio {d['precio']} · {d['etapa']}",
                        f"Valor justo InvestingPro {d['vj_ip']} ({d['up_ip']}) · motor propio {d['vj_propio']} "
                        f"({d['up_propio']})", d["zonas"],
                        f"Versión {r.get('version', 'n/d')} · parámetros {json.dumps(r.get('parametros') or {})}"):
                self.ui.label(txt).classes("text-caption").style("white-space: normal")
        self.dlg_hist_comp.clear()
        actual = lista[0] if lista else None
        if actual is not None and actual["id"] != id_:
            with self.dlg_hist_comp:
                self.ui.label(f"Cambio hasta el cálculo más reciente ({hist.fecha_legible(actual.get('calculado_en'))}):") \
                    .classes("text-caption").style("font-weight:600")
                for linea in lineas_comparacion(r, actual):
                    self.ui.label(linea).classes("text-caption")
        self.dlg_hist.open()

    def abrir_espacio(self) -> None:
        alm = hist.almacen_por_defecto()
        uso = alm.uso()
        externas = hist.caches_externas() if alm.en_disco else None
        self.esp_tabla.clear()
        with self.esp_tabla:
            for concepto, tam in filas_uso_disco(uso, externas):
                with self.ui.row().classes("w-full justify-between no-wrap gap-4"):
                    self.ui.label(concepto).classes("text-caption")
                    self.ui.label(tam).classes("text-caption").style("font-weight:600")
        pol = cres.cargar_politica() if alm.en_disco else None
        self.esp_nota.text = ("En la nube no se guarda nada en disco." if pol is None else
                              f"Política: cálculos detallados durante {pol.dias_pesados} días y los últimos "
                              f"{pol.max_pesados_por_ticker} por ticker; límite {pol.limite_mb:g} MB (se purga lo más "
                              f"antiguo). Las fichas PNG y los resúmenes se conservan siempre. Configurable en "
                              f"{os.path.join(userdata.directorio_datos(), cres.ARCHIVO_CONFIG)}. Ubicación: {uso['ruta']}")
        self.dlg_espacio.open()

    def liberar_espacio(self, que: str) -> int:
        alm = hist.almacen_por_defecto()
        if que == "cache":
            n = alm.purgar(pesados=False, cache=True)
        elif que == "todo":
            n = alm.purgar(pesados=True, fichas=True)
        else:
            n = alm.purgar(pesados=True)
        self._hist_intentado.clear()
        self.ui.notify(f"Liberados {hist.mb(n)}.", type="positive")
        self._pintar_historial(forzar=True)
        self.abrir_espacio()
        return n

    def _tarjetas(self, res: dict | None, zonas: list[dict]) -> None:
        self._pintar_regimen(res)
        self.avisos.clear()
        if res is None:
            for k in self.tarj:
                self.tarj[k].text = "n/d"
            self.tarj_cob.text = ""
            self.tarj_excl.text = ""
            self.lbl_bt.text = texto_alcance_backtest({})
            self.btn_avisos.visible = False
            with self.avisos:
                self.ui.label(f"{self.ticker}: pulsa Analizar para analizarlo." if self.ticker
                              else "Elige un ticker y pulsa Analizar.").classes("txt-muted")
            return
        d = resumen_tarjetas(res, zonas)
        self.tarj["precio"].text = _fmt(d["precio"], "${:,.2f}")
        self.tarj["confluencia"].text = _fmt(d["confluencia"]) + "/100"
        self.tarj["confiabilidad"].text = _fmt(d["confiabilidad"]) + ("" if d["confiabilidad"] is None else "/100")
        self.barra_conf.value = (d["confiabilidad"] or 0.0) / 100.0
        cob = d["cobertura"]
        self.tarj_cob.text = "" if cob is None else f"cobertura {cob * 100:.0f} %"
        self.senal_nota.text = ("provisional: faltan la SEC y el backtest" if res.get("calculo_rapido") or
                                (cob is not None and cob < COBERTURA_PROVISIONAL) else "")
        self.tarj["confiabilidad"].style(f"opacity: {0.6 if self.senal_nota.text else 1}")
        n_av = len(d["avisos"]) + len(d["errores"])
        self.btn_avisos.visible = bool(n_av or d["earnings"])
        self.btn_avisos.text = f"{n_av} aviso{'s' if n_av != 1 else ''}" if n_av else "Próximo reporte"
        self.btn_avisos.classes(remove="txt-error txt-aviso btn-claro",
                                add="txt-error" if d["errores"] else "txt-aviso" if n_av else "btn-claro")
        self.tarj_excl.text = f"sin dato: {', '.join(d['sin_dato'])}" if d["sin_dato"] else ""
        self.tarj["promedio"].text = _fmt(d["precio_promedio"], "${:,.2f}")
        self.lbl_bt.text = d["alcance_backtest"]
        with self.avisos:
            for a in d["avisos"]:
                fuerte = "ALERTA" in a or a in d["avisos_datos"]
                self.ui.label(a).classes("txt-aviso text-caption" if fuerte else "txt-muted text-caption")
            if d["earnings"] and not d["earnings_alerta"]:
                self.ui.label(d["earnings"]).classes("txt-muted text-caption")
            for e in d["errores"]:
                self.ui.label(e).classes("txt-error text-caption")
            if not (d["avisos"] or d["errores"] or d["earnings"]):
                self.ui.label("Sin avisos.").classes("txt-muted text-caption")


def _fmt(v: float | None, f: str = "{:.1f}") -> str:
    return "n/d" if v is None else f.format(v)


def pagina() -> None:
    """Pagina raiz: construye la UI de un cliente (se pasa como ``root`` a ``ui.run``)."""
    Vista().construir()


def config_ejecucion(env: dict | None = None, pywebview_ok: bool | None = None) -> dict:
    """Argumentos de ``ui.run`` segun el entorno (funcion pura, testeable).

    Nube (variable PORT): servidor 0.0.0.0, sin ventana nativa. Local: 127.0.0.1 y ventana nativa (pywebview) si esta
    disponible; si no, cae al navegador. ``APP_UI_NATIVE=0`` fuerza navegador; ``APP_UI_SHOW=0`` no lo abre.
    """
    env = os.environ if env is None else env
    nube = "PORT" in env
    nativo = not nube and env.get("APP_UI_NATIVE", "1") != "0"
    if nativo:
        if pywebview_ok is None:
            try:
                import webview  # noqa: F401
                pywebview_ok = True
            except Exception:  # noqa: BLE001  (ImportError o fallo del backend GUI)
                pywebview_ok = False
        if not pywebview_ok:
            print("[aviso] pywebview no esta disponible: se abre en el navegador (pip install pywebview para la "
                  "ventana nativa).")
            nativo = False
    cfg = dict(host="0.0.0.0" if nube else "127.0.0.1", port=int(env.get("PORT") or env.get("APP_UI_PORT") or 8080),
               native=nativo, reload=False,
               title="Niveles de Compra Institucional", dark=True)
    if nativo:
        cfg["window_size"] = (1440, 900)  # ojo: en ui.run, window_size ya activa native; solo se pasa si es nativo
    else:
        cfg["show"] = not nube and env.get("APP_UI_SHOW", "1") != "0"
    return cfg


MODULOS_PRECARGA = ("src.validation.scoring", "src.levels.valuation_floors", "src.levels.fair_value_ip",
                    "src.validation.backtest_ranges", "src.levels.regimen")
MODULOS_PRECARGA_NUBE = MODULOS_PRECARGA + ("src.data.sec_edgar", "src.data.stock_act")   # en local solo los usa el hijo


def precargar_modulos(modulos=None) -> None:
    """Importa en segundo plano los modulos que la UI carga de forma perezosa, para que la primera pagina no los pague.
    En local, edgartools y el STOCK Act (~35 MB) quedan fuera: el analisis corre en el proceso de calculo."""
    import importlib
    if modulos is None:
        modulos = MODULOS_PRECARGA_NUBE if userdata.en_nube() else MODULOS_PRECARGA
    for m in modulos:
        try:
            importlib.import_module(m)
        except Exception:  # noqa: BLE001  (si falla, se importara (y fallara con su mensaje) al usarse)
            pass


NOMBRE_INSTANCIA = "niveles-compra-institucional"


@app.post("/mostrar")
def mostrar_ventana() -> dict:
    """La llama una segunda apertura de la app: trae al frente la ventana que ya existe (ver ``otra_instancia``)."""
    w = app.native.main_window
    if w is not None:
        try:
            w.restore()
            w.show()
        except Exception:  # noqa: BLE001  (traerla al frente es cortesia: la app sigue abierta igual)
            pass
    return {"app": NOMBRE_INSTANCIA}


def otra_instancia(puerto: int, timeout: float = 1.5) -> bool:
    """True si en ``puerto`` ya responde esta misma app (y le pide que muestre su ventana)."""
    import urllib.request
    try:
        pet = urllib.request.Request(f"http://127.0.0.1:{puerto}/mostrar", data=b"", method="POST")
        with urllib.request.urlopen(pet, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8")).get("app") == NOMBRE_INSTANCIA
    except Exception:  # noqa: BLE001  (nadie escucha, u otro programa)
        return False


def puerto_disponible(preferido: int, host: str = "127.0.0.1") -> int:
    """``preferido`` si esta libre; si lo usa otro programa, uno libre cualquiera (antes la app se cerraba sin avisar)."""
    import socket
    for p in (preferido, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, p))
                return s.getsockname()[1]
            except OSError:
                continue
    return preferido


def ejecutar() -> None:
    import multiprocessing
    import threading
    from nicegui import ui
    cfg = config_ejecucion()
    if cfg["host"] == "127.0.0.1" and multiprocessing.current_process().name == "MainProcess":
        if cfg["native"] and otra_instancia(cfg["port"]):
            print("La app ya estaba abierta: se muestra su ventana.")
            return
        cfg["port"] = puerto_disponible(cfg["port"])
    app.on_startup(lambda: threading.Thread(target=precargar_modulos, name="precarga", daemon=True).start())
    ui.run(pagina, **cfg)


def autotest_empaquetado(ruta_salida: str, dir_tmp: str | None = None) -> bool:
    """Autodiagnostico del ejecutable (``NIVELES_AUTOTEST=<ruta.json>``): importa las dependencias que se cargan de
    forma perezosa, dibuja y guarda un PNG con matplotlib (backend Agg), comprueba recursos y rutas de escritura y
    escribe un JSON ``{"ok", "modo", "version", "checks": {nombre: "ok" | error}}``. No abre ventana ni servidor."""
    import importlib
    import tempfile
    import traceback
    checks: dict[str, str] = {}

    def chequear(nombre: str, fn) -> None:
        try:
            r = fn()
            checks[nombre] = "ok" if r is None else f"ok: {r}"
        except Exception:  # noqa: BLE001
            checks[nombre] = "ERROR: " + traceback.format_exc(limit=3)[-600:]

    def _matplotlib():
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        d = dir_tmp or tempfile.mkdtemp(prefix="niveles_autotest_")
        fig, ax = plt.subplots(figsize=(3, 2))
        ax.plot([1, 2, 3], [1, 4, 9])
        ax.set_title("autotest")
        ruta = os.path.join(d, "autotest.png")
        fig.savefig(ruta, dpi=50)
        plt.close(fig)
        assert os.path.getsize(ruta) > 100
        return f"{matplotlib.get_backend()} {os.path.getsize(ruta)} B"

    def _senal():
        import numpy as np
        from src.levels.senal import find_peaks, gaussian_filter1d
        x = gaussian_filter1d(np.array([0.0] * 10 + [9.0] + [0.0] * 10), 2.0)
        assert find_peaks(x, 0.1)[0].tolist() == [10]

    def _recursos():
        faltan = [p for p in (RUTA_WATCHLIST, RUTA_METODOLOGIA, RUTA_RESULTADOS_REGIMEN,
                              os.path.join(DIR_STATIC, "charts", "grafico_analisis.js"),
                              userdata.recurso("src", "validation", "pesos_calibrados.json")) if not os.path.isfile(p)]
        assert not faltan, faltan

    def _certificados():
        import certifi
        assert os.path.isfile(certifi.where()), certifi.where()

    for mod in ("main", "src.data.sec_edgar", "src.data.market_data", "src.data.stock_act", "src.levels.volume_liquidity",
                "src.levels.valuation_floors", "src.levels.fair_value_ip", "src.levels.regimen",
                "src.validation.backtest_ranges", "src.validation.scoring", "src.reporting.charts",
                "src.reporting.exporter", "smartmoneyconcepts", "edgar", "yfinance", "curl_cffi", "nicegui.run"):
        chequear("import " + mod, lambda m=mod: importlib.import_module(m) and None)
    chequear("webview", lambda: importlib.import_module("webview") and None)
    chequear("matplotlib Agg savefig", _matplotlib)
    chequear("perfil de volumen (senal)", _senal)
    chequear("recursos", _recursos)
    chequear("certificados", _certificados)
    from src.__version__ import __version__
    rutas = {"datos": userdata.directorio_datos(), "cache": userdata.directorio_cache(),
             "raiz_recursos": userdata.raiz_recursos(), "nicegui_storage": os.environ.get("NICEGUI_STORAGE_PATH")}
    ok = all(v.startswith("ok") for v in checks.values())
    with open(ruta_salida, "w", encoding="utf-8") as f:
        json.dump({"ok": ok, "modo": userdata.modo_empaquetado(), "version": __version__, "rutas": rutas,
                   "checks": checks}, f, ensure_ascii=False, indent=1)
    return ok


def principal() -> None:
    """Punto de entrada (lo llama ``lanzador.py`` y ``python app_ui.py``): autodiagnostico o la app."""
    if os.environ.get("NIVELES_AUTOTEST"):
        sys.exit(0 if autotest_empaquetado(os.environ["NIVELES_AUTOTEST"]) else 1)
    ejecutar()


if __name__ in {"__main__", "__mp_main__"}:
    import multiprocessing
    multiprocessing.freeze_support()  # NiceGUI nativo y run.cpu_bound usan multiprocessing (spawn): imprescindible empaquetado
    if __name__ == "__main__":
        principal()
    else:
        ejecutar()  # proceso hijo: ui.run detecta que no es el proceso principal y no arranca otro servidor
