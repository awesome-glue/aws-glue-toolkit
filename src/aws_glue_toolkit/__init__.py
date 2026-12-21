"""AWS Glue Toolkit — simplify the AWS Glue development lifecycle.

The stable ``gtk`` command-line interface is documented in the package README
(commands, flags, and exit codes).

Modules:

- :mod:`aws_glue_toolkit.config` — job ``pyproject.toml`` loading and bundled
  per-version Glue runtime metadata
- :mod:`aws_glue_toolkit.deps` — Docker-free PEP 508 parsing, host ``file:``
  resolution, pin policy, and temporary pip workspaces
- :mod:`aws_glue_toolkit.build` — zip artifact packaging, host wheel bundling,
  and container handoff for ``gtk build``
- :mod:`aws_glue_toolkit.docker` — container mount constants, container
  ``file:`` rewriting, ``pip.conf`` snapshotting, argv builders, and Docker
  runners for ``build --mode container``, ``run``, and ``test``
- :mod:`aws_glue_toolkit.cli` — ``gtk`` command-line entry (``build``, ``run``,
  ``test``)
- :mod:`aws_glue_toolkit.run_wrapper` — standalone ``spark-submit`` entry
  script mounted into the Glue container for ``gtk run``

Import submodules directly for library APIs (for example
``from aws_glue_toolkit.config import load_pyproject``).
"""

from importlib.metadata import version

__all__ = ["__version__"]

__version__ = version("aws-glue-toolkit")
