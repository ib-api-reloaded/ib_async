from __future__ import annotations

from collections.abc import Callable
from importlib.metadata import version as package_version
from typing import TYPE_CHECKING, TypeAlias

if TYPE_CHECKING:
    from sphinx.application import Sphinx
    from sphinx.ext.autodoc._directive_options import _AutoDocumenterOptions

# What a sphinx_autodoc_typehints handler returns: nothing for a
# docstring, an (args, return annotation) pair or nothing for a signature.
HandlerResult: TypeAlias = tuple[str | None, str | None] | None

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.viewcode",
    "sphinx.ext.napoleon",
    "sphinx_autodoc_typehints",
    "sphinx.ext.extlinks",
    "sphinx.ext.intersphinx",
    "myst_parser",
]

templates_path = ["_templates"]
source_suffix = {
    ".rst": "restructuredtext",
    ".txt": "markdown",
    ".md": "markdown",
}
suppress_warnings = ["myst.xref_missing", "myst.iref_ambiguous"]
master_doc = "index"
project = "ib_async"
html_show_copyright = False
author = "Originally Ewald de Wit; Currently Matt Stancliff"

release = package_version("ib_async")
version = ".".join(release.split(".")[:2])

language = "en"
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]
pygments_style = "sphinx"
todo_include_todos = False
html_theme = "sphinx_rtd_theme"
html_theme_options = {
    "canonical_url": "https://ib-api-reloaded.github.io/ib_async",
    "logo_only": False,
    "prev_next_buttons_location": "bottom",
    "style_external_links": False,
    # Toc options
    "collapse_navigation": True,
    "sticky_navigation": True,
    "navigation_depth": 4,
    "includehidden": True,
    "titles_only": False,
}

intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "eventkit": ("https://eventkit.readthedocs.io/en/latest", None),
}

github_url = "https://github.com/ib-api-reloaded/ib_async"

extlinks = {
    "issue": ("https://github.com/ib-api-reloaded/ib_async/issues/%s", "issue %s"),
    "pull": ("https://github.com/ib-api-reloaded/ib_async/pull/%s", "pull %s"),
}

autoclass_content = "both"
autodoc_member_order = "bysource"
autodoc_default_options = {"members": True, "undoc-members": True}
# Show the id aliases (ib_async.ids) by name in signatures, not as int.
autodoc_type_aliases = {
    name: f"ib_async.ids.{name}"
    for name in ("ReqId", "OrderId", "PermId", "ConId", "ClientId", "ExecId")
}


def onDocstring(
    app: Sphinx,
    what: str,
    name: str,
    obj: object,
    options: _AutoDocumenterOptions,
    lines: list[str],
) -> None:
    if not lines:
        return
    if lines[0].startswith("Alias for field number"):
        # strip useless namedtuple number fields
        del lines[:]


def keepTypehintsOffModuleData(app: Sphinx) -> None:
    """Stop sphinx_autodoc_typehints from processing module data.

    Module data (``util.globalErrorEvent``, ``flexreport.FLEXREPORT_URL``)
    has no parameters or signature to annotate, but the extension treats a
    callable data object (an ``Event`` instance) like a function: it
    returns a signature, which Sphinx 9 cannot apply to an object without
    one (IndexError), and it resolves the instance's class annotations
    without that class's module namespace (NameError). Its handlers are
    wrapped to pass over data; other extensions' handlers are untouched.
    """
    for event in ("autodoc-process-signature", "autodoc-process-docstring"):
        listeners = app.events.listeners[event]
        for i, listener in enumerate(listeners):
            handler = listener.handler
            module = getattr(handler, "__module__", None) or ""
            if not module.startswith("sphinx_autodoc_typehints"):
                continue

            # The other arguments pass through unread: the name, the
            # documented object (any Python object) and the event's own.
            def guarded(
                app: Sphinx,
                what: str,
                *args: object,
                _handler: Callable[..., HandlerResult] = handler,
            ) -> HandlerResult:
                return None if what == "data" else _handler(app, what, *args)

            listeners[i] = listener._replace(handler=guarded)


def setup(app: Sphinx) -> None:
    app.connect("autodoc-process-docstring", onDocstring)
    # Extensions register their handlers before this setup() runs.
    keepTypehintsOffModuleData(app)
