"""Punto de entrada ligero de la app de escritorio (y del ejecutable empaquetado).

Por que existe: NiceGUI abre la ventana nativa (pywebview) y ``run.cpu_bound`` lanza calculos en procesos hijos con
``multiprocessing`` en modo *spawn*. Cada hijo vuelve a ejecutar el script principal como ``__mp_main__``. Si el script
principal fuera ``app_ui.py``, cada hijo importaria de nuevo toda la app (NiceGUI, pandas, numpy, matplotlib...: ~7 s,
mucho mas en frio) antes de abrir la ventana. Con este lanzador el hijo no importa nada pesado: solo lo que necesita
la funcion que ejecuta (la ventana de pywebview o ``main.analizar_ticker``).
"""
import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()  # ejecutable empaquetado: los procesos hijos salen por aqui sin cargar la app
    import app_ui

    app_ui.principal()
