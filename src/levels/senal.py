"""Filtro gaussiano y deteccion de picos en numpy puro, equivalentes BIT A BIT a scipy.

Por que existe: el perfil de volumen solo necesita ``scipy.ndimage.gaussian_filter1d`` y ``scipy.signal.find_peaks``, pero
importar ``scipy.signal`` arrastra ``scipy.stats``, ``scipy.optimize``...: ~47 MB de RAM y ~1.5 s en CADA proceso de la app.
Aqui se reproducen los dos algoritmos con el mismo orden de operaciones en coma flotante, de modo que los niveles no
cambian ni en el ultimo bit (tests/test_rendimiento_equivalencia.py los compara con scipy sobre miles de casos).
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np

TRUNCAR_SIGMAS = 4.0   # mismo corte que scipy: el nucleo llega a 4 sigma


@lru_cache(maxsize=16)
def _nucleo_gaussiano(sigma: float) -> tuple[int, np.ndarray]:
    """(radio, pesos normalizados) del nucleo gaussiano, como ``scipy.ndimage._filters._gaussian_kernel1d``."""
    radio = int(TRUNCAR_SIGMAS * sigma + 0.5)
    x = np.arange(-radio, radio + 1)
    phi = np.exp(-0.5 / (sigma * sigma) * x ** 2)
    phi = phi / phi.sum()
    phi.setflags(write=False)
    return radio, phi


def gaussian_filter1d(x: np.ndarray, sigma: float) -> np.ndarray:
    """Suavizado gaussiano con bordes reflejados (``mode="reflect"`` de scipy)."""
    x = np.asarray(x, dtype=float)
    r, w = _nucleo_gaussiano(float(sigma))
    n = x.size
    e = np.pad(x, r, mode="symmetric")
    out = e[r:r + n] * w[r]
    for j in range(r, 0, -1):   # de fuera hacia dentro: el mismo orden de sumas que correlate1d con nucleo simetrico
        out += (e[r - j:r - j + n] + e[r + j:r + j + n]) * w[r - j]
    return out


def find_peaks(x: np.ndarray, prominence: float) -> tuple[np.ndarray, dict]:
    """(indices de maximos locales con prominencia >= ``prominence``, {"prominences": ...}).

    Mismas reglas que scipy: un maximo es estrictamente mayor que sus vecinos (de una meseta, el punto medio) y los
    extremos no cuentan; la prominencia se mide contra el mayor de los dos valles hasta un punto mas alto o el borde."""
    x = np.asarray(x, dtype=float)
    picos, proms = [], []
    n = x.size
    if n >= 3:
        cambios = np.flatnonzero(x[1:] != x[:-1])              # fin de cada tramo de valores iguales
        ini = np.concatenate(([0], cambios + 1))
        fin = np.concatenate((cambios, [n - 1]))
        v = x[ini]
        k = np.flatnonzero((v[1:-1] > v[:-2]) & (v[1:-1] > v[2:])) + 1
        for p in ((ini[k] + fin[k]) // 2).tolist():
            alto = x[p]
            izq = np.flatnonzero(x[:p] > alto)
            der = np.flatnonzero(x[p + 1:] > alto)
            a = izq[-1] + 1 if izq.size else 0
            b = p + 1 + der[0] if der.size else n
            prom = alto - max(x[a:p + 1].min(), x[p:b].min())
            if prom >= prominence:
                picos.append(p)
                proms.append(prom)
    return np.array(picos, dtype=np.intp), {"prominences": np.array(proms, dtype=float)}
