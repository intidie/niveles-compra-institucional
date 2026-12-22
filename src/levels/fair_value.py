"""Valor justo por bateria de 15 modelos (DCF, multiplos, dividendos, valor) en dos ESCENARIOS: Medio y Pesimista.

AVISO HONESTO: la metodologia de InvestingPro es propietaria. Esto es una implementacion PROPIA "estilo" InvestingPro
(misma familia de modelos y misma idea de consolidar en un unico valor justo), NO replica sus cifras. Es un valor
estimado por modelos con supuestos explicitos; no es un precio objetivo, ni una prediccion, ni asesoria financiera.
Los parametros de los dos escenarios (WACC, g∞, topes, compresion de multiplos...) son SUPUESTOS DE ESCENARIO fijados
de antemano, no predicciones. Solo existen "medio" y "pesimista". Es ADITIVO: no modifica ni sustituye los niveles
tecnicos de compra ni los pisos de ``valuation_floors``.

Flujo
-----
1. ``extraer_entradas(ticker, tk_obj, df, info, facts=None, modo=None, anios=None, rf=None)`` arma UNA vez un
   ``EntradasValoracion`` (liviano, serializable con ``to_dict``) reutilizando los helpers XBRL de ``valuation_floors``.
   ``modo="local"`` (por defecto sin variable PORT): hasta ``ANIOS_LOCAL`` = 10 anios fiscales + TTM y cache SQLite en disco
   (``src/reporting/cache_local.py``). ``modo="nube"`` (variable PORT): ``ANIOS_NUBE`` = 3 anios, sin cache en disco y
   ``gc.collect()`` al terminar. Consulta ^TNX para la Rf (cache 24 h, respaldo 4.25 %). Dato faltante = None, nunca 0.
2. ``calcular_escenarios(entradas, params, modelos_activos, margen_seguridad)`` (funcion pura, sin red: mover sliders
   es instantaneo) devuelve ``{"medio", "pesimista", "modelos", "supuestos", ...}``. ``calcular_modelos(e, p, escenario)``
   y ``agregar_valor_justo`` siguen disponibles (escenario Medio por defecto).
3. ``serie_valor_justo_historica(entradas, df, ...)``: curva historica del Valor Justo Medio con 6 bandas (+-10/20/30 %)
   y proyeccion ilustrativa de 12 meses (ver su docstring: PIT, suavizado causal, ancla y limites).

Parametros por escenario (constantes con nombre al inicio del modulo)
---------------------------------------------------------------------
* Rf = ^TNX (/100, valido 0.5-12 %; respaldo 4.25 %); ERP 4.5 %; beta de Blume = 2/3*beta_raw + 1/3;
  ke = Rf + beta*ERP; kd despues de impuestos = kd*(1-t); pesos E/(D+E) y D/(D+E) reales.
* WACC Medio = clip(WACC, 8.0 %, 11.5 %). WACC Pesimista = max(WACC Medio vigente + 200 pb, 12.5 %).
* g∞: 3.5 % Medio / 2.5 % Pesimista (el Pesimista nunca supera al Medio vigente). El DCF exige WACC - g∞ >= 2.5 pp.
* DCF explicito de 10 anios (``dcf_10y_*``; los ids ``dcf_5y_*`` son la variante corta del MISMO motor con el valor
  terminal en el anio 5) en 2 etapas con convencion de MITAD DE ANIO ``DF_t = (1+WACC)^-(t-0.5)``:
  etapa 1 (anios 1-3) crece ``FRACCION_CRECIMIENTO`` = 65 % del crecimiento fundamental, topado a 42 % (Medio) / 15 %
  (Pesimista); etapa 2 (anios 4..N) decae linealmente hasta g∞ y los margenes convergen linealmente a la mediana
  recortada historica de 3-5 anios (FCF/Ingresos en el DCF por ingresos; FCFF/EBITDA en el de EBITDA, con tope de
  margen 55 % / 30 % de ingresos). El DCF de FCF crece el FCF con la misma trayectoria (sin tope de margen). Flujo
  ciclico => base = media de 5 anios y crecimiento = g∞. FCFF = FCF + intereses*(1-t).
  VALOR TERMINAL: ``TV_N = FCF_N*(1+g∞)/(WACC-g∞)`` se descuenta con el MISMO factor del ultimo flujo explicito,
  ``DF_{N-0.5}`` (9.5 con N = 10): como los flujos de la perpetuidad llegan a mitad de cada anio, su valor en t = N es
  ``TV_N*(1+WACC)^0.5``; descontar a t = N subvaluaria el terminal en un factor (1+WACC)^0.5 (eso solo es correcto con
  un multiplo de salida). Valor por accion = (VP + caja - deuda) / acciones diluidas.
* Crecimiento fundamental = mezcla renormalizada (sobre lo disponible) de ``PESO_CAGR`` 50 % (CAGR winsorizado a 3Y y 5Y:
  variaciones anuales recortadas a [-50 %, +100 %] y, con >= 4, winsorizadas a los percentiles 10/90 y COMPUESTAS
  geometricamente), ``PESO_MOMENTUM`` 20 % (variacion YoY del TTM) y ``PESO_FORWARD`` 30 % (yfinance ``revenueGrowth`` para
  ingresos; ``forwardEps/trailingEps - 1`` o ``earningsGrowth`` para beneficios). Sin datos no se inventa 0: g∞.
* Multiplos (P/E, EV/EBITDA, EV/Ingresos, P/B, P/FCF): MEDIANA RECORTADA de los multiplos propios (precio a +45 dias del
  cierre, PIT) acotada a ``RANGOS_MULTIPLOS``, mezclada 70 % propio + 30 % benchmark sectorial (``BENCHMARK_SECTORIAL``,
  APROXIMACION fijada a mano, fecha ``BENCHMARK_FECHA``; sin sector en la tabla solo el propio). Pesimista: -15 %.
* DDM (Gordon con ke del escenario), EPV (Greenwald: se EXCLUYE en el Medio si los ingresos crecen > 20 %; en el
  Pesimista se incluye como piso de crecimiento cero), Graham, Lynch (tope de crecimiento 25 % Medio / 15 % Pesimista).

Consolidacion (``agregar_valor_justo``): filtra por modelos activos -> descarta no aplicables o <= 0 -> IQR (>= 4 validos;
ancho minimo ``IQR_PISO_REL``*mediana) -> promedio IGUALANDO FAMILIAS (1/3 DCF + 1/3 Multiplos + 1/3 Valor/Dividendos;
se renormaliza si una familia no tiene modelos). CAMBIO respecto de la version anterior: antes era el promedio simple.
Promedio simple, mediana, CV e incertidumbre (Baja/Media/Alta, con degradacion por pocas familias) se conservan como
informacion complementaria. ``complementarias`` y ``dcf_inverso`` (escenario Medio) siguen disponibles.

Ronda ADR / forward / ponderacion (cambios respecto de la ronda anterior)
-------------------------------------------------------------------------
* ADR (moneda de reporte != cotizacion): ``obtener_fx`` (yfinance ``{rep}{cot}=X``, cache 24 h, valida rango; ``validar_fx`` verifica
  la direccion con marketCap/(netIncomeToCommon*FX) ~ trailingPE). Todo importe monetario (XBRL por ``unit``, ``info``, ``hist_*``,
  ``serie_ttm``) se convierte con el FX VIGENTE unico (tambien los historicos: los multiplos historicos usan el FX actual; si la
  moneda local se aprecio/deprecio mucho el multiplo pasado queda sesgado). Sin FX: "No aplica: moneda de reporte != cotizacion".
  Ratio ADR = acciones de los estados / (marketCap/precio); entero >= 2 (a +-6 %) => ese ratio (TSM 5:1) y EPS/acciones pasan a
  unidades de ADR; ~1 => 1:1; otro => 1 con aviso. Los estados ANUALES de los 20-F (us-gaap o IFRS) alimentan historia y multiplos
  (``_extraer_xbrl_anual``); el LTM sale de ``info`` x FX. En IFRS sin etiquetas de deuda no hay multiplos EV historicos.
* P/E con forward EPS (``_peso_forward``): el peso del P/E sobre ``forwardEps`` depende de r = trailing/forward de yfinance
  (0 con r >= 0.55; 1 con r <= 0.35): es una MEZCLA de dos valoraciones (EPS forward descontado un anio a ke x min(multiplo,
  benchmark sectorial)) para no pagar el crecimiento dos veces ni aplicar un multiplo GAAP historico a un EPS no-GAAP.
* ``ev_ocf`` (EV/OCF, familia Multiplos, al final de ``MODELOS``): (OCF x multiplo + caja - deuda)/acciones; mismas reglas que los demas.
* Consolidacion: pesos de familia ~ min(n_f, 9)^0.5 con piso 10 % (``pesos_familias_dinamicos``), n_f = modelos usados tras el IQR.
* Contrato UI: ``min_52s``, ``max_52s``, ``analistas_*``, ``eps_forward``, ``fx_*``, ``ratio_adr`` en ``EntradasValoracion``;
  ``rango_modelos`` y ``piso_pesimista`` en ``calcular_escenarios``.

Ronda de perfiles (WACC de mercado, consenso, multiplo de salida, enrutador)
----------------------------------------------------------------------------
* WACC CAPM: Rf = ^TNX (respaldo 4.2 %), beta de Blume acotada a [0.65, 1.85], ERP 4.75 %, ke = Rf + beta*ERP; WACC Medio en
  [7.0 %, 13.5 %]; Pesimista = Medio + 200 pb con minimo 11 % (con el Medio desde 7 % un minimo de 12.5 % seria > 5 pp). g∞ Medio 3.0 %.
* Consenso forward (yfinance ``revenue_estimate``/``earnings_estimate``, 0y y +1y; cache 6 h en disco solo en local): los anios 1-2
  del DCF usan el consenso y luego convergen linealmente a g∞ (Pesimista: consenso x 65 %, tope 15 %). Sin consenso, el crecimiento
  fundamental. El FCF y el margen FCF/Ingresos ya son netos de capex (no se resta de nuevo); el DCF por EBITDA lo resta una vez.
* DCF con multiplo de salida (``dcf_5y_ebitda_exit``, ``dcf_10y_ebitda_exit``, ``dcf_10y_revenue_exit``): TV = metrica_N x M descontado
  al FINAL del anio N (venta en N; Gordon va en N-0.5). M = 0.5 x multiplo normalizado (empresa+sector) + 0.5 x multiplo implicito de
  Gordon, acotado a [8x, 28x] (EBITDA) o [0.5x, 15x] (ingresos).
* ``perfil_valoracion(entradas)``: enrutador (pre-rentable > financiero > REIT > intensivo en capital > Tech/asset-light > general)
  que decide los modelos ACTIVOS por defecto (todos se siguen calculando). ``calcular_escenarios`` usa esos activos si no se pasa
  ``modelos_activos``. Intensivos en capital: capex inicial del DCF normalizado si supera en > 40 % el promedio de 3 anios.
* Filtro de outliers: primero +-80 % de la MEDIANA de los modelos validos activos (>= 4 modelos), luego IQR (valla extrema si procede).
* Modelos nuevos: ``ev_fcf``, ``p_s``, ``p_ffo`` (FFO = neto + D&A, aproximacion), ``exceso_retorno`` (ingreso residual con
  desvanecimiento del ROE hacia ke).

Limitaciones (visibles en la UI): muy sensible a WACC y g∞; el valor terminal domina los DCF; datos TTM de SEC EDGAR con
rezago; no aplica bien a bancos/aseguradoras (EBITDA/FCF), ciclicas ni empresas sin beneficios; el techo de crecimiento
de 42 % y de margen de 55 % del Medio pueden dar valores varias veces el precio en negocios de hipercrecimiento.
"""
from __future__ import annotations

import math
import re
import warnings
from dataclasses import asdict, dataclass, field, fields, replace
from typing import Any

import numpy as np
import pandas as pd

# --- Constantes documentadas (la UI las lee de aqui; no se hardcodean en otro sitio) ------------------------
CRECIMIENTO_TERMINAL_DEFECTO = 0.030   # g∞ del escenario Medio (3.0 %; antes 3.5 %)
MARGEN_SEGURIDAD_DEFECTO = 0.25
RF_DEFECTO = 0.042                     # Rf de respaldo si ^TNX no esta disponible o sale del rango valido (supuesto fijado: 4.2 %)
ERP_DEFECTO = 0.0475                   # prima de riesgo de mercado (supuesto fijado por el usuario: 4.75 %)
BETA_DEFECTO, BETA_MIN, BETA_MAX = 1.0, 0.65, 1.85  # beta DESPUES de Blume acotada a [0.65, 1.85]
WACC_MIN, WACC_MAX = 0.07, 0.135       # limites del WACC automatico del escenario Medio: [7.0 %, 13.5 %]
SPREAD_DEUDA_DEFECTO = 0.015           # kd = rf + spread si no hay gasto por intereses fiable
KD_MIN, KD_MAX = 0.02, 0.12            # rango razonable del costo de deuda implicito (intereses/deuda)
TASA_IMPOSITIVA_DEFECTO = 0.21         # tasa federal de EE. UU. si no hay tasa efectiva
TASA_IMPOSITIVA_MAX = 0.40
TASA_MIN = 0.15                        # piso de la tasa efectiva LTM usada en DCF EBITDA, EPV y WACC (PTON: 0.48 % no es perpetua)
CRECIMIENTO_TOPE = 0.15                # tope del crecimiento inicial proyectado
CRECIMIENTO_MIN = -0.05                # piso del crecimiento inicial proyectado
HAIRCUT = 0.5                          # se proyecta la mitad del CAGR historico (igual que valuation_floors)
MARGEN_FCF_TOPE = 0.30                 # tope del margen FCF objetivo en el DCF por ingresos
NWC_RATIO_MIN, NWC_RATIO_MAX = -0.3, 0.5
LYNCH_CRECIMIENTO_TOPE_PCT = 25.0      # tope del crecimiento (%) en Lynch
GRAHAM_FACTOR = 22.5
MIN_PUNTOS_MULTIPLO = 3                # instantaneas anuales minimas para fijar un multiplo objetivo historico
ANIOS_HISTORIA = 5                     # anios de historia (instantaneas k=1..5; 6 puntos anuales incluyendo LTM)
RANGOS_MULTIPLOS = {"pe": (6.0, 35.0), "ev_ebitda": (4.0, 25.0), "ev_revenue": (0.4, 12.0), "ev_ocf": (4.0, 30.0),
                    "ev_fcf": (6.0, 45.0), "p_s": (0.4, 20.0), "p_ffo": (6.0, 30.0),
                    "pb": (0.8, 12.0), "p_fcf": (6.0, 40.0)}
DDM_RENDIMIENTO_MIN = 0.01             # dividendo/precio por debajo: el DDM no es informativo (dividendo simbolico)
PB_NO_INFORMATIVO = 25.0               # P/B historico mediano por encima: el valor contable no informa (recompras)
HORIZONTES = {"5y": 5, "10y": 10}
# Agregacion
MIN_MODELOS_IQR = 4                    # con menos validos no se filtran outliers
IQR_K = 1.5
# Valla de valores EXTREMOS (far-out de Tukey, 3x IQR): se usa cuando la valla normal de 1.5x IQR excluiria mas de
# MAX_FRAC_OUTLIERS de los modelos o >= MAX_FRAC_FAMILIA de una familia. Fundamento: la contaminacion por outliers
# es una minoria aislada; si la valla de 1.5x descarta una fraccion grande o varios modelos hermanos (mismo WACC/g/crecimiento),
# la distribucion es sesgada o bimodal (no hay "atipicos"), y solo los puntos far-out merecen exclusion.
IQR_K_EXTREMO = 3.0
MAX_FRAC_OUTLIERS = 0.20
MAX_FRAC_FAMILIA = 0.50      # ... o si la valla excluye >= 50 % de los modelos validos de una misma familia (los pares 5y/10y co-ocurren: 2 de 6 no basta)
MIN_MODELOS_CONFIABLE = 3              # menos modelos usados => incertidumbre Alta
CV_BAJO, CV_ALTO = 0.15, 0.35
NIVELES_INCERTIDUMBRE = ("Baja", "Media", "Alta")
REZAGO_PUBLICACION_DIAS = 45           # igual que valuation_floors (evita look-ahead en multiplos historicos)
R2_TENDENCIA = 0.75                    # R^2 de la recta sobre los ultimos anios >= esto con pendiente > 0 => tendencia, no ciclo
VOL_FCF_ALTA = 0.30                    # CV (ddof=1) de la serie anual por encima del cual (y con ciclo) se normaliza el flujo
MIN_INVERSIONES_CICLO = 2              # cambios de direccion minimos para llamar "ciclico" a una serie (distingue de tendencia)
N_NORMALIZACION = 5                    # anios de la media que normaliza un flujo ciclico
MIN_ANIOS_FCF = 3                      # anios de FCF positivo exigidos (con historia) para el DCF de FCF
GRAHAM_PB_MAX = 15.0                   # Graham no aplica si precio/BVPS lo supera (valor contable no informativo)
IQR_PISO_REL = 0.05                    # ancho minimo de la valla IQR como fraccion de la mediana de los modelos
MARGEN_SEGURIDAD_MIN, MARGEN_SEGURIDAD_MAX = 0.0, 0.95
MIN_FAMILIAS_BAJA = 3                  # incertidumbre "Baja" exige modelos de >= 3 grupos de familia
GRUPOS_FAMILIA = {"DCF": "DCF", "Múltiplos": "Múltiplos", "Dividendos": "Valor / Dividendos", "Valor": "Valor / Dividendos"}
GRUPOS = ("DCF", "Múltiplos", "Valor / Dividendos")
WE_MIN_AJUSTE_KE = 0.25                # piso del peso del patrimonio al trasladar un WACC del usuario a ke
UMBRAL_AVISO_CAJA = 0.10               # aviso si la caja XBRL difiere > 10 % de la de yfinance (sin sobrescribir)
# Procesadores de pago con industria "Credit Services" donde EBITDA/FCF si son informativos (no son prestamistas)
PROCESADORES_PAGO = frozenset({"V", "MA", "PYPL", "FI", "FISV", "GPN", "FIS", "XYZ", "SQ", "TOST", "JKHY", "WU", "CPAY"})
DIF_MIN_WACC_G = 0.025                 # DCF/EPV/DDM exigen (tasa de descuento - g∞) >= 2.5 pp (el valor terminal explota si no)
PB_IMPLICITO_RANGO = (0.05, 100.0)     # precio / BVPS fuera de este rango => dato por accion de otra clase (BRK-B): se descarta
PE_IMPLICITO_RANGO = (0.05, 2000.0)    # precio / EPS (EPS > 0) fuera de este rango => EPS inconsistente con el precio
SUBCONTEO_INFO = 0.5                   # caja/deuda XBRL < 50 % del ``info`` de yfinance: se usa yfinance
MAX_ANTIGUEDAD_LTM_DIAS = 420          # un LTM mas viejo que esto se considera no disponible

# --- Escenarios (SUPUESTOS DE ESCENARIO fijados por el usuario; NO son predicciones) ---------------------------------
# Solo existen dos escenarios: "medio" y "pesimista". No hay escenario optimista y no debe aparecer en ninguna salida.
ESCENARIOS = ("medio", "pesimista")
ETIQUETAS_ESCENARIO = {"medio": "Medio", "pesimista": "Pesimista"}
ANIOS_LOCAL, ANIOS_NUBE = 10, 3        # anios fiscales de historia: local (sin recortes) vs nube (visor ligero)
RF_RANGO_PCT = (0.5, 12.0)             # rango valido (en %) de ^TNX; fuera de el se usa RF_DEFECTO
BLUME_PESO_RAW = 2.0 / 3.0             # beta de Blume: 2/3 * beta_raw + 1/3 (la beta tiende a 1)
BETA_RAW_MIN, BETA_RAW_MAX = 0.0, 4.0  # solo para descartar datos basura; la suavizacion de Blume ya modera extremos
WACC_PESIMISTA_SPREAD = 0.02           # WACC Pesimista = WACC Medio vigente + 200 pb ...
WACC_PESIMISTA_MIN = 0.11              # ... con minimo 11.0 % (estres): con el Medio hasta 7 % un piso de 12.5 % seria >5 pp; 11 % = Medio tipico 9 % + 2 pp
N_ANIOS_DCF = 10                       # horizonte explicito del motor DCF principal
N_ANIOS_DCF_CORTO = 5                  # variante corta (ids dcf_5y_*): mismo motor, valor terminal en el anio 5
ANIOS_ETAPA1 = 3                       # etapa 1 = anios 1..3 (crecimiento alto); etapa 2 = anios 4..N (decaimiento + margenes)
FRACCION_CRECIMIENTO = 0.65            # crecimiento de la etapa 1 = 65 % del crecimiento fundamental compuesto
TOPE_CRECIMIENTO_ETAPA1 = {"medio": 0.42, "pesimista": 0.15}
G_TERMINAL = {"medio": 0.030, "pesimista": 0.025}          # g∞ por escenario (Medio 3.0 %: dentro de 2.5-3.0 % pedido)
TOPE_MARGEN = {"medio": 0.55, "pesimista": 0.30}           # tope del margen objetivo (FCF/Ingresos y FCF/EBITDA)
DIF_MIN_WACC_G_DCF = DIF_MIN_WACC_G    # DCF exige WACC - g∞ >= 2.5 pp (si no, el DCF no aplica con motivo)
COMPRESION_MULTIPLOS = {"medio": 0.0, "pesimista": -0.15}  # castigo de compresion de multiplos objetivo
EPV_CRECIMIENTO_MAX = 0.20             # Medio: EPV (crecimiento cero) se excluye si los ingresos crecen mas de 20 % anual
LYNCH_TOPE_PCT_ESC = {"medio": LYNCH_CRECIMIENTO_TOPE_PCT, "pesimista": 15.0}   # tope del crecimiento (%) de Lynch
# Crecimiento fundamental = mezcla (renormalizada sobre lo disponible) de CAGR winsorizado, momentum YoY TTM y forward
PESO_CAGR, PESO_MOMENTUM, PESO_FORWARD = 0.50, 0.20, 0.30
CAGR_VENTANAS = (3, 5)                 # CAGR winsorizado a 3Y y 5Y (se promedian las ventanas disponibles)
WINSOR_PCT = (10.0, 90.0)              # percentiles de winsorizacion de las variaciones anuales (si hay >= 4 variaciones)
VARIACION_MIN, VARIACION_MAX = -0.50, 1.00   # recorte duro de cada variacion anual antes de componer
FORWARD_MIN, FORWARD_MAX = -0.50, 1.00       # recorte del crecimiento forward de yfinance
MARGEN_ANIOS_MEDIANA = (3, 5)          # mediana recortada de los ultimos 3 a 5 anios (margen / conversion historica)
RECORTE_MEDIANA = 0.20                 # fraccion recortada en cada extremo (con >= 5 puntos) en medianas recortadas
# Multiplos: mezcla del multiplo propio (mediana recortada) con un benchmark sectorial fijado a mano
PESO_MULTIPLO_PROPIO = 0.70            # el resto (0.30) es el benchmark sectorial si el sector esta en la tabla
BENCHMARK_FECHA = "2026-11"
# APROXIMACION fijada A MANO (no es un dato de mercado en vivo) de medianas sectoriales de largo plazo, fecha BENCHMARK_FECHA.
BENCHMARK_SECTORIAL: dict[str, dict[str, float]] = {
    "Technology": {"pe": 26.0, "ev_ebitda": 18.0, "ev_revenue": 6.0, "pb": 7.0, "p_fcf": 28.0, "ev_ocf": 20.0, "ev_fcf": 26.0, "p_s": 6.0},
    "Healthcare": {"pe": 21.0, "ev_ebitda": 14.0, "ev_revenue": 3.5, "pb": 4.0, "p_fcf": 22.0, "ev_ocf": 15.0, "ev_fcf": 20.0, "p_s": 3.5},
    "Financial Services": {"pe": 13.0, "ev_ebitda": 10.0, "ev_revenue": 2.5, "pb": 1.4, "p_fcf": 12.0, "ev_ocf": 10.0, "ev_fcf": 12.0, "p_s": 2.5},
    "Consumer Cyclical": {"pe": 21.0, "ev_ebitda": 13.0, "ev_revenue": 1.6, "pb": 4.5, "p_fcf": 22.0, "ev_ocf": 12.0, "ev_fcf": 18.0, "p_s": 1.5},
    "Consumer Defensive": {"pe": 21.0, "ev_ebitda": 14.0, "ev_revenue": 1.8, "pb": 4.5, "p_fcf": 21.0, "ev_ocf": 14.0, "ev_fcf": 20.0, "p_s": 1.7},
    "Energy": {"pe": 12.0, "ev_ebitda": 6.0, "ev_revenue": 1.2, "pb": 1.8, "p_fcf": 11.0, "ev_ocf": 5.5, "ev_fcf": 9.0, "p_s": 1.2},
    "Industrials": {"pe": 21.0, "ev_ebitda": 14.0, "ev_revenue": 2.2, "pb": 4.0, "p_fcf": 22.0, "ev_ocf": 14.0, "ev_fcf": 20.0, "p_s": 2.0},
    "Utilities": {"pe": 18.0, "ev_ebitda": 11.0, "ev_revenue": 2.6, "pb": 1.9, "p_fcf": 25.0, "ev_ocf": 8.0, "ev_fcf": 25.0, "p_s": 2.4},
    "Real Estate": {"pe": 30.0, "ev_ebitda": 17.0, "ev_revenue": 7.0, "pb": 1.8, "p_fcf": 20.0, "ev_ocf": 15.0, "ev_fcf": 22.0, "p_s": 7.0, "p_ffo": 16.0},
    "Basic Materials": {"pe": 16.0, "ev_ebitda": 9.0, "ev_revenue": 1.6, "pb": 2.0, "p_fcf": 16.0, "ev_ocf": 8.0, "ev_fcf": 14.0, "p_s": 1.5},
    "Communication Services": {"pe": 19.0, "ev_ebitda": 11.0, "ev_revenue": 2.8, "pb": 3.0, "p_fcf": 17.0, "ev_ocf": 10.0, "ev_fcf": 16.0, "p_s": 2.8},
}
# Ponderacion DINAMICA de familias: w_f proporcional a min(n_f, N_CAP_FAMILIA)^EXP (n_f = modelos usados tras el IQR).
# Con EXP = 0.5 una familia de 1 modelo pesa ~0.4x una de 6 (en vez de igual) y 6 DCF correlacionados no dominan como en
# el promedio simple (6/12 = 50 %): (6, 5, 1) -> 41 % / 38 % / 17 %. Piso PESO_FAMILIA_MIN para toda familia presente.
PESO_FAMILIA_EXPONENTE = 0.5
N_CAP_FAMILIA = 9
PESO_FAMILIA_MIN = 0.10
# P/E con forward EPS: peso w del P/E sobre EPS forward segun r = trailing/forward (r bajo = trailing distorsionado, p. ej.
# amortizacion de intangibles de una adquisicion, o hipercrecimiento): w = clip((R_INICIO - r)/(R_INICIO - R_TOTAL), 0, 1)
PE_FWD_R_INICIO = 0.55
PE_FWD_R_TOTAL = 0.35
SESIONES_52S = 252
# --- DCF con multiplo de salida (Exit Multiple) ---------------------------------------------------------------------------
# TV = metrica_N x multiplo de salida, descontado al FINAL del anio N: (1+WACC)^-N. Con flujos a mitad de anio el TV de Gordon se
# descuenta en N-0.5 (la perpetuidad llega a mitad de cada anio); un multiplo de salida, en cambio, valora la empresa como si se
# VENDIERA en N (precio de mercado a esa fecha) y no hay medio anio de espera: por eso DF = (1+WACC)^-N (practica estandar).
EXIT_EV_EBITDA_RANGO = (8.0, 28.0)       # acotacion del EV/EBITDA de salida
EXIT_EV_REVENUE_RANGO = (0.5, 15.0)      # acotacion del EV/Ingresos de salida (los margenes altos admiten multiplos altos)
EXIT_PESO_MERCADO = 0.5                  # multiplo de salida = 0.5 x multiplo normalizado de empresa/sector + 0.5 x multiplo implicito (Gordon)
# --- Consenso forward ------------------------------------------------------------------------------------------------------
CONSENSO_CRECIMIENTO_MIN = -0.30         # el crecimiento de consenso se acota a [-30 %, tope de la etapa 1 del escenario]
# El Pesimista usa el consenso x FRACCION_CRECIMIENTO (65 %) y el tope de 15 %: conserva su prudencia.
# --- Exceso de retorno (financieras) --------------------------------------------------------------------------------------
ER_HORIZONTE = 10                        # anios de desvanecimiento del ROE hacia ke
ER_PERSISTENCIA = 0.25                   # fraccion del exceso inicial (ROE0 - ke) que persiste al final del horizonte
ER_ROE_MAX = 0.30                        # tope del ROE inicial
# --- Enrutador de perfiles --------------------------------------------------------------------------------------------------
DDM_YIELD_MIN_PERFIL = 0.015             # DDM desactivado por defecto si el dividend yield < 1.5 %
CAPEX_REV_PESADA = 0.12                  # capex/ingresos >= 12 %: manufactura pesada (no es asset-light)
PB_ASSET_LIGHT = 7.0                     # P/B > 7x con FCF > 0 (sin manufactura pesada) => asset-light
CAPEX_SPIKE_X = 1.40                     # capex del ultimo anio > 1.4x el promedio de 3 anios => se normaliza en el DCF
CAPEX_NORM_ANIOS = 3
SECTORES_INTENSIVOS = frozenset({"Energy", "Industrials", "Basic Materials"})
SEMIS_CAPEX_REV_MIN = 0.15               # los semiconductores cuentan como intensivos solo con capex/ingresos >= 15 % (TSM si; NVDA no)
SECTORES_SIN_REGLA_PB = frozenset({"Consumer Defensive", "Utilities", "Energy", "Basic Materials", "Real Estate", "Industrials"})
DESVIO_MEDIANA_MAX = 0.80                # excluir modelos a > +-80 % de la mediana de los modelos validos activos
FILTRO_MEDIANA_MODO = "pooled"           # "pooled" (mediana de todos los modelos) | "familias" (mediana de las medianas por familia)
# Cache en disco (solo local): version del codigo/esquema de las entradas; subirla invalida las entradas cacheadas
def _version_codigo(base: str = "fv-esc-1") -> str:
    """Version = base + hash del codigo fuente de este modulo: cualquier cambio del motor/extraccion invalida el cache."""
    try:
        import hashlib
        with open(__file__, "rb") as fh:
            return f"{base}-{hashlib.md5(fh.read()).hexdigest()[:8]}"
    except OSError:     # empaquetado (PyInstaller/Nuitka, sin .py): base + version de la app (invalida al actualizar)
        try:
            from src.__version__ import __version__
            return f"{base}-app{__version__}"
        except ImportError:
            return base


VERSION_CODIGO = _version_codigo()
# Serie historica
BANDAS_PCT = (30, 20, 10, -10, -20, -30)      # bandas simetricas alrededor del Valor Justo Medio
PROYECCION_DIAS = 365                  # proyeccion ilustrativa hacia adelante: 12 meses
PROYECCION_AMORTIGUACION = 0.5         # g_proy = 0.5*g_etapa1 + 0.5*g∞ (promedio de los DCF Medio), acotado a [0, 15 %]
PROYECCION_TOPE = 0.15
PASO_SERIE_DIAS = 7                    # muestreo de la serie devuelta (semanal)
ANCLA_SEPARACION_DIAS = 7              # un reporte publicado a menos de esto de la ultima vela lo reemplaza el ancla
VJ_ABSURDO_X = 10.0                    # un punto trimestral con valor justo > 10x o < 1/10 del precio de su fecha se descarta
SALTO_ACCIONES_X = 5.0                 # acciones de un trimestre que difieren > 5x de la mediana de sus vecinos: punto descartado
SALTO_ACCIONES = 0.30                  # una serie de acciones que se desvia > 30 % de sus vecinas (que coinciden) es un glitch
TRANSICION_DIAS = 45                   # suavizado CAUSAL: tras cada reporte el valor justo transita en 45 dias (smoothstep)

# (id, nombre, familia)
MODELOS: tuple[tuple[str, str, str], ...] = (
    ("dcf_5y_fcf", "DCF 5 años (FCF)", "DCF"),
    ("dcf_10y_fcf", "DCF 10 años (FCF)", "DCF"),
    ("dcf_5y_ebitda", "DCF 5 años (EBITDA)", "DCF"),
    ("dcf_10y_ebitda", "DCF 10 años (EBITDA)", "DCF"),
    ("dcf_5y_revenue", "DCF 5 años (Ingresos)", "DCF"),
    ("dcf_10y_revenue", "DCF 10 años (Ingresos)", "DCF"),
    ("pe", "P/E", "Múltiplos"),
    ("ev_ebitda", "EV/EBITDA", "Múltiplos"),
    ("ev_revenue", "EV/Ingresos", "Múltiplos"),
    ("pb", "P/B", "Múltiplos"),
    ("p_fcf", "P/FCF", "Múltiplos"),
    ("ddm", "DDM (dividendos)", "Dividendos"),
    ("epv", "EPV (Greenwald)", "Valor"),
    ("graham", "Graham", "Valor"),
    ("lynch", "Lynch (PEG=1)", "Valor"),
    ("ev_ocf", "EV/OCF", "Múltiplos"),     # (ronda anterior; se agrega al final: los 15 ids anteriores conservan su orden)
    # --- Ronda de perfiles: ids NUEVOS, siempre al final (los 16 anteriores conservan posicion e id) ---
    ("dcf_5y_ebitda_exit", "DCF 5 años (EBITDA, múltiplo de salida)", "DCF"),
    ("dcf_10y_ebitda_exit", "DCF 10 años (EBITDA, múltiplo de salida)", "DCF"),
    ("dcf_10y_revenue_exit", "DCF 10 años (Ingresos, múltiplo de salida)", "DCF"),
    ("ev_fcf", "EV/FCF", "Múltiplos"),
    ("p_s", "P/S (ventas)", "Múltiplos"),
    ("p_ffo", "P/FFO (REIT)", "Múltiplos"),
    ("exceso_retorno", "Retorno en exceso (ROE - ke)", "Valor"),
)
IDS_MODELOS = tuple(m[0] for m in MODELOS)
FAMILIAS = ("DCF", "Múltiplos", "Dividendos", "Valor")
_META = {m[0]: m for m in MODELOS}
# Modelos basados en EBITDA / FCF / flujos: no aplican a bancos y aseguradoras.
MODELOS_NO_FINANCIERAS = frozenset(i for i in IDS_MODELOS if i.startswith("dcf_") or i in
                                   ("ev_ebitda", "ev_revenue", "ev_ocf", "ev_fcf", "p_fcf", "epv"))
_RE_FINANCIERA = re.compile(r"bank|insurance|mortgage|capital markets|financial conglomerates|savings|thrift", re.I)
_RE_CREDITO = re.compile(r"credit services", re.I)   # prestamistas de tarjetas/consumo (COF, AXP, SYF) salvo PROCESADORES_PAGO

AVISO = ("Valor estimado por modelos con supuestos explícitos: no es un precio objetivo, ni una predicción, ni "
         "asesoría financiera. Implementación propia «estilo InvestingPro»: la metodología de InvestingPro es "
         "propietaria y esta herramienta no replica sus cifras.")


# --- Tipos ----------------------------------------------------------------------------------------------------
@dataclass
class EntradasValoracion:
    """Insumos ya extraidos (livianos, sin DataFrames). Todo faltante es None (nunca 0 silencioso).

    Importes en USD; ``hist_*`` son valores anuales LTM (de mas antiguo a mas reciente, el ultimo = LTM actual).
    ``multiplos_hist`` = instantaneas anuales propias por clave de ``RANGOS_MULTIPLOS``.
    """
    ticker: str | None = None
    precio: float | None = None
    acciones_diluidas: float | None = None
    fcf_ltm: float | None = None
    ebitda_ltm: float | None = None
    ebit_ltm: float | None = None
    ingresos_ltm: float | None = None
    eps_ltm: float | None = None
    bvps: float | None = None
    caja: float | None = None
    deuda_total: float | None = None
    tasa_impositiva: float | None = None
    capex_ltm: float | None = None
    da_ltm: float | None = None
    nwc_operativo: float | None = None
    gasto_interes_ltm: float | None = None
    dividendo_anual: float | None = None
    beta: float | None = None
    rf: float | None = None
    hist_fcf: list[float] = field(default_factory=list)
    hist_ingresos: list[float] = field(default_factory=list)
    hist_ebitda: list[float] = field(default_factory=list)
    hist_eps: list[float] = field(default_factory=list)
    multiplos_hist: dict[str, list[float]] = field(default_factory=dict)
    sector: str | None = None
    industria: str | None = None
    fecha_ltm: str | None = None
    moneda_cotizacion: str | None = None   # info["currency"]
    moneda_reporte: str | None = None      # info["financialCurrency"]
    moneda_conflicto: str | None = None    # texto si reporte != cotizacion (no se rellena nada desde yfinance)
    acciones_nota: str | None = None       # origen de las acciones cuando no es el promedio diluido (dei / basico)
    datos_inconsistentes: list[str] = field(default_factory=list)   # p. ej. ["bvps"]: descartados por inconsistentes
    fuentes: dict[str, str] = field(default_factory=dict)
    avisos: list[str] = field(default_factory=list)
    # --- Extension multi-anio (todo opcional: las entradas antiguas siguen siendo validas) -------------------------------
    modo: str | None = None                # "local" | "nube" con el que se extrajo
    anios_historia: int | None = None      # anios fiscales de historia pedidos (10 local / 3 nube)
    crec_forward_ingresos: float | None = None     # info["revenueGrowth"] (forward/ultimo trimestre; no PIT)
    crec_forward_beneficios: float | None = None   # forwardEps/trailingEps - 1, o info["earningsGrowth"]
    neto_ltm: float | None = None          # beneficio neto LTM
    ocf_ltm: float | None = None           # flujo de caja operativo LTM
    patrimonio: float | None = None        # patrimonio neto (ultimo balance)
    dividendos_pagados_ltm: float | None = None   # dividendos pagados LTM (XBRL PaymentsOfDividends)
    # Series anuales (LTM al cierre de cada ejercicio, de mas antiguo a mas reciente) alineadas con ``hist_fechas``;
    # None = dato no disponible en esa fecha.
    hist_fechas: list[str] = field(default_factory=list)
    hist_ebit: list[float | None] = field(default_factory=list)
    hist_neto: list[float | None] = field(default_factory=list)
    hist_ocf: list[float | None] = field(default_factory=list)
    hist_capex: list[float | None] = field(default_factory=list)
    hist_dividendos: list[float | None] = field(default_factory=list)
    hist_tasa: list[float | None] = field(default_factory=list)
    hist_deuda: list[float | None] = field(default_factory=list)
    hist_caja: list[float | None] = field(default_factory=list)
    hist_patrimonio: list[float | None] = field(default_factory=list)
    hist_acciones: list[float | None] = field(default_factory=list)
    # Serie TTM por cierre trimestral (para la serie historica del Valor Justo): lista de dicts con ``fecha`` y TTM de
    # ing, ebit, ebitda, fcf, eps, neto, da, capex, interes, impuesto, pre + saldos caja, deuda, patrimonio, acciones.
    serie_ttm: list[dict] = field(default_factory=list)
    # --- Contrato para la UI / ADR (todo opcional) --------------------------------------------------------------------
    eps_trailing_info: float | None = None # info["trailingEps"] (misma base que forwardEps: se usa para r = trailing/forward)
    eps_forward: float | None = None       # info["forwardEps"] en la unidad del precio (P/E prioriza forward si trailing esta distorsionado)
    min_52s: float | None = None           # minimo de las ultimas 252 sesiones del df (sin red)
    max_52s: float | None = None
    analistas_bajo: float | None = None    # targetLowPrice (moneda de cotizacion)
    analistas_alto: float | None = None    # targetHighPrice
    analistas_medio: float | None = None   # targetMeanPrice
    analistas_mediana: float | None = None # targetMedianPrice
    analistas_n: int | None = None         # numberOfAnalystOpinions
    fx_a_cotizacion: float | None = None   # unidades de moneda de cotizacion por 1 de moneda de reporte (None = sin conversion)
    fx_par: str | None = None              # p. ej. "EURUSD=X"
    ratio_adr: float | None = None         # acciones ordinarias por unidad cotizada (TSM 5.0); None = 1:1 o sin dato
    fx_historico: bool = False             # True si los multiplos historicos usan el FX diario de cada fecha
    consenso_ing: list[float] = field(default_factory=list)   # crecimiento de ingresos de consenso: [ano en curso "0y", "+1y"]
    consenso_ben: list[float] = field(default_factory=list)   # crecimiento de beneficios de consenso: ["0y", "+1y"]
    dividend_yield: float | None = None    # dividendo anual (12 m, df) / precio

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def desde_dict(cls, d: dict | None) -> "EntradasValoracion":
        d = d or {}
        nombres = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in nombres})


@dataclass
class ParametrosValoracion:
    """Supuestos sobreescribibles (sliders de la UI). ``None`` = automatico/historico."""
    wacc: float | None = None            # None -> WACC automatico (CAPM + estructura de capital)
    g: float = CRECIMIENTO_TERMINAL_DEFECTO
    margen_seguridad: float = MARGEN_SEGURIDAD_DEFECTO
    rf: float | None = None              # None -> entradas.rf o RF_DEFECTO
    erp: float = ERP_DEFECTO
    pe_objetivo: float | None = None
    ev_ebitda_objetivo: float | None = None
    ev_revenue_objetivo: float | None = None
    ev_ocf_objetivo: float | None = None
    ev_fcf_objetivo: float | None = None
    p_s_objetivo: float | None = None
    p_ffo_objetivo: float | None = None
    pb_objetivo: float | None = None
    p_fcf_objetivo: float | None = None
    crecimiento_inicial: float | None = None   # solo DCF de FCF (lo usa ``dcf_inverso``); None -> historico

    def con(self, **kw) -> "ParametrosValoracion":
        return replace(self, **kw)


# --- Utilidades numericas -------------------------------------------------------------------------------------
def _f(x: Any) -> float | None:
    """float finito o None."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _limpiar(lista: Any) -> list[float]:
    return [v for v in (_f(x) for x in (lista or [])) if v is not None]


def _como_entradas(e: Any) -> EntradasValoracion:
    return e if isinstance(e, EntradasValoracion) else EntradasValoracion.desde_dict(e)


def _como_params(p: Any) -> ParametrosValoracion:
    if p is None:
        return ParametrosValoracion()
    if isinstance(p, ParametrosValoracion):
        return p
    nombres = {f.name for f in fields(ParametrosValoracion)}
    return ParametrosValoracion(**{k: v for k, v in dict(p).items() if k in nombres})


def cagr(hist: list[float] | None, max_puntos: int = ANIOS_HISTORIA + 1) -> float | None:
    """CAGR entre el primero y el ultimo de los ultimos ``max_puntos`` valores anuales (ambos > 0); None si no hay."""
    h = _limpiar(hist)[-max_puntos:]
    if len(h) < 2 or h[0] <= 0 or h[-1] <= 0:
        return None
    return (h[-1] / h[0]) ** (1.0 / (len(h) - 1)) - 1.0


def es_ciclico(hist: list[float] | None) -> bool:
    """Serie anual ciclica: >= 4 puntos, media > 0, CV (ddof=1) > ``VOL_FCF_ALTA`` y al menos ``MIN_INVERSIONES_CICLO``
    cambios de direccion (subir -> bajar o al reves). El CV solo no basta: NVDA tiene CV alto pero es tendencia."""
    h = _limpiar(hist)[-(ANIOS_HISTORIA + 1):]
    if len(h) < 4:
        return False
    mu = float(np.mean(h))
    if mu <= 0:
        return False
    cv = float(np.std(h, ddof=1)) / mu
    x = np.arange(len(h), dtype=float)
    y = np.log(h) if min(h) > 0 else np.asarray(h, dtype=float)       # crecimiento exponencial = recta en logaritmos
    r2 = float(np.corrcoef(x, y)[0, 1] ** 2) if np.std(y) > 0 else 0.0
    if r2 >= R2_TENDENCIA and h[-1] > h[0]:      # tendencia (con alguna caida), no ciclo: normalizar a la media infravaloraria
        return False
    signos = [np.sign(b - a) for a, b in zip(h[:-1], h[1:]) if b != a]
    inversiones = sum(1 for a, b in zip(signos[:-1], signos[1:]) if a != b)
    return cv > VOL_FCF_ALTA and inversiones >= MIN_INVERSIONES_CICLO


def es_financiera(sector: str | None, industria: str | None, ticker: str | None = None) -> bool:
    """Banco/aseguradora/broker/prestamista de credito (donde EBITDA/FCF no son significativos), por sector e industria.

    "Credit Services" incluye prestamistas (COF, AXP, SYF: si cuentan) y procesadores de pago (``PROCESADORES_PAGO``: V, MA,
    PYPL...: no cuentan, su FCF si es informativo)."""
    if not sector or "financ" not in sector.lower():
        return False
    ind = industria or ""
    if _RE_FINANCIERA.search(ind):
        return True
    if _RE_CREDITO.search(ind):
        return (ticker or "").upper() not in PROCESADORES_PAGO
    return False


def _clip(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


# --- Tasas y supuestos -----------------------------------------------------------------------------------------

G_RANGO_AVISO = (0.015, 0.045)         # g∞ del usuario fuera de este rango => aviso (el motor igualmente lo usa)


def _validar_escenario(escenario: str) -> str:
    if escenario not in ESCENARIOS:
        raise ValueError(f"escenario desconocido: {escenario!r}; solo existen {ESCENARIOS}")
    return escenario


def beta_blume(beta_raw: float) -> float:
    """Beta suavizada de Blume: 2/3 * beta_raw + 1/3 (p. ej. 1.5 -> 1.3333...)."""
    return BLUME_PESO_RAW * beta_raw + (1.0 - BLUME_PESO_RAW)


def calcular_tasas(e: EntradasValoracion, p: ParametrosValoracion, escenario: str = "medio") -> dict:
    """Tasas del ``escenario``: Rf, beta de Blume, ke (CAPM), kd, WACC y g∞.

    Medio: ``wacc = clip(E/(D+E)*ke + D/(D+E)*kd*(1-t), WACC_MIN, WACC_MAX)`` = [8.0 %, 11.5 %]; un WACC del usuario
    (``p.wacc``) lo reemplaza (con aviso si sale del rango) y desplaza ke en paralelo
    (``(WACC_usuario - WACC_auto) / max(peso_patrimonio, WE_MIN_AJUSTE_KE)``). g∞ = ``p.g`` (3.5 % por defecto).
    Pesimista: se DERIVA del Medio vigente: ``wacc = max(wacc_medio + 200 pb, 12.5 %)`` y ``g∞ = min(2.5 %, g_medio)``;
    ke se desplaza igual que el WACC. Rf: ``p.rf`` > ``e.rf`` (^TNX) > ``RF_DEFECTO`` (4.25 %). ERP = ``p.erp`` (4.5 %).
    La tasa impositiva efectiva tiene piso ``TASA_MIN``."""
    _validar_escenario(escenario)
    if p.rf is not None and _f(p.rf) is not None:
        rf, rf_origen = _f(p.rf), "usuario"
    elif _f(e.rf) is not None:
        rf, rf_origen = _f(e.rf), "^TNX (10Y del Tesoro de EE. UU.)"
    else:
        rf, rf_origen = RF_DEFECTO, "respaldo fijo (^TNX no disponible)"
    erp = _f(p.erp) if _f(p.erp) is not None else ERP_DEFECTO
    beta_raw = _f(e.beta)
    if beta_raw is not None:
        beta_raw = _clip(beta_raw, BETA_RAW_MIN, BETA_RAW_MAX)
        beta = _clip(beta_blume(beta_raw), BETA_MIN, BETA_MAX)
    else:
        beta = BETA_DEFECTO
    t_raw = _f(e.tasa_impositiva)
    t = _clip(t_raw, TASA_MIN, TASA_IMPOSITIVA_MAX) if t_raw is not None else TASA_IMPOSITIVA_DEFECTO
    ke = rf + beta * erp
    deuda = _f(e.deuda_total)
    interes = _f(e.gasto_interes_ltm)
    kd, kd_origen = rf + SPREAD_DEUDA_DEFECTO, "rf + spread por defecto"
    if deuda and deuda > 0 and interes is not None and interes > 0 and KD_MIN <= interes / deuda <= KD_MAX:
        kd, kd_origen = interes / deuda, "intereses LTM / deuda"
    cap = (_f(e.precio) or 0.0) * (_f(e.acciones_diluidas) or 0.0)
    if cap > 0 and deuda is not None and deuda > 0:
        w_d = deuda / (deuda + cap)
        w_e = 1.0 - w_d
    else:
        w_d, w_e = 0.0, 1.0
    wacc_bruto = w_e * ke + w_d * kd * (1.0 - t)
    wacc_auto = _clip(wacc_bruto, WACC_MIN, WACC_MAX)
    wacc_medio = _f(p.wacc) if p.wacc is not None else wacc_auto
    ke_medio = ke + (wacc_medio - wacc_auto) / max(w_e, WE_MIN_AJUSTE_KE)
    g_medio = _f(p.g) if _f(p.g) is not None else G_TERMINAL["medio"]
    avisos = []
    if p.wacc is not None and not WACC_MIN - 1e-12 <= wacc_medio <= WACC_MAX + 1e-12:
        avisos.append(f"WACC del usuario {wacc_medio * 100:.1f} % fuera del rango del escenario Medio "
                      f"[{WACC_MIN * 100:.1f} %, {WACC_MAX * 100:.1f} %]")
    if not G_RANGO_AVISO[0] - 1e-12 <= g_medio <= G_RANGO_AVISO[1] + 1e-12:
        avisos.append(f"g∞ {g_medio * 100:.1f} % fuera del rango habitual [{G_RANGO_AVISO[0] * 100:.1f} %, "
                      f"{G_RANGO_AVISO[1] * 100:.1f} %]")
    if escenario == "medio":
        wacc, wacc_auto_esc, ke_usado, g = wacc_medio, wacc_auto, ke_medio, g_medio
    else:
        wacc = max(wacc_medio + WACC_PESIMISTA_SPREAD, WACC_PESIMISTA_MIN)
        wacc_auto_esc = max(wacc_auto + WACC_PESIMISTA_SPREAD, WACC_PESIMISTA_MIN)
        ke_usado = ke_medio + (wacc - wacc_medio) / max(w_e, WE_MIN_AJUSTE_KE)
        g = min(G_TERMINAL["pesimista"], g_medio)
    topes_ke, topes_wacc = [], []
    if _f(e.beta) is not None and beta_raw != _f(e.beta):
        topes_ke.append(f"beta {_f(e.beta):.2f} acotada a {beta_raw:.2f} antes de Blume")
    if beta_raw is not None and beta != beta_blume(beta_raw):
        topes_ke.append(f"beta de Blume {beta_blume(beta_raw):.2f} acotada a {beta:.2f} (rango [{BETA_MIN:g}, {BETA_MAX:g}])")
    if escenario == "medio" and p.wacc is None and wacc_bruto != wacc_auto:
        topes_wacc.append(f"WACC {wacc_bruto * 100:.2f} % acotado a {wacc_auto * 100:.2f} %")
    if escenario == "pesimista" and wacc == WACC_PESIMISTA_MIN and wacc_medio + WACC_PESIMISTA_SPREAD < WACC_PESIMISTA_MIN:
        topes_wacc.append(f"WACC Pesimista: mínimo {WACC_PESIMISTA_MIN * 100:.1f} % activo")
    return {"escenario": escenario, "rf": rf, "rf_origen": rf_origen, "erp": erp, "beta": beta, "beta_raw": beta_raw,
            "beta_origen": "yfinance, suavizada de Blume (2/3 raw + 1/3)" if beta_raw is not None
            else "no disponible: se usa el valor por defecto", "ke_capm": ke, "ke": ke_usado, "kd": kd,
            "kd_origen": kd_origen, "tasa_impositiva": t,
            "tasa_origen": "efectiva LTM (piso %.0f %%)" % (TASA_MIN * 100) if t_raw is not None else "por defecto (sin dato)",
            "peso_deuda": w_d, "peso_capital": w_e, "wacc_bruto": wacc_bruto, "wacc_auto": wacc_auto_esc, "wacc": wacc,
            "wacc_medio": wacc_medio, "g": g, "g_medio": g_medio,
            "wacc_origen": ("usuario" if p.wacc is not None else "automatico (CAPM + estructura de capital)")
            if escenario == "medio" else f"Medio vigente + {WACC_PESIMISTA_SPREAD * 1e4:.0f} pb (mín. {WACC_PESIMISTA_MIN * 100:.1f} %)",
            "avisos": avisos, "topes_ke": topes_ke, "topes_wacc": topes_wacc, "topes": topes_ke + topes_wacc}



def mediana_recortada(valores: list[float] | None, recorte: float = RECORTE_MEDIANA) -> float | None:
    """Mediana recortada: con >= 5 puntos descarta ``floor(n*recorte)`` extremos de cada lado antes de la mediana."""
    v = sorted(_limpiar(valores))
    if not v:
        return None
    k = int(len(v) * recorte) if len(v) >= 5 else 0
    if k >= 1:
        v = v[k:-k]
    return float(np.median(v))


def _variaciones_anuales(hist: list[float] | None, anios: int) -> list[float]:
    h = _limpiar(hist)[-(anios + 1):]
    return [b / a - 1.0 for a, b in zip(h[:-1], h[1:]) if a > 0 and b > 0]


def _winsorizar(variaciones: list[float]) -> np.ndarray:
    """Recorte duro a [VARIACION_MIN, VARIACION_MAX] y, con >= 4 variaciones, winsorizacion a los percentiles WINSOR_PCT."""
    x = np.clip(np.asarray(variaciones, dtype=float), VARIACION_MIN, VARIACION_MAX)
    if len(x) >= 4:
        lo, hi = np.percentile(x, WINSOR_PCT)
        x = np.clip(x, lo, hi)
    return x


def cagr_winsorizado(hist: list[float] | None, anios: int) -> float | None:
    """CAGR robusto a ``anios``: variaciones anuales (ambos extremos > 0) recortadas/winsorizadas y COMPUESTAS
    geometricamente (``prod(1+r)^(1/n) - 1``). None con menos de 2 variaciones validas."""
    rs = _variaciones_anuales(hist, anios)
    if len(rs) < 2:
        return None
    x = _winsorizar(rs)
    return float(np.prod(1.0 + x) ** (1.0 / len(x)) - 1.0)


def momentum_yoy(hist: list[float] | None) -> float | None:
    """Variacion del ultimo valor LTM frente al LTM de un anio antes (recortada); None si alguno es <= 0."""
    h = _limpiar(hist)
    if len(h) < 2 or h[-2] <= 0 or h[-1] <= 0:
        return None
    return _clip(h[-1] / h[-2] - 1.0, VARIACION_MIN, VARIACION_MAX)


def crecimiento_fundamental(hist: list[float] | None, forward: float | None = None) -> dict:
    """Crecimiento fundamental = ``PESO_CAGR*CAGR + PESO_MOMENTUM*momentum + PESO_FORWARD*forward`` renormalizado sobre
    los componentes disponibles (CAGR = promedio de los CAGR winsorizados a 3Y y 5Y disponibles). Nunca devuelve 0 si
    no hay datos: ``valor`` es None."""
    c = [cagr_winsorizado(hist, n) for n in CAGR_VENTANAS]
    cs = [v for v in c if v is not None]
    fw = _f(forward)
    comp = {"cagr": float(np.mean(cs)) if cs else None, "momentum": momentum_yoy(hist),
            "forward": _clip(fw, FORWARD_MIN, FORWARD_MAX) if fw is not None else None}
    pesos = {"cagr": PESO_CAGR, "momentum": PESO_MOMENTUM, "forward": PESO_FORWARD}
    disp = {k: v for k, v in comp.items() if v is not None}
    valor = (sum(pesos[k] * v for k, v in disp.items()) / sum(pesos[k] for k in disp)) if disp else None
    return {"valor": valor, "componentes": {**comp, "cagr3": c[0], "cagr5": c[1]}, "pesos": pesos}


def crecimiento_etapa1(hist: list[float] | None, forward: float | None, g_inf: float, escenario: str,
                       fijo: float | None = None) -> dict:
    """Crecimiento de la etapa 1 (anios 1-3): ``FRACCION_CRECIMIENTO (65 %) * crecimiento_fundamental`` acotado a
    [CRECIMIENTO_MIN, tope del escenario] (42 % Medio / 15 % Pesimista). Flujo ciclico o sin datos => g∞ (con nota)."""
    tope = TOPE_CRECIMIENTO_ETAPA1[escenario]
    if fijo is not None:
        return {"g1": float(fijo), "nota": "crecimiento inicial fijado (DCF inverso)", "tope": None, "fundamental": None}
    if es_ciclico(hist):
        return {"g1": g_inf, "nota": "flujo cíclico normalizado: crecimiento etapa 1 = g∞", "tope": None, "fundamental": None}
    cf = crecimiento_fundamental(hist, forward)
    if cf["valor"] is None:
        return {"g1": g_inf, "nota": "sin datos de crecimiento: etapa 1 = g∞ (no se inventa crecimiento)", "tope": None,
                "fundamental": cf}
    bruto = FRACCION_CRECIMIENTO * cf["valor"]
    g1 = _clip(bruto, CRECIMIENTO_MIN, tope)
    tope_txt = None
    if bruto > tope:
        tope_txt = f"crecimiento etapa 1 {bruto * 100:.1f} % topado a {tope * 100:.0f} %"
    elif bruto < CRECIMIENTO_MIN:
        tope_txt = f"crecimiento etapa 1 {bruto * 100:.1f} % acotado a {CRECIMIENTO_MIN * 100:.0f} %"
    return {"g1": g1, "nota": f"{FRACCION_CRECIMIENTO * 100:.0f} % x crecimiento fundamental {cf['valor'] * 100:.1f} % "
            f"(tope {tope * 100:.0f} %)", "tope": tope_txt, "fundamental": cf}


def _tope_crecimiento(hist: list[float] | None, forward: float | None = None, escenario: str = "medio") -> str | None:
    """Texto si el crecimiento de la etapa 1 queda acotado (None si no hay tope activo)."""
    return crecimiento_etapa1(hist, forward, G_TERMINAL[escenario], escenario)["tope"]



def _crecimiento_inicial(hist: list[float] | None, g: float, forward: float | None = None,
                         escenario: str = "medio") -> tuple[float, str]:
    """(crecimiento de la etapa 1, nota) del ``escenario`` con g∞ = ``g``."""
    r = crecimiento_etapa1(hist, forward, g, escenario)
    return r["g1"], r["nota"]


def _trayectoria(g1: float, g_inf: float, n: int) -> list[float]:
    """Crecimiento anual t=1..n: etapa 1 (t <= 3) = g1; etapa 2 decae LINEALMENTE hasta g∞ en t = n."""
    out = []
    for t in range(1, n + 1):
        out.append(g1 if t <= ANIOS_ETAPA1 else g1 + (g_inf - g1) * (t - ANIOS_ETAPA1) / (n - ANIOS_ETAPA1))
    return out


def _convergencia(x0: float, x_obj: float, t: int, n: int) -> float:
    """Valor en el anio t de una razon que converge linealmente de x0 (t <= 3) a x_obj (t = n)."""
    return x0 if t <= ANIOS_ETAPA1 else x0 + (x_obj - x0) * (t - ANIOS_ETAPA1) / (n - ANIOS_ETAPA1)



def _base_crecimiento(hist: list[float] | None, ltm: float, g: float, forward: float | None = None,
                      escenario: str = "medio") -> tuple[float, float, bool, str | None]:
    """(base, crecimiento etapa 1, ciclico, tope) de un flujo. Ciclico: base = media de los ultimos
    ``N_NORMALIZACION`` anios y crecimiento = g∞."""
    if es_ciclico(hist):
        return float(np.mean(_limpiar(hist)[-N_NORMALIZACION:])), g, True, None
    r = crecimiento_etapa1(hist, forward, g, escenario)
    return ltm, r["g1"], False, r["tope"]


def _ajuste_fcff(e: EntradasValoracion, t: float) -> float:
    """Intereses LTM despues de impuestos que convierten FCF apalancado en FCFF (0 si no hay gasto de intereses)."""
    interes = _f(e.gasto_interes_ltm)
    return interes * (1.0 - t) if interes is not None and interes > 0 else 0.0



def _historia_razon(num: list[float] | None, den: list[float] | None, ajuste: float = 0.0) -> list[float]:
    """Razones ``(num_i + ajuste)/den_i`` de los ultimos MARGEN_ANIOS_MEDIANA[1] anios (alineadas por el final)."""
    hn, hd = _limpiar(num), _limpiar(den)
    n = min(len(hn), len(hd), MARGEN_ANIOS_MEDIANA[1])
    return [(hn[len(hn) - n + i] + ajuste) / hd[len(hd) - n + i] for i in range(n) if hd[len(hd) - n + i] > 0] if n else []


def _margen_detalle(e: EntradasValoracion, escenario: str = "medio") -> dict:
    """Margen FCF/Ingresos actual y objetivo (FCFF: suma los intereses despues de impuestos LTM).

    Objetivo = ``min(TOPE_MARGEN[escenario], mediana recortada de los ultimos 3-5 anios)``; con menos de 3 anios de
    historia, el margen actual acotado por el tope."""
    tope = TOPE_MARGEN[escenario]
    vacio = {"actual": None, "objetivo": None, "origen": "FCF", "mediano": None, "tope_activo": False, "tope": tope}
    rev, fcf = _f(e.ingresos_ltm), _f(e.fcf_ltm)
    origen = "FCF"
    if rev is None or rev <= 0:
        return vacio
    t = _clip(_f(e.tasa_impositiva) if _f(e.tasa_impositiva) is not None else TASA_IMPOSITIVA_DEFECTO,
              TASA_MIN, TASA_IMPOSITIVA_MAX)
    ajuste = 0.0
    if fcf is None:
        ebit = _f(e.ebit_ltm)
        if ebit is None:
            return vacio
        fcf, origen = ebit * (1.0 - t), "margen operativo despues de impuestos (sin FCF)"
    else:
        ajuste = _ajuste_fcff(e, t) / rev   # el mismo ajuste (en puntos de margen) a la mediana historica
    actual = fcf / rev + ajuste
    margenes = _historia_razon(e.hist_fcf, e.hist_ingresos)
    mediano = (mediana_recortada(margenes) + ajuste) if len(margenes) >= MARGEN_ANIOS_MEDIANA[0] and origen == "FCF" else actual
    return {"actual": actual, "objetivo": min(tope, mediano), "origen": origen, "mediano": mediano,
            "tope_activo": mediano > tope, "tope": tope}


def _conversion_ebitda(e: EntradasValoracion, escenario: str, c0: float) -> dict:
    """Conversion FCFF/EBITDA objetivo del DCF por EBITDA: mediana recortada de 3-5 anios acotada por el tope de margen
    del escenario expresado en base EBITDA (``tope / margen EBITDA``, max 100 %). Sin historia: ``c0`` (sin convergencia)."""
    tope = TOPE_MARGEN[escenario]
    eb, rev = _f(e.ebitda_ltm), _f(e.ingresos_ltm)
    t = _clip(_f(e.tasa_impositiva) if _f(e.tasa_impositiva) is not None else TASA_IMPOSITIVA_DEFECTO, TASA_MIN,
              TASA_IMPOSITIVA_MAX)
    razones = _historia_razon(e.hist_fcf, e.hist_ebitda, _ajuste_fcff(e, t))
    mediano = mediana_recortada(razones) if len(razones) >= MARGEN_ANIOS_MEDIANA[0] else None
    cap = min(1.0, tope / (eb / rev)) if eb and rev and rev > 0 and eb > 0 else 1.0
    base = mediano if mediano is not None else c0
    return {"objetivo": min(cap, base), "mediano": mediano, "tope_conv": cap, "tope_activo": base > cap}



def _margen_fcf(e: EntradasValoracion, escenario: str = "medio") -> tuple[float | None, float | None, str]:
    """(margen actual, margen objetivo, origen) para el DCF por ingresos."""
    d = _margen_detalle(e, escenario)
    return d["actual"], d["objetivo"], d["origen"]



def multiplo_objetivo(clave: str, e: EntradasValoracion, p: ParametrosValoracion, escenario: str = "medio") -> dict:
    """Multiplo objetivo del ``escenario``. {valor|None, origen, n, mediana, rango, tope, ...}.

    Propio = MEDIANA RECORTADA de los multiplos historicos propios (>= ``MIN_PUNTOS_MULTIPLO``), acotada a
    ``RANGOS_MULTIPLOS``; se mezcla ``PESO_MULTIPLO_PROPIO`` (70 %) propio + 30 % benchmark sectorial (tabla fijada a
    mano ``BENCHMARK_SECTORIAL``, solo si ``e.sector`` esta en ella) y se acota de nuevo. Pesimista: x (1 - 15 %)
    (compresion de multiplos). Un multiplo fijado por el usuario reemplaza al propio/sectorial (y tambien se comprime)."""
    _validar_escenario(escenario)
    comp = COMPRESION_MULTIPLOS[escenario]
    fijo = _f(getattr(p, f"{clave}_objetivo", None))
    lo, hi = RANGOS_MULTIPLOS[clave]
    if fijo is not None:
        return {"valor": fijo * (1.0 + comp), "valor_sin_compresion": fijo, "origen": "parametro del usuario", "n": 0,
                "mediana": None, "rango": (lo, hi), "tope": None, "benchmark": None, "compresion": comp}
    pts = [v for v in _limpiar((e.multiplos_hist or {}).get(clave)) if v > 0]
    if len(pts) < MIN_PUNTOS_MULTIPLO:
        return {"valor": None, "origen": "historia insuficiente", "n": len(pts), "mediana": None, "rango": (lo, hi),
                "tope": None, "benchmark": None, "compresion": comp}
    med = mediana_recortada(pts)
    propio = _clip(med, lo, hi)
    bm = (BENCHMARK_SECTORIAL.get(e.sector or "") or {}).get(clave)
    mezcla = PESO_MULTIPLO_PROPIO * propio + (1.0 - PESO_MULTIPLO_PROPIO) * bm if bm is not None else propio
    base = _clip(mezcla, lo, hi)
    tope = None if propio == med else f"objetivo: mediana histórica {med:.1f}x topada a {propio:g}x"
    origen = f"mediana recortada propia de {len(pts)} anios, acotada a [{lo:g}, {hi:g}]"
    if bm is not None:
        origen += f"; {PESO_MULTIPLO_PROPIO:.0%} propio + {1 - PESO_MULTIPLO_PROPIO:.0%} sector ({bm:g}x, aprox. a mano {BENCHMARK_FECHA})"
    return {"valor": base * (1.0 + comp), "valor_sin_compresion": base, "origen": origen, "n": len(pts), "mediana": med,
            "rango": (lo, hi), "tope": tope, "benchmark": bm, "compresion": comp}



def supuestos(entradas: Any, params: Any = None, escenario: str = "medio") -> dict:
    """Todos los supuestos del ``escenario`` (la UI los muestra). Dict plano serializable.

    Son SUPUESTOS DE ESCENARIO, no predicciones. ``topes_activos`` lista los topes/acotaciones que estan condicionando
    el resultado ("por construccion")."""
    _validar_escenario(escenario)
    e, p = _como_entradas(entradas), _como_params(params)
    tasas = calcular_tasas(e, p, escenario)
    g = tasas["g"]
    out: dict[str, Any] = {
        "escenario": escenario, "etiqueta": ETIQUETAS_ESCENARIO[escenario],
        "wacc": tasas["wacc"], "wacc_auto": tasas["wacc_auto"], "wacc_origen": tasas["wacc_origen"],
        "wacc_medio": tasas["wacc_medio"], "g": g, "g_medio": tasas["g_medio"], "margen_seguridad": p.margen_seguridad,
        "ke": tasas["ke"], "kd": tasas["kd"], "kd_origen": tasas["kd_origen"], "rf": tasas["rf"],
        "rf_origen": tasas["rf_origen"], "erp": tasas["erp"], "beta": tasas["beta"], "beta_raw": tasas["beta_raw"],
        "beta_origen": tasas["beta_origen"], "tasa_impositiva": tasas["tasa_impositiva"],
        "tasa_origen": tasas["tasa_origen"], "peso_deuda": tasas["peso_deuda"],
        "horizontes": dict(HORIZONTES), "etapa1_anios": ANIOS_ETAPA1, "fraccion_crecimiento": FRACCION_CRECIMIENTO,
        "tope_crecimiento": TOPE_CRECIMIENTO_ETAPA1[escenario], "tope_margen": TOPE_MARGEN[escenario],
        "compresion_multiplos": COMPRESION_MULTIPLOS[escenario],
        "g_valido": (tasas["wacc"] - g) >= DIF_MIN_WACC_G_DCF - 1e-12, "dif_min_wacc_g": DIF_MIN_WACC_G_DCF,
        "avisos": list(tasas["avisos"]), "modo": e.modo, "anios_historia": e.anios_historia}
    topes = list(tasas["topes"])
    ciclicos = []
    for clave, hist, fwd, nombre in (("fcf", e.hist_fcf, e.crec_forward_beneficios, "FCF"),
                                     ("ebitda", e.hist_ebitda, e.crec_forward_beneficios, "EBITDA"),
                                     ("revenue", e.hist_ingresos, e.crec_forward_ingresos, "ingresos")):
        r = crecimiento_etapa1(hist, fwd, g, escenario)
        out[f"crecimiento_inicial_{clave}"] = r["g1"]
        out[f"crecimiento_inicial_{clave}_nota"] = r["nota"]
        out[f"crecimiento_fundamental_{clave}"] = (r["fundamental"] or {}).get("valor")
        if es_ciclico(hist):
            ciclicos.append(nombre)
        elif r["tope"]:
            topes.append(f"{nombre}: {r['tope']}")
    out["flujos_ciclicos_normalizados"] = ciclicos
    md = _margen_detalle(e, escenario)
    out.update(margen_fcf_actual=md["actual"], margen_fcf_objetivo=md["objetivo"], margen_fcf_base=md["origen"],
               margen_fcf_tope=TOPE_MARGEN[escenario], ajuste_fcff=_ajuste_fcff(e, tasas["tasa_impositiva"]))
    if md["tope_activo"]:
        topes.append(f"margen FCF objetivo: mediana histórica {md['mediano'] * 100:.1f} % topada a "
                     f"{TOPE_MARGEN[escenario] * 100:.0f} %")
    out["multiplos"] = {k: multiplo_objetivo(k, e, p, escenario) for k in RANGOS_MULTIPLOS}
    for k, nombre in (("pe", "P/E"), ("ev_ebitda", "EV/EBITDA"), ("ev_revenue", "EV/Ingresos"), ("ev_ocf", "EV/OCF"),
                      ("pb", "P/B"), ("p_fcf", "P/FCF")):
        if out["multiplos"][k]["tope"]:
            topes.append(f"{nombre} " + out["multiplos"][k]["tope"])
    cl = _crecimiento_lynch(e, escenario)
    out["crecimiento_eps_lynch"] = cl[0] / 100.0 if cl else None
    if cl and cl[2]:
        topes.append(f"Lynch: crecimiento de EPS {cl[1]:.0f} % topado a {cl[0]:.0f} %")
    out["topes_activos"] = topes
    out["financiera"] = es_financiera(e.sector, e.industria, e.ticker)
    return out


# --- Modelos --------------------------------------------------------------------------------------------------
def _res(id_: str, precio: float | None = None, motivo: str | None = None, **extra) -> dict:
    _, nombre, familia = _META[id_]
    precio = _f(precio)
    aplicable = precio is not None and motivo is None
    if aplicable and precio <= 0:  # type: ignore[operator]
        aplicable, motivo = False, "valor estimado <= 0 (la deuda supera el valor operativo o el flujo es negativo)"
    if precio is None and motivo is None:
        motivo = "no se pudo calcular"
    topes = list(extra.pop("topes", None) or [])
    return {"id": id_, "nombre": nombre, "familia": familia,
            "precio_estimado": precio if aplicable else None, "aplicable": aplicable,
            "motivo_exclusion": None if aplicable else motivo, "topes": topes if aplicable else [],
            "tope_activo": bool(topes) and aplicable, **extra}


def _neto(e: EntradasValoracion) -> tuple[float | None, str | None]:
    """Caja neta (caja - deuda total) o (None, motivo)."""
    if _f(e.caja) is None:
        return None, "caja no disponible"
    if _f(e.deuda_total) is None:
        return None, "deuda total no disponible"
    return float(e.caja) - float(e.deuda_total), None  # type: ignore[arg-type]


def _acciones(e: EntradasValoracion) -> tuple[float | None, str | None]:
    a = _f(e.acciones_diluidas)
    return (a, None) if a and a > 0 else (None, "acciones diluidas no disponibles")



def _valor_flujos(flujos: list[float], wacc: float, g: float) -> float:
    """Valor presente de los flujos con convencion de MITAD DE ANIO y valor terminal de Gordon.

    ``DF_t = (1+WACC)^-(t-0.5)``. Valor terminal ``TV_N = FCF_N*(1+g)/(WACC-g)``. Como los flujos llegan a mitad de
    cada anio (N+0.5, N+1.5, ...), el valor en t=N de la perpetuidad es ``TV_N*(1+WACC)^0.5``; descontarlo N anios
    equivale a descontar ``TV_N`` con el MISMO factor del ultimo flujo explicito, ``DF_N = (1+WACC)^-(N-0.5)``
    (t = 9.5 con N = 10). Descontarlo a t = N subvaluaria el terminal en un factor (1+WACC)^0.5 (la convencion de t = N
    solo es coherente con un multiplo de salida, no con Gordon a mitad de anio)."""
    n = len(flujos)
    vp = sum(f / (1.0 + wacc) ** (t - 0.5) for t, f in enumerate(flujos, 1))
    vt = flujos[-1] * (1.0 + g) / (wacc - g)
    return vp + vt / (1.0 + wacc) ** (n - 0.5)


def _motivo_dif_dcf(wacc: float, g: float) -> str | None:
    """Motivo si WACC - g∞ < ``DIF_MIN_WACC_G_DCF`` (2.5 pp): el DCF no aplica."""
    return _motivo_dif_tasas(wacc, g, "WACC")


def _motivo_dif_tasas(tasa: float, g: float, nombre: str) -> str | None:
    """Motivo si la tasa de descuento no supera a g por al menos ``DIF_MIN_WACC_G`` (None si es suficiente)."""
    if tasa <= g:
        return f"g ({g * 100:.1f} %) >= {nombre} ({tasa * 100:.1f} %): el valor terminal no converge"
    if round(tasa - g, 10) < DIF_MIN_WACC_G:
        return (f"diferencia {nombre}-g < {DIF_MIN_WACC_G * 100:g} pp ({nombre} {tasa * 100:.2f} %, g {g * 100:.2f} %): "
                f"el valor terminal explota (no aplica)")
    return None


def _consenso_lista(e: EntradasValoracion, base: str, escenario: str) -> list[float] | None:
    """Crecimiento de consenso [1er anio, 2o anio] para la base del DCF (ingresos: ``consenso_ing``; FCF/EBITDA: crecimiento de
    beneficios ``consenso_ben``). Acotado a [CONSENSO_CRECIMIENTO_MIN, tope de la etapa 1 del escenario] (42 % Medio / 15 %
    Pesimista: se mantienen los topes de cordura). El Pesimista usa consenso x 65 % (``FRACCION_CRECIMIENTO``)."""
    cs = [c for c in (_f(x) for x in (e.consenso_ing if base == "revenue" else e.consenso_ben) or []) if c is not None]
    if not cs:
        return None
    fac = FRACCION_CRECIMIENTO if escenario == "pesimista" else 1.0
    tope = TOPE_CRECIMIENTO_ETAPA1[escenario]
    return [_clip(c * fac, CONSENSO_CRECIMIENTO_MIN, tope) for c in cs[:2]]


def _trayectoria_consenso(cs: list[float], g_inf: float, n: int) -> list[float]:
    """Crecimiento anual t=1..n: los anios con consenso usan ``cs``; luego CONVERGENCIA LINEAL suave hasta g∞ en el anio n."""
    out = list(cs[:n])
    k, ult = len(out), out[-1]
    for t in range(k + 1, n + 1):
        out.append(ult + (g_inf - ult) * (t - k) / (n - k))
    return out


def _es_intensivo(e: EntradasValoracion) -> bool:
    """Intensivo en capital / ciclico: sector Energy/Industrials/Basic Materials, o semiconductores con capex/ingresos >= 15 %."""
    sec, ind = e.sector or "", e.industria or ""
    if sec in SECTORES_INTENSIVOS:
        return True
    cx, rev = _f(e.capex_ltm), _f(e.ingresos_ltm)
    return bool(re.search(r"semiconductor", ind, re.I) and cx is not None and rev and rev > 0 and cx / rev >= SEMIS_CAPEX_REV_MIN)


def _capex_normalizado(e: EntradasValoracion) -> dict | None:
    """Normalizacion del capex inicial del DCF en intensivos en capital: si el capex del ultimo anio supera en > 40 %
    (``CAPEX_SPIKE_X``) el promedio de los ultimos 3 anios, el capex base pasa a ese promedio (el exceso es expansion ciclica,
    no recurrente). Solo DCF; P/FCF y EV/OCF usan el dato reportado."""
    if not _es_intensivo(e):
        return None
    h = [abs(x) for x in (e.hist_capex or []) if x is not None]
    cx = _f(e.capex_ltm)
    if cx is None or len(h) < CAPEX_NORM_ANIOS:
        return None
    prom = float(np.mean(h[-CAPEX_NORM_ANIOS:]))
    if prom > 0 and cx > CAPEX_SPIKE_X * prom:
        return {"capex_norm": prom, "exceso": cx - prom}
    return None


def _multiplo_salida(clave: str, e: EntradasValoracion, p: ParametrosValoracion, escenario: str, tasas: dict,
                     razon_terminal: float) -> tuple[float, dict]:
    """Multiplo de salida normalizado. ``clave``: "ev_ebitda" | "ev_revenue". Regla (explicita):
    M = clip(0.5 * M_norm + 0.5 * M_impl, rango) con
    * M_norm = multiplo objetivo de empresa/sector (mediana recortada propia mezclada con el benchmark sectorial, con la
      compresion del escenario; o el fijado por el usuario); si no hay historia, el benchmark sectorial; si tampoco, solo M_impl;
    * M_impl = razon_terminal * (1+g)/(WACC-g): el multiplo que implica la perpetuidad de Gordon con la conversion FCFF/EBITDA
      (o margen FCF/Ingresos) del anio terminal. Asi un margen/conversion alto admite un multiplo mayor y un g/WACC bajos lo reducen.
    Rangos: EV/EBITDA [8x, 28x]; EV/Ingresos [0.5x, 15x]."""
    wacc, g = tasas["wacc"], tasas["g"]
    m_impl = razon_terminal * (1.0 + g) / (wacc - g)
    mo = multiplo_objetivo(clave, e, p, escenario)
    m_norm = mo["valor"]
    if m_norm is None:
        bm = (BENCHMARK_SECTORIAL.get(e.sector or "") or {}).get(clave)
        m_norm = bm * (1.0 + COMPRESION_MULTIPLOS[escenario]) if bm else None
    m = EXIT_PESO_MERCADO * m_norm + (1.0 - EXIT_PESO_MERCADO) * m_impl if m_norm is not None else m_impl
    lo, hi = EXIT_EV_EBITDA_RANGO if clave == "ev_ebitda" else EXIT_EV_REVENUE_RANGO
    return _clip(m, lo, hi), {"m_norm": m_norm, "m_impl": m_impl, "m_bruto": m, "rango": (lo, hi)}


def _modelo_dcf(id_: str, base: str, n: int, e: EntradasValoracion, p: ParametrosValoracion, tasas: dict,
                escenario: str = "medio", exit_: bool = False) -> dict:
    """DCF explicito de ``n`` anios (10; 5 en la variante corta) en 2 etapas con mitad de anio. Ver el docstring del
    modulo. ``base``: "fcf" | "ebitda" | "revenue". ``exit_``: el valor terminal es ``metrica_N x multiplo de salida`` (ver
    ``_multiplo_salida``) descontado al FINAL del anio N (venta en N); si no, Gordon descontado en N-0.5.

    Crecimiento: con consenso (``_consenso_lista``) los anios 1-2 usan el consenso y luego converge linealmente a g∞; sin
    consenso, la etapa 1 fundamental (65 % del crecimiento fundamental). Capex: la base FCF y el margen FCF/Ingresos ya son NETOS
    de capex (no se vuelve a restar); el DCF por EBITDA SI resta el capex (una vez) en su flujo estructural. En intensivos en
    capital con pico de capex, el capex inicial se normaliza (``_capex_normalizado``)."""
    wacc, g = tasas["wacc"], tasas["g"]
    acc, motivo = _acciones(e)
    if motivo:
        return _res(id_, motivo=motivo)
    neto, motivo = _neto(e)
    if motivo:
        return _res(id_, motivo=motivo)
    motivo = _motivo_dif_dcf(wacc, g)
    if motivo:
        return _res(id_, motivo=motivo)
    t = tasas["tasa_impositiva"]
    topes = list(tasas["topes"])
    ciclico = False
    fijo = p.crecimiento_inicial if base == "fcf" else None
    if base == "fcf":
        f_ltm = _f(e.fcf_ltm)
        if f_ltm is None:
            return _res(id_, motivo="FCF no disponible")
        if f_ltm <= 0:
            return _res(id_, motivo="FCF LTM negativo o cero")
        hf = _limpiar(e.hist_fcf)
        if hf and sum(1 for v in hf if v > 0) < MIN_ANIOS_FCF:
            return _res(id_, motivo=f"historia insuficiente de FCF positivo (< {MIN_ANIOS_FCF} años con FCF > 0)")
        ciclico = fijo is None and es_ciclico(e.hist_fcf)
        f0 = float(np.mean(hf[-N_NORMALIZACION:])) if ciclico else f_ltm
        r = crecimiento_etapa1(e.hist_fcf, e.crec_forward_beneficios, g, escenario, fijo)
        if f0 <= 0:
            return _res(id_, motivo="FCF normalizado negativo o cero")
        f0 += _ajuste_fcff(e, t)   # FCFE -> FCFF: se suman los intereses despues de impuestos (la deuda se resta aparte)
        cn = None if ciclico else _capex_normalizado(e)
        if cn:                       # el FCF ya es neto de capex: se suma de vuelta solo el EXCESO sobre el capex normalizado
            f0 += cn["exceso"]
            topes.append(f"capex normalizado al promedio de {CAPEX_NORM_ANIOS} años ({cn['capex_norm']:,.0f}); exceso {cn['exceso']:,.0f} no recurrente")
        cons = None if (ciclico or fijo is not None) else _consenso_lista(e, base, escenario)
        flujos, f = [], f0
        for gt in (_trayectoria_consenso(cons, g, n) if cons else _trayectoria(r["g1"], g, n)):
            f *= 1 + gt
            flujos.append(f)
    elif base == "ebitda":
        eb_ltm, da, capex = _f(e.ebitda_ltm), _f(e.da_ltm), _f(e.capex_ltm)
        if eb_ltm is None:
            return _res(id_, motivo="EBITDA no disponible")
        if eb_ltm <= 0:
            return _res(id_, motivo="EBITDA LTM negativo o cero")
        if da is None or capex is None:
            return _res(id_, motivo="D&A o CapEx no disponibles")
        cn = _capex_normalizado(e)
        if cn:
            capex = cn["capex_norm"]
            topes.append(f"capex normalizado al promedio de {CAPEX_NORM_ANIOS} años ({capex:,.0f})")
        da_r, cx_r = _clip(da / eb_ltm, 0.0, 1.0), max(capex, 0.0) / eb_ltm
        nwc = _f(e.nwc_operativo)
        nwc_r = _clip(nwc / eb_ltm, NWC_RATIO_MIN, NWC_RATIO_MAX) if nwc is not None else 0.0
        ciclico = es_ciclico(e.hist_ebitda)
        eb0 = float(np.mean(_limpiar(e.hist_ebitda)[-N_NORMALIZACION:])) if ciclico else eb_ltm
        if eb0 <= 0:
            return _res(id_, motivo="EBITDA normalizado negativo o cero")
        r = crecimiento_etapa1(e.hist_ebitda, e.crec_forward_beneficios, g, escenario)
        c_obj = _conversion_ebitda(e, escenario, (1.0 - t) + da_r * t - cx_r)
        if c_obj["tope_activo"]:
            topes.append(f"conversión FCF/EBITDA objetivo topada a {c_obj['objetivo'] * 100:.0f} % "
                         f"(tope de margen {TOPE_MARGEN[escenario] * 100:.0f} % de ingresos)")
        cons = None if ciclico else _consenso_lista(e, base, escenario)
        flujos, prev = [], eb0
        for i, gt in enumerate(_trayectoria_consenso(cons, g, n) if cons else _trayectoria(r["g1"], g, n), 1):
            eb = prev * (1 + gt)
            estructural = eb * (1 - t) + da_r * eb * t - cx_r * eb - nwc_r * (eb - prev)
            w = 0.0 if i <= ANIOS_ETAPA1 else (i - ANIOS_ETAPA1) / (n - ANIOS_ETAPA1)
            flujos.append((1 - w) * estructural + w * c_obj["objetivo"] * eb)
            prev = eb
        if flujos[-1] <= 0:
            return _res(id_, motivo="flujo terminal negativo (CapEx/impuestos superan el EBITDA)")
        metrica_n, razon_n, clave_exit = prev, flujos[-1] / prev, "ev_ebitda"
    else:  # revenue
        rev_ltm = _f(e.ingresos_ltm)
        if rev_ltm is None or rev_ltm <= 0:
            return _res(id_, motivo="ingresos no disponibles")
        md = _margen_detalle(e, escenario)
        m_act, m_obj = md["actual"], md["objetivo"]
        if m_act is None or m_obj is None:
            return _res(id_, motivo="margen FCF/operativo no disponible")
        if m_obj <= 0:
            return _res(id_, motivo="margen FCF historico no positivo")
        ciclico = es_ciclico(e.hist_ingresos)
        rev0 = float(np.mean(_limpiar(e.hist_ingresos)[-N_NORMALIZACION:])) if ciclico else rev_ltm
        r = crecimiento_etapa1(e.hist_ingresos, e.crec_forward_ingresos, g, escenario)
        if md["tope_activo"]:
            topes.append(f"margen FCF objetivo: mediana histórica {md['mediano'] * 100:.1f} % topada a "
                         f"{TOPE_MARGEN[escenario] * 100:.0f} %")
        cn = None if ciclico else _capex_normalizado(e)
        if cn:                       # margen FCF/Ingresos neto de capex: se suma el exceso de capex no recurrente
            m_act += cn["exceso"] / rev_ltm
            topes.append(f"capex normalizado al promedio de {CAPEX_NORM_ANIOS} años: margen FCF actual +{cn['exceso'] / rev_ltm * 100:.1f} pp")
        cons = None if ciclico else _consenso_lista(e, base, escenario)
        flujos, rev = [], rev0
        for i, gt in enumerate(_trayectoria_consenso(cons, g, n) if cons else _trayectoria(r["g1"], g, n), 1):
            rev *= 1 + gt
            flujos.append(rev * _convergencia(m_act, m_obj, i, n))
        if flujos[-1] <= 0:
            return _res(id_, motivo="flujo terminal negativo")
        metrica_n, razon_n, clave_exit = rev, flujos[-1] / rev, "ev_revenue"
    if r["tope"]:
        topes.append(r["tope"])
    g1_usado = cons[0] if (cons and not ciclico) else r["g1"]
    nota = r["nota"] if not (cons and not ciclico) else (f"consenso {', '.join(f'{c * 100:.1f} %' for c in cons)} y convergencia "
                                                       f"lineal a g∞ {g * 100:.1f} %")
    if exit_:
        if base == "fcf":
            return _res(id_, motivo="el multiplo de salida solo existe para EBITDA e ingresos")
        m_exit, det = _multiplo_salida(clave_exit, e, p, escenario, tasas, razon_n)
        vp = sum(f_ / (1.0 + wacc) ** (t_ - 0.5) for t_, f_ in enumerate(flujos, 1))
        vt = metrica_n * m_exit / (1.0 + wacc) ** n          # el TV por multiplo se descuenta al FINAL del anio N
        valor = (vp + vt + neto) / acc  # type: ignore[operator]
        return _res(id_, valor, wacc=wacc, g=g, g1=g1_usado, horizonte=n, ciclico=ciclico, topes=topes,
                    crecimiento_nota=nota, multiplo_salida=m_exit, multiplo_salida_detalle=det, consenso=cons)
    valor = (_valor_flujos(flujos, wacc, g) + neto) / acc  # type: ignore[operator]
    return _res(id_, valor, wacc=wacc, g=g, g1=g1_usado, horizonte=n, ciclico=ciclico, topes=topes,
                crecimiento_nota=nota, consenso=cons)


def _motivo_inconsistente(e: EntradasValoracion, *campos: str) -> str | None:
    mal = [c for c in campos if c in (e.datos_inconsistentes or [])]
    return f"dato por acción inconsistente ({', '.join(mal)} no cuadra con el precio: ¿otra clase de acciones?)" if mal \
        else None



def _ffo(e: EntradasValoracion, acc: float | None = None) -> float | None:
    """FFO LTM aproximado = beneficio neto + D&A. APROXIMACION: no ajusta ganancias/perdidas por venta de inmuebles ni deterioros
    (el FFO NAREIT si lo hace). Sin beneficio neto XBRL se usa EPS x acciones."""
    neto, da = _f(e.neto_ltm), _f(e.da_ltm)
    if neto is None and _f(e.eps_ltm) is not None and acc:
        neto = float(e.eps_ltm) * acc
    return neto + da if neto is not None and da is not None else None


def _peso_forward(eps: float | None, ef: float | None) -> float:
    """Peso del P/E sobre EPS forward: 0 sin forward; 1 si el trailing es <= 0; si no, lineal en r = trailing/forward entre
    ``PE_FWD_R_INICIO`` (0) y ``PE_FWD_R_TOTAL`` (1). Justificacion: un P/E objetivo calibrado sobre EPS GAAP trailing aplicado
    a un EPS forward infla el valor (se paga el crecimiento dos veces), asi que el forward solo se usa cuando el trailing esta
    claramente distorsionado (AVGO: r ~ 0.41 por la amortizacion de VMware) y, aun asi, con el multiplo acotado por el
    benchmark sectorial y el EPS descontado un anio a ke. ``r`` usa trailing y forward de yfinance (misma base). Un crecimiento
    sano (NVDA r ~ 0.56 -> w 0; AAPL/V/XOM r >= 0.72 -> 0) no se mueve; AVGO (r ~ 0.41) -> w ~ 0.7."""
    if ef is None or ef <= 0:
        return 0.0
    if eps is None or eps <= 0:
        return 1.0
    r = eps / ef
    return float(min(1.0, max(0.0, (PE_FWD_R_INICIO - r) / (PE_FWD_R_INICIO - PE_FWD_R_TOTAL))))


def _modelo_multiplo(id_: str, clave: str, e: EntradasValoracion, p: ParametrosValoracion,
                     escenario: str = "medio") -> dict:
    inc = _motivo_inconsistente(e, *{"pe": ("eps_ltm",), "pb": ("bvps",)}.get(clave, ()))
    if inc:
        return _res(id_, motivo=inc)
    mo = multiplo_objetivo(clave, e, p, escenario)
    if mo["valor"] is None:
        return _res(id_, motivo=f"historia insuficiente para el multiplo objetivo (< {MIN_PUNTOS_MULTIPLO} anios)")
    m = mo["valor"]
    extra = {"multiplo_objetivo": m, "topes": [f"{mo['tope']}"] if mo["tope"] else []}
    if clave == "pe":
        eps = _f(e.eps_ltm)
        ef = _f(e.eps_forward)
        bm = mo.get("benchmark")
        w = _peso_forward(_f(e.eps_trailing_info) or eps, ef) if bm is not None and mo.get("valor_sin_compresion") is not None else 0.0
        if eps is None and w == 0.0:
            return _res(id_, motivo="EPS no disponible")
        if (eps is not None and eps <= 0) and w == 0.0:
            return _res(id_, motivo="EPS LTM negativo o cero")
        if w > 0.0:
            ke = calcular_tasas(e, p, escenario)["ke"]
            m_f = min(mo["valor_sin_compresion"], bm) * (1.0 + mo["compresion"])
            v_f = ef / (1.0 + ke) * m_f
            v_t = eps * m if eps is not None and eps > 0 else 0.0
            extra["topes"] = list(extra["topes"]) + [f"P/E con forward EPS (peso {w:.0%}): EPS forward descontado 1 año a ke "
                                                    f"x multiplo <= benchmark sectorial {bm:g}x"]
            return _res(id_, (1.0 - w) * v_t + w * v_f, eps_forward_peso=w, **extra)
        return _res(id_, eps * m, eps_forward_peso=0.0, **extra)
    if clave == "pb":
        bv = _f(e.bvps)
        if bv is None:
            return _res(id_, motivo="valor contable por accion no disponible")
        if bv <= 0:
            return _res(id_, motivo="valor contable negativo o cero")
        if mo["mediana"] is not None and mo["mediana"] > PB_NO_INFORMATIVO:
            return _res(id_, motivo=f"P/B historico mediano {mo['mediana']:.0f}x: el valor contable no es informativo "
                                    f"(recompras/intangibles)")
        return _res(id_, bv * m, **extra)
    acc, motivo = _acciones(e)
    if motivo:
        return _res(id_, motivo=motivo)
    if clave == "p_fcf":
        fcf = _f(e.fcf_ltm)
        if fcf is None:
            return _res(id_, motivo="FCF no disponible")
        if fcf <= 0:
            return _res(id_, motivo="FCF LTM negativo o cero")
        return _res(id_, fcf / acc * m, **extra)  # type: ignore[operator]
    if clave == "p_s":
        rev = _f(e.ingresos_ltm)
        if rev is None or rev <= 0:
            return _res(id_, motivo="ingresos no disponibles")
        return _res(id_, rev / acc * m, **extra)  # type: ignore[operator]
    if clave == "p_ffo":
        ffo = _ffo(e, acc)
        if ffo is None:
            return _res(id_, motivo="FFO no disponible (beneficio neto + D&A)")
        if ffo <= 0:
            return _res(id_, motivo="FFO LTM negativo o cero")
        return _res(id_, ffo / acc * m, **extra)  # type: ignore[operator]
    neto, motivo = _neto(e)
    if motivo:
        return _res(id_, motivo=motivo)
    if clave == "ev_fcf":
        fcf = _f(e.fcf_ltm)
        if fcf is None:
            return _res(id_, motivo="FCF no disponible")
        if fcf <= 0:
            return _res(id_, motivo="FCF LTM negativo o cero")
        return _res(id_, (fcf * m + neto) / acc, **extra)  # type: ignore[operator]
    if clave == "ev_ebitda":
        eb = _f(e.ebitda_ltm)
        if eb is None:
            return _res(id_, motivo="EBITDA no disponible")
        if eb <= 0:
            return _res(id_, motivo="EBITDA LTM negativo o cero")
        return _res(id_, (eb * m + neto) / acc, **extra)  # type: ignore[operator]
    if clave == "ev_ocf":
        ocf = _f(e.ocf_ltm)
        if ocf is None:
            return _res(id_, motivo="flujo de caja operativo (OCF) no disponible")
        if ocf <= 0:
            return _res(id_, motivo="OCF LTM negativo o cero")
        return _res(id_, (ocf * m + neto) / acc, **extra)  # type: ignore[operator]
    rev = _f(e.ingresos_ltm)  # ev_revenue
    if rev is None or rev <= 0:
        return _res(id_, motivo="ingresos no disponibles")
    return _res(id_, (rev * m + neto) / acc, **extra)  # type: ignore[operator]



def _modelo_ddm(e: EntradasValoracion, p: ParametrosValoracion, tasas: dict) -> dict:
    d0 = _f(e.dividendo_anual)
    if d0 is None:
        return _res("ddm", motivo="dividendo no disponible")
    if d0 <= 0:
        return _res("ddm", motivo="sin dividendos")
    px = _f(e.precio)
    if px and px > 0 and d0 / px < DDM_RENDIMIENTO_MIN:
        return _res("ddm", motivo=f"dividendo simbólico (rendimiento {d0 / px * 100:.1f} % < "
                                  f"{DDM_RENDIMIENTO_MIN * 100:.0f} %): el DDM subestimaría el valor")
    ke, g = tasas["ke"], tasas["g"]
    if ke <= g:
        return _res("ddm", motivo=f"ke ({ke * 100:.1f} %) <= g ({g * 100:.1f} %): el modelo de Gordon no converge")
    motivo = _motivo_dif_tasas(ke, g, "ke")
    if motivo:
        return _res("ddm", motivo=motivo)
    return _res("ddm", d0 * (1 + g) / (ke - g), ke=ke, g=g, topes=tasas["topes_ke"])



def _crecimiento_ingresos_anual(e: EntradasValoracion) -> float | None:
    """Crecimiento anual de ingresos: YoY del LTM (historia XBRL); sin historia, el forward de yfinance."""
    m = momentum_yoy(e.hist_ingresos)
    if m is not None:
        h = _limpiar(e.hist_ingresos)
        return h[-1] / h[-2] - 1.0     # sin recortar: el umbral del 20 % se compara con el crecimiento real
    return _f(e.crec_forward_ingresos)


def _modelo_epv(e: EntradasValoracion, p: ParametrosValoracion, tasas: dict, escenario: str = "medio") -> dict:
    if escenario == "medio":
        cr = _crecimiento_ingresos_anual(e)
        if cr is not None and cr > EPV_CRECIMIENTO_MAX:
            return _res("epv", motivo=f"crecimiento de ingresos {cr * 100:.0f} % > {EPV_CRECIMIENTO_MAX * 100:.0f} %: el EPV "
                                      f"(crecimiento cero) no es informativo en el escenario Medio")
    ebit = _f(e.ebit_ltm)
    if ebit is None:
        return _res("epv", motivo="resultado operativo (EBIT) no disponible")
    if ebit <= 0:
        return _res("epv", motivo="EBIT LTM negativo o cero")
    acc, motivo = _acciones(e)
    if motivo:
        return _res("epv", motivo=motivo)
    neto, motivo = _neto(e)
    if motivo:
        return _res("epv", motivo=motivo)
    wacc = tasas["wacc"]
    if wacc <= 0:
        return _res("epv", motivo="WACC no positivo")
    motivo = _motivo_dif_tasas(wacc, tasas["g"], "WACC")
    if motivo:
        return _res("epv", motivo=motivo)
    nopat = ebit * (1 - tasas["tasa_impositiva"])
    return _res("epv", (nopat / wacc + neto) / acc, wacc=wacc, topes=tasas["topes"])  # type: ignore[operator]


def _modelo_graham(e: EntradasValoracion) -> dict:
    inc = _motivo_inconsistente(e, "eps_ltm", "bvps")
    if inc:
        return _res("graham", motivo=inc)
    eps, bv, px = _f(e.eps_ltm), _f(e.bvps), _f(e.precio)
    if eps is None or bv is None:
        return _res("graham", motivo="EPS o valor contable por accion no disponibles")
    if eps <= 0:
        return _res("graham", motivo="EPS LTM negativo o cero")
    if bv <= 0:
        return _res("graham", motivo="valor contable negativo o cero")
    if px and px / bv > GRAHAM_PB_MAX:
        return _res("graham", motivo=f"P/B actual {px / bv:.0f}x > {GRAHAM_PB_MAX:g}x: el valor contable no es informativo "
                                     f"(recompras/intangibles)")
    pb = [v for v in _limpiar((e.multiplos_hist or {}).get("pb")) if v > 0]
    if len(pb) >= MIN_PUNTOS_MULTIPLO and float(np.median(pb)) > PB_NO_INFORMATIVO:
        return _res("graham", motivo=f"P/B historico mediano {np.median(pb):.0f}x: el valor contable no es informativo "
                                     f"(recompras/intangibles)")
    return _res("graham", math.sqrt(GRAHAM_FACTOR * eps * bv))



def _crecimiento_lynch(e: EntradasValoracion, escenario: str = "medio") -> tuple[float, float, bool] | None:
    """(crecimiento % usado, crecimiento % bruto, topado) de EPS para Lynch, o None. Bruto = crecimiento fundamental
    (CAGR winsorizado + momentum + forward) de EPS; el tope es 25 % (Medio) / 15 % (Pesimista)."""
    c = crecimiento_fundamental(e.hist_eps, e.crec_forward_beneficios)["valor"]
    if c is None:
        return None
    bruto = c * 100.0
    usado = min(LYNCH_TOPE_PCT_ESC[escenario], bruto)
    return usado, bruto, bruto > usado


def _modelo_lynch(e: EntradasValoracion, escenario: str = "medio") -> dict:
    inc = _motivo_inconsistente(e, "eps_ltm")
    if inc:
        return _res("lynch", motivo=inc)
    eps = _f(e.eps_ltm)
    if eps is None:
        return _res("lynch", motivo="EPS no disponible")
    if eps <= 0:
        return _res("lynch", motivo="EPS LTM negativo o cero")
    cl = _crecimiento_lynch(e, escenario)
    if cl is None:
        return _res("lynch", motivo="crecimiento historico de EPS no disponible")
    crec, bruto, topado = cl
    if bruto <= 0:
        return _res("lynch", motivo="crecimiento de EPS <= 0")
    topes = [f"crecimiento de EPS {bruto:.0f} % topado a {crec:.0f} %"] if topado else []
    return _res("lynch", eps * crec, crecimiento_pct=crec, topes=topes)



def _modelo_exceso_retorno(e: EntradasValoracion, p: ParametrosValoracion, tasas: dict) -> dict:
    """Retorno en exceso (ingreso residual) con desvanecimiento hacia ke.

    ``V0 = BV0 + sum_{t=1..H} (ROE_t - ke) * BV_{t-1} / (1+ke)^t + TV``; ROE_0 = EPS/BVPS (acotado a [0, 30 %]); ROE_t se
    desvanece linealmente de ROE_0 a ``ROE_H = ke + 0.25 * (ROE_0 - ke)`` (persiste el 25 % del exceso inicial) en H = 10 anios;
    ``BV_t = BV_{t-1} * (1 + (1 - payout) * ROE_t)`` con payout = dividendo/EPS (0-1); ``TV = (ROE_H - ke) * BV_H / ke / (1+ke)^H``
    (ingreso residual constante tras H, sin crecimiento). ke = el del escenario (el Pesimista usa el suyo)."""
    inc = _motivo_inconsistente(e, "eps_ltm", "bvps")
    if inc:
        return _res("exceso_retorno", motivo=inc)
    bv, eps = _f(e.bvps), _f(e.eps_ltm)
    if bv is None:
        return _res("exceso_retorno", motivo="valor contable por accion no disponible")
    if bv <= 0:
        return _res("exceso_retorno", motivo="valor contable negativo o cero")
    if eps is None:
        return _res("exceso_retorno", motivo="EPS no disponible")
    ke = tasas["ke"]
    if ke <= 0:
        return _res("exceso_retorno", motivo="ke no positivo")
    roe0 = _clip(eps / bv, 0.0, ER_ROE_MAX)
    d0 = _f(e.dividendo_anual)
    payout = _clip(d0 / eps, 0.0, 1.0) if d0 is not None and eps > 0 else 0.0
    roe_h = ke + ER_PERSISTENCIA * (roe0 - ke)
    bvt, vp = bv, 0.0
    for t in range(1, ER_HORIZONTE + 1):
        roe_t = roe0 + (roe_h - roe0) * t / ER_HORIZONTE
        vp += (roe_t - ke) * bvt / (1.0 + ke) ** t
        bvt *= 1.0 + (1.0 - payout) * roe_t
    vp += (roe_h - ke) * bvt / ke / (1.0 + ke) ** ER_HORIZONTE
    topes = [f"ROE inicial topado a {ER_ROE_MAX * 100:.0f} %"] if eps / bv > ER_ROE_MAX else []
    return _res("exceso_retorno", bv + vp, ke=ke, roe=roe0, payout=payout, topes=topes)


def calcular_modelos(entradas: Any, params: Any = None, escenario: str = "medio") -> list[dict]:
    """Los 15 modelos (en el orden de ``MODELOS``) del ``escenario`` ("medio" por defecto o "pesimista"). Funcion pura;
    nunca lanza por datos faltantes.

    Cada dict: id, nombre, familia, precio_estimado (float|None), aplicable, motivo_exclusion (+ datos del modelo).
    Los ids ``dcf_5y_*`` son la variante corta (mismo motor, valor terminal en el anio 5); ``dcf_10y_*`` el motor completo."""
    _validar_escenario(escenario)
    e, p = _como_entradas(entradas), _como_params(params)
    tasas = calcular_tasas(e, p, escenario)
    financiera = es_financiera(e.sector, e.industria, e.ticker)
    out: list[dict] = []
    for id_, _, _ in MODELOS:
        if financiera and id_ in MODELOS_NO_FINANCIERAS:
            out.append(_res(id_, motivo="no aplica a bancos/aseguradoras (EBITDA y FCF no son significativos)"))
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                if id_.startswith("dcf_"):
                    partes = id_.split("_")      # dcf_<5y|10y>_<fcf|ebitda|revenue>[_exit]
                    r = _modelo_dcf(id_, partes[2], HORIZONTES[partes[1]], e, p, tasas, escenario, partes[-1] == "exit")
                elif id_ in ("pe", "ev_ebitda", "ev_revenue", "ev_ocf", "ev_fcf", "p_s", "p_ffo", "pb", "p_fcf"):
                    r = _modelo_multiplo(id_, id_, e, p, escenario)
                elif id_ == "exceso_retorno":
                    r = _modelo_exceso_retorno(e, p, tasas)
                elif id_ == "ddm":
                    r = _modelo_ddm(e, p, tasas)
                elif id_ == "epv":
                    r = _modelo_epv(e, p, tasas, escenario)
                elif id_ == "graham":
                    r = _modelo_graham(e)
                else:
                    r = _modelo_lynch(e, escenario)
        except Exception as ex:  # noqa: BLE001  (un modelo roto no tumba al resto)
            r = _res(id_, motivo=f"error de calculo: {type(ex).__name__}")
        if e.moneda_conflicto and not r["aplicable"] and any(
                k in (r["motivo_exclusion"] or "") for k in ("no disponible", "historia insuficiente")):
            r["motivo_exclusion"] = e.moneda_conflicto  # la causa real: faltan fundamentales en la moneda del precio
        out.append(r)
    return out


# --- Agregacion ------------------------------------------------------------------------------------------------
def clasificar_incertidumbre(cv: float | None, n_usados: int, n_grupos: int | None = None) -> str:
    """Baja (CV < CV_BAJO), Media (CV_BAJO..CV_ALTO), Alta (CV > CV_ALTO o menos de MIN_MODELOS_CONFIABLE modelos).

    Si se informa ``n_grupos`` y es < ``MIN_FAMILIAS_BAJA``, "Baja" se degrada a "Media": los modelos de pocas familias
    comparten cifras de entrada y coinciden por construccion (falsa tranquilidad)."""
    if cv is None or n_usados < MIN_MODELOS_CONFIABLE or cv > CV_ALTO:
        return "Alta"
    if cv < CV_BAJO:
        return "Media" if n_grupos is not None and n_grupos < MIN_FAMILIAS_BAJA else "Baja"
    return "Media"



def pesos_familias_dinamicos(n_por_familia: dict[str, int]) -> dict[str, float]:
    """Peso de cada familia presente: proporcional a ``min(n_f, N_CAP_FAMILIA) ** PESO_FAMILIA_EXPONENTE`` (n_f = modelos
    usados), con piso ``PESO_FAMILIA_MIN``. Una familia con 1 modelo ya no pesa 1/3 como una con 6 DCF; y como el exponente
    es < 1 tampoco se vuelve al promedio simple, donde 6 DCF correlacionados (mismo WACC/g/crecimiento) valdrian 50 %."""
    raw = {g: float(min(n, N_CAP_FAMILIA)) ** PESO_FAMILIA_EXPONENTE for g, n in n_por_familia.items() if n > 0}
    if not raw:
        return {}
    tot = sum(raw.values())
    w = {g: r / tot for g, r in raw.items()}
    bajos = [g for g in w if w[g] < PESO_FAMILIA_MIN]
    if bajos and len(bajos) < len(w):
        altos = [g for g in w if g not in bajos]
        resto, tot_a = 1.0 - PESO_FAMILIA_MIN * len(bajos), sum(raw[g] for g in altos)
        w = {**{g: PESO_FAMILIA_MIN for g in bajos}, **{g: resto * raw[g] / tot_a for g in altos}}
    return w


def agregar_valor_justo(resultados_modelos: list[dict], modelos_activos: list[str] | None = None,
                        margen_seguridad: float = MARGEN_SEGURIDAD_DEFECTO,
                        precio_actual: float | None = None) -> dict:
    """Consolida los modelos en un unico valor justo (funcion pura, sin red).

    Pasos (la consolidacion usa ``pesos_familias_dinamicos``, no 1/3 fijo): filtra por ``modelos_activos`` (None = todos; lista vacia = ninguno) -> descarta no aplicables o precio <= 0
    -> con >= ``MIN_MODELOS_IQR`` validos excluye outliers (IQR) -> ``fair_value`` = PROMEDIO IGUALANDO FAMILIAS:
    media de cada grupo (DCF / Multiplos / Valor-Dividendos) y media de esas medias, es decir 1/3 cada una; si un
    grupo no tiene modelos usados se renormaliza entre los restantes (``pesos_familias``). Si algun modelo no trae
    ``familia`` no se puede igualar y se usa el promedio simple (``metodo`` lo dice).
    Informacion complementaria (mismos modelos usados): ``promedio_simple``, ``mediana``, ``submedias``, ``cv`` y
    ``incertidumbre`` (CV poblacional de los modelos usados + regla de degradacion por familias).
    ``n_validos`` cuenta los validos ANTES del IQR; ``modelos_no_aplicables`` = ids sin precio valido;
    ``modelos_desactivados`` = ids aplicables que el usuario no incluyo (un id nunca esta en ambas listas).
    El ``margen_seguridad`` se acota a [MARGEN_SEGURIDAD_MIN, MARGEN_SEGURIDAD_MAX]."""
    margen_seguridad = _clip(_f(margen_seguridad) if _f(margen_seguridad) is not None else MARGEN_SEGURIDAD_DEFECTO,
                             MARGEN_SEGURIDAD_MIN, MARGEN_SEGURIDAD_MAX)
    resultados = list(resultados_modelos or [])
    activos = None if modelos_activos is None else set(modelos_activos)
    no_aplicables, validos, desactivados = [], {}, []
    for r in resultados:
        px = _f(r.get("precio_estimado"))
        ok = bool(r.get("aplicable")) and px is not None and px > 0
        if not ok:
            no_aplicables.append(r["id"])
        elif activos is None or r["id"] in activos:
            validos[r["id"]] = px
        else:
            desactivados.append(r["id"])
    outliers: list[str] = []
    valla = None
    fuera_mediana: list[str] = []
    if DESVIO_MEDIANA_MAX is not None and len(validos) >= MIN_MODELOS_IQR:
        med0 = float(np.median(list(validos.values())))
        if FILTRO_MEDIANA_MODO == "familias":
            _por = {}
            for r_ in resultados:
                if r_["id"] in validos:
                    _por.setdefault(GRUPOS_FAMILIA.get(r_.get("familia"), r_.get("familia")), []).append(validos[r_["id"]])
            med0 = float(np.median([float(np.median(v_)) for v_ in _por.values()]))
        fuera_mediana = [k for k, v in validos.items() if abs(v / med0 - 1.0) > DESVIO_MEDIANA_MAX]
    base_iqr = {k: v for k, v in validos.items() if k not in fuera_mediana}
    usados = dict(base_iqr)
    if len(base_iqr) >= MIN_MODELOS_IQR:
        vals = np.array(list(base_iqr.values()), dtype=float)
        q1, q3 = np.percentile(vals, [25, 75])
        fam_de = {r["id"]: r.get("familia") for r in resultados}

        def fuera(k_iqr):
            ancho = max(k_iqr * (q3 - q1), IQR_PISO_REL * float(np.median(vals)))
            return [k for k, v in base_iqr.items() if v < q1 - ancho or v > q3 + ancho]
        outliers = fuera(IQR_K)
        g_ = lambda k: GRUPOS_FAMILIA.get(fam_de.get(k), fam_de.get(k))  # noqa: E731
        n_fam, x_fam = {}, {}
        for k in base_iqr:
            n_fam[g_(k)] = n_fam.get(g_(k), 0) + 1
        for k in outliers:
            x_fam[g_(k)] = x_fam.get(g_(k), 0) + 1
        valla = IQR_K
        if len(outliers) >= 2 and (len(outliers) > MAX_FRAC_OUTLIERS * len(base_iqr)
                                   or any(f_ is not None and n_fam[f_] >= 3 and n >= MAX_FRAC_FAMILIA * n_fam[f_]
                                          for f_, n in x_fam.items())):
            valla = IQR_K_EXTREMO                   # distribucion sesgada/bimodal: solo se excluyen los far-out
            outliers = fuera(IQR_K_EXTREMO)
        usados = {k: v for k, v in base_iqr.items() if k not in outliers}
    outliers = fuera_mediana + outliers          # modelos_outlier = union (primero +-80 % de la mediana, luego IQR)
    fam_de = {r["id"]: r.get("familia") for r in resultados}
    familias = [] if any(fam_de.get(k) is None for k in usados) else sorted({GRUPOS_FAMILIA.get(fam_de[k], fam_de[k]) for k in usados},
                                                                           key=lambda x: (GRUPOS + (x,)).index(x))
    cv_pre = None
    if validos:
        vv = np.array(list(validos.values()), dtype=float)
        cv_pre = float(vv.std(ddof=0) / vv.mean()) if vv.mean() > 0 else None
    base = {"fair_value": None, "upside_pct": None, "margin_of_safety_price": None, "incertidumbre": "Alta",
            "cv": None, "cv_prefiltro": cv_pre, "n_validos": len(validos), "n_usados": len(usados),
            "modelos_usados": list(usados), "familias_usadas": familias,
            "modelos_outlier": outliers, "modelos_outlier_mediana": fuera_mediana, "valla_iqr_k": valla,
            "modelos_desactivados": desactivados,
            "modelos_no_aplicables": no_aplicables, "margen_seguridad": margen_seguridad,
            "precio_actual": _f(precio_actual), "motivo": None, "rango": None, "metodo": None,
            "promedio_simple": None, "mediana": None, "submedias": {}, "pesos_familias": {}, "n_por_familia": {},
            "rango_modelos": {"min": None, "max": None, "n": 0}}
    if not usados:
        sin_activos = activos is not None and not any(r["id"] in activos for r in resultados)
        base["motivo"] = ("ningún modelo activo" if sin_activos
                          else "ningún modelo válido: todos desactivados o no aplicables")
        return base
    v = np.array(list(usados.values()), dtype=float)
    mu = float(v.mean())
    sigma = float(v.std(ddof=0))
    cv = sigma / mu if mu > 0 else None
    px = _f(precio_actual)
    n_grupos = len(familias) if familias else None
    if familias:
        por_grupo: dict[str, list[float]] = {}
        for k, val in usados.items():
            por_grupo.setdefault(GRUPOS_FAMILIA.get(fam_de[k], fam_de[k]), []).append(val)
        sub = {g: float(np.mean(por_grupo[g])) for g in GRUPOS if g in por_grupo}
        n_f = {g: len(por_grupo[g]) for g in sub}
        pesos = pesos_familias_dinamicos(n_f)
        fv_ = float(sum(pesos[g] * sub[g] for g in sub))
        base.update(metodo="familias_ponderadas", submedias=sub, pesos_familias=pesos, n_por_familia=n_f)
    else:
        fv_ = mu
        base.update(metodo="promedio_simple")
    base["rango_modelos"] = {"min": float(v.min()), "max": float(v.max()), "n": len(usados)}
    base.update(fair_value=fv_, cv=cv, incertidumbre=clasificar_incertidumbre(cv, len(usados), n_grupos),
                promedio_simple=mu, mediana=float(np.median(v)),
                margin_of_safety_price=fv_ * (1.0 - margen_seguridad), rango=(float(v.min()), float(v.max())),
                upside_pct=(fv_ - px) / px * 100.0 if px is not None and px > 0 else None)
    return base



def complementarias(agregado: dict, modelos: list[dict] | None = None) -> dict | None:
    """Estadisticas INFORMATIVAS: promedio simple, mediana, submedias por grupo de familia y promedio igualando grupos
    (que desde el motor de escenarios es el propio ``fair_value`` cuando hay familias). Los modelos no son independientes:
    6 DCF comparten WACC/g/crecimiento y los de Valor comparten EPS y valor contable, asi que N modelos no son N
    confirmaciones. None sin modelos usados."""
    modelos = modelos if modelos is not None else (agregado or {}).get("modelos") or []
    usados = set((agregado or {}).get("modelos_usados") or [])
    por_grupo: dict[str, list[float]] = {}
    todos: list[float] = []
    for m in modelos:
        if m["id"] in usados and _f(m.get("precio_estimado")) is not None:
            por_grupo.setdefault(GRUPOS_FAMILIA.get(m.get("familia"), m.get("familia")), []).append(float(m["precio_estimado"]))
            todos.append(float(m["precio_estimado"]))
    if not todos:
        return None
    sub = {g: float(np.mean(por_grupo[g])) for g in GRUPOS if g in por_grupo}
    prom_fam = float(np.mean(list(sub.values())))
    px = _f((agregado or {}).get("precio_actual"))
    up = (lambda x: (x - px) / px * 100.0 if px and px > 0 else None)  # noqa: E731
    simple = float(np.mean(todos))
    return {"mediana": float(np.median(todos)), "promedio_simple": simple, "submedias": sub,
            "n_por_grupo": {g: len(por_grupo[g]) for g in sub}, "promedio_familias": prom_fam,
            "upside_mediana": up(float(np.median(todos))), "upside_promedio_simple": up(simple),
            "upside_promedio_familias": up(prom_fam)}



def _valor_dcf(e: EntradasValoracion, p: ParametrosValoracion, id_: str) -> float | None:
    _, anios, base = id_.split("_")[:3]
    r = _modelo_dcf(id_, base, HORIZONTES[anios], e, p, calcular_tasas(e, p, "medio"), "medio")
    return r["precio_estimado"] if r["aplicable"] else None


def _biseccion(f, lo: float, hi: float, objetivo: float, creciente: bool, it: int = 60) -> float | None:
    """Raiz de f(x) = objetivo en [lo, hi] por biseccion (f monotona); None si el objetivo no esta en el rango."""
    flo, fhi = f(lo), f(hi)
    if flo is None or fhi is None:
        return None
    a, b = (flo, fhi) if creciente else (fhi, flo)
    if not a <= objetivo <= b:
        return None
    for _ in range(it):
        mid = (lo + hi) / 2
        fm = f(mid)
        if fm is None:
            return None
        if (fm < objetivo) == creciente:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2



def dcf_inverso(entradas: Any, params: Any = None, precio: float | None = None, modelo: str = "dcf_10y_fcf") -> dict:
    """DCF inverso (funcion pura, escenario Medio): WACC y crecimiento de la etapa 1 que igualan el ``modelo`` DCF al
    precio.

    ``wacc_implicito``: el WACC (con g∞ y crecimiento usados) que da exactamente el precio; ``g0_implicito``: el
    crecimiento de la etapa 1 (sin tope; con el WACC usado) que lo da. Cada uno es None si no existe en su rango (WACC en
    [g∞ + ``DIF_MIN_WACC_G_DCF``, 40 %]; crecimiento en [-20 %, 60 %]) o si el modelo no aplica. Lectura: si el WACC
    implicito es menor o el crecimiento implicito mayor que los usados, el mercado descuenta menos riesgo o mas
    crecimiento que estos supuestos."""
    e, p = _como_entradas(entradas), _como_params(params)
    px = _f(precio) if precio is not None else _f(e.precio)
    out = {"modelo": modelo, "precio": px, "wacc_usado": None, "wacc_implicito": None, "g0_usado": None,
           "g0_implicito": None, "valor_con_supuestos": None}
    if not px or px <= 0 or modelo not in IDS_MODELOS or not modelo.startswith("dcf_") or modelo.endswith("revenue") \
            or modelo.endswith("ebitda"):
        return out
    tasas = calcular_tasas(e, p, "medio")
    out["wacc_usado"] = tasas["wacc"]
    out["valor_con_supuestos"] = _valor_dcf(e, p, modelo)
    g0u = crecimiento_etapa1(e.hist_fcf, e.crec_forward_beneficios, tasas["g"], "medio")["g1"]
    out["g0_usado"] = p.crecimiento_inicial if p.crecimiento_inicial is not None else g0u
    out["wacc_implicito"] = _biseccion(lambda w: _valor_dcf(e, p.con(wacc=w), modelo), tasas["g"] + DIF_MIN_WACC_G_DCF, 0.40,
                                       px, creciente=False)
    out["g0_implicito"] = _biseccion(lambda g0: _valor_dcf(e, p.con(crecimiento_inicial=g0), modelo), -0.20, 0.60, px,
                                     creciente=True)
    return out



def valor_justo(entradas: Any, params: Any = None, modelos_activos: list[str] | None = None,
                precio_actual: float | None = None, escenario: str = "medio") -> dict:
    """Atajo: ``calcular_modelos`` + ``agregar_valor_justo`` (escenario Medio por defecto) con el margen de ``params``."""
    e, p = _como_entradas(entradas), _como_params(params)
    px = precio_actual if precio_actual is not None else e.precio
    modelos = calcular_modelos(e, p, escenario)
    agg = agregar_valor_justo(modelos, modelos_activos, p.margen_seguridad, px)
    agg["modelos"] = modelos
    return agg


AVISO_ESCENARIOS = ("Los escenarios Medio y Pesimista son SUPUESTOS DE ESCENARIO (tasas, crecimientos, topes y "
                    "compresión de múltiplos fijados de antemano), no predicciones. Solo existen estos dos.")


PERFILES = {"pre_rentable": "Pre-rentable", "financiero": "Financiero", "reit": "REIT", "intensivo_capital": "Intensivo en capital",
            "tech_asset_light": "Tech / asset-light", "general": "General"}
_RE_ASSET_LIGHT = re.compile(r"software|internet|information technology|interactive media|entertainment", re.I)


def perfil_valoracion(entradas: Any) -> dict:
    """Enrutador por sector/industria/metricas. Todos los modelos se siguen CALCULANDO y mostrando; el perfil solo decide cuales
    entran ACTIVOS por defecto. Devuelve ``{"id", "nombre", "descripcion", "modelos_por_defecto", "desactivados_por_defecto"
    ({id: motivo}), "reglas_aplicadas" ([str])}``.

    Orden de clasificacion: pre-rentable (EPS <= 0 y FCF <= 0) > financiero (``es_financiera``) > REIT (sector Real Estate) >
    intensivo en capital (``_es_intensivo``) > Tech/asset-light (sector Technology/Communication Services, industria
    Software/Internet/Media, o P/B > 7x con FCF > 0 en sectores sin regla de P/B; sin manufactura pesada: capex/ingresos < 12 %) >
    general. Reglas globales: DDM desactivado si el dividend yield < 1.5 %; p_ffo solo en REIT; exceso_retorno solo en financieras;
    p_s solo en pre-rentables."""
    e = _como_entradas(entradas)
    sec, ind = e.sector or "", e.industria or ""
    eps, fcf = _f(e.eps_ltm), _f(e.fcf_ltm)
    cx, rev, px, bv = _f(e.capex_ltm), _f(e.ingresos_ltm), _f(e.precio), _f(e.bvps)
    pesada = bool(cx is not None and rev and rev > 0 and cx / rev >= CAPEX_REV_PESADA)
    pb = px / bv if px and bv and bv > 0 else None
    reglas: list[str] = []
    off: dict[str, str] = {}

    def apagar(ids, motivo):
        for i in ids:
            off.setdefault(i, motivo)
    if eps is not None and fcf is not None and eps <= 0 and fcf <= 0:
        pid = "pre_rentable"
        reglas.append("EPS <= 0 y FCF <= 0: solo multiplos de ingresos")
        apagar([i for i in IDS_MODELOS if i not in ("ev_revenue", "p_s")], "perfil pre-rentable: sin ganancias ni flujo se valora solo por ventas")
    elif es_financiera(sec, ind, e.ticker):
        pid = "financiero"
        reglas.append("banco/aseguradora: retorno en exceso, P/B, P/E forward y DDM")
        apagar([i for i in IDS_MODELOS if i not in ("exceso_retorno", "pb", "pe", "ddm")],
               "perfil financiero: EBITDA/FCF no son significativos; se usa retorno en exceso, P/B, P/E y DDM")
    elif sec == "Real Estate":
        pid = "reit"
        reglas.append("REIT: P/FFO (beneficio neto + D&A, aproximacion), DDM, EV/EBITDA y P/B; sin P/E GAAP, Graham ni DCF/multiplos de flujo")
        apagar(["pe"], "perfil REIT: el EPS GAAP incluye la depreciacion inmobiliaria; se usa P/FFO")
        apagar(["graham"], "perfil REIT: el valor contable historico no refleja el valor de los inmuebles")
        apagar([i for i in IDS_MODELOS if i not in ("p_ffo", "ddm", "ev_ebitda", "pb")],
               "perfil REIT: se valora por P/FFO, dividendos, EV/EBITDA y P/B (el FCF resta adquisiciones de inmuebles y los "
               "multiplos de ingresos/OCF/DCF no son comparables entre REITs apalancados)")
    elif _es_intensivo(e):
        pid = "intensivo_capital"
        reglas.append("intensivo en capital/ciclico: capex inicial del DCF normalizado si supera en > 40 % el promedio de 3 anios")
        cn = _capex_normalizado(e)
        if cn:
            reglas.append(f"capex normalizado: {cn['capex_norm']:,.0f} (exceso {cn['exceso']:,.0f} tratado como expansion ciclica)")
    elif not pesada and (sec in ("Technology", "Communication Services") or _RE_ASSET_LIGHT.search(ind)
                         or (pb is not None and pb > PB_ASSET_LIGHT and fcf is not None and fcf > 0
                             and sec not in SECTORES_SIN_REGLA_PB)):
        pid = "tech_asset_light"
        reglas.append("asset-light/tech/software/media: Graham y P/B desactivados; DCF (perpetuidad y salida), P/E forward, EV/FCF y EV/EBITDA")
        apagar(["graham", "pb"], "perfil asset-light: el valor contable no captura intangibles ni recompras")
    else:
        pid = "general"
    if pid != "reit":
        apagar(["p_ffo"], "P/FFO es solo para REIT")
    if pid != "financiero":
        apagar(["exceso_retorno"], "retorno en exceso es para bancos y aseguradoras")
    if pid != "pre_rentable":
        apagar(["p_s"], "P/S solo para empresas pre-rentables (los multiplos de ingresos EV/Ingresos ya cubren el resto)")
    yld = _f(e.dividend_yield)
    if yld is None and _f(e.dividendo_anual) is not None and px:
        yld = float(e.dividendo_anual) / px
    if yld is not None and yld < DDM_YIELD_MIN_PERFIL and "ddm" not in off:
        off["ddm"] = f"dividend yield {yld * 100:.2f} % < {DDM_YIELD_MIN_PERFIL * 100:.1f} %: el DDM no es informativo"
        reglas.append(f"DDM desactivado (dividend yield {yld * 100:.2f} % < {DDM_YIELD_MIN_PERFIL * 100:.1f} %)")
    descr = {"pre_rentable": "Sin ganancias ni flujo de caja: solo multiplos de ingresos.",
             "financiero": "Banco/aseguradora: retorno en exceso, P/B, P/E y dividendos.",
             "reit": "REIT: P/FFO, dividendos, EV/EBITDA y P/B.",
             "intensivo_capital": "Capital intensivo o ciclico: todos los modelos, con capex inicial normalizado en el DCF.",
             "tech_asset_light": "Tecnologia/software/medios: DCF, P/E forward, EV/FCF y EV/EBITDA; sin Graham ni P/B.",
             "general": "Perfil general: todos los modelos aplicables."}[pid]
    return {"id": pid, "nombre": PERFILES[pid], "descripcion": descr,
            "modelos_por_defecto": [i for i in IDS_MODELOS if i not in off], "desactivados_por_defecto": dict(off),
            "reglas_aplicadas": reglas}


def calcular_escenarios(entradas: Any, params: Any = None, modelos_activos: list[str] | None = None,
                        margen_seguridad: float | None = None, precio_actual: float | None = None) -> dict:
    """Valor justo en los dos escenarios (funcion pura y sin red: recalcular con otros WACC/g/sliders es instantaneo).

    Devuelve ``{"medio": agg, "pesimista": agg, "modelos": [...], "supuestos": {...}, "escenarios": ("medio",
    "pesimista"), "aviso": str}``. Cada ``agg`` es el de ``agregar_valor_justo`` (+ ``modelos`` y ``complementarias``).
    ``modelos`` trae por modelo: id, nombre, familia, ``aplicable`` (en algun escenario), ``motivo``, ``precio_medio``,
    ``precio_pesimista``, ``aplicable_medio/_pesimista``, ``motivo_medio/_pesimista``, ``topes_medio/_pesimista``,
    ``activo``. ``supuestos`` = {"medio": ..., "pesimista": ..., "avisos": [...], "nota": ...}. Los sliders del usuario
    (``params``: wacc, g, rf, erp, multiplos objetivo) sobreescriben el Medio; el Pesimista se deriva del Medio vigente.
    ``margen_seguridad`` None => ``params.margen_seguridad`` (0.25 por defecto)."""
    e, p = _como_entradas(entradas), _como_params(params)
    perfil = perfil_valoracion(e)
    if modelos_activos is None:          # sin seleccion manual: los activos por defecto del perfil
        modelos_activos = list(perfil["modelos_por_defecto"])
    mos = margen_seguridad if margen_seguridad is not None else p.margen_seguridad
    px = precio_actual if precio_actual is not None else e.precio
    ms = {esc: calcular_modelos(e, p, esc) for esc in ESCENARIOS}
    out: dict[str, Any] = {}
    for esc in ESCENARIOS:
        agg = agregar_valor_justo(ms[esc], modelos_activos, mos, px)
        agg["modelos"] = ms[esc]
        agg["complementarias"] = complementarias(agg, ms[esc])
        agg["escenario"] = esc
        out[esc] = agg
    activos = None if modelos_activos is None else set(modelos_activos)
    modelos = []
    for m, q in zip(ms["medio"], ms["pesimista"]):
        modelos.append({"id": m["id"], "nombre": m["nombre"], "familia": m["familia"],
                        "aplicable": bool(m["aplicable"] or q["aplicable"]),
                        "motivo": m["motivo_exclusion"] or q["motivo_exclusion"],
                        "aplicable_medio": m["aplicable"], "aplicable_pesimista": q["aplicable"],
                        "motivo_medio": m["motivo_exclusion"], "motivo_pesimista": q["motivo_exclusion"],
                        "precio_medio": m["precio_estimado"], "precio_pesimista": q["precio_estimado"],
                        "topes_medio": m["topes"], "topes_pesimista": q["topes"],
                        "activo": activos is None or m["id"] in activos,
                        "activo_por_defecto": m["id"] not in perfil["desactivados_por_defecto"],
                        "motivo_perfil": perfil["desactivados_por_defecto"].get(m["id"])})
    sup = {esc: supuestos(e, p, esc) for esc in ESCENARIOS}
    out["modelos"] = modelos
    out["supuestos"] = {**sup, "avisos": list(sup["medio"]["avisos"]), "nota": AVISO_ESCENARIOS,
                        "modo": e.modo, "anios_historia": e.anios_historia}
    out["escenarios"] = ESCENARIOS
    out["perfil"] = perfil
    out["aviso"] = AVISO_ESCENARIOS
    out["rango_modelos"] = out["medio"]["rango_modelos"]      # {"min","max","n"} de los modelos usados del Medio
    out["piso_pesimista"] = out["pesimista"]["fair_value"]
    return out


# --- Extraccion de entradas (reutiliza los helpers XBRL de valuation_floors) ----------------------------------
_REV = ["us-gaap:Revenues", "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
        "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax", "us-gaap:SalesRevenueNet",
        "us-gaap:SalesRevenueGoodsNet"]
_OCF = ["us-gaap:NetCashProvidedByUsedInOperatingActivities",
        "us-gaap:NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]
_CAPEX = ["us-gaap:PaymentsToAcquirePropertyPlantAndEquipment", "us-gaap:PaymentsToAcquireProductiveAssets",
          "us-gaap:PaymentsToAcquireOtherPropertyPlantAndEquipment"]
_EBIT = ["us-gaap:OperatingIncomeLoss"]
_DA = ["us-gaap:DepreciationDepletionAndAmortization", "us-gaap:DepreciationAndAmortization",
       "us-gaap:DepreciationAmortizationAndAccretionNet", "us-gaap:Depreciation"]
_EPS = ["us-gaap:EarningsPerShareDiluted"]
_INTERES = ["us-gaap:InterestExpense", "us-gaap:InterestExpenseNonoperating", "us-gaap:InterestExpenseDebt",
            "us-gaap:InterestAndDebtExpense"]
_IMPUESTO = ["us-gaap:IncomeTaxExpenseBenefit"]
_ANTES_IMP = ["us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
              "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"]
_EQUITY = ["us-gaap:StockholdersEquity", "us-gaap:StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]
_ACTIVO_CORR, _PASIVO_CORR = ["us-gaap:AssetsCurrent"], ["us-gaap:LiabilitiesCurrent"]
_CAJA_TOTAL = ["us-gaap:CashCashEquivalentsAndShortTermInvestments"]
_CAJA_EFECTIVO = ["us-gaap:CashAndCashEquivalentsAtCarryingValue"]
# Inversiones corrientes: el primer concepto presente en cada fecha (cada emisor usa uno distinto).
_CAJA_INVERSIONES = ["us-gaap:MarketableSecuritiesCurrent", "us-gaap:ShortTermInvestments",
                     "us-gaap:AvailableForSaleSecuritiesDebtSecuritiesCurrent",
                     "us-gaap:AvailableForSaleSecuritiesDebtSecurities", "us-gaap:MarketableSecurities"]
_DEUDA_CP = ["us-gaap:CommercialPaper", "us-gaap:ShortTermBorrowings"]
_ACCIONES_DIL = "us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding"
_ACCIONES_BAS = "us-gaap:WeightedAverageNumberOfSharesOutstandingBasic"
_ACCIONES_DEI = "dei:EntityCommonStockSharesOutstanding"


def _vf():
    from src.levels import valuation_floors as vf
    return vf


def _flujo(facts, conceptos, splits=None, ajusta=False) -> pd.Series:
    """Flujo trimestral aislado; los conceptos de menor prioridad solo rellenan fechas que faltan."""
    vf = _vf()
    out: dict = {}
    for c in reversed(conceptos):
        s = vf._flujo_trimestral(facts, c, splits, ajusta)
        out.update(s.to_dict())
    return _corregir_q4_anual(pd.Series(out, dtype=float).sort_index()) if out else pd.Series(dtype=float)


def _corregir_q4_anual(q: pd.Series) -> pd.Series:
    """Corrige un "trimestre" que en realidad es el ANUAL sin diferenciar (el helper de valuation_floors deja Q4 = FY cuando
    falta el acumulado de 9 meses; p. ej. MSFT 2016-06: OCF 33.3 B en un trimestre). Si un valor excede 2.5x la mediana de
    sus vecinos y ``valor - suma de los 3 trimestres previos`` cae entre 0.3x y 3x esa mediana, se reemplaza por esa
    diferencia (la resta que faltaba). Sin ese ajuste, un TTM con un anio incluido de mas distorsiona FCF/EBITDA historicos."""
    if len(q) < 6:
        return q
    v = q.to_numpy(dtype=float).copy()
    for i in range(3, len(v)):
        vec = [v[j] for j in range(max(0, i - 4), min(len(v), i + 5)) if j != i]
        pos = [x for x in vec if x > 0]
        if len(pos) < 4 or v[i] <= 0:
            continue
        med = float(np.median(pos))
        if v[i] > 2.5 * med:
            d = v[i] - v[i - 3:i].sum()
            if 0.3 * med <= d <= 3.0 * med:
                v[i] = d
    return pd.Series(v, index=q.index)


def _instante(facts, conceptos) -> pd.Series:
    vf = _vf()
    out: dict = {}
    for c in reversed(conceptos):
        s = vf._serie_concepto(facts, c, "instant")
        if not s.empty:
            out.update(s.set_index("period_end")["numeric_value"].to_dict())
    return pd.Series(out, dtype=float).sort_index() if out else pd.Series(dtype=float)


def _sin_huecos(q: pd.Series, n: int) -> bool:
    """Los ultimos ``n`` trimestres son consecutivos (60-130 dias entre cierres)."""
    if len(q) < n:
        return False
    d = pd.Series(q.index[-n:]).diff().dropna().dt.days
    return bool(((d >= 60) & (d <= 130)).all())


def _ltm(q: pd.Series) -> float | None:
    return float(q.tail(4).sum()) if _sin_huecos(q, 4) else None


def _anual(q: pd.Series, k: int) -> tuple[float, pd.Timestamp] | None:
    """Suma de 4 trimestres consecutivos que terminan ``k`` anios antes del ultimo (None si no hay datos)."""
    fin = len(q) - 4 * k
    if fin < 4:
        return None
    ventana = q.iloc[fin - 4:fin]
    d = pd.Series(ventana.index).diff().dropna().dt.days
    if not ((d >= 60) & (d <= 130)).all():
        return None
    return float(ventana.sum()), ventana.index[-1]


def _historia(q: pd.Series, n: int = ANIOS_HISTORIA + 1) -> list[float]:
    """Valores anuales LTM de mas antiguo a mas reciente (se detiene en el primer hueco)."""
    out = []
    for k in range(n):
        a = _anual(q, k)
        if a is None:
            break
        out.append(a[0])
    return out[::-1]


def _asof(s: pd.Series, fecha: pd.Timestamp, max_dias: int = 140) -> float | None:
    """Ultimo valor de ``s`` en o antes de ``fecha`` (max ``max_dias`` de antiguedad)."""
    if s is None or s.empty:
        return None
    s2 = s[s.index <= fecha]
    if s2.empty or (fecha - s2.index[-1]).days > max_dias:
        return None
    return float(s2.iloc[-1])


def _caja_serie(facts) -> pd.Series:
    """Caja + inversiones corrientes por fecha: el total tageado si existe; si no, la suma de componentes."""
    total = _instante(facts, _CAJA_TOTAL)
    comps = [_instante(facts, lista) for lista in (_CAJA_EFECTIVO, _CAJA_INVERSIONES)]
    comps = [c for c in comps if not c.empty]
    fechas = sorted(set(total.index).union(*[set(c.index) for c in comps])) if (comps or not total.empty) else []
    vals = {}
    for d in fechas:
        if d in total.index:
            vals[d] = float(total[d])
        else:
            parte = [float(c[d]) for c in comps if d in c.index]
            if parte:
                vals[d] = sum(parte)
    return pd.Series(vals, dtype=float).sort_index()


def _deuda_serie(facts) -> pd.Series:
    """Deuda financiera: largo plazo total (+ papel comercial / prestamos corto plazo). Sin arrendamientos."""
    lt_tot = _instante(facts, ["us-gaap:LongTermDebt", "us-gaap:LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"])
    lt_nc = _instante(facts, ["us-gaap:LongTermDebtNoncurrent", "us-gaap:LongTermDebtAndCapitalLeaseObligations"])
    lt_c = _instante(facts, ["us-gaap:LongTermDebtCurrent", "us-gaap:LongTermDebtAndCapitalLeaseObligationsCurrent",
                             "us-gaap:DebtCurrent"])
    cp = _instante(facts, _DEUDA_CP)
    fechas = sorted(set(lt_tot.index) | set(lt_nc.index) | set(cp.index))
    vals = {}
    for d in fechas:
        if d in lt_tot.index:
            base = float(lt_tot[d])
        elif d in lt_nc.index:
            base = float(lt_nc[d]) + (float(lt_c[d]) if d in lt_c.index else 0.0)
        elif d in cp.index:
            base = 0.0
        else:
            continue
        vals[d] = base + (float(cp[d]) if d in cp.index else 0.0)
    return pd.Series(vals, dtype=float).sort_index()


_ACCIONES_IFRS = "ifrs-full:WeightedAverageShares"


def _acciones_serie(facts, splits, conceptos=(_ACCIONES_DIL, _ACCIONES_IFRS)) -> pd.Series:
    """Acciones promedio ponderado por trimestre (y anual como respaldo), ajustadas por splits posteriores.

    ``conceptos`` por prioridad: con (diluido, basico) el basico solo rellena las fechas en que el diluido falta (p. ej.
    XOM dejo de etiquetar el diluido en 2013)."""
    vf = _vf()
    out: dict = {}
    for c in reversed(conceptos):
        s = vf._serie_concepto(facts, c, "duration")
        if s.empty:
            continue
        fac = s["ref_filing"].apply(lambda t: vf._factor_split(splits, t + pd.Timedelta(days=REZAGO_PUBLICACION_DIAS)))
        s = s.assign(v=s["numeric_value"] * fac)
        q = s[s["dur"] <= 110].set_index("period_end")["v"].to_dict()
        for _, r in s[(s["dur"] >= 350) & (s["dur"] <= 380)].iterrows():
            q.setdefault(r["period_end"], r["v"])
        out.update(q)
    return pd.Series(out, dtype=float).sort_index() if out else pd.Series(dtype=float)


def _acciones_portada(facts, fecha: pd.Timestamp) -> float | None:
    """Acciones en circulacion de la portada del 10-Q/10-K (``dei:EntityCommonStockSharesOutstanding``) del ultimo periodo.

    None si no hay, si esta lejos de ``fecha`` o si hay varios valores distintos en la misma fecha (varias clases de
    acciones: las filas no traen la dimension de clase, asi que no se puede sumar con seguridad)."""
    f = facts[facts["concept"] == _ACCIONES_DEI].dropna(subset=["numeric_value"])
    if f.empty:
        return None
    ult = f["period_end"].max()
    if abs((ult - fecha).days) > 200:
        return None
    vals = f[f["period_end"] == ult]["numeric_value"].unique()
    return float(vals[0]) if len(vals) == 1 and vals[0] > 0 else None


def _precio_sin_ajuste_dividendos(df: pd.DataFrame) -> pd.Series:
    """Precio dividido por el factor acumulado de dividendos (yfinance ``auto_adjust`` ajusta el pasado).

    adj_t = raw_t * F_t con F_{d-1} = F_d / (1 + F_d*D/adj_{d-1}) hacia atras desde cada ex-dividendo d. Conserva el ajuste
    por splits (los EPS XBRL tambien se ajustan por splits). Sin columna ``Dividends`` devuelve el Close tal cual."""
    close = df["Close"].astype(float)
    if "Dividends" not in df.columns:
        return close
    adj, div = close.to_numpy(), df["Dividends"].fillna(0.0).to_numpy(dtype=float)
    F = np.ones(len(adj))
    f = 1.0
    for i in np.where(div > 0)[0][::-1]:
        if i == 0 or adj[i - 1] <= 0:
            continue
        f = f / (1.0 + f * div[i] / adj[i - 1])
        F[:i] = f
    return pd.Series(adj / F, index=close.index)



def _instantaneas_multiplos(precio_raw: pd.Series, eps_q, fcf_q, ebitda_q, rev_q, sh_q, caja, deuda, equity,
                            k_max: int = ANIOS_HISTORIA, ocf_q: pd.Series | None = None,
                            ffo_q: pd.Series | None = None) -> dict:
    """Multiplos propios en k = 1..``k_max`` anios atras (precio 45 dias despues del cierre del periodo)."""
    out: dict[str, list[float]] = {k: [] for k in RANGOS_MULTIPLOS}
    for k in range(k_max, 0, -1):
        def px_en(fecha):
            f = fecha + pd.Timedelta(days=REZAGO_PUBLICACION_DIAS)
            s = precio_raw[precio_raw.index <= f]
            return None if s.empty or f > precio_raw.index[-1] or (f - s.index[-1]).days > 10 else float(s.iloc[-1])
        a_eps = _anual(eps_q, k)
        if a_eps and a_eps[0] > 0:
            px = px_en(a_eps[1])
            if px:
                out["pe"].append(px / a_eps[0])
        for clave, serie in (("p_fcf", fcf_q), ("ev_ebitda", ebitda_q), ("ev_revenue", rev_q),
                             ("ev_ocf", ocf_q if ocf_q is not None else pd.Series(dtype=float)), ("ev_fcf", fcf_q),
                             ("p_s", rev_q), ("p_ffo", ffo_q if ffo_q is not None else pd.Series(dtype=float))):
            a = _anual(serie, k)
            if not a or a[0] <= 0:
                continue
            px, sh = px_en(a[1]), _asof(sh_q, a[1])
            if not px or not sh:
                continue
            cap = px * sh
            if clave in ("p_fcf", "p_s", "p_ffo"):
                out[clave].append(cap / a[0])
                continue
            c, d = _asof(caja, a[1]), _asof(deuda, a[1])
            if c is None or d is None:
                continue
            out[clave].append((cap + d - c) / a[0])
        a_eq = _asof(equity, a_eps[1]) if a_eps else None
        if a_eq and a_eq > 0 and a_eps:
            px, sh = px_en(a_eps[1]), _asof(sh_q, a_eps[1])
            if px and sh:
                out["pb"].append(px * sh / a_eq)
    return out


# --- Series multi-anio -----------------------------------------------------------------------------------------
_NETO = ["us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss", "us-gaap:NetIncomeLossAvailableToCommonStockholdersBasic"]
_DIVIDENDOS = ["us-gaap:PaymentsOfDividends", "us-gaap:PaymentsOfDividendsCommonStock"]


def _ffo_serie(neto_q: pd.Series, da_q: pd.Series) -> pd.Series | None:
    """FFO trimestral aproximado = beneficio neto + D&A (sin ajustar ganancias/perdidas por venta de inmuebles ni deterioros)."""
    if neto_q is None or da_q is None or neto_q.empty or da_q.empty:
        return None
    idx = neto_q.index.intersection(da_q.index)
    return (neto_q.reindex(idx) + da_q.reindex(idx)).dropna() if len(idx) else None


def _ttm_rolling(q: pd.Series) -> pd.Series:
    """TTM (suma de 4 trimestres CONSECUTIVOS, 60-130 dias entre cierres) indexado por el cierre del ultimo trimestre."""
    if q is None or len(q) < 4:
        return pd.Series(dtype=float)
    idx, vals = q.index, q.to_numpy(dtype=float)
    out = {}
    for i in range(3, len(q)):
        d = np.diff(idx[i - 3:i + 1].values).astype("timedelta64[D]").astype(int)
        if ((d >= 60) & (d <= 130)).all():
            out[idx[i]] = float(vals[i - 3:i + 1].sum())
    return pd.Series(out, dtype=float).sort_index()


def _valor_en(ttm: pd.Series, fecha: pd.Timestamp, tol: int = 10) -> float | None:
    """Valor del TTM cuyo cierre coincide con ``fecha`` (+-``tol`` dias); None si no hay."""
    if ttm is None or ttm.empty:
        return None
    i = ttm.index.searchsorted(fecha)
    for j in (i - 1, i):
        if 0 <= j < len(ttm) and abs((ttm.index[j] - fecha).days) <= tol:
            return float(ttm.iloc[j])
    return None


def _historia_fechas(q: pd.Series, n: int) -> tuple[list[float], list[pd.Timestamp]]:
    """Como ``_historia`` pero devolviendo tambien las fechas de cierre (de mas antiguo a mas reciente)."""
    vals, fechas = [], []
    for k in range(n):
        a = _anual(q, k)
        if a is None:
            break
        vals.append(a[0])
        fechas.append(a[1])
    return vals[::-1], fechas[::-1]


def _depurar_acciones(s: pd.Series) -> pd.Series:
    """Corrige glitches puntuales de la serie de acciones (p. ej. un trimestre sin ajustar por un split): un valor que se
    desvia > ``SALTO_ACCIONES`` de sus dos vecinas, que a su vez coinciden entre si (+-15 %), se sustituye por su media."""
    if s is None or len(s) < 3:
        return s
    v = s.to_numpy(dtype=float).copy()
    # 1) ESCALA: emisores que en algunos periodos reportan en miles/millones (KO 2017-18: 4334 en vez de 4.334e9). Un valor
    #    a >50x de la mediana de la serie se reescala por 10^(+-3k) si asi cae a menos de 5x de ella.
    med = float(np.median(v[v > 0])) if (v > 0).any() else 0.0
    if med > 0:
        for i, x in enumerate(v):
            if x > 0 and (x < med / 50.0 or x > med * 50.0):
                for k in (3, -3, 6, -6, 9, -9):
                    y = x * 10.0 ** k
                    if med / 5.0 <= y <= med * 5.0:
                        v[i] = y
                        break
    for i in range(1, len(v) - 1):
        a, b, c = v[i - 1], v[i], v[i + 1]
        if a > 0 and c > 0 and abs(a / c - 1.0) < 0.15 and abs(b / ((a + c) / 2.0) - 1.0) > SALTO_ACCIONES:
            v[i] = (a + c) / 2.0
    return pd.Series(v, index=s.index)


def _construir_serie_ttm(series: dict[str, pd.Series], saldos: dict[str, pd.Series]) -> list[dict]:
    """Una fila por cierre trimestral con TTM de cada flujo y saldos puntuales (para la serie historica del valor justo)."""
    ttms = {k: _ttm_rolling(q) for k, q in series.items()}
    fechas = sorted(set().union(*[set(t.index) for k, t in ttms.items() if k in ("ing", "ocf", "eps", "ebit")]))
    filas = []
    for d in fechas:
        fila: dict[str, Any] = {"fecha": str(d.date())}
        for k, t in ttms.items():
            v = _valor_en(t, d, 0)
            fila[k] = v
        for k, s in saldos.items():
            fila[k] = _asof(s, d, 150)
        filas.append(fila)
    return filas


# --- Modo local / nube, Rf (^TNX) y cache ---------------------------------------------------------------------------
def modo_por_defecto() -> str:
    """"nube" si hay variable PORT (Render y similares); si no, "local"."""
    from src.reporting import userdata
    return "nube" if userdata.en_nube() else "local"


def anios_para_modo(modo: str) -> int:
    """Anios fiscales de historia: ``ANIOS_LOCAL`` (10) en local sin recortes; ``ANIOS_NUBE`` (3) en el visor ligero."""
    return ANIOS_NUBE if modo == "nube" else ANIOS_LOCAL


def _resolver_modo(modo: str | None, anios: int | None) -> tuple[str, int]:
    m = modo if modo in ("local", "nube") else modo_por_defecto()
    a = int(anios) if anios else anios_para_modo(m)
    return m, max(1, min(a, 15))


def normalizar_tnx(valor: Any) -> float | None:
    """Rendimiento de ^TNX como FRACCION. yfinance lo da en puntos porcentuales (4.25 = 4.25 %): se divide /100. Valida
    el rango ``RF_RANGO_PCT`` (0.5 %-12 %); fuera de el devuelve None. Un valor < 0.2 se interpreta como fraccion."""
    v = _f(valor)
    if v is None or v <= 0:
        return None
    pct = v * 100.0 if v < 0.2 else v
    if not RF_RANGO_PCT[0] <= pct <= RF_RANGO_PCT[1]:
        return None
    return pct / 100.0


_RF_MEM: dict[str, Any] = {"t": 0.0, "v": None, "ttl": 0.0}
_RF_TTL_FALLO = 300.0        # tras un fallo de red no se reintenta durante 5 min (evita colgar cada consulta offline)


def _descargar_tnx() -> float | None:
    """^TNX de yfinance; si falla o viene fuera de rango, el rendimiento a 10 anios del Tesoro/FRED (``fuentes_alternativas``)."""
    from src.data import fuentes_alternativas as fa
    try:
        import yfinance as yf
        cierre = yf.Ticker("^TNX").history(period="5d")["Close"].dropna()
        v = float(cierre.iloc[-1]) if len(cierre) else None
    except Exception:  # noqa: BLE001
        v = None
    fuente = "^TNX (yfinance)"
    if normalizar_tnx(v) is None:
        v, fuente = fa.rf_alternativa()
    if v is not None:
        fa.anotar_origen("rf", fuente)
    return v


def obtener_rf(fetch: Any = None, usar_cache: bool = True) -> float | None:
    """Tasa libre de riesgo (fraccion) del ^TNX con cache de 24 h (memoria del proceso siempre; disco solo en local).

    None si no se pudo obtener o esta fuera del rango valido (el motor usa entonces ``RF_DEFECTO`` = 4.25 %).
    ``fetch`` (inyectable en tests) devuelve el valor crudo del ^TNX."""
    import time
    from src.reporting import cache_local
    ahora = time.time()
    if usar_cache:
        if ahora - _RF_MEM["t"] < _RF_MEM["ttl"]:
            return _RF_MEM["v"]
        previo = cache_local.obtener("rf:^TNX", VERSION_CODIGO)
        if _f(previo) is not None:
            _RF_MEM.update(t=ahora, v=float(previo), ttl=cache_local.TTL_POR_TIPO["rf"])
            return float(previo)
    try:
        crudo = (fetch or _descargar_tnx)()
    except Exception:  # noqa: BLE001  (sin red: se usa el respaldo)
        crudo = None
    v = normalizar_tnx(crudo)
    if usar_cache:
        _RF_MEM.update(t=ahora, v=v, ttl=cache_local.TTL_POR_TIPO["rf"] if v is not None else _RF_TTL_FALLO)
        if v is not None:
            cache_local.guardar("rf:^TNX", v, "rf", version=VERSION_CODIGO)
    return v


def obtener_info_mercado(ticker: str, tk_obj: Any = None, fetch: Any = None) -> dict:
    """``info`` de yfinance con cache de 6 h en disco (solo local). ``fetch(ticker)`` o ``tk_obj.info``; {} si falla."""
    from src.reporting import cache_local
    clave = f"info:{ticker.upper()}"
    previo = cache_local.obtener(clave, VERSION_CODIGO)
    if isinstance(previo, dict) and previo:
        return previo
    try:
        info = dict(fetch(ticker) if fetch else (tk_obj.info if tk_obj is not None else {}))
    except Exception:  # noqa: BLE001
        info = {}
    if info:
        cache_local.guardar(clave, info, "info", ticker, version=VERSION_CODIGO)
    return info


def _crecimientos_forward(e: EntradasValoracion, info: dict) -> None:
    """Crecimiento forward de yfinance (no PIT): ingresos = ``revenueGrowth``; beneficios = ``forwardEps/trailingEps - 1``
    o, sin eso, ``earningsGrowth``. Con conflicto de moneda no se usan. Lo que falte queda en None."""
    if e.moneda_conflicto:
        return
    rg = _f(info.get("revenueGrowth"))
    if rg is not None:
        e.crec_forward_ingresos = rg
        e.fuentes["crec_forward_ingresos"] = "yfinance info (revenueGrowth)"
    fe, te = _f(info.get("forwardEps")), _f(info.get("trailingEps"))
    if fe is not None and te is not None and fe > 0 and te > 0:
        e.crec_forward_beneficios = fe / te - 1.0
        e.fuentes["crec_forward_beneficios"] = "yfinance info (forwardEps / trailingEps - 1)"
    elif _f(info.get("earningsGrowth")) is not None:
        e.crec_forward_beneficios = float(info["earningsGrowth"])
        e.fuentes["crec_forward_beneficios"] = "yfinance info (earningsGrowth)"


def _consenso_desde_tk(tk_obj: Any) -> dict:
    """Crecimiento de consenso de yfinance (``Ticker.revenue_estimate`` / ``earnings_estimate``, columna ``growth``) para el
    ejercicio en curso ("0y") y el siguiente ("+1y"). Devuelve {"ing": [..], "ben": [..]} (listas de 0-2 floats finitos)."""
    out = {"ing": [], "ben": []}
    for clave, attr in (("ing", "revenue_estimate"), ("ben", "earnings_estimate")):
        try:
            df = getattr(tk_obj, attr, None)
            if df is None or len(df) == 0 or "growth" not in getattr(df, "columns", []):
                continue
            vals = []
            for per in ("0y", "+1y"):
                v = _f(df.loc[per, "growth"]) if per in df.index else None
                if v is None:
                    break
                vals.append(float(v))
            out[clave] = vals
        except Exception:  # noqa: BLE001
            continue
    return out


def obtener_consenso(ticker: str, tk_obj: Any = None, fetch: Any = None, usar_cache: bool = True) -> dict:
    """Consenso forward con cache 6 h en disco (solo local; en la nube se consulta cada vez). ``fetch(tk_obj)`` inyectable."""
    from src.reporting import cache_local
    clave = f"consenso:{ticker.upper()}"
    previo = cache_local.obtener(clave, VERSION_CODIGO) if usar_cache else None
    if isinstance(previo, dict) and ("ing" in previo or "ben" in previo):
        return {"ing": list(previo.get("ing") or []), "ben": list(previo.get("ben") or [])}
    if tk_obj is None and fetch is None:
        return {"ing": [], "ben": []}
    try:
        c = (fetch or _consenso_desde_tk)(tk_obj)
    except Exception:  # noqa: BLE001
        c = {"ing": [], "ben": []}
    if usar_cache and (c.get("ing") or c.get("ben")):
        cache_local.guardar(clave, c, "info", ticker, version=VERSION_CODIGO)
    return c


def _aplicar_consenso(e: EntradasValoracion, ticker: str, tk_obj: Any, usar_cache: bool = True) -> None:
    c = obtener_consenso(ticker, tk_obj, usar_cache=usar_cache and e.modo != "nube")
    e.consenso_ing, e.consenso_ben = list(c.get("ing") or []), list(c.get("ben") or [])
    if e.consenso_ing or e.consenso_ben:
        e.fuentes["consenso"] = "yfinance (revenue_estimate / earnings_estimate, growth 0y y +1y)"


def _campos_mercado(e: EntradasValoracion, df, info: dict) -> None:
    """52 semanas (ultimas ``SESIONES_52S`` sesiones del df, sin red), objetivos de analistas y forward EPS de ``info``.

    Los objetivos de analistas de yfinance vienen en la moneda de COTIZACION (verificado con ASML/TSM/NVO); si algun dia
    salieran en la de reporte (cociente objetivo/precio fuera de [0.2, 5] y valido tras el FX) se convierten."""
    try:
        if df is not None and len(df):
            cola = df.tail(SESIONES_52S)
            lo = cola["Low"] if "Low" in cola.columns else cola["Close"]
            hi = cola["High"] if "High" in cola.columns else cola["Close"]
            e.min_52s, e.max_52s = _f(lo.min()), _f(hi.max())
    except Exception:  # noqa: BLE001
        pass
    px = _f(e.precio)
    fx = _f(e.fx_a_cotizacion)

    def objetivo(clave):
        v = _f(info.get(clave))
        if v is None or v <= 0:
            return None
        if px and fx and not 0.2 <= v / px <= 5.0 and 0.2 <= v * fx / px <= 5.0:
            return v * fx
        return v
    e.analistas_bajo, e.analistas_alto = objetivo("targetLowPrice"), objetivo("targetHighPrice")
    e.analistas_medio, e.analistas_mediana = objetivo("targetMeanPrice"), objetivo("targetMedianPrice")
    n = _f(info.get("numberOfAnalystOpinions"))
    e.analistas_n = int(n) if n is not None and n > 0 else None
    et = _f(info.get("trailingEps"))
    if et is not None and not e.moneda_conflicto:
        e.eps_trailing_info = _eps_en_unidad_del_precio(et, info.get("trailingPE"), px, fx, e.ratio_adr)
    ef = _f(info.get("forwardEps"))
    if ef is not None and not e.moneda_conflicto:
        e.eps_forward = _eps_en_unidad_del_precio(ef, info.get("forwardPE"), px, fx, e.ratio_adr)
        if e.eps_forward is not None:
            e.fuentes["eps_forward"] = "yfinance info (forwardEps)"


def _eps_en_unidad_del_precio(valor: float, multiplo: Any, px: float | None, fx: float | None, ratio: float | None) -> float | None:
    """Valor por accion de ``info`` en la unidad del precio cotizado. Si precio/valor coincide con el multiplo que da Yahoo
    (+-8 %) ya esta en la unidad del precio (caso ADR: Yahoo ya lo expresa por ADR en USD); si no y hay FX, se convierte
    ``valor * fx * ratio_adr`` (moneda de reporte por accion ordinaria -> unidad cotizada)."""
    v, m = _f(valor), _f(multiplo)
    if v is None:
        return None
    if not fx or not px:
        return v
    if m and v > 0 and abs(px / v / m - 1.0) <= 0.08:
        return v
    return v * fx * (ratio or 1.0)


def _ultima_fecha(df) -> str | None:
    try:
        return str(pd.Timestamp(df.index[-1]).date())
    except Exception:  # noqa: BLE001
        return None


def _clave_entradas(ticker: str, anios: int, df) -> str:
    return f"entradas:{ticker.upper()}:{anios}:{_ultima_fecha(df)}"


def extraer_entradas(ticker: str, tk_obj: Any, df: pd.DataFrame, info: dict | None = None,
                     facts: pd.DataFrame | None = None, modo: str | None = None, anios: int | None = None,
                     rf: float | None = None, usar_cache: bool = True, fx_fetch: Any = None) -> EntradasValoracion:
    """Arma las entradas UNA vez (sin peticiones a yfinance salvo ^TNX; EDGAR solo si no se pasa ``facts``).

    ``modo``: "local" (hasta ``ANIOS_LOCAL`` = 10 anios fiscales + TTM, cache SQLite en disco) o "nube" (``ANIOS_NUBE`` = 3
    anios, SIN cache en disco, ``gc.collect()`` al terminar); por defecto se decide con ``en_nube`` (variable PORT).
    ``anios`` fuerza los anios de historia. ``rf``: Rf ya conocida (si no, ``obtener_rf()`` consulta ^TNX con cache de 24 h).
    Cache de disco (solo local, solo cuando los facts se piden a EDGAR aqui, no cuando se inyectan): clave
    ticker + anios + fecha de la ultima vela; TTL 24 h; al recuperar se refresca el precio con el ``df`` actual.
    XBRL (10-K/10-Q) es la fuente primaria; el ``info`` de yfinance solo rellena lo que falte (marcado en ``fuentes``).
    ``tk_obj`` se acepta por simetria con ``valuation_floors`` pero no se usa. Todo dato faltante queda en None y se
    anota en ``avisos``."""
    info = info or {}
    modo, anios = _resolver_modo(modo, anios)
    from src.reporting import cache_local
    cachear = bool(usar_cache and facts is None and modo == "local" and cache_local.habilitado())
    cache_consenso = bool(usar_cache and facts is None)       # con facts inyectados (tests/offline) nada va al disco
    if cachear:
        previo = cache_local.obtener(_clave_entradas(ticker, anios, df), VERSION_CODIGO)
        if isinstance(previo, dict):
            e = EntradasValoracion.desde_dict(previo)
            if df is not None and not df.empty and "Close" in df.columns:
                e.precio = _f(df["Close"].iloc[-1])
            if _f(info.get("beta")) is not None:
                e.beta = _f(info.get("beta"))
            e.rf = rf if rf is not None else obtener_rf()
            _crecimientos_forward(e, info)
            _campos_mercado(e, df, info)
            _aplicar_consenso(e, ticker, tk_obj, cache_consenso)
            e.fuentes["cache"] = "cache local en disco (entradas)"
            return e
    e = EntradasValoracion(ticker=ticker, sector=info.get("sector"), industria=info.get("industry"), modo=modo,
                           anios_historia=anios)
    fu, av = e.fuentes, e.avisos
    cot, rep_ = info.get("currency"), info.get("financialCurrency")
    e.moneda_cotizacion, e.moneda_reporte = (str(cot) if cot else None), (str(rep_) if rep_ else None)
    sq = None
    if cot and rep_ and str(cot) != str(rep_):
        fx = obtener_fx(str(rep_), str(cot), fetch=fx_fetch)
        if fx is not None:
            fx, nota_fx = validar_fx(info, fx)
            e.fx_a_cotizacion, e.fx_par = fx, f"{rep_}{cot}=X"
            from src.data import fuentes_alternativas as fa
            fu["fx"] = fa.origen("fx:" + e.fx_par, "yfinance", cachear) + ", cache 24 h"
            av.append(f"moneda de reporte ({rep_}) ≠ cotización ({cot}): importes convertidos con el FX vigente "
                      f"{e.fx_par} = {fx:g} (FX único: también los históricos; ver docstring)")
            if nota_fx:
                av.append(nota_fx)
            mc = _f(info.get("marketCap"))
            px0 = _f(df["Close"].iloc[-1]) if df is not None and not df.empty and "Close" in df.columns else None
            sq = mc / px0 if mc and px0 else None
        else:
            e.moneda_conflicto = f"moneda de reporte ({rep_}) ≠ cotización ({cot})"
            av.append(f"{e.moneda_conflicto}: FX no disponible; los fundamentales de yfinance NO se usan (sin conversión); "
                      f"solo se usan los de SEC EDGAR si están en la moneda del precio")
    if df is not None and not df.empty and "Close" in df.columns:
        e.precio = _f(df["Close"].iloc[-1])
    e.beta = _f(info.get("beta"))
    if e.beta is not None:
        fu["beta"] = "yfinance info"
    splits = None
    if df is not None and "Stock Splits" in df.columns:
        sp = df["Stock Splits"]
        splits = sp[sp > 0]
        if getattr(splits.index, "tz", None) is not None:
            splits = splits.copy()
            splits.index = splits.index.tz_localize(None)
    edgar_ok = True
    if facts is None:
        try:
            facts = _vf()._facts(ticker)
        except Exception as ex:  # noqa: BLE001
            av.append(f"EDGAR no disponible ({type(ex).__name__}): se usa yfinance donde se pueda")
            facts, edgar_ok = None, False
    if facts is not None:
        try:
            _extraer_xbrl(e, facts, splits, df, anios,
                          info.get("sharesOutstanding") or info.get("impliedSharesOutstanding"), sq)
        except Exception as ex:  # noqa: BLE001
            av.append(f"XBRL incompleto ({type(ex).__name__}: {ex}): se usa yfinance donde se pueda")
            edgar_ok = False
    _completar_con_info(e, info, df, sq)
    if not edgar_ok or e.fecha_ltm is None:
        _completar_con_estados(e, tk_obj)
    _flujo_ltm_de_trimestres(e, tk_obj)
    _anexar_ltm_a_historia_anual(e)
    _validar_por_accion(e)
    _crecimientos_forward(e, info)
    _campos_mercado(e, df, info)
    _aplicar_consenso(e, ticker, tk_obj, cache_consenso)
    e.rf = rf if rf is not None else obtener_rf()
    if e.rf is not None:
        from src.data import fuentes_alternativas as fa
        fu["rf"] = fa.origen("rf", "^TNX (yfinance)", cachear) + ", cache 24 h"
    if cachear and edgar_ok and e.fecha_ltm:
        cache_local.guardar(_clave_entradas(ticker, anios, df), e.to_dict(), "entradas", ticker, version=VERSION_CODIGO)
    if modo == "nube":
        import gc
        del facts
        gc.collect()
    return e


def _validar_por_accion(e: EntradasValoracion) -> None:
    """Descarta BVPS/EPS cuyo cociente con el precio es absurdo (datos de otra clase de acciones, p. ej. BRK-A vs BRK-B)."""
    px = _f(e.precio)
    if not px or px <= 0:
        return
    bv, eps = _f(e.bvps), _f(e.eps_ltm)
    if bv is not None and bv > 0 and not PB_IMPLICITO_RANGO[0] <= px / bv <= PB_IMPLICITO_RANGO[1]:
        e.avisos.append(f"BVPS {bv:,.2f} inconsistente con el precio {px:,.2f} (P/B implícito {px / bv:.3g}): descartado")
        e.bvps = None
        e.datos_inconsistentes.append("bvps")
    if eps is not None and eps > 0 and not PE_IMPLICITO_RANGO[0] <= px / eps <= PE_IMPLICITO_RANGO[1]:
        e.avisos.append(f"EPS {eps:,.2f} inconsistente con el precio {px:,.2f} (P/E implícito {px / eps:.3g}): descartado")
        e.eps_ltm = None
        e.datos_inconsistentes.append("eps_ltm")



# --- Moneda de reporte != cotizacion (ADR): FX, conversion y ratio ADR ------------------------------------------------
FX_RANGO = (1e-5, 1e5)
_FX_MEM: dict[str, tuple[float, float | None]] = {}
_FX_TTL_FALLO = 300.0
FX_TOL_PE = 0.30            # tolerancia de la verificacion de direccion del FX con el P/E de Yahoo
ADR_TOL = 0.06              # el cociente acciones de los estados / acciones cotizadas debe estar a +-6 % de un entero para ser un ratio


def normalizar_fx(valor: Any) -> float | None:
    """FX valido (finito, > 0 y dentro de ``FX_RANGO``) o None."""
    v = _f(valor)
    return v if v is not None and FX_RANGO[0] <= v <= FX_RANGO[1] else None


def _descargar_fx(par: str) -> float | None:
    """Cierre del par en yfinance (``EURUSD=X``); si falla, el tipo de referencia de bancos centrales de Frankfurter."""
    from src.data import fuentes_alternativas as fa
    try:
        import yfinance as yf
        c = yf.Ticker(par).history(period="5d")["Close"].dropna()
        v = float(c.iloc[-1]) if len(c) else None
    except Exception:  # noqa: BLE001
        v = None
    fuente = "yfinance"
    if normalizar_fx(v) is None:
        v, fuente = fa.fx_frankfurter(par[:3], par[3:6]), "Frankfurter (bancos centrales)"
    if v is not None:
        fa.anotar_origen("fx:" + par, fuente)
    return v


def obtener_fx(moneda_reporte: str, moneda_cotizacion: str, fetch: Any = None, usar_cache: bool = True) -> float | None:
    """Unidades de ``moneda_cotizacion`` por 1 de ``moneda_reporte`` (yfinance ``f"{rep}{cot}=X"``, p. ej. EURUSD=X = USD por
    EUR). Cache 24 h (memoria; disco solo en local, igual que ^TNX). None si no esta disponible o no es valido: el motor
    conserva entonces el comportamiento "No aplica: moneda de reporte != cotizacion"."""
    import time
    from src.reporting import cache_local
    par = f"{moneda_reporte}{moneda_cotizacion}=X"
    ahora = time.time()
    if usar_cache:
        m = _FX_MEM.get(par)
        if m and ahora - m[0] < (cache_local.TTL_POR_TIPO["rf"] if m[1] is not None else _FX_TTL_FALLO):
            return m[1]
        previo = normalizar_fx(cache_local.obtener(f"fx:{par}", VERSION_CODIGO))
        if previo is not None:
            _FX_MEM[par] = (ahora, previo)
            return previo
    try:
        crudo = (fetch or _descargar_fx)(par)
    except Exception:  # noqa: BLE001
        crudo = None
    v = normalizar_fx(crudo)
    if usar_cache:
        _FX_MEM[par] = (ahora, v)
        if v is not None:
            cache_local.guardar(f"fx:{par}", v, "rf", version=VERSION_CODIGO)
    return v


def validar_fx(info: dict, fx: float) -> tuple[float, str | None]:
    """Verifica la DIRECCION del FX con la propia consistencia de Yahoo: ``marketCap / (netIncomeToCommon * fx)`` debe parecerse
    a ``trailingPE`` (+-``FX_TOL_PE``). Si solo coincide con el FX invertido se corrige (con aviso); si no se puede verificar se
    conserva (con nota)."""
    ni, mc, pe = _f(info.get("netIncomeToCommon")), _f(info.get("marketCap")), _f(info.get("trailingPE"))
    if not (ni and ni > 0 and mc and mc > 0 and pe and pe > 0):
        return fx, "FX no verificable con el P/E de Yahoo (faltan netIncomeToCommon/marketCap/trailingPE)"
    ok = lambda f: abs(mc / (ni * f) / pe - 1.0) <= FX_TOL_PE  # noqa: E731
    if ok(fx):
        return fx, None
    if ok(1.0 / fx):
        return 1.0 / fx, f"FX {fx:g} con direccion invertida: se usa {1.0 / fx:g} (verificado con el P/E de Yahoo)"
    return fx, "FX no consistente con el P/E de Yahoo (+-30 %): se conserva el de mercado"


def _convertir_facts(facts: pd.DataFrame, fx: float, rep: str | None, cot: str | None) -> pd.DataFrame:
    """Convierte a la moneda de cotizacion los hechos monetarios. Con columna ``unit`` solo se convierten los de la moneda de
    reporte (los que ya vienen en la de cotizacion, p. ej. la traduccion de conveniencia en USD de un 20-F, se respetan y
    prevalecen sobre su version en moneda local para el mismo concepto y periodo). Sin ``unit`` se asume moneda de reporte
    salvo los conceptos de acciones. FX unico (vigente): los importes historicos usan el tipo de cambio ACTUAL."""
    f = facts.copy().reset_index(drop=True)
    if "unit" in f.columns:
        mon = f["unit"].astype(str).str.extract(r"^([A-Z]{3})(?:$|[ /])")[0].to_numpy()
        clave = (f["concept"].astype(str) + "|" + f["period_start"].astype(str) + "|" + f["period_end"].astype(str))
        k_cot = set(clave[mon == cot])
        dup = (mon == rep) & clave.isin(k_cot).to_numpy()
        f, mon = f[~dup].copy(), mon[~dup]
        es_rep = mon == rep
        f.loc[es_rep, "numeric_value"] = f.loc[es_rep, "numeric_value"].to_numpy() * fx
        f.loc[es_rep, "unit"] = cot
        return f
    no_monetario = f["concept"].astype(str).str.contains("Shares|NumberOfShares|WeightedAverageNumber", regex=True)
    f.loc[~no_monetario, "numeric_value"] = f.loc[~no_monetario, "numeric_value"] * fx
    return f


def _ratio_adr(acc_estados: float | None, acc_cotizadas: float | None) -> tuple[float, str | None]:
    """Ratio ADR = acciones de los estados / acciones cotizadas (``marketCap/precio``). Entero >= 2 (a +-6 %) => ese ratio
    (TSM: 1 ADR = 5 ordinarias); ~1 => 1:1 (ASML, NVO); otro valor (clases de acciones, datos desfasados) => 1 con aviso."""
    if not acc_estados or not acc_cotizadas or acc_estados <= 0 or acc_cotizadas <= 0:
        return 1.0, None
    r = acc_estados / acc_cotizadas
    if r >= 1.5 and abs(r / round(r) - 1.0) <= ADR_TOL:
        return float(round(r)), f"ratio ADR {round(r)}:1 (acciones de los estados {acc_estados:,.0f} / acciones cotizadas {acc_cotizadas:,.0f})"
    if 1.0 - ADR_TOL <= r <= 1.0 + ADR_TOL:
        return 1.0, None
    return 1.0, (f"ratio acciones estados/cotizadas = {r:.2f} (no entero): se asume 1:1; revisar clases de acciones")


def _fijar_ratio_adr(e: EntradasValoracion, facts: pd.DataFrame, splits, sq: float | None) -> float:
    """Deriva el ratio ADR (solo con moneda de reporte distinta de la de cotizacion o ya conocido) y lo anota."""
    if not e.fx_a_cotizacion or not sq:
        return float(e.ratio_adr or 1.0)
    s = _acciones_serie(facts, splits)
    ref = float(s.iloc[-1]) if not s.empty else _acciones_portada(facts, facts["period_end"].max())
    r, nota = _ratio_adr(ref, sq)
    if nota:
        e.avisos.append(nota)
    if r != 1.0:
        e.ratio_adr = r
    return r


_CONC_ANUAL = {
    "rev": _REV + ["ifrs-full:Revenue", "ifrs-full:RevenueFromContractsWithCustomers"],
    "ocf": _OCF + ["ifrs-full:CashFlowsFromUsedInOperatingActivities"],
    "capex": _CAPEX + ["ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
                       "ifrs-full:PurchaseOfPropertyPlantAndEquipment",       # el siguiente: SAP (incluye intangibles)
                       "ifrs-full:PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets"],
    "ebit": _EBIT + ["ifrs-full:ProfitLossFromOperatingActivities"],
    "da": _DA + ["ifrs-full:DepreciationAndAmortisationExpense", "ifrs-full:DepreciationExpense",
                 "ifrs-full:AdjustmentsForDepreciationAndAmortisationExpense"],
    "eps": _EPS + ["ifrs-full:DilutedEarningsLossPerShare"],
    "neto": _NETO + ["ifrs-full:ProfitLossAttributableToOwnersOfParent", "ifrs-full:ProfitLoss"],
    "imp": _IMPUESTO + ["ifrs-full:IncomeTaxExpenseContinuingOperations"],
    "pre": _ANTES_IMP + ["ifrs-full:ProfitLossBeforeTax"],
}
_CONC_INST = {
    "equity": _EQUITY + ["ifrs-full:EquityAttributableToOwnersOfParent", "ifrs-full:Equity"],
    "caja": _CAJA_EFECTIVO + ["ifrs-full:CashAndCashEquivalents"],
}


def _serie_anual(facts, conceptos, splits=None, ajusta=False) -> pd.Series:
    """Serie ANUAL (duracion 350-380 dias; indexada por cierre del ejercicio) del primer concepto disponible en cada fecha."""
    vf = _vf()
    out: dict = {}
    for c in reversed(conceptos):
        s = vf._serie_concepto(facts, c, "duration", splits, ajusta)
        if s.empty:
            continue
        s = s[(s["dur"] >= 350) & (s["dur"] <= 380)]
        out.update(s.set_index("period_end")["numeric_value"].to_dict())
    return pd.Series(out, dtype=float).sort_index() if out else pd.Series(dtype=float)


def _flujo_ltm_de_trimestres(e: EntradasValoracion, tk_obj: Any) -> None:
    """``info["freeCashflow"]`` de Yahoo no es OCF - CapEx (ASML 2026: 10.4 frente a 21.0 mil M EUR en sus propios trimestres) y daba un
    capex implicito absurdo. Si OCF y FCF salieron de ``info`` (sin LTM en la SEC: 20-F y emisores sin EDGAR), se usan los ultimos 4
    trimestres CONSECUTIVOS y completos del estado de flujos; si falta alguno no se toca nada."""
    if e.moneda_conflicto or tk_obj is None or not str(e.fuentes.get("fcf_ltm", "")).startswith("yfinance info"):
        return
    if e.fuentes.get("historia") != "anual" and e.fecha_ltm is not None:     # emisor con trimestres en la SEC: EDGAR manda
        return
    try:
        t = tk_obj.quarterly_cashflow
        cols = sorted(t.columns, reverse=True)[:4]
        ocf, cx = ([_f(t.loc[n, c]) for c in cols] for n in ("Operating Cash Flow", "Capital Expenditure"))
    except Exception:  # noqa: BLE001  (sin estados trimestrales: queda el dato de ``info``)
        return
    if len(cols) < 4 or None in ocf or None in cx or not 250 <= (pd.Timestamp(cols[0]) - pd.Timestamp(cols[3])).days <= 290:
        return
    fx, nota = _f(e.fx_a_cotizacion) or 1.0, "yfinance estados trimestrales (4 trimestres)"
    e.ocf_ltm, e.capex_ltm = sum(ocf) * fx, abs(sum(cx)) * fx
    e.fcf_ltm = e.ocf_ltm - e.capex_ltm
    e.fuentes.update(ocf_ltm=nota, capex_ltm=nota, fcf_ltm=nota + ": OCF - CapEx")


def _anexar_ltm_a_historia_anual(e: EntradasValoracion) -> None:
    """Emisores solo anuales (20-F): el ultimo ejercicio puede tener > 200 dias (hasta ~2 anios en datos viejos) mientras el LTM de
    ``info`` es actual. Se anexa el LTM como ultimo punto de las series (crecimiento, momentum, ciclo y medianas de margen ven el
    dato mas reciente) y se alinean capex y D&A con los de ``info`` (OCF - FCF; EBITDA - EBIT) en vez de los del ultimo ejercicio."""
    if e.fuentes.get("historia") != "anual" or not e.fecha_ltm:
        return
    if (pd.Timestamp.now() - pd.Timestamp(e.fecha_ltm)).days <= 200:
        return
    if e.ocf_ltm is not None and e.fcf_ltm is not None and e.ocf_ltm > e.fcf_ltm and "anual" in e.fuentes.get("capex_ltm", ""):
        e.capex_ltm, e.fuentes["capex_ltm"] = e.ocf_ltm - e.fcf_ltm, "yfinance info (OCF - FCF)"
    if e.ebitda_ltm is not None and e.ebit_ltm is not None and e.ebitda_ltm > e.ebit_ltm and "anual" in e.fuentes.get("da_ltm", ""):
        e.da_ltm, e.fuentes["da_ltm"] = e.ebitda_ltm - e.ebit_ltm, "yfinance info (EBITDA - EBIT)"
    for hist, ltm in (("hist_ingresos", e.ingresos_ltm), ("hist_fcf", e.fcf_ltm), ("hist_ebitda", e.ebitda_ltm), ("hist_eps", e.eps_ltm)):
        if getattr(e, hist) and ltm is not None:
            getattr(e, hist).append(float(ltm))
    n = len(e.hist_fechas)
    for hist, ltm in (("hist_ebit", e.ebit_ltm), ("hist_neto", e.neto_ltm), ("hist_ocf", e.ocf_ltm), ("hist_capex", e.capex_ltm)):
        if len(getattr(e, hist)) == n:
            getattr(e, hist).append(ltm)
    e.hist_fechas.append(str(pd.Timestamp.now().date()))
    e.avisos.append("historia anual + LTM de yfinance como ultimo punto (el ultimo ejercicio XBRL tiene > 200 dias)")


def _extraer_xbrl_anual(e: EntradasValoracion, facts: pd.DataFrame, splits, df, anios: int, r_adr: float,
                        sq: float | None) -> None:
    """Emisores que solo presentan ESTADOS ANUALES (20-F, us-gaap o IFRS): historia anual y multiplos propios desde el XBRL
    (ya convertido a la moneda del precio y con el ratio ADR aplicado al EPS y a las acciones). El LTM lo completa yfinance
    ``info`` (mas reciente: los 20-F llegan con hasta un anio de rezago). Sin deuda en IFRS los multiplos EV no se calculan."""
    av, fu = e.avisos, e.fuentes
    ser = {k: _serie_anual(facts, c, splits, k == "eps") for k, c in _CONC_ANUAL.items()}
    if ser["da"].empty:              # p. ej. SPOT: depreciacion y amortizacion en dos lineas del flujo de efectivo
        dep, am = (_serie_anual(facts, [c]) for c in ("ifrs-full:AdjustmentsForDepreciationExpense", "ifrs-full:AdjustmentsForAmortisationExpense"))
        ser["da"] = dep.add(am, fill_value=0.0)
    rev, ocf = ser["rev"], ser["ocf"]
    base = rev if not rev.empty else ocf
    if base.empty:
        av.append("XBRL anual sin ingresos ni OCF: se usa yfinance donde se pueda")
        return
    fechas = list(base.index[-(anios + 1):])
    e.fecha_ltm = str(fechas[-1].date())
    fu["historia"] = "anual"
    ser["eps"] = ser["eps"] * r_adr

    def en(s, d):
        return _valor_en(s, d, 20) if s is not None and not s.empty else None
    cx = {d: abs(en(ser["capex"], d)) for d in fechas if en(ser["capex"], d) is not None}
    fcf = {d: en(ocf, d) - cx[d] for d in fechas if en(ocf, d) is not None and d in cx}
    ebitda = {d: en(ser["ebit"], d) + en(ser["da"], d) for d in fechas if en(ser["ebit"], d) is not None and en(ser["da"], d) is not None}
    e.hist_fechas = [str(d.date()) for d in fechas]
    e.hist_ingresos = [v for v in (en(rev, d) for d in fechas) if v is not None]
    e.hist_fcf = [fcf[d] for d in fechas if d in fcf]
    e.hist_ebitda = [ebitda[d] for d in fechas if d in ebitda]
    e.hist_eps = [v for v in (en(ser["eps"], d) for d in fechas) if v is not None]
    e.hist_ocf = [en(ocf, d) for d in fechas]
    e.hist_ebit = [en(ser["ebit"], d) for d in fechas]
    e.hist_neto = [en(ser["neto"], d) for d in fechas]
    e.hist_capex = [cx.get(d) for d in fechas]
    if e.capex_ltm is None and cx.get(fechas[-1]) is not None:     # proporciones capex/D&A del ultimo ejercicio (para el DCF por EBITDA)
        e.capex_ltm, fu["capex_ltm"] = cx[fechas[-1]], "XBRL anual (ultimo ejercicio)"
    if e.da_ltm is None and en(ser["da"], fechas[-1]) is not None:
        e.da_ltm, fu["da_ltm"] = en(ser["da"], fechas[-1]), "XBRL anual (ultimo ejercicio)"
    t_i, t_p = en(ser["imp"], fechas[-1]), en(ser["pre"], fechas[-1])
    if t_i is not None and t_p and t_p > 0 and e.tasa_impositiva is None:
        e.tasa_impositiva = _clip(t_i / t_p, 0.0, TASA_IMPOSITIVA_MAX)
        fu["tasa_impositiva"] = "XBRL anual (impuesto / utilidad antes de impuestos)"
    inst = {k: pd.Series({r["period_end"]: r["numeric_value"] for _, r in
                          _serie_inst(facts, c).iterrows()}, dtype=float).sort_index() for k, c in _CONC_INST.items()}
    shs = _acciones_serie(facts, splits)
    shs = shs / r_adr if not shs.empty else shs
    caja_s, deuda_s = _caja_serie(facts), _deuda_serie(facts)
    eq = _asof(inst["equity"], fechas[-1], 400)
    if eq is not None:
        e.patrimonio = eq
        acc = sq or (_asof(shs, fechas[-1], 400))
        if acc:
            e.bvps = eq / acc
            fu["bvps"] = "XBRL anual (patrimonio / acciones cotizadas)"
    # multiplos propios (snapshots anuales; precio sin ajuste por dividendos a +45 dias del cierre)
    if df is not None and not df.empty:
        idx = pd.DatetimeIndex(df.index)
        px = _precio_sin_ajuste_dividendos(df)
        px.index = idx.tz_localize(None) if idx.tz is not None else idx
        mh: dict[str, list[float]] = {k: [] for k in RANGOS_MULTIPLOS}
        for d in fechas:
            f = d + pd.Timedelta(days=REZAGO_PUBLICACION_DIAS)
            sx = px[px.index <= f]
            if sx.empty or f > px.index[-1] or (f - sx.index[-1]).days > 10:
                continue
            p_ = float(sx.iloc[-1])
            sh_d = _asof(shs, d, 400) or sq
            eps_d, fcf_d, ocf_d, eq_d = en(ser["eps"], d), fcf.get(d), en(ocf, d), _asof(inst["equity"], d, 400)
            if eps_d and eps_d > 0:
                mh["pe"].append(p_ / eps_d)
            if sh_d:
                cap = p_ * sh_d
                if fcf_d and fcf_d > 0:
                    mh["p_fcf"].append(cap / fcf_d)
                if eq_d and eq_d > 0:
                    mh["pb"].append(cap / eq_d)
                c_d, d_d = _asof(caja_s, d, 400), _asof(deuda_s, d, 400)      # solo us-gaap: sin deuda IFRS no hay EV
                if c_d is not None and d_d is not None:
                    ev = cap + d_d - c_d
                    for clave, val in (("ev_ebitda", ebitda.get(d)), ("ev_revenue", en(rev, d)), ("ev_ocf", ocf_d)):
                        if val and val > 0:
                            mh[clave].append(ev / val)
        e.multiplos_hist = mh
    av.append("estados ANUALES (sin trimestres): historia y multiplos desde el XBRL anual; LTM desde yfinance info")


def _serie_inst(facts, conceptos) -> pd.DataFrame:
    vf = _vf()
    for c in conceptos:
        s = vf._serie_concepto(facts, c, "instant")
        if not s.empty:
            return s
    return pd.DataFrame(columns=["period_end", "numeric_value"])


_AMORT_INTANG = ["us-gaap:AmortizationOfIntangibleAssets", "us-gaap:AmortizationOfIntangibleAssetsAndDeferredCharges"]
_DEPRECIACION = ["us-gaap:Depreciation"]


def _da_con_amortizacion(facts, da_q: pd.Series) -> pd.Series:
    """D&A TOTAL para el EBITDA: suma la amortizacion de intangibles (p. ej. AVGO/VMware: ~8 B USD anuales con etiqueta propia
    ``AmortizationOfIntangibleAssets``, fuera del concepto de D&A) cuando NO esta ya incluida. Por trimestre solo si el D&A
    disponible es (a +-5 %) la propia ``Depreciation`` (es decir, el concepto de D&A total no existe); si hay un D&A total (que
    ya incluye la amortizacion) no se suma (evita el doble conteo) y nunca se fabrica un D&A solo con la amortizacion."""
    am = _flujo(facts, _AMORT_INTANG)
    dep = _flujo(facts, _DEPRECIACION)
    if am.empty or dep.empty or da_q.empty:
        return da_q
    out = da_q.copy()
    for d, a in am.items():
        if a is None or not a > 0 or d not in out.index or d not in dep.index:
            continue
        base, d_ = float(out[d]), float(dep[d])
        if base <= 1.05 * d_:          # el D&A disponible es solo la depreciacion: falta la amortizacion de intangibles
            out.loc[d] = base + a
    return out.sort_index()


def _factor_escala(x: float | None, ref: float | None) -> float:
    """Potencia de mil que lleva ``x`` a menos de 3x de ``ref`` cuando difieren > 50x (error de escala del XBRL); 1.0 si no aplica."""
    if not x or not ref or x <= 0 or ref <= 0 or 1 / 50.0 <= x / ref <= 50.0:
        return 1.0
    return next((10.0 ** k for k in (-3, 3, -6, 6) if 1 / 3.0 <= x * 10.0 ** k / ref <= 3.0), 1.0)


def _reescalar(s: pd.Series, ref: float) -> pd.Series:
    return s if s is None or s.empty else pd.Series([v * _factor_escala(v, ref) for v in s.to_numpy(dtype=float)], index=s.index)


def _ingresos_q(facts) -> pd.Series:
    """Ingresos trimestrales. ``Revenues`` es el total y manda, salvo en los trimestres en que es MENOR (> 5 %) que los ingresos de
    contratos con clientes del mismo periodo: ahi el emisor lo usa para un subtotal (OWL: 0.14 B frente a 0.75 B) y vale el mayor."""
    q = _flujo(facts, _REV)
    if q.empty:
        return q
    c = _flujo(facts, ["us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"]).reindex(q.index)
    mal = (q > 0) & (c > 1.05 * q)
    return q.where(~mal, c) if mal.any() else q


def _extraer_xbrl(e: EntradasValoracion, facts: pd.DataFrame, splits, df, anios: int = ANIOS_HISTORIA,
                  acciones_info: float | None = None, sq: float | None = None) -> None:
    """Rellena ``e`` desde XBRL: LTM, hasta ``anios`` anios fiscales de historia (+ el LTM actual), series anuales
    alineadas y serie TTM trimestral. La ventana de facts es ``anios + 3`` anios (margen para CAGR a 5Y y multiplos)."""
    fu, av = e.fuentes, e.avisos
    # Un hecho con fecha centinela (ORCL: 2199-12-31) no puede fijar el final de la ventana: dejaba fuera TODA la historia.
    fin = facts["period_end"]
    ult = fin[fin <= pd.Timestamp.now() + pd.DateOffset(years=1)].max()
    facts = facts[(fin >= ult - pd.DateOffset(years=anios + 3)) & (fin <= ult)]
    if e.fx_a_cotizacion:       # moneda de reporte != cotizacion: todo importe monetario pasa a la moneda del precio
        facts = _convertir_facts(facts, e.fx_a_cotizacion, e.moneda_reporte, e.moneda_cotizacion)
    r_adr = _fijar_ratio_adr(e, facts, splits, sq)
    n_hist = anios + 1
    rev_q, ocf_q, cx_q = _ingresos_q(facts), _flujo(facts, _OCF), _flujo(facts, _CAPEX)
    ebit_q, da_q = _flujo(facts, _EBIT), _da_con_amortizacion(facts, _flujo(facts, _DA))
    eps_q = _flujo(facts, _EPS, splits, True) * r_adr         # EPS por accion ordinaria -> por unidad cotizada (ADR)
    fecha = max((q.index[-1] for q in (rev_q, ocf_q, eps_q, ebit_q) if not q.empty), default=None)
    trimestral = any(_sin_huecos(q, 4) for q in (rev_q, ocf_q, eps_q, ebit_q) if not q.empty)
    if fecha is None or (pd.Timestamp.now() - fecha).days > MAX_ANTIGUEDAD_LTM_DIAS or not trimestral:
        av.append("XBRL sin trimestres recientes (¿emisor extranjero o sin 10-Q?)")
        _extraer_xbrl_anual(e, facts, splits, df, anios, r_adr, sq)
        return
    e.fecha_ltm = str(fecha.date())

    def vigente(q):  # la serie debe terminar en el mismo trimestre que el resto
        return (not q.empty) and abs((q.index[-1] - fecha).days) <= 100

    imp_q, pre_q, int_q = _flujo(facts, _IMPUESTO), _flujo(facts, _ANTES_IMP), _flujo(facts, _INTERES)
    nombre_ebit = "OperatingIncomeLoss"
    if not vigente(ebit_q) and vigente(pre_q) and vigente(int_q):   # sin OperatingIncomeLoss (p. ej. XOM)
        idx = pre_q.index.intersection(int_q.index)
        ebit_q = (pre_q.reindex(idx) + int_q.reindex(idx).abs()).dropna()
        nombre_ebit = "utilidad antes de impuestos + gasto por intereses (sin OperatingIncomeLoss)"
    fcf_q = pd.Series(dtype=float)
    if vigente(ocf_q) and vigente(cx_q):
        idx = ocf_q.index.intersection(cx_q.index)
        fcf_q = (ocf_q.reindex(idx) - cx_q.reindex(idx)).dropna()
    ebitda_q = pd.Series(dtype=float)
    if vigente(ebit_q) and vigente(da_q):
        idx = ebit_q.index.intersection(da_q.index)
        ebitda_q = (ebit_q.reindex(idx) + da_q.reindex(idx)).dropna()
    neto_q, div_q = _flujo(facts, _NETO), _flujo(facts, _DIVIDENDOS)
    for campo, q, nombre in (("fcf_ltm", fcf_q, "OCF - CapEx"), ("ebitda_ltm", ebitda_q, "EBIT + D&A"),
                             ("ebit_ltm", ebit_q, nombre_ebit), ("ingresos_ltm", rev_q, "Revenues"),
                             ("eps_ltm", eps_q, "EPS diluido"), ("da_ltm", da_q, "D&A"), ("capex_ltm", cx_q, "CapEx"),
                             ("neto_ltm", neto_q, "NetIncomeLoss"), ("ocf_ltm", ocf_q, "OCF"),
                             ("dividendos_pagados_ltm", div_q, "PaymentsOfDividends")):
        v = _ltm(q) if vigente(q) else None
        if v is not None:
            setattr(e, campo, v)
            fu[campo] = f"SEC EDGAR XBRL ({nombre})"
    if e.capex_ltm is not None:
        e.capex_ltm = abs(e.capex_ltm)
    if e.dividendos_pagados_ltm is not None:
        e.dividendos_pagados_ltm = abs(e.dividendos_pagados_ltm)
    fechas_por: dict[str, list] = {}
    for campo, q in (("hist_fcf", fcf_q), ("hist_ebitda", ebitda_q), ("hist_ingresos", rev_q), ("hist_eps", eps_q)):
        if vigente(q):
            vals, fs = _historia_fechas(q, n_hist)
            setattr(e, campo, vals)
            fechas_por[campo] = fs
    fechas_hist = next((fechas_por[c] for c in ("hist_ingresos", "hist_ebitda", "hist_fcf", "hist_eps")
                        if fechas_por.get(c)), [])
    # Impuestos y intereses
    imp, pre = (_ltm(imp_q) if vigente(imp_q) else None), (_ltm(pre_q) if vigente(pre_q) else None)
    if imp is not None and pre is not None and pre > 0:
        e.tasa_impositiva = _clip(imp / pre, 0.0, TASA_IMPOSITIVA_MAX)
        fu["tasa_impositiva"] = "SEC EDGAR XBRL (impuesto / utilidad antes de impuestos, LTM)"
    gi = _ltm(int_q) if vigente(int_q) else None
    if gi is not None:
        e.gasto_interes_ltm = abs(gi)
    # Balance
    caja_s, deuda_s = _caja_serie(facts), _deuda_serie(facts)
    sh_dil = _acciones_serie(facts, splits)
    sh_q = _depurar_acciones(_acciones_serie(facts, splits, (_ACCIONES_DIL, _ACCIONES_IFRS, _ACCIONES_BAS)))   # historia: diluido y, si falta, basico
    if r_adr != 1.0:
        sh_dil, sh_q = sh_dil / r_adr, sh_q / r_adr
    eq_s = _instante(facts, _EQUITY)
    c, d = _asof(caja_s, fecha, 150), _asof(deuda_s, fecha, 150)
    if c is not None:
        e.caja = c
        fu["caja"] = "SEC EDGAR XBRL (efectivo + inversiones corrientes; sin inversiones no corrientes)"
    if d is not None:
        e.deuda_total = d
        fu["deuda_total"] = "SEC EDGAR XBRL (deuda financiera; sin arrendamientos)"
    # Acciones actuales: promedio diluido reciente; si falta o esta desactualizado, portada (dei); si no, promedio basico.
    # Con la portada o el basico NO se incluyen las acciones potenciales (opciones, convertibles): subestima la dilucion;
    # con el diluido de empresas con convertibles "if-converted" (PTON) y la deuda restada aparte hay doble dilucion.
    sh = _asof(sh_dil, fecha, 150)
    origen = "SEC EDGAR XBRL (promedio ponderado diluido, ajustado por splits)"
    if not sh or sh <= 0:
        sh, origen = _acciones_portada(facts, fecha), "SEC EDGAR XBRL (portada dei:EntityCommonStockSharesOutstanding; sin dilucion)"
    if not sh or sh <= 0:
        sh, origen = _asof(sh_q, fecha, 150), "SEC EDGAR XBRL (promedio ponderado basico; sin dilucion)"
    if sh and sh > 0 and "portada" in origen and r_adr != 1.0:
        sh = sh / r_adr
    k = _factor_escala(sh, _f(acciones_info)) if r_adr == 1.0 and not e.fx_a_cotizacion else 1.0
    if k != 1.0:                    # p. ej. TBLA 2026: el emisor etiqueto las acciones multiplicadas por mil
        av.append(f"acciones XBRL ({sh:,.0f}) en otra escala que las cotizadas ({float(acciones_info):,.0f}): se reescalan x{k:g}")
        sh *= k
        sh_dil, sh_q = (_reescalar(s, float(acciones_info)) for s in (sh_dil, sh_q))
    if sh and sh > 0:
        e.acciones_diluidas = sh
        fu["acciones_diluidas"] = origen
        if "diluido" not in origen:
            e.acciones_nota = origen
    sh_hist = sh if sh and sh > 0 else (_f(acciones_info) if acciones_info and not e.moneda_conflicto else None)
    if sh_hist and sh_hist > 0 and not rev_q.empty and _asof(sh_q, fecha, 150) is None:   # p. ej. V: sin promedio reciente
        sh_q = pd.Series({d: (_asof(sh_q, d, 150) or float(sh_hist)) for d in rev_q.index}, dtype=float).sort_index()
        av.append("acciones históricas no disponibles en XBRL: donde faltan se asume el número actual de acciones "
                  "(aproximación para múltiplos y serie historica)")
    eq = _asof(eq_s, fecha, 150)
    if eq is not None:
        e.patrimonio = eq
    if eq is not None and sh and sh > 0:
        e.bvps = eq / sh
        fu["bvps"] = "SEC EDGAR XBRL (patrimonio / acciones)"
    ac, pc = _asof(_instante(facts, _ACTIVO_CORR), fecha, 150), _asof(_instante(facts, _PASIVO_CORR), fecha, 150)
    if ac is not None and pc is not None and c is not None:
        deuda_cp = _asof(_instante(facts, _DEUDA_CP + ["us-gaap:LongTermDebtCurrent"]), fecha, 150) or 0.0
        e.nwc_operativo = (ac - c) - (pc - deuda_cp)
        fu["nwc_operativo"] = "SEC EDGAR XBRL ((activo corriente - caja) - (pasivo corriente - deuda corto plazo))"
    # Series anuales alineadas (cada ejercicio = LTM al cierre del trimestre correspondiente)
    if fechas_hist:
        e.hist_fechas = [str(f.date()) for f in fechas_hist]
        ttm = {k: _ttm_rolling(q) for k, q in (("ebit", ebit_q), ("neto", neto_q), ("ocf", ocf_q), ("capex", cx_q),
                                               ("div", div_q), ("imp", imp_q), ("pre", pre_q))}
        e.hist_ebit = [_valor_en(ttm["ebit"], f) for f in fechas_hist]
        e.hist_neto = [_valor_en(ttm["neto"], f) for f in fechas_hist]
        e.hist_ocf = [_valor_en(ttm["ocf"], f) for f in fechas_hist]
        e.hist_capex = [abs(v) if v is not None else None for v in (_valor_en(ttm["capex"], f) for f in fechas_hist)]
        e.hist_dividendos = [abs(v) if v is not None else None for v in (_valor_en(ttm["div"], f) for f in fechas_hist)]
        tasas = []
        for f in fechas_hist:
            i_, p_ = _valor_en(ttm["imp"], f), _valor_en(ttm["pre"], f)
            tasas.append(_clip(i_ / p_, 0.0, TASA_IMPOSITIVA_MAX) if i_ is not None and p_ and p_ > 0 else None)
        e.hist_tasa = tasas
        e.hist_deuda = [_asof(deuda_s, f, 150) for f in fechas_hist]
        e.hist_caja = [_asof(caja_s, f, 150) for f in fechas_hist]
        e.hist_patrimonio = [_asof(eq_s, f, 150) for f in fechas_hist]
        e.hist_acciones = [_asof(sh_dil, f, 150) or _asof(sh_q, f, 150) for f in fechas_hist]
    # Serie TTM trimestral (insumo de la serie historica del valor justo)
    e.serie_ttm = _construir_serie_ttm(
        {"ing": rev_q, "ebit": ebit_q, "ebitda": ebitda_q, "fcf": fcf_q, "eps": eps_q, "neto": neto_q, "da": da_q,
         "capex": cx_q, "interes": int_q, "impuesto": imp_q, "pre": pre_q, "ocf": ocf_q},
        {"caja": caja_s, "deuda": deuda_s, "patrimonio": eq_s, "acciones": sh_q, "ac": _instante(facts, _ACTIVO_CORR),
         "pc": _instante(facts, _PASIVO_CORR), "dcp": _instante(facts, _DEUDA_CP + ["us-gaap:LongTermDebtCurrent"])})
    # Multiplos historicos propios
    if df is not None and not df.empty:
        idx = pd.DatetimeIndex(df.index)
        precio = _precio_sin_ajuste_dividendos(df)
        precio.index = idx.tz_localize(None) if idx.tz is not None else idx
        e.multiplos_hist = _instantaneas_multiplos(
            precio, eps_q if vigente(eps_q) else pd.Series(dtype=float), fcf_q, ebitda_q,
            rev_q if vigente(rev_q) else pd.Series(dtype=float), sh_q, caja_s, deuda_s, eq_s, k_max=anios,
            ocf_q=ocf_q if vigente(ocf_q) else None, ffo_q=_ffo_serie(neto_q, da_q))


def _completar_con_info(e: EntradasValoracion, info: dict, df, sq: float | None = None) -> None:
    """Rellena SOLO lo que falta con yfinance ``info`` y el ``df`` (dividendos); lo marca en ``fuentes``."""
    fu = e.fuentes
    mismatch = bool(e.moneda_conflicto)   # reporte != cotizacion SIN FX: los importes de ``info`` no son comparables con el precio
    cv = _f(e.fx_a_cotizacion) or 1.0     # con FX: los TOTALES de info vienen en la moneda de reporte -> se convierten
    px = _f(e.precio)

    def poner(campo, valor, nota="yfinance info", monetario=True):
        v = _f(valor)
        if v is not None and monetario:
            v *= cv
        if not mismatch and getattr(e, campo) is None and v is not None:
            setattr(e, campo, v)
            fu[campo] = nota + (f" x FX {cv:g}" if monetario and cv != 1.0 else "")
    for campo, clave in (("caja", "totalCash"), ("deuda_total", "totalDebt")):
        if mismatch:
            break
        x, i = _f(getattr(e, campo)), _f(info.get(clave))
        i = i * cv if i is not None else None
        if x is not None and i is not None and i > 0 and x < SUBCONTEO_INFO * i:  # concepto XBRL incompleto/desfasado
            e.avisos.append(f"{campo}: XBRL ({x:,.0f}) < {SUBCONTEO_INFO:.0%} del valor de yfinance ({i:,.0f}); "
                            f"se usa yfinance")
            setattr(e, campo, None)
        elif campo == "caja" and x is not None and i is not None and i > 0 and abs(x - i) / i > UMBRAL_AVISO_CAJA:
            # diferencia moderada: no se sobrescribe (yfinance puede incluir inversiones a largo plazo; el XBRL de
            # algunos emisores etiqueta solo el total de valores negociables, corrientes y no corrientes)
            e.avisos.append(f"caja: XBRL ({x:,.0f}) difiere {abs(x - i) / i:.0%} de yfinance ({i:,.0f}); se usa XBRL "
                            f"(solo inversiones corrientes cuando el emisor las distingue)")
    poner("fcf_ltm", info.get("freeCashflow"))
    poner("ebitda_ltm", info.get("ebitda"))
    poner("ingresos_ltm", info.get("totalRevenue"))
    poner("ocf_ltm", info.get("operatingCashflow"))
    if cv != 1.0:   # ADR: por accion en la unidad cotizada (Yahoo ya suele darlo por ADR; se verifica con sus multiplos)
        poner("eps_ltm", _eps_en_unidad_del_precio(info.get("trailingEps"), info.get("trailingPE"), px, cv, e.ratio_adr),
              monetario=False)
        poner("bvps", _eps_en_unidad_del_precio(info.get("bookValue"), info.get("priceToBook"), px, cv, e.ratio_adr),
              monetario=False)
    else:
        poner("eps_ltm", info.get("trailingEps"))
        poner("bvps", info.get("bookValue"))
    poner("caja", info.get("totalCash"))
    poner("deuda_total", info.get("totalDebt"))
    if cv != 1.0 and sq:
        poner("acciones_diluidas", sq, "marketCap / precio (acciones cotizadas, ya en unidad ADR)", monetario=False)
    else:
        poner("acciones_diluidas", info.get("sharesOutstanding") or info.get("impliedSharesOutstanding"), monetario=False)
    if e.ebit_ltm is None and _f(info.get("operatingMargins")) is not None and e.ingresos_ltm:
        e.ebit_ltm = float(info["operatingMargins"]) * e.ingresos_ltm
        fu["ebit_ltm"] = "yfinance info (margen operativo x ingresos)"
    # Dividendo anual: suma de los ultimos 12 meses del df (dato propio); respaldo en info.
    div = None
    if df is not None and "Dividends" in getattr(df, "columns", []) and len(df):
        idx = pd.DatetimeIndex(df.index)
        idx = idx.tz_localize(None) if idx.tz is not None else idx
        s = df["Dividends"].fillna(0.0).astype(float).copy()
        s.index = idx
        div = float(s[s.index > idx[-1] - pd.Timedelta(days=365)].sum())
        if div > 0:
            fu["dividendo_anual"] = "yfinance history (dividendos de los ultimos 12 meses)"
    if div is None or div <= 0:
        alt = None if (mismatch or cv != 1.0) else (_f(info.get("trailingAnnualDividendRate")) or _f(info.get("dividendRate")))
        if alt:
            div, fu["dividendo_anual"] = alt, "yfinance info"
        elif div is not None:
            fu["dividendo_anual"] = "yfinance history (sin dividendos en 12 meses)"
    e.dividendo_anual = div
    if div is not None and _f(e.precio):
        e.dividend_yield = float(div) / float(e.precio)
    if e.fcf_ltm is None:
        e.avisos.append("FCF no disponible")


def _completar_con_estados(e: EntradasValoracion, tk_obj: Any) -> None:
    """Emisores SIN datos en SEC EDGAR (p. ej. SMEGF, ENR.DE): completa lo que ``info`` no trae (capex, D&A, tasa impositiva, intereses e
    historia anual) con los estados financieros de yfinance. TTM = suma de 4 trimestres completos; si no los hay, el ultimo ejercicio.
    Con presentaciones en la SEC no se llama (EDGAR manda)."""
    if e.moneda_conflicto or tk_obj is None:
        return
    fx, fu = _f(e.fx_a_cotizacion) or 1.0, e.fuentes

    def tabla(attr):
        try:
            t = getattr(tk_obj, attr, None)
            return t if t is not None and len(t) and len(t.columns) else None
        except Exception:  # noqa: BLE001
            return None

    def fila(t, nombre):
        if t is None or nombre not in t.index:
            return []
        s = t.loc[nombre]
        return [_f(s[c]) for c in sorted(t.columns, reverse=True)]           # de mas reciente a mas antiguo

    def ttm(q, a, nombre):
        v = fila(q, nombre)[:4]
        if len(v) == 4 and all(x is not None for x in v):
            return sum(v)
        return next((x for x in fila(a, nombre)[:1] if x is not None), None)
    cf_q, cf_a = tabla("quarterly_cashflow"), tabla("cashflow")
    is_q, is_a = tabla("quarterly_income_stmt"), tabla("income_stmt")
    nota = "yfinance (estados financieros; emisor sin datos en SEC EDGAR)"
    for campo, v in (("capex_ltm", ttm(cf_q, cf_a, "Capital Expenditure")), ("da_ltm", ttm(cf_q, cf_a, "Depreciation And Amortization")),
                     ("gasto_interes_ltm", ttm(is_q, is_a, "Interest Expense"))):
        if getattr(e, campo) is None and v is not None:
            setattr(e, campo, abs(v) * fx)
            fu[campo] = nota
    imp, pre = ttm(is_q, is_a, "Tax Provision"), ttm(is_q, is_a, "Pretax Income")
    if e.tasa_impositiva is None and imp is not None and pre and pre > 0:
        e.tasa_impositiva, fu["tasa_impositiva"] = _clip(imp / pre, 0.0, TASA_IMPOSITIVA_MAX), nota
    for campo, t, nombre in (("hist_ingresos", is_a, "Total Revenue"), ("hist_ebitda", is_a, "EBITDA"), ("hist_eps", is_a, "Diluted EPS"),
                             ("hist_fcf", cf_a, "Free Cash Flow")):
        v = [x * fx for x in fila(t, nombre)[::-1] if x is not None]
        if not getattr(e, campo) and v and not (campo == "hist_eps" and e.ratio_adr):
            setattr(e, campo, v)
            fu[campo] = nota


# --- Serie historica del Valor Justo (estilo GuruFocus GF Value) -----------------------------------------------------
def _hash_estable(*objs: Any) -> str:
    import hashlib
    return hashlib.md5(repr(objs).encode("utf-8")).hexdigest()[:12]


def _cercano(fechas: np.ndarray, objetivo: pd.Timestamp, tol_dias: int) -> int | None:
    """Indice de la fecha mas cercana a ``objetivo`` (dentro de ``tol_dias``) en el arreglo ordenado ``fechas``."""
    if len(fechas) == 0:
        return None
    i = int(np.searchsorted(fechas, np.datetime64(objetivo)))
    mejor, dmin = None, None
    for j in (i - 1, i):
        if 0 <= j < len(fechas):
            d = abs((pd.Timestamp(fechas[j]) - objetivo).days)
            if d <= tol_dias and (dmin is None or d < dmin):
                mejor, dmin = j, d
    return mejor


def _entradas_en(e: EntradasValoracion, rows: list[dict], fechas_rows: np.ndarray, i: int, t: pd.Timestamp,
                 px_raw: pd.Series, div: pd.Series | None, k_max: int) -> EntradasValoracion | None:
    """``EntradasValoracion`` de la fecha de PUBLICACION ``t`` del cierre ``rows[i]``: solo usa filas ``<= i`` y precios
    ``<= t`` (sin look-ahead). Rf, ERP, beta, sector y moneda son los VIGENTES (no son PIT). Sin forward de yfinance."""
    r = rows[i]
    px_t = _px_asof(px_raw, t)
    sh = _f(r.get("acciones"))
    if px_t is None or not sh or sh <= 0:
        return None
    d_i = pd.Timestamp(r["fecha"])
    pre, imp = _f(r.get("pre")), _f(r.get("impuesto"))
    eq = _f(r.get("patrimonio"))
    ac, pc, caja, dcp = _f(r.get("ac")), _f(r.get("pc")), _f(r.get("caja")), _f(r.get("dcp")) or 0.0
    ent = EntradasValoracion(
        ticker=e.ticker, precio=px_t, acciones_diluidas=sh, fcf_ltm=_f(r.get("fcf")), ebitda_ltm=_f(r.get("ebitda")),
        ebit_ltm=_f(r.get("ebit")), ingresos_ltm=_f(r.get("ing")), eps_ltm=_f(r.get("eps")),
        bvps=eq / sh if eq is not None else None, caja=caja, deuda_total=_f(r.get("deuda")),
        tasa_impositiva=_clip(imp / pre, 0.0, TASA_IMPOSITIVA_MAX) if imp is not None and pre and pre > 0 else None,
        capex_ltm=abs(_f(r.get("capex"))) if _f(r.get("capex")) is not None else None, da_ltm=_f(r.get("da")),
        nwc_operativo=(ac - caja) - (pc - dcp) if ac is not None and pc is not None and caja is not None else None,
        gasto_interes_ltm=abs(_f(r.get("interes"))) if _f(r.get("interes")) is not None else None,
        beta=e.beta, rf=e.rf, sector=e.sector, industria=e.industria, moneda_conflicto=e.moneda_conflicto)
    if div is not None and len(div):
        ent.dividendo_anual = float(div[(div.index > t - pd.Timedelta(days=365)) & (div.index <= t)].sum())
    # Series anuales hasta d_i: un punto por ejercicio (filas ~1 anio antes cada una)
    for campo, clave in (("hist_fcf", "fcf"), ("hist_ingresos", "ing"), ("hist_ebitda", "ebitda"), ("hist_eps", "eps")):
        vals = []
        for k in range(ANIOS_HISTORIA, -1, -1):
            j = _cercano(fechas_rows[:i + 1], d_i - pd.DateOffset(years=k), 50)
            v = _f(rows[j].get(clave)) if j is not None else None
            if v is not None:
                vals.append(v)
        setattr(ent, campo, vals)
    # Multiplos propios en k = 1..k_max anios antes (snapshot publicado hace >= 1 anio: nunca posterior a t)
    mh: dict[str, list[float]] = {k: [] for k in RANGOS_MULTIPLOS}
    for k in range(k_max, 0, -1):
        j = _cercano(fechas_rows[:i + 1], d_i - pd.DateOffset(years=k), 50)
        if j is None:
            continue
        rj = rows[j]
        pj = _px_asof(px_raw, pd.Timestamp(rj["fecha"]) + pd.Timedelta(days=REZAGO_PUBLICACION_DIAS))
        shj = _f(rj.get("acciones"))
        if pj is None or not shj:
            continue
        cap = pj * shj
        eps_j, fcf_j, eb_j, rev_j, eq_j = (_f(rj.get(x)) for x in ("eps", "fcf", "ebitda", "ing", "patrimonio"))
        if eps_j and eps_j > 0:
            mh["pe"].append(pj / eps_j)
        if fcf_j and fcf_j > 0:
            mh["p_fcf"].append(cap / fcf_j)
        if rev_j and rev_j > 0:
            mh["p_s"].append(cap / rev_j)
        ffo_j = (_f(rj.get("neto")) or 0.0) + (_f(rj.get("da")) or 0.0) if _f(rj.get("neto")) is not None and _f(rj.get("da")) is not None else None
        if ffo_j and ffo_j > 0:
            mh["p_ffo"].append(cap / ffo_j)
        c_j, d_j = _f(rj.get("caja")), _f(rj.get("deuda"))
        if c_j is not None and d_j is not None:
            if fcf_j and fcf_j > 0:
                mh["ev_fcf"].append((cap + d_j - c_j) / fcf_j)
            if eb_j and eb_j > 0:
                mh["ev_ebitda"].append((cap + d_j - c_j) / eb_j)
            ocf_j = _f(rj.get("ocf"))
            if ocf_j and ocf_j > 0:
                mh["ev_ocf"].append((cap + d_j - c_j) / ocf_j)
            if rev_j and rev_j > 0:
                mh["ev_revenue"].append((cap + d_j - c_j) / rev_j)
        if eq_j and eq_j > 0:
            mh["pb"].append(cap / eq_j)
    ent.multiplos_hist = mh
    _validar_por_accion(ent)
    return ent


def _px_asof(s: pd.Series, t: pd.Timestamp, max_dias: int = 10) -> float | None:
    """Ultimo cierre en o antes de ``t`` (maximo ``max_dias`` de antiguedad); None si no hay."""
    i = int(s.index.searchsorted(t, side="right")) - 1
    if i < 0 or (t - s.index[i]).days > max_dias:
        return None
    return float(s.iloc[i])


def _smoothstep(u: np.ndarray) -> np.ndarray:
    u = np.clip(u, 0.0, 1.0)
    return u * u * (3.0 - 2.0 * u)


def suavizar_causal(eventos: list[tuple[pd.Timestamp, pd.Timestamp, float]], grilla: pd.DatetimeIndex) -> np.ndarray:
    """Evalua en ``grilla`` la curva que, en cada evento ``(inicio, fin, valor)``, transita de forma monotona (smoothstep,
    C1) del valor anterior al nuevo entre ``inicio`` y ``fin`` y se mantiene hasta el siguiente evento. Es CAUSAL: el valor
    en ``x`` solo depende de eventos con ``inicio <= x`` (un spline interpolante entre reportes usaria el reporte
    siguiente = look-ahead). Antes del primer evento devuelve NaN."""
    ini = np.array([pd.Timestamp(a).value for a, _, _ in eventos], dtype=float)
    fin = np.array([pd.Timestamp(b).value for _, b, _ in eventos], dtype=float)
    val = np.array([v for _, _, v in eventos], dtype=float)
    x = grilla.values.astype("datetime64[ns]").astype(np.int64).astype(float)
    k = np.searchsorted(ini, x, side="right") - 1
    out = np.full(len(x), np.nan)
    ok = k >= 0
    kk = np.where(ok, k, 0)
    prev = np.where(kk > 0, val[np.maximum(kk - 1, 0)], val[kk])
    dur = np.maximum(fin[kk] - ini[kk], 1.0)
    u = (x - ini[kk]) / dur
    out[ok] = (prev + (val[kk] - prev) * _smoothstep(u))[ok]
    return out


def _fmt_banda(p: int) -> str:
    return f"{'+' if p > 0 else '-'}{abs(p)}%"


def _g_proyeccion(modelos_medio: list[dict]) -> tuple[float, str]:
    """Tasa de proyeccion ILUSTRATIVA: ``PROYECCION_AMORTIGUACION*g1_medio + (1-PROYECCION_AMORTIGUACION)*g∞``, con g1_medio =
    promedio de la etapa 1 de los DCF aplicables del Medio; acotada a [0, PROYECCION_TOPE]."""
    g1s = [m["g1"] for m in modelos_medio if m.get("aplicable") and m.get("g1") is not None]
    ginf = G_TERMINAL["medio"]
    if not g1s:
        return ginf, "sin DCF aplicables: g∞ del Medio"
    g = PROYECCION_AMORTIGUACION * float(np.mean(g1s)) + (1.0 - PROYECCION_AMORTIGUACION) * ginf
    return _clip(g, 0.0, PROYECCION_TOPE), (f"{PROYECCION_AMORTIGUACION:.0%} x g etapa 1 medio de los DCF "
                                            f"({np.mean(g1s) * 100:.1f} %) + {1 - PROYECCION_AMORTIGUACION:.0%} x g∞")


def serie_valor_justo_historica(entradas: Any, df: pd.DataFrame, params: Any = None,
                                modelos_activos: list[str] | None = None, modo: str | None = None,
                                anios: int | None = None, usar_cache: bool = True,
                                paso_dias: int = PASO_SERIE_DIAS) -> dict:
    """Curva historica del Valor Justo (escenario MEDIO) con 6 bandas simetricas y proyeccion ilustrativa de 12 meses.

    Metodo
    ------
    1. Para cada cierre trimestral de ``entradas.serie_ttm`` (TTM de EDGAR) se arma un ``EntradasValoracion`` valido en su
       FECHA DE PUBLICACION (cierre + ``REZAGO_PUBLICACION_DIAS`` = 45 d) y se corre el motor Medio completo (mismos 15
       modelos y misma consolidacion por familias que el valor actual). PIT estricto: cada punto usa solo filas y precios
       publicados hasta su fecha; la mediana de multiplos en t usa solo ejercicios >= 1 anio anteriores; el crecimiento
       forward de yfinance NO se usa (no es PIT).
    2. Suavizado CAUSAL entre reportes (``suavizar_causal``): tras cada reporte la curva transita en ``TRANSICION_DIAS`` (45 d)
       con smoothstep monotono (sin escalones, sin overshoot) y se mantiene hasta el siguiente. Se prefiere a un spline
       interpolante porque este usaria el reporte siguiente (look-ahead).
    3. ANCLA: el ultimo punto (ultima vela) es el valor justo Medio ACTUAL (``entradas`` completas, con forward y el ultimo
       balance); el tramo final se ajusta para aterrizar en el (es lo unico no-PIT, y se informa en ``notas``/``ancla``).
    4. Bandas: valor justo x (1 + p), p en {+30, +20, +10, -10, -20, -30} %.
    5. Proyeccion (ILUSTRATIVA, no una prediccion): el valor justo crece ``g_proyeccion`` anual durante 12 meses desde el
       ancla (``_g_proyeccion``: 50 % del crecimiento de etapa 1 de los DCF Medio + 50 % de g∞, tope 15 %).
    No son PIT y se declaran: Rf (^TNX), ERP, beta, sector y los sliders del usuario (WACC/g) son los VIGENTES para todas
    las fechas. Con menos de MIN_PUNTOS_MULTIPLO ejercicios previos los multiplos no aplican y la curva se apoya en DCF y
    Valor (en nube, 3 anios de historia, hay menos puntos).
    Devuelve estructuras ligeras (fechas ISO y floats; None donde no hay dato): {ticker, modo, anios, fechas, valor_justo,
    precio, bandas{"+30%"...}, proyeccion{fechas, valor_justo, bandas, g_anual, metodo}, ancla{fecha, valor_justo},
    puntos_trimestrales[...], notas[...], ilustrativa_proyeccion, desde_cache, tiempo_s}. Con cache de disco en local."""
    import time
    t0 = time.time()
    e, p = _como_entradas(entradas), _como_params(params)
    if modelos_activos is None:     # mismo conjunto que la tarjeta (activos por defecto del perfil actual) para que el ancla coincida
        modelos_activos = list(perfil_valoracion(e)["modelos_por_defecto"])
    modo, anios = _resolver_modo(modo or e.modo, anios or (None if modo else e.anios_historia))
    ticker = e.ticker or ""
    base = {"ticker": ticker, "modo": modo, "anios": anios, "fechas": [], "valor_justo": [], "precio": [],
            "bandas": {_fmt_banda(b): [] for b in BANDAS_PCT},
            "proyeccion": {"fechas": [], "valor_justo": [], "bandas": {_fmt_banda(b): [] for b in BANDAS_PCT},
                           "g_anual": None, "metodo": None},
            "ancla": None, "puntos_trimestrales": [], "notas": [], "ilustrativa_proyeccion": True,
            "escenario": "medio", "desde_cache": False, "tiempo_s": 0.0}
    notas = base["notas"]
    if df is None or len(df) == 0 or "Close" not in df.columns:
        notas.append("sin precios: no se puede construir la serie")
        return base
    from src.reporting import cache_local
    cachear = bool(usar_cache and modo == "local" and cache_local.habilitado())
    clave = f"serie_vj:{ticker.upper()}:{anios}:{_ultima_fecha(df)}:{_hash_estable(asdict(p), sorted(modelos_activos) if modelos_activos is not None else None, paso_dias, e.fecha_ltm, e.precio)}"
    if cachear:
        previo = cache_local.obtener(clave, VERSION_CODIGO)
        if isinstance(previo, dict) and previo.get("fechas"):
            previo["desde_cache"], previo["tiempo_s"] = True, round(time.time() - t0, 4)
            return previo
    idx = pd.DatetimeIndex(df.index)
    idx = idx.tz_localize(None) if idx.tz is not None else idx
    px_raw = _precio_sin_ajuste_dividendos(df)
    px_raw.index = idx
    div = None
    if "Dividends" in df.columns:
        div = df["Dividends"].fillna(0.0).astype(float).copy()
        div.index = idx
        div = div[div > 0]
    ultima = idx[-1]
    rows = [r for r in (e.serie_ttm or []) if r.get("fecha")]
    fechas_rows = np.array([np.datetime64(pd.Timestamp(r["fecha"])) for r in rows])
    inicio = ultima - pd.DateOffset(years=anios)
    notas.append("Parámetros de mercado NO point-in-time: Rf (^TNX), ERP, beta, sector y los sliders de WACC/g son los "
                 "vigentes en todas las fechas.")
    notas.append("Suavizado causal: tras cada reporte el valor justo transita en "
                 f"{TRANSICION_DIAS} días; no se usa el reporte siguiente (sin look-ahead).")
    notas.append("El crecimiento forward de yfinance no se usa en los puntos históricos (no es PIT); el último punto (ancla) "
                 "sí lo incluye.")
    k_max = min(anios, 10)
    puntos: list[dict] = []
    descartados: list[str] = []
    for i, r in enumerate(rows):
        t = pd.Timestamp(r["fecha"]) + pd.Timedelta(days=REZAGO_PUBLICACION_DIAS)
        if t < inicio - pd.Timedelta(days=100) or t > ultima - pd.Timedelta(days=ANCLA_SEPARACION_DIAS):
            continue
        ent = _entradas_en(e, rows, fechas_rows, i, t, px_raw, div, k_max)
        if ent is None:
            continue
        veci = [_f(rows[j].get("acciones")) for j in range(max(0, i - 4), min(len(rows), i + 5)) if j != i]
        veci = [x for x in veci if x and x > 0]
        if veci and ent.acciones_diluidas:
            m_v = float(np.median(veci))
            if not m_v / SALTO_ACCIONES_X <= ent.acciones_diluidas <= m_v * SALTO_ACCIONES_X:
                descartados.append(f"{r['fecha']}: acciones {ent.acciones_diluidas:,.0f} difieren > {SALTO_ACCIONES_X:g}x de sus vecinas")
                continue
        ms = calcular_modelos(ent, p, "medio")
        agg = agregar_valor_justo(ms, modelos_activos, p.margen_seguridad, ent.precio)
        if agg["fair_value"] is None:
            continue
        if ent.precio and not ent.precio / VJ_ABSURDO_X <= agg["fair_value"] <= ent.precio * VJ_ABSURDO_X:
            descartados.append(f"{r['fecha']}: valor justo {agg['fair_value']:,.2f} absurdo frente al precio {ent.precio:,.2f} "
                               f"(fuera de [1/{VJ_ABSURDO_X:g}x, {VJ_ABSURDO_X:g}x])")
            continue
        puntos.append({"fecha_cierre": r["fecha"], "fecha_publicacion": str(t.date()),
                       "valor_justo": float(agg["fair_value"]), "n_modelos": agg["n_usados"]})
    if descartados:
        notas.append(f"{len(descartados)} punto(s) trimestral(es) descartado(s) por dato absurdo (la curva no los usa): "
                     + "; ".join(descartados))
    base["puntos_descartados"] = len(descartados)
    # Ancla: valor justo Medio ACTUAL
    ms_act = calcular_modelos(e, p, "medio")
    agg_act = agregar_valor_justo(ms_act, modelos_activos, p.margen_seguridad, e.precio)
    v_act = agg_act["fair_value"]
    if v_act is None and not puntos:
        notas.append("sin valor justo calculable (datos insuficientes)")
        base["tiempo_s"] = round(time.time() - t0, 4)
        return base
    if v_act is None:
        notas.append("sin valor justo actual: no hay ancla; la serie termina en el ultimo reporte")
    base["puntos_trimestrales"] = puntos
    ev: list[tuple[pd.Timestamp, pd.Timestamp, float]] = []
    for k, pt in enumerate(puntos):
        ini = pd.Timestamp(pt["fecha_publicacion"])
        sig = pd.Timestamp(puntos[k + 1]["fecha_publicacion"]) if k + 1 < len(puntos) else None
        fin = ini + pd.Timedelta(days=TRANSICION_DIAS)
        if sig is not None:
            fin = min(fin, sig)
        ev.append((ini, fin, pt["valor_justo"]))
    ancla_info = None
    if v_act is not None:
        ini_a = ultima - pd.Timedelta(days=TRANSICION_DIAS)
        if ev and ev[-1][0] > ini_a:              # ultimo reporte reciente: el tramo hasta el ancla se reparte a mitades
            ini_a = ev[-1][0] + (ultima - ev[-1][0]) / 2
        if ev:
            ev[-1] = (ev[-1][0], min(ev[-1][1], ini_a), ev[-1][2])
        ev.append((ini_a, ultima, float(v_act)))
        prev = ev[-2][2] if len(ev) > 1 else None
        ancla_info = {"fecha": str(ultima.date()), "valor_justo": float(v_act), "precio": _f(e.precio),
                      "salto_vs_reporte_previo_pct": ((v_act / prev - 1.0) * 100.0) if prev else None}
        base["ancla"] = ancla_info
    ini_s = max(ev[0][0], inicio) if ev else inicio
    grilla = pd.date_range(ini_s, ultima, freq=f"{max(1, int(paso_dias))}D")
    if len(grilla) == 0 or grilla[-1] != ultima:
        grilla = grilla.append(pd.DatetimeIndex([ultima]))
    vj = suavizar_causal(ev, grilla)
    ok = np.isfinite(vj)
    grilla, vj = grilla[ok], vj[ok]
    base["fechas"] = [str(d.date()) for d in grilla]
    base["valor_justo"] = [round(float(v), 4) for v in vj]
    base["precio"] = [(_px_asof(px_raw, d) if d <= ultima else None) for d in grilla]
    base["precio"] = [round(v, 4) if v is not None else None for v in base["precio"]]
    base["bandas"] = {_fmt_banda(b): [round(float(v) * (1 + b / 100.0), 4) for v in vj] for b in BANDAS_PCT}
    if v_act is not None:
        g, metodo = _g_proyeccion(ms_act)
        dias = np.arange(0, PROYECCION_DIAS + 1, max(1, int(paso_dias)))
        if dias[-1] != PROYECCION_DIAS:
            dias = np.append(dias, PROYECCION_DIAS)
        vp = float(v_act) * (1.0 + g) ** (dias / 365.0)
        base["proyeccion"] = {
            "fechas": [str((ultima + pd.Timedelta(days=int(d))).date()) for d in dias],
            "valor_justo": [round(float(v), 4) for v in vp],
            "bandas": {_fmt_banda(b): [round(float(v) * (1 + b / 100.0), 4) for v in vp] for b in BANDAS_PCT},
            "g_anual": g, "metodo": metodo + "; ILUSTRATIVA, no una predicción"}
    if not puntos:
        notas.append("sin reportes trimestrales utilizables en la ventana: solo el valor justo actual")
    base["tiempo_s"] = round(time.time() - t0, 4)
    if cachear:
        cache_local.guardar(clave, base, "serie_vj", ticker, version=VERSION_CODIGO)
    if modo == "nube":
        import gc
        gc.collect()
    return base
