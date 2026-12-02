#!/bin/bash
# Builds a fake "Reachy Mini Wireless" on this Linux machine for testing the
# swap tool end to end: an SSH server (port 2222, user pollen / password root),
# /venvs/mini_daemon and /venvs/apps_venv with a stand-in reachy-mini package,
# a passwordless `sudo systemctl restart reachy-mini-daemon` that (re)starts a
# fake daemon on :8000, a local package index (/srv/index) and a fake fork
# repository (/srv/fork.git, branches main and broken). Run as root.
set -euo pipefail
PY=${PY:-python3.12}

id pollen >/dev/null 2>&1 || useradd -m -s /bin/bash pollen
echo 'pollen:root' | chpasswd

work=$(mktemp -d)
make_pkg() {  # make_pkg <dir> <version> <broken:0|1>
  mkdir -p "$1/src/reachy_mini"
  cat > "$1/pyproject.toml" <<TOML
[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"
[project]
name = "reachy-mini"
version = "$2"
[project.optional-dependencies]
wireless-version = []
[tool.setuptools.packages.find]
where = ["src"]
TOML
  echo "BROKEN = $( [ "$3" = 1 ] && echo True || echo False )" > "$1/src/reachy_mini/__init__.py"
  if [ "${4:-0}" = 1 ]; then  # fork build: has access-token support
    mkdir -p "$1/src/reachy_mini/utils" && touch "$1/src/reachy_mini/utils/__init__.py"
    echo "# fake" > "$1/src/reachy_mini/utils/access_token.py"
  fi
}

# "PyPI": Pollen releases 1.0.0 and 1.1.0
rm -rf /srv/index && mkdir -p /srv/index
for v in 1.0.0 1.1.0; do
  make_pkg "$work/pypi-$v" "$v" 0
  $PY -m pip wheel -q --no-deps -w /srv/index "$work/pypi-$v"
done
$PY -m pip download -q -d /srv/index setuptools wheel 2>/dev/null || true

# The fork: main = 9.0.0 (works), broken = 9.0.1 (daemon refuses to start)
rm -rf /srv/fork.git "$work/fork" && make_pkg "$work/fork" 9.0.0 0 1
git -C "$work/fork" init -q -b main
git -C "$work/fork" -c user.email=t@t -c user.name=t add -A
git -C "$work/fork" -c user.email=t@t -c user.name=t commit -qm fork
git -C "$work/fork" checkout -qb broken
sed -i 's/9.0.0/9.0.1/' "$work/fork/pyproject.toml"
echo "BROKEN = True" > "$work/fork/src/reachy_mini/__init__.py"
git -C "$work/fork" -c user.email=t@t -c user.name=t commit -qam broken
git clone -q --bare "$work/fork" /srv/fork.git
chmod -R a+rX /srv
git config --system --add safe.directory '*'

# Robot venvs with Pollen 1.0.0 installed
rm -rf /venvs && mkdir -p /venvs
for v in mini_daemon apps_venv; do
  $PY -m venv /venvs/$v
  /venvs/$v/bin/pip install -q --no-index --find-links /srv/index "reachy-mini[wireless-version]==1.0.0" setuptools
done
chown -R pollen:pollen /venvs

# Fake daemon + systemctl shim (sudo's secure_path finds /usr/local/sbin first)
cat > /usr/local/bin/fake-reachy-daemon <<'PYEOF'
import http.server, json, importlib.metadata as md, importlib.util, os, reachy_mini
if reachy_mini.BROKEN:
    raise SystemExit("broken build")
TOKEN = None
if os.path.exists(os.path.join(os.path.dirname(reachy_mini.__file__), "utils", "access_token.py")):
    try:
        TOKEN = open(os.path.expanduser("~/.config/reachy_mini/access_token")).read().strip() or None
    except OSError:
        pass
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if TOKEN and not self.client_address[0].startswith("127.") and \
                self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self.send_response(401); self.end_headers(); return
        body = json.dumps({"state": "running", "version": md.version("reachy_mini")}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
PYEOF
cat > /usr/local/sbin/systemctl <<'SH'
#!/bin/bash
[ "$*" = "restart reachy-mini-daemon" ] || { echo "unsupported: $*" >&2; exit 1; }
pkill -f fake-reachy-daemon || true
sleep 0.5
setsid sudo -u pollen /venvs/mini_daemon/bin/python /usr/local/bin/fake-reachy-daemon >/tmp/fake-daemon.log 2>&1 < /dev/null &
exit 0
SH
chmod +x /usr/local/sbin/systemctl
echo 'pollen ALL=(ALL) NOPASSWD: /usr/local/sbin/systemctl restart reachy-mini-daemon' > /etc/sudoers.d/010-pollen-reachy
chmod 440 /etc/sudoers.d/010-pollen-reachy

# SSH server on 2222
mkdir -p /run/sshd
ssh-keygen -A >/dev/null
grep -q '^Port 2222' /etc/ssh/sshd_config || printf 'Port 2222\nPasswordAuthentication yes\nUsePAM yes\n' >> /etc/ssh/sshd_config
pkill -f "sshd -D" || true
/usr/sbin/sshd -D -e > /tmp/sshd.log 2>&1 &
sleep 1
sudo -u pollen sudo -n systemctl restart reachy-mini-daemon
sleep 2
curl -s localhost:8000/api/daemon/status; echo
echo "fake robot ready"
