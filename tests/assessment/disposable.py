import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path.cwd() / 'tests/reporting'))
from live_quarterly import server

with tempfile.TemporaryDirectory(prefix='ac04-', dir='/tmp') as name:
    temp = Path(name)
    with server(temp) as (socket, _):
        wrapper = temp / 'mysql'
        wrapper.write_text(
            '#!/bin/sh\n'
            'case "$1" in --login-path=*) shift;; esac\n'
            'exec "$MYSQL_CLIENT_BIN" --no-defaults --protocol=SOCKET --socket="$MYSQL_SOCKET" --user=root "$@"\n'
        )
        wrapper.chmod(0o700)
        subprocess.run(['bash', 'build/test_assessment.sh'], check=True,
                       env=dict(os.environ, MYSQL_SOCKET=str(socket), MYSQL_BIN=str(wrapper),
                                MYSQL_LOGIN_PATH='disposable-only', PYTHON_BIN=sys.executable))
