"""AWS Glue Toolkit — simplify the AWS Glue development lifecycle.

The stable ``gtk`` command-line interface is documented in the package README
(commands, flags, and exit codes).

Modules:

- :mod:`aws_glue_toolkit.config` — job ``pyproject.toml`` loading and bundled
  per-version Glue runtime metadata
- :mod:`aws_glue_toolkit.dependencies` — pure PEP 508 parsing, ``file:``
  resolution, and Glue image pin policy
- :mod:`aws_glue_toolkit.workspace` — ephemeral pip workspaces, host
  ``pip.conf`` snapshots, and ``deps.tar`` / ``files/`` staging
- :mod:`aws_glue_toolkit.build` — zip artifact packaging, host wheel bundling,
  and container handoff for ``gtk build``
- :mod:`aws_glue_toolkit.docker` — container launcher, manifest generation,
  and exit-code translation for ``build --mode container``, ``run``, and
  ``test``
- :mod:`aws_glue_toolkit.cli` — ``gtk`` command-line entry (``build``, ``run``,
  ``test``)
- :mod:`aws_glue_toolkit.container` — standalone entrypoint mounted into the
  Glue container for dependency setup, ``pytest``, and ``spark-submit``

Import submodules directly for library APIs (for example
``from aws_glue_toolkit.config import load_pyproject``).
"""

from importlib.metadata import version

__all__ = ["__version__"]

__version__ = version("aws-glue-toolkit")
