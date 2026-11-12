"""
Auditoría de seguridad 12-11 §8: exportaciones a Excel/CSV sin inyección de fórmulas.

Un nombre de cliente, proveedor o producto que empieza con '=', '+', '-', '@' (o tab / retorno de
carro) se abre en Excel/LibreOffice como fórmula y puede ejecutar acciones al abrir el archivo
(p. ej. =HYPERLINK o DDE). Se antepone un apóstrofo, que la planilla muestra como texto.
Solo se tocan textos: los números (incluidos los negativos) se exportan tal cual.
"""
FORMULA_PREFIXES = ('=', '+', '@', '\t', '\r')


def safe_cell(value):
    if not isinstance(value, str) or not value:
        return value
    first = value[0]
    # '-' solo cuenta si sigue algo distinto de otro guion: '---' (sin dato) no es fórmula
    if first in FORMULA_PREFIXES or (first == '-' and len(value) > 1 and value[1] != '-'):
        return "'" + value
    return value


def safe_row(values):
    return [safe_cell(v) for v in values]


def safe_dataframe(df):
    """Aplica safe_cell a las columnas de texto de un DataFrame de pandas (lo modifica y lo devuelve)."""
    import pandas as pd

    for column in df.columns:
        series = df[column]
        if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_datetime64_any_dtype(series):
            continue
        df[column] = series.map(safe_cell)
    return df
