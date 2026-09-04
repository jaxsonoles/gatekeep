import uvicorn

from . import config

if __name__ == "__main__":
    uvicorn.run("gitit.main:app", host=config.HOST, port=config.PORT,
                reload=bool(__import__("os").environ.get("GITIT_RELOAD")))
