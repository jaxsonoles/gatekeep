# App rules

A small personal web app. gatekeep builds it, checks it and runs it on the
owner's tailnet. Keep it small and keep these rules.

- **Standard library only.** No pip, no npm, no build step. The server is
  `app/__main__.py`; the page is plain HTML, CSS and JS in `static/`.
- **Bind `$HOST` and `$PORT`.** Never a fixed port, never `0.0.0.0`.
- **Routes go in `app/handlers.py`**, one function per route, returning
  `(status, payload)`. The page calls them with `fetch('/api/…')`.
- **Secrets come from the environment**, through `config.secret(NAME)`. List
  every one in `config.NEEDS` as `NAME: what it is`; that list is how the
  owner is asked for it. Never write a key into a file.
- **The app must start and serve `/` with no secrets set**, and the page says
  which one is missing. gatekeep's check boots it that way.
- **Keep state under `config.DATA_DIR`.** Everything else is replaced on
  every deploy.
- **Test each route** in `tests/test_app.py` with `unittest`. Call external
  APIs through one function so a test can replace it; tests never reach the
  network.
- **Check your work** with `python3 -m unittest -q`. It takes seconds.
