# Rendimiento por acción: mediciones, almacenamiento y recomendaciones

Fecha de medición: 5 de diciembre de 2026 (sábado, mercado cerrado), Windows 11, Python 3.12, red doméstica real.
Tickers: AAPL, NVDA, MELI, JPM y SPOT. Código: `main` en c516f64 más los cambios de este documento.

## 1. Cómo se midió

* Un proceso nuevo por caso (`scratchpad/medir.py`), para que la memoria de un ticker no contamine la del siguiente.
  Se mide `main.analizar_ticker(periodo="10y")` y, después, lo que la app calcula al mostrar el ticker: valor justo
  propio (`fv.calcular_escenarios`), valor justo InvestingPro con pares y consenso (`app_ui.calcular_ip`) y las dos
  series históricas (`calcular_serie`, `calcular_serie_ip`).
* Tiempos por etapa: cada función de etapa se envuelve en su módulo (`descargar_historial`, `calcular_zonas_pit`,
  `calcular_regimen`, `calcular_pisos_valoracion`, `extraer_entradas`, `compras_insiders`, `obtener_13f_ticker`,
  `consultar_flujo_congreso_stock_act`, `backtest_ticker`, `obtener_pares`...).
* Memoria: psutil no está instalado. Se usa el RSS (working set) y su pico mediante `GetProcessMemoryInfo` del sistema
  operativo. La memoria «retenida» se mide tras `del res` y `gc.collect()`.
* Red: contador en la capa de transporte real de cada librería: `curl_cffi` (yfinance), `HTTPTransport` de
  `httpx2` (edgartools; no cuenta lo que su caché HTTP sirve sin red), `requests` y `urllib` (STOCK Act).
* Disco: tamaño añadido a cachés aisladas por caso (`NIVELES_DATA_DIR`, `EDGAR_LOCAL_DATA_DIR` y directorio del
  STOCK Act). **Frío** significa cachés vacías: el primer ticker paga además las cachés compartidas (ZIP del STOCK
  Act, benchmark y ^TNX). **Caliente** es la misma secuencia repetida con las cachés llenas.
* «Total» incluye unos 6 s de importación (`app_ui` + NiceGUI + pandas), que la app paga una sola vez al arrancar.

## 2. Tiempos por etapa (segundos), memoria y peticiones de red

| Caso | Ticker | Total | analizar | Precios | info | Zonas | Régimen+bench | Pisos val. (XBRL) | Entradas VJ | Form 4 | 13F | STOCK Act | Backtest | VJ propio | VJ IP+pares | Serie VJ | Serie IP | RSS pico MB | RSS retenida MB | Peticiones |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| completo frío | AAPL | 86.7 | 77.9 | 1.92 | 0.84 | 0.10 | 1.15 | 1.90 | 1.63 | 8.86 | 10.23 | **47.26** | 4.52 | 0.02 | 2.83 | 0.49 | 0.31 | 463 | 342 | 175 |
| completo frío | NVDA | 48.9 | 38.5 | 1.01 | 0.37 | 0.13 | 0.46 | 1.97 | 2.30 | 11.00 | 10.73 | 4.63 | 5.71 | 0.02 | 2.00 | 0.38 | 0.31 | 466 | 345 | 176 |
| completo frío | MELI | 33.4 | 23.4 | 0.82 | 0.36 | 0.10 | 0.40 | 1.76 | 1.86 | 2.78 | 7.85 | 3.19 | 4.13 | 0.02 | 2.41 | 0.36 | 0.27 | 462 | 345 | 130 |
| completo frío | JPM | 66.7 | 57.0 | 0.97 | 0.37 | 0.08 | 0.34 | 2.64 | 1.43 | **33.78** | 9.77 | 3.30 | 4.16 | 0.00 | 3.62 | 0.26 | 0.25 | 501 | 379 | 236 |
| completo frío | SPOT | 51.9 | 43.7 | 3.06 | 0.37 | 0.08 | 0.47 | 1.99 | 0.56 | 20.30 | 9.63 | 3.34 | 3.81 | 0.01 | 2.10 | 0.03 | 0.03 | 449 | 329 | 183 |
| completo caliente | AAPL | 29.8 | 22.9 | 0.98 | 0.01 | 0.10 | 0.37 | 1.84 | 0.03 | 4.98 | 7.37 | 3.05 | 4.05 | 0.02 | 0.41 | 0.01 | 0.02 | 463 | 341 | 50 |
| completo caliente | NVDA | 33.1 | 26.0 | 1.52 | 0.01 | 0.10 | 0.41 | 2.48 | 0.03 | 5.27 | 9.26 | 2.87 | 3.68 | 0.02 | 0.62 | 0.01 | 0.02 | 467 | 342 | 54 |
| completo caliente | MELI | 26.6 | 19.9 | 0.83 | 0.01 | 0.10 | 0.39 | 1.74 | 0.03 | 2.33 | 6.44 | 3.58 | 4.32 | 0.02 | 0.36 | 0.01 | 0.02 | 464 | 343 | 18 |
| completo caliente | JPM | 44.7 | 37.6 | 0.96 | 0.01 | 0.12 | 0.42 | 2.28 | 0.03 | 14.02 | 10.40 | 4.88 | 4.34 | 0.00 | 0.41 | 0.01 | 0.03 | 503 | 379 | 123 |
| completo caliente | SPOT | 29.4 | 22.6 | 0.87 | 0.01 | 0.07 | 0.33 | 1.25 | 0.03 | 4.62 | 7.90 | 3.53 | 3.90 | 0.01 | 0.56 | 0.01 | 0.02 | 447 | 326 | 51 |
| rápido frío | AAPL | 16.2 | 7.0 | 1.84 | 0.45 | 0.11 | 1.45 | 1.89 | 1.92 | — | — | — | — | 0.01 | 2.23 | 0.48 | 0.39 | 318 | 318 | 64 |
| rápido frío | NVDA | 14.0 | 5.3 | 0.91 | 0.39 | 0.08 | 0.31 | 1.72 | 1.70 | — | — | — | — | 0.03 | 2.64 | 0.34 | 0.28 | 322 | 322 | 70 |
| rápido frío | MELI | 15.3 | 5.2 | 0.85 | 0.41 | 0.09 | 0.35 | 1.56 | 1.78 | — | — | — | — | 0.02 | 2.75 | 0.48 | 0.37 | 323 | 323 | 83 |
| rápido frío | JPM | 14.9 | 5.8 | 1.13 | 0.39 | 0.09 | 0.40 | 2.22 | 1.43 | — | — | — | — | 0.00 | 2.02 | 0.24 | 0.23 | 367 | 367 | 62 |
| rápido frío | SPOT | 14.0 | 4.4 | 1.19 | 1.08 | 0.07 | 0.38 | 1.03 | 0.50 | — | — | — | — | 0.01 | 3.26 | 0.03 | 0.04 | 283 | 283 | 82 |
| rápido caliente | AAPL | 11.2 | 3.6 | 0.94 | 0.01 | 0.09 | 0.44 | 1.98 | 0.03 | — | — | — | — | 0.02 | 0.37 | 0.01 | 0.02 | 316 | 311 | 9 |
| rápido caliente | NVDA | 10.2 | 3.6 | 0.87 | 0.01 | 0.10 | 0.43 | 2.05 | 0.02 | — | — | — | — | 0.02 | 0.41 | 0.01 | 0.02 | 316 | 313 | 9 |
| rápido caliente | MELI | 9.3 | 3.1 | 0.89 | 0.01 | 0.09 | 0.38 | 1.56 | 0.03 | — | — | — | — | 0.02 | 0.41 | 0.01 | 0.02 | 312 | 311 | 9 |
| rápido caliente | JPM | 10.8 | 4.2 | 0.90 | 0.01 | 0.09 | 0.37 | 2.72 | 0.03 | — | — | — | — | 0.00 | 0.37 | 0.01 | 0.02 | 365 | 355 | 9 |
| rápido caliente | SPOT | 12.8 | 6.1 | 0.80 | 0.01 | 0.07 | 0.33 | 4.74 | 0.03 | — | — | — | — | 0.01 | 0.36 | 0.01 | 0.02 | 269 | 269 | 10 |

Notas: «Pisos val. (XBRL)» incluye la descarga y el parseo de `companyfacts` de EDGAR (entre 0.8 y 1.3 s; SPOT
4.2 s en un caso). En frío, `_facts` se llama **dos veces** por ticker: una en `calcular_pisos_valoracion` y otra en
`extraer_entradas`. El RSS base tras las importaciones es de unos 246 MB en todos los casos.

### Tamaño del resultado `res` y disco añadido a las cachés (completo frío)

| Ticker | `res` pickle KB | pickle+zlib KB | precios (df) pickle KB | `res` sin df/form4/r13f, JSON KB (gzip) | `cache_local`+benchmark KB | edgartools `_tcache` KB | STOCK Act KB | Form 4 / 13F / pares (peticiones) |
|---|---|---|---|---|---|---|---|---|
| AAPL | 211 | 105 | 159 | 87 (23) | 2 325* | 3 311 | **152 179*** | 74 / 35 / 50 |
| NVDA | 211 | 106 | 159 | 85 (23) | 108 | 824 | 0 | 80 / 25 / 59 |
| MELI | 211 | 73 | 159 | 84 (22) | 112 | 344 | 0 | 22 / 25 / 71 |
| JPM | 207 | 101 | 159 | 81 (21) | 108 | 4 173 | 0 | 149 / 25 / 50 |
| SPOT | 172 | 56 | 138 | 55 (16) | 24 | 199 | 0 | 76 / 25 / 68 |

\* Lo paga el primer ticker y es compartido: el ZIP del STOCK Act descomprimido (**149 MB** en
`src/data/_cache/congress-trading-monitor`; en la app instalada, en `directorio_cache()`), el benchmark ^GSPC
(unos 2.2 MB en CSV) y ^TNX.

## 3. Qué domina

1. **Red SEC (Form 4 + 13F): entre 9 y 44 s en frío y entre 9 y 24 s en caliente.** El 13F hace 25 peticiones por
   ticker *siempre*, también en caliente, aunque consulta los mismos 5 gestores y los mismos 2 trimestres para todos los
   tickers. Form 4 va de 22 a 149 peticiones según la actividad de insiders (JPM: 34 s).
2. **STOCK Act en frío: 47 s** (descarga del ZIP del repositorio y extracción de 149 MB a disco, una vez cada 24 h).
   En caliente, de 3 a 5 s por ticker leyendo los JSON descomprimidos.
3. **Backtest walk-forward: unos 4 s de CPU** (no los 80 s que dice el docstring antiguo de `app_ui`).
4. **Pares de InvestingPro en frío: 2-3 s y 50-71 peticiones** (caché SQLite de 24 h; en caliente, 0.4 s).
5. Resto (precios, zonas, régimen, XBRL, valor justo, series): unos 3-5 s.
6. Memoria: el análisis completo sube el RSS de 246 a unos 450-500 MB (edgartools y los parseos de Form 4/13F) y el
   proceso retiene unos 330-380 MB después. El modo rápido se queda en 270-370 MB.
7. El `res` completo pesa unos 210 KB en pickle; 160 KB son los precios. Sin precios ni DataFrames de la SEC, el JSON
   ocupa 55-87 KB y 16-23 KB comprimido.

## 4. Recomendaciones priorizadas

| # | Recomendación | Impacto estimado | Riesgo | Responsable | Estado |
|---|---|---|---|---|---|
| 1 | **No recalcular**: persistir el resultado por ticker y reutilizarlo mientras siga vigente (al abrir, en el escaneo y en el CLI) | 25-87 s → 0.05 s por ticker ya calculado | bajo | este agente | **hecho** (§5, §6) |
| 2 | **Form 4, 13F y STOCK Act en paralelo** y solapados con zonas, régimen, valoración y backtest | unos 5-7 s por ticker en caliente (ver §5) | bajo | `main.py` | **hecho** |
| 3 | **Backtest memoizado por huella de precios** (mismos precios, años y código ⇒ mismo resumen) | 4 s de CPU cuando los precios no cambian (reaperturas tras el cierre, escaneo tras un análisis, CLI) | bajo | `main.py` + `cache_resultados.py` | **hecho** |
| 4 | 13F: cachear por proceso o en disco las tenencias parseadas de cada filing de cada gestor (los filings no cambian una vez presentados); hoy se descargan y parsean 25 veces por ticker | 6-10 s y 25 peticiones por ticker | bajo | `src/data/sec_edgar.py` | propuesto |
| 5 | Form 4: caché en disco de los filings ya parseados por accession number (inmutables) y descarga en paralelo con el límite de la SEC (10/s) | hasta 30 s en tickers con mucha actividad (JPM) | medio | `src/data/sec_edgar.py` | propuesto |
| 6 | STOCK Act: leer directamente del ZIP (sin extraer 149 MB) y con un índice por ticker; o descargar solo los JSON necesarios | −149 MB de disco y 3-5 s por ticker | medio | `src/data/stock_act.py` | propuesto |
| 7 | XBRL: reutilizar dentro del mismo análisis los `facts` ya descargados por `calcular_pisos_valoracion` en `extraer_entradas` (hoy se descargan dos veces en frío) | unos 1-2 s en frío | bajo | `valuation_floors.py` / `fair_value.py` | propuesto |
| 8 | Modo nube: sin STOCK Act (149 MB de disco temporal y 47 s en frío) y sin 13F por defecto; 3 años de precios (ya se hace) | evita el pico de disco y reduce unos 20 s | bajo | `app_ui.py` / `main.py` | propuesto |
| 9 | Liberar memoria tras el análisis completo: el proceso retiene unos 100 MB de edgartools; en la nube, reciclar el proceso de cálculo (`run.cpu_bound` ya aísla en un proceso aparte en local) | −100 MB retenidos | bajo | `app_ui.py` | propuesto |

## 5. Optimizaciones aplicadas: antes y después

### 5.1 Resultados idénticos

yfinance devuelve precios ajustados con ruido de unos 1e-10 entre dos descargas del mismo histórico (comprobado:
`mae60_media` de MELI `-0.16669422559577565` frente a `-0.16669422557683825` con el código ANTIGUO ejecutado dos
veces). Por eso la comparación directa con red no puede dar igualdad exacta ni siquiera entre dos ejecuciones del mismo
código. La comprobación se hace con **entradas congeladas** (`scratchpad/rend/verificar2.py`): el mismo DataFrame de
precios y el mismo benchmark para el `main.py` antiguo (`git show HEAD:main.py`) y el nuevo, con SEC, XBRL y pares
reales. Se comparan con igualdad exacta (floats bit a bit, DataFrames con `assert_frame_equal`) `zonas`, scores,
`confiabilidad`, `backtest_resumen`, respaldo 13F/Form 4, STOCK Act, `valoracion`, régimen, avisos, errores,
`entradas_valoracion`, `form4`, `r13f` y precios.

**Resultado** (5 tickers; secuencia: antiguo, nuevo con backtest calculado, antiguo otra vez, nuevo con backtest
reutilizado):

| Comparación | AAPL | NVDA | MELI | JPM | SPOT |
|---|---|---|---|---|---|
| antiguo frente a antiguo (2.ª vez) | solo `entradas_valoracion.fuentes` | igual | igual | igual | igual |
| antiguo frente a nuevo (paralelo) | solo `entradas_valoracion.fuentes` | igual | igual | igual | igual |
| antiguo frente a nuevo (paralelo + backtest reutilizado) | solo `entradas_valoracion.fuentes` | igual | igual | igual | igual |
| guardado en disco frente a memoria (`res` completo, df incluido) | idéntico | idéntico | idéntico | idéntico | idéntico |

En las filas «igual», la única diferencia es la misma que en AAPL. La diferencia en `entradas_valoracion` está en el
campo de texto `fuentes`, que añade «cache local en disco (entradas)» cuando las entradas salen de la caché SQLite de
24 h. Pasa también entre dos ejecuciones del código antiguo. Todas las cifras (zonas, scores, backtest, valoración,
régimen, 13F, Form 4 y STOCK Act) son bit a bit iguales.

Además, los tests sin red verifican que el JSON etiquetado y el npz devuelven el mismo objeto (floats bit a bit, NaN,
tuplas, fechas con zona horaria y DataFrames con su dtype) y que la UI pinta lo mismo con un resultado recargado de
disco: zonas filtradas, filas de la tabla, tarjetas y datos del gráfico (`tests/test_historial.py`).

### 5.2 Tiempos (completo, cachés calientes, red real; misma sesión)

| Ticker | Antes (2.ª ejecución, secuencial) | Después: paralelo, backtest calculado | Después: paralelo + backtest reutilizado | Reabrir desde disco (cargar) |
|---|---|---|---|---|
| AAPL | 31.5 s | 32.8 s | 24.3 s | 0.054 s |
| NVDA | 28.6 s | 22.3 s | 24.6 s | 0.074 s |
| MELI | 29.3 s | 22.1 s | 24.8 s | 0.046 s |
| JPM | 36.8 s | 29.2 s | 36.0 s | 0.041 s |
| SPOT | 29.1 s | 21.2 s | 17.8 s | 0.048 s |
| **media** | **31.0 s** | **25.5 s** (−18 %) | **25.5 s** (−18 %) | **0.05 s** |

Lectura: la red de la SEC marca la ruta crítica. Con las consultas en paralelo, el backtest (4 s de CPU) queda
solapado con ellas, así que reutilizarlo apenas se nota en un análisis completo con SEC. Sí se nota sin SEC, en
escaneos con backtest y en el CLI. La varianza entre ejecuciones (±5 s) es de la red. La gran ganancia es no
recalcular: reabrir un ticker ya calculado cuesta 0.05 s frente a 25-87 s.

Segunda sesión (entradas congeladas, máquina cargada por una compilación de Nuitka en paralelo; antes secuencial →
paralelo → paralelo + backtest reutilizado): AAPL 36.8 → 33.0 → 15.9 s; NVDA 39.8 → 56.8 → 23.3 s;
MELI 34.0 → 35.7 → 22.8 s; JPM 39.8 → 39.0 → 40.3 s; SPOT 27.9 → 26.8 → 21.7 s. Medias: 35.6 → 38.3 → 24.8 s.
Con la CPU saturada el paralelismo no gana (el GIL y la CPU compartida con el parseo XML de Form 4), mientras que
reutilizar el backtest sí (−30 %).

**App real (Playwright, red real, AAPL):** el análisis completo tardó 60.6 s y la ficha apareció a los 68.9 s. Tras
cerrar y volver a abrir el servidor, al elegir AAPL el resultado guardado se pintó en **0.58 s** y el historial con
su miniatura en 0.79 s, sin recalcular (sigue 1 entrada tras 6 s y «Recalcular» no está ocupado). Pulsar
«Recalcular» añadió la segunda entrada con su miniatura (66 s, con la CPU cargada).

Guardar en el historial (en un hilo, sin bloquear la UI): 0.5-0.8 s (ficha PNG con matplotlib Agg, JSON, npz) más
2-2.8 s si hay que calcular el valor justo InvestingPro con pares para la ficha (si la pestaña ya lo había
calculado, se reutiliza).

## 6. Diseño del almacenamiento (no calcular dos veces + historial)

Módulos: `src/reporting/cache_resultados.py` (serialización, frescura, política y backtest memoizado) y
`src/reporting/historial.py` (almacén, ficha PNG, resumen, purga y uso de disco). Todo va en
`userdata.directorio_datos()/historial/<TICKER>/`: `%APPDATA%\NivelesInstitucionales` en la app instalada y
`NIVELES_DATA_DIR` en los tests. Nunca se escribe junto al código.

Cada cálculo es una **entrada** con id `AAAAMMDD-HHMMSS-mmm-c|r` (completo o rápido):

| Archivo | Clase | Contenido | Tamaño medido |
|---|---|---|---|
| `<id>.resumen.json` | permanente | fecha y hora, precio, valor justo IP y propio, upside, etapa, zonas N1-N4, scores, backtest resumido, versión y parámetros | 1.5-1.7 KB |
| `<id>.png` | permanente | ficha (minigráfico de 2 años con zonas y valor justo, régimen y tabla de cifras, fecha destacada), 880×495 | 64-71 KB |
| `<id>.min.png` | permanente | miniatura de la misma figura (272×153) para la lista | 14-16 KB |
| `<id>.res.json.gz` | pesado | `res` completo sin precios (JSON etiquetado: DataFrames de Form 4 y 13F, fechas y tuplas exactos) + escenarios IP y propio + serie ligera | 24-33 KB |
| `<id>.ohlcv.npz` | pesado | precios OHLCV, dividendos y splits (`np.savez_compressed`, lectura con `allow_pickle=False`) | 44-87 KB |

**Tamaño por ticker:** completo (pesados) 68-118 KB frente a ficha (PNG + miniatura + JSON) 80-88 KB. Con la
política por defecto (5 completos por ticker), 100 tickers ocupan unos 60 MB de pesados más unos 85 KB de ficha por
cálculo.

* Sin dependencias nuevas: no se usa pyarrow (sí está instalado, pero no figura en `requirements`) ni pickle (un
  archivo manipulado no puede ejecutar código).
* **Escritura atómica**: archivo temporal en el mismo directorio, `fsync` y `os.replace`. El resumen se escribe el
  último: una entrada sin resumen es invisible y la purga elimina sus restos (`.tmp_*` y pesados huérfanos).
* **Tolerancia a corrupción**: un pesado ilegible (gzip, JSON o npz) se borra y se pasa a la entrada anterior o se
  recalcula; un resumen ilegible se ignora; la configuración corrupta vuelve a los valores por defecto.
* **Versión del código**: `version_codigo()` = versión de la app + SHA-1 del código de `main.py` y `src/`
  (empaquetado: solo la versión de la app). Si cambia, el resultado está desactualizado.

### Regla de frescura (configurable)

`evaluar_frescura` devuelve `(fresco, motivo)`. Un cálculo deja de estar vigente si: la versión es distinta; los
parámetros no son compatibles (periodo y años de backtest distintos, o se pide backtest, SEC o valor justo y el
guardado no lo tenía; un completo sirve para un rápido, pero no al revés); o se cumple la regla de tiempo:

* `cierre` (por defecto): hubo un cierre de mercado de EE. UU. (día hábil a las 16:30 de Nueva York) posterior al
  cálculo. Los festivos no se modelan: en un festivo se recalcula una vez de más, nunca de menos.
* `dia`: otro día natural. `horas`: más de `horas_max`. `manual`: nunca caduca por tiempo; solo con «Actualizar».

En la app: al abrir un ticker que no está en memoria se carga del disco al instante y se muestra
«Calculado el dd/mm/aaaa hh:mm · análisis completo | cálculo rápido», junto con el botón **Actualizar**, que rehace
el mismo tipo de cálculo. Si está desactualizado, el rótulo lo indica con el motivo y, con `auto_recalcular`, se
recalcula una sola vez por cálculo y página. El escaneo de la watchlist reutiliza los resultados vigentes y muestra
«N reutilizado(s) sin recalcular». El CLI lo hace con `--historial`.

### Purga

Tras cada guardado y desde «Liberar espacio» (`purgar_automatico`):

1. Se borran los **pesados** de más de `dias_pesados` días (30 por defecto) o fuera de los últimos
   `max_pesados_por_ticker` (5 por defecto).
2. Si el total (historial + `cache_local.sqlite` + benchmark) supera `limite_mb` (500 por defecto), se borran los
   pesados más antiguos de cualquier ticker hasta cumplirlo.
3. **Las fichas PNG y los resúmenes JSON nunca se borran automáticamente**, ni siquiera si el límite no se puede
   cumplir. Solo se borran con el botón «Borrar historial completo».

El botón **Liberar espacio** (panel lateral) muestra lo que ocupan los cálculos guardados, las fichas, la caché
SQLite, el benchmark y, de forma informativa, el STOCK Act y la caché HTTP de edgartools. Permite borrar los cálculos
guardados (conserva las fichas), vaciar la caché de datos o borrar todo el historial.

Configuración: `<directorio de datos>/config_almacenamiento.json` (`{"frescura": "cierre", "horas_max": 24,
"auto_recalcular": true, "dias_pesados": 30, "max_pesados_por_ticker": 5, "limite_mb": 500, "historial": true}`) o
las variables `NIVELES_FRESCURA`, `NIVELES_HORAS_MAX`, `NIVELES_AUTO_RECALCULAR`, `NIVELES_DIAS_PESADOS`,
`NIVELES_MAX_PESADOS`, `NIVELES_LIMITE_MB` y `NIVELES_HISTORIAL`.

**Nube** (variable `PORT`): nada en disco. `AlmacenMemoria` guarda solo los últimos 5 resúmenes de 30 tickers, sin PNG
ni pesados. El backtest memoizado tampoco se usa, porque `cache_local` está deshabilitado en la nube.

**Datos de terceros:** el resumen y la ficha solo llevan cifras agregadas (sin nombres de insiders ni de
congresistas). El detalle de Form 4 vive únicamente en el archivo pesado, que se purga a los 30 días.

## 7. Limitaciones

* Mediciones de una sola máquina y una sola red, con el mercado cerrado. La varianza de la SEC es de ±5-15 s.
* El RSS se mide con la API de Windows (sin psutil); no se usó `tracemalloc` en las mediciones cronometradas porque
  multiplica los tiempos.
* El contador de red de edgartools cuenta las peticiones de transporte; las respuestas que sirve su caché HTTP no
  cuentan como red.
* La regla `cierre` no conoce festivos ni medias sesiones, ni mercados fuera de EE. UU.
* La ficha que genera el CLI (`--historial`) no incluye el valor justo InvestingPro (lo calcula la app); aparece como
  n/d.
* Una entrada «rápida» que se fusiona con un completo previo (el botón «Calcular valor justo» con un análisis completo
  en memoria) no crea una entrada nueva en el historial: solo actualiza las entradas de valoración en memoria.
* En la prueba con Playwright, el botón «Agregar a mi watchlist» pulsado justo después del análisis no dejó AAPL en
  `mi_watchlist.csv` (el CSV quedó solo con la cabecera). No se investigó porque no es parte de este cambio. La
  reapertura se midió eligiendo AAPL en el selector.
* Con la CPU saturada (otra compilación en paralelo), la paralelización de la SEC no aporta; su ganancia depende de
  que la red sea el cuello de botella.
