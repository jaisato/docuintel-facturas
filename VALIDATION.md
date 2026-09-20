# Validación de correcciones

La validación aritmética rechaza NaN e infinitos en base, IVA, total y tipo de IVA. Regresión: 33 pruebas de validadores con `PYTHONPATH=src python -m pytest tests/test_validators.py`.
