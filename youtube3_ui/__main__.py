"""Start the UI: python -m youtube3_ui, or the youtube3-ui command."""

import argparse
import webbrowser
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(prog="youtube3-ui", description="A local web UI for the youtube3 library.")
    parser.add_argument("--port", type=int, default=8767,
                        help="local port (default: %(default)s; 0 picks a free one)")
    parser.add_argument("--client-secrets", type=Path,
                        help="OAuth client secrets file (default: where the youtube3 command keeps it)")
    parser.add_argument("--no-browser", action="store_true", help="do not open the UI in a browser")
    parser.add_argument("--verbose", action="store_true", help="log every HTTP request")
    args = parser.parse_args(argv)

    try:
        from . import actions, server
    except ModuleNotFoundError as error:
        if error.name != "youtube3":
            raise
        raise SystemExit('youtube3 is not installed: pip install "youtube3[download]"') from None

    secrets_path = args.client_secrets or actions.default_secrets()
    app = server.create_server(args.port, secrets_path, args.verbose)
    url = f"http://127.0.0.1:{app.server_port}"
    print(f"youtube3 UI: {url}\nPress Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        app.runner.shutdown()
        app.server_close()


if __name__ == "__main__":
    main()
