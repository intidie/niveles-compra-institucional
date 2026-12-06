"""Flujo de operaciones del Congreso (STOCK Act) vía kadoa-org/congress-trading-monitor.

Almacenamiento (desde la versión 2.0.x): el ZIP del repositorio se descarga como mucho una vez cada 24 h y se lee
DIRECTAMENTE con ``zipfile`` (ya no se descomprimen ~150 MB de JSON a disco). Al descargarlo se recorre una vez y se
construye un índice pequeño por ticker en ``REPO_DIR_DEFAULT/indice-*`` (``SHARDS`` archivos ``.json.gz`` con las
operaciones ya normalizadas de cada ticker + contadores globales en ``actual.json``). Cada consulta lee ``actual.json``
y UN shard. El índice reproduce exactamente la lectura antigua de la carpeta descomprimida: mismos archivos (se omiten
los nombres reservados de Windows como ``CON.json`` y los que contienen meta/manifest/schema), mismo orden (el de
``glob`` sobre NTFS: preorden de carpetas, nombres comparados en mayúsculas) y mismo parseo por registro.

* Escritura atómica: el índice nuevo se escribe en una carpeta nueva y ``actual.json`` (temporal + ``os.replace``) la
  activa; después se borran las carpetas viejas.
* Un índice corrupto (``actual.json`` o shard ilegible) se borra y se reconstruye (nueva descarga) una vez.
* La carpeta descomprimida de versiones anteriores (``public/`` y ``.sync``) se borra al sincronizar.
* Si en ``repo_dir`` hay una carpeta ``public/data`` y no hay índice (tests, copias manuales), se lee como antes.
"""
import glob
import gzip
import io
import json
import logging
import os
import shutil
import tempfile
import threading
import time
import urllib.request
import zipfile
import zlib

from src.reporting import userdata

REPO_URL = "https://github.com/kadoa-org/congress-trading-monitor"
ZIP_URL = REPO_URL + "/archive/refs/heads/main.zip"
# Codigo fuente: src/data/_cache/...; empaquetado: userdata.directorio_cache() (la carpeta del programa es de solo lectura).
REPO_DIR_DEFAULT = userdata.dir_cache_modulo(__file__, "congress-trading-monitor")
ESQUEMA_INDICE = 1
SHARDS = 64
ARCHIVO_ACTUAL = "actual.json"
_PREFIJO_INDICE = "indice-"

logger = logging.getLogger(__name__)
_lock_sync = threading.RLock()


def _no_disponible(motivo):
    """Resultado cuando NO se pudo consultar el flujo del Congreso (fallo o datos ilegibles).

    ``pts=None`` y ``disponible=False``: el consumidor debe excluir el componente (no es 0 ni un valor neutro).
    """
    return {"pts": None, "disponible": False, "motivo": motivo, "compras": 0, "ventas": 0,
            "resumen": f"Flujo Congreso (STOCK Act): No disponible ({motivo})", "ultimas_tx": []}


def _resumir_error(exc, maxlen=100):
    msg = " ".join(str(exc).split())
    return (f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__)[:maxlen]


# Nombres de dispositivo reservados en Windows (p. ej. ticker/CON.json no se puede crear).
_RESERVADOS_WIN = ["CON", "PRN", "AUX", "NUL"] + [f"COM{i}" for i in range(1, 10)] + [f"LPT{i}" for i in range(1, 10)]
_CLAVES_LISTA = ("trades", "transactions", "filings", "data", "items", "records")
_EXCLUIDOS_NOMBRE = ("meta", "manifest", "schema")


# --------------------------------------------------------------------------------------------------------------------
# Parseo de un JSON (compartido por el índice y por la lectura de carpeta)
# --------------------------------------------------------------------------------------------------------------------
def _ticker_de(reg) -> str:
    return str(reg.get("ticker") or reg.get("symbol") or reg.get("asset_ticker") or reg.get("stock") or "").strip().upper()


def _operacion(reg):
    """Operación normalizada (lista, ver ``_OP_CAMPOS``) o None si el tipo no es compra ni venta."""
    tipo = str(reg.get("type") or reg.get("tx_type") or reg.get("transaction")
               or reg.get("transaction_type") or reg.get("action") or "").lower()
    if any(w in tipo for w in ("purchase", "buy", "compra")):
        lado = "COMPRA"
    elif any(w in tipo for w in ("sale", "sell", "venta")):
        lado = "VENTA"
    else:
        return None
    return [str(reg.get("transaction_date") or reg.get("tx_date") or reg.get("date")
                or reg.get("disclosure_date") or "S/F")[:10],
            str(reg.get("filer_name") or reg.get("filer") or reg.get("politician")
                or reg.get("representative") or reg.get("name") or "Funcionario"),
            str(reg.get("chamber") or reg.get("source") or reg.get("branch") or ""),
            lado,
            str(reg.get("amount_range_label") or reg.get("amount") or reg.get("range") or reg.get("notional") or ""),
            str(reg.get("id") or ""),
            str(reg.get("filer_id") or ""),
            str(reg.get("owner") or "")]


_OP_CAMPOS = ("fecha", "politico", "camara", "lado", "monto", "_id", "_filer_id", "_owner")


def _registros_base(contenido):
    """(registros independientes del ticker, dict_por_ticker): lista raíz o la primera clave de lista conocida; si no
    hay ninguna (o está vacía) y el JSON es un dict, sus claves pueden ser tickers (``contenido[TICKER]``)."""
    if isinstance(contenido, list):
        return contenido, None
    if isinstance(contenido, dict):
        for clave in _CLAVES_LISTA:
            if isinstance(contenido.get(clave), list):
                if contenido[clave]:
                    return contenido[clave], None
                break
        return [], contenido
    return [], None


def _excluido_por_nombre(nombre_archivo: str) -> bool:
    nombre = nombre_archivo.lower()
    return any(s in nombre for s in _EXCLUIDOS_NOMBRE)


# --------------------------------------------------------------------------------------------------------------------
# Índice por ticker construido desde el ZIP
# --------------------------------------------------------------------------------------------------------------------
def _clave_ntfs(nombre: str) -> str:
    """Orden de enumeración de NTFS (el de ``os.scandir``/``glob`` en Windows): nombres comparados en mayúsculas."""
    return nombre.upper()


def _rutas_json_en_orden(nombres_zip):
    """Entradas ``public/data/**/*.json`` del ZIP (sin la carpeta raíz del archivo) en el MISMO orden en que la versión
    anterior las leía con ``glob`` desde la carpeta descomprimida en Windows: primero los JSON de ``public/data``,
    luego cada subcarpeta en preorden (hermanas en orden NTFS). Omite lo que la extracción omitía (reservados de
    Windows) y lo que ``glob`` no ve (nombres ocultos que empiezan con punto). Devuelve ``[(entrada_zip, rel)]``."""
    arbol = {}                                    # carpeta relativa (tupla) -> {"archivos": {}, "dirs": set()}

    def nodo(partes):
        return arbol.setdefault(partes, {"archivos": {}, "dirs": set()})

    for nombre in nombres_zip:
        partes = nombre.split("/", 1)
        if len(partes) < 2 or not partes[1].startswith("public/data/") or nombre.endswith("/"):
            continue
        rel = partes[1]
        base = os.path.basename(rel)
        if os.path.splitext(base)[0].upper() in _RESERVADOS_WIN:
            continue
        sub = tuple(rel[len("public/data/"):].split("/"))
        if any(p.startswith(".") for p in sub):
            continue
        carpeta = sub[:-1]
        for i in range(len(carpeta)):
            nodo(carpeta[:i]).get("dirs").add(carpeta[i])
        nodo(carpeta)["archivos"][sub[-1]] = nombre
    salida = []

    def visitar(carpeta):
        n = arbol.get(carpeta)
        if n is None:
            return
        for archivo in sorted(n["archivos"], key=_clave_ntfs):
            if archivo.lower().endswith(".json"):
                salida.append((n["archivos"][archivo], "/".join(carpeta + (archivo,))))
        for d in sorted(n["dirs"], key=_clave_ntfs):
            visitar(carpeta + (d,))

    visitar(())
    return salida


def _shard(ticker: str) -> int:
    return zlib.crc32(ticker.encode("utf-8")) % SHARDS


def construir_indice(contenido_zip: bytes) -> tuple[dict, dict]:
    """Recorre el ZIP en memoria y devuelve ``(meta, por_ticker)``.

    ``meta``: ``archivos_ok``, ``ilegibles`` y ``vistos_base`` (registros con ticker reconocible en las listas que no
    dependen del ticker consultado). ``por_ticker[T]``: ``{"ops": [operaciones en orden de lectura], "extra": n}``, donde
    ``extra`` son los registros con ticker vistos SOLO al consultar ``T`` (JSON dict cuya clave ``T`` es una lista)."""
    archivos_ok, ilegibles, vistos_base = 0, 0, 0
    por_ticker = {}

    def entrada(t):
        e = por_ticker.get(t)
        if e is None:
            e = por_ticker[t] = {"ops": [], "extra": 0}
        return e

    with zipfile.ZipFile(io.BytesIO(contenido_zip)) as z:
        for nombre_zip, rel in _rutas_json_en_orden(z.namelist()):
            if _excluido_por_nombre(os.path.basename(rel)):
                continue
            try:
                # Igual que open(ruta, encoding="utf-8") + json.load (texto con saltos de línea universales).
                with io.TextIOWrapper(io.BytesIO(z.read(nombre_zip)), encoding="utf-8") as f:
                    contenido = json.load(f)
            except Exception as e:  # noqa: BLE001
                ilegibles += 1
                logger.warning("STOCK Act: JSON ilegible %s (%s)", os.path.basename(rel), _resumir_error(e))
                continue
            archivos_ok += 1
            registros, por_clave = _registros_base(contenido)
            for reg in registros:
                if not isinstance(reg, dict):
                    continue
                tk = _ticker_de(reg)
                if not tk:
                    continue
                vistos_base += 1
                op = _operacion(reg)
                if op is not None:
                    entrada(tk)["ops"].append(op)
            if por_clave is not None:
                for clave, lista in por_clave.items():
                    # Solo se consulta con tickers en mayúsculas y sin espacios: otras claves nunca coinciden.
                    if not isinstance(lista, list) or not isinstance(clave, str) or not clave \
                            or clave != clave.strip().upper():
                        continue
                    for reg in lista:
                        if not isinstance(reg, dict):
                            continue
                        tk = _ticker_de(reg)
                        if not tk:
                            continue
                        entrada(clave)["extra"] += 1
                        if tk == clave:
                            op = _operacion(reg)
                            if op is not None:
                                entrada(clave)["ops"].append(op)
    meta = {"archivos_ok": archivos_ok, "ilegibles": ilegibles, "vistos_base": vistos_base}
    return meta, por_ticker


def _escribir_atomico(ruta: str, datos: bytes) -> None:
    d = os.path.dirname(ruta)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".part", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(datos)
        os.replace(tmp, ruta)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _guardar_indice(repo_dir: str, meta: dict, por_ticker: dict) -> None:
    """Escribe los shards en una carpeta nueva y la activa con ``actual.json`` (atómico); borra las anteriores."""
    os.makedirs(repo_dir, exist_ok=True)
    carpeta = _PREFIJO_INDICE + time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}-{threading.get_ident() % 10000}"
    ruta = os.path.join(repo_dir, carpeta)
    shutil.rmtree(ruta, ignore_errors=True)
    os.makedirs(ruta)
    shards = [{} for _ in range(SHARDS)]
    for t, e in por_ticker.items():
        shards[_shard(t)][t] = e
    for i, contenido in enumerate(shards):
        datos = gzip.compress(json.dumps(contenido, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                              compresslevel=6, mtime=0)
        _escribir_atomico(os.path.join(ruta, f"s{i:02d}.json.gz"), datos)
    actual = {"esquema": ESQUEMA_INDICE, "carpeta": carpeta, "creado": time.time(), "shards": SHARDS, **meta}
    _escribir_atomico(os.path.join(repo_dir, ARCHIVO_ACTUAL), json.dumps(actual).encode("utf-8"))
    _limpiar_viejos(repo_dir, conservar=carpeta)


def _limpiar_viejos(repo_dir: str, conservar: str | None) -> None:
    """Borra índices no activos y la carpeta descomprimida de versiones anteriores (``public/``, ``.sync``, ``.tmp``)."""
    try:
        nombres = os.listdir(repo_dir)
    except OSError:
        nombres = []
    for n in nombres:
        if n.startswith(_PREFIJO_INDICE) and n != conservar:
            shutil.rmtree(os.path.join(repo_dir, n), ignore_errors=True)
    borrar_descomprimido(repo_dir)


def borrar_descomprimido(repo_dir: str = REPO_DIR_DEFAULT) -> bool:
    """Borra la copia descomprimida de versiones anteriores (``repo_dir/public``, ``.sync`` y ``repo_dir.tmp``).
    Devuelve True si había algo que borrar."""
    habia = False
    for ruta in (os.path.join(repo_dir, "public"), repo_dir.rstrip("/\\") + ".tmp"):
        if os.path.isdir(ruta):
            habia = True
            shutil.rmtree(ruta, ignore_errors=True)
    marca = os.path.join(repo_dir, ".sync")
    if os.path.exists(marca):
        habia = True
        try:
            os.remove(marca)
        except OSError:
            pass
    return habia


def _leer_actual(repo_dir: str):
    """``actual.json`` válido (con su carpeta presente) o None. Si está corrupto lo borra."""
    ruta = os.path.join(repo_dir, ARCHIVO_ACTUAL)
    if not os.path.exists(ruta):
        return None
    try:
        with open(ruta, encoding="utf-8") as f:
            a = json.load(f)
        ok = (isinstance(a, dict) and a.get("esquema") == ESQUEMA_INDICE and a.get("shards") == SHARDS
              and isinstance(a.get("carpeta"), str) and a["carpeta"].startswith(_PREFIJO_INDICE)
              and all(isinstance(a.get(k), int) for k in ("archivos_ok", "ilegibles", "vistos_base"))
              and isinstance(a.get("creado"), (int, float))
              and os.path.isdir(os.path.join(repo_dir, a["carpeta"])))
        if ok:
            return a
    except Exception:  # noqa: BLE001
        pass
    borrar_indice(repo_dir)
    return None


def borrar_indice(repo_dir: str = REPO_DIR_DEFAULT) -> None:
    """Borra el índice (``actual.json`` y carpetas ``indice-*``): la próxima consulta descarga y lo reconstruye."""
    try:
        os.remove(os.path.join(repo_dir, ARCHIVO_ACTUAL))
    except OSError:
        pass
    _limpiar_viejos(repo_dir, conservar=None)


def _leer_shard(repo_dir: str, actual: dict, ticker: str) -> dict:
    """Entrada del ticker en su shard (``{"ops": [], "extra": 0}`` si no aparece). Lanza si el shard es ilegible."""
    ruta = os.path.join(repo_dir, actual["carpeta"], f"s{_shard(ticker):02d}.json.gz")
    with open(ruta, "rb") as f:
        contenido = json.loads(gzip.decompress(f.read()).decode("utf-8"))
    if not isinstance(contenido, dict):
        raise ValueError("shard con formato inesperado")
    e = contenido.get(ticker) or {"ops": [], "extra": 0}
    if not isinstance(e.get("ops"), list) or not isinstance(e.get("extra"), int):
        raise ValueError("entrada del shard con formato inesperado")
    return e


def _descargar_zip() -> bytes:
    req = urllib.request.Request(ZIP_URL, headers={"User-Agent": "niveles-screener"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def sincronizar_repo(repo_dir=REPO_DIR_DEFAULT, max_edad_horas=24, forzar=False):
    """Descarga el ZIP del repo si el índice no existe, está corrupto o tiene más de ``max_edad_horas``, y reconstruye el
    índice por ticker leyendo el ZIP en memoria (sin descomprimir a disco). Borra la carpeta descomprimida de versiones
    anteriores si la encuentra. Lanza si la descarga o el ZIP fallan (el consumidor lo trata como no disponible)."""
    with _lock_sync:
        actual = None if forzar else _leer_actual(repo_dir)
        if actual is not None and (time.time() - actual["creado"]) < max_edad_horas * 3600:
            if os.path.isdir(os.path.join(repo_dir, "public")) or os.path.exists(os.path.join(repo_dir, ".sync")):
                borrar_descomprimido(repo_dir)
            return
        contenido = _descargar_zip()
        meta, por_ticker = construir_indice(contenido)
        del contenido
        _guardar_indice(repo_dir, meta, por_ticker)


def consultar_flujo_congreso_stock_act(ticker_symbol, repo_dir=REPO_DIR_DEFAULT):
    """
    Flujo de compras/ventas de miembros del Congreso (STOCK Act) para `ticker_symbol`.

    Devuelve SIEMPRE un dict con las claves: ``pts`` (0-15 o None), ``disponible`` (bool), ``motivo``
    (str si ``disponible=False``, None si True), ``compras``, ``ventas``, ``resumen`` (str) y
    ``ultimas_tx`` (lista de hasta 4 dicts). Nunca lanza.

    * Con datos y operaciones: ``disponible=True``, ``pts = 15 * fraccion de compras`` entre las 15 ultimas
      (siempre en [0, 15]). ``politico`` sale de ``filer_name`` y ``monto`` de ``amount_range_label``. El
      de-duplicado solo colapsa la misma operacion (mismo ``id``) presente en varios JSON; antes se fusionaban
      operaciones distintas del mismo dia (AAPL: 345 compras/336 ventas -> 392/422 reales), por lo que ``compras``,
      ``ventas`` y la fraccion de las 15 ultimas pueden cambiar respecto a versiones previas.
    * Consultado correctamente y SIN operaciones del ticker: ``disponible=True``, ``pts=0.0`` (cero real).
    * No se pudo consultar (fallo de descarga, carpeta ausente, JSON ilegibles o esquema irreconocible):
      ``disponible=False``, ``pts=None`` y ``motivo``. No es 0 ni un valor neutro: el consumidor debe
      excluir el componente (no contarlo como cobertura).
    """
    ticker_obj = str(ticker_symbol or "").strip().upper()
    if not ticker_obj:
        return _no_disponible("ticker vacio")
    try:
        sincronizar_repo(repo_dir)
    except Exception as e:  # noqa: BLE001
        logger.warning("STOCK Act: no se pudo sincronizar el repositorio (%s)", _resumir_error(e))
        return _no_disponible(f"no se pudo sincronizar el repositorio ({_resumir_error(e)})")

    try:
        actual = _leer_actual(repo_dir)
        if actual is not None:
            try:
                entrada = _leer_shard(repo_dir, actual, ticker_obj)
            except Exception as e:  # noqa: BLE001  (shard corrupto: se borra el índice y se reconstruye una vez)
                logger.warning("STOCK Act: índice ilegible (%s); se reconstruye", _resumir_error(e))
                borrar_indice(repo_dir)
                try:
                    sincronizar_repo(repo_dir, forzar=True)
                except Exception as e2:  # noqa: BLE001
                    return _no_disponible(f"no se pudo sincronizar el repositorio ({_resumir_error(e2)})")
                actual = _leer_actual(repo_dir)
                if actual is None:
                    return _no_disponible("indice del STOCK Act no disponible")
                entrada = _leer_shard(repo_dir, actual, ticker_obj)
            operaciones = [dict(zip(_OP_CAMPOS, op)) for op in entrada["ops"]]
            return _resultado(operaciones, actual["archivos_ok"], actual["ilegibles"],
                              actual["vistos_base"] + entrada["extra"])

        data_dir = os.path.join(repo_dir, "public", "data")
        if not os.path.exists(data_dir):
            return _no_disponible("indice del STOCK Act y carpeta public/data no encontrados")
        return _evaluar_flujo(ticker_obj, data_dir)
    except Exception as e:  # noqa: BLE001
        logger.warning("STOCK Act: error inesperado procesando %s (%s)", ticker_obj, _resumir_error(e))
        return _no_disponible(f"error procesando datos ({_resumir_error(e)})")


def _evaluar_flujo(ticker_obj, data_dir):
    """Lee los JSON de una carpeta ``public/data`` descomprimida (lectura anterior; la usan los tests y copias
    manuales) y arma el resultado con las mismas reglas que el índice."""
    operaciones = []
    archivos_ok, ilegibles, registros_vistos = 0, 0, 0
    for ruta in glob.glob(os.path.join(data_dir, "**", "*.json"), recursive=True):
        if _excluido_por_nombre(os.path.basename(ruta)):
            continue
        try:
            with open(ruta, "r", encoding="utf-8") as f:
                contenido = json.load(f)
        except Exception as e:  # noqa: BLE001
            ilegibles += 1
            logger.warning("STOCK Act: JSON ilegible %s (%s)", os.path.basename(ruta), _resumir_error(e))
            continue
        archivos_ok += 1
        registros, por_clave = _registros_base(contenido)
        if not registros and por_clave is not None and isinstance(por_clave.get(ticker_obj), list):
            registros = por_clave[ticker_obj]
        for reg in registros:
            if not isinstance(reg, dict):
                continue
            tk = _ticker_de(reg)
            if tk:
                registros_vistos += 1
            if tk != ticker_obj:
                continue
            op = _operacion(reg)
            if op is not None:
                operaciones.append(dict(zip(_OP_CAMPOS, op)))
    return _resultado(operaciones, archivos_ok, ilegibles, registros_vistos)


def _resultado(operaciones, archivos_ok, ilegibles, registros_vistos):
    """De-duplica, ordena y arma el dict de ``consultar_flujo_congreso_stock_act``."""
    vistos, unicas = set(), []
    for op in operaciones:
        # Duplicado verdadero = misma operacion repetida en varios JSON (ticker/, filer/, trades.json): mismo `id`.
        # Sin `id`: filer (id o nombre), fecha, lado, monto y titular (owner). Operaciones distintas del mismo
        # dia (otro id/titular/monto) se conservan.
        k = op["_id"] or (op["_filer_id"] or op["politico"], op["fecha"], op["lado"], op["monto"], op["_owner"])
        if k not in vistos:
            vistos.add(k)
            unicas.append({c: v for c, v in op.items() if not c.startswith("_")})
    unicas.sort(key=lambda x: x["fecha"], reverse=True)

    compras = sum(1 for o in unicas if o["lado"] == "COMPRA")
    ventas = sum(1 for o in unicas if o["lado"] == "VENTA")
    if archivos_ok == 0:
        return _no_disponible("ningun archivo JSON legible en public/data")
    if registros_vistos == 0:
        return _no_disponible("ningun registro con ticker reconocible (esquema del repositorio distinto al esperado)")
    if compras + ventas == 0:
        if ilegibles:
            # Sin evidencia de operaciones, pero parte de la fuente no se pudo leer: no se afirma "cero".
            return _no_disponible(f"{ilegibles} archivo(s) JSON ilegible(s) y sin operaciones en el resto")
        return {"pts": 0.0, "disponible": True, "motivo": None, "compras": 0, "ventas": 0,
                "resumen": "Flujo Congreso (STOCK Act): Sin operaciones registradas para este ticker (consultado; 0 pts)",
                "ultimas_tx": []}

    recientes = unicas[:15]
    ratio = sum(1 for o in recientes if o["lado"] == "COMPRA") / len(recientes)
    return {
        "pts": round(ratio * 15.0, 1),
        "disponible": True,
        "motivo": None,
        "compras": compras,
        "ventas": ventas,
        "resumen": (f"Flujo Congreso (STOCK Act): {compras} Compras vs {ventas} Ventas totales "
                    f"({ratio * 100:.0f}% compras en últimas {len(recientes)} ops)"),
        "ultimas_tx": unicas[:4],
    }
