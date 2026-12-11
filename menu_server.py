"""Local-only IFCM menu server and folder watcher endpoint."""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import hashlib
import json
import csv
import io
import base64
from threading import Lock

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "DATA"
FILES = {
    "wares": "Wares.txt",
    "prices": "PriceLists.txt",
    "lunch": "LunchWares.txt",
    "bar": "BarCodes.txt",
}
CONFIG_PATH = DATA_DIR / "MenuSettings.json"
CONFIG_KEYS = {
    "ifcm-hidden",
    "ifcm-hiddenCategories",
    "ifcm-mealMode",
    "ifcm-mealManual",
    "ifcm-station",
    "ifcm-priceList",
    "ifcm-noCard",
    "ifcm-showNoPrice",
    "ifcm-factor",
}
CONFIG_LOCK = Lock()


def load_config():
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def json_response(handler, value, status=200):
    payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)


def parse_table(content):
    return list(csv.DictReader(io.StringIO(content), delimiter=";"))


def encode_table(rows, fields):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=fields, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(APP_DIR), **kwargs)

    def do_GET(self):
        request_path = urlparse(self.path).path
        if request_path == "/api/config":
            return json_response(self, {"config": load_config()})
        if request_path != "/api/data":
            return super().do_GET()
        result, signature = {}, {}
        for key, filename in FILES.items():
            path = DATA_DIR / filename
            try:
                raw = path.read_bytes()
                try:
                    content = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    content = raw.decode("cp1251")
                result[key] = content
                signature[key] = hashlib.sha256(raw).hexdigest()
            except FileNotFoundError:
                result[key] = None
                signature[key] = None
        # The supplied source exports omit ServiceCode and the current LunchWares
        # export contains only headers. Apply the user's confirmed all-meals rule
        # in memory so the original files remain untouched.
        if result.get("wares") is not None:
            wares = parse_table(result["wares"])
            if wares and "ServiceCode" not in wares[0]:
                for row in wares:
                    code = (row.get("Code") or "").strip()
                    name = (row.get("WaresName") or row.get("WaresShortName") or "").strip()
                    if code and name and (row.get("SectionCode") or "").strip() != "-1":
                        row["ServiceCode"] = "1,2,3"
                    else:
                        row["ServiceCode"] = ""
                fields = list(wares[0].keys())
                result["wares"] = encode_table(wares, fields)
            lunch = parse_table(result.get("lunch") or "")
            if not lunch:
                relations = []
                # Category-based meal assignments confirmed for this menu:
                # soups at lunch, hot dishes and sides at lunch and dinner,
                # other categories at all meals.
                meal_by_category = {
                    "ГПЛ000001": ("2",),
                    "ГПЛ000292": ("2", "3"),
                    "ГПЛ000277": ("2", "3"),
                }
                for row in wares:
                    code = (row.get("Code") or "").strip()
                    name = (row.get("WaresName") or row.get("WaresShortName") or "").strip()
                    if code and name and (row.get("SectionCode") or "").strip() != "-1":
                        parent = (row.get("ParentCode") or "").strip()
                        for meal in meal_by_category.get(parent, ("1", "2", "3")):
                            relations.append({"MenuCode": meal, "LunchWaresCode": "", "WaresCode": code,
                                              "KindDishCode": parent, "KindDishName": ""})
                result["lunch"] = encode_table(relations, ["MenuCode", "LunchWaresCode", "WaresCode", "KindDishCode", "KindDishName"])
        return json_response(self, {"files": result, "signature": signature})

    def do_POST(self):
        request_path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 32_000_000:
                return self.send_error(413)
            body = json.loads(self.rfile.read(length))
        except (ValueError, json.JSONDecodeError):
            return self.send_error(400, "Invalid JSON")

        if request_path == "/api/files":
            key = body.get("key") if isinstance(body, dict) else None
            encoded = body.get("base64") if isinstance(body, dict) else None
            filename = FILES.get(key)
            if not filename or not isinstance(encoded, str):
                return self.send_error(400, "Invalid file upload")
            try:
                raw = base64.b64decode(encoded, validate=True)
            except (ValueError, base64.binascii.Error):
                return self.send_error(400, "Invalid file encoding")
            if len(raw) > 20_000_000:
                return self.send_error(413)
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            path = DATA_DIR / filename
            temp_path = path.with_suffix(path.suffix + ".tmp")
            temp_path.write_bytes(raw)
            temp_path.replace(path)
            return json_response(self, {"ok": True, "file": filename})

        if request_path != "/api/config":
            return self.send_error(404)
        if not isinstance(body, dict) or set(body) - CONFIG_KEYS:
            return self.send_error(400, "Invalid settings")
        if any(value is not None and not isinstance(value, str) for value in body.values()):
            return self.send_error(400, "Settings must be strings or null")
        if any(value is not None and len(value) > 256_000 for value in body.values()):
            return self.send_error(413)
        with CONFIG_LOCK:
            config = load_config() or {}
            config.update(body)
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            temp_path = CONFIG_PATH.with_suffix(".tmp")
            temp_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
            temp_path.replace(CONFIG_PATH)
        return json_response(self, {"ok": True, "config": config})

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    print("IFCM menu: http://127.0.0.1:8765/ifcm-digital-menu.html")
    print(f"Watching folder: {DATA_DIR}")
    server.serve_forever()
