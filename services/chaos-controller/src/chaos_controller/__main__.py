"""`python -m chaos_controller` runs the command line, like `chaos-controller`."""

import sys

from chaos_controller.cli import main

sys.exit(main())
