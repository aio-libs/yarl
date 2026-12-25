"""Sphinx extension for making the spelling directive noop."""

from __future__ import annotations

from sphinx.application import Sphinx
from sphinx.util.docutils import SphinxDirective
from sphinx.util.nodes import nodes

try:
    import sphinxcontrib.spelling  # noqa: F401
except ImportError:
    SPELLING_EXT_AVAILABLE = False
else:
    SPELLING_EXT_AVAILABLE = True


class SpellingNoOpDirective(SphinxDirective):
    """Definition of the stub spelling directive."""

    has_content = True

    def run(self) -> list[nodes.Node]:
        """Generate nothing in place of the directive."""
        return []


def setup(app: Sphinx) -> dict[str, bool | str]:
    """Initialize the extension."""
    if SPELLING_EXT_AVAILABLE:
        app.setup_extension("sphinxcontrib.spelling")
    else:
        app.add_directive("spelling", SpellingNoOpDirective)

    return {
        "parallel_read_safe": True,
        "parallel_write_safe": True,
        "version": "builtin",
    }
