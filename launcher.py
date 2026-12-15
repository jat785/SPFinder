"""Local browser launcher for Windows, also used by the frozen distribution."""

import os
import sys
import threading
import time
import webbrowser


def main():
    if sys.argv[1:2] == ["--worker"]:
        from spfinder.vision import worker

        if len(sys.argv) != 4 or sys.argv[2] not in {"cpu", "cuda"}:
            raise SystemExit("Invalid worker arguments")
        worker(sys.argv[2], int(sys.argv[3]))
        return

    import uvicorn

    from spfinder.app import app

    port = int(os.environ.get("SPF_PORT", "8765"))
    if not 1 <= port <= 65535:
        raise SystemExit("Invalid SPF_PORT")
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            access_log=False,
            workers=1,
            loop="asyncio",
            http="h11",
            ws="none",
            lifespan="on",
        )
    )

    def open_page():
        while not server.started:
            if server.should_exit:
                return
            time.sleep(0.1)
        webbrowser.open(f"http://127.0.0.1:{port}/")

    if os.environ.get("SPF_NO_BROWSER") != "1":
        threading.Thread(target=open_page, daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()
