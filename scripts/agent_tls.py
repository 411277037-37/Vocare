"""Make a private CA and an HTTPS certificate for sharing the Agent (remote Agent mode, docs/REMOTE_AGENT.md).

    python3 scripts/agent_tls.py                          # names: localhost, 127.0.0.1, this computer, its LAN IP
    python3 scripts/agent_tls.py --name vocare.tail1234.ts.net --name 100.64.0.5

Writes .integration/agent-tls/: ca.pem (give this one to the backends that connect; it is public), ca-key.pem,
server.pem and server-key.pem (private, mode 0600, never leave this computer). Existing files are kept unless
--renew is given. With Tailscale, `tailscale serve` gives a publicly trusted certificate instead and this is not
needed. Uses the openssl command (macOS ships it); nothing is sent anywhere.
"""
from __future__ import annotations

import argparse
import ipaddress
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / '.integration/agent-tls'


def lan_address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(('192.0.2.1', 9))  # no packet is sent; the OS picks the outgoing interface
            address = probe.getsockname()[0]
        except OSError:
            return None
    return None if address.startswith('127.') else address


def names(extra):
    found = ['localhost', '127.0.0.1', socket.gethostname()]
    if not found[-1].endswith('.local'):
        found.append(found[-1] + '.local')
    if lan_address():
        found.append(lan_address())
    return list(dict.fromkeys(found + list(extra)))


def subject_alt_names(values):
    parts = []
    for value in values:
        try:
            ipaddress.ip_address(value)
            parts.append(f'IP:{value}')
        except ValueError:
            parts.append(f'DNS:{value}')
    return ','.join(parts)


def run(*command):
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--name', action='append', default=[], help='另一個連線用的主機名稱或 IP（可重複）')
    parser.add_argument('--dir', type=Path, default=DEFAULT_DIR)
    parser.add_argument('--days', type=int, default=397)
    parser.add_argument('--renew', action='store_true', help='重新產生伺服器憑證（CA 保留）')
    args = parser.parse_args()
    out = args.dir
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    ca, ca_key, cert, key = (out / name for name in ('ca.pem', 'ca-key.pem', 'server.pem', 'server-key.pem'))
    old_umask = os.umask(0o077)
    try:
        if not ca.exists():
            run('openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes',
                '-keyout', str(ca_key), '-out', str(ca), '-days', '3650', '-subj', '/CN=VoCare Agent private CA',
                '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign')
        if args.renew or not cert.exists():
            all_names = names(args.name)
            with tempfile.TemporaryDirectory() as temporary:
                request = Path(temporary) / 'server.csr'
                extensions = Path(temporary) / 'ext.cnf'
                extensions.write_text(f'subjectAltName={subject_alt_names(all_names)}\nextendedKeyUsage=serverAuth\n'
                                      'basicConstraints=CA:FALSE\nkeyUsage=digitalSignature\n')
                run('openssl', 'req', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes',
                    '-keyout', str(key), '-out', str(request), '-subj', '/CN=VoCare Agent')
                run('openssl', 'x509', '-req', '-in', str(request), '-CA', str(ca), '-CAkey', str(ca_key),
                    '-CAcreateserial', '-out', str(cert), '-days', str(args.days), '-extfile', str(extensions))
            print('憑證名稱：' + '、'.join(all_names))
    finally:
        os.umask(old_umask)
    os.chmod(ca, 0o644)
    print(f'給連線端（後端）的 CA：{ca}')
    print(f'Agent 主機自己保留：{cert}、{key}（不要傳出去）')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        print('openssl 失敗：' + exc.stderr.decode(errors='replace')[-400:], file=sys.stderr)
        sys.exit(1)
