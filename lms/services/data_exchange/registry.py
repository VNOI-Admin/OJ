"""Registry for reusable LMS Data Exchange specs."""

DATA_EXCHANGE_SPECS = {}


def register_exchange_spec(spec_cls):
    instance = spec_cls() if isinstance(spec_cls, type) else spec_cls
    DATA_EXCHANGE_SPECS[instance.slug] = instance
    return spec_cls


def get_exchange_spec(slug):
    _ensure_loaded()
    return DATA_EXCHANGE_SPECS.get(slug)


def list_exchange_specs(user=None, group=None):
    _ensure_loaded()
    specs = list(DATA_EXCHANGE_SPECS.values())
    if group:
        specs = [s for s in specs if s.group == group]
    if user is not None:
        specs = [s for s in specs if s.can_export(user) or s.can_import(user)]
    return specs


def _ensure_loaded():
    if not DATA_EXCHANGE_SPECS:
        from lms.services.data_exchange import specs as _specs  # noqa: F401
