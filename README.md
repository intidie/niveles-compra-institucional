# Niveles de Compra Institucional

[![Descargar para Windows](https://img.shields.io/badge/Descargar_para-Windows-0078D6?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/intidie/niveles-compra-institucional/releases/latest/download/NivelesInstitucionales-Setup.exe)

Screener cuantitativo de niveles de compra de largo plazo anclados a estructuras acumuladas (perfil de volumen, VWAP
anclado, order blocks, swing lows, valoración histórica/DCF) y auditados con backtesting de órdenes límite y datos
institucionales de la SEC (13F, Form 4).

## Instalar en Windows

1. Pulsa **Descargar para Windows** (arriba): baja directamente `NivelesInstitucionales-Setup.exe`, el instalador de la
   última versión publicada (en [Releases](https://github.com/intidie/niveles-compra-institucional/releases/latest)
   está también con la versión en el nombre, junto a un zip portable).
2. Ejecuta el instalador. **No pide permisos de administrador**: se instala solo para tu usuario en
   `%LOCALAPPDATA%\Programs\Niveles Institucionales` (puedes elegir otra carpeta), crea el acceso en el menú Inicio y,
   si dejas marcada la casilla, en el Escritorio. Al terminar puede abrir la aplicación en su propia ventana.
3. Requisitos: Windows 10 u 11 de 64 bits. La ventana usa **Microsoft Edge WebView2 Runtime**, que viene con Windows 11
   y con los Windows 10 actualizados; si falta, el instalador avisa y ofrece abrir la
   [página oficial de Microsoft](https://developer.microsoft.com/microsoft-edge/webview2/) para descargarlo.

Aviso honesto: el instalador **no está firmado digitalmente**, así que Windows SmartScreen puede mostrar "Windows
protegió su PC". Pulsa **Más información** y luego **Ejecutar de todas formas** si confías en el origen (este
repositorio). El antivirus también puede tardar unos segundos en analizarlo la primera vez.

**Tus datos.** La watchlist personal se guarda en `%APPDATA%\NivelesInstitucionales` y las cachés en
`%LOCALAPPDATA%\NivelesInstitucionales`, fuera de la carpeta del programa: sobreviven a las actualizaciones y a la
desinstalación.

**Actualizar.** Descarga el instalador nuevo y ejecútalo encima: reemplaza la versión anterior en la misma carpeta y
conserva tus datos. Si la aplicación está abierta, el instalador pide cerrarla (o la cierra él) antes de copiar.

**Desinstalar.** Desde *Configuración → Aplicaciones → Aplicaciones instaladas → Niveles Institucionales →
Desinstalar*. Por defecto **no** borra tus datos; marca la casilla "Eliminar también mis datos" si quieres quitarlos
también.

> No es asesoría financiera. El ranking organiza candidatos; no predice retornos (ver la pestaña **Modelo**).

**Método InvestingPro (por defecto) o motor propio.** La tarjeta Valor Justo tiene un selector «Método». Por defecto
reproduce el Fair Value de **InvestingPro** a partir de la metodología pública de Finbox: media SIMPLE de sus modelos
(múltiplos con el múltiplo medio de propio, pares y sector; DCF a 5 y 10 años con salida por EBITDA, ingresos o
crecimiento; DDM; P/FFO en REITs; EPV desmarcado), excluyendo los que valen más de 2× o menos de 0,4× el precio (se pueden
volver a marcar en el desplegable, que imita el de InvestingPro). Finbox no publica sus pares, su prima de riesgo ni su g,
así que las cifras no coincidirán exactamente. «Motor propio» usa los pesos por familia, los perfiles y los escenarios
descritos arriba; la elección se recuerda por ticker. En Análisis, la **línea azul escalonada** muestra el valor justo
histórico del método elegido (reconstrucción ilustrativa; pares, consenso y WACC no son point-in-time) con un punto en
el valor de hoy (interruptor «Valor justo histórico»).

**Régimen de Weinstein (contexto, no una señal).** La pestaña Análisis muestra la etapa de la acción (1 base, 2 avance,
3 techo, 4 declive, por la media de 30 semanas y su pendiente) y la fuerza relativa de Mansfield frente al S&P 500, con un
chip de color; el gráfico dibuja la media de 30 semanas y un fondo tenue por etapa (se oculta en el menú **Capas**). El
bloque **Modelo confluente** junta tres pilares descriptivos (régimen, zona más cercana bajo el precio y valoración) y,
siempre visible, la nota de la validación pre-registrada: fuera de muestra (2022-2026) el filtro de régimen **no mejoró**
los resultados de forma significativa y la orden límite en la zona rindió menos que comprar al cierre por intención de
operar (cifras leídas de `src/validation/resultados_regimen.json`; detalle en la pestaña Modelo y en
docs/METODOLOGIA.md §9). La Watchlist añade las columnas Etapa y RS Mansfield sin cambiar el orden del ranking.

## Uso local

Escribe un símbolo (por ejemplo `NVDA`) en el buscador de arriba y pulsa Enter: si no tiene un cálculo guardado se analiza
solo. Los niveles aparecen en unos segundos y después se completan el valor justo, la SEC y el backtest. Arriba quedan las
cuatro respuestas (próximo nivel de compra, valor justo, tendencia y solidez de la señal), a la izquierda **Tu lista** y a la
derecha del gráfico el **Plan de compra**. El resto está plegado en «Todos los niveles y métricas».

- **Analizar** repite el cálculo completo; la estrella guarda la acción en tu lista.
- El botón **Capas** del gráfico muestra u oculta valor justo, régimen, niveles superados y demás; al lado se elige el rango.
- El **engranaje** guarda lo que se cambia poco: capital por acción, backtest, SEC y «Liberar espacio».
- Atajos: `/` busca, `a` analiza y `1`-`5` cambian de pestaña.
- **Watchlist** escanea toda tu lista y la ordena por puntaje; **Modelo** explica la metodología.

La pestaña **Valor Justo** calcula una batería de modelos de valoración (DCF a 5 y 10 años sobre FCF, EBITDA e ingresos,
con perpetuidad o múltiplo de salida; P/E, EV/EBITDA, EV/Ingresos, EV/OCF, EV/FCF, P/B, P/FCF, P/S, P/FFO; DDM; EPV; Graham;
Lynch; retorno en exceso para bancos). Un **perfil sectorial** (chip «Metodología») decide qué modelos arrancan activos
(p. ej. sin Graham ni P/B en tecnología, retorno en exceso en bancos, P/FFO en REITs); puedes cambiarlos y «Restaurar
perfil» vuelve a ellos; los modelos que se alejan más de ±80 % de la mediana se descartan. Usa los estados financieros
de SEC EDGAR, en **dos escenarios: Medio y Pesimista** (no hay optimista). El consolidado pondera cada familia (DCF, Múltiplos, Valor /
Dividendos) según cuántos modelos aporta, con rendimientos decrecientes (raíz del número de modelos, tope 9, mínimo
10 %); la tarjeta muestra los pesos reales del ticker. El P/E mezcla el EPS forward solo cuando el EPS contable está muy
deprimido (p. ej. por la amortización de una adquisición), y en ADRs las cifras se convierten al tipo de cambio vigente
y por el ratio ADR (sin cambio histórico). Se presenta como una tarjeta «Fair Value»: 4 cifras (valor justo
promedio con su precio de margen de seguridad, Upside en verde/rojo con la etiqueta Infravalorada/Sobrevalorada,
incertidumbre Baja/Media/Alta con su CV y el rango del piso Pesimista al máximo de los modelos), tres pistas de rango
con la **misma escala** (52 semanas con el precio, objetivos de analistas si hay cobertura y el rango de los modelos con
el valor justo Medio; una línea tenue marca el precio), una gráfica compacta e **ilustrativa** de precio frente a valor
justo (interpolada entre reportes, sombreado verde/rojo) y, en acordeones, las barras por modelo, la activación de
modelos («N modelos activos» abre el detalle) y los sliders de WACC, g y margen de seguridad (se recalculan al instante,
sin consultar nada). El interruptor **Mostrar Valor Justo** (activado por defecto) dibuja en Análisis solo la línea del Escenario
Medio. Si el ticker aún no tiene datos, el botón **Calcular valor justo de <TICKER>** de esa pestaña lo obtiene en segundos
(sin backtest ni consultas Form 4 / 13F); **Analizar** hace el análisis completo.

Lectura honesta: ambos escenarios son **supuestos fijados de antemano, no predicciones**. Con el tope de crecimiento
de 42 % durante 3 años, márgenes de hasta 55 % y g de 3,5 %, el Medio puede dar valores muy por encima del precio en
negocios de hipercrecimiento (NVDA: Medio ~220 USD frente a ~149 USD de precio). El Pesimista es un estrés duro
(WACC mínimo 12,5 %), no un «peor caso realista» (en KO queda ~61 % bajo el precio). La reconstrucción histórica es
causal salvo el punto final (ancla); Rf, ERP, beta, sector y sliders no son point-in-time y la proyección a 12 meses es
ilustrativa. Detalle y cifras en la pestaña **Modelo** (sección 10). Es una implementación propia «estilo InvestingPro»
(su metodología es propietaria y no se replica): no es un precio objetivo y es independiente de los niveles técnicos.

### Local vs presentación en Render

| | Local (`python app_ui.py` o la app instalada) | Presentación en Render (variable `PORT`) |
|---|---|---|
| Historial | 10 años (`periodo=10y`), serie de valor justo de 10 años | 3 años (`periodo=3y`), serie de 3 años |
| Caché | SQLite en disco (entradas, `info`, ^TNX, serie) | Sin caché en disco; `gc.collect()` tras cada consulta |
| Watchlist | Escaneo completo, secuencial | Un escaneo a la vez y máximo 5 tickers por escaneo |
| Ventana | Nativa (pywebview) o navegador | Navegador |

La nube es un visor ligero para presentar (512 MB); el uso serio es local. Los gráficos de Valor Justo usan Apache ECharts
(incluido en NiceGUI) y el de Análisis TradingView Lightweight Charts: ambos se sirven sin CDN, funcionan sin conexión.

### Acceso directo para desarrollo (opcional)

Solo para quien ejecuta desde el código; los usuarios deben usar el instalador. `crear_acceso_directo.ps1` crea
`Niveles Institucionales.lnk` en el Escritorio, que lanza `.venv\Scripts\pythonw.exe app_ui.py` sin consola (requiere
el entorno virtual de la sección siguiente):

```powershell
powershell -ExecutionPolicy Bypass -File .\crear_acceso_directo.ps1
```

Si después instalas la aplicación, el instalador crea accesos con el mismo nombre que apuntan al ejecutable instalado.

## Ejecución desde código

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

python app_ui.py                  # interfaz (ventana nativa si hay pywebview; si no, navegador)
python main.py --ticker NVDA --capital 1000
python main.py --watchlist watchlist.csv --top 10
```

Variables útiles: `APP_UI_PORT` (puerto local, 8080 por defecto), `APP_UI_NATIVE=0` (forzar navegador),
`APP_UI_SHOW=0` (no abrir el navegador), `NIVELES_DATA_DIR` (carpeta de datos de usuario) y `EDGAR_IDENTITY` (también se acepta `SEC_EDGAR_IDENTITY`)
(identidad que la SEC exige en el User-Agent, formato `"Nombre Apellido correo@dominio.com"`; si no la defines se usa un
valor genérico de ejemplo).

`watchlist.csv` del repositorio es solo una lista de ejemplo (de solo lectura): la UI usa tu lista personalizada y puede
importar esa de ejemplo con "Cargar lista de ejemplo".

## Despliegue en Render (nube)

1. Crea un **Web Service** desde este repositorio.
2. **Build Command**: `pip install -r requirements.txt`
3. **Start Command**: `python app_ui.py`
4. Variable de entorno `EDGAR_IDENTITY` (también se acepta `SEC_EDGAR_IDENTITY`) con tu identidad para la SEC (nombre y correo de contacto; no la subas al
   repositorio). Es la variable que el código lee hoy en `src/data/sec_edgar.py`.
5. **Health Check Path**: `/health` (responde `{"status": "ok"}`). Puedes añadir un monitor de UptimeRobot a esa URL cada
   5 minutos para evitar que el servicio se duerma.

Render define `PORT` automáticamente: con ella la app escucha en `0.0.0.0`, no abre ventana nativa, analiza de forma
secuencial en un solo hilo, conserva solo 3 tickers en memoria y viene con el backtest del escaneo desactivado.

Advertencias honestas:
- El plan gratuito tiene **512 MB de RAM**: escaneos grandes o con backtest pueden agotar la memoria. Escanea pocos
  tickers a la vez.
- El servicio gratuito **se duerme tras un rato de inactividad** (la primera visita tarda en despertar).
- El disco es **efímero**: la watchlist personalizada **no persiste** en la nube (se pierde al reiniciar o redesplegar).

## Tests

```bash
python -m pytest -q -W default
```

Los tests no usan red ni abren servidor y aíslan el directorio de datos de usuario en una carpeta temporal.

## Arquitectura de la versión de escritorio

- **Interfaz**: NiceGUI en modo nativo; la ventana la abre **pywebview**, que en Windows usa WebView2 (Edge). Con la
  variable `PORT` la misma app funciona como servidor web sin ventana (Render y pruebas de humo con `GET /health`).
- **Compilación**: **PyInstaller** (`build.spec`, modo carpeta) genera
  `dist/NivelesInstitucionales/NivelesInstitucionales.exe`, sin consola. La entrada es `lanzador.py`, un script mínimo
  para que los procesos hijos (ventana nativa, cálculos) no recarguen toda la app.
- **Instalador**: **Inno Setup** (`installer/NivelesInstitucionales.iss`) empaqueta esa carpeta en
  `NivelesInstitucionales-Setup-<versión>.exe`: instalación por usuario sin administrador, desinstalador registrado en
  "Aplicaciones instaladas", asistente en español e inglés y comprobación de WebView2.
- **Versión única**: `src/__version__.py`; la leen la compilación, el instalador y la UI.

## Crear el instalador de Windows

```bash
pip install -r requirements-build.txt
python -m PyInstaller build.spec --noconfirm                     # dist/NivelesInstitucionales/ (unos minutos)
iscc /DMyAppVersion=X.Y.Z installer\NivelesInstitucionales.iss   # dist/installer/NivelesInstitucionales-Setup-X.Y.Z.exe
```

`iscc` es el compilador de línea de comandos de [Inno Setup 6](https://jrsoftware.org/isinfo.php). Sin
`/DMyAppVersion` el script lee la versión de `src/__version__.py`.

Publicar un release: actualiza `src/__version__.py`, crea el tag `vX.Y.Z` con esa misma versión y súbelo. El workflow
`.github/workflows/release-windows.yml` verifica que el tag coincide con la versión (si no, falla), ejecuta los tests,
compila con PyInstaller, ejecuta el autodiagnóstico del `.exe`, lo prueba (`/health`), compila el instalador, lo prueba
(instalación silenciosa, `/health` del exe instalado y desinstalación silenciosa) y adjunta al release:

- `NivelesInstitucionales-Setup-X.Y.Z.exe` (con versión, para el historial);
- `NivelesInstitucionales-Setup.exe` (la misma copia con nombre fijo: es la que descarga el botón de arriba mediante
  `releases/latest/download/NivelesInstitucionales-Setup.exe`, una URL estable que GitHub redirige al release marcado
  como *latest*; por eso cada release debe llevar un archivo con exactamente ese nombre);
- `NivelesInstitucionales-X.Y.Z-portable.zip` (la carpeta compilada, sin instalar).

También puede lanzarse a mano (`workflow_dispatch`); entonces los archivos quedan como artefactos del workflow.
