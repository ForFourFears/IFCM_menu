"""Local-only IFCM menu server and folder watcher endpoint."""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import hashlib
import json
import csv
import io

APP_DIR = Path(__file__).resolve().parent
MENU_DIR = Path(r"C:\Users\zxcge\OneDrive\Рабочий стол\MENU")
DOWNLOADS_DIR = Path(r"C:\Users\zxcge\Downloads")
FILES = {
    "wares": (MENU_DIR, "Wares.txt"),
    "prices": (DOWNLOADS_DIR, "PriceLists.txt"),
    "lunch": (MENU_DIR, "LunchWares.txt"),
    "bar": (DOWNLOADS_DIR, "BarCodes.txt"),
}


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
        if urlparse(self.path).path != "/api/data":
            return super().do_GET()
        result, signature = {}, {}
        for key, (folder, filename) in FILES.items():
            path = folder / filename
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
        payload = json.dumps({"files": result, "signature": signature}, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    print("IFCM menu: http://127.0.0.1:8765/ifcm-digital-menu.html")
    print(f"Watching menu folder: {MENU_DIR}")
    server.serve_forever()
