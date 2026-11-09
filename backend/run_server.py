"""Launch uvicorn server with correct working directory.

Este script fuerza el directorio de trabajo al directorio donde reside el
propio archivo (backend/), sin importar desde dónde se invoque. Así funciona
para cualquier desarrollador sin rutas absolutas hardcodeadas.

Auto-venv: si se ejecuta con un Python distinto al del entorno virtual
(p.ej. `python run_server.py` sin activar el venv), se relanza solo con el
Python correcto. En Docker (imagen con deps globales, sin venv/) el script
funciona igual que antes.
"""
import os
import subprocess
import sys

# Cambiar al directorio que contiene este archivo (backend/)
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BACKEND_DIR)
sys.path.insert(0, os.getcwd())

# Relanzar con el Python del venv si no es el que está corriendo.
if os.name == "nt":
    VENV_PY = os.path.join(BACKEND_DIR, "venv", "Scripts", "python.exe")
else:  # Linux/macOS
    VENV_PY = os.path.join(BACKEND_DIR, "venv", "bin", "python")

if (
    os.path.isfile(VENV_PY)
    and os.path.abspath(sys.executable).lower() != os.path.abspath(VENV_PY).lower()
):
    raise SystemExit(subprocess.call([VENV_PY, os.path.abspath(__file__)]))

import uvicorn  # noqa: E402

if __name__ == "__main__":
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)
