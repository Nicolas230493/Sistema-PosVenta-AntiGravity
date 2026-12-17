#!/usr/bin/env bash
# Script de build para Render. Sin credenciales hardcodeadas (SPEC-SEC-01 §2.2).
set -o errexit

pip install -r requirements.txt

python manage.py collectstatic --no-input
python manage.py migrate --no-input

# Grupos de roles, superusuario (desde variables de entorno) y datos base
python manage.py setup_groups
python manage.py ensure_superuser
python manage.py seed_initial_data

# SPEC-38 §7: commit corto visible (menú de usuario, Centro de diagnóstico, /health/ y cada error).
# Render ya define RENDER_GIT_COMMIT en tiempo de ejecución; esto cubre otros hostings.
(git rev-parse --short HEAD 2>/dev/null || echo "${RENDER_GIT_COMMIT:0:7}") > BUILD_COMMIT

# SPEC-38 §6.2: revisión de salud. Sale con código 1 si hay problemas críticos.
# No frena el deploy (|| true); para que lo frene, sacar el "|| true".
python manage.py diagnostico || true
