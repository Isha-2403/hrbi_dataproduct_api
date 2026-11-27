"""Path templates such as ``/data-products/{data_product}/{api_version:v[0-9]+}/schema``.

A parameter is ``{name}`` (matches one path segment) or ``{name:regex}`` (matches the regex).
Regexes must not contain braces.
"""

from __future__ import annotations

import re

_PARAM = re.compile(r"\{(?P<name>[a-z_][a-z0-9_]*)(?::(?P<pattern>[^}]+))?\}")


def compile_template(template: str) -> re.Pattern[str]:
    """Turn a path template into an anchored regex with one named group per parameter."""
    pattern, last = "", 0
    for match in _PARAM.finditer(template):
        pattern += re.escape(template[last : match.start()])
        pattern += f"(?P<{match.group('name')}>{match.group('pattern') or '[^/]+'})"
        last = match.end()
    pattern += re.escape(template[last:])
    return re.compile(f"^{pattern}$")


def public_path(template: str) -> str:
    """Return the template without regex constraints, e.g. ``/x/{api_version}/schema``."""
    return _PARAM.sub(lambda m: "{" + m.group("name") + "}", template)


def parameter_names(template: str) -> list[str]:
    """Return the path parameter names in order of appearance."""
    return [match.group("name") for match in _PARAM.finditer(template)]
