"""Route descriptors: what a named URL route means in trace terms.

Each module registers its own routes from its AppConfig.ready() (the same
pattern core.diagnostics uses for providers), so the middleware can say
"submit attempt X" instead of "POST /learn/attempt/.../submit/" without
knowing any module's URLs. An unregistered route is still traced, with a
generic description derived from the HTTP method.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class RouteTrace:
    component: str
    action: str
    object_type: str = ""
    object_kwarg: str = ""


_ROUTES: dict[str, RouteTrace] = {}


def register_route(name, *, component, action, object_type="", object_kwarg=""):
    _ROUTES[name] = RouteTrace(component, action, object_type, object_kwarg)


def describe_route(name):
    return _ROUTES.get(name)
