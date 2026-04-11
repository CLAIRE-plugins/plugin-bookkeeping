#!/bin/bash
# Post-install hook for plugin-bookkeeping
# Installs Python dependencies and prints setup instructions.
set -euo pipefail

PYTHON="${PYTHON:-python3}"

echo "Installing plugin-bookkeeping Python dependencies..."
"$PYTHON" -m pip install --quiet requests openpyxl pyyaml 2>&1 || true

echo ""
echo "plugin-bookkeeping installed successfully."
echo ""
echo "Next step: configure your transaction source and credentials:"
echo ""
echo "  claire bookkeep configure"
echo ""
echo "Then run your first bookkeeping cycle:"
echo ""
echo "  claire bookkeep"
echo "  claire bookkeep reconcile   # interactive Discord loop"
echo ""
echo "Full setup guide: claire domain read bookkeeping operational SETUP_GUIDE"
