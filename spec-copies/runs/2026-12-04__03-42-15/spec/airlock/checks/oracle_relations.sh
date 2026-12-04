#!/bin/bash
# Registered with the airlock tool (when it is available): every relation must hold on the freshly started app.
# Prints only the relations that did not hold, then the ORACLE summary line.
set -o pipefail
python3 /spec/oracle/oracle.py | grep -v '^HELD '
