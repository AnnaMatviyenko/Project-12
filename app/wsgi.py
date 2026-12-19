"""WSGI-точка входа для размещения на хостинге (PythonAnywhere и др.).

Переменные окружения:
  SALES_DB              путь к файлу базы (по умолчанию data/data.db рядом с проектом)
  SALES_PASSWORD_FILE   куда записать случайные начальные пароли при первом запуске
                        (по умолчанию data/initial_passwords.txt)
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import db  # noqa: E402
import server  # noqa: E402

_data = os.path.join(HERE, "..", "data")
os.makedirs(_data, exist_ok=True)
server.open_db(os.environ.get("SALES_DB") or db.DB_PATH,
               password_file=os.environ.get("SALES_PASSWORD_FILE") or os.path.join(_data, "initial_passwords.txt"))

STATUS = {200: "200 OK", 400: "400 Bad Request", 401: "401 Unauthorized", 403: "403 Forbidden",
          404: "404 Not Found", 405: "405 Method Not Allowed", 429: "429 Too Many Requests",
          500: "500 Internal Server Error"}


def application(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET")
    path = environ.get("PATH_INFO", "/")
    if environ.get("QUERY_STRING"):
        path += "?" + environ["QUERY_STRING"]
    try:
        n = int(environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        n = 0
    body = environ["wsgi.input"].read(n) if n else b""
    secure = environ.get("wsgi.url_scheme") == "https" or environ.get("HTTP_X_FORWARDED_PROTO") == "https"
    code, ctype, data, extra = server.dispatch(method, path, environ.get("HTTP_COOKIE"), body, secure)
    headers = [("Content-Type", ctype), ("Content-Length", str(len(data)))]
    headers += list({**server.SECURITY_HEADERS, **extra}.items())
    if secure:
        headers.append(("Strict-Transport-Security", "max-age=31536000"))
    start_response(STATUS.get(code, f"{code} Status"), headers)
    return [data]
