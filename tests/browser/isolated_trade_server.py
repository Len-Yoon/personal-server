"""Run the trade app with synthetic ledger, TLS and prohibited outbound access."""
import argparse
import os
from pathlib import Path
import socket
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--fd', required=True, type=int)
    args = parser.parse_args()
    scratch = args.root.resolve()
    if (scratch.parent != Path(tempfile.gettempdir()).resolve()
            or not scratch.name.startswith('trade-browser-smoke-')
            or scratch.stat().st_mode & 0o077):
        raise ValueError('private disposable root required')
    with socket.socket(fileno=os.dup(args.fd)) as listener:
        if (listener.getsockname()[0] != '127.0.0.1'
                or listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM):
            raise ValueError('owned listening loopback descriptor required')
        origin = f'https://127.0.0.1:{listener.getsockname()[1]}'
    os.environ.update({
        'TRADE_RESULTS_ORIGIN': origin,
        'TRADE_RESULTS_PASSWORD': 'trade-smoke-only',
        'TRADE_RESULTS_ACCOUNT': '123456',
        'MT4_IMPORT_TOKEN': 'isolated-trade-import-token-' + 'a' * 32,
        'MT4_SERVER_OFFSET': '+00:00',
        'TRADE_RESULTS_LEDGER_PATH': str(scratch / 'closed-trades.json'),
    })
    sys.path.insert(0, str(ROOT / 'trade-results'))
    from app import ledger
    ledger.import_trades(
        b'ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency\n'
        b'21,TEST,BUY,2000-01-01 00:00:00,2000-01-01 00:01:00,2,-0.1,0,USD\n'
        b'22,TEST,SELL,2000-01-01 00:00:00,2000-01-01 00:02:00,-1,-0.1,0,USD\n',
        '+00:00',
    )
    ledger.save_review('21', '격리 보존 복기', ['as-planned'])

    def blocked(*_args, **_kwargs):
        raise OSError('outbound networking prohibited in trade smoke')
    socket.socket.connect = blocked
    socket.socket.connect_ex = blocked
    socket.create_connection = blocked
    socket.getaddrinfo = blocked
    from app.main import app
    import uvicorn
    uvicorn.run(app, fd=args.fd, ssl_keyfile=str(scratch / 'key.pem'),
                ssl_certfile=str(scratch / 'cert.pem'), log_level='error', access_log=False)


if __name__ == '__main__':
    main()
