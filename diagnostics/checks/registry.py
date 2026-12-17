"""Catálogo de chequeos (SPEC-38 §4.2)."""
_REGISTRY = {}


def register(cls):
    instance = cls()
    if not instance.code:
        raise ValueError(f"{cls.__name__} no tiene código")
    if instance.code in _REGISTRY:
        raise ValueError(f"Chequeo duplicado: {instance.code}")
    _REGISTRY[instance.code] = instance
    return cls


def all_checks():
    return list(_REGISTRY.values())


def get_check(code):
    return _REGISTRY.get(code)


def codes():
    return list(_REGISTRY)


def codes_for_audit_layer(layer):
    """Chequeos que cubren los hallazgos de esa capa de audit_system_bugs (T15)."""
    prefix = f"L{layer}-"
    return [c.code for c in _REGISTRY.values()
            if any(code.startswith(prefix) for code in c.audit_codes) or c.code == f"auditoria.capa{layer}"]
