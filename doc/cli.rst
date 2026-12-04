.. _cli:

Command line interface
======================

.. argparse::
   :module: dpdispatcher.dpdisp
   :func: main_parser
   :prog: dpdisp

Offline workflow guides
-----------------------

The installed ``dpdispatcher`` package includes the public workflow guides
from its ``skills/`` directory. Read the instructions matching your installed
version without installing a separate agent integration:

.. code-block:: console

   dpdisp skills list
   dpdisp skills read dpdisp-submit

The optional path argument must be a relative path inside the selected guide;
without one, ``skills read`` displays ``SKILL.md``. These commands work
offline and only print documentation: they do not execute examples or submit
jobs. See :doc:`agent-skills` for installing the skills into an AI agent.
