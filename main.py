"""Entry point. Render starts the service with: uvicorn main:app --host 0.0.0.0 --port $PORT"""

from swarmforge.app import create_app

app = create_app()

if __name__ == "__main__":
    import os

    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8000")))
